"""Wikidata MediaWiki API client for author search, entity retrieval, and signal extraction."""

from __future__ import annotations

import json
import logging
import os
from pathlib import Path
import re
import tempfile
import threading
import time
from typing import Any

from src.http_client import CachedHttpClient
from src.models import SourceObservation
from src.normalize import deduplicate_aliases
from src.sources._dates import parse_wikidata_time

logger = logging.getLogger(__name__)

WIKIDATA_API_URL = "https://www.wikidata.org/w/api.php"
WIKIDATA_ENTITY_LANGUAGES = "en|es|fr|de|pt|it|ru|ja|zh"
_COMPACT_LABEL_LANGUAGES: tuple[str, ...] = ("en", "es", "fr", "de", "pt", "it", "ru", "ja", "zh")
_COMPACT_DESC_LANGUAGES: tuple[str, ...] = ("en", "es")
_COMPACT_ALIAS_LANGUAGES: tuple[str, ...] = ("en", "es", "ru")

_ENTITY_BATCH_SIZE = 25
_LABEL_BATCH_SIZE = 50

# Instance-of (P31) QIDs
HUMAN_QID = "Q5"
NON_PERSON_NAME_OR_DISAMBIG_QIDS: frozenset[str] = frozenset(
    {
        "Q101352",    # family name
        "Q202444",    # given name
        "Q12308941",  # male given name
        "Q11879590",  # female given name
        "Q3409032",   # unisex given name
        "Q4167410",   # Wikimedia disambiguation page
        "Q22808320",  # Wikimedia human name disambiguation page
    }
)

# Occupation (P106) QIDs associated with book authors and literary figures
LITERARY_OCCUPATION_QIDS: frozenset[str] = frozenset(
    {
        "Q36180",     # writer
        "Q482980",    # author
        "Q6625963",   # novelist
        "Q49757",     # poet
        "Q214917",    # playwright
        "Q11774202",  # essayist
        "Q1930187",   # journalist
        "Q4964182",   # philosopher
        "Q201788",    # historian
        "Q15949613",  # short story writer
        "Q4853732",   # children's writer
        "Q18844224",  # science fiction writer
        "Q10297252",  # crime fiction writer
        "Q10862983",  # biographer
        "Q864380",    # biographer (variant)
        "Q28389",     # screenwriter
        "Q333634",    # translator
        "Q4263842",   # literary critic
        "Q13570226",  # literary historian
        "Q17167049",  # literary scholar
        "Q12859263",  # orator
        "Q3745071",   # science writer
        "Q1607826",   # editor
        "Q715301",    # comics creator
        "Q11892507",  # comics writer
        "Q753110",    # songwriter
        "Q822146",    # lyricist
        "Q18814623",  # autobiographer
        "Q18939491",  # diarist
        "Q1234713",   # theologian
        "Q191633",    # mangaka
        "Q487596",    # dramaturge
        "Q1086863",   # columnist
        "Q12144794",  # prose writer
        "Q19509201",  # fiction writer
        "Q11774156",  # memoirist
        "Q15980158",  # non-fiction writer
        "Q16323111",  # fantasy writer
        "Q11774891",  # satirist
        "Q12362622",  # philologist
    }
)

_LITERARY_DESC_RE = re.compile(
    r"\b("
    r"writer|author|novelist|poet|playwright|philosopher|historian|essayist|"
    r"journalist|dramatist|biographer|songwriter|lyricist|screenwriter|"
    r"translator|critic|theologian|chronicler|satirist|fabulist|storyteller|"
    r"memoirist|columnist|mangaka|literary|"
    r"escritor|escritora|autor|autora|novelista|poeta|poetisa|dramaturgo|"
    r"dramaturga|fil[oó]sofo|fil[oó]sofa|historiador|historiadora|ensayista|"
    r"periodista|cronista|traductor|traductora|cantautor|cantautora|guionista|"
    r"te[oó]logo|te[oó]loga"
    r")\b",
    re.IGNORECASE,
)

# Claims retained in compact raw_payload to keep Postgres JSONB lightweight.
_COMPACT_CLAIM_PROPS: tuple[str, ...] = (
    "P31",
    "P27",
    "P106",
    "P1412",
    "P6886",
    "P103",
    "P166",
    "P569",
    "P570",
    "P742",
    "P1449",
    "P1477",
    "P1559",
    "P648",
    "P214",
    "P213",
)

_QID_RE = re.compile(r"^Q\d+$")
_RANK_ORDER = {"preferred": 0, "normal": 1}


def _ordered_valid_statements(entity: dict[str, Any], prop: str) -> list[dict[str, Any]]:
    """Return non-deprecated statements for a property, ordered preferred-first."""
    claims = entity.get("claims")
    if not isinstance(claims, dict):
        return []
    raw_statements = claims.get(prop)
    if not isinstance(raw_statements, list):
        return []

    valid: list[tuple[int, int, dict[str, Any]]] = []
    for idx, stmt in enumerate(raw_statements):
        if not isinstance(stmt, dict):
            continue
        rank = stmt.get("rank", "normal")
        if rank == "deprecated":
            continue
        mainsnak = stmt.get("mainsnak")
        if not isinstance(mainsnak, dict):
            continue
        if mainsnak.get("snaktype", "value") != "value":
            continue
        if "datavalue" not in mainsnak:
            continue
        valid.append((_RANK_ORDER.get(rank, 1), idx, stmt))

    valid.sort(key=lambda item: (item[0], item[1]))
    return [stmt for _, _, stmt in valid]


def _extract_item_qids(entity: dict[str, Any], prop: str) -> list[str]:
    """Extract deduplicated QID values from wikibase-entityid claims."""
    qids: list[str] = []
    seen: set[str] = set()
    for stmt in _ordered_valid_statements(entity, prop):
        datavalue = stmt["mainsnak"].get("datavalue") or {}
        val = datavalue.get("value")
        qid: str | None = None
        if isinstance(val, dict):
            qid = val.get("id")
        elif isinstance(val, str):
            qid = val
        if isinstance(qid, str) and _QID_RE.match(qid) and qid not in seen:
            seen.add(qid)
            qids.append(qid)
    return qids


def _extract_strings(entity: dict[str, Any], prop: str) -> list[str]:
    """Extract deduplicated string or monolingualtext values from claims."""
    values: list[str] = []
    seen: set[str] = set()
    for stmt in _ordered_valid_statements(entity, prop):
        datavalue = stmt["mainsnak"].get("datavalue") or {}
        val = datavalue.get("value")
        text: str | None = None
        if isinstance(val, str):
            text = val.strip()
        elif isinstance(val, dict) and isinstance(val.get("text"), str):
            text = val["text"].strip()
        if text and text not in seen:
            seen.add(text)
            values.append(text)
    return values


def _extract_best_time(entity: dict[str, Any], prop: str) -> tuple[int | None, str | None]:
    """Extract the highest-ranked, most precise valid date from a time property (P569/P570)."""
    statements = _ordered_valid_statements(entity, prop)
    if not statements:
        return None, None

    best_rank = _RANK_ORDER.get(statements[0].get("rank", "normal"), 1)
    best_precision = -1
    best_result: tuple[int | None, str | None] = (None, None)

    for stmt in statements:
        rank_val = _RANK_ORDER.get(stmt.get("rank", "normal"), 1)
        if rank_val > best_rank and best_result[0] is not None:
            break

        datavalue = stmt["mainsnak"].get("datavalue") or {}
        val = datavalue.get("value")
        if not isinstance(val, dict):
            continue
        time_str = val.get("time")
        precision = val.get("precision")
        if not isinstance(precision, int):
            precision = None

        year, date_str = parse_wikidata_time(time_str, precision=precision)
        if year is None:
            continue

        eff_precision = precision if precision is not None else (len(date_str or "") + 5)
        if best_result[0] is None or eff_precision > best_precision:
            best_precision = eff_precision
            best_result = (year, date_str)

    return best_result


def _extract_lang_value(mapping: Any, lang: str) -> str | None:
    if not isinstance(mapping, dict):
        return None
    entry = mapping.get(lang)
    if isinstance(entry, dict):
        val = entry.get("value")
        if isinstance(val, str) and val.strip():
            return val.strip()
    elif isinstance(entry, str) and entry.strip():
        return entry.strip()
    return None


def _extract_lang_aliases(entity: dict[str, Any], lang: str) -> list[str]:
    aliases = entity.get("aliases")
    if not isinstance(aliases, dict):
        return []
    entries = aliases.get(lang)
    if not isinstance(entries, list):
        return []
    out: list[str] = []
    for entry in entries:
        if isinstance(entry, dict) and isinstance(entry.get("value"), str):
            text = entry["value"].strip()
            if text:
                out.append(text)
        elif isinstance(entry, str) and entry.strip():
            out.append(entry.strip())
    return out


def _compact_entity_payload(entity: dict[str, Any]) -> dict[str, Any]:
    """Build a compact JSONB-friendly slice of a raw Wikidata entity payload."""
    labels_in = entity.get("labels") if isinstance(entity.get("labels"), dict) else {}
    descs_in = entity.get("descriptions") if isinstance(entity.get("descriptions"), dict) else {}
    aliases_in = entity.get("aliases") if isinstance(entity.get("aliases"), dict) else {}
    sitelinks_in = entity.get("sitelinks") if isinstance(entity.get("sitelinks"), dict) else {}
    claims_in = entity.get("claims") if isinstance(entity.get("claims"), dict) else {}

    compact_labels = {
        lang: labels_in[lang]
        for lang in _COMPACT_LABEL_LANGUAGES
        if lang in labels_in
    }
    compact_descs = {
        lang: descs_in[lang]
        for lang in _COMPACT_DESC_LANGUAGES
        if lang in descs_in
    }
    compact_aliases = {
        lang: aliases_in[lang]
        for lang in _COMPACT_ALIAS_LANGUAGES
        if lang in aliases_in
    }
    compact_sitelinks = {
        site: sitelinks_in[site]
        for site in ("enwiki", "eswiki")
        if site in sitelinks_in
    }

    compact_claims: dict[str, list[dict[str, Any]]] = {}
    for prop in _COMPACT_CLAIM_PROPS:
        stmts = claims_in.get(prop)
        if not isinstance(stmts, list):
            continue
        slim_stmts: list[dict[str, Any]] = []
        for stmt in stmts:
            if not isinstance(stmt, dict) or stmt.get("rank") == "deprecated":
                continue
            slim_stmts.append(
                {
                    "rank": stmt.get("rank", "normal"),
                    "mainsnak": stmt.get("mainsnak"),
                }
            )
        if slim_stmts:
            compact_claims[prop] = slim_stmts

    return {
        "id": entity.get("id"),
        "type": entity.get("type", "item"),
        "labels": compact_labels,
        "descriptions": compact_descs,
        "aliases": compact_aliases,
        "sitelinks": compact_sitelinks,
        "sitelink_count": len(sitelinks_in),
        "claims": compact_claims,
    }


def _dedupe_preserve_order(items: list[str]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for item in items:
        if item and item not in seen:
            seen.add(item)
            out.append(item)
    return out


class WikidataClient:
    """Client for Wikidata ``wbsearchentities`` and ``wbgetentities`` APIs."""

    def __init__(self, http_client: CachedHttpClient) -> None:
        self.http_client = http_client
        self._lock = threading.Lock()
        self._disk_lock = threading.Lock()
        self._entity_cache: dict[str, dict[str, Any]] = {}
        self._label_cache: dict[str, str] = {}
        self._label_disk_path = self._resolve_label_disk_path()
        self._load_label_disk_cache()

    def _resolve_label_disk_path(self) -> Path | None:
        cache_dir = getattr(self.http_client, "cache_dir", None)
        if isinstance(cache_dir, (Path, str)) and str(cache_dir):
            return Path(cache_dir) / "wikidata" / "_qid_labels.json"
        return None

    def _load_label_disk_cache(self) -> None:
        path = self._label_disk_path
        if path is None:
            return
        with self._disk_lock:
            if not path.is_file():
                return
            try:
                with path.open("r", encoding="utf-8") as fh:
                    data = json.load(fh)
            except (OSError, json.JSONDecodeError) as exc:
                logger.warning("Ignoring unreadable Wikidata label cache %s: %s", path, exc)
                return
        if isinstance(data, dict):
            with self._lock:
                for k, v in data.items():
                    if isinstance(k, str) and isinstance(v, str):
                        self._label_cache.setdefault(k, v)

    def _save_label_disk_cache(self) -> None:
        path = self._label_disk_path
        if path is None or getattr(self.http_client, "offline_only", False):
            return
        with self._disk_lock:
            with self._lock:
                snapshot = dict(self._label_cache)
            try:
                path.parent.mkdir(parents=True, exist_ok=True)
                tmp_path: str | None = None
                try:
                    with tempfile.NamedTemporaryFile(
                        mode="w",
                        encoding="utf-8",
                        dir=path.parent,
                        prefix=f".{path.stem}.",
                        suffix=".tmp",
                        delete=False,
                    ) as tmp_file:
                        tmp_path = tmp_file.name
                        json.dump(snapshot, tmp_file, ensure_ascii=False, sort_keys=True)
                        tmp_file.flush()
                    for attempt in range(3):
                        try:
                            os.replace(tmp_path, path)
                            tmp_path = None
                            break
                        except PermissionError:
                            if attempt == 2:
                                raise
                            time.sleep(0.01 * (attempt + 1))
                finally:
                    if tmp_path is not None and os.path.exists(tmp_path):
                        try:
                            os.unlink(tmp_path)
                        except OSError:
                            pass
            except OSError as exc:
                logger.debug("Could not persist Wikidata label cache %s: %s", path, exc)

    def search_candidates(
        self,
        query: str,
        languages: tuple[str, ...] = ("en", "es"),
        limit: int = 6,
    ) -> list[dict[str, Any]]:
        """Search Wikidata entities via ``wbsearchentities`` across EN and conditionally ES.

        Always queries the first language (default ``"en"``). Queries additional
        languages (e.g. ``"es"``) when the query contains non-ASCII characters or
        when the primary search returns fewer than 2 hits, deduplicating by QID
        while preserving order of first appearance.
        """
        cleaned_query = (query or "").strip()
        if not cleaned_query or not languages or limit <= 0:
            return []

        has_non_ascii = any(ord(ch) > 127 for ch in cleaned_query)
        candidates_by_qid: dict[str, dict[str, Any]] = {}
        qid_order: list[str] = []

        for idx, lang in enumerate(languages):
            if idx > 0 and not has_non_ascii and len(qid_order) >= 2:
                break

            payload = self.http_client.get_json(
                WIKIDATA_API_URL,
                params={
                    "action": "wbsearchentities",
                    "search": cleaned_query,
                    "language": lang,
                    "uselang": lang,
                    "type": "item",
                    "limit": limit,
                    "format": "json",
                },
                cache_namespace="wikidata",
            )
            if not isinstance(payload, dict):
                continue

            for hit in payload.get("search") or []:
                if not isinstance(hit, dict):
                    continue
                qid = hit.get("id")
                if not isinstance(qid, str) or not _QID_RE.match(qid):
                    continue

                label = str(hit.get("label") or "").strip()
                description = str(hit.get("description") or "").strip()
                match_obj = hit.get("match") if isinstance(hit.get("match"), dict) else {}
                match_text = str(match_obj.get("text") or "").strip()
                aliases = [
                    str(alias).strip()
                    for alias in (hit.get("aliases") or [])
                    if isinstance(alias, str) and alias.strip()
                ]

                if qid not in candidates_by_qid:
                    qid_order.append(qid)
                    candidates_by_qid[qid] = {
                        "qid": qid,
                        "label": label,
                        "description": description,
                        "match_text": match_text,
                        "aliases": _dedupe_preserve_order(aliases),
                    }
                else:
                    existing = candidates_by_qid[qid]
                    if not existing["label"] and label:
                        existing["label"] = label
                    if not existing["description"] and description:
                        existing["description"] = description
                    if not existing["match_text"] and match_text:
                        existing["match_text"] = match_text
                    if aliases:
                        existing["aliases"] = _dedupe_preserve_order(
                            existing["aliases"] + aliases
                        )

        return [candidates_by_qid[qid] for qid in qid_order]

    def _entity_disk_path(self, qid: str) -> Path | None:
        cache_dir = getattr(self.http_client, "cache_dir", None)
        if cache_dir is None:
            return None
        return Path(cache_dir) / "wikidata" / "entities" / f"{qid}.json"

    def _load_entity_from_disk(self, qid: str) -> dict[str, Any] | None:
        path = self._entity_disk_path(qid)
        if path is None or not path.exists():
            return None
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else None
        except (OSError, ValueError):
            return None

    def _save_entity_to_disk(self, qid: str, entity: dict[str, Any]) -> None:
        path = self._entity_disk_path(qid)
        if path is None:
            return
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            serialized = json.dumps(entity, ensure_ascii=False, separators=(",", ":"))
            fd, tmp_name = tempfile.mkstemp(prefix=f"{qid}.", suffix=".tmp", dir=str(path.parent))
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as tmp_file:
                    tmp_file.write(serialized)
                os.replace(tmp_name, path)
            finally:
                if os.path.exists(tmp_name):
                    try:
                        os.unlink(tmp_name)
                    except OSError:
                        pass
        except OSError as exc:
            logger.debug("Could not persist Wikidata entity %s to disk: %s", qid, exc)

    def fetch_entities(self, qids: list[str]) -> dict[str, dict[str, Any]]:
        """Fetch full Wikidata entities in sorted batches with per-QID memory + disk caching."""
        cleaned_qids = _dedupe_preserve_order(
            [str(q).strip().upper() for q in qids if isinstance(q, str) and _QID_RE.match(q.strip().upper())]
        )
        if not cleaned_qids:
            return {}

        missing: list[str] = []
        with self._lock:
            for q in cleaned_qids:
                if q in self._entity_cache:
                    continue
                disk_ent = self._load_entity_from_disk(q)
                if disk_ent is not None:
                    self._entity_cache[q] = disk_ent
                else:
                    missing.append(q)
        missing.sort()

        for start in range(0, len(missing), _ENTITY_BATCH_SIZE):
            batch = missing[start : start + _ENTITY_BATCH_SIZE]
            payload = self.http_client.get_json(
                WIKIDATA_API_URL,
                params={
                    "action": "wbgetentities",
                    "ids": "|".join(batch),
                    "props": "labels|descriptions|aliases|claims|sitelinks",
                    "languages": WIKIDATA_ENTITY_LANGUAGES,
                    "format": "json",
                },
                cache_namespace="wikidata",
            )
            if not isinstance(payload, dict):
                continue

            entities = payload.get("entities")
            if not isinstance(entities, dict):
                continue

            to_persist: list[tuple[str, dict[str, Any]]] = []
            with self._lock:
                for key_qid, entity in entities.items():
                    if not isinstance(entity, dict) or "missing" in entity:
                        continue
                    canonical_id = entity.get("id") or key_qid
                    self._entity_cache[key_qid] = entity
                    to_persist.append((key_qid, entity))
                    if isinstance(canonical_id, str) and canonical_id and canonical_id != key_qid:
                        self._entity_cache[canonical_id] = entity
                        to_persist.append((canonical_id, entity))
                    label = _extract_lang_value(entity.get("labels"), "en") or _extract_lang_value(
                        entity.get("labels"), "es"
                    )
                    if label:
                        self._label_cache.setdefault(key_qid, label)
                        if isinstance(canonical_id, str) and canonical_id:
                            self._label_cache.setdefault(canonical_id, label)
            for persist_qid, persist_ent in to_persist:
                self._save_entity_to_disk(persist_qid, persist_ent)

        with self._lock:
            return {q: self._entity_cache[q] for q in cleaned_qids if q in self._entity_cache}

    def resolve_qid_labels(self, qids: list[str]) -> dict[str, str]:
        """Resolve human-readable EN/ES labels for property QIDs with in-memory + disk caching."""
        cleaned_qids = _dedupe_preserve_order(
            [str(q).strip().upper() for q in qids if isinstance(q, str) and _QID_RE.match(q.strip().upper())]
        )
        if not cleaned_qids:
            return {}

        missing: list[str] = []
        with self._lock:
            for qid in cleaned_qids:
                if qid in self._label_cache:
                    continue
                cached_entity = self._entity_cache.get(qid)
                if cached_entity is not None:
                    label = _extract_lang_value(
                        cached_entity.get("labels"), "en"
                    ) or _extract_lang_value(cached_entity.get("labels"), "es")
                    if label:
                        self._label_cache[qid] = label
                        continue
                missing.append(qid)

        new_labels_added = False
        missing_sorted = sorted(missing)
        for start in range(0, len(missing_sorted), _LABEL_BATCH_SIZE):
            batch = missing_sorted[start : start + _LABEL_BATCH_SIZE]
            payload = self.http_client.get_json(
                WIKIDATA_API_URL,
                params={
                    "action": "wbgetentities",
                    "ids": "|".join(batch),
                    "props": "labels",
                    "languages": "en|es",
                    "format": "json",
                },
                cache_namespace="wikidata",
            )
            if not isinstance(payload, dict):
                continue

            entities = payload.get("entities")
            if not isinstance(entities, dict):
                continue

            with self._lock:
                for key_qid, entity in entities.items():
                    if not isinstance(entity, dict) or "missing" in entity:
                        continue
                    labels = entity.get("labels")
                    label = _extract_lang_value(labels, "en") or _extract_lang_value(labels, "es")
                    if label:
                        self._label_cache[key_qid] = label
                        canonical_id = entity.get("id")
                        if isinstance(canonical_id, str) and canonical_id:
                            self._label_cache[canonical_id] = label
                        new_labels_added = True

        if new_labels_added:
            self._save_label_disk_cache()

        with self._lock:
            return {q: self._label_cache[q] for q in cleaned_qids if q in self._label_cache}

    def extract_entity_signals(self, entity: dict[str, Any]) -> dict[str, Any]:
        """Extract structured disambiguation and biographical signals from a Wikidata entity."""
        qid = str(entity.get("id") or "").strip()
        labels = entity.get("labels") if isinstance(entity.get("labels"), dict) else {}
        descriptions = (
            entity.get("descriptions") if isinstance(entity.get("descriptions"), dict) else {}
        )
        sitelinks = entity.get("sitelinks") if isinstance(entity.get("sitelinks"), dict) else {}

        instance_of_qids = _extract_item_qids(entity, "P31")
        occupation_qids = _extract_item_qids(entity, "P106")
        nationality_qids = _extract_item_qids(entity, "P27")
        language_qids = _extract_item_qids(entity, "P1412")
        if not language_qids:
            language_qids = _extract_item_qids(entity, "P6886") or _extract_item_qids(entity, "P103")
        award_qids = _extract_item_qids(entity, "P166")

        is_human = HUMAN_QID in instance_of_qids
        is_family_or_given_name = any(
            q in NON_PERSON_NAME_OR_DISAMBIG_QIDS for q in instance_of_qids
        )

        label_en = _extract_lang_value(labels, "en")
        label_es = _extract_lang_value(labels, "es")
        description_en = _extract_lang_value(descriptions, "en")
        description_es = _extract_lang_value(descriptions, "es")

        openlibrary_ids = _extract_strings(entity, "P648")
        viaf_ids = _extract_strings(entity, "P214")
        isni_ids = _extract_strings(entity, "P213")

        desc_combined = " ".join(part for part in (description_en, description_es) if part)
        is_literary_or_author = bool(
            any(q in LITERARY_OCCUPATION_QIDS for q in occupation_qids)
            or openlibrary_ids
            or (desc_combined and _LITERARY_DESC_RE.search(desc_combined))
        )

        enwiki_entry = sitelinks.get("enwiki")
        enwiki_title = (
            str(enwiki_entry.get("title")).strip()
            if isinstance(enwiki_entry, dict) and enwiki_entry.get("title")
            else None
        )
        eswiki_entry = sitelinks.get("eswiki")
        eswiki_title = (
            str(eswiki_entry.get("title")).strip()
            if isinstance(eswiki_entry, dict) and eswiki_entry.get("title")
            else None
        )

        birth_year, birth_date = _extract_best_time(entity, "P569")
        death_year, death_date = _extract_best_time(entity, "P570")

        pseudonyms = _extract_strings(entity, "P742")
        nicknames = _extract_strings(entity, "P1449")
        birth_names = _extract_strings(entity, "P1477")
        birth_name = birth_names[0] if birth_names else None
        native_names = _extract_strings(entity, "P1559")

        structured_names: list[str] = []
        if label_en:
            structured_names.append(label_en)
        if label_es:
            structured_names.append(label_es)
        structured_names.extend(pseudonyms)
        structured_names.extend(nicknames)
        structured_names.extend(birth_names)
        structured_names.extend(native_names)
        for lang in ("ru", "fr", "de", "pt", "it", "ja", "zh"):
            lang_label = _extract_lang_value(labels, lang)
            if lang_label:
                structured_names.append(lang_label)

        raw_aliases: list[str] = list(structured_names)
        raw_aliases.extend(_extract_lang_aliases(entity, "en"))
        raw_aliases.extend(_extract_lang_aliases(entity, "es"))
        raw_aliases.extend(_extract_lang_aliases(entity, "ru"))

        all_aliases, _ = deduplicate_aliases(raw_aliases)
        structured_identity_names, _ = deduplicate_aliases(structured_names)

        external_ids: dict[str, str] = {}
        if qid:
            external_ids["wikidata"] = qid
        if openlibrary_ids:
            olid = openlibrary_ids[0].strip().removeprefix("/authors/").removeprefix("authors/")
            if olid:
                external_ids["openlibrary"] = olid
        if viaf_ids:
            external_ids["viaf"] = viaf_ids[0].strip()
        if isni_ids:
            cleaned_isni = re.sub(r"\s+", "", isni_ids[0])
            if cleaned_isni:
                external_ids["isni"] = cleaned_isni
        if enwiki_title:
            external_ids["wikipedia_en"] = enwiki_title
        if eswiki_title:
            external_ids["wikipedia_es"] = eswiki_title

        return {
            "qid": qid,
            "label_en": label_en,
            "label_es": label_es,
            "description_en": description_en,
            "description_es": description_es,
            "instance_of_qids": instance_of_qids,
            "is_human": is_human,
            "is_family_or_given_name": is_family_or_given_name,
            "occupation_qids": occupation_qids,
            "nationality_qids": nationality_qids,
            "language_qids": language_qids,
            "award_qids": award_qids,
            "is_literary_or_author": is_literary_or_author,
            "sitelink_count": len(sitelinks),
            "enwiki_title": enwiki_title,
            "eswiki_title": eswiki_title,
            "birth_year": birth_year,
            "birth_date": birth_date,
            "death_year": death_year,
            "death_date": death_date,
            "pseudonyms": pseudonyms,
            "nicknames": nicknames,
            "birth_name": birth_name,
            "structured_identity_names": structured_identity_names,
            "all_aliases": all_aliases,
            "external_ids": external_ids,
        }

    def build_observation(self, entity: dict[str, Any]) -> SourceObservation:
        """Convert a raw Wikidata entity dict into a normalized ``SourceObservation``."""
        signals = self.extract_entity_signals(entity)
        qid = signals["qid"]

        qids_to_resolve = _dedupe_preserve_order(
            signals["nationality_qids"]
            + signals["language_qids"]
            + signals["occupation_qids"]
            + signals["award_qids"]
        )
        label_map = self.resolve_qid_labels(qids_to_resolve) if qids_to_resolve else {}

        nationalities = _dedupe_preserve_order(
            [label_map[q] for q in signals["nationality_qids"] if q in label_map]
        )
        languages = _dedupe_preserve_order(
            [label_map[q] for q in signals["language_qids"] if q in label_map]
        )
        occupations = _dedupe_preserve_order(
            [label_map[q] for q in signals["occupation_qids"] if q in label_map]
        )
        awards = _dedupe_preserve_order(
            [label_map[q] for q in signals["award_qids"] if q in label_map]
        )

        claimed_name = signals["label_en"] or signals["label_es"]
        if not claimed_name:
            labels = entity.get("labels") if isinstance(entity.get("labels"), dict) else {}
            for lang in labels:
                val = _extract_lang_value(labels, lang)
                if val:
                    claimed_name = val
                    break
        if not claimed_name:
            claimed_name = qid or None

        short_bio = signals["description_en"] or signals["description_es"]
        compact_payload = _compact_entity_payload(entity)

        return SourceObservation(
            source_name="wikidata",
            source_entity_id=qid,
            source_url=f"https://www.wikidata.org/wiki/{qid}" if qid else None,
            claimed_name=claimed_name,
            claimed_aliases=signals["all_aliases"],
            birth_year=signals["birth_year"],
            death_year=signals["death_year"],
            birth_date=signals["birth_date"],
            death_date=signals["death_date"],
            nationality=nationalities[0] if nationalities else None,
            primary_language=languages[0] if languages else None,
            short_bio=short_bio,
            work_count=None,
            external_ids=signals["external_ids"],
            extra_data={
                "nationalities": nationalities,
                "languages": languages,
                "occupations": occupations,
                "awards": awards,
                "pseudonyms": signals["pseudonyms"],
                "birth_name": signals["birth_name"],
                "sitelink_count": signals["sitelink_count"],
                "description_en": signals["description_en"],
                "description_es": signals["description_es"],
                "is_human": signals["is_human"],
                "is_literary_or_author": signals["is_literary_or_author"],
            },
            raw_payload=compact_payload,
        )
