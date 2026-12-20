"""Incremental multi-source Entity Resolution Engine for book authors.

Resolution waterfall per incoming mention:
1. Non-person / collective sentinel filter (0 API calls).
2. Local registry fast path: in-memory index -> optional Redis hot cache -> Postgres GIN index (0 API calls).
3. On registry miss (guarded by optional Redis singleflight lock):
   a. Wikidata candidate search + batched entity retrieval + signal-based scoring.
   b. Data-driven ambiguity guardrails for single-token surnames/given names and close homonyms.
   c. Cross-source enrichment from all 3 public sources:
      - Wikidata (structured graph, aliases, pen names, authority IDs)
      - Open Library (independent publishing catalog: work_count, top_work, subjects, bio, dates)
      - Wikipedia EN + ES fallback (clean bio, structured birth/death categories, nationality hints)
   d. Cross-source external-ID linking (`wikidata`, `openlibrary`, `viaf`, `isni`, `wikipedia_*`)
      so aliases/pen names discovered via external IDs converge onto existing canonical entities.
"""

from __future__ import annotations

from collections.abc import Mapping
from difflib import SequenceMatcher
import logging
import re
from typing import Any, Protocol

from src.coordinator import Coordinator, NoOpCoordinator
from src.models import CandidateSummary, NormalizedMention, ResolutionDecision, SourceObservation
from src.normalize import deduplicate_aliases, fold_key
from src.sources.openlibrary import OpenLibraryClient, normalize_olid
from src.sources.wikidata import LITERARY_OCCUPATION_QIDS, WikidataClient
from src.sources.wikipedia import WikipediaClient

logger = logging.getLogger(__name__)

# Wikidata P31 QIDs for collective/house pen names and writing duos (e.g., Franklin W. Dixon, H. Bustos Domecq).
COLLECTIVE_AUTHOR_QIDS: frozenset[str] = frozenset(
    {
        "Q16017119",  # collective pseudonym
        "Q61002",     # pseudonym / pen name
        "Q10648343",  # writing duo / literary duo
        "Q207628",    # writing team
        "Q14073567",  # artistic/literary collective
    }
)

# Strictly book/literature-oriented occupations (excludes pure pop singers when disambiguating given names).
CORE_BOOK_OCCUPATION_QIDS: frozenset[str] = LITERARY_OCCUPATION_QIDS - {"Q753110", "Q822146"}

_COLLECTIVE_DESC_RE = re.compile(
    r"\b(collective pseudonym|house name|pen name|pseudonym|seud[oó]nimo|writing team|literary duo)\b",
    re.IGNORECASE,
)

_DISAMBIG_TITLE_RE = re.compile(r"\((disambiguation|desambiguaci[oó]n)\)\s*$", re.IGNORECASE)

# Confidence thresholds
MIN_MATCH_CONFIDENCE = 0.55
AMBIGUOUS_MULTI_TOKEN_MARGIN = 0.055


class AuthorLookupStore(Protocol):
    """Minimal read-only storage interface needed by AuthorResolver."""

    def find_author_by_norm_key(self, norm_key: str) -> str | None: ...

    def find_author_by_external_ids(self, external_ids: dict[str, str]) -> str | None: ...


def _token_set(key: str) -> set[str]:
    return {tok for tok in key.split() if tok}


def _name_similarity(query_key: str, target_key: str) -> float:
    if not query_key or not target_key:
        return 0.0
    if query_key == target_key:
        return 1.0
    return SequenceMatcher(None, query_key, target_key).ratio()


def _is_valid_author_entity(signals: Mapping[str, Any]) -> bool:
    if signals.get("is_family_or_given_name"):
        return False
    if signals.get("is_human"):
        return True
    instance_qids = set(signals.get("instance_of_qids") or [])
    if instance_qids & COLLECTIVE_AUTHOR_QIDS:
        return True
    desc = " ".join(
        str(part)
        for part in (signals.get("description_en"), signals.get("description_es"))
        if part
    )
    return bool(desc and _COLLECTIVE_DESC_RE.search(desc))


def _is_core_book_author(signals: Mapping[str, Any]) -> bool:
    occ = set(signals.get("occupation_qids") or [])
    if occ & CORE_BOOK_OCCUPATION_QIDS:
        return True
    ext = signals.get("external_ids") or {}
    if ext.get("openlibrary"):
        return True
    instance_qids = set(signals.get("instance_of_qids") or [])
    if instance_qids & COLLECTIVE_AUTHOR_QIDS:
        return True
    return False


def _filter_indexable_keys(
    aliases: list[str],
    *,
    primary_labels: list[str],
    pseudonyms: list[str],
    matched_query_key: str,
) -> list[str]:
    """Filter normalized keys safe for O(1) local alias matching.

    Avoids indexing bare single-token surnames or given names derived from a multi-token
    primary label (e.g., do not auto-index bare ``shelley`` from ``Mary Shelley`` or
    bare ``bronte`` from ``Charlotte Brontë``), while preserving genuine mononyms,
    explicit ``P742`` pseudonyms, and distinct nicknames (e.g., ``Gabo``, ``Clarín``).
    """
    primary_folded = [fold_key(lbl) for lbl in primary_labels if fold_key(lbl)]
    pseudonym_folded = {fold_key(p) for p in pseudonyms if fold_key(p)}

    # Collect component tokens (first & last tokens) from multi-token primary names.
    blocked_single_tokens: set[str] = set()
    primary_single_tokens: set[str] = set()
    for pf in primary_folded:
        parts = pf.split()
        if len(parts) == 1:
            primary_single_tokens.add(parts[0])
        elif len(parts) >= 2:
            blocked_single_tokens.add(parts[0])
            blocked_single_tokens.add(parts[-1])

    safe_keys: list[str] = []
    seen: set[str] = set()

    def _add(k: str) -> None:
        if k and k not in seen:
            seen.add(k)
            safe_keys.append(k)

    # Always include the query key that legitimately resolved to this entity
    # (unless it's a bare single-token surname when the entity is multi-token).
    if matched_query_key:
        m_parts = matched_query_key.split()
        if (
            len(m_parts) >= 2
            or matched_query_key in primary_single_tokens
            or matched_query_key in pseudonym_folded
            or matched_query_key not in blocked_single_tokens
        ):
            _add(matched_query_key)

    for alias in aliases:
        fk = fold_key(alias)
        if not fk:
            continue
        parts = fk.split()
        if len(parts) >= 2:
            _add(fk)
        elif len(parts) == 1:
            tok = parts[0]
            if tok in primary_single_tokens or tok in pseudonym_folded:
                _add(tok)
            elif len(tok) >= 4 and tok not in blocked_single_tokens:
                # Allow distinct non-surname/non-given-name nicknames like "Gabo".
                _add(tok)

    return safe_keys


def _score_wikidata_candidate(
    mention: NormalizedMention,
    signals: Mapping[str, Any],
) -> tuple[float, dict[str, Any]]:
    """Score a Wikidata entity candidate against a normalized mention.

    Returns ``(score, metadata)`` where score is roughly in ``[0.0, 1.0]``.
    """
    qkey = mention.normalized_key
    qtokens = _token_set(qkey)
    hints = mention.extracted_hints or {}

    primary_labels = [
        lbl
        for lbl in (signals.get("label_en"), signals.get("label_es"))
        if isinstance(lbl, str) and lbl.strip()
    ]
    pseudonyms = [p for p in (signals.get("pseudonyms") or []) if isinstance(p, str) and p.strip()]
    birth_name = signals.get("birth_name")
    all_aliases = list(signals.get("all_aliases") or [])

    primary_keys = {fold_key(lbl) for lbl in primary_labels if fold_key(lbl)}
    pseudonym_keys = {fold_key(p) for p in pseudonyms if fold_key(p)}
    birth_key = fold_key(birth_name) if isinstance(birth_name, str) and birth_name.strip() else ""
    alias_keys = {fold_key(a) for a in all_aliases if fold_key(a)}

    exact_primary_mononym = bool(
        mention.token_count == 1
        and (qkey in primary_keys or qkey in pseudonym_keys)
    )
    exact_name_match = qkey in primary_keys or qkey in pseudonym_keys or (birth_key and qkey == birth_key)
    exact_alias_match = qkey in alias_keys

    # Name match score (0.0 to 0.50)
    name_score = 0.0
    match_kind = "none"
    if exact_name_match:
        name_score = 0.50
        match_kind = "exact_primary"
    elif exact_alias_match:
        if mention.token_count == 1:
            # Check whether this single-token alias is just the surname of a multi-token label
            is_bare_surname = any(
                len(pk.split()) >= 2 and pk.split()[-1] == qkey for pk in primary_keys
            )
            if is_bare_surname:
                name_score = 0.28
                match_kind = "single_token_surname"
            else:
                name_score = 0.46
                match_kind = "exact_alias"
        else:
            name_score = 0.47
            match_kind = "exact_alias"
    else:
        best_sim = 0.0
        subset_match = False
        surname_only = False
        for ak in alias_keys | primary_keys:
            if not ak:
                continue
            sim = _name_similarity(qkey, ak)
            if sim > best_sim:
                best_sim = sim
            a_tokens = _token_set(ak)
            if qtokens and a_tokens:
                if mention.token_count >= 2 and (qtokens <= a_tokens or a_tokens <= qtokens):
                    # Require at least 2 shared tokens (or all query tokens contained) so partial initials work.
                    overlap = len(qtokens & a_tokens)
                    if overlap >= 2 or (len(qtokens) == 2 and overlap == 2):
                        subset_match = True
                elif mention.token_count == 1 and qkey in ak.split():
                    surname_only = True

        if subset_match:
            name_score = 0.41
            match_kind = "token_subset"
        elif best_sim >= 0.88:
            name_score = 0.39
            match_kind = "fuzzy_high"
        elif best_sim >= 0.78:
            name_score = 0.31
            match_kind = "fuzzy_medium"
        elif surname_only:
            name_score = 0.25
            match_kind = "single_token_partial"
        elif best_sim >= 0.65:
            name_score = 0.20
            match_kind = "fuzzy_low"

    # Literary / author relevance score (0.0 to 0.25)
    is_literary = bool(signals.get("is_literary_or_author"))
    is_core_book = _is_core_book_author(signals)
    if is_core_book:
        literary_score = 0.25
    elif is_literary:
        literary_score = 0.19
    else:
        literary_score = 0.0

    # Life-date hint score (-0.35 to +0.20)
    date_score = 0.0
    hint_birth = hints.get("birth_year")
    hint_death = hints.get("death_year")
    cand_birth = signals.get("birth_year")
    cand_death = signals.get("death_year")
    if hint_birth is not None and cand_birth is not None:
        if abs(int(hint_birth) - int(cand_birth)) <= 1:
            date_score += 0.12
        else:
            date_score -= 0.25
    if hint_death is not None and cand_death is not None:
        if abs(int(hint_death) - int(cand_death)) <= 1:
            date_score += 0.10
        else:
            date_score -= 0.20

    # Prominence bonus (0.0 to 0.13)
    sitelinks = int(signals.get("sitelink_count") or 0)
    prominence_score = min(sitelinks / 120.0, 1.0) * 0.13

    # Cross-source authority bonus (0.0 to 0.07)
    ext_ids = signals.get("external_ids") or {}
    authority_bonus = 0.0
    if ext_ids.get("openlibrary"):
        authority_bonus += 0.04
    if ext_ids.get("viaf") or ext_ids.get("isni"):
        authority_bonus += 0.03

    total = max(0.0, min(1.0, name_score + literary_score + date_score + prominence_score + authority_bonus))
    meta = {
        "match_kind": match_kind,
        "exact_primary_mononym": exact_primary_mononym,
        "exact_alias_match": exact_alias_match,
        "is_literary": is_literary,
        "is_core_book": is_core_book,
        "sitelinks": sitelinks,
    }
    return round(total, 4), meta


def _years_compatible(y1: int | None, y2: int | None, tolerance: int = 3) -> bool:
    if y1 is None or y2 is None:
        return True
    return abs(int(y1) - int(y2)) <= tolerance


def _score_openlibrary_doc(
    query_name: str,
    doc: Mapping[str, Any],
    *,
    target_aliases: list[str] | None = None,
    birth_year: int | None = None,
    death_year: int | None = None,
) -> float:
    """Score an Open Library search doc for either cross-linking or fallback matching."""
    from src.sources._dates import parse_year_and_date

    qkeys = {fold_key(query_name)}
    for alias in target_aliases or []:
        fk = fold_key(alias)
        if fk:
            qkeys.add(fk)
    qkeys.discard("")

    doc_names = [str(doc.get("name") or "")] + list(doc.get("alternate_names") or [])
    doc_keys = {fold_key(n) for n in doc_names if fold_key(n)}
    if not doc_keys:
        return 0.0

    # Exact key overlap
    if qkeys & doc_keys:
        name_score = 0.55
    else:
        best_sim = 0.0
        subset = False
        primary_q = fold_key(query_name)
        q_toks = _token_set(primary_q)
        for dk in doc_keys:
            sim = _name_similarity(primary_q, dk)
            if sim > best_sim:
                best_sim = sim
            d_toks = _token_set(dk)
            if len(q_toks) >= 2 and (q_toks <= d_toks or d_toks <= q_toks) and len(q_toks & d_toks) >= 2:
                subset = True
        if subset:
            name_score = 0.44
        elif best_sim >= 0.85:
            name_score = 0.40
        elif best_sim >= 0.72:
            name_score = 0.28
        else:
            name_score = 0.0

    if name_score == 0.0:
        return 0.0

    # Date compatibility check
    doc_birth, _ = parse_year_and_date(doc.get("birth_date"))
    doc_death, _ = parse_year_and_date(doc.get("death_date"))
    date_adj = 0.0
    if birth_year is not None and doc_birth is not None:
        if _years_compatible(birth_year, doc_birth, tolerance=2):
            date_adj += 0.20
        else:
            date_adj -= 0.40
    if death_year is not None and doc_death is not None:
        if _years_compatible(death_year, doc_death, tolerance=2):
            date_adj += 0.10
        else:
            date_adj -= 0.30

    works = int(doc.get("work_count") or 0)
    work_bonus = min(works / 50.0, 1.0) * 0.15 if works > 0 else 0.0
    return round(max(0.0, min(1.0, name_score + date_adj + work_bonus)), 4)


class AuthorResolver:
    """Orchestrates incremental local lookup, 3-source fetching, and entity disambiguation."""

    def __init__(
        self,
        wikidata: WikidataClient,
        openlibrary: OpenLibraryClient,
        wikipedia: WikipediaClient,
        coordinator: Coordinator | None = None,
        repo: AuthorLookupStore | None = None,
    ) -> None:
        self.wikidata = wikidata
        self.openlibrary = openlibrary
        self.wikipedia = wikipedia
        self.coordinator: Coordinator = coordinator or NoOpCoordinator()
        self.repo = repo

    def resolve_local(
        self,
        mention: NormalizedMention,
        known_keys: Mapping[str, str] | None = None,
    ) -> ResolutionDecision | None:
        """Fast O(1) resolution against in-memory index, optional Redis, or Postgres."""
        if mention.is_non_person:
            return ResolutionDecision(
                mention=mention,
                status="non_person",
                match_method=f"non_person_{mention.non_person_reason or 'filtered'}",
                confidence=1.0,
            )

        norm_key = mention.normalized_key
        if not norm_key:
            return ResolutionDecision(
                mention=mention,
                status="non_person",
                match_method="non_person_blank_row",
                confidence=1.0,
            )

        # Do not blindly short-circuit via name-only local lookup when the mention carries
        # explicit disambiguating life-date hints (e.g. "Dumas, Alexandre, 1802-1870").
        hints = mention.extracted_hints or {}
        if hints.get("birth_year") is not None or hints.get("death_year") is not None:
            return None

        # 1. In-memory alias index hit
        if known_keys and norm_key in known_keys:
            return ResolutionDecision(
                mention=mention,
                status="matched",
                match_method="local_alias_hit",
                confidence=1.0,
                matched_author_id=known_keys[norm_key],
            )

        # 2. Optional Redis hot alias cache hit
        cached_id = self.coordinator.get_cached_author_id(norm_key)
        if cached_id:
            return ResolutionDecision(
                mention=mention,
                status="matched",
                match_method="redis_cache_hit",
                confidence=1.0,
                matched_author_id=cached_id,
            )

        # 3. Postgres GIN index lookup fallback
        if self.repo is not None:
            pg_id = self.repo.find_author_by_norm_key(norm_key)
            if pg_id:
                self.coordinator.set_cached_author_id([norm_key], pg_id)
                return ResolutionDecision(
                    mention=mention,
                    status="matched",
                    match_method="db_alias_hit",
                    confidence=1.0,
                    matched_author_id=pg_id,
                )

        return None

    def resolve_external(
        self,
        mention: NormalizedMention,
        known_keys: Mapping[str, str] | None = None,
    ) -> ResolutionDecision:
        """Resolve a mention against Wikidata, Open Library, and Wikipedia.

        Protected by the optional Redis singleflight lock (no-op when Redis is disabled).
        """
        if mention.is_non_person:
            return ResolutionDecision(
                mention=mention,
                status="non_person",
                match_method=f"non_person_{mention.non_person_reason or 'filtered'}",
                confidence=1.0,
            )

        with self.coordinator.acquire_key_lock(mention.normalized_key):
            # Re-check local/Redis cache inside the singleflight lock.
            local_hit = self.resolve_local(mention, known_keys=known_keys)
            if local_hit is not None:
                return local_hit

            return self._resolve_via_sources(mention)

    def _resolve_via_sources(self, mention: NormalizedMention) -> ResolutionDecision:
        # 1. Search Wikidata and batch-fetch full entities for all candidate QIDs.
        wd_hits = self.wikidata.search_candidates(mention.query_name, limit=7)
        qids = [h["qid"] for h in wd_hits if h.get("qid")]
        entities_by_qid = self.wikidata.fetch_entities(qids) if qids else {}

        has_name_or_disambig_hit = False
        scored_candidates: list[tuple[float, dict[str, Any], dict[str, Any], dict[str, Any]]] = []
        non_book_prominent_hit: tuple[dict[str, Any], dict[str, Any]] | None = None

        for hit in wd_hits:
            qid = hit.get("qid")
            entity = entities_by_qid.get(qid) if qid else None
            if not entity:
                continue
            signals = self.wikidata.extract_entity_signals(entity)
            if signals.get("is_family_or_given_name"):
                has_name_or_disambig_hit = True
                continue
            if not _is_valid_author_entity(signals):
                continue

            score, meta = _score_wikidata_candidate(mention, signals)
            if mention.token_count == 1 and not meta["is_core_book"] and meta["sitelinks"] >= 40:
                if non_book_prominent_hit is None:
                    non_book_prominent_hit = (entity, signals)
            scored_candidates.append((score, entity, signals, meta))

        scored_candidates.sort(key=lambda item: (item[0], item[3]["sitelinks"]), reverse=True)

        # Build compact candidate summaries for audit/ambiguity trail.
        candidate_summaries: list[CandidateSummary] = [
            CandidateSummary(
                source_name="wikidata",
                entity_id=sig["qid"],
                label=sig.get("label_en") or sig.get("label_es") or sig["qid"],
                description=sig.get("description_en") or sig.get("description_es"),
                score=sc,
                sitelinks=meta["sitelinks"],
            )
            for sc, _ent, sig, meta in scored_candidates[:5]
        ]

        # 2. Evaluate single-token ambiguity guardrails BEFORE selecting a winner.
        if mention.token_count == 1:
            ambiguity_decision = self._check_single_token_ambiguity(
                mention=mention,
                scored_candidates=scored_candidates,
                has_name_or_disambig_hit=has_name_or_disambig_hit,
                non_book_prominent_hit=non_book_prominent_hit,
                candidate_summaries=candidate_summaries,
            )
            if ambiguity_decision is not None:
                return ambiguity_decision

        # 3. Evaluate multi-token ambiguity guardrail (close prominent homonyms without date disambiguation).
        if len(scored_candidates) >= 2 and mention.token_count >= 2:
            top_sc, _top_ent, top_sig, top_meta = scored_candidates[0]
            sec_sc, _sec_ent, sec_sig, sec_meta = scored_candidates[1]
            has_date_hint = bool(
                (mention.extracted_hints or {}).get("birth_year")
                or (mention.extracted_hints or {}).get("death_year")
            )
            # Only flag close multi-token homonyms when #1 does NOT uniquely win via exact primary label
            # over a merely secondary/alias match (e.g., "Tom Wolfe" exact label beats "Thomas Wolfe" alias).
            top_exact_over_alias = (
                top_meta["match_kind"] == "exact_primary"
                and sec_meta["match_kind"] != "exact_primary"
            )
            if (
                not has_date_hint
                and not top_exact_over_alias
                and top_sc >= MIN_MATCH_CONFIDENCE
                and (top_sc - sec_sc) < AMBIGUOUS_MULTI_TOKEN_MARGIN
                and top_meta["is_literary"]
                and sec_meta["is_literary"]
                and top_meta["sitelinks"] >= 25
                and sec_meta["sitelinks"] >= 25
                and top_sig["qid"] != sec_sig["qid"]
            ):
                return ResolutionDecision(
                    mention=mention,
                    status="ambiguous",
                    match_method="ambiguous_homonyms",
                    confidence=top_sc,
                    candidates=candidate_summaries,
                )

        # 4. If Wikidata found a strong author candidate, enrich across all 3 sources!
        if scored_candidates and scored_candidates[0][0] >= MIN_MATCH_CONFIDENCE:
            top_score, top_entity, top_signals, _top_meta = scored_candidates[0]
            return self._enrich_from_wikidata_anchor(
                mention=mention,
                entity=top_entity,
                signals=top_signals,
                confidence=top_score,
                candidates=candidate_summaries,
            )

        # 5. Fallback: search Open Library directly when Wikidata missed or scored below threshold.
        return self._resolve_openlibrary_fallback(
            mention=mention,
            prior_candidates=candidate_summaries,
        )

    def _check_single_token_ambiguity(
        self,
        *,
        mention: NormalizedMention,
        scored_candidates: list[tuple[float, dict[str, Any], dict[str, Any], dict[str, Any]]],
        has_name_or_disambig_hit: bool,
        non_book_prominent_hit: tuple[dict[str, Any], dict[str, Any]] | None,
        candidate_summaries: list[CandidateSummary],
    ) -> ResolutionDecision | None:
        """Distinguish true mononyms/pen names from ambiguous bare surnames or given names."""
        if not scored_candidates:
            return None

        top_score, _top_ent, top_sig, top_meta = scored_candidates[0]
        literary_cands = [c for c in scored_candidates if c[3]["is_literary"]]
        book_cands = [c for c in scored_candidates if c[3]["is_core_book"]]

        # Case A: Given name collision where a non-book celebrity (e.g. Rosalía the singer)
        # competes with a classic book author (e.g. Rosalía de Castro) or given-name entry.
        if (
            not top_meta["is_core_book"]
            and (has_name_or_disambig_hit or bool(book_cands))
            and not (top_sig.get("external_ids") or {}).get("openlibrary")
        ):
            ol_docs = self.openlibrary.search_authors(mention.query_name, limit=5)
            ol_summaries = [
                CandidateSummary(
                    source_name="openlibrary",
                    entity_id=d["key"],
                    label=d.get("name") or d["key"],
                    description=d.get("top_work"),
                    score=0.5,
                    work_count=d.get("work_count"),
                )
                for d in ol_docs[:3]
                if (d.get("work_count") or 0) >= 5
            ]
            return ResolutionDecision(
                mention=mention,
                status="ambiguous",
                match_method="ambiguous_single_token_non_book",
                confidence=round(top_score * 0.6, 3),
                candidates=(candidate_summaries + ol_summaries)[:6],
            )

        # Case B: Exact primary mononym or explicit P742 pseudonym (e.g., Voltaire, Molière,
        # Homer, Clarín, Azorín, Dante, Rumi, Colette, Stendhal, Morrissey, Madonna).
        if top_meta["exact_primary_mononym"] and top_meta["is_literary"]:
            # Only flag ambiguous if a SECOND literary author also matches the exact primary mononym
            # with comparable prominence.
            exact_competing = [
                c
                for c in literary_cands[1:]
                if c[3]["exact_primary_mononym"]
                and (c[3]["sitelinks"] >= max(20, int(top_meta["sitelinks"] * 0.25)))
            ]
            if not exact_competing:
                # Special check: if top candidate is NOT a core book author AND has a given-name hit
                # AND another prominent book author matches on Open Library (e.g. "Rosalía").
                if not top_meta["is_core_book"] and has_name_or_disambig_hit:
                    return ResolutionDecision(
                        mention=mention,
                        status="ambiguous",
                        match_method="ambiguous_single_token_given_name",
                        confidence=round(top_score * 0.6, 3),
                        candidates=candidate_summaries,
                    )
                return None  # Clear mononym -> allow match!

        # Case C: Single token is NOT an exact primary mononym (e.g. "Brontë", "Shelley",
        # "Machado", "Guillén", "Goytisolo", "Dostoyevsky", "Dante", "Gabo").
        # Allow universally dominant classical/literary icons (e.g., Dante Alighieri 273 vs 85,
        # Fyodor Dostoyevsky 258 vs 10) when #1 has >= 200 sitelinks and >= 3x prominence over #2.
        if len(literary_cands) >= 2:
            top_links = max(literary_cands[0][3]["sitelinks"], 1)
            sec_links = literary_cands[1][3]["sitelinks"]
            is_dominant_icon = top_links >= 200 and (top_links / max(sec_links, 1)) >= 3.0
            if not is_dominant_icon and sec_links >= 15 and (sec_links / top_links) >= 0.18:
                return ResolutionDecision(
                    mention=mention,
                    status="ambiguous",
                    match_method="ambiguous_single_token_surname",
                    confidence=round(top_score * 0.65, 3),
                    candidates=candidate_summaries,
                )
            if is_dominant_icon:
                return None

        # Also cross-check Open Library when single token isn't an exact mononym (or has family/given-name hit):
        # e.g., searching "Brontë" or "Shelley" or "Machado" or "Guillén" or "Goytisolo" returns
        # multiple distinct prolific authors on Open Library!
        if not top_meta["exact_primary_mononym"] or has_name_or_disambig_hit:
            ol_docs = self.openlibrary.search_authors(mention.query_name, limit=6)
            qtok = mention.normalized_key
            # Group prominent Open Library authors by distinct full normalized name (ignoring minor spelling dupes)
            prominent_distinct: dict[str, dict[str, Any]] = {}
            for d in ol_docs:
                wc = int(d.get("work_count") or 0)
                dname = str(d.get("name") or "").strip()
                dkey = fold_key(dname)
                if not dkey or wc < 15:
                    continue
                dtoks = dkey.split()
                if qtok in dtoks and len(dtoks) >= 2:
                    # Distinct first token indicates distinct people (e.g., Mary Shelley vs Percy Shelley;
                    # Charlotte Brontë vs Emily Brontë; Antonio Machado vs Machado de Assis).
                    person_sig = dtoks[0] if dtoks[0] != qtok else dtoks[-1]
                    if person_sig not in prominent_distinct or wc > int(prominent_distinct[person_sig].get("work_count") or 0):
                        prominent_distinct[person_sig] = d

            if len(prominent_distinct) >= 2:
                sorted_ol = sorted(
                    prominent_distinct.values(),
                    key=lambda x: int(x.get("work_count") or 0),
                    reverse=True,
                )
                top_wc = max(int(sorted_ol[0].get("work_count") or 0), 1)
                sec_wc = int(sorted_ol[1].get("work_count") or 0)
                # Guard: if #1 has >= 12x more works than #2 and top Wikidata hit is a famous exact nickname/alias
                # (like "Gabo" -> Q5878 or "Dostoyevsky" -> Q991), do not falsely block.
                if (sec_wc / top_wc) >= 0.15 and sec_wc >= 20:
                    ol_summaries = [
                        CandidateSummary(
                            source_name="openlibrary",
                            entity_id=d["key"],
                            label=d.get("name") or d["key"],
                            description=d.get("top_work"),
                            score=0.5,
                            work_count=d.get("work_count"),
                        )
                        for d in sorted_ol[:4]
                    ]
                    return ResolutionDecision(
                        mention=mention,
                        status="ambiguous",
                        match_method="ambiguous_single_token_multi_author",
                        confidence=round(top_score * 0.6, 3),
                        candidates=(candidate_summaries[:3] + ol_summaries)[:6],
                    )

        return None

    def _enrich_from_wikidata_anchor(
        self,
        *,
        mention: NormalizedMention,
        entity: dict[str, Any],
        signals: Mapping[str, Any],
        confidence: float,
        candidates: list[CandidateSummary],
    ) -> ResolutionDecision:
        """Build 3-source observations anchored by a winning Wikidata entity."""
        observations: list[SourceObservation] = []

        # Source 1: Wikidata
        wd_obs = self.wikidata.build_observation(entity)
        observations.append(wd_obs)

        canonical_name = (
            wd_obs.claimed_name
            or signals.get("label_en")
            or signals.get("label_es")
            or mention.query_name
        )
        wd_aliases = list(signals.get("all_aliases") or [])

        # Source 2: Open Library (cross-linked via P648 first, validated search second)
        ol_obs = self._fetch_openlibrary_observation(
            query_name=canonical_name,
            known_olid=wd_obs.external_ids.get("openlibrary"),
            known_qid=wd_obs.external_ids.get("wikidata"),
            target_aliases=wd_aliases,
            birth_year=wd_obs.birth_year,
            death_year=wd_obs.death_year,
        )
        if ol_obs is not None:
            observations.append(ol_obs)

        # Source 3: Wikipedia (EN preferred, ES fallback — linked via Wikidata sitelinks)
        wp_obs = self._fetch_wikipedia_observation(
            enwiki_title=signals.get("enwiki_title"),
            eswiki_title=signals.get("eswiki_title"),
            ol_ext_ids=ol_obs.external_ids if ol_obs else {},
            fallback_query=canonical_name,
        )
        if wp_obs is not None:
            observations.append(wp_obs)

        # Merge external IDs across all observations
        merged_ext_ids: dict[str, str] = {}
        for obs in observations:
            for k, v in obs.external_ids.items():
                if k and v and k not in merged_ext_ids:
                    merged_ext_ids[k] = v

        # Merge display aliases from all sources, but build the O(1) auto-matching index
        # (`safe_norm_keys`) only from high-trust identity fields (excluding Open Library's
        # noisy crowd-sourced `alternate_names` dump, which can mix distinct homonyms or house names).
        raw_alias_pool: list[str] = [canonical_name, mention.query_name, mention.cleaned_name]
        for obs in observations:
            if obs.claimed_name:
                raw_alias_pool.append(obs.claimed_name)
            raw_alias_pool.extend(obs.claimed_aliases)
        aliases, _ = deduplicate_aliases(raw_alias_pool)

        trusted_index_pool: list[str] = [canonical_name, mention.query_name]
        structured_names = signals.get("structured_identity_names")
        if structured_names:
            trusted_index_pool.extend(list(structured_names))
        else:
            trusted_index_pool.extend(wd_aliases)
        trusted_index_pool.extend(list(signals.get("pseudonyms") or []))
        trusted_index_pool.extend(list(signals.get("nicknames") or []))
        if isinstance(signals.get("birth_name"), str) and signals["birth_name"].strip():
            trusted_index_pool.append(signals["birth_name"].strip())
        if wp_obs and wp_obs.claimed_name:
            trusted_index_pool.append(wp_obs.claimed_name)
        if ol_obs and ol_obs.claimed_name:
            trusted_index_pool.append(ol_obs.claimed_name)

        primary_labels = [
            lbl
            for lbl in (signals.get("label_en"), signals.get("label_es"), canonical_name)
            if isinstance(lbl, str) and lbl.strip()
        ]
        safe_norm_keys = _filter_indexable_keys(
            trusted_index_pool,
            primary_labels=primary_labels,
            pseudonyms=list(signals.get("pseudonyms") or []) + list(signals.get("nicknames") or []),
            matched_query_key=mention.normalized_key,
        )

        # Check if any external ID already exists in Postgres -> cross-alias merge!
        existing_author_id = (
            self.repo.find_author_by_external_ids(merged_ext_ids)
            if self.repo is not None and merged_ext_ids
            else None
        )
        if existing_author_id:
            match_method = "external_id_merge"
        elif len(observations) >= 2:
            match_method = "multi_source_confirmed"
        else:
            match_method = "single_source_wikidata"

        # Slightly boost confidence when corroborated by multiple independent sources
        final_conf = min(1.0, round(confidence + (0.04 * (len(observations) - 1)), 3))

        return ResolutionDecision(
            mention=mention,
            status="matched",
            match_method=match_method,
            confidence=final_conf,
            canonical_name=canonical_name,
            aliases=aliases,
            normalized_keys=safe_norm_keys,
            external_ids=merged_ext_ids,
            observations=observations,
            candidates=candidates[:3],
            matched_author_id=existing_author_id,
        )

    def _fetch_openlibrary_observation(
        self,
        *,
        query_name: str,
        known_olid: str | None,
        known_qid: str | None,
        target_aliases: list[str],
        birth_year: int | None,
        death_year: int | None,
    ) -> SourceObservation | None:
        """Fetch Open Library observation using Wikidata P648 link first, then validated search."""
        olid = normalize_olid(known_olid)
        search_doc: dict[str, Any] | None = None
        detail: dict[str, Any] | None = None

        if olid:
            detail = self.openlibrary.fetch_author_detail(olid)
            # Also query search endpoint briefly so we capture work_count, top_work, top_subjects.
            docs = self.openlibrary.search_authors(query_name, limit=5)
            for d in docs:
                if normalize_olid(d.get("key")) == olid:
                    search_doc = d
                    break
            # If P648 redirected to a new OLID, try matching the redirected key too.
            if search_doc is None and detail is not None:
                resolved_olid = normalize_olid(detail.get("key"))
                for d in docs:
                    if normalize_olid(d.get("key")) == resolved_olid:
                        search_doc = d
                        break
            return self.openlibrary.build_observation(detail=detail, search_doc=search_doc)

        # No P648 on Wikidata -> search Open Library and validate match carefully.
        docs = self.openlibrary.search_authors(query_name, limit=5)
        best_doc: dict[str, Any] | None = None
        best_score = 0.0
        for d in docs:
            sc = _score_openlibrary_doc(
                query_name,
                d,
                target_aliases=target_aliases,
                birth_year=birth_year,
                death_year=death_year,
            )
            if sc > best_score:
                best_score = sc
                best_doc = d

        if best_doc is None or best_score < 0.50:
            return None

        detail = self.openlibrary.fetch_author_detail(best_doc["key"])
        # Cross-check remote_ids.wikidata if present to prevent linking to a wrong homonym!
        if detail and known_qid:
            remote_ids = detail.get("remote_ids") if isinstance(detail.get("remote_ids"), dict) else {}
            ol_qid = str(remote_ids.get("wikidata") or "").strip().upper()
            if ol_qid and ol_qid != known_qid.upper():
                logger.debug(
                    "Skipping Open Library %s for %s: remote wikidata %s != %s",
                    best_doc["key"],
                    query_name,
                    ol_qid,
                    known_qid,
                )
                return None

        return self.openlibrary.build_observation(detail=detail, search_doc=best_doc)

    def _fetch_wikipedia_observation(
        self,
        *,
        enwiki_title: str | None,
        eswiki_title: str | None,
        ol_ext_ids: Mapping[str, str],
        fallback_query: str,
    ) -> SourceObservation | None:
        """Fetch Wikipedia observation (EN primary, ES fallback)."""
        candidates_to_try: list[tuple[str, str]] = []
        if enwiki_title:
            candidates_to_try.append(("en", enwiki_title))
        if eswiki_title:
            candidates_to_try.append(("es", eswiki_title))
        if ol_ext_ids.get("wikipedia_en"):
            candidates_to_try.append(("en", ol_ext_ids["wikipedia_en"]))
        if ol_ext_ids.get("wikipedia_es"):
            candidates_to_try.append(("es", ol_ext_ids["wikipedia_es"]))

        seen_pairs: set[tuple[str, str]] = set()
        for lang, title in candidates_to_try:
            pair = (lang, title.strip())
            if not pair[1] or pair in seen_pairs:
                continue
            seen_pairs.add(pair)
            page = self.wikipedia.fetch_page(pair[1], lang=lang)
            if page is not None:
                obs = self.wikipedia.build_observation(page, lang=lang)
                if obs is not None:
                    return obs

        # Last-resort MediaWiki title search (only accept strong title match, never disambiguation).
        for lang in ("en", "es"):
            titles = self.wikipedia.search_title(fallback_query, lang=lang, limit=2)
            for title in titles:
                if _DISAMBIG_TITLE_RE.search(title):
                    continue
                if _name_similarity(fold_key(fallback_query), fold_key(title)) >= 0.85:
                    page = self.wikipedia.fetch_page(title, lang=lang)
                    if page is not None:
                        obs = self.wikipedia.build_observation(page, lang=lang)
                        if obs is not None:
                            return obs

        return None

    def _resolve_openlibrary_fallback(
        self,
        *,
        mention: NormalizedMention,
        prior_candidates: list[CandidateSummary],
    ) -> ResolutionDecision:
        """Fallback resolution via Open Library when Wikidata has no qualifying match."""
        hints = mention.extracted_hints or {}
        docs = self.openlibrary.search_authors(mention.query_name, limit=5)

        scored_docs: list[tuple[float, dict[str, Any]]] = []
        for d in docs:
            sc = _score_openlibrary_doc(
                mention.query_name,
                d,
                birth_year=hints.get("birth_year"),
                death_year=hints.get("death_year"),
            )
            if sc > 0:
                scored_docs.append((sc, d))

        scored_docs.sort(key=lambda item: (item[0], int(item[1].get("work_count") or 0)), reverse=True)

        ol_summaries = [
            CandidateSummary(
                source_name="openlibrary",
                entity_id=d["key"],
                label=d.get("name") or d["key"],
                description=d.get("top_work"),
                score=sc,
                work_count=d.get("work_count"),
            )
            for sc, d in scored_docs[:3]
        ]

        if not scored_docs or scored_docs[0][0] < 0.55:
            return ResolutionDecision(
                mention=mention,
                status="unresolved",
                match_method="no_confident_match",
                confidence=scored_docs[0][0] if scored_docs else 0.0,
                candidates=(prior_candidates[:3] + ol_summaries)[:5],
            )

        top_sc, top_doc = scored_docs[0]
        detail = self.openlibrary.fetch_author_detail(top_doc["key"])
        ol_obs = self.openlibrary.build_observation(detail=detail, search_doc=top_doc)
        if ol_obs is None:
            return ResolutionDecision(
                mention=mention,
                status="unresolved",
                match_method="openlibrary_fetch_empty",
                confidence=0.0,
                candidates=(prior_candidates[:3] + ol_summaries)[:5],
            )

        observations = [ol_obs]
        canonical_name = ol_obs.claimed_name or mention.query_name

        # If Open Library links back to Wikidata, opportunistically fetch Wikidata & Wikipedia too!
        linked_qid = ol_obs.external_ids.get("wikidata")
        if linked_qid:
            fetched = self.wikidata.fetch_entities([linked_qid])
            wd_ent = fetched.get(linked_qid)
            if wd_ent:
                wd_obs = self.wikidata.build_observation(wd_ent)
                observations.append(wd_obs)

        wp_obs = self._fetch_wikipedia_observation(
            enwiki_title=None,
            eswiki_title=None,
            ol_ext_ids=ol_obs.external_ids,
            fallback_query=canonical_name,
        )
        if wp_obs is not None:
            observations.append(wp_obs)

        merged_ext_ids: dict[str, str] = {}
        raw_aliases: list[str] = [canonical_name, mention.query_name, mention.cleaned_name]
        for obs in observations:
            for k, v in obs.external_ids.items():
                if k and v and k not in merged_ext_ids:
                    merged_ext_ids[k] = v
            if obs.claimed_name:
                raw_aliases.append(obs.claimed_name)
            raw_aliases.extend(obs.claimed_aliases)

        aliases, _ = deduplicate_aliases(raw_aliases)
        safe_norm_keys = _filter_indexable_keys(
            aliases,
            primary_labels=[canonical_name],
            pseudonyms=[],
            matched_query_key=mention.normalized_key,
        )

        existing_author_id = (
            self.repo.find_author_by_external_ids(merged_ext_ids)
            if self.repo is not None and merged_ext_ids
            else None
        )
        match_method = (
            "external_id_merge"
            if existing_author_id
            else ("multi_source_confirmed" if len(observations) >= 2 else "single_source_openlibrary")
        )

        return ResolutionDecision(
            mention=mention,
            status="matched",
            match_method=match_method,
            confidence=min(0.95, round(top_sc + 0.04 * (len(observations) - 1), 3)),
            canonical_name=canonical_name,
            aliases=aliases,
            normalized_keys=safe_norm_keys,
            external_ids=merged_ext_ids,
            observations=observations,
            candidates=ol_summaries,
            matched_author_id=existing_author_id,
        )
