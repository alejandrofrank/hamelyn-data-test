"""Unit tests for src/storage.py (via in-memory fake cursor) and src/export.py."""

from __future__ import annotations

from contextlib import contextmanager
import csv
from datetime import datetime, timezone
from decimal import Decimal
import json
from pathlib import Path
import tempfile
import unittest
from typing import Any, Iterator

import pyarrow as pa
import pyarrow.parquet as pq

from src.export import export_all
from src.models import CandidateSummary, NormalizedMention, ResolutionDecision, SourceObservation
from src.storage import PostgresRepository, compute_advisory_lock_key


class _FakeCursor:
    """Minimal scripted cursor for testing PostgresRepository SQL & control flow."""

    def __init__(self, scripted_results: list[list[dict[str, Any]]]) -> None:
        self.executed: list[tuple[str, Any]] = []
        self._queue = list(scripted_results)
        self._current: list[dict[str, Any]] = []

    def __enter__(self) -> _FakeCursor:
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        return None

    def execute(self, sql: str, params: Any = None) -> None:
        self.executed.append((sql.strip(), params))
        if self._queue:
            self._current = self._queue.pop(0)
        else:
            self._current = []

    def fetchone(self) -> dict[str, Any] | None:
        return self._current[0] if self._current else None

    def fetchall(self) -> list[dict[str, Any]]:
        return list(self._current)


class _FakeConn:
    def __init__(self, scripted_results: list[list[dict[str, Any]]]) -> None:
        self.cursor_obj = _FakeCursor(scripted_results)
        self.transactions = 0

    @contextmanager
    def transaction(self) -> Iterator[None]:
        self.transactions += 1
        yield

    def cursor(self) -> _FakeCursor:
        return self.cursor_obj

    def close(self) -> None:
        return None


class _FakeRepoForExport:
    """Stub repository returning realistic rows matching Postgres views/tables."""

    def __init__(self, *, empty: bool = False) -> None:
        self.empty = empty

    def fetch_authors_enriched(self) -> list[dict[str, Any]]:
        if self.empty:
            return []
        return [
            {
                "author_id": "11111111-1111-1111-1111-111111111111",
                "canonical_name": "Gabriela Mistral",
                "aliases": ["Gabriela Mistral", "Lucila Godoy Alcayaga"],
                "birth_year": 1889,
                "death_year": 1957,
                "birth_date": "1889-04-07",
                "death_date": "1957-01-10",
                "nationality": "Chile",
                "primary_language": "Spanish",
                "short_bio": "Chilean poet and diplomat, first Latin American Nobel laureate.",
                "work_count": 112,
                "external_ids": {"wikidata": "Q80871", "openlibrary": "OL428121A"},
                "extra_data_by_source": {"wikidata": {"awards": ["Nobel Prize"]}},
                "field_provenance": {
                    "birth_year": {"status": "majority", "sources": ["wikidata", "wikipedia"]}
                },
                "conflicts": {
                    "birth_year": {
                        "outcome": "majority_resolved",
                        "winning_value": 1889,
                        "values_by_source": {
                            "openlibrary": 1890,
                            "wikidata": 1889,
                            "wikipedia": 1889,
                        },
                        "distinct_value_count": 2,
                    }
                },
                "has_conflicts": True,
                "sources": ["openlibrary", "wikidata", "wikipedia"],
                "source_count": 3,
                "enriched_by": "majority_vote_v1",
                "source_hashes_used": ["aaa", "bbb", "ccc"],
                "updated_at": datetime(2026, 12, 20, 18, 0, tzinfo=timezone.utc),
            }
        ]

    def fetch_author_conflicts(self) -> list[dict[str, Any]]:
        if self.empty:
            return []
        return [
            {
                "author_id": "11111111-1111-1111-1111-111111111111",
                "canonical_name": "Gabriela Mistral",
                "field_name": "birth_year",
                "resolution_outcome": "majority_resolved",
                "winning_value": "1889",
                "values_by_source": {
                    "openlibrary": 1890,
                    "wikidata": 1889,
                    "wikipedia": 1889,
                },
                "distinct_value_count": 2,
                "updated_at": datetime(2026, 12, 20, 18, 0, tzinfo=timezone.utc),
            }
        ]

    def fetch_latest_mentions(self, batch_id: str | None = None) -> list[dict[str, Any]]:
        if self.empty:
            return []
        return [
            {
                "mention_id": 1,
                "batch_id": batch_id or "batch-001",
                "source_origin": "authors_seed.csv",
                "source_row_num": 13,
                "raw_name": "Lucila Godoy Alcayaga",
                "normalized_name": "Lucila Godoy Alcayaga",
                "extracted_hints": {},
                "author_id": "11111111-1111-1111-1111-111111111111",
                "resolution_status": "matched",
                "match_method": "wikidata_alias",
                "match_confidence": Decimal("0.980"),
                "resolution_details": {"canonical_name": "Gabriela Mistral"},
                "ingested_at": datetime(2026, 12, 20, 18, 0, tzinfo=timezone.utc),
            },
            {
                "mention_id": 2,
                "batch_id": batch_id or "batch-001",
                "source_origin": "authors_seed.csv",
                "source_row_num": 150,
                "raw_name": "Anónimo",
                "normalized_name": "Anónimo",
                "extracted_hints": {},
                "author_id": None,
                "resolution_status": "non_person",
                "match_method": "sentinel_filter",
                "match_confidence": Decimal("1.000"),
                "resolution_details": {"non_person_reason": "collective_or_unknown"},
                "ingested_at": datetime(2026, 12, 20, 18, 0, tzinfo=timezone.utc),
            },
        ]

    def fetch_dq_summary(self) -> dict[str, Any]:
        if self.empty:
            return {
                "latest_batch_id": None,
                "total_mentions": 0,
                "matched_mentions": 0,
                "ambiguous_mentions": 0,
                "unresolved_mentions": 0,
                "non_person_mentions": 0,
                "unique_canonical_authors": 0,
                "duplicates_merged": 0,
                "authors_3_sources": 0,
                "authors_2_sources": 0,
                "authors_1_source": 0,
                "authors_with_conflicts": 0,
                "conflicts_majority_resolved": 0,
                "conflicts_tied_null": 0,
                "pct_birth_year_filled": 0.0,
                "pct_nationality_filled": 0.0,
                "pct_bio_filled": 0.0,
                "pct_work_count_filled": 0.0,
            }
        return {
            "latest_batch_id": "batch-001",
            "total_mentions": 2,
            "matched_mentions": 1,
            "ambiguous_mentions": 0,
            "unresolved_mentions": 0,
            "non_person_mentions": 1,
            "unique_canonical_authors": 1,
            "duplicates_merged": 0,
            "authors_3_sources": 1,
            "authors_2_sources": 0,
            "authors_1_source": 0,
            "authors_with_conflicts": 1,
            "conflicts_majority_resolved": 1,
            "conflicts_tied_null": 0,
            "pct_birth_year_filled": 100.0,
            "pct_nationality_filled": 100.0,
            "pct_bio_filled": 100.0,
            "pct_work_count_filled": 100.0,
        }

    def fetch_ambiguous_and_unresolved(
        self,
        batch_id: str | None = None,
    ) -> list[dict[str, Any]]:
        if self.empty:
            return []
        return [
            {
                "mention_id": 2,
                "batch_id": batch_id or "batch-001",
                "source_origin": "authors_seed.csv",
                "source_row_num": 150,
                "raw_name": "Anónimo",
                "normalized_name": "Anónimo",
                "extracted_hints": {},
                "author_id": None,
                "resolution_status": "non_person",
                "match_method": "sentinel_filter",
                "match_confidence": 1.0,
                "resolution_details": {"non_person_reason": "collective_or_unknown"},
                "ingested_at": datetime(2026, 12, 20, 18, 0, tzinfo=timezone.utc),
            }
        ]


class TestStorageHelpersAndFlows(unittest.TestCase):
    def test_advisory_lock_key_priority(self) -> None:
        self.assertEqual(
            compute_advisory_lock_key(
                {"isni": "0001", "openlibrary": "OL1A", "wikidata": "Q80871"},
                ["gabriela mistral"],
            ),
            "ext:wikidata:Q80871",
        )
        self.assertEqual(
            compute_advisory_lock_key(
                {"viaf": "123", "openlibrary": "OL1A"},
                ["gabriela mistral"],
            ),
            "ext:openlibrary:OL1A",
        )
        self.assertEqual(
            compute_advisory_lock_key({"viaf": "123", "isni": "456"}, ["x"]),
            "ext:viaf:123",
        )
        self.assertEqual(
            compute_advisory_lock_key({"isni": "456", "goodreads": "789"}, ["x"]),
            "ext:isni:456",
        )
        self.assertEqual(
            compute_advisory_lock_key({"goodreads": "789", "bnf": "111"}, ["x"]),
            "ext:bnf:111",
        )
        self.assertEqual(
            compute_advisory_lock_key({}, ["gabriela mistral"]),
            "norm:gabriela mistral",
        )

    def test_upsert_resolved_author_inserts_with_advisory_lock(self) -> None:
        fake_conn = _FakeConn(
            [
                [],  # pg_advisory_xact_lock
                [],  # find by external_ids -> miss
                [],  # find by norm_keys -> miss
                [{"author_id": "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"}],  # INSERT authors
                [],  # INSERT external_id wikidata
                [],  # INSERT source_record
            ]
        )
        repo = PostgresRepository("postgresql://unused", conn=fake_conn)
        mention = NormalizedMention(
            row_num=13,
            raw_name="Lucila Godoy Alcayaga",
            cleaned_name="Lucila Godoy Alcayaga",
            query_name="Lucila Godoy Alcayaga",
            normalized_key="lucila godoy alcayaga",
            token_count=3,
        )
        decision = ResolutionDecision(
            mention=mention,
            status="matched",
            match_method="wikidata_alias",
            confidence=0.98,
            canonical_name="Gabriela Mistral",
            aliases=["Gabriela Mistral", "Lucila Godoy Alcayaga"],
            normalized_keys=["gabriela mistral", "lucila godoy alcayaga"],
            external_ids={"wikidata": "Q80871"},
            observations=[
                SourceObservation(
                    source_name="wikidata",
                    source_entity_id="Q80871",
                    claimed_name="Gabriela Mistral",
                    birth_year=1889,
                    nationality="Chile",
                    raw_payload={"id": "Q80871"},
                )
            ],
        )

        aid = repo.upsert_resolved_author(decision)
        self.assertEqual(aid, "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa")
        self.assertEqual(fake_conn.transactions, 1)
        first_sql, first_params = fake_conn.cursor_obj.executed[0]
        self.assertIn("pg_advisory_xact_lock", first_sql)
        self.assertEqual(first_params, ("ext:wikidata:Q80871",))

    def test_upsert_resolved_author_merges_existing_aliases_and_keys(self) -> None:
        existing_id = "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb"
        fake_conn = _FakeConn(
            [
                [],  # pg_advisory_xact_lock
                [{"author_id": existing_id, "merged_into_author_id": None}],  # find by ext_ids
                [
                    {
                        "aliases": ["Gabriela Mistral"],
                        "normalized_keys": ["gabriela mistral"],
                    }
                ],  # SELECT ... FOR UPDATE
                [],  # UPDATE authors
                [],  # INSERT author_external_ids
            ]
        )
        repo = PostgresRepository("postgresql://unused", conn=fake_conn)
        mention = NormalizedMention(
            row_num=13,
            raw_name="Lucila Godoy Alcayaga",
            cleaned_name="Lucila Godoy Alcayaga",
            query_name="Lucila Godoy Alcayaga",
            normalized_key="lucila godoy alcayaga",
            token_count=3,
        )
        decision = ResolutionDecision(
            mention=mention,
            status="matched",
            match_method="wikidata_alias",
            confidence=0.98,
            canonical_name="Gabriela Mistral",
            aliases=["Lucila Godoy Alcayaga"],
            normalized_keys=["lucila godoy alcayaga"],
            external_ids={"wikidata": "Q80871"},
            observations=[],
        )

        aid = repo.upsert_resolved_author(decision)
        self.assertEqual(aid, existing_id)
        update_calls = [
            params
            for sql, params in fake_conn.cursor_obj.executed
            if sql.startswith("UPDATE authors")
        ]
        self.assertEqual(len(update_calls), 1)
        merged_aliases, merged_keys, updated_id = update_calls[0]
        self.assertEqual(updated_id, existing_id)
        self.assertIn("Gabriela Mistral", merged_aliases)
        self.assertIn("Lucila Godoy Alcayaga", merged_aliases)
        self.assertIn("gabriela mistral", merged_keys)
        self.assertIn("lucila godoy alcayaga", merged_keys)

    def test_refresh_authors_enriched_skips_unchanged_and_updates_changed(self) -> None:
        obs_hash = "hash_unchanged"
        obs_hash_changed = "hash_new"
        fake_conn = _FakeConn(
            [
                # 1. Active authors query
                [
                    {
                        "author_id": "11111111-1111-1111-1111-111111111111",
                        "canonical_name": "Unchanged Author",
                        "aliases": [],
                        "existing_hashes": [obs_hash],
                    },
                    {
                        "author_id": "22222222-2222-2222-2222-222222222222",
                        "canonical_name": "Changed Author",
                        "aliases": [],
                        "existing_hashes": ["hash_old"],
                    },
                ],
                # 2. External IDs query
                [],
                # 3. Latest source records query
                [
                    {
                        "author_id": "11111111-1111-1111-1111-111111111111",
                        "source_name": "wikidata",
                        "source_entity_id": "Q1",
                        "source_url": None,
                        "claimed_name": "Unchanged Author",
                        "claimed_aliases": [],
                        "birth_year": 1950,
                        "death_year": None,
                        "birth_date": "1950",
                        "death_date": None,
                        "nationality": "Spain",
                        "primary_language": "Spanish",
                        "short_bio": None,
                        "work_count": None,
                        "extra_data": {},
                        "raw_payload": {"v": 1},
                        "payload_hash": obs_hash,
                    },
                    {
                        "author_id": "22222222-2222-2222-2222-222222222222",
                        "source_name": "wikidata",
                        "source_entity_id": "Q2",
                        "source_url": None,
                        "claimed_name": "Changed Author",
                        "claimed_aliases": [],
                        "birth_year": 1960,
                        "death_year": None,
                        "birth_date": "1960",
                        "death_date": None,
                        "nationality": "Chile",
                        "primary_language": "Spanish",
                        "short_bio": "Bio",
                        "work_count": None,
                        "extra_data": {},
                        "raw_payload": {"v": 2},
                        "payload_hash": obs_hash_changed,
                    },
                ],
                # 4. Upsert authors_enriched for Changed Author only
                [],
            ]
        )
        repo = PostgresRepository("postgresql://unused", conn=fake_conn)
        stats = repo.refresh_authors_enriched()
        self.assertEqual(stats, {"refreshed": 1, "skipped_unchanged": 1})
        upsert_calls = [
            sql for sql, _ in fake_conn.cursor_obj.executed if "INSERT INTO authors_enriched" in sql
        ]
        self.assertEqual(len(upsert_calls), 1)

    def test_record_mention_upserts_details_and_clamps_confidence(self) -> None:
        fake_conn = _FakeConn([[]])
        repo = PostgresRepository("postgresql://unused", conn=fake_conn)
        mention = NormalizedMention(
            row_num=172,
            raw_name="Shelley",
            cleaned_name="Shelley",
            query_name="Shelley",
            normalized_key="shelley",
            token_count=1,
        )
        decision = ResolutionDecision(
            mention=mention,
            status="ambiguous",
            match_method="single_token_ambiguous",
            confidence=0.4567,
            candidates=[
                CandidateSummary("wikidata", "Q47152", "Mary Shelley", score=0.5),
                CandidateSummary("wikidata", "Q93343", "Percy Bysshe Shelley", score=0.5),
            ],
        )
        repo.record_mention("batch-1", "authors_seed.csv", decision, None)
        sql, params = fake_conn.cursor_obj.executed[0]
        self.assertIn("ON CONFLICT (batch_id, source_origin, source_row_num) DO UPDATE", sql)
        self.assertEqual(params[0], "batch-1")
        self.assertEqual(params[2], 172)
        self.assertIsNone(params[6])
        self.assertEqual(params[7], "ambiguous")
        self.assertEqual(params[9], 0.457)


class TestExportAll(unittest.TestCase):
    def test_export_all_writes_valid_parquet_csv_json_and_md(self) -> None:
        repo = _FakeRepoForExport()
        with tempfile.TemporaryDirectory() as tmp:
            paths = export_all(repo, Path(tmp), batch_id="batch-001")  # type: ignore[arg-type]
            self.assertEqual(
                set(paths.keys()),
                {
                    "authors_enriched_parquet",
                    "authors_enriched_csv",
                    "author_conflicts_csv",
                    "ingest_mentions_csv",
                    "dq_report_json",
                    "dq_report_md",
                },
            )
            for path in paths.values():
                self.assertTrue(path.exists(), f"Missing exported file: {path}")

            # Verify Parquet types & round-trip data
            table = pq.read_table(paths["authors_enriched_parquet"])
            self.assertEqual(table.num_rows, 1)
            self.assertEqual(table.schema.field("aliases").type, pa.list_(pa.string()))
            self.assertEqual(table.schema.field("sources").type, pa.list_(pa.string()))
            self.assertEqual(table.schema.field("external_ids").type, pa.string())

            row = table.to_pylist()[0]
            self.assertEqual(row["canonical_name"], "Gabriela Mistral")
            self.assertEqual(row["aliases"], ["Gabriela Mistral", "Lucila Godoy Alcayaga"])
            self.assertEqual(json.loads(row["external_ids"])["wikidata"], "Q80871")
            self.assertEqual(
                json.loads(row["conflicts"])["birth_year"]["outcome"],
                "majority_resolved",
            )

            # Verify CSVs
            with paths["authors_enriched_csv"].open("r", encoding="utf-8", newline="") as f:
                enriched_rows = list(csv.DictReader(f))
            self.assertEqual(len(enriched_rows), 1)
            self.assertEqual(enriched_rows[0]["canonical_name"], "Gabriela Mistral")

            with paths["author_conflicts_csv"].open("r", encoding="utf-8", newline="") as f:
                conflict_rows = list(csv.DictReader(f))
            self.assertEqual(len(conflict_rows), 1)
            self.assertEqual(conflict_rows[0]["field_name"], "birth_year")

            with paths["ingest_mentions_csv"].open("r", encoding="utf-8", newline="") as f:
                mention_rows = list(csv.DictReader(f))
            self.assertEqual(len(mention_rows), 2)

            # Verify DQ JSON & Markdown
            dq_json = json.loads(paths["dq_report_json"].read_text(encoding="utf-8"))
            self.assertEqual(dq_json["batch_id"], "batch-001")
            self.assertEqual(dq_json["summary"]["unique_canonical_authors"], 1)
            self.assertEqual(dq_json["conflicts_by_field"]["birth_year"]["majority_resolved"], 1)
            self.assertEqual(dq_json["non_matched_breakdown"]["counts_by_status"]["non_person"], 1)

            dq_md = paths["dq_report_md"].read_text(encoding="utf-8")
            self.assertIn("Author Enrichment Data Quality Report", dq_md)
            self.assertIn("Gabriela Mistral", dq_md)
            self.assertIn("Anónimo", dq_md)

    def test_export_all_handles_empty_database(self) -> None:
        repo = _FakeRepoForExport(empty=True)
        with tempfile.TemporaryDirectory() as tmp:
            paths = export_all(repo, Path(tmp))  # type: ignore[arg-type]
            table = pq.read_table(paths["authors_enriched_parquet"])
            self.assertEqual(table.num_rows, 0)
            self.assertEqual(table.schema.field("aliases").type, pa.list_(pa.string()))
            dq_md = paths["dq_report_md"].read_text(encoding="utf-8")
            self.assertIn("No cross-source conflicts detected", dq_md)


if __name__ == "__main__":
    unittest.main()
