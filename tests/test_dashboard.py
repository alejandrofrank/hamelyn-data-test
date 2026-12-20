"""Unit tests for the technical author & lineage inspection dashboard."""

from __future__ import annotations

import json
from pathlib import Path
import threading
import unittest
from urllib.error import HTTPError
from urllib.request import urlopen

from src.dashboard import ProcessedFilesStore, build_server

PROCESSED_DIR = Path(__file__).resolve().parent.parent / "data" / "processed"


class TestTechnicalDashboard(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        if not (PROCESSED_DIR / "authors_enriched.csv").exists():
            raise unittest.SkipTest("Processed exports not present")
        cls.store = ProcessedFilesStore(PROCESSED_DIR)
        cls.server = build_server(cls.store, host="127.0.0.1", port=0)
        cls.port = cls.server.server_address[1]
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls) -> None:
        if hasattr(cls, "server"):
            cls.server.shutdown()
            cls.server.server_close()

    def _get_json(self, path: str):
        with urlopen(f"http://127.0.0.1:{self.port}{path}", timeout=5) as resp:
            self.assertEqual(resp.status, 200)
            return json.loads(resp.read().decode("utf-8"))

    def test_index_html_serves_cleanly(self) -> None:
        with urlopen(f"http://127.0.0.1:{self.port}/", timeout=5) as resp:
            self.assertEqual(resp.status, 200)
            body = resp.read().decode("utf-8")
            self.assertIn("hamelyn / authors-inspector", body)

    def test_summary_authors_conflicts_mentions_and_lineage_detail(self) -> None:
        summary = self._get_json("/api/summary")
        self.assertEqual(summary["backend"], "processed_files")
        self.assertEqual(summary["kpis"]["total_mentions"], 650)

        authors = self._get_json("/api/authors")
        self.assertEqual(len(authors), 553)

        conflicts = self._get_json("/api/conflicts")
        self.assertGreater(len(conflicts), 100)

        mentions = self._get_json("/api/mentions")
        self.assertEqual(len(mentions), 650)

        # Verify deep lineage on Gabriela Mistral (merged from Lucila Godoy Alcayaga + Gabriela Mistral)
        mistral = next(a for a in authors if a["canonical_name"] == "Gabriela Mistral")
        detail = self._get_json(f"/api/authors/{mistral['author_id']}")
        self.assertEqual(detail["canonical_name"], "Gabriela Mistral")
        raw_names = {m["raw_name"] for m in detail["mentions"]}
        self.assertIn("Lucila Godoy Alcayaga", raw_names)
        self.assertIn("Gabriela Mistral", raw_names)
        self.assertIn("wikidata", detail["extra_data_by_source"])
        self.assertIn("birth_year", detail["field_provenance"])

    def test_missing_author_returns_404(self) -> None:
        with self.assertRaises(HTTPError) as ctx:
            urlopen(f"http://127.0.0.1:{self.port}/api/authors/does-not-exist", timeout=5)
        self.assertEqual(ctx.exception.code, 404)


if __name__ == "__main__":
    unittest.main()
