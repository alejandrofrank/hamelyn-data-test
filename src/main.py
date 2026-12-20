"""CLI entrypoint for the Hamelyn enriched authors pipeline.

Executes the end-to-end flow:
1. Load & normalize raw seed CSV rows (100% traceability).
2. Pre-deduplicate unique normalized keys and prefetch 3 public sources concurrently
   (Wikidata, Open Library, Wikipedia EN/ES) through the polite disk-cached HTTP client.
3. Commit entities incrementally through the PostgreSQL ACID barrier
   (``pg_advisory_xact_lock`` + ``author_external_ids`` PK) and optional Redis coordinator.
4. Materialize the persisted ``authors_enriched`` serving table via 3-source majority voting.
5. Export Parquet, CSV, conflict audit, and data quality reports to ``data/processed/``.
"""

from __future__ import annotations

import argparse
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor, as_completed
import csv
from dataclasses import replace
from datetime import datetime, timezone
import logging
from pathlib import Path
import time
from typing import Any

from src.config import Settings
from src.coordinator import build_coordinator
from src.export import export_all
from src.http_client import CachedHttpClient
from src.models import NormalizedMention, ResolutionDecision
from src.normalize import normalize_mention
from src.resolver import AuthorResolver
from src.sources.openlibrary import OpenLibraryClient
from src.sources.wikidata import WikidataClient
from src.sources.wikipedia import WikipediaClient
from src.storage import PostgresRepository

logger = logging.getLogger(__name__)

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_SCHEMA_SQL = PROJECT_ROOT / "sql" / "schema.sql"
DEFAULT_VIEWS_SQL = PROJECT_ROOT / "sql" / "views.sql"


def read_seed_mentions(csv_path: Path, limit: int | None = None) -> list[NormalizedMention]:
    """Read and normalize all rows from ``authors_seed.csv`` preserving exact file line numbers."""
    mentions: list[NormalizedMention] = []
    with csv_path.open("r", encoding="utf-8", newline="") as handle:
        reader = csv.reader(handle)
        header = next(reader, None)
        if header is None:
            return mentions
        for idx, row in enumerate(reader, start=2):
            raw_name = row[0] if row else ""
            mentions.append(normalize_mention(row_num=idx, raw_name=raw_name))
            if limit is not None and len(mentions) >= limit:
                break
    return mentions


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m src.main",
        description="Build the Hamelyn enriched book-authors PostgreSQL database and exports.",
    )
    parser.add_argument(
        "--input",
        type=Path,
        default=None,
        help="Path to input seed CSV (default: INPUT_CSV_PATH or data/raw/authors_seed.csv).",
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=None,
        help="Directory for Parquet/CSV/DQ exports (default: OUTPUT_DIR or data/processed).",
    )
    parser.add_argument(
        "--batch-id",
        type=str,
        default=None,
        help="Explicit batch_id for ingest_mentions (default: UTC timestamp).",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=None,
        help="Optional row limit for quick smoke tests.",
    )
    parser.add_argument(
        "--concurrency",
        type=int,
        default=None,
        help="Worker threads for concurrent external API prefetching (default: API_CONCURRENCY).",
    )
    parser.add_argument(
        "--offline",
        action="store_true",
        help="Replay strictly from disk cache without making live HTTP calls.",
    )
    parser.add_argument(
        "--force-reconcile",
        action="store_true",
        help="Recompute all rows in authors_enriched even if source payload hashes are unchanged.",
    )
    parser.add_argument(
        "--skip-export",
        action="store_true",
        help="Skip writing Parquet/CSV/DQ files to output directory.",
    )
    return parser


def run_pipeline(
    settings: Settings,
    *,
    batch_id: str | None = None,
    limit: int | None = None,
    force_reconcile: bool = False,
    skip_export: bool = False,
) -> dict[str, Any]:
    """Execute the complete enrichment pipeline and return execution summary metrics."""
    started = time.perf_counter()
    resolved_batch_id = batch_id or datetime.now(timezone.utc).strftime("run_%Y%m%dT%H%M%SZ")
    source_origin = settings.input_csv_path.name

    logger.info(
        "Starting Hamelyn author pipeline | batch_id=%s input=%s redis_enabled=%s offline=%s concurrency=%d",
        resolved_batch_id,
        settings.input_csv_path,
        settings.redis_enabled,
        settings.offline_only,
        settings.api_concurrency,
    )

    # 1. Ingest & Normalize raw seed rows
    mentions = read_seed_mentions(settings.input_csv_path, limit=limit)
    logger.info("Loaded %d raw rows from %s", len(mentions), settings.input_csv_path)

    coordinator = build_coordinator(
        enabled=settings.redis_enabled,
        redis_url=settings.redis_url,
    )

    try:
        with (
            CachedHttpClient(
                cache_dir=settings.http_cache_dir,
                user_agent=settings.user_agent,
                timeout_seconds=settings.request_timeout_seconds,
                offline_only=settings.offline_only,
            ) as http_client,
            PostgresRepository(settings.database_url) as repo,
        ):
            repo.init_schema(DEFAULT_SCHEMA_SQL, DEFAULT_VIEWS_SQL)
            known_keys = repo.get_all_known_keys()
            logger.info("Warmed local alias index with %d existing keys from PostgreSQL", len(known_keys))

            wikidata = WikidataClient(http_client)
            openlibrary = OpenLibraryClient(http_client)
            wikipedia = WikipediaClient(http_client)
            resolver = AuthorResolver(
                wikidata=wikidata,
                openlibrary=openlibrary,
                wikipedia=wikipedia,
                coordinator=coordinator,
                repo=repo,
            )

            # 2. Identify first representative mention per unique normalized key not yet in local registry
            #    so external API extraction can run politely in parallel without duplicate requests.
            def _prefetch_key(mention_obj: NormalizedMention) -> tuple[str, Any, Any]:
                hints = mention_obj.extracted_hints or {}
                return (
                    mention_obj.normalized_key,
                    hints.get("birth_year"),
                    hints.get("death_year"),
                )

            pending_by_key: dict[tuple[str, Any, Any], NormalizedMention] = {}
            for m in mentions:
                if m.is_non_person or not m.normalized_key:
                    continue
                if m.normalized_key in known_keys and not (
                    (m.extracted_hints or {}).get("birth_year")
                    or (m.extracted_hints or {}).get("death_year")
                ):
                    continue
                pkey = _prefetch_key(m)
                if pkey not in pending_by_key:
                    pending_by_key[pkey] = m

            logger.info(
                "Pre-clean collapsed %d rows -> %d unique lookup keys needing external resolution",
                len(mentions),
                len(pending_by_key),
            )

            prefetched: dict[tuple[str, Any, Any], ResolutionDecision] = {}
            if pending_by_key:
                # Use a read-only resolver without DB handle inside worker threads for pure HTTP prefetching.
                fetch_resolver = AuthorResolver(
                    wikidata=wikidata,
                    openlibrary=openlibrary,
                    wikipedia=wikipedia,
                    coordinator=coordinator,
                    repo=None,
                )

                def _resolve_one(
                    item: tuple[tuple[str, Any, Any], NormalizedMention],
                ) -> tuple[tuple[str, Any, Any], ResolutionDecision]:
                    key, mention_obj = item
                    return key, fetch_resolver.resolve_external(mention_obj, known_keys=known_keys)

                total_keys = len(pending_by_key)
                completed = 0
                if settings.api_concurrency <= 1:
                    for item in pending_by_key.items():
                        k, dec = _resolve_one(item)
                        prefetched[k] = dec
                        completed += 1
                        if completed % 50 == 0 or completed == total_keys:
                            logger.info("External extraction progress: %d/%d unique keys", completed, total_keys)
                else:
                    with ThreadPoolExecutor(max_workers=settings.api_concurrency) as pool:
                        futures = {
                            pool.submit(_resolve_one, item): item[0]
                            for item in pending_by_key.items()
                        }
                        for fut in as_completed(futures):
                            k = futures[fut]
                            try:
                                key_out, dec = fut.result()
                                prefetched[key_out] = dec
                            except Exception as exc:
                                logger.exception("Failed resolving key %r: %s", k, exc)
                                prefetched[k] = ResolutionDecision(
                                    mention=pending_by_key[k],
                                    status="unresolved",
                                    match_method="fetch_error",
                                    confidence=0.0,
                                )
                            completed += 1
                            if completed % 50 == 0 or completed == total_keys:
                                logger.info("External extraction progress: %d/%d unique keys", completed, total_keys)

            # 3. Commit in deterministic row order so incremental alias matching & merge lineage
            #    faithfully reflects first-seen -> local_alias_hit / external_id_merge behavior.
            status_counts: dict[str, int] = {"matched": 0, "ambiguous": 0, "unresolved": 0, "non_person": 0}
            method_counts: dict[str, int] = {}

            for mention in mentions:
                # Always attempt fast local registry hit first (catches exact dupes AND cross-alias
                # hits like "Lucila Godoy Alcayaga" -> "Gabriela Mistral" once indexed!).
                local_decision = resolver.resolve_local(mention, known_keys=known_keys)
                if local_decision is not None:
                    author_id = local_decision.matched_author_id
                    repo.record_mention(resolved_batch_id, source_origin, local_decision, author_id)
                    status_counts[local_decision.status] = status_counts.get(local_decision.status, 0) + 1
                    method_counts[local_decision.match_method] = method_counts.get(local_decision.match_method, 0) + 1
                    continue

                decision = prefetched.get(_prefetch_key(mention))
                if decision is None:
                    decision = resolver.resolve_external(mention, known_keys=known_keys)
                else:
                    # Bind this exact mention (row_num, raw_name, hints) onto the prefetched resolution.
                    decision = replace(decision, mention=mention)

                author_id: str | None = None
                if decision.status == "matched":
                    # Check if an earlier row in this run already created this entity via external ID!
                    existing_by_ext = (
                        repo.find_author_by_external_ids(decision.external_ids)
                        if decision.external_ids
                        else None
                    )
                    if existing_by_ext is not None:
                        decision = replace(
                            decision,
                            match_method="external_id_merge",
                            matched_author_id=existing_by_ext,
                        )

                    author_id = repo.upsert_resolved_author(decision)

                    # Warm in-memory & optional Redis caches with every safe normalized key for this entity.
                    keys_to_cache = list(decision.normalized_keys)
                    if mention.normalized_key and mention.normalized_key not in keys_to_cache:
                        # Only add single-token query key if already deemed safe by resolver
                        if mention.token_count >= 2:
                            keys_to_cache.append(mention.normalized_key)
                    for k in keys_to_cache:
                        known_keys[k] = author_id
                    if keys_to_cache:
                        coordinator.set_cached_author_id(keys_to_cache, author_id)

                repo.record_mention(resolved_batch_id, source_origin, decision, author_id)
                status_counts[decision.status] = status_counts.get(decision.status, 0) + 1
                method_counts[decision.match_method] = method_counts.get(decision.match_method, 0) + 1

            # 4. Materialize persisted physical serving table `authors_enriched` (3-source majority vote)
            reconcile_stats = repo.refresh_authors_enriched(force=force_reconcile)
            logger.info("Reconciled authors_enriched: %s", reconcile_stats)

            # 5. Export deliverables & DQ summary
            exported: dict[str, Path] = {}
            if not skip_export:
                exported = export_all(repo, settings.output_dir, batch_id=resolved_batch_id)
                logger.info("Exported %d artifacts to %s", len(exported), settings.output_dir)

            dq_summary = repo.fetch_dq_summary()
            http_stats = http_client.get_stats()
            elapsed = round(time.perf_counter() - started, 2)

            summary = {
                "batch_id": resolved_batch_id,
                "elapsed_seconds": elapsed,
                "status_counts": status_counts,
                "method_counts": method_counts,
                "reconcile_stats": reconcile_stats,
                "http_stats": http_stats,
                "dq_summary": dq_summary,
                "exported_files": {k: str(v) for k, v in exported.items()},
            }
            logger.info(
                "Pipeline complete in %.2fs | matched=%d ambiguous=%d unresolved=%d non_person=%d | "
                "canonical_authors=%s dupes_merged=%s | http_hits=%d http_misses=%d",
                elapsed,
                status_counts.get("matched", 0),
                status_counts.get("ambiguous", 0),
                status_counts.get("unresolved", 0),
                status_counts.get("non_person", 0),
                dq_summary.get("unique_canonical_authors"),
                dq_summary.get("duplicates_merged"),
                http_stats.get("hits", 0),
                http_stats.get("misses", 0),
            )
            return summary
    finally:
        coordinator.close()


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_arg_parser()
    args = parser.parse_args(argv)

    base = Settings.from_env()
    settings = replace(
        base,
        input_csv_path=args.input if args.input is not None else base.input_csv_path,
        output_dir=args.output_dir if args.output_dir is not None else base.output_dir,
        api_concurrency=args.concurrency if args.concurrency is not None else base.api_concurrency,
        offline_only=True if args.offline else base.offline_only,
    )

    logging.basicConfig(
        level=getattr(logging, settings.log_level, logging.INFO),
        format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
    )

    run_pipeline(
        settings,
        batch_id=args.batch_id,
        limit=args.limit,
        force_reconcile=args.force_reconcile,
        skip_export=args.skip_export,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
