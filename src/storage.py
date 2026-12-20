"""PostgreSQL repository for the Hub & Append-Only Source Satellite author schema.

Uses ``psycopg`` (v3) with lazy import so pure-Python modules and unit tests
(e.g. ``src/reconcile.py``) can run without a database driver or live Postgres.
"""

from __future__ import annotations

from collections.abc import Sequence
from decimal import Decimal
import logging
from pathlib import Path
from typing import Any

from src.models import ResolutionDecision, SourceObservation, compute_payload_hash
from src.normalize import deduplicate_aliases, fold_key
from src.reconcile import ReconciledAuthor, needs_reconciliation, reconcile_author

logger = logging.getLogger(__name__)

EXTERNAL_ID_LOCK_PRIORITY: tuple[str, ...] = ("wikidata", "openlibrary", "viaf", "isni")
_MAX_MERGE_HOPS = 10


def _load_psycopg() -> tuple[Any, Any, Any]:
    """Lazily import psycopg v3 components."""
    try:
        import psycopg  # type: ignore[import-not-found]
        from psycopg.rows import dict_row  # type: ignore[import-not-found]
        from psycopg.types.json import Jsonb  # type: ignore[import-not-found]
    except ImportError as exc:
        raise ImportError(
            "The 'psycopg' package is required for PostgresRepository. "
            "Install it with: pip install 'psycopg[binary]>=3.2.0'"
        ) from exc
    return psycopg, dict_row, Jsonb


def _try_load_jsonb() -> Any:
    """Return psycopg Jsonb wrapper if installed, otherwise identity for test doubles."""
    try:
        from psycopg.types.json import Jsonb  # type: ignore[import-not-found]

        return Jsonb
    except ImportError:
        return lambda value: value


def _normalize_external_ids(external_ids: dict[str, str]) -> dict[str, str]:
    """Return cleaned {lower_id_type: stripped_id_value} pairs, omitting blanks."""
    cleaned: dict[str, str] = {}
    for raw_type, raw_value in external_ids.items():
        if raw_type is None or raw_value is None:
            continue
        id_type = str(raw_type).strip().lower()
        id_value = str(raw_value).strip()
        if id_type and id_value:
            cleaned[id_type] = id_value
    return cleaned


def _prioritized_external_id_pairs(external_ids: dict[str, str]) -> list[tuple[str, str]]:
    """Order external IDs by canonical authority priority for deterministic lookup/locking."""
    cleaned = _normalize_external_ids(external_ids)
    ordered: list[tuple[str, str]] = []
    seen: set[str] = set()
    for id_type in EXTERNAL_ID_LOCK_PRIORITY:
        if id_type in cleaned:
            ordered.append((id_type, cleaned[id_type]))
            seen.add(id_type)
    for id_type in sorted(cleaned.keys()):
        if id_type not in seen:
            ordered.append((id_type, cleaned[id_type]))
    return ordered


def compute_advisory_lock_key(
    external_ids: dict[str, str],
    normalized_keys: Sequence[str],
    fallback: str = "",
) -> str:
    """Compute a deterministic PostgreSQL advisory lock key for an author upsert.

    Priority: ``wikidata`` > ``openlibrary`` > ``viaf`` > ``isni`` >
    first sorted external ID > primary normalized key > fallback.
    """
    prioritized = _prioritized_external_id_pairs(external_ids)
    if prioritized:
        id_type, id_value = prioritized[0]
        return f"ext:{id_type}:{id_value}"

    for key in normalized_keys:
        cleaned = str(key).strip()
        if cleaned:
            return f"norm:{cleaned}"

    return f"fallback:{fallback.strip()}"


def _dedupe_preserve_order(values: Sequence[str]) -> list[str]:
    """Deduplicate non-empty strings while preserving first-seen order."""
    seen: set[str] = set()
    result: list[str] = []
    for raw in values:
        val = str(raw).strip()
        if val and val not in seen:
            seen.add(val)
            result.append(val)
    return result


def _convert_decimals(record: dict[str, Any]) -> dict[str, Any]:
    """Convert Decimal values returned by PostgreSQL NUMERIC/ROUND into Python floats."""
    return {
        key: float(val) if isinstance(val, Decimal) else val
        for key, val in record.items()
    }


def _collect_decision_identity(
    decision: ResolutionDecision,
) -> tuple[str, list[str], list[str], dict[str, str], dict[str, str]]:
    """Extract canonical name, merged aliases, normalized keys, external IDs, and discovery sources."""
    canonical_name = (
        decision.canonical_name
        or decision.mention.query_name
        or decision.mention.cleaned_name
        or decision.mention.raw_name
    ).strip()

    alias_inputs: list[str] = []
    if canonical_name:
        alias_inputs.append(canonical_name)
    alias_inputs.extend(decision.aliases)
    if decision.mention.query_name:
        alias_inputs.append(decision.mention.query_name)
    if decision.mention.cleaned_name:
        alias_inputs.append(decision.mention.cleaned_name)
    for obs in decision.observations:
        if obs.claimed_name:
            alias_inputs.append(obs.claimed_name)
        alias_inputs.extend(obs.claimed_aliases)

    aliases, derived_keys = deduplicate_aliases(alias_inputs)

    # Respect the resolver's curated high-precision `normalized_keys` when provided so
    # noisy catalog alternate_names or bare shared surnames never pollute the O(1) lookup index.
    if decision.normalized_keys:
        extra_keys: list[str] = []
        for k in decision.normalized_keys:
            folded = fold_key(k)
            if folded:
                extra_keys.append(folded)
        if decision.mention.normalized_key and decision.mention.token_count >= 2:
            extra_keys.append(decision.mention.normalized_key)
    else:
        extra_keys = list(derived_keys)
        if decision.mention.normalized_key:
            extra_keys.append(decision.mention.normalized_key)
    normalized_keys = _dedupe_preserve_order(extra_keys)

    # Merge external IDs and record which source discovered each ID.
    external_ids: dict[str, str] = {}
    discovered_by: dict[str, str] = {}
    default_source = (
        decision.observations[0].source_name
        if decision.observations
        else (decision.match_method or "resolver")
    )

    for id_type, id_value in _normalize_external_ids(decision.external_ids).items():
        if id_type not in external_ids:
            external_ids[id_type] = id_value
            matched_source = default_source
            for obs in decision.observations:
                obs_ext = _normalize_external_ids(obs.external_ids)
                if obs_ext.get(id_type) == id_value or (
                    obs.source_name.lower() == id_type and obs.source_entity_id == id_value
                ):
                    matched_source = obs.source_name
                    break
            discovered_by[id_type] = matched_source

    for obs in decision.observations:
        for id_type, id_value in _normalize_external_ids(obs.external_ids).items():
            if id_type not in external_ids:
                external_ids[id_type] = id_value
                discovered_by[id_type] = obs.source_name

    return canonical_name, aliases, normalized_keys, external_ids, discovered_by


class PostgresRepository:
    """Transactional PostgreSQL data-access layer for author enrichment."""

    def __init__(self, database_url: str, *, conn: Any | None = None) -> None:
        self.database_url = database_url
        if conn is not None:
            self._conn = conn
            self._owns_conn = False
            self._jsonb = _try_load_jsonb()
        else:
            psycopg, dict_row, Jsonb = _load_psycopg()
            # autocommit=True lets standalone reads avoid lingering IDLE IN TRANSACTION
            # sessions while every write uses an explicit `with self._conn.transaction():`.
            self._conn = psycopg.connect(
                database_url,
                autocommit=True,
                row_factory=dict_row,
            )
            self._owns_conn = True
            self._jsonb = Jsonb

    def __enter__(self) -> PostgresRepository:
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.close()

    def close(self) -> None:
        """Close the underlying database connection if owned by this repository."""
        if self._owns_conn and self._conn is not None:
            try:
                self._conn.close()
            except Exception as exc:  # pragma: no cover - defensive cleanup
                logger.warning("Failed to close PostgreSQL connection: %s", exc)
            finally:
                self._conn = None

    def init_schema(self, schema_sql_path: Path, views_sql_path: Path) -> None:
        """Execute schema and analytical view DDL files idempotently."""
        schema_sql = Path(schema_sql_path).read_text(encoding="utf-8")
        views_sql = Path(views_sql_path).read_text(encoding="utf-8")
        with self._conn.transaction():
            with self._conn.cursor() as cur:
                cur.execute(schema_sql)
                cur.execute(views_sql)

    def _follow_merge_chain(
        self,
        cur: Any,
        author_id: str,
        merged_into_author_id: str | None,
    ) -> str:
        """Follow ``authors.merged_into_author_id`` pointers to the active canonical ID."""
        current_id = str(author_id)
        next_id = str(merged_into_author_id) if merged_into_author_id else None
        visited: set[str] = {current_id}

        hops = 0
        while next_id and next_id not in visited and hops < _MAX_MERGE_HOPS:
            visited.add(next_id)
            cur.execute(
                """
                SELECT
                    author_id::TEXT AS author_id,
                    merged_into_author_id::TEXT AS merged_into_author_id
                FROM authors
                WHERE author_id = %s
                """,
                (next_id,),
            )
            row = cur.fetchone()
            if not row:
                return next_id
            current_id = str(row["author_id"])
            next_id = (
                str(row["merged_into_author_id"])
                if row.get("merged_into_author_id")
                else None
            )
            hops += 1
        return current_id

    def _find_author_by_norm_key_cur(self, cur: Any, norm_key: str) -> str | None:
        if not norm_key:
            return None
        cur.execute(
            """
            SELECT
                author_id::TEXT AS author_id,
                merged_into_author_id::TEXT AS merged_into_author_id
            FROM authors
            WHERE normalized_keys @> ARRAY[%s]::TEXT[]
            ORDER BY (merged_into_author_id IS NULL) DESC, created_at ASC
            LIMIT 1
            """,
            (norm_key,),
        )
        row = cur.fetchone()
        if not row:
            return None
        return self._follow_merge_chain(
            cur,
            row["author_id"],
            row.get("merged_into_author_id"),
        )

    def _find_author_by_norm_keys_cur(
        self,
        cur: Any,
        norm_keys: Sequence[str],
    ) -> str | None:
        keys = _dedupe_preserve_order(norm_keys)
        if not keys:
            return None
        cur.execute(
            """
            SELECT
                author_id::TEXT AS author_id,
                merged_into_author_id::TEXT AS merged_into_author_id
            FROM authors
            WHERE normalized_keys && %s::TEXT[]
            ORDER BY (merged_into_author_id IS NULL) DESC, created_at ASC
            LIMIT 1
            """,
            (keys,),
        )
        row = cur.fetchone()
        if not row:
            return None
        return self._follow_merge_chain(
            cur,
            row["author_id"],
            row.get("merged_into_author_id"),
        )

    def _find_author_by_external_ids_cur(
        self,
        cur: Any,
        external_ids: dict[str, str],
    ) -> str | None:
        pairs = _prioritized_external_id_pairs(external_ids)
        if not pairs:
            return None
        id_types = [p[0] for p in pairs]
        id_values = [p[1] for p in pairs]
        cur.execute(
            """
            SELECT
                a.author_id::TEXT AS author_id,
                a.merged_into_author_id::TEXT AS merged_into_author_id
            FROM UNNEST(%s::TEXT[], %s::TEXT[]) WITH ORDINALITY AS q(id_type, id_value, ord)
            JOIN author_external_ids e
              ON e.id_type = q.id_type AND e.id_value = q.id_value
            JOIN authors a
              ON a.author_id = e.author_id
            ORDER BY q.ord ASC
            LIMIT 1
            """,
            (id_types, id_values),
        )
        row = cur.fetchone()
        if not row:
            return None
        return self._follow_merge_chain(
            cur,
            row["author_id"],
            row.get("merged_into_author_id"),
        )

    def _has_conflicting_external_id_cur(
        self,
        cur: Any,
        author_id: str,
        incoming_external_ids: dict[str, str],
    ) -> bool:
        """Return True if ``author_id`` already holds a different authoritative ID of the same type."""
        authoritative_types = ("wikidata", "openlibrary", "viaf", "isni")
        incoming_auth = {
            k: v for k, v in _normalize_external_ids(incoming_external_ids).items()
            if k in authoritative_types
        }
        if not incoming_auth:
            return False

        cur.execute(
            """
            SELECT id_type, id_value
            FROM author_external_ids
            WHERE author_id = %s
              AND id_type = ANY(%s::TEXT[])
            """,
            (author_id, list(incoming_auth.keys())),
        )
        rows = cur.fetchall() or []
        for row in rows:
            id_type = str(row["id_type"]).lower()
            existing_val = str(row["id_value"]).strip()
            incoming_val = incoming_auth.get(id_type)
            if incoming_val and existing_val and existing_val != incoming_val:
                return True
        return False

    def find_author_by_norm_key(self, norm_key: str) -> str | None:
        """Find an author by normalized key, following any ``merged_into_author_id`` chain."""
        if not norm_key or not norm_key.strip():
            return None
        with self._conn.cursor() as cur:
            return self._find_author_by_norm_key_cur(cur, norm_key.strip())

    def find_author_by_external_ids(self, external_ids: dict[str, str]) -> str | None:
        """Find an author matching any ``(id_type, id_value)`` pair, resolving merges."""
        if not external_ids:
            return None
        with self._conn.cursor() as cur:
            return self._find_author_by_external_ids_cur(cur, external_ids)

    def get_all_known_keys(self) -> dict[str, str]:
        """Return ``{norm_key: canonical_author_id}`` for fast in-memory pipeline warmup."""
        with self._conn.cursor() as cur:
            cur.execute(
                """
                SELECT
                    author_id::TEXT AS author_id,
                    merged_into_author_id::TEXT AS merged_into_author_id,
                    normalized_keys
                FROM authors
                ORDER BY (merged_into_author_id IS NULL) DESC, created_at ASC
                """
            )
            rows = cur.fetchall()

        merge_map: dict[str, str] = {
            str(r["author_id"]): str(r["merged_into_author_id"])
            for r in rows
            if r.get("merged_into_author_id")
        }

        def _resolve_in_memory(aid: str) -> str:
            curr = aid
            seen: set[str] = {curr}
            hops = 0
            while curr in merge_map and hops < _MAX_MERGE_HOPS:
                nxt = merge_map[curr]
                if nxt in seen:
                    break
                seen.add(nxt)
                curr = nxt
                hops += 1
            return curr

        known: dict[str, str] = {}
        for row in rows:
            canonical_id = _resolve_in_memory(str(row["author_id"]))
            for key in row.get("normalized_keys") or []:
                if key:
                    known.setdefault(str(key), canonical_id)
        return known

    def upsert_resolved_author(self, decision: ResolutionDecision) -> str:
        """Atomically upsert an author hub row, external IDs, and source observations.

        Acquires a deterministic transaction-scoped PostgreSQL advisory lock so
        concurrent workers resolving different aliases of the same author
        (e.g., ``Lucila Godoy`` and ``Gabriela Mistral``) converge onto one UUID.
        """
        (
            canonical_name,
            new_aliases,
            new_norm_keys,
            external_ids,
            discovered_by,
        ) = _collect_decision_identity(decision)

        lock_key = compute_advisory_lock_key(
            external_ids,
            new_norm_keys,
            fallback=decision.matched_author_id or canonical_name or decision.mention.raw_name,
        )

        with self._conn.transaction():
            with self._conn.cursor() as cur:
                cur.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (lock_key,))

                author_id = self._find_author_by_external_ids_cur(cur, external_ids)
                if author_id is None:
                    # Only fall back to normalized-key lookup using the mention's primary key
                    # (never broad alias overlap), and refuse to merge if authoritative IDs conflict
                    # (e.g., Q38337 Alexandre Dumas père != Q169150 Alexandre Dumas fils).
                    fallback_keys = (
                        [decision.mention.normalized_key]
                        if decision.mention.normalized_key
                        else new_norm_keys[:1]
                    )
                    candidate_id = self._find_author_by_norm_keys_cur(cur, fallback_keys)
                    if candidate_id is not None and not self._has_conflicting_external_id_cur(
                        cur, candidate_id, external_ids
                    ):
                        author_id = candidate_id
                if author_id is None and decision.matched_author_id:
                    cur.execute(
                        """
                        SELECT
                            author_id::TEXT AS author_id,
                            merged_into_author_id::TEXT AS merged_into_author_id
                        FROM authors
                        WHERE author_id = %s
                        """,
                        (decision.matched_author_id,),
                    )
                    matched_row = cur.fetchone()
                    if matched_row:
                        author_id = self._follow_merge_chain(
                            cur,
                            matched_row["author_id"],
                            matched_row.get("merged_into_author_id"),
                        )

                if author_id is not None:
                    cur.execute(
                        """
                        SELECT aliases, normalized_keys
                        FROM authors
                        WHERE author_id = %s
                        FOR UPDATE
                        """,
                        (author_id,),
                    )
                    existing = cur.fetchone()
                    existing_aliases = list((existing or {}).get("aliases") or [])
                    existing_keys = list((existing or {}).get("normalized_keys") or [])

                    merged_aliases, _ = deduplicate_aliases(
                        existing_aliases + new_aliases
                    )
                    merged_norm_keys = _dedupe_preserve_order(
                        existing_keys + new_norm_keys
                    )

                    cur.execute(
                        """
                        UPDATE authors
                        SET aliases = %s,
                            normalized_keys = %s,
                            updated_at = NOW()
                        WHERE author_id = %s
                        """,
                        (merged_aliases, merged_norm_keys, author_id),
                    )
                else:
                    cur.execute(
                        """
                        INSERT INTO authors (canonical_name, aliases, normalized_keys)
                        VALUES (%s, %s, %s)
                        RETURNING author_id::TEXT AS author_id
                        """,
                        (canonical_name, new_aliases, new_norm_keys),
                    )
                    inserted = cur.fetchone()
                    author_id = str(inserted["author_id"])

                for id_type, id_value in _prioritized_external_id_pairs(external_ids):
                    cur.execute(
                        """
                        INSERT INTO author_external_ids (
                            id_type, id_value, author_id, discovered_by_source
                        )
                        VALUES (%s, %s, %s, %s)
                        ON CONFLICT (id_type, id_value) DO NOTHING
                        """,
                        (
                            id_type,
                            id_value,
                            author_id,
                            discovered_by.get(id_type, "resolver"),
                        ),
                    )

                for obs in decision.observations:
                    payload_hash = obs.payload_hash or compute_payload_hash(obs.raw_payload)
                    cur.execute(
                        """
                        INSERT INTO author_source_records (
                            author_id,
                            source_name,
                            source_entity_id,
                            source_url,
                            claimed_name,
                            claimed_aliases,
                            birth_year,
                            death_year,
                            birth_date,
                            death_date,
                            nationality,
                            primary_language,
                            short_bio,
                            work_count,
                            extra_data,
                            raw_payload,
                            payload_hash
                        )
                        VALUES (
                            %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s
                        )
                        ON CONFLICT (source_name, source_entity_id, payload_hash) DO NOTHING
                        """,
                        (
                            author_id,
                            obs.source_name,
                            obs.source_entity_id,
                            obs.source_url,
                            obs.claimed_name,
                            list(obs.claimed_aliases or []),
                            obs.birth_year,
                            obs.death_year,
                            obs.birth_date,
                            obs.death_date,
                            obs.nationality,
                            obs.primary_language,
                            obs.short_bio,
                            obs.work_count,
                            self._jsonb(obs.extra_data or {}),
                            self._jsonb(obs.raw_payload or {}),
                            payload_hash,
                        ),
                    )

        return str(author_id)

    def record_mention(
        self,
        batch_id: str,
        source_origin: str,
        decision: ResolutionDecision,
        author_id: str | None,
    ) -> None:
        """Upsert one raw seed mention outcome into ``ingest_mentions``."""
        mention = decision.mention
        normalized_name = mention.query_name or None
        confidence = round(max(0.0, min(1.0, float(decision.confidence))), 3)
        resolution_details = {
            "cleaned_name": mention.cleaned_name,
            "normalized_key": mention.normalized_key,
            "token_count": mention.token_count,
            "non_person_reason": mention.non_person_reason,
            "canonical_name": decision.canonical_name,
            "external_ids": _normalize_external_ids(decision.external_ids),
            "candidates": [candidate.to_dict() for candidate in decision.candidates],
        }

        with self._conn.transaction():
            with self._conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO ingest_mentions (
                        batch_id,
                        source_origin,
                        source_row_num,
                        raw_name,
                        normalized_name,
                        extracted_hints,
                        author_id,
                        resolution_status,
                        match_method,
                        match_confidence,
                        resolution_details,
                        ingested_at
                    )
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, NOW())
                    ON CONFLICT (batch_id, source_origin, source_row_num) DO UPDATE SET
                        raw_name = EXCLUDED.raw_name,
                        normalized_name = EXCLUDED.normalized_name,
                        extracted_hints = EXCLUDED.extracted_hints,
                        author_id = EXCLUDED.author_id,
                        resolution_status = EXCLUDED.resolution_status,
                        match_method = EXCLUDED.match_method,
                        match_confidence = EXCLUDED.match_confidence,
                        resolution_details = EXCLUDED.resolution_details,
                        ingested_at = NOW()
                    """,
                    (
                        batch_id,
                        source_origin,
                        mention.row_num,
                        mention.raw_name,
                        normalized_name,
                        self._jsonb(mention.extracted_hints or {}),
                        author_id,
                        decision.status,
                        decision.match_method,
                        confidence,
                        self._jsonb(resolution_details),
                    ),
                )

    def _upsert_reconciled_author_cur(
        self,
        cur: Any,
        reconciled: ReconciledAuthor,
    ) -> None:
        cur.execute(
            """
            INSERT INTO authors_enriched (
                author_id,
                canonical_name,
                aliases,
                birth_year,
                death_year,
                birth_date,
                death_date,
                nationality,
                primary_language,
                short_bio,
                work_count,
                external_ids,
                extra_data_by_source,
                field_provenance,
                conflicts,
                has_conflicts,
                sources,
                source_count,
                enriched_by,
                source_hashes_used,
                updated_at
            )
            VALUES (
                %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s,
                %s, %s, %s, %s, %s, %s, %s, %s, %s, NOW()
            )
            ON CONFLICT (author_id) DO UPDATE SET
                canonical_name = EXCLUDED.canonical_name,
                aliases = EXCLUDED.aliases,
                birth_year = EXCLUDED.birth_year,
                death_year = EXCLUDED.death_year,
                birth_date = EXCLUDED.birth_date,
                death_date = EXCLUDED.death_date,
                nationality = EXCLUDED.nationality,
                primary_language = EXCLUDED.primary_language,
                short_bio = EXCLUDED.short_bio,
                work_count = EXCLUDED.work_count,
                external_ids = EXCLUDED.external_ids,
                extra_data_by_source = EXCLUDED.extra_data_by_source,
                field_provenance = EXCLUDED.field_provenance,
                conflicts = EXCLUDED.conflicts,
                has_conflicts = EXCLUDED.has_conflicts,
                sources = EXCLUDED.sources,
                source_count = EXCLUDED.source_count,
                enriched_by = EXCLUDED.enriched_by,
                source_hashes_used = EXCLUDED.source_hashes_used,
                updated_at = NOW()
            """,
            (
                reconciled.author_id,
                reconciled.canonical_name,
                list(reconciled.aliases),
                reconciled.birth_year,
                reconciled.death_year,
                reconciled.birth_date,
                reconciled.death_date,
                reconciled.nationality,
                reconciled.primary_language,
                reconciled.short_bio,
                reconciled.work_count,
                self._jsonb(reconciled.external_ids),
                self._jsonb(reconciled.extra_data_by_source),
                self._jsonb(reconciled.field_provenance),
                self._jsonb(reconciled.conflicts),
                reconciled.has_conflicts,
                list(reconciled.sources),
                reconciled.source_count,
                reconciled.enriched_by,
                list(reconciled.source_hashes_used),
            ),
        )

    def refresh_authors_enriched(
        self,
        author_ids: list[str] | None = None,
        force: bool = False,
    ) -> dict[str, int]:
        """Reconcile latest source observations into the physical ``authors_enriched`` table.

        Skips unchanged authors whenever ``not force`` and ``source_hashes_used`` matches
        the sorted hashes of the latest observations (preventing unnecessary recomputation
        or paid LLM synthesis calls).
        """
        if author_ids is not None and len(author_ids) == 0:
            return {"refreshed": 0, "skipped_unchanged": 0}

        refreshed = 0
        skipped_unchanged = 0

        with self._conn.transaction():
            with self._conn.cursor() as cur:
                if author_ids is not None:
                    cur.execute(
                        """
                        SELECT
                            a.author_id::TEXT AS author_id,
                            a.canonical_name,
                            a.aliases,
                            ae.source_hashes_used AS existing_hashes
                        FROM authors a
                        LEFT JOIN authors_enriched ae ON ae.author_id = a.author_id
                        WHERE a.merged_into_author_id IS NULL
                          AND a.author_id = ANY(%s::UUID[])
                        ORDER BY a.canonical_name ASC, a.author_id ASC
                        """,
                        (list(author_ids),),
                    )
                else:
                    cur.execute(
                        """
                        SELECT
                            a.author_id::TEXT AS author_id,
                            a.canonical_name,
                            a.aliases,
                            ae.source_hashes_used AS existing_hashes
                        FROM authors a
                        LEFT JOIN authors_enriched ae ON ae.author_id = a.author_id
                        WHERE a.merged_into_author_id IS NULL
                        ORDER BY a.canonical_name ASC, a.author_id ASC
                        """
                    )
                author_rows = cur.fetchall()
                if not author_rows:
                    return {"refreshed": 0, "skipped_unchanged": 0}

                active_ids = [str(row["author_id"]) for row in author_rows]

                cur.execute(
                    """
                    SELECT
                        author_id::TEXT AS author_id,
                        id_type,
                        id_value
                    FROM author_external_ids
                    WHERE author_id = ANY(%s::UUID[])
                    ORDER BY author_id ASC, id_type ASC, id_value ASC
                    """,
                    (active_ids,),
                )
                ext_by_author: dict[str, dict[str, str]] = {}
                for ext_row in cur.fetchall():
                    aid = str(ext_row["author_id"])
                    ext_by_author.setdefault(aid, {})[str(ext_row["id_type"])] = str(
                        ext_row["id_value"]
                    )

                cur.execute(
                    """
                    SELECT
                        author_id::TEXT AS author_id,
                        source_name,
                        source_entity_id,
                        source_url,
                        claimed_name,
                        claimed_aliases,
                        birth_year,
                        death_year,
                        birth_date,
                        death_date,
                        nationality,
                        primary_language,
                        short_bio,
                        work_count,
                        extra_data,
                        raw_payload,
                        payload_hash
                    FROM v_latest_source_records
                    WHERE author_id = ANY(%s::UUID[])
                    ORDER BY author_id ASC, source_name ASC
                    """,
                    (active_ids,),
                )
                obs_by_author: dict[str, list[SourceObservation]] = {}
                for rec in cur.fetchall():
                    aid = str(rec["author_id"])
                    obs = SourceObservation(
                        source_name=str(rec["source_name"]),
                        source_entity_id=str(rec["source_entity_id"]),
                        source_url=rec.get("source_url"),
                        claimed_name=rec.get("claimed_name"),
                        claimed_aliases=list(rec.get("claimed_aliases") or []),
                        birth_year=rec.get("birth_year"),
                        death_year=rec.get("death_year"),
                        birth_date=rec.get("birth_date"),
                        death_date=rec.get("death_date"),
                        nationality=rec.get("nationality"),
                        primary_language=rec.get("primary_language"),
                        short_bio=rec.get("short_bio"),
                        work_count=rec.get("work_count"),
                        external_ids={},
                        extra_data=dict(rec.get("extra_data") or {}),
                        raw_payload=dict(rec.get("raw_payload") or {}),
                        payload_hash=str(rec.get("payload_hash") or ""),
                    )
                    obs_by_author.setdefault(aid, []).append(obs)

                for row in author_rows:
                    aid = str(row["author_id"])
                    observations = obs_by_author.get(aid, [])
                    new_hashes = sorted(
                        obs.payload_hash for obs in observations if obs.payload_hash
                    )
                    existing_hashes = row.get("existing_hashes")

                    if not force and not needs_reconciliation(existing_hashes, new_hashes):
                        skipped_unchanged += 1
                        continue

                    reconciled = reconcile_author(
                        author_id=aid,
                        canonical_name=str(row["canonical_name"]),
                        aliases=list(row.get("aliases") or []),
                        external_ids=ext_by_author.get(aid, {}),
                        observations=observations,
                    )
                    self._upsert_reconciled_author_cur(cur, reconciled)
                    refreshed += 1

        return {"refreshed": refreshed, "skipped_unchanged": skipped_unchanged}

    def fetch_authors_enriched(self) -> list[dict[str, Any]]:
        """Fetch all rows from ``authors_enriched`` ordered by canonical name."""
        with self._conn.cursor() as cur:
            cur.execute(
                """
                SELECT
                    author_id::TEXT AS author_id,
                    canonical_name,
                    aliases,
                    birth_year,
                    death_year,
                    birth_date,
                    death_date,
                    nationality,
                    primary_language,
                    short_bio,
                    work_count,
                    external_ids,
                    extra_data_by_source,
                    field_provenance,
                    conflicts,
                    has_conflicts,
                    sources,
                    source_count,
                    enriched_by,
                    source_hashes_used,
                    updated_at
                FROM authors_enriched
                ORDER BY canonical_name ASC, author_id ASC
                """
            )
            return [dict(row) for row in cur.fetchall()]

    def fetch_author_conflicts(self) -> list[dict[str, Any]]:
        """Fetch all active field-level conflicts from ``v_author_conflicts``."""
        with self._conn.cursor() as cur:
            cur.execute(
                """
                SELECT
                    author_id::TEXT AS author_id,
                    canonical_name,
                    field_name,
                    resolution_outcome,
                    winning_value,
                    values_by_source,
                    distinct_value_count,
                    updated_at
                FROM v_author_conflicts
                ORDER BY canonical_name ASC, field_name ASC
                """
            )
            return [dict(row) for row in cur.fetchall()]

    def fetch_latest_mentions(self, batch_id: str | None = None) -> list[dict[str, Any]]:
        """Fetch all seed mentions for a specific batch or the latest ingested batch."""
        with self._conn.cursor() as cur:
            if batch_id is not None:
                cur.execute(
                    """
                    SELECT
                        mention_id,
                        batch_id,
                        source_origin,
                        source_row_num,
                        raw_name,
                        normalized_name,
                        extracted_hints,
                        author_id::TEXT AS author_id,
                        resolution_status,
                        match_method,
                        match_confidence,
                        resolution_details,
                        ingested_at
                    FROM ingest_mentions
                    WHERE batch_id = %s
                    ORDER BY source_origin ASC, source_row_num ASC
                    """,
                    (batch_id,),
                )
            else:
                cur.execute(
                    """
                    WITH latest_batch AS (
                        SELECT batch_id
                        FROM ingest_mentions
                        GROUP BY batch_id
                        ORDER BY MAX(ingested_at) DESC, batch_id DESC
                        LIMIT 1
                    )
                    SELECT
                        m.mention_id,
                        m.batch_id,
                        m.source_origin,
                        m.source_row_num,
                        m.raw_name,
                        m.normalized_name,
                        m.extracted_hints,
                        m.author_id::TEXT AS author_id,
                        m.resolution_status,
                        m.match_method,
                        m.match_confidence,
                        m.resolution_details,
                        m.ingested_at
                    FROM ingest_mentions m
                    WHERE m.batch_id = (SELECT batch_id FROM latest_batch)
                    ORDER BY m.source_origin ASC, m.source_row_num ASC
                    """
                )
            return [_convert_decimals(dict(row)) for row in cur.fetchall()]

    def fetch_dq_summary(self) -> dict[str, Any]:
        """Fetch the single-row pipeline data-quality summary from ``v_dq_summary``."""
        with self._conn.cursor() as cur:
            cur.execute("SELECT * FROM v_dq_summary LIMIT 1")
            row = cur.fetchone()
            if not row:
                return {}
            return _convert_decimals(dict(row))

    def fetch_ambiguous_and_unresolved(
        self,
        batch_id: str | None = None,
    ) -> list[dict[str, Any]]:
        """Fetch non-matched mentions (ambiguous, unresolved, non_person) for QA review."""
        with self._conn.cursor() as cur:
            if batch_id is not None:
                cur.execute(
                    """
                    SELECT
                        mention_id,
                        batch_id,
                        source_origin,
                        source_row_num,
                        raw_name,
                        normalized_name,
                        extracted_hints,
                        author_id::TEXT AS author_id,
                        resolution_status,
                        match_method,
                        match_confidence,
                        resolution_details,
                        ingested_at
                    FROM ingest_mentions
                    WHERE batch_id = %s
                      AND resolution_status IN ('ambiguous', 'unresolved', 'non_person')
                    ORDER BY resolution_status ASC, source_origin ASC, source_row_num ASC
                    """,
                    (batch_id,),
                )
            else:
                cur.execute(
                    """
                    WITH latest_batch AS (
                        SELECT batch_id
                        FROM ingest_mentions
                        GROUP BY batch_id
                        ORDER BY MAX(ingested_at) DESC, batch_id DESC
                        LIMIT 1
                    )
                    SELECT
                        m.mention_id,
                        m.batch_id,
                        m.source_origin,
                        m.source_row_num,
                        m.raw_name,
                        m.normalized_name,
                        m.extracted_hints,
                        m.author_id::TEXT AS author_id,
                        m.resolution_status,
                        m.match_method,
                        m.match_confidence,
                        m.resolution_details,
                        m.ingested_at
                    FROM ingest_mentions m
                    WHERE m.batch_id = (SELECT batch_id FROM latest_batch)
                      AND m.resolution_status IN ('ambiguous', 'unresolved', 'non_person')
                    ORDER BY m.resolution_status ASC, m.source_origin ASC, m.source_row_num ASC
                    """
                )
            return [_convert_decimals(dict(row)) for row in cur.fetchall()]
