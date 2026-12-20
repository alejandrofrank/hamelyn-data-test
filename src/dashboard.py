"""Zero-dependency local web server for inspecting enriched authors, conflicts, and lineage.

Serves a static technical console at ``/`` and JSON endpoints under ``/api/*``.
Automatically uses live PostgreSQL when ``DATABASE_URL`` is reachable and populated,
falling back cleanly to the exported artifacts in ``data/processed/`` when Postgres is stopped.

Usage:
    python -m src.dashboard
    python -m src.dashboard --port 8000 --data-dir data/processed
"""

from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from collections.abc import Sequence
import csv
from decimal import Decimal
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import logging
import os
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlparse

logger = logging.getLogger(__name__)

STATIC_DIR = Path(__file__).resolve().parent / "dashboard_static"
DEFAULT_DATA_DIR = Path(__file__).resolve().parent.parent / "data" / "processed"


def _parse_json(raw: Any, default: Any) -> Any:
    if raw is None:
        return default
    if isinstance(raw, (dict, list)):
        return raw
    text = str(raw).strip()
    if not text:
        return default
    try:
        return json.loads(text)
    except ValueError:
        return default


def _parse_int(raw: Any) -> int | None:
    if raw is None or raw == "":
        return None
    try:
        return int(raw)
    except (TypeError, ValueError):
        return None


def _parse_float(raw: Any) -> float | None:
    if raw is None or raw == "":
        return None
    if isinstance(raw, Decimal):
        return float(raw)
    try:
        return float(raw)
    except (TypeError, ValueError):
        return None


def _parse_bool(raw: Any) -> bool:
    if isinstance(raw, bool):
        return raw
    return str(raw).strip().lower() in {"1", "true", "t", "yes"}


def _json_default(obj: Any) -> Any:
    if isinstance(obj, Decimal):
        return float(obj)
    if hasattr(obj, "isoformat"):
        return obj.isoformat()
    return str(obj)


class ProcessedFilesStore:
    """In-memory read-only store backed by ``data/processed/*.csv`` and ``dq_report.json``."""

    backend_name = "processed_files"

    def __init__(self, data_dir: Path) -> None:
        self.data_dir = Path(data_dir)
        self._authors_by_id: dict[str, dict[str, Any]] = {}
        self._authors_list: list[dict[str, Any]] = []
        self._mentions: list[dict[str, Any]] = []
        self._mentions_by_author: dict[str, list[dict[str, Any]]] = defaultdict(list)
        self._conflicts: list[dict[str, Any]] = []
        self._summary: dict[str, Any] = {}
        self._load()

    def _load(self) -> None:
        authors_csv = self.data_dir / "authors_enriched.csv"
        mentions_csv = self.data_dir / "ingest_mentions.csv"
        conflicts_csv = self.data_dir / "author_conflicts.csv"
        dq_json = self.data_dir / "dq_report.json"

        # 1. Load mentions first so we can attach upstream mention counts & lineage to each author.
        if mentions_csv.exists():
            with mentions_csv.open("r", encoding="utf-8", newline="") as f:
                for row in csv.DictReader(f):
                    author_id = (row.get("author_id") or "").strip() or None
                    mention = {
                        "mention_id": _parse_int(row.get("mention_id")),
                        "batch_id": row.get("batch_id") or "",
                        "source_origin": row.get("source_origin") or "",
                        "source_row_num": _parse_int(row.get("source_row_num")) or 0,
                        "raw_name": row.get("raw_name") or "",
                        "normalized_name": row.get("normalized_name") or "",
                        "extracted_hints": _parse_json(row.get("extracted_hints"), {}),
                        "author_id": author_id,
                        "resolution_status": row.get("resolution_status") or "",
                        "match_method": row.get("match_method") or "",
                        "match_confidence": _parse_float(row.get("match_confidence")),
                        "resolution_details": _parse_json(row.get("resolution_details"), {}),
                        "ingested_at": row.get("ingested_at") or "",
                    }
                    self._mentions.append(mention)
                    if author_id:
                        self._mentions_by_author[author_id].append(mention)
            self._mentions.sort(key=lambda m: m["source_row_num"])

        # 2. Load enriched authors.
        if authors_csv.exists():
            with authors_csv.open("r", encoding="utf-8", newline="") as f:
                for row in csv.DictReader(f):
                    aid = (row.get("author_id") or "").strip()
                    aliases = _parse_json(row.get("aliases"), [])
                    external_ids = _parse_json(row.get("external_ids"), {})
                    extra_by_src = _parse_json(row.get("extra_data_by_source"), {})
                    provenance = _parse_json(row.get("field_provenance"), {})
                    conflicts = _parse_json(row.get("conflicts"), {})
                    sources = _parse_json(row.get("sources"), [])
                    hashes = _parse_json(row.get("source_hashes_used"), [])
                    linked_mentions = self._mentions_by_author.get(aid, [])

                    full_record = {
                        "author_id": aid,
                        "canonical_name": row.get("canonical_name") or "",
                        "aliases": aliases,
                        "birth_year": _parse_int(row.get("birth_year")),
                        "death_year": _parse_int(row.get("death_year")),
                        "birth_date": (row.get("birth_date") or "").strip() or None,
                        "death_date": (row.get("death_date") or "").strip() or None,
                        "nationality": (row.get("nationality") or "").strip() or None,
                        "primary_language": (row.get("primary_language") or "").strip() or None,
                        "short_bio": (row.get("short_bio") or "").strip() or None,
                        "work_count": _parse_int(row.get("work_count")),
                        "external_ids": external_ids,
                        "extra_data_by_source": extra_by_src,
                        "field_provenance": provenance,
                        "conflicts": conflicts,
                        "has_conflicts": _parse_bool(row.get("has_conflicts")),
                        "sources": sources,
                        "source_count": _parse_int(row.get("source_count")) or len(sources),
                        "enriched_by": row.get("enriched_by") or "majority_vote_v1",
                        "source_hashes_used": hashes,
                        "updated_at": row.get("updated_at") or "",
                        "mention_count": len(linked_mentions),
                        "mentions": linked_mentions,
                        "source_records": [],
                    }
                    self._authors_by_id[aid] = full_record

                    self._authors_list.append(
                        {
                            "author_id": aid,
                            "canonical_name": full_record["canonical_name"],
                            "birth_year": full_record["birth_year"],
                            "death_year": full_record["death_year"],
                            "nationality": full_record["nationality"],
                            "primary_language": full_record["primary_language"],
                            "work_count": full_record["work_count"],
                            "sources": sources,
                            "source_count": full_record["source_count"],
                            "alias_count": len(aliases),
                            "mention_count": len(linked_mentions),
                            "has_conflicts": full_record["has_conflicts"],
                            "conflict_fields": sorted(conflicts.keys()),
                            "external_ids": external_ids,
                            "search_blob": " ".join(
                                [
                                    full_record["canonical_name"],
                                    " ".join(str(a) for a in aliases[:20]),
                                    " ".join(str(v) for v in external_ids.values()),
                                    full_record["nationality"] or "",
                                    aid,
                                ]
                            ).lower(),
                        }
                    )

        # Backfill canonical_name onto mentions for easy display/navigation.
        for m in self._mentions:
            aid = m["author_id"]
            m["author_canonical_name"] = (
                self._authors_by_id[aid]["canonical_name"]
                if aid and aid in self._authors_by_id
                else None
            )

        # 3. Load conflicts.
        if conflicts_csv.exists():
            with conflicts_csv.open("r", encoding="utf-8", newline="") as f:
                for row in csv.DictReader(f):
                    vals = _parse_json(row.get("values_by_source"), {})
                    self._conflicts.append(
                        {
                            "author_id": (row.get("author_id") or "").strip(),
                            "canonical_name": row.get("canonical_name") or "",
                            "field_name": row.get("field_name") or "",
                            "resolution_outcome": row.get("resolution_outcome") or "",
                            "winning_value": (row.get("winning_value") or "").strip() or None,
                            "values_by_source": vals,
                            "distinct_value_count": _parse_int(row.get("distinct_value_count")) or len(vals),
                            "updated_at": row.get("updated_at") or "",
                        }
                    )

        # 4. Load DQ report summary + compute distributions.
        dq_payload = _parse_json(dq_json.read_text(encoding="utf-8"), {}) if dq_json.exists() else {}
        summary = dict(dq_payload.get("summary") or {})
        method_counts = Counter(m["match_method"] for m in self._mentions)
        status_counts = Counter(m["resolution_status"] for m in self._mentions)
        conflict_field_counts = Counter(c["field_name"] for c in self._conflicts)

        self._summary = {
            "backend": self.backend_name,
            "data_source_label": f"Exports ({self.data_dir.name}/)",
            "batch_id": dq_payload.get("batch_id") or summary.get("latest_batch_id") or "",
            "generated_at": dq_payload.get("generated_at_utc") or "",
            "kpis": summary,
            "status_counts": dict(status_counts),
            "method_counts": dict(method_counts),
            "conflict_field_counts": dict(conflict_field_counts),
        }

    def get_summary(self) -> dict[str, Any]:
        return self._summary

    def get_authors(self) -> list[dict[str, Any]]:
        return self._authors_list

    def get_author_detail(self, author_id: str) -> dict[str, Any] | None:
        return self._authors_by_id.get(author_id)

    def get_conflicts(self) -> list[dict[str, Any]]:
        return self._conflicts

    def get_mentions(self) -> list[dict[str, Any]]:
        return self._mentions


class PostgresStore:
    """Live PostgreSQL backend exposing full ``author_source_records`` lineage alongside exports."""

    backend_name = "postgresql"

    def __init__(self, database_url: str) -> None:
        import psycopg
        from psycopg.rows import dict_row

        self._psycopg = psycopg
        self._dict_row = dict_row
        self.database_url = database_url
        # Quick connectivity & non-empty table check
        with self._connect() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT COUNT(*) AS cnt FROM authors_enriched")
                row = cur.fetchone()
                if not row or row["cnt"] == 0:
                    raise RuntimeError("PostgreSQL authors_enriched table is empty")

    def _connect(self):
        return self._psycopg.connect(
            self.database_url,
            connect_timeout=2,
            row_factory=self._dict_row,
        )

    def get_summary(self) -> dict[str, Any]:
        with self._connect() as conn, conn.cursor() as cur:
            cur.execute("SELECT * FROM v_dq_summary")
            kpis = dict(cur.fetchone() or {})
            latest_batch = kpis.get("latest_batch_id")

            cur.execute(
                """
                SELECT resolution_status, COUNT(*) AS cnt
                FROM ingest_mentions
                WHERE (%s::TEXT IS NULL OR batch_id = %s)
                GROUP BY resolution_status
                """,
                (latest_batch, latest_batch),
            )
            status_counts = {r["resolution_status"]: r["cnt"] for r in cur.fetchall()}

            cur.execute(
                """
                SELECT match_method, COUNT(*) AS cnt
                FROM ingest_mentions
                WHERE (%s::TEXT IS NULL OR batch_id = %s)
                GROUP BY match_method
                """,
                (latest_batch, latest_batch),
            )
            method_counts = {r["match_method"]: r["cnt"] for r in cur.fetchall()}

            cur.execute("SELECT field_name, COUNT(*) AS cnt FROM v_author_conflicts GROUP BY field_name")
            conflict_field_counts = {r["field_name"]: r["cnt"] for r in cur.fetchall()}

        return {
            "backend": self.backend_name,
            "data_source_label": "Live PostgreSQL",
            "batch_id": latest_batch or "",
            "generated_at": "",
            "kpis": kpis,
            "status_counts": status_counts,
            "method_counts": method_counts,
            "conflict_field_counts": conflict_field_counts,
        }

    def get_authors(self) -> list[dict[str, Any]]:
        with self._connect() as conn, conn.cursor() as cur:
            cur.execute(
                """
                WITH latest_batch AS (
                    SELECT batch_id
                    FROM ingest_mentions
                    GROUP BY batch_id
                    ORDER BY MAX(ingested_at) DESC
                    LIMIT 1
                ),
                mention_counts AS (
                    SELECT im.author_id, COUNT(*) AS mention_count
                    FROM ingest_mentions im
                    JOIN latest_batch lb ON lb.batch_id = im.batch_id
                    WHERE im.author_id IS NOT NULL
                    GROUP BY im.author_id
                )
                SELECT
                    ae.author_id::TEXT AS author_id,
                    ae.canonical_name,
                    ae.aliases,
                    ae.birth_year,
                    ae.death_year,
                    ae.nationality,
                    ae.primary_language,
                    ae.work_count,
                    ae.sources,
                    ae.source_count,
                    ae.has_conflicts,
                    ae.conflicts,
                    ae.external_ids,
                    COALESCE(mc.mention_count, 0) AS mention_count
                FROM authors_enriched ae
                LEFT JOIN mention_counts mc ON mc.author_id = ae.author_id
                ORDER BY ae.canonical_name ASC
                """
            )
            rows = cur.fetchall()

        result: list[dict[str, Any]] = []
        for r in rows:
            aliases = list(r.get("aliases") or [])
            ext = dict(r.get("external_ids") or {})
            conflicts = dict(r.get("conflicts") or {})
            result.append(
                {
                    "author_id": r["author_id"],
                    "canonical_name": r["canonical_name"],
                    "birth_year": r["birth_year"],
                    "death_year": r["death_year"],
                    "nationality": r["nationality"],
                    "primary_language": r["primary_language"],
                    "work_count": r["work_count"],
                    "sources": list(r.get("sources") or []),
                    "source_count": r["source_count"],
                    "alias_count": len(aliases),
                    "mention_count": r["mention_count"],
                    "has_conflicts": bool(r["has_conflicts"]),
                    "conflict_fields": sorted(conflicts.keys()),
                    "external_ids": ext,
                    "search_blob": " ".join(
                        [
                            r["canonical_name"],
                            " ".join(str(a) for a in aliases[:20]),
                            " ".join(str(v) for v in ext.values()),
                            r["nationality"] or "",
                            r["author_id"],
                        ]
                    ).lower(),
                }
            )
        return result

    def get_author_detail(self, author_id: str) -> dict[str, Any] | None:
        with self._connect() as conn, conn.cursor() as cur:
            cur.execute(
                """
                SELECT
                    author_id::TEXT AS author_id,
                    canonical_name, aliases, birth_year, death_year,
                    birth_date, death_date, nationality, primary_language,
                    short_bio, work_count, external_ids, extra_data_by_source,
                    field_provenance, conflicts, has_conflicts, sources,
                    source_count, enriched_by, source_hashes_used, updated_at
                FROM authors_enriched
                WHERE author_id = %s
                """,
                (author_id,),
            )
            row = cur.fetchone()
            if not row:
                return None

            cur.execute(
                """
                WITH latest_batch AS (
                    SELECT batch_id FROM ingest_mentions
                    GROUP BY batch_id ORDER BY MAX(ingested_at) DESC LIMIT 1
                )
                SELECT
                    im.mention_id, im.batch_id, im.source_origin, im.source_row_num,
                    im.raw_name, im.normalized_name, im.extracted_hints,
                    im.author_id::TEXT AS author_id, im.resolution_status,
                    im.match_method, im.match_confidence, im.resolution_details, im.ingested_at
                FROM ingest_mentions im
                JOIN latest_batch lb ON lb.batch_id = im.batch_id
                WHERE im.author_id = %s
                ORDER BY im.source_row_num ASC
                """,
                (author_id,),
            )
            mentions = [dict(m) for m in cur.fetchall()]

            cur.execute(
                """
                SELECT
                    record_id, source_name, source_entity_id, source_url,
                    claimed_name, birth_year, death_year, birth_date, death_date,
                    nationality, primary_language, short_bio, work_count,
                    extra_data, payload_hash, fetched_at
                FROM author_source_records
                WHERE author_id = %s
                ORDER BY source_name ASC, fetched_at DESC, record_id DESC
                """,
                (author_id,),
            )
            source_records = [dict(sr) for sr in cur.fetchall()]

        detail = dict(row)
        detail["mention_count"] = len(mentions)
        detail["mentions"] = mentions
        detail["source_records"] = source_records
        return detail

    def get_conflicts(self) -> list[dict[str, Any]]:
        with self._connect() as conn, conn.cursor() as cur:
            cur.execute(
                """
                SELECT
                    author_id::TEXT AS author_id,
                    canonical_name, field_name, resolution_outcome,
                    winning_value, values_by_source, distinct_value_count, updated_at
                FROM v_author_conflicts
                ORDER BY canonical_name ASC, field_name ASC
                """
            )
            return [dict(r) for r in cur.fetchall()]

    def get_mentions(self) -> list[dict[str, Any]]:
        with self._connect() as conn, conn.cursor() as cur:
            cur.execute(
                """
                WITH latest_batch AS (
                    SELECT batch_id FROM ingest_mentions
                    GROUP BY batch_id ORDER BY MAX(ingested_at) DESC LIMIT 1
                )
                SELECT
                    im.mention_id, im.batch_id, im.source_origin, im.source_row_num,
                    im.raw_name, im.normalized_name, im.extracted_hints,
                    im.author_id::TEXT AS author_id, im.resolution_status,
                    im.match_method, im.match_confidence, im.resolution_details,
                    im.ingested_at, a.canonical_name AS author_canonical_name
                FROM ingest_mentions im
                JOIN latest_batch lb ON lb.batch_id = im.batch_id
                LEFT JOIN authors a ON a.author_id = im.author_id
                ORDER BY im.source_row_num ASC
                """
            )
            return [dict(r) for r in cur.fetchall()]


def create_store(
    *,
    data_dir: Path = DEFAULT_DATA_DIR,
    database_url: str | None = None,
    prefer_db: bool = True,
) -> PostgresStore | ProcessedFilesStore:
    """Connect to live PostgreSQL when available, else load from ``data/processed/``."""
    db_url = database_url or os.environ.get("DATABASE_URL")
    if prefer_db and db_url:
        try:
            store = PostgresStore(db_url)
            logger.info("Dashboard connected to live PostgreSQL")
            return store
        except Exception as exc:
            logger.info("PostgreSQL unavailable (%s); falling back to %s", exc, data_dir)
    return ProcessedFilesStore(data_dir)


def build_server(
    store: PostgresStore | ProcessedFilesStore,
    *,
    host: str = "127.0.0.1",
    port: int = 8000,
) -> ThreadingHTTPServer:
    index_html = (STATIC_DIR / "index.html").read_bytes()

    class DashboardHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            logger.debug("%s - %s", self.address_string(), format % args)

        def _send_bytes(self, body: bytes, content_type: str, status: int = HTTPStatus.OK) -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _send_json(self, payload: Any, status: int = HTTPStatus.OK) -> None:
            encoded = json.dumps(
                payload,
                ensure_ascii=False,
                default=_json_default,
            ).encode("utf-8")
            self._send_bytes(encoded, "application/json; charset=utf-8", status=status)

        def do_GET(self) -> None:  # noqa: N802
            parsed = urlparse(self.path)
            path = parsed.path

            if path in {"/", "/index.html"}:
                self._send_bytes(index_html, "text/html; charset=utf-8")
                return

            if path == "/api/summary":
                self._send_json(store.get_summary())
                return

            if path == "/api/authors":
                self._send_json(store.get_authors())
                return

            if path.startswith("/api/authors/"):
                author_id = unquote(path[len("/api/authors/") :]).strip("/")
                detail = store.get_author_detail(author_id)
                if detail is None:
                    self._send_json({"error": "author_not_found", "author_id": author_id}, status=HTTPStatus.NOT_FOUND)
                    return
                self._send_json(detail)
                return

            if path == "/api/conflicts":
                self._send_json(store.get_conflicts())
                return

            if path == "/api/mentions":
                self._send_json(store.get_mentions())
                return

            self._send_json({"error": "not_found", "path": path}, status=HTTPStatus.NOT_FOUND)

    return ThreadingHTTPServer((host, port), DashboardHandler)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m src.dashboard",
        description="Run the Hamelyn technical author & lineage inspection dashboard.",
    )
    parser.add_argument("--host", default="127.0.0.1", help="Bind address (default: 127.0.0.1)")
    parser.add_argument("--port", type=int, default=8000, help="Port to listen on (default: 8000)")
    parser.add_argument(
        "--data-dir",
        type=Path,
        default=DEFAULT_DATA_DIR,
        help="Path to processed CSV/JSON exports (default: data/processed)",
    )
    parser.add_argument(
        "--files-only",
        action="store_true",
        help="Skip PostgreSQL check and read directly from data/processed/",
    )
    args = parser.parse_args(argv)

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    store = create_store(data_dir=args.data_dir, prefer_db=not args.files_only)
    server = build_server(store, host=args.host, port=args.port)
    url = f"http://{args.host}:{args.port}"
    print(f"Hamelyn Technical Dashboard running at {url} (backend={store.backend_name})", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
