"""Unit tests for src/sources (Wikidata, Open Library, Wikipedia, and date parsing)."""

from __future__ import annotations

import tempfile
import unittest
from typing import Any
from urllib.parse import parse_qs

import httpx

from src.http_client import CachedHttpClient
from src.sources import (
    OpenLibraryClient,
    WikidataClient,
    WikipediaClient,
    parse_year_and_date,
)
from src.sources._dates import parse_wikidata_time


def _make_claim(
    value: Any,
    datatype: str = "wikibase-item",
    rank: str = "normal",
    snaktype: str = "value",
) -> dict[str, Any]:
    """Helper to construct realistic Wikidata claim statements for tests."""
    if snaktype != "value":
        return {"rank": rank, "mainsnak": {"snaktype": snaktype}}
    if datatype == "wikibase-item":
        dv: dict[str, Any] = {"type": "wikibase-entityid", "value": {"id": value}}
    elif datatype == "time":
        dv = {"type": "time", "value": value}
    elif datatype == "monolingualtext":
        dv = {"type": "monolingualtext", "value": value}
    else:
        dv = {"type": "string", "value": value}
    return {
        "rank": rank,
        "mainsnak": {
            "snaktype": "value",
            "datatype": datatype,
            "datavalue": dv,
        },
    }


def _make_client(
    tmpdir: str,
    handler: Any,
    *,
    offline_only: bool = False,
) -> CachedHttpClient:
    return CachedHttpClient(
        cache_dir=tmpdir,
        default_min_interval=0.0,
        backoff_base_seconds=0.0,
        offline_only=offline_only,
        transport=httpx.MockTransport(handler),
    )


class TestParseYearAndDate(unittest.TestCase):
    def test_wikidata_iso_timestamps(self) -> None:
        self.assertEqual(parse_year_and_date("+1889-04-07T00:00:00Z"), (1889, "1889-04-07"))
        self.assertEqual(parse_year_and_date("+1889-04-00T00:00:00Z"), (1889, "1889-04"))
        self.assertEqual(parse_year_and_date("+1889-00-00T00:00:00Z"), (1889, "1889"))
        self.assertEqual(parse_year_and_date("-0750-00-00T00:00:00Z"), (-750, "-0750"))
        self.assertEqual(parse_year_and_date("-0469-00-00T00:00:00Z"), (-469, "-0469"))

    def test_wikidata_time_with_precision(self) -> None:
        # Precision 9 ignores placeholder -01-01 day/month stored by Wikidata.
        self.assertEqual(parse_wikidata_time("+1889-01-01T00:00:00Z", precision=9), (1889, "1889"))
        self.assertEqual(parse_wikidata_time("+1889-04-00T00:00:00Z", precision=10), (1889, "1889-04"))
        self.assertEqual(parse_wikidata_time("+1889-04-07T00:00:00Z", precision=11), (1889, "1889-04-07"))
        self.assertEqual(parse_wikidata_time("-0469-00-00T00:00:00Z", precision=9), (-469, "-0469"))
        self.assertEqual(parse_wikidata_time("+1000-00-00T00:00:00Z", precision=6), (None, None))

    def test_natural_language_and_historical_dates(self) -> None:
        self.assertEqual(parse_year_and_date("7 April 1889"), (1889, "1889-04-07"))
        self.assertEqual(parse_year_and_date("April 7, 1889"), (1889, "1889-04-07"))
        self.assertEqual(parse_year_and_date("7 de abril de 1889"), (1889, "1889-04-07"))
        self.assertEqual(parse_year_and_date("1927-03-06"), (1927, "1927-03-06"))
        self.assertEqual(parse_year_and_date("1927"), (1927, "1927"))
        self.assertEqual(parse_year_and_date("c. 1802"), (1802, "1802"))
        self.assertEqual(parse_year_and_date("469 B.C."), (-469, "-0469"))
        self.assertEqual(parse_year_and_date("15 October 70 BC"), (-70, "-0070-10-15"))
        self.assertEqual(parse_year_and_date("19 a. C."), (-19, "-0019"))
        self.assertEqual(parse_year_and_date("7 April 1889 across"), (1889, "1889-04-07"))

    def test_empty_and_unparseable_values(self) -> None:
        self.assertEqual(parse_year_and_date(None), (None, None))
        self.assertEqual(parse_year_and_date(""), (None, None))
        self.assertEqual(parse_year_and_date("   "), (None, None))
        self.assertEqual(parse_year_and_date("19th century"), (None, None))
        self.assertEqual(parse_year_and_date("unknown"), (None, None))


class TestWikidataClient(unittest.TestCase):
    def test_search_candidates_ascii_vs_non_ascii_and_dedup(self) -> None:
        seen_langs: list[str] = []

        def handler(request: httpx.Request) -> httpx.Response:
            params = parse_qs(request.url.query.decode("utf-8"))
            lang = params["language"][0]
            query = params["search"][0]
            seen_langs.append(f"{lang}:{query}")

            if query == "George Orwell" and lang == "en":
                return httpx.Response(
                    200,
                    json={
                        "search": [
                            {
                                "id": "Q3335",
                                "label": "George Orwell",
                                "description": "British writer and journalist",
                                "match": {"text": "George Orwell"},
                                "aliases": ["Eric Arthur Blair"],
                            },
                            {
                                "id": "Q99999",
                                "label": "George Orwell (film)",
                                "description": "documentary film",
                                "match": {"text": "George Orwell"},
                            },
                        ]
                    },
                )

            if query == "Gabriel García Márquez":
                if lang == "en":
                    return httpx.Response(
                        200,
                        json={
                            "search": [
                                {
                                    "id": "Q5878",
                                    "label": "Gabriel García Márquez",
                                    "description": "Colombian novelist",
                                    "match": {"text": "Gabriel García Márquez"},
                                    "aliases": ["Gabo"],
                                }
                            ]
                        },
                    )
                if lang == "es":
                    return httpx.Response(
                        200,
                        json={
                            "search": [
                                {
                                    "id": "Q5878",
                                    "label": "Gabriel García Márquez",
                                    "description": "escritor colombiano",
                                    "match": {"text": "Gabriel García Márquez"},
                                    "aliases": ["Gabo", "Gabito"],
                                },
                                {
                                    "id": "Q123456",
                                    "label": "Gabriel García Márquez (biblioteca)",
                                    "description": "biblioteca en Barcelona",
                                    "match": {"text": "Gabriel García Márquez"},
                                },
                            ]
                        },
                    )

            if query == "Azorin":
                if lang == "en":
                    return httpx.Response(
                        200,
                        json={
                            "search": [
                                {
                                    "id": "Q380477",
                                    "label": "Azorín",
                                    "description": "Spanish writer",
                                    "match": {"text": "Azorin"},
                                }
                            ]
                        },
                    )
                if lang == "es":
                    return httpx.Response(
                        200,
                        json={
                            "search": [
                                {
                                    "id": "Q380477",
                                    "label": "Azorín",
                                    "description": "escritor español",
                                    "match": {"text": "Azorín"},
                                    "aliases": ["José Martínez Ruiz"],
                                }
                            ]
                        },
                    )

            return httpx.Response(200, json={"search": []})

        with tempfile.TemporaryDirectory() as tmpdir:
            with _make_client(tmpdir, handler) as http:
                wd = WikidataClient(http)

                # ASCII query with >= 2 EN hits should NOT issue an extra ES search.
                en_hits = wd.search_candidates("George Orwell")
                self.assertEqual([c["qid"] for c in en_hits], ["Q3335", "Q99999"])
                self.assertEqual(seen_langs, ["en:George Orwell"])

                # Non-ASCII query queries both EN and ES, deduplicates Q5878 preserving order & merging aliases.
                es_hits = wd.search_candidates("Gabriel García Márquez")
                self.assertEqual([c["qid"] for c in es_hits], ["Q5878", "Q123456"])
                self.assertEqual(es_hits[0]["aliases"], ["Gabo", "Gabito"])

                # ASCII query with < 2 EN hits also falls back to ES and merges aliases.
                low_hits = wd.search_candidates("Azorin")
                self.assertEqual([c["qid"] for c in low_hits], ["Q380477"])
                self.assertEqual(low_hits[0]["aliases"], ["José Martínez Ruiz"])
                self.assertEqual(
                    seen_langs,
                    [
                        "en:George Orwell",
                        "en:Gabriel García Márquez",
                        "es:Gabriel García Márquez",
                        "en:Azorin",
                        "es:Azorin",
                    ],
                )

    def test_fetch_entities_caching_and_batching(self) -> None:
        id_batches: list[str] = []

        def handler(request: httpx.Request) -> httpx.Response:
            params = parse_qs(request.url.query.decode("utf-8"))
            ids_param = params["ids"][0]
            id_batches.append(ids_param)
            entities: dict[str, Any] = {}
            for qid in ids_param.split("|"):
                if qid == "Q404":
                    entities[qid] = {"id": qid, "missing": ""}
                else:
                    entities[qid] = {
                        "id": qid,
                        "type": "item",
                        "labels": {"en": {"value": f"Author {qid}"}},
                    }
            return httpx.Response(200, json={"entities": entities})

        with tempfile.TemporaryDirectory() as tmpdir:
            with _make_client(tmpdir, handler) as http:
                wd = WikidataClient(http)
                # First fetch batches sorted QIDs and ignores missing Q404.
                first = wd.fetch_entities(["Q909", "Q5878", "Q404"])
                self.assertEqual(list(first.keys()), ["Q909", "Q5878"])
                self.assertEqual(id_batches, ["Q404|Q5878|Q909"])

                # Second fetch for already cached Q909 hits in-memory cache with zero HTTP calls.
                second = wd.fetch_entities(["Q909"])
                self.assertEqual(second["Q909"]["labels"]["en"]["value"], "Author Q909")
                self.assertEqual(len(id_batches), 1)

                # Batching chunks > 25 missing QIDs into sorted batches of 25 + remainder.
                many_qids = [f"Q{1000 + i}" for i in range(28)]
                fetched_many = wd.fetch_entities(many_qids)
                self.assertEqual(len(fetched_many), 28)
                self.assertEqual(len(id_batches), 3)
                self.assertEqual(len(id_batches[1].split("|")), 25)
                self.assertEqual(len(id_batches[2].split("|")), 3)

    def test_extract_signals_and_build_observation_and_label_cache(self) -> None:
        label_calls: list[str] = []

        gabriela_entity: dict[str, Any] = {
            "id": "Q80871",
            "type": "item",
            "labels": {
                "en": {"value": "Gabriela Mistral"},
                "es": {"value": "Gabriela Mistral"},
                "ru": {"value": "Габриэла Мистраль"},
            },
            "descriptions": {
                "en": {"value": "Chilean poet, diplomat, and educator (1889–1957)"},
                "es": {"value": "poeta, diplomática y pedagoga chilena"},
            },
            "aliases": {
                "en": [{"value": "Lucila Godoy y Alcayaga"}],
                "es": [{"value": "Lucila Godoy"}],
            },
            "sitelinks": {
                "enwiki": {"site": "enwiki", "title": "Gabriela Mistral"},
                "eswiki": {"site": "eswiki", "title": "Gabriela Mistral"},
                "frwiki": {"site": "frwiki", "title": "Gabriela Mistral"},
                "dewiki": {"site": "dewiki", "title": "Gabriela Mistral"},
            },
            "claims": {
                "P31": [_make_claim("Q5")],
                "P27": [_make_claim("Q298")],
                "P1412": [_make_claim("Q1321")],
                "P106": [_make_claim("Q49757"), _make_claim("Q36180")],
                "P166": [_make_claim("Q37922")],
                "P569": [
                    _make_claim(
                        {"time": "+1888-00-00T00:00:00Z", "precision": 9},
                        datatype="time",
                        rank="deprecated",
                    ),
                    _make_claim(
                        {"time": "+1889-04-07T00:00:00Z", "precision": 11},
                        datatype="time",
                        rank="preferred",
                    ),
                ],
                "P570": [
                    _make_claim(
                        {"time": "+1957-01-10T00:00:00Z", "precision": 11},
                        datatype="time",
                    )
                ],
                "P742": [_make_claim("Gabriela Mistral", datatype="string")],
                "P1477": [
                    _make_claim(
                        {"text": "Lucila Godoy Alcayaga", "language": "es"},
                        datatype="monolingualtext",
                    )
                ],
                "P648": [_make_claim("OL41892A", datatype="external-id")],
                "P214": [_make_claim("7394563", datatype="external-id")],
                "P213": [_make_claim("0000 0001 2119 2660", datatype="external-id")],
            },
        }

        label_lookup = {
            "Q298": "Chile",
            "Q1321": "Spanish",
            "Q49757": "poet",
            "Q36180": "writer",
            "Q37922": "Nobel Prize in Literature",
        }

        def handler(request: httpx.Request) -> httpx.Response:
            params = parse_qs(request.url.query.decode("utf-8"))
            ids_param = params["ids"][0]
            label_calls.append(ids_param)
            entities = {
                qid: {"id": qid, "labels": {"en": {"value": label_lookup[qid]}}}
                for qid in ids_param.split("|")
                if qid in label_lookup
            }
            return httpx.Response(200, json={"entities": entities})

        with tempfile.TemporaryDirectory() as tmpdir:
            with _make_client(tmpdir, handler) as http:
                wd = WikidataClient(http)
                signals = wd.extract_entity_signals(gabriela_entity)

                self.assertTrue(signals["is_human"])
                self.assertFalse(signals["is_family_or_given_name"])
                self.assertTrue(signals["is_literary_or_author"])
                self.assertEqual(signals["sitelink_count"], 4)
                self.assertEqual(signals["enwiki_title"], "Gabriela Mistral")
                self.assertEqual(signals["eswiki_title"], "Gabriela Mistral")
                self.assertEqual(signals["birth_year"], 1889)
                self.assertEqual(signals["birth_date"], "1889-04-07")
                self.assertEqual(signals["death_year"], 1957)
                self.assertEqual(signals["death_date"], "1957-01-10")
                self.assertEqual(signals["pseudonyms"], ["Gabriela Mistral"])
                self.assertEqual(signals["birth_name"], "Lucila Godoy Alcayaga")
                self.assertIn("Lucila Godoy Alcayaga", signals["all_aliases"])
                self.assertIn("Габриэла Мистраль", signals["all_aliases"])
                self.assertEqual(
                    signals["external_ids"],
                    {
                        "wikidata": "Q80871",
                        "openlibrary": "OL41892A",
                        "viaf": "7394563",
                        "isni": "0000000121192660",
                        "wikipedia_en": "Gabriela Mistral",
                        "wikipedia_es": "Gabriela Mistral",
                    },
                )

                obs = wd.build_observation(gabriela_entity)
                self.assertEqual(obs.source_name, "wikidata")
                self.assertEqual(obs.source_entity_id, "Q80871")
                self.assertEqual(obs.source_url, "https://www.wikidata.org/wiki/Q80871")
                self.assertEqual(obs.claimed_name, "Gabriela Mistral")
                self.assertEqual(obs.nationality, "Chile")
                self.assertEqual(obs.primary_language, "Spanish")
                self.assertEqual(obs.extra_data["nationalities"], ["Chile"])
                self.assertEqual(obs.extra_data["occupations"], ["poet", "writer"])
                self.assertEqual(obs.extra_data["awards"], ["Nobel Prize in Literature"])
                # Compact raw_payload strips non-EN/ES sitelinks while recording sitelink_count.
                self.assertEqual(set(obs.raw_payload["sitelinks"].keys()), {"enwiki", "eswiki"})
                self.assertEqual(obs.raw_payload["sitelink_count"], 4)
                self.assertTrue(bool(obs.payload_hash))
                self.assertEqual(len(label_calls), 1)

            # Verify persisted disk label cache works offline in a brand-new client instance.
            def fail_if_network(request: httpx.Request) -> httpx.Response:
                raise AssertionError("Should serve persisted QID labels offline without HTTP")

            with _make_client(tmpdir, fail_if_network, offline_only=True) as offline_http:
                offline_wd = WikidataClient(offline_http)
                resolved = offline_wd.resolve_qid_labels(["Q298", "Q36180"])
                self.assertEqual(resolved, {"Q298": "Chile", "Q36180": "writer"})

    def test_non_human_family_name_and_bce_precision9_signals(self) -> None:
        family_name_entity = {
            "id": "Q16867031",
            "labels": {"en": {"value": "Shelley"}},
            "descriptions": {"en": {"value": "family name"}},
            "claims": {"P31": [_make_claim("Q101352")]},
            "sitelinks": {},
        }
        socrates_entity = {
            "id": "Q913",
            "labels": {"en": {"value": "Socrates"}, "es": {"value": "Sócrates"}},
            "descriptions": {"en": {"value": "Ancient Greek philosopher"}},
            "claims": {
                "P31": [_make_claim("Q5")],
                "P106": [_make_claim("Q4964182")],
                "P569": [_make_claim({"time": "-0469-00-00T00:00:00Z", "precision": 9}, datatype="time")],
                "P570": [_make_claim({"time": "-0399-00-00T00:00:00Z", "precision": 9}, datatype="time")],
            },
            "sitelinks": {"enwiki": {"title": "Socrates"}},
        }

        with tempfile.TemporaryDirectory() as tmpdir:
            with _make_client(tmpdir, lambda req: httpx.Response(200, json={})) as http:
                wd = WikidataClient(http)

                fam_sig = wd.extract_entity_signals(family_name_entity)
                self.assertFalse(fam_sig["is_human"])
                self.assertTrue(fam_sig["is_family_or_given_name"])
                self.assertFalse(fam_sig["is_literary_or_author"])

                soc_sig = wd.extract_entity_signals(socrates_entity)
                self.assertTrue(soc_sig["is_human"])
                self.assertTrue(soc_sig["is_literary_or_author"])
                self.assertEqual(soc_sig["birth_year"], -469)
                self.assertEqual(soc_sig["birth_date"], "-0469")
                self.assertEqual(soc_sig["death_year"], -399)
                self.assertEqual(soc_sig["death_date"], "-0399")

                # Literary signal via P648 alone or Spanish description alone (without P106)
                p648_only = {
                    "id": "Q7777",
                    "labels": {"en": {"value": "Example Author"}},
                    "descriptions": {},
                    "claims": {
                        "P31": [_make_claim("Q5")],
                        "P648": [_make_claim("OL1234A", datatype="external-id")],
                    },
                    "sitelinks": {},
                }
                self.assertTrue(wd.extract_entity_signals(p648_only)["is_literary_or_author"])

                es_desc_only = {
                    "id": "Q8888",
                    "labels": {"es": {"value": "Autor Ejemplo"}},
                    "descriptions": {"es": {"value": "escritor y filósofo español"}},
                    "claims": {"P31": [_make_claim("Q5")]},
                    "sitelinks": {},
                }
                self.assertTrue(wd.extract_entity_signals(es_desc_only)["is_literary_or_author"])


class TestOpenLibraryClient(unittest.TestCase):
    def test_search_and_detail_including_redirect_and_404(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            path = request.url.path
            if path == "/search/authors.json":
                return httpx.Response(
                    200,
                    json={
                        "docs": [
                            {
                                "key": "/authors/OL41892A",
                                "name": "Gabriela Mistral",
                                "alternate_names": ["Lucila Godoy Alcayaga"],
                                "birth_date": "7 April 1889",
                                "death_date": "10 January 1957",
                                "top_work": "Desolación",
                                "work_count": 142,
                                "top_subjects": ["Poetry", "Chilean poetry"],
                            }
                        ]
                    },
                )
            if path == "/authors/OL_OLD_A.json":
                return httpx.Response(
                    200,
                    json={
                        "key": "/authors/OL_OLD_A",
                        "type": {"key": "/type/redirect"},
                        "location": "/authors/OL41892A",
                    },
                )
            if path == "/authors/OL41892A.json":
                return httpx.Response(
                    200,
                    json={
                        "key": "/authors/OL41892A",
                        "name": "Gabriela Mistral",
                        "birth_date": "7 April 1889",
                        "death_date": "10 January 1957",
                    },
                )
            return httpx.Response(404)

        with tempfile.TemporaryDirectory() as tmpdir:
            with _make_client(tmpdir, handler) as http:
                ol = OpenLibraryClient(http)
                docs = ol.search_authors("Gabriela Mistral")
                self.assertEqual(len(docs), 1)
                self.assertEqual(docs[0]["key"], "OL41892A")
                self.assertEqual(docs[0]["work_count"], 142)

                detail = ol.fetch_author_detail("/authors/OL_OLD_A")
                self.assertIsNotNone(detail)
                assert detail is not None
                self.assertEqual(detail["key"], "/authors/OL41892A")

                self.assertIsNone(ol.fetch_author_detail("OL_MISSING_A"))

    def test_build_observation_combines_detail_and_search_doc_and_cleans_bio(self) -> None:
        search_doc = {
            "key": "OL41892A",
            "name": "Gabriela Mistral",
            "alternate_names": ["Lucila Godoy Alcayaga", "Mistral, Gabriela"],
            "birth_date": "1889",
            "death_date": "1957",
            "top_work": "Desolación",
            "work_count": 142,
            "top_subjects": ["Poetry", "Chilean literature"],
        }
        detail = {
            "key": "/authors/OL41892A",
            "name": "Gabriela Mistral",
            "personal_name": "Lucila Godoy Alcayaga",
            "birth_date": "7 April 1889",
            "death_date": "10 January 1957",
            "bio": {
                "type": "/type/text",
                "value": (
                    "Gabriela Mistral was a [Chilean poet](https://en.wikipedia.org/wiki/Chile) "
                    "and **Nobel laureate** from [Vicuña][1].\n\n"
                    "[1]: https://en.wikipedia.org/wiki/Vicu%C3%B1a"
                ),
            },
            "remote_ids": {
                "wikidata": "Q80871",
                "viaf": "7394563",
                "isni": "0000 0001 2119 2660",
            },
            "wikipedia": "https://en.wikipedia.org/wiki/Gabriela_Mistral",
        }

        with tempfile.TemporaryDirectory() as tmpdir:
            with _make_client(tmpdir, lambda req: httpx.Response(200, json={})) as http:
                ol = OpenLibraryClient(http)
                obs = ol.build_observation(detail, search_doc)
                self.assertIsNotNone(obs)
                assert obs is not None

                self.assertEqual(obs.source_name, "openlibrary")
                self.assertEqual(obs.source_entity_id, "OL41892A")
                self.assertEqual(obs.source_url, "https://openlibrary.org/authors/OL41892A")
                self.assertEqual(obs.claimed_name, "Gabriela Mistral")
                self.assertEqual(obs.birth_year, 1889)
                self.assertEqual(obs.birth_date, "1889-04-07")
                self.assertEqual(obs.death_year, 1957)
                self.assertEqual(obs.death_date, "1957-01-10")
                self.assertEqual(obs.work_count, 142)
                self.assertEqual(
                    obs.short_bio,
                    "Gabriela Mistral was a Chilean poet and Nobel laureate from Vicuña.",
                )
                self.assertEqual(
                    obs.external_ids,
                    {
                        "openlibrary": "OL41892A",
                        "wikidata": "Q80871",
                        "viaf": "7394563",
                        "isni": "0000000121192660",
                        "wikipedia_en": "Gabriela Mistral",
                    },
                )
                self.assertEqual(obs.extra_data["top_work"], "Desolación")
                self.assertEqual(obs.extra_data["top_subjects"], ["Poetry", "Chilean literature"])

    def test_openlibrary_plain_string_long_bio_and_bce_date(self) -> None:
        long_bio = ("Socrates was a classical Greek philosopher credited as founder of Western philosophy. " * 20).strip()
        detail = {
            "key": "/authors/OL1999A",
            "name": "Socrates",
            "birth_date": "469 B.C.",
            "death_date": "399 B.C.",
            "bio": long_bio,
        }

        with tempfile.TemporaryDirectory() as tmpdir:
            with _make_client(tmpdir, lambda req: httpx.Response(200, json={})) as http:
                ol = OpenLibraryClient(http)
                obs = ol.build_observation(detail)
                self.assertIsNotNone(obs)
                assert obs is not None
                self.assertEqual(obs.birth_year, -469)
                self.assertEqual(obs.birth_date, "-0469")
                self.assertEqual(obs.death_year, -399)
                self.assertEqual(obs.death_date, "-0399")
                self.assertIsNotNone(obs.short_bio)
                assert obs.short_bio is not None
                self.assertLessEqual(len(obs.short_bio), 1000)

                self.assertIsNone(ol.build_observation(None, None))

                # Search-doc-only fallback and links[] Wikipedia extraction
                search_only = ol.build_observation(
                    None,
                    {
                        "key": "OL999A",
                        "name": "Julio Cortázar",
                        "birth_date": "1914",
                        "death_date": "1984",
                        "work_count": 210,
                        "top_work": "Rayuela",
                    },
                )
                self.assertIsNotNone(search_only)
                assert search_only is not None
                self.assertEqual(search_only.source_entity_id, "OL999A")
                self.assertEqual(search_only.birth_year, 1914)
                self.assertEqual(search_only.work_count, 210)

                links_detail = {
                    "key": "/authors/OL555A",
                    "name": "Gabriel García Márquez",
                    "links": [
                        {
                            "title": "Wikipedia",
                            "url": "https://es.wikipedia.org/wiki/Gabriel_Garc%C3%ADa_M%C3%A1rquez",
                        }
                    ],
                }
                links_obs = ol.build_observation(links_detail)
                self.assertIsNotNone(links_obs)
                assert links_obs is not None
                self.assertEqual(
                    links_obs.external_ids.get("wikipedia_es"),
                    "Gabriel García Márquez",
                )


class TestWikipediaClient(unittest.TestCase):
    def test_fetch_page_and_search_title_en_and_es(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            params = parse_qs(request.url.query.decode("utf-8"))
            if params.get("list") == ["search"]:
                return httpx.Response(
                    200,
                    json={"query": {"search": [{"title": "Gabriela Mistral"}, {"title": "Mistral"}]}},
                )
            title = params["titles"][0]
            if title == "Missing Author":
                return httpx.Response(
                    200,
                    json={"query": {"pages": {"-1": {"ns": 0, "title": "Missing Author", "missing": ""}}}},
                )
            return httpx.Response(
                200,
                json={
                    "query": {
                        "pages": {
                            "1234": {
                                "pageid": 1234,
                                "title": "Gabriela Mistral",
                                "fullurl": f"https://{request.url.host}/wiki/Gabriela_Mistral",
                                "description": "Chilean poet, diplomat, and educator (1889–1957)",
                                "extract": "Gabriela Mistral (7 April 1889 – 10 January 1957) was a Chilean poet.",
                                "categories": [
                                    {"title": "Category:1889 births"},
                                    {"title": "Category:1957 deaths"},
                                ],
                                "thumbnail": {"source": "https://upload.wikimedia.org/mistral.jpg"},
                            }
                        }
                    }
                },
            )

        with tempfile.TemporaryDirectory() as tmpdir:
            with _make_client(tmpdir, handler) as http:
                wp = WikipediaClient(http)
                titles = wp.search_title("Gabriela Mistral", lang="en", limit=2)
                self.assertEqual(titles, ["Gabriela Mistral", "Mistral"])

                page = wp.fetch_page("Gabriela Mistral", lang="en")
                self.assertIsNotNone(page)
                assert page is not None
                self.assertEqual(page["title"], "Gabriela Mistral")

                self.assertIsNone(wp.fetch_page("Missing Author", lang="en"))

    def test_extract_years_categories_living_bce_and_es_parenthetical(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            with _make_client(tmpdir, lambda req: httpx.Response(200, json={})) as http:
                wp = WikipediaClient(http)

                # EN deceased: categories + parenthetical full dates
                en_deceased = {
                    "title": "Gabriela Mistral",
                    "extract": "Lucila Godoy Alcayaga (7 April 1889 – 10 January 1957), known as Gabriela Mistral, was a Chilean poet.",
                    "categories": [
                        {"title": "Category:1889 births"},
                        {"title": "Category:1957 deaths"},
                    ],
                }
                self.assertEqual(
                    wp.extract_years_from_page(en_deceased, lang="en"),
                    (1889, 1957, "1889-04-07", "1957-01-10"),
                )

                # EN living: Category:Living people forces death_year=None
                en_living = {
                    "title": "Isabel Allende",
                    "extract": "Isabel Allende Llona (born August 2, 1942) is a Chilean writer active from 1982–2024.",
                    "categories": [
                        {"title": "Category:1942 births"},
                        {"title": "Category:Living people"},
                    ],
                }
                self.assertEqual(
                    wp.extract_years_from_page(en_living, lang="en"),
                    (1942, None, "1942-08-02", None),
                )

                # EN BCE categories + shared-era parenthetical
                en_bce = {
                    "title": "Socrates",
                    "extract": "Socrates (c. 470 – 399 BC) was a Greek philosopher from Athens.",
                    "categories": [
                        {"title": "Category:470 BC births"},
                        {"title": "Category:399 BC deaths"},
                    ],
                }
                self.assertEqual(
                    wp.extract_years_from_page(en_bce, lang="en"),
                    (-470, -399, "-0470", "-0399"),
                )

                # ES categories + ES place-prefixed full dates
                es_gabo = {
                    "title": "Gabriel García Márquez",
                    "extract": (
                        "Gabriel José de la Concordia García Márquez "
                        "(Aracataca, 6 de marzo de 1927-Ciudad de México, 17 de abril de 2014) "
                        "fue un escritor y periodista colombiano."
                    ),
                    "categories": [
                        {"title": "Categoría:Nacidos en 1927"},
                        {"title": "Categoría:Fallecidos en 2014"},
                    ],
                }
                self.assertEqual(
                    wp.extract_years_from_page(es_gabo, lang="es"),
                    (1927, 2014, "1927-03-06", "2014-04-17"),
                )

                # ES century category should NOT be misparsed as an exact year
                es_homer = {
                    "title": "Homero",
                    "extract": "Homero es el nombre dado al aedo griego antiguo.",
                    "categories": [{"title": "Categoría:Nacidos en el siglo VIII a. C."}],
                }
                self.assertEqual(
                    wp.extract_years_from_page(es_homer, lang="es"),
                    (None, None, None, None),
                )

                # Fallback to parenthetical when categories are absent (including short BCE range)
                paren_only = {
                    "title": "Virgil",
                    "extract": "Publius Vergilius Maro (70 – 19 BC) was an ancient Roman poet.",
                    "categories": [],
                }
                self.assertEqual(
                    wp.extract_years_from_page(paren_only, lang="en"),
                    (-70, -19, "-0070", "-0019"),
                )

                born_only = {
                    "title": "Living Author",
                    "extract": "Living Author (born 1950) is an essayist.",
                    "categories": [],
                }
                self.assertEqual(
                    wp.extract_years_from_page(born_only, lang="en"),
                    (1950, None, "1950", None),
                )

                # Nested parens "(assumed)" and Russian Old Style "[O.S. ...]" bracketed notes
                cervantes = {
                    "title": "Miguel de Cervantes",
                    "extract": (
                        "Miguel de Cervantes Saavedra (Spanish: [miˈɣel]; "
                        "29 September 1547 (assumed) – 22 April 1616) was a Spanish writer."
                    ),
                    "categories": [
                        {"title": "Category:1547 births"},
                        {"title": "Category:1616 deaths"},
                    ],
                }
                self.assertEqual(
                    wp.extract_years_from_page(cervantes, lang="en"),
                    (1547, 1616, "1547-09-29", "1616-04-22"),
                )

                dostoevsky = {
                    "title": "Fyodor Dostoevsky",
                    "extract": (
                        "Fyodor Mikhailovich Dostoevsky (11 November [O.S. 30 October] 1821 – "
                        "9 February [O.S. 28 January] 1881) was a Russian novelist."
                    ),
                    "categories": [
                        {"title": "Category:1821 births"},
                        {"title": "Category:1881 deaths"},
                    ],
                }
                self.assertEqual(
                    wp.extract_years_from_page(dostoevsky, lang="en"),
                    (1821, 1881, "1821-11-11", "1881-02-09"),
                )

    def test_nationality_hint_and_build_observation(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            with _make_client(tmpdir, lambda req: httpx.Response(200, json={})) as http:
                wp = WikipediaClient(http)

                # Description demonym mappings (EN & ES)
                self.assertEqual(wp.extract_nationality_hint("Chilean author and diplomat", []), "Chile")
                self.assertEqual(wp.extract_nationality_hint("Colombian novelist", []), "Colombia")
                self.assertEqual(wp.extract_nationality_hint("English novelist and essayist", []), "United Kingdom")
                self.assertEqual(wp.extract_nationality_hint("American novelist", []), "United States")
                self.assertEqual(wp.extract_nationality_hint("Ancient Greek philosopher", []), "Greece")
                self.assertEqual(wp.extract_nationality_hint("Czech writer", []), "Czech Republic")
                self.assertEqual(wp.extract_nationality_hint("Vietnamese poet", []), "Vietnam")
                self.assertEqual(wp.extract_nationality_hint("escritor colombiano", [], lang="es"), "Colombia")

                # Language qualifiers and regional labels must NOT pollute nationality
                self.assertEqual(
                    wp.extract_nationality_hint("Spanish-language Argentine writer", []),
                    "Argentina",
                )
                self.assertEqual(
                    wp.extract_nationality_hint("escritor argentino en lengua española", [], lang="es"),
                    "Argentina",
                )
                self.assertIsNone(wp.extract_nationality_hint("Latin American writer", []))
                self.assertIsNone(wp.extract_nationality_hint("Writer and activist", []))

                # Category fallback ignores expatriate/language categories and picks biographical ones
                self.assertEqual(
                    wp.extract_nationality_hint(
                        None,
                        [
                            "Category:Spanish-language writers",
                            "Category:Expatriates in France",
                            "Category:20th-century Chilean poets",
                        ],
                    ),
                    "Chile",
                )
                self.assertEqual(
                    wp.extract_nationality_hint(
                        None,
                        ["Categoría:Escritores de Colombia del siglo XX"],
                        lang="es",
                    ),
                    "Colombia",
                )

                # Full observation construction
                page = {
                    "pageid": 1234,
                    "title": "Gabriela Mistral",
                    "fullurl": "https://en.wikipedia.org/wiki/Gabriela_Mistral",
                    "description": "Chilean poet, diplomat, and educator (1889–1957)",
                    "extract": "Gabriela Mistral (7 April 1889 – 10 January 1957) was a Chilean poet.",
                    "categories": [
                        {"title": "Category:1889 births"},
                        {"title": "Category:1957 deaths"},
                        {"title": "Category:Chilean poets"},
                    ],
                    "thumbnail": {"source": "https://upload.wikimedia.org/mistral.jpg"},
                }
                obs = wp.build_observation(page, lang="en")
                self.assertIsNotNone(obs)
                assert obs is not None
                self.assertEqual(obs.source_name, "wikipedia")
                self.assertEqual(obs.source_entity_id, "en:Gabriela Mistral")
                self.assertEqual(obs.source_url, "https://en.wikipedia.org/wiki/Gabriela_Mistral")
                self.assertEqual(obs.claimed_name, "Gabriela Mistral")
                self.assertEqual(obs.birth_year, 1889)
                self.assertEqual(obs.death_year, 1957)
                self.assertEqual(obs.birth_date, "1889-04-07")
                self.assertEqual(obs.death_date, "1957-01-10")
                self.assertEqual(obs.nationality, "Chile")
                self.assertEqual(obs.external_ids, {"wikipedia_en": "Gabriela Mistral"})
                self.assertEqual(obs.extra_data["lang"], "en")
                self.assertEqual(
                    obs.extra_data["thumbnail_url"],
                    "https://upload.wikimedia.org/mistral.jpg",
                )
                self.assertEqual(obs.raw_payload, page)
                self.assertTrue(bool(obs.payload_hash))


if __name__ == "__main__":
    unittest.main()
