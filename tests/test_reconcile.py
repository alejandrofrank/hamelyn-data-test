"""Comprehensive unit tests for src/reconcile.py (pure Python, zero DB required)."""

from __future__ import annotations

import unittest

from src.models import SourceObservation
from src.reconcile import (
    ReconciledAuthor,
    _date_precision,
    canonicalize_country,
    canonicalize_language,
    needs_reconciliation,
    reconcile_author,
    reconcile_date_pair,
    select_short_bio,
    vote_scalar,
)


def _obs(
    source_name: str,
    entity_id: str = "E1",
    *,
    claimed_name: str | None = None,
    claimed_aliases: list[str] | None = None,
    birth_year: int | None = None,
    death_year: int | None = None,
    birth_date: str | None = None,
    death_date: str | None = None,
    nationality: str | None = None,
    primary_language: str | None = None,
    short_bio: str | None = None,
    work_count: int | None = None,
    external_ids: dict[str, str] | None = None,
    extra_data: dict[str, object] | None = None,
    payload_hash: str = "",
) -> SourceObservation:
    return SourceObservation(
        source_name=source_name,
        source_entity_id=entity_id,
        claimed_name=claimed_name,
        claimed_aliases=claimed_aliases or [],
        birth_year=birth_year,
        death_year=death_year,
        birth_date=birth_date,
        death_date=death_date,
        nationality=nationality,
        primary_language=primary_language,
        short_bio=short_bio,
        work_count=work_count,
        external_ids=external_ids or {},
        extra_data=extra_data or {},
        raw_payload={"source": source_name, "id": entity_id, "birth_year": birth_year},
        payload_hash=payload_hash,
    )


class TestNormalizationHelpers(unittest.TestCase):
    def test_country_canonicalization_variants(self) -> None:
        self.assertEqual(canonicalize_country("United States of America"), "United States")
        self.assertEqual(canonicalize_country("USA"), "United States")
        self.assertEqual(canonicalize_country("U.S."), "United States")
        self.assertEqual(canonicalize_country("u.s.a."), "United States")
        self.assertEqual(canonicalize_country("UK"), "United Kingdom")
        self.assertEqual(canonicalize_country("Great Britain"), "United Kingdom")
        self.assertEqual(canonicalize_country("England"), "United Kingdom")
        self.assertEqual(canonicalize_country("Scotland"), "United Kingdom")
        self.assertEqual(canonicalize_country("Wales"), "United Kingdom")
        self.assertEqual(canonicalize_country("Russian Empire"), "Russia")
        self.assertEqual(canonicalize_country("Soviet Union"), "Russia")
        self.assertEqual(canonicalize_country("Russian Federation"), "Russia")
        self.assertEqual(canonicalize_country("Kingdom of Spain"), "Spain")
        self.assertEqual(canonicalize_country("Chile"), "Chile")
        self.assertEqual(canonicalize_country("chile"), "Chile")
        self.assertIsNone(canonicalize_country(None))
        self.assertIsNone(canonicalize_country("   "))

    def test_language_canonicalization_variants(self) -> None:
        self.assertEqual(canonicalize_language("Spanish"), "Spanish")
        self.assertEqual(canonicalize_language("Castilian"), "Spanish")
        self.assertEqual(canonicalize_language("castellano"), "Spanish")
        self.assertEqual(canonicalize_language("es"), "Spanish")
        self.assertEqual(canonicalize_language("English"), "English")
        self.assertEqual(canonicalize_language("en"), "English")
        self.assertEqual(canonicalize_language("Esperanto"), "Esperanto")
        self.assertIsNone(canonicalize_language(""))

    def test_date_precision(self) -> None:
        self.assertEqual(_date_precision("1909-08-08"), 3)
        self.assertEqual(_date_precision("-0070-10-15"), 3)
        self.assertEqual(_date_precision("+1909-08-08T00:00:00Z"), 3)
        self.assertEqual(_date_precision("1909-08"), 2)
        self.assertEqual(_date_precision("1909-08-00"), 2)
        self.assertEqual(_date_precision("1909"), 1)
        self.assertEqual(_date_precision("-0070"), 1)
        self.assertEqual(_date_precision("1909-00-00"), 1)
        self.assertEqual(_date_precision(None), 0)
        self.assertEqual(_date_precision(""), 0)


class TestVoteScalar(unittest.TestCase):
    def test_all_missing_returns_missing(self) -> None:
        val, prov, conflict = vote_scalar({"wikidata": None, "openlibrary": "   "})
        self.assertIsNone(val)
        self.assertEqual(prov, {"status": "missing", "sources": []})
        self.assertIsNone(conflict)

    def test_single_source(self) -> None:
        val, prov, conflict = vote_scalar(
            {"wikidata": 1927, "openlibrary": None, "wikipedia": None}
        )
        self.assertEqual(val, 1927)
        self.assertEqual(prov, {"status": "single_source", "sources": ["wikidata"]})
        self.assertIsNone(conflict)

    def test_zero_is_not_treated_as_missing(self) -> None:
        val, prov, conflict = vote_scalar({"openlibrary": 0, "wikidata": None})
        self.assertEqual(val, 0)
        self.assertEqual(prov, {"status": "single_source", "sources": ["openlibrary"]})
        self.assertIsNone(conflict)

    def test_unanimous_three_sources(self) -> None:
        val, prov, conflict = vote_scalar(
            {"wikidata": 1927, "wikipedia": 1927, "openlibrary": 1927}
        )
        self.assertEqual(val, 1927)
        self.assertEqual(
            prov,
            {"status": "unanimous", "sources": ["openlibrary", "wikidata", "wikipedia"]},
        )
        self.assertIsNone(conflict)

    def test_case_insensitive_display_selection_without_conflict(self) -> None:
        val, prov, conflict = vote_scalar(
            {"wikidata": "chile", "wikipedia": "Chile", "openlibrary": "CHILE"}
        )
        self.assertEqual(val, "Chile")
        self.assertEqual(prov["status"], "unanimous")
        self.assertIsNone(conflict)

        # Single lowercase input still gets canonicalized display casing via normalizer.
        val2, prov2, conflict2 = vote_scalar(
            {"wikidata": "chile"},
            normalizer=canonicalize_country,
        )
        self.assertEqual(val2, "Chile")
        self.assertEqual(prov2["status"], "single_source")
        self.assertIsNone(conflict2)

        # Naive str.lower normalizer still preserves best raw display casing.
        val3, _, _ = vote_scalar({"wikidata": "Andorra"}, normalizer=str.lower)
        self.assertEqual(val3, "Andorra")

    def test_majority_two_vs_one(self) -> None:
        val, prov, conflict = vote_scalar(
            {"wikidata": 1909, "wikipedia": 1909, "openlibrary": 1910}
        )
        self.assertEqual(val, 1909)
        self.assertEqual(
            prov,
            {
                "status": "majority",
                "sources": ["wikidata", "wikipedia"],
                "dissenting_sources": ["openlibrary"],
            },
        )
        self.assertIsNotNone(conflict)
        assert conflict is not None
        self.assertEqual(conflict["outcome"], "majority_resolved")
        self.assertEqual(conflict["winning_value"], 1909)
        self.assertEqual(
            conflict["values_by_source"],
            {"openlibrary": 1910, "wikidata": 1909, "wikipedia": 1909},
        )
        self.assertEqual(conflict["distinct_value_count"], 2)

    def test_true_one_vs_one_tie_sets_null(self) -> None:
        val, prov, conflict = vote_scalar(
            {"wikidata": 1909, "openlibrary": 1910, "wikipedia": None}
        )
        self.assertIsNone(val)
        self.assertEqual(
            prov,
            {"status": "conflict_tie", "sources": ["openlibrary", "wikidata"]},
        )
        self.assertIsNotNone(conflict)
        assert conflict is not None
        self.assertEqual(conflict["outcome"], "conflict_tie")
        self.assertIsNone(conflict["winning_value"])
        self.assertEqual(
            conflict["values_by_source"],
            {"openlibrary": 1910, "wikidata": 1909},
        )
        self.assertEqual(conflict["distinct_value_count"], 2)

    def test_three_way_split_sets_null_with_distinct_count_three(self) -> None:
        val, prov, conflict = vote_scalar(
            {"wikidata": 1908, "openlibrary": 1909, "wikipedia": 1910}
        )
        self.assertIsNone(val)
        self.assertEqual(prov["status"], "conflict_tie")
        self.assertIsNotNone(conflict)
        assert conflict is not None
        self.assertEqual(conflict["outcome"], "conflict_tie")
        self.assertIsNone(conflict["winning_value"])
        self.assertEqual(conflict["distinct_value_count"], 3)
        self.assertEqual(
            conflict["values_by_source"],
            {"openlibrary": 1909, "wikidata": 1908, "wikipedia": 1910},
        )

    def test_n_source_scale_majority_and_tie(self) -> None:
        values = {f"source_{i}": "Spain" for i in range(5)}
        values["source_outlier"] = "France"
        val, prov, conflict = vote_scalar(values, normalizer=canonicalize_country)
        self.assertEqual(val, "Spain")
        self.assertEqual(prov["status"], "majority")
        self.assertEqual(prov["dissenting_sources"], ["source_outlier"])
        assert conflict is not None
        self.assertEqual(conflict["outcome"], "majority_resolved")
        self.assertEqual(conflict["distinct_value_count"], 2)


class TestReconcileAuthor(unittest.TestCase):
    def test_single_source_populated(self) -> None:
        result = reconcile_author(
            author_id="00000000-0000-0000-0000-000000000001",
            canonical_name="Isabel Allende",
            aliases=["Isabel Allende Llona"],
            external_ids={"openlibrary": "OL26234A"},
            observations=[
                _obs(
                    "openlibrary",
                    "OL26234A",
                    birth_year=1942,
                    birth_date="1942-08-02",
                    nationality="Chile",
                    primary_language="Spanish",
                    short_bio="Chilean writer.",
                    work_count=65,
                    extra_data={"top_subjects": ["Fiction"]},
                )
            ],
        )
        self.assertIsInstance(result, ReconciledAuthor)
        self.assertEqual(result.birth_year, 1942)
        self.assertEqual(result.birth_date, "1942-08-02")
        self.assertEqual(result.nationality, "Chile")
        self.assertEqual(result.primary_language, "Spanish")
        self.assertEqual(result.short_bio, "Chilean writer.")
        self.assertEqual(result.work_count, 65)
        self.assertEqual(result.field_provenance["birth_year"]["status"], "single_source")
        self.assertEqual(result.field_provenance["nationality"]["status"], "single_source")
        self.assertEqual(result.field_provenance["work_count"]["status"], "single_source")
        self.assertEqual(result.field_provenance["short_bio"]["status"], "selected")
        self.assertEqual(result.field_provenance["short_bio"]["sources"], ["openlibrary"])
        self.assertFalse(result.has_conflicts)
        self.assertEqual(result.conflicts, {})
        self.assertEqual(result.sources, ["openlibrary"])
        self.assertEqual(result.source_count, 1)
        self.assertEqual(result.enriched_by, "majority_vote_v1")
        self.assertEqual(len(result.source_hashes_used), 1)

    def test_unanimous_three_source_agreement(self) -> None:
        observations = [
            _obs(
                "wikidata",
                "Q5878",
                birth_year=1927,
                death_year=2014,
                birth_date="1927-03-06",
                death_date="2014-04-17",
                nationality="Colombia",
                primary_language="Spanish",
                short_bio="Colombian novelist (Wikidata).",
                external_ids={"wikidata": "Q5878", "viaf": "54147956"},
                extra_data={"awards": ["Nobel Prize in Literature"]},
            ),
            _obs(
                "openlibrary",
                "OL19632A",
                birth_year=1927,
                death_year=2014,
                birth_date="1927-03-06",
                death_date="2014-04-17",
                nationality="Colombian",
                primary_language="Castilian",
                short_bio="Colombian novelist (Open Library).",
                work_count=142,
            ),
            _obs(
                "wikipedia",
                "Gabriel_García_Márquez",
                birth_year=1927,
                death_year=2014,
                birth_date="1927-03-06",
                death_date="2014-04-17",
                nationality="Republic of Colombia",
                primary_language="spanish",
                short_bio="Gabriel José de la Concordia García Márquez was a Colombian writer.",
            ),
        ]

        result = reconcile_author(
            author_id="00000000-0000-0000-0000-000000000002",
            canonical_name="Gabriel García Márquez",
            aliases=["Gabo", "Gabriel Garcia Marquez"],
            external_ids={"wikidata": "Q5878", "openlibrary": "OL19632A"},
            observations=observations,
        )

        self.assertFalse(result.has_conflicts)
        self.assertEqual(result.conflicts, {})
        self.assertEqual(result.birth_year, 1927)
        self.assertEqual(result.birth_date, "1927-03-06")
        self.assertEqual(result.death_year, 2014)
        self.assertEqual(result.death_date, "2014-04-17")
        self.assertEqual(result.nationality, "Colombia")
        self.assertEqual(result.primary_language, "Spanish")
        self.assertEqual(result.work_count, 142)
        self.assertEqual(result.field_provenance["birth_year"]["status"], "unanimous")
        self.assertEqual(result.field_provenance["nationality"]["status"], "unanimous")
        self.assertEqual(result.field_provenance["primary_language"]["status"], "unanimous")
        # Short bio prefers Wikipedia > Open Library > Wikidata
        self.assertTrue(result.short_bio.startswith("Gabriel José"))
        self.assertEqual(
            result.field_provenance["short_bio"],
            {
                "status": "selected",
                "sources": ["wikipedia"],
                "available_sources": ["openlibrary", "wikidata", "wikipedia"],
            },
        )
        self.assertEqual(result.sources, ["openlibrary", "wikidata", "wikipedia"])
        self.assertEqual(result.source_count, 3)
        self.assertEqual(result.external_ids["viaf"], "54147956")
        self.assertIn("wikidata", result.extra_data_by_source)

    def test_precision_difference_is_not_a_conflict(self) -> None:
        observations = [
            _obs("wikidata", "Q1", birth_year=1909, birth_date="1909-08-08"),
            _obs("openlibrary", "OL1A", birth_year=1909, birth_date="1909"),
            _obs("wikipedia", "W1", birth_year=1909, birth_date=None),
        ]
        result = reconcile_author(
            author_id="00000000-0000-0000-0000-000000000003",
            canonical_name="Test Author",
            aliases=[],
            external_ids={},
            observations=observations,
        )
        self.assertEqual(result.birth_year, 1909)
        self.assertEqual(result.birth_date, "1909-08-08")
        self.assertFalse(result.has_conflicts)
        self.assertEqual(result.conflicts, {})
        self.assertEqual(result.field_provenance["birth_year"]["status"], "unanimous")
        self.assertEqual(result.field_provenance["birth_date"]["sources"], ["wikidata"])
        self.assertEqual(
            result.field_provenance["birth_date"]["coarser_sources"],
            ["openlibrary"],
        )

    def test_same_year_full_date_disagreement_keeps_year_and_nulls_date(self) -> None:
        observations = [
            _obs("wikidata", "Q1", birth_year=1909, birth_date="1909-08-08"),
            _obs("openlibrary", "OL1A", birth_year=1909, birth_date="1909-09-12"),
        ]
        result = reconcile_author(
            author_id="00000000-0000-0000-0000-000000000004",
            canonical_name="Same Year Author",
            aliases=[],
            external_ids={},
            observations=observations,
        )
        self.assertEqual(result.birth_year, 1909)
        self.assertIsNone(result.birth_date)
        self.assertTrue(result.has_conflicts)
        self.assertNotIn("birth_year", result.conflicts)
        self.assertIn("birth_date", result.conflicts)
        c = result.conflicts["birth_date"]
        self.assertEqual(c["outcome"], "conflict_tie")
        self.assertIsNone(c["winning_value"])
        self.assertEqual(
            c["values_by_source"],
            {"openlibrary": "1909-09-12", "wikidata": "1909-08-08"},
        )
        self.assertEqual(c["distinct_value_count"], 2)

    def test_real_two_vs_one_majority_vote(self) -> None:
        observations = [
            _obs("wikidata", "Q1", birth_year=1909, birth_date="1909-08-08"),
            _obs("wikipedia", "W1", birth_year=1909, birth_date="1909-08-08"),
            _obs("openlibrary", "OL1A", birth_year=1910, birth_date="1910-08-08"),
        ]
        result = reconcile_author(
            author_id="00000000-0000-0000-0000-000000000005",
            canonical_name="Majority Author",
            aliases=[],
            external_ids={},
            observations=observations,
        )
        self.assertEqual(result.birth_year, 1909)
        self.assertEqual(result.birth_date, "1909-08-08")
        self.assertTrue(result.has_conflicts)
        self.assertIn("birth_year", result.conflicts)
        self.assertNotIn("birth_date", result.conflicts)
        c = result.conflicts["birth_year"]
        self.assertEqual(c["outcome"], "majority_resolved")
        self.assertEqual(c["winning_value"], 1909)
        self.assertEqual(c["distinct_value_count"], 2)
        self.assertEqual(
            c["values_by_source"],
            {"openlibrary": 1910, "wikidata": 1909, "wikipedia": 1909},
        )
        self.assertEqual(result.field_provenance["birth_year"]["status"], "majority")
        self.assertEqual(
            result.field_provenance["birth_year"]["dissenting_sources"],
            ["openlibrary"],
        )

    def test_true_one_vs_one_tie_sets_birth_year_and_date_null(self) -> None:
        observations = [
            _obs("wikidata", "Q1", birth_year=1909, birth_date="1909-08-08"),
            _obs("openlibrary", "OL1A", birth_year=1910, birth_date="1910-08-08"),
            _obs("wikipedia", "W1", birth_year=None, birth_date=None),
        ]
        result = reconcile_author(
            author_id="00000000-0000-0000-0000-000000000006",
            canonical_name="Tied Author",
            aliases=[],
            external_ids={},
            observations=observations,
        )
        self.assertIsNone(result.birth_year)
        self.assertIsNone(result.birth_date)
        self.assertTrue(result.has_conflicts)
        self.assertIn("birth_year", result.conflicts)
        self.assertNotIn("birth_date", result.conflicts)
        c = result.conflicts["birth_year"]
        self.assertEqual(c["outcome"], "conflict_tie")
        self.assertIsNone(c["winning_value"])
        self.assertEqual(c["distinct_value_count"], 2)
        self.assertEqual(c["values_by_source"], {"openlibrary": 1910, "wikidata": 1909})

    def test_three_way_split(self) -> None:
        observations = [
            _obs("wikidata", "Q1", birth_year=1908),
            _obs("openlibrary", "OL1A", birth_year=1909),
            _obs("wikipedia", "W1", birth_year=1910),
        ]
        result = reconcile_author(
            author_id="00000000-0000-0000-0000-000000000007",
            canonical_name="Three Way Author",
            aliases=[],
            external_ids={},
            observations=observations,
        )
        self.assertIsNone(result.birth_year)
        self.assertTrue(result.has_conflicts)
        c = result.conflicts["birth_year"]
        self.assertEqual(c["outcome"], "conflict_tie")
        self.assertIsNone(c["winning_value"])
        self.assertEqual(c["distinct_value_count"], 3)

    def test_future_gemini_source_breaks_one_vs_one_tie_into_majority(self) -> None:
        base_obs = [
            _obs("wikidata", "Q1", birth_year=1909, birth_date="1909-08-08"),
            _obs("openlibrary", "OL1A", birth_year=1910, birth_date="1910-08-08"),
        ]
        tied = reconcile_author(
            author_id="00000000-0000-0000-0000-000000000008",
            canonical_name="Tie Breaker Author",
            aliases=[],
            external_ids={},
            observations=base_obs,
        )
        self.assertIsNone(tied.birth_year)
        self.assertEqual(tied.conflicts["birth_year"]["outcome"], "conflict_tie")

        # Adding a future LLM observation breaks the tie via pure majority voting.
        with_gemini = reconcile_author(
            author_id="00000000-0000-0000-0000-000000000008",
            canonical_name="Tie Breaker Author",
            aliases=[],
            external_ids={},
            observations=base_obs
            + [
                _obs(
                    "gemini-2.5-pro",
                    "gemini:Q1",
                    birth_year=1909,
                    birth_date="1909-08-08",
                )
            ],
        )
        self.assertEqual(with_gemini.birth_year, 1909)
        self.assertEqual(with_gemini.birth_date, "1909-08-08")
        self.assertTrue(with_gemini.has_conflicts)
        self.assertEqual(
            with_gemini.conflicts["birth_year"]["outcome"],
            "majority_resolved",
        )
        self.assertEqual(with_gemini.conflicts["birth_year"]["winning_value"], 1909)
        self.assertEqual(
            with_gemini.field_provenance["birth_year"]["sources"],
            ["gemini-2.5-pro", "wikidata"],
        )
        self.assertIn("gemini-2.5-pro", with_gemini.sources)
        self.assertEqual(with_gemini.source_count, 3)

    def test_country_canonicalization_prevents_false_conflict(self) -> None:
        observations = [
            _obs("wikidata", "Q1", nationality="United States of America"),
            _obs("wikipedia", "W1", nationality="United States"),
            _obs("openlibrary", "OL1A", nationality="USA"),
        ]
        result = reconcile_author(
            author_id="00000000-0000-0000-0000-000000000009",
            canonical_name="Mark Twain",
            aliases=["Samuel Clemens"],
            external_ids={},
            observations=observations,
        )
        self.assertEqual(result.nationality, "United States")
        self.assertFalse(result.has_conflicts)
        self.assertEqual(result.conflicts, {})
        self.assertEqual(result.field_provenance["nationality"]["status"], "unanimous")

    def test_needs_reconciliation_hash_check(self) -> None:
        self.assertTrue(needs_reconciliation(None, ["h1", "h2"]))
        self.assertFalse(needs_reconciliation(["h1", "h2"], ["h2", "h1"]))
        self.assertTrue(needs_reconciliation(["h1", "h2"], ["h1", "h3"]))
        self.assertTrue(needs_reconciliation(["h1"], ["h1", "h2"]))
        self.assertFalse(needs_reconciliation([], []))

    def test_conflict_dict_schema_matches_sql_views(self) -> None:
        observations = [
            _obs("wikidata", "Q1", birth_year=1909, nationality="France"),
            _obs("wikipedia", "W1", birth_year=1909, nationality="Spain"),
            _obs("openlibrary", "OL1A", birth_year=1910, nationality=None),
        ]
        result = reconcile_author(
            author_id="00000000-0000-0000-0000-000000000010",
            canonical_name="Schema Check Author",
            aliases=[],
            external_ids={},
            observations=observations,
        )
        self.assertTrue(result.has_conflicts)
        required_keys = {
            "outcome",
            "winning_value",
            "values_by_source",
            "distinct_value_count",
        }
        for field_name, detail in result.conflicts.items():
            self.assertEqual(
                set(detail.keys()),
                required_keys,
                f"Conflict entry for {field_name!r} does not match sql/views.sql schema",
            )
            self.assertIn(detail["outcome"], {"majority_resolved", "conflict_tie"})
            self.assertIsInstance(detail["values_by_source"], dict)
            self.assertIsInstance(detail["distinct_value_count"], int)
            self.assertGreaterEqual(detail["distinct_value_count"], 2)

    def test_reconcile_date_pair_infers_year_and_handles_bce(self) -> None:
        yr, dt, yr_prov, dt_prov, yr_conf, dt_conf = reconcile_date_pair(
            {"wikidata": -70, "wikipedia": None},
            {"wikidata": "-0070-10-15", "wikipedia": "-0070"},
        )
        self.assertEqual(yr, -70)
        self.assertEqual(dt, "-0070-10-15")
        self.assertEqual(yr_prov["status"], "unanimous")
        self.assertEqual(dt_prov["sources"], ["wikidata"])
        self.assertIsNone(yr_conf)
        self.assertIsNone(dt_conf)

    def test_short_bio_fallback_priority(self) -> None:
        bio, prov = select_short_bio(
            {"wikidata": "Short desc", "openlibrary": "Longer OL bio.", "wikipedia": "   "}
        )
        self.assertEqual(bio, "Longer OL bio.")
        self.assertEqual(prov["sources"], ["openlibrary"])
        self.assertEqual(prov["available_sources"], ["openlibrary", "wikidata"])


if __name__ == "__main__":
    unittest.main()
