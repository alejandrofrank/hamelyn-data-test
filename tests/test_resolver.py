"""Unit tests for the multi-source AuthorResolver and ambiguity guardrails."""

from __future__ import annotations

import unittest

from src.models import SourceObservation
from src.normalize import normalize_mention
from src.resolver import AuthorResolver, _filter_indexable_keys


class _FakeWikidata:
    def __init__(self, search_map: dict[str, list[dict]], entities: dict[str, dict]) -> None:
        self._search_map = search_map
        self._entities = entities
        self.search_calls: list[str] = []

    def search_candidates(self, query: str, limit: int = 7) -> list[dict]:
        self.search_calls.append(query)
        return list(self._search_map.get(query, []))[:limit]

    def fetch_entities(self, qids: list[str]) -> dict[str, dict]:
        return {q: self._entities[q] for q in qids if q in self._entities}

    def extract_entity_signals(self, entity: dict) -> dict:
        return dict(entity["signals"])

    def build_observation(self, entity: dict) -> SourceObservation:
        sig = entity["signals"]
        return SourceObservation(
            source_name="wikidata",
            source_entity_id=sig["qid"],
            source_url=f"https://www.wikidata.org/wiki/{sig['qid']}",
            claimed_name=sig.get("label_en") or sig.get("label_es"),
            claimed_aliases=list(sig.get("all_aliases") or []),
            birth_year=sig.get("birth_year"),
            death_year=sig.get("death_year"),
            birth_date=sig.get("birth_date"),
            death_date=sig.get("death_date"),
            nationality=sig.get("nationality"),
            external_ids=dict(sig.get("external_ids") or {"wikidata": sig["qid"]}),
            raw_payload={"id": sig["qid"]},
        )


class _FakeOpenLibrary:
    def __init__(self, search_map: dict[str, list[dict]], details: dict[str, dict]) -> None:
        self._search_map = search_map
        self._details = details

    def search_authors(self, query: str, limit: int = 6) -> list[dict]:
        return list(self._search_map.get(query, []))[:limit]

    def fetch_author_detail(self, olid: str) -> dict | None:
        return self._details.get(olid)

    def build_observation(self, detail: dict | None, search_doc: dict | None = None) -> SourceObservation | None:
        if not detail and not search_doc:
            return None
        olid = (detail or search_doc or {})["key"]
        return SourceObservation(
            source_name="openlibrary",
            source_entity_id=olid,
            source_url=f"https://openlibrary.org/authors/{olid}",
            claimed_name=(detail or search_doc or {}).get("name"),
            claimed_aliases=list((detail or {}).get("alternate_names") or []),
            birth_year=(detail or {}).get("birth_year"),
            death_year=(detail or {}).get("death_year"),
            work_count=(search_doc or {}).get("work_count"),
            external_ids={"openlibrary": olid},
            raw_payload={"key": olid},
        )


class _FakeWikipedia:
    def __init__(self, pages: dict[tuple[str, str], dict]) -> None:
        self._pages = pages

    def fetch_page(self, title: str, lang: str = "en") -> dict | None:
        return self._pages.get((lang, title))

    def search_title(self, query: str, lang: str = "en", limit: int = 3) -> list[str]:
        return []

    def build_observation(self, page: dict | None, lang: str = "en") -> SourceObservation | None:
        if not page:
            return None
        return SourceObservation(
            source_name="wikipedia",
            source_entity_id=f"{lang}:{page['title']}",
            source_url=page.get("fullurl"),
            claimed_name=page["title"],
            birth_year=page.get("birth_year"),
            death_year=page.get("death_year"),
            short_bio=page.get("extract"),
            external_ids={f"wikipedia_{lang}": page["title"]},
            raw_payload=page,
        )


class TestAuthorResolver(unittest.TestCase):
    def test_non_person_short_circuits_with_zero_api_calls(self) -> None:
        wd = _FakeWikidata({}, {})
        ol = _FakeOpenLibrary({}, {})
        wp = _FakeWikipedia({})
        resolver = AuthorResolver(wd, ol, wp)

        for raw in ("", "Anónimo", "VV.AA.", "Desconocido", "Various Authors"):
            m = normalize_mention(1, raw)
            dec = resolver.resolve_local(m)
            self.assertIsNotNone(dec)
            assert dec is not None
            self.assertEqual(dec.status, "non_person")
        self.assertEqual(wd.search_calls, [])

    def test_pen_name_local_alias_hit_avoids_duplicate_api_calls(self) -> None:
        wd_entity = {
            "signals": {
                "qid": "Q80871",
                "label_en": "Gabriela Mistral",
                "label_es": "Gabriela Mistral",
                "description_en": "Chilean poet and diplomat",
                "instance_of_qids": ["Q5"],
                "occupation_qids": ["Q49757", "Q36180"],
                "is_human": True,
                "is_family_or_given_name": False,
                "is_literary_or_author": True,
                "sitelink_count": 110,
                "enwiki_title": "Gabriela Mistral",
                "eswiki_title": "Gabriela Mistral",
                "birth_year": 1889,
                "death_year": 1957,
                "birth_date": "1889-04-07",
                "death_date": "1957-01-10",
                "nationality": "Chile",
                "pseudonyms": ["Gabriela Mistral"],
                "birth_name": "Lucila Godoy Alcayaga",
                "all_aliases": ["Gabriela Mistral", "Lucila Godoy Alcayaga"],
                "external_ids": {"wikidata": "Q80871", "openlibrary": "OL41892A"},
            }
        }
        wd = _FakeWikidata(
            search_map={"Lucila Godoy Alcayaga": [{"qid": "Q80871"}]},
            entities={"Q80871": wd_entity},
        )
        ol = _FakeOpenLibrary(
            search_map={"Gabriela Mistral": [{"key": "OL41892A", "name": "Gabriela Mistral", "work_count": 294}]},
            details={"OL41892A": {"key": "OL41892A", "name": "Gabriela Mistral", "birth_year": 1889, "death_year": 1957}},
        )
        wp = _FakeWikipedia(
            pages={
                ("en", "Gabriela Mistral"): {
                    "title": "Gabriela Mistral",
                    "fullurl": "https://en.wikipedia.org/wiki/Gabriela_Mistral",
                    "birth_year": 1889,
                    "death_year": 1957,
                    "extract": "Chilean poet-diplomat.",
                }
            }
        )
        resolver = AuthorResolver(wd, ol, wp)

        m1 = normalize_mention(13, "Lucila Godoy Alcayaga")
        dec1 = resolver.resolve_external(m1)
        self.assertEqual(dec1.status, "matched")
        self.assertEqual(dec1.match_method, "multi_source_confirmed")
        self.assertEqual(dec1.canonical_name, "Gabriela Mistral")
        self.assertEqual(len(dec1.observations), 3)
        self.assertIn("gabriela mistral", dec1.normalized_keys)
        self.assertIn("lucila godoy alcayaga", dec1.normalized_keys)

        # Simulate registering keys after commit -> Row 27 resolves with 0 API calls!
        known_keys = {k: "author-uuid-1" for k in dec1.normalized_keys}
        m2 = normalize_mention(27, "Gabriela Mistral")
        dec2 = resolver.resolve_local(m2, known_keys=known_keys)
        self.assertIsNotNone(dec2)
        assert dec2 is not None
        self.assertEqual(dec2.status, "matched")
        self.assertEqual(dec2.match_method, "local_alias_hit")
        self.assertEqual(dec2.matched_author_id, "author-uuid-1")
        self.assertEqual(len(wd.search_calls), 1)

    def test_ambiguous_single_token_surname_flagged(self) -> None:
        charlotte = {
            "signals": {
                "qid": "Q127332",
                "label_en": "Charlotte Brontë",
                "instance_of_qids": ["Q5"],
                "occupation_qids": ["Q6625963"],
                "is_human": True,
                "is_family_or_given_name": False,
                "is_literary_or_author": True,
                "sitelink_count": 115,
                "all_aliases": ["Charlotte Brontë"],
                "pseudonyms": [],
                "external_ids": {"wikidata": "Q127332"},
            }
        }
        emily = {
            "signals": {
                "qid": "Q80528",
                "label_en": "Emily Brontë",
                "instance_of_qids": ["Q5"],
                "occupation_qids": ["Q6625963"],
                "is_human": True,
                "is_family_or_given_name": False,
                "is_literary_or_author": True,
                "sitelink_count": 105,
                "all_aliases": ["Emily Brontë"],
                "pseudonyms": [],
                "external_ids": {"wikidata": "Q80528"},
            }
        }
        wd = _FakeWikidata(
            search_map={"Brontë": [{"qid": "Q127332"}, {"qid": "Q80528"}]},
            entities={"Q127332": charlotte, "Q80528": emily},
        )
        resolver = AuthorResolver(wd, _FakeOpenLibrary({}, {}), _FakeWikipedia({}))

        m = normalize_mention(579, "Brontë")
        dec = resolver.resolve_external(m)
        self.assertEqual(dec.status, "ambiguous")
        self.assertGreaterEqual(len(dec.candidates), 2)

    def test_genuine_mononym_resolves_cleanly(self) -> None:
        voltaire = {
            "signals": {
                "qid": "Q9068",
                "label_en": "Voltaire",
                "label_es": "Voltaire",
                "instance_of_qids": ["Q5"],
                "occupation_qids": ["Q36180", "Q4964182"],
                "is_human": True,
                "is_family_or_given_name": False,
                "is_literary_or_author": True,
                "sitelink_count": 230,
                "enwiki_title": "Voltaire",
                "birth_year": 1694,
                "death_year": 1778,
                "pseudonyms": ["Voltaire"],
                "birth_name": "François-Marie Arouet",
                "all_aliases": ["Voltaire", "François-Marie Arouet"],
                "external_ids": {"wikidata": "Q9068", "openlibrary": "OL25712A"},
            }
        }
        wd = _FakeWikidata(
            search_map={"Voltaire": [{"qid": "Q9068"}]},
            entities={"Q9068": voltaire},
        )
        ol = _FakeOpenLibrary(
            search_map={"Voltaire": [{"key": "OL25712A", "name": "Voltaire", "work_count": 1200}]},
            details={"OL25712A": {"key": "OL25712A", "name": "Voltaire", "birth_year": 1694, "death_year": 1778}},
        )
        wp = _FakeWikipedia(
            pages={("en", "Voltaire"): {"title": "Voltaire", "birth_year": 1694, "death_year": 1778, "extract": "French writer."}}
        )
        resolver = AuthorResolver(wd, ol, wp)

        m = normalize_mention(312, "Voltaire")
        dec = resolver.resolve_external(m)
        self.assertEqual(dec.status, "matched")
        self.assertEqual(dec.canonical_name, "Voltaire")
        self.assertIn("voltaire", dec.normalized_keys)
        self.assertIn("francois marie arouet", dec.normalized_keys)

    def test_date_hint_disambiguates_dumas_pere_vs_fils(self) -> None:
        pere = {
            "signals": {
                "qid": "Q38337",
                "label_en": "Alexandre Dumas",
                "instance_of_qids": ["Q5"],
                "occupation_qids": ["Q6625963"],
                "is_human": True,
                "is_family_or_given_name": False,
                "is_literary_or_author": True,
                "sitelink_count": 150,
                "birth_year": 1802,
                "death_year": 1870,
                "all_aliases": ["Alexandre Dumas"],
                "pseudonyms": [],
                "external_ids": {"wikidata": "Q38337"},
            }
        }
        fils = {
            "signals": {
                "qid": "Q169150",
                "label_en": "Alexandre Dumas",
                "instance_of_qids": ["Q5"],
                "occupation_qids": ["Q6625963"],
                "is_human": True,
                "is_family_or_given_name": False,
                "is_literary_or_author": True,
                "sitelink_count": 95,
                "birth_year": 1824,
                "death_year": 1895,
                "all_aliases": ["Alexandre Dumas"],
                "pseudonyms": [],
                "external_ids": {"wikidata": "Q169150"},
            }
        }
        wd = _FakeWikidata(
            search_map={"Alexandre Dumas": [{"qid": "Q169150"}, {"qid": "Q38337"}]},
            entities={"Q38337": pere, "Q169150": fils},
        )
        resolver = AuthorResolver(wd, _FakeOpenLibrary({}, {}), _FakeWikipedia({}))

        m = normalize_mention(377, "Dumas, Alexandre, 1802-1870")
        dec = resolver.resolve_external(m)
        self.assertEqual(dec.status, "matched")
        self.assertEqual(dec.external_ids.get("wikidata"), "Q38337")

    def test_filter_indexable_keys_blocks_bare_surname_but_keeps_nickname(self) -> None:
        keys = _filter_indexable_keys(
            aliases=["Gabriel García Márquez", "Gabo", "Márquez", "Gabriel"],
            primary_labels=["Gabriel García Márquez"],
            pseudonyms=[],
            matched_query_key="gabriel garcia marquez",
        )
        self.assertIn("gabriel garcia marquez", keys)
        self.assertIn("gabo", keys)
        self.assertNotIn("marquez", keys)
        self.assertNotIn("gabriel", keys)


if __name__ == "__main__":
    unittest.main()
