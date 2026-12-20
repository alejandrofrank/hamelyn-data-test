"""Live PostgreSQL Data Quality & Entity Resolution Integration Tests.

Runs automatically when PostgreSQL is reachable at DATABASE_URL and populated by the pipeline
(for example: `docker compose run --rm pipeline pytest -v`). Skips cleanly in offline/DB-less unit runs.
"""

from __future__ import annotations

import os
import unittest

try:
    import psycopg
    from psycopg.rows import dict_row
except ImportError:  # pragma: no cover
    psycopg = None  # type: ignore[assignment]
    dict_row = None  # type: ignore[assignment]


def _get_live_connection():
    if psycopg is None:
        return None
    db_url = os.environ.get(
        "DATABASE_URL",
        "postgresql://hamelyn:hamelyn@localhost:5432/hamelyn_authors",
    )
    try:
        conn = psycopg.connect(db_url, connect_timeout=3, row_factory=dict_row)
        with conn.cursor() as cur:
            cur.execute("SELECT COUNT(*) AS cnt FROM ingest_mentions")
            row = cur.fetchone()
            if not row or row["cnt"] == 0:
                conn.close()
                return None
        return conn
    except Exception:
        return None


class TestLivePostgresDQ(unittest.TestCase):
    conn = None

    @classmethod
    def setUpClass(cls) -> None:
        cls.conn = _get_live_connection()
        if cls.conn is None:
            raise unittest.SkipTest("Live populated PostgreSQL database not available")

    @classmethod
    def tearDownClass(cls) -> None:
        if cls.conn is not None:
            cls.conn.close()

    def _query_all(self, sql: str, params: tuple = ()) -> list[dict]:
        assert self.conn is not None
        with self.conn.cursor() as cur:
            cur.execute(sql, params)
            return list(cur.fetchall())

    def _query_one(self, sql: str, params: tuple = ()) -> dict:
        rows = self._query_all(sql, params)
        self.assertTrue(rows, f"Expected at least 1 row for query: {sql}")
        return rows[0]

    def _latest_batch_id(self) -> str:
        row = self._query_one(
            """
            SELECT batch_id
            FROM ingest_mentions
            GROUP BY batch_id
            ORDER BY MAX(ingested_at) DESC
            LIMIT 1
            """
        )
        return str(row["batch_id"])

    def _mention_by_row(self, batch_id: str, row_num: int) -> dict:
        return self._query_one(
            """
            SELECT source_row_num, raw_name, normalized_name, extracted_hints,
                   author_id, resolution_status, match_method, match_confidence
            FROM ingest_mentions
            WHERE batch_id = %s AND source_row_num = %s
            """,
            (batch_id, row_num),
        )

    def test_100_percent_seed_traceability(self) -> None:
        summary = self._query_one("SELECT * FROM v_dq_summary")
        self.assertEqual(summary["total_mentions"], 650)
        accounted = (
            summary["matched_mentions"]
            + summary["ambiguous_mentions"]
            + summary["unresolved_mentions"]
            + summary["non_person_mentions"]
        )
        self.assertEqual(accounted, 650)
        self.assertGreaterEqual(summary["matched_mentions"], 600)
        self.assertGreater(summary["duplicates_merged"], 20)
        self.assertGreater(summary["authors_3_sources"], 300)

    def test_non_person_sentinels_filtered(self) -> None:
        batch_id = self._latest_batch_id()
        for row_num in (150, 179, 241, 470, 650, 651):
            m = self._mention_by_row(batch_id, row_num)
            self.assertEqual(m["resolution_status"], "non_person", f"row {row_num}: {m}")
            self.assertIsNone(m["author_id"])

    def test_known_duplicates_and_pen_names_merged_to_single_entity(self) -> None:
        batch_id = self._latest_batch_id()
        merge_groups = {
            "Isabel Allende": (3, 12),
            "Gabriel García Márquez": (2, 212, 511, 583),
            "Jorge Luis Borges": (4, 232, 308),
            "Gabriela Mistral / Lucila Godoy": (13, 27),
            "J. R. R. Tolkien": (139, 187, 256),
            "Mark Twain / Samuel Clemens": (144, 145),
            "Molière / Jean-Baptiste Poquelin": (123, 307),
            "Voltaire / François-Marie Arouet": (312, 592),
            "Homer / Homero": (392, 447),
            "Virgil / Virgilio": (398, 430),
            "Petrarch / Petrarca": (100, 373),
            "Confucius / Confucio": (254, 609),
            "Dostoyevsky / Cyrillic": (153, 291),
            "Carmen Laforet (NBSP)": (17, 552),
            "Arturo Pérez-Reverte (combining accent)": (19, 364),
            "Natsume Sōseki (macron)": (125, 436),
            "Kenzaburō Ōe (macron)": (197, 441),
            "Ernesto Sábato (accent)": (116, 272),
            "James Baldwin (exact dupe)": (226, 404),
            "Julio Cortázar + translator role": (5, 638),
        }
        for label, row_nums in merge_groups.items():
            mentions = [self._mention_by_row(batch_id, r) for r in row_nums]
            for m in mentions:
                self.assertEqual(m["resolution_status"], "matched", f"{label} row {m['source_row_num']}: {m}")
                self.assertIsNotNone(m["author_id"], f"{label} row {m['source_row_num']}")
            author_ids = {str(m["author_id"]) for m in mentions}
            self.assertEqual(len(author_ids), 1, f"Expected single entity for {label}, got {mentions}")

    def test_role_and_date_hints_preserved_and_applied(self) -> None:
        batch_id = self._latest_batch_id()
        cortazar_tr = self._mention_by_row(batch_id, 638)
        self.assertEqual(cortazar_tr["extracted_hints"].get("role"), "translator")

        dumas = self._mention_by_row(batch_id, 377)
        self.assertEqual(dumas["resolution_status"], "matched")
        self.assertEqual(dumas["extracted_hints"].get("birth_year"), 1802)
        self.assertEqual(dumas["extracted_hints"].get("death_year"), 1870)
        enriched = self._query_one(
            "SELECT canonical_name, birth_year, death_year FROM authors_enriched WHERE author_id = %s",
            (dumas["author_id"],),
        )
        self.assertEqual(enriched["birth_year"], 1802)
        self.assertEqual(enriched["death_year"], 1870)

    def test_distinct_homonyms_not_falsely_merged(self) -> None:
        batch_id = self._latest_batch_id()
        tom = self._mention_by_row(batch_id, 51)
        thomas = self._mention_by_row(batch_id, 54)
        self.assertEqual(tom["resolution_status"], "matched")
        self.assertEqual(thomas["resolution_status"], "matched")
        self.assertNotEqual(str(tom["author_id"]), str(thomas["author_id"]))

    def test_ambiguous_single_token_surnames_guarded(self) -> None:
        batch_id = self._latest_batch_id()
        for row_num, label in (
            (172, "Shelley"),
            (431, "Machado"),
            (480, "Rosalía"),
            (516, "Goytisolo"),
            (548, "Guillén"),
            (579, "Brontë"),
        ):
            m = self._mention_by_row(batch_id, row_num)
            self.assertEqual(
                m["resolution_status"],
                "ambiguous",
                f"Expected {label} (row {row_num}) to be flagged ambiguous, got {m}",
            )
            self.assertIsNone(m["author_id"])

    def test_chronological_and_structural_invariants(self) -> None:
        bad_dates = self._query_one(
            """
            SELECT COUNT(*) AS cnt
            FROM authors_enriched
            WHERE birth_year IS NOT NULL
              AND death_year IS NOT NULL
              AND birth_year > death_year
            """
        )
        self.assertEqual(bad_dates["cnt"], 0)

        missing_lineage = self._query_one(
            """
            SELECT COUNT(*) AS cnt
            FROM authors_enriched
            WHERE canonical_name IS NULL
               OR canonical_name = ''
               OR cardinality(aliases) = 0
               OR cardinality(sources) = 0
               OR cardinality(source_hashes_used) = 0
            """
        )
        self.assertEqual(missing_lineage["cnt"], 0)

        # Every author with has_conflicts = TRUE must have at least one row in v_author_conflicts
        mismatch = self._query_one(
            """
            SELECT COUNT(*) AS cnt
            FROM authors_enriched ae
            LEFT JOIN (SELECT DISTINCT author_id FROM v_author_conflicts) vc
              ON vc.author_id = ae.author_id
            WHERE (ae.has_conflicts = TRUE AND vc.author_id IS NULL)
               OR (ae.has_conflicts = FALSE AND vc.author_id IS NOT NULL)
            """
        )
        self.assertEqual(mismatch["cnt"], 0)


if __name__ == "__main__":
    unittest.main()
