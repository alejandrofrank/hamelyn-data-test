"""Unit tests for src/models.py and src/normalize.py."""

from __future__ import annotations

import csv
from pathlib import Path
import unittest

from src.models import (
    CandidateSummary,
    NormalizedMention,
    ResolutionDecision,
    SourceObservation,
    compute_payload_hash,
)
from src.normalize import deduplicate_aliases, fold_key, normalize_mention


class TestModels(unittest.TestCase):
    def test_compute_payload_hash_is_deterministic_across_key_order(self) -> None:
        h1 = compute_payload_hash({"b": 2, "a": [1, {"z": True, "y": "é"}]})
        h2 = compute_payload_hash({"a": [1, {"y": "é", "z": True}], "b": 2})
        self.assertEqual(h1, h2)
        self.assertEqual(len(h1), 64)

    def test_source_observation_auto_populates_payload_hash(self) -> None:
        payload = {"id": "Q5878", "label": "Gabriel García Márquez"}
        obs = SourceObservation(
            source_name="wikidata",
            source_entity_id="Q5878",
            raw_payload=payload,
        )
        self.assertEqual(obs.payload_hash, compute_payload_hash(payload))

        explicit = SourceObservation(
            source_name="wikidata",
            source_entity_id="Q5878",
            raw_payload=payload,
            payload_hash="custom-hash",
        )
        self.assertEqual(explicit.payload_hash, "custom-hash")

    def test_candidate_summary_to_dict(self) -> None:
        candidate = CandidateSummary(
            source_name="wikidata",
            entity_id="Q9061",
            label="J. R. R. Tolkien",
            description="English writer and philologist",
            score=0.97,
            sitelinks=180,
            work_count=45,
        )
        self.assertEqual(
            candidate.to_dict(),
            {
                "source_name": "wikidata",
                "entity_id": "Q9061",
                "label": "J. R. R. Tolkien",
                "description": "English writer and philologist",
                "score": 0.97,
                "sitelinks": 180,
                "work_count": 45,
            },
        )

    def test_resolution_decision_defaults(self) -> None:
        mention = NormalizedMention(
            row_num=2,
            raw_name="Isabel Allende",
            cleaned_name="Isabel Allende",
            query_name="Isabel Allende",
            normalized_key="isabel allende",
            token_count=2,
        )
        decision = ResolutionDecision(
            mention=mention,
            status="matched",
            match_method="wikidata_exact",
            confidence=0.95,
        )
        self.assertEqual(decision.aliases, [])
        self.assertEqual(decision.normalized_keys, [])
        self.assertEqual(decision.external_ids, {})
        self.assertEqual(decision.observations, [])
        self.assertEqual(decision.candidates, [])
        self.assertIsNone(decision.matched_author_id)


class TestFoldKey(unittest.TestCase):
    def test_whitespace_nbsp_zwsp_bom_and_dashes(self) -> None:
        self.assertEqual(fold_key("\ufeff  Carmen\u00a0Laforet\t\n "), "carmen laforet")
        self.assertEqual(fold_key("Juan\u200bGómez\u2013Jurado"), "juan gomez jurado")
        self.assertEqual(fold_key("Arturo Pérez\u2014Reverte"), "arturo perez reverte")

    def test_combining_and_precomposed_diacritics_match(self) -> None:
        precomposed = fold_key("Arturo Pérez-Reverte")
        decomposed = fold_key("Arturo Pe\u0301rez-Reverte")
        ascii_only = fold_key("Arturo Perez Reverte")
        self.assertEqual(precomposed, "arturo perez reverte")
        self.assertEqual(decomposed, precomposed)
        self.assertEqual(ascii_only, precomposed)

    def test_special_latin_letters_fold_cleanly(self) -> None:
        self.assertEqual(fold_key("Wisława Szymborska"), "wislawa szymborska")
        self.assertEqual(fold_key("Łukasz Đorđević"), "lukasz dordevic")
        self.assertEqual(fold_key("Søren Kierkegaard"), "soren kierkegaard")
        self.assertEqual(fold_key("Jo Nesbø"), "jo nesbo")
        self.assertEqual(fold_key("Günter Strauß"), "gunter strauss")
        self.assertEqual(fold_key("Ahmet Hamdi Tanpınar"), "ahmet hamdi tanpinar")
        self.assertEqual(fold_key("Ælfric Cœur"), "aelfric coeur")
        self.assertEqual(fold_key("Natsume Sōseki"), "natsume soseki")
        self.assertEqual(fold_key("Kenzaburō Ōe"), "kenzaburo oe")
        self.assertEqual(fold_key("Ngũgĩ wa Thiong'o"), "ngugi wa thiong'o")

    def test_cyrillic_preserved_and_yo_folded_to_ye(self) -> None:
        self.assertEqual(fold_key("Фёдор Достоевский"), "федор достоевский")
        self.assertEqual(fold_key("Федор Достоевский"), "федор достоевский")

    def test_apostrophes_and_initials(self) -> None:
        self.assertEqual(fold_key("Flannery O'Connor"), "flannery o'connor")
        self.assertEqual(fold_key("Flannery O\u2019Connor"), "flannery o'connor")
        self.assertEqual(fold_key("Flannery O`Connor"), "flannery o'connor")
        self.assertEqual(fold_key("J.R.R. Tolkien"), "j r r tolkien")
        self.assertEqual(fold_key("J. R. R. Tolkien"), "j r r tolkien")
        self.assertEqual(fold_key("J.K. Rowling"), "j k rowling")


class TestNormalizeMention(unittest.TestCase):
    def test_blank_rows(self) -> None:
        for raw in ("", "   ", "\u00a0\t\n"):
            m = normalize_mention(241, raw)
            self.assertTrue(m.is_non_person)
            self.assertEqual(m.non_person_reason, "blank_row")
            self.assertEqual(m.normalized_key, "")
            self.assertEqual(m.token_count, 0)

    def test_whitespace_padding_and_nbsp_and_combining_marks(self) -> None:
        a1 = normalize_mention(3, "Isabel Allende")
        a2 = normalize_mention(12, "  Isabel Allende ")
        self.assertEqual(a1.normalized_key, a2.normalized_key)
        self.assertEqual(a2.cleaned_name, "Isabel Allende")
        self.assertEqual(a2.raw_name, "  Isabel Allende ")

        c1 = normalize_mention(17, "Carmen Laforet")
        c2 = normalize_mention(552, "Carmen\xa0Laforet")
        self.assertEqual(c1.normalized_key, c2.normalized_key)
        self.assertEqual(c2.cleaned_name, "Carmen Laforet")

        p1 = normalize_mention(19, "Arturo Pérez-Reverte")
        p2 = normalize_mention(364, "Arturo Pe\u0301rez-Reverte")
        self.assertEqual(p1.cleaned_name, p2.cleaned_name)
        self.assertEqual(p1.normalized_key, p2.normalized_key)

    def test_accents_and_macrons(self) -> None:
        self.assertEqual(
            normalize_mention(2, "Gabriel García Márquez").normalized_key,
            normalize_mention(511, "Gabriel Garcia Marquez").normalized_key,
        )
        self.assertEqual(
            normalize_mention(4, "Jorge Luis Borges").normalized_key,
            normalize_mention(232, "Jorge Luís Borges").normalized_key,
        )
        self.assertEqual(
            normalize_mention(125, "Natsume Sōseki").normalized_key,
            normalize_mention(436, "Natsume Soseki").normalized_key,
        )
        self.assertEqual(
            normalize_mention(197, "Kenzaburo Oe").normalized_key,
            normalize_mention(441, "Kenzaburō Ōe").normalized_key,
        )
        self.assertEqual(
            normalize_mention(116, "Ernesto Sabato").normalized_key,
            normalize_mention(272, "Ernesto Sábato").normalized_key,
        )

    def test_inverted_names_and_particles(self) -> None:
        goethe = normalize_mention(72, "Goethe, Johann Wolfgang von")
        self.assertEqual(goethe.query_name, "Johann Wolfgang von Goethe")
        self.assertEqual(goethe.normalized_key, "johann wolfgang von goethe")
        self.assertTrue(goethe.extracted_hints.get("inverted_format"))

        cervantes = normalize_mention(178, "Cervantes Saavedra, Miguel de")
        self.assertEqual(cervantes.query_name, "Miguel de Cervantes Saavedra")
        self.assertEqual(cervantes.normalized_key, "miguel de cervantes saavedra")
        self.assertTrue(cervantes.extracted_hints.get("inverted_format"))

    def test_life_dates_extraction_and_inversion(self) -> None:
        dumas = normalize_mention(377, "Dumas, Alexandre, 1802-1870")
        self.assertEqual(dumas.query_name, "Alexandre Dumas")
        self.assertEqual(dumas.normalized_key, "alexandre dumas")
        self.assertEqual(dumas.extracted_hints["birth_year"], 1802)
        self.assertEqual(dumas.extracted_hints["death_year"], 1870)
        self.assertTrue(dumas.extracted_hints["inverted_format"])

        open_ended = normalize_mention(1, "Smith, Jane, 1950-")
        self.assertEqual(open_ended.query_name, "Jane Smith")
        self.assertEqual(open_ended.extracted_hints["birth_year"], 1950)
        self.assertNotIn("death_year", open_ended.extracted_hints)

        born_only = normalize_mention(2, "Smith, Jane, b. 1950")
        self.assertEqual(born_only.query_name, "Jane Smith")
        self.assertEqual(born_only.extracted_hints["birth_year"], 1950)

        died_only = normalize_mention(3, "Smith, Jane, d. 1870")
        self.assertEqual(died_only.query_name, "Jane Smith")
        self.assertEqual(died_only.extracted_hints["death_year"], 1870)

        en_dash = normalize_mention(4, "Alexandre Dumas, 1802\u20131870")
        self.assertEqual(en_dash.query_name, "Alexandre Dumas")
        self.assertEqual(en_dash.extracted_hints["birth_year"], 1802)
        self.assertEqual(en_dash.extracted_hints["death_year"], 1870)
        self.assertNotIn("inverted_format", en_dash.extracted_hints)

    def test_suffix_not_inverted(self) -> None:
        mlk = normalize_mention(1, "Martin Luther King, Jr.")
        self.assertEqual(mlk.query_name, "Martin Luther King, Jr.")
        self.assertEqual(mlk.normalized_key, "martin luther king jr")
        self.assertNotIn("inverted_format", mlk.extracted_hints)

        henry_comma = normalize_mention(2, "Henry James, Sr.")
        henry_plain = normalize_mention(327, "Henry James Sr.")
        self.assertEqual(henry_comma.normalized_key, henry_plain.normalized_key)
        self.assertNotIn("inverted_format", henry_comma.extracted_hints)

    def test_all_caps_smart_title_case_and_lowercase_preservation(self) -> None:
        ggm = normalize_mention(583, "GARCÍA MÁRQUEZ, GABRIEL")
        self.assertEqual(ggm.query_name, "Gabriel García Márquez")
        self.assertEqual(ggm.normalized_key, "gabriel garcia marquez")
        self.assertTrue(ggm.extracted_hints.get("inverted_format"))

        sor = normalize_mention(1, "SOR JUANA INÉS DE LA CRUZ")
        self.assertEqual(sor.query_name, "Sor Juana Inés de la Cruz")

        oconnor = normalize_mention(2, "FLANNERY O'CONNOR")
        self.assertEqual(oconnor.query_name, "Flannery O'Connor")

        reverte = normalize_mention(3, "ARTURO PÉREZ-REVERTE")
        self.assertEqual(reverte.query_name, "Arturo Pérez-Reverte")

        jrr_caps = normalize_mention(4, "J.R.R. TOLKIEN")
        self.assertEqual(jrr_caps.query_name, "J. R. R. Tolkien")

        # Intentional lowercase styling must not be altered.
        bh = normalize_mention(584, "bell hooks")
        self.assertEqual(bh.query_name, "bell hooks")
        self.assertEqual(bh.normalized_key, "bell hooks")

    def test_initials_variants_converge(self) -> None:
        t1 = normalize_mention(139, "J. R. R. Tolkien")
        t2 = normalize_mention(187, "J.R.R. Tolkien")
        t3 = normalize_mention(256, "Tolkien, J. R. R.")
        self.assertEqual(t1.query_name, "J. R. R. Tolkien")
        self.assertEqual(t2.query_name, "J. R. R. Tolkien")
        self.assertEqual(t3.query_name, "J. R. R. Tolkien")
        self.assertEqual(t1.normalized_key, "j r r tolkien")
        self.assertEqual(t2.normalized_key, t1.normalized_key)
        self.assertEqual(t3.normalized_key, t1.normalized_key)

        r1 = normalize_mention(124, "J. K. Rowling")
        r2 = normalize_mention(647, "Rowling, J.K.")
        self.assertEqual(r2.query_name, "J. K. Rowling")
        self.assertEqual(r1.normalized_key, r2.normalized_key)

        seuss = normalize_mention(634, "Dr. Seuss")
        self.assertEqual(seuss.query_name, "Dr. Seuss")

    def test_apostrophes_and_cyrillic(self) -> None:
        flannery = normalize_mention(229, "Flannery O'Connor")
        self.assertEqual(flannery.query_name, "Flannery O'Connor")
        self.assertEqual(flannery.normalized_key, "flannery o'connor")

        ngugi = normalize_mention(273, "Ngũgĩ wa Thiong'o")
        self.assertEqual(ngugi.query_name, "Ngũgĩ wa Thiong'o")
        self.assertEqual(ngugi.normalized_key, "ngugi wa thiong'o")

        dost = normalize_mention(153, "Фёдор Достоевский")
        self.assertEqual(dost.query_name, "Фёдор Достоевский")
        self.assertEqual(dost.normalized_key, "федор достоевский")
        self.assertEqual(dost.token_count, 2)

    def test_role_annotations(self) -> None:
        cortazar = normalize_mention(638, "Julio Cortázar (traductor)")
        self.assertFalse(cortazar.is_non_person)
        self.assertEqual(cortazar.query_name, "Julio Cortázar")
        self.assertEqual(cortazar.normalized_key, "julio cortazar")
        self.assertEqual(cortazar.extracted_hints["role"], "translator")
        self.assertEqual(cortazar.extracted_hints["raw_role"], "traductor")

        editor = normalize_mention(1, "Jane Doe (ed.)")
        self.assertEqual(editor.query_name, "Jane Doe")
        self.assertEqual(editor.extracted_hints["role"], "editor")

        prologo = normalize_mention(2, "Juan Pérez (prólogo)")
        self.assertEqual(prologo.query_name, "Juan Pérez")
        self.assertEqual(prologo.extracted_hints["role"], "prologue")

        illustrator = normalize_mention(3, "Ana López (ilustradora)")
        self.assertEqual(illustrator.query_name, "Ana López")
        self.assertEqual(illustrator.extracted_hints["role"], "illustrator")

    def test_non_person_sentinels(self) -> None:
        cases = [
            (150, "Anónimo"),
            (179, "Desconocido"),
            (470, "VV.AA."),
            (650, "Anonymous"),
            (651, "Various Authors"),
            (1, "Varios Autores"),
            (2, "Autores Varios"),
            (3, "et al."),
            (4, "Sin autor"),
            (5, "N/A"),
            (6, "None"),
            (7, "unknown"),
            (8, "VVAA"),
        ]
        for row_num, raw in cases:
            with self.subTest(raw=raw):
                m = normalize_mention(row_num, raw)
                self.assertTrue(m.is_non_person)
                self.assertEqual(m.non_person_reason, "collective_or_unknown")

    def test_deduplicate_aliases_prefers_accented_and_proper_case(self) -> None:
        aliases, keys = deduplicate_aliases(
            [
                "Gabriel Garcia Marquez",
                "GABRIEL GARCÍA MÁRQUEZ",
                "Gabriel García Márquez",
                "  Gabriel Garcia Marquez ",
                "Natsume Soseki",
                "Natsume Sōseki",
                "J.R.R. Tolkien",
                "J. R. R. Tolkien",
                "",
                "   ",
            ]
        )
        self.assertEqual(
            aliases,
            [
                "Gabriel García Márquez",
                "Natsume Sōseki",
                "J. R. R. Tolkien",
            ],
        )
        self.assertEqual(
            keys,
            [
                "gabriel garcia marquez",
                "natsume soseki",
                "j r r tolkien",
            ],
        )

    def test_seed_csv_smoke_profile(self) -> None:
        seed_path = Path(__file__).resolve().parent.parent / "data" / "raw" / "authors_seed.csv"
        if not seed_path.is_file():
            self.skipTest("authors_seed.csv not found")

        with seed_path.open("r", encoding="utf-8") as fh:
            rows = list(csv.reader(fh))[1:]

        mentions = [normalize_mention(idx, row[0] if row else "") for idx, row in enumerate(rows, start=2)]
        self.assertEqual(len(mentions), 650)

        non_person_rows = {m.row_num: m.non_person_reason for m in mentions if m.is_non_person}
        self.assertEqual(
            non_person_rows,
            {
                150: "collective_or_unknown",
                179: "collective_or_unknown",
                241: "blank_row",
                470: "collective_or_unknown",
                650: "collective_or_unknown",
                651: "collective_or_unknown",
            },
        )


if __name__ == "__main__":
    unittest.main()
