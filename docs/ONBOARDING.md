# Onboarding: Hamelyn Data Test

## 1. What the prompt asks

From `docs/Prueba_Tecnica_Data.pdf`:

- **Objective:** build an enriched database of book authors using public information available on the internet, starting from a seed file of author names. Decide how to get the extra information, normalize it, store it, and leave a reproducible process.
- **What they evaluate:** not a perfect or exhaustive database, but how you scope an open problem, which decisions you make, and how you defend the quality of the generated data.
- **Input:** `authors_seed.csv`, a single column `author_name`.
- **Deliverable:** a repository with
  1. the code needed to generate the database
  2. the resulting database or export
  3. instructions to run the project
  4. a short explanation of technical decisions
  5. a record of AI usage, if applicable
- **AI usage:** AI tools are allowed. If used, add an `ai-usage/` folder with relevant conversations, prompts or summaries, showing how AI was used, what was validated, and which decisions were yours. Do not include keys, tokens or sensitive information.
- **Time:** about 2 to 3 hours.
- **Deadline (from the email):** before Monday, Dec 21, 2026.
- **Not specified:** stack, database technology, target schema, language. Those are part of the scoping.

## 2. Technical defense interview topics

If the test passes, a later interview reviews the solution around:

- **Scaling:** how the approach behaves with 100k or millions of authors, rate limits, parallelism, caching, incremental runs.
- **Periodic updates:** how to refresh data, detect changes, keep history, schedule runs.
- **Data quality:** how matches are validated, confidence scores, metrics, what happens with low-confidence matches.
- **Contradictory sources:** how conflicts between sources are resolved (priority rules, provenance, flagging).
- **Ambiguous author cases:** homonyms, pen names, collective authors, translators, single-name authors.

Prepare an answer for each of these, tied to the actual implementation.

## 3. Seed file inspection (`data/raw/authors_seed.csv`)

- UTF-8 (no BOM), LF line endings, comma-separated, quoted only where the value contains a comma.
- 650 data rows, 1 of them blank (line 241), so 649 non-blank names.
- 122 rows contain non-ASCII characters (Spanish, Catalan, Portuguese, Nordic, Eastern European, Vietnamese, Turkish letters), plus Cyrillic on line 153: `Фёдор Достоевский`.

Line numbers below are file line numbers, so line 2 is the first author.

### Duplicates and near-duplicates

| Case | Lines and values |
|---|---|
| Exact duplicate | 4 and 308 `Jorge Luis Borges`; 226 and 404 `James Baldwin` |
| Whitespace padding | 3 `Isabel Allende`; 12 `  Isabel Allende ` |
| Missing accents | 2 `Gabriel García Márquez`; 511 `Gabriel Garcia Marquez` |
| Wrong accent | 232 `Jorge Luís Borges` |
| Macron present / absent | 125 `Natsume Sōseki`; 436 `Natsume Soseki`; 197 `Kenzaburo Oe`; 441 `Kenzaburō Ōe` |
| Accent present / absent | 116 `Ernesto Sabato`; 272 `Ernesto Sábato` |
| Non-breaking space | 17 `Carmen Laforet`; 552 `Carmen\xa0Laforet` |
| Combining accent | 19 `Arturo Pérez-Reverte`; 364 `Arturo Pérez-Reverte` (e + U+0301) |
| Inverted, uppercase | 583 `GARCÍA MÁRQUEZ, GABRIEL` |

### Format variants

- **"Surname, Name" library style:** `Goethe, Johann Wolfgang von` (72), `Cervantes Saavedra, Miguel de` (178), `Tolkien, J. R. R.` (256), `Dumas, Alexandre, 1802-1870` (377, includes life dates), `GARCÍA MÁRQUEZ, GABRIEL` (583), `Rowling, J.K.` (647).
- **Initials written differently:** `J.R.R. Tolkien` (187), `J. R. R. Tolkien` (139), `Tolkien, J. R. R.` (256).
- **Apostrophes:** `Flannery O'Connor` (229), `Ngũgĩ wa Thiong'o` (273).
- **Lowercase styling:** `bell hooks` (584).

### Ambiguous authors

- **Pen names and real names:** `Agatha Mary Clarissa Miller` (10, Agatha Christie), `Lucila Godoy Alcayaga` (13, Gabriela Mistral, also listed as `Gabriela Mistral` on 27), `Gabo` (212), `Jean-Baptiste Poquelin` (123, Molière), `François-Marie Arouet` (592, Voltaire), `Fígaro` (343), `Azorín` (89), `Clarín` (9). Also `Mark Twain` (144) and `Samuel Clemens` (145), `George Orwell` (128), `Lewis Carroll` (141).
- **House or collective pen names:** `J. D. Robb` (71), `Franklin W. Dixon` (527), `H. Bustos Domecq` (530).
- **Unknown or collective authors:** `Anónimo` (150), `Desconocido` (179), `VV.AA.` (470), `Anonymous` (650), `Various Authors` (651).
- **Role annotation:** `Julio Cortázar (traductor)` (638).
- **Single-token or ambiguous names:** `Shelley` (172), `Machado` (431), `Rosalía` (480), `Brontë` (579), `Guillén` (548), `Goytisolo` (516), `Homer` (392) / `Homero` (447), `Virgil` (398) / `Virgilio` (430), `Petrarca` (100) / `Petrarch` (373), `Confucio` (254) / `Confucius` (609).

Implications: normalize Unicode (NFC), trim and collapse whitespace including non-breaking spaces, handle inverted names, and keep the original raw value next to the normalized one so every output row can be traced back to the seed. Decide explicitly how to treat pen names, unknowns, and ambiguous single names, and record unresolved cases instead of forcing a match.

## 4. Suggested public data sources

| Source | Use | Notes |
|---|---|---|
| [Open Library](https://openlibrary.org/developers/api) | Author search, works, bio, dates | Free JSON API, no key |
| [Wikidata](https://www.wikidata.org/wiki/Wikidata:Data_access) | Structured facts, aliases, pen names, external IDs (VIAF, ISNI, Open Library) | SPARQL endpoint and `wbsearchentities` API |
| [VIAF](https://viaf.org/) | Authority records linking name variants across libraries | Good for inverted names and translations |
| [ISNI](https://isni.org/) | International identifier for persons | Helps confirm identity |
| [Wikipedia](https://www.mediawiki.org/wiki/API:Main_page) | Bios, summaries, cross-language names | Via the MediaWiki API |

Respect each source's rate limits and terms, send a descriptive User-Agent, and cache responses so runs are reproducible.

## 5. Suggested plan (2 to 3 hours)

1. Profile and clean the seed (normalization, dedup) and keep a mapping from raw to normalized.
2. Pick sources and a matching strategy, with a confidence rule.
3. Define the schema (authors, aliases, source records, match status).
4. Build the pipeline so it is re-runnable, with caching.
5. Export the result and produce a short data quality summary (matched, ambiguous, unresolved, duplicates merged).
6. Write the decisions and AI usage notes, and check the deliverables list in the README.
