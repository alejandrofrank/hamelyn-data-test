# Author Enrichment Data Quality Report

- **Batch ID:** `seed_run_v1`
- **Generated At (UTC):** `2026-12-20T20:49:18.262933+00:00`

## Pipeline Summary KPIs

| Metric | Value |
|---|---:|
| Total seed mentions | 650 |
| Matched mentions | 632 |
| Ambiguous mentions | 8 |
| Unresolved mentions | 4 |
| Non-person / blank mentions | 6 |
| Unique canonical authors | 553 |
| Duplicates / aliases merged | 79 |
| Authors with >= 3 sources | 547 |
| Authors with 2 sources | 5 |
| Authors with 1 source | 1 |
| Authors with any conflict | 141 |
| Field conflicts majority-resolved | 52 |
| Field conflicts tied (set NULL) | 116 |
| `birth_year` completeness | 97.47% |
| `nationality` completeness | 84.27% |
| `short_bio` completeness | 99.82% |
| `work_count` completeness | 95.30% |

## Cross-Source Conflicts by Field

| Field | Total Conflicts | Majority Resolved | Tied (NULL) |
|---|---:|---:|---:|
| `birth_date` | 26 | 15 | 11 |
| `birth_year` | 29 | 23 | 6 |
| `death_date` | 20 | 9 | 11 |
| `death_year` | 10 | 5 | 5 |
| `nationality` | 83 | 0 | 83 |

### Sample Conflicts

| Author | Field | Outcome | Winning Value | Values by Source |
|---|---|---|---|---|
| A. B. Yehoshua | `birth_date` | `majority_resolved` | 1936-12-09 | `{"openlibrary": "1936-12-19", "wikidata": "1936-12-09", "wikipedia": "1936-12-09"}` |
| Aeschylus | `nationality` | `conflict_tie` | — | `{"wikidata": "Classical Athens", "wikipedia": "Greece"}` |
| Alfonsina Storni | `birth_date` | `conflict_tie` | — | `{"wikidata": "1892-05-29", "wikipedia": "1892-05-22"}` |
| Andrei Platonov | `birth_date` | `conflict_tie` | — | `{"wikidata": "1899-08-16", "wikipedia": "1899-08-28"}` |
| B. Traven | `birth_year` | `conflict_tie` | — | `{"openlibrary": 1890, "wikidata": 1882}` |
| B. Traven | `death_date` | `conflict_tie` | — | `{"openlibrary": "1969-03-27", "wikidata": "1969-03-26"}` |
| Bohumil Hrabal | `nationality` | `conflict_tie` | — | `{"wikidata": "Czechoslovakia", "wikipedia": "Czech Republic"}` |
| Bram Stoker | `nationality` | `conflict_tie` | — | `{"wikidata": "United Kingdom of Great Britain and Ireland", "wikipedia": "Ireland"}` |
| Bruno Schulz | `nationality` | `conflict_tie` | — | `{"wikidata": "Austria–Hungary", "wikipedia": "Poland"}` |
| Carmen Martín Gaite | `death_date` | `majority_resolved` | 2000-07-23 | `{"openlibrary": "2000-07-23", "wikidata": "2000-07-22", "wikipedia": "2000-07-23"}` |
| Che Guevara | `birth_date` | `majority_resolved` | 1928-06-14 | `{"openlibrary": "1928-06-14", "wikidata": "1928-06-14", "wikipedia": "1928-05-14"}` |
| Che Guevara | `nationality` | `conflict_tie` | — | `{"wikidata": "Cuba", "wikipedia": "Argentina"}` |
| Chinua Achebe | `nationality` | `conflict_tie` | — | `{"wikidata": "Colonial Nigeria", "wikipedia": "Nigeria"}` |
| Clarice Lispector | `nationality` | `conflict_tie` | — | `{"wikidata": "Ukrainian Soviet Socialist Republic", "wikipedia": "Ukraine"}` |
| Confucius | `nationality` | `conflict_tie` | — | `{"wikidata": "Lu", "wikipedia": "China"}` |

## Non-Matched Mentions Breakdown (Ambiguous / Unresolved / Non-Person)

| Resolution Status | Count | Sample Raw Names |
|---|---:|---|
| `ambiguous` | 8 | `Shelley`, `John Williams`, `Mary Wollstonecraft Godwin`, `Machado`, `Rosalía`, `Goytisolo`, `Guillén`, `Brontë` |
| `unresolved` | 4 | `Jorge Luis Borges y Adolfo Bioy Casares`, `Lucía Benavente Ortuño`, `Cide Hamete Benengeli`, `Tomás Ibarrola Sáenz` |
| `non_person` | 6 | `Anónimo`, `Desconocido`, `<blank>`, `VV.AA.`, `Anonymous`, `Various Authors` |
