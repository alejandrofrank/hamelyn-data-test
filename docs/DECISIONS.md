# Technical Decisions

Short, concrete summary of the scoping, data modeling, entity-resolution, and data-quality decisions implemented in this repository — paired with the interactive architecture diagrams in [docs/diagrams/architecture_blueprint.html](diagrams/architecture_blueprint.html) and [docs/diagrams/dwh_model_blueprint.html](diagrams/dwh_model_blueprint.html).

---

## 1. Scope
- **In scope:** Reproducible Dockerized PostgreSQL pipeline ingesting all 650 rows of `data/raw/authors_seed.csv`, deterministic text normalization & hint extraction, incremental entity resolution (avoiding duplicate canonical entities when aliases/pen names arrive), 3-source public enrichment with full provenance, 2-vs-1 majority-vote reconciliation, optional toggleable Redis coordination seam, automated unit + live PostgreSQL DQ tests, and inspectable database/Parquet/CSV deliverables.
- **Out of scope:** Book/edition-level catalogs, distributed queue infrastructure (Kafka/Redpanda), live paid LLM API calls (modeled as a clean schema plug-in rather than called live), and manual curation of historical country taxonomies.
- **Target author fields:**
  - **Fixed structured columns** for SQL analytics: `canonical_name`, `aliases[]`, `birth_year`, `death_year`, `birth_date`, `death_date`, `nationality`, `primary_language`, `short_bio`, `work_count`, `external_ids` (`wikidata`, `openlibrary`, `viaf`, `isni`, `wikipedia_en`/`es`).
  - **Flexible unstructured box (`extra_data` / `extra_data_by_source` JSONB):** source-specific and sparse attributes (`top_work`, `top_subjects`, `occupations`, `awards`, `categories`, `thumbnail_url`, `nationalities`) without schema migrations.

---

## 2. Seed Cleaning and Normalization
- **Unicode & whitespace (`src/normalize.py`):** NFC normalization, non-breaking space (`\u00a0`) and zero-width cleanup, combining-diacritic folding for lookup keys (collapsing `Arturo Pérez-Reverte` and `Arturo Pe\u0301rez-Reverte`, macrons `Natsume Sōseki` / `Kenzaburō Ōe`, wrong accents `Jorge Luís Borges`), special Latin character folding (`ł`, `đ`, `ø`, `ß`, `ı`), and Cyrillic script preservation (`Фёдор Достоевский`, folding `ё` → `е`).
- **Inverted names, initials, and extracted hints:**
  - Library-style comma formats (`Goethe, Johann Wolfgang von`, `Cervantes Saavedra, Miguel de`, `Tolkien, J. R. R.`, `Rowling, J.K.`, `GARCÍA MÁRQUEZ, GABRIEL`) are flipped to `"Given Surname"` while preserving generational suffixes (`Jr.`, `III`), European particles (`de`, `von`), and intentional lowercase stylings (`bell hooks`).
  - Compact initials (`J.R.R.`, `J.K.`) normalize to consistent spacing (`j r r`, `j k`).
  - Rather than dropping metadata, inline life dates (`Dumas, Alexandre, 1802-1870` → `birth_year=1802, death_year=1870`) and role tags (`Julio Cortázar (traductor)` → `role="translator"`) are preserved in `ingest_mentions.extracted_hints`.
- **Deduplication rule:** Batch pre-deduplication collapses identical normalized keys before any HTTP call; cross-alias and cross-language duplicates (`Lucila Godoy Alcayaga` ↔ `Gabriela Mistral`, `Gabo` ↔ `Gabriel García Márquez`, `Mark Twain` ↔ `Samuel Clemens`, `Homer` ↔ `Homero`, `Фёдор Достоевский` ↔ `Dostoyevsky`) merge via curated structured `normalized_keys` or shared external authority IDs.
- **Traceability:** Every raw CSV row (all 650, including blanks and non-persons) is persisted verbatim in `ingest_mentions` with `source_row_num`, `raw_name`, `normalized_name`, `extracted_hints`, `resolution_status`, `match_method`, `match_confidence`, and nullable `author_id`.

---

## 3. Sources
- **Sources chosen (3 free public sources — enabling real 2-vs-1 majority voting):**
  1. **Wikidata API (`wbsearchentities` + `wbgetentities`):** Structured multilingual knowledge graph; excels at cross-language labels, pen names (`P742`), nicknames (`P1449`, e.g., `Gabo`), birth names (`P1477`), occupations (`P106`), ISO dates, and cross-authority IDs (`P648` Open Library, `P214` VIAF, `P213` ISNI, Wikipedia sitelinks).
  2. **Open Library API (`/search/authors.json` + `/authors/{olid}.json`):** Independent Internet Archive publishing catalog providing `work_count`, `top_work`, `top_subjects`, bios, dates, and `remote_ids` — true cross-organization triangulation against Wikimedia.
  3. **Wikipedia MediaWiki API (`en.wikipedia.org` with `es.wikipedia.org` fallback):** Clean human-written `short_bio`, structured `Category:YYYY births` / `Category:YYYY deaths` (plus Spanish equivalents) for independent date voting, nationality hints, categories, and thumbnails.
- **Sources discarded:**
  - **VIAF (`viaf.org`):** Live-tested and returned `HTTP 403 Forbidden` on programmatic requests; VIAF IDs are still captured via Wikidata `P214` and Open Library `remote_ids`.
  - **Library of Congress (`id.loc.gov`):** Plain-name search prioritizes organizations/foundations over inverted personal headings (`Mistral, Gabriela, 1889-1957`), making it noisy without prior authority IDs.
  - **Paid LLMs (e.g., `gemini-N.n`):** Excluded from live runs to keep the deliverable free and deterministic, but the schema directly supports them as first-class rows in `author_source_records` (`source_name = 'gemini-2.5-pro'`) so paid calls are stored once and hallucination-checked by `v_author_conflicts`.

---

## 4. Matching and Disambiguation
- **Three-tier incremental waterfall (`src/resolver.py`):**
  1. **Non-person filter (0 API calls):** Blank rows and collective/unknown sentinels (`Anónimo`, `Desconocido`, `VV.AA.`, `Anonymous`, `Various Authors`) → `status = 'non_person'`.
  2. **Local registry fast path (0 API calls):** Checks in-memory alias index → optional Redis hot cache → PostgreSQL GIN index (`authors.normalized_keys`) unless the mention carries explicit life-date disambiguation hints (`1802-1870`).
  3. **Multi-source external scoring + cross-ID linking:** Scores Wikidata candidates on name similarity, literary/author occupation (`P106` / `P648` / collective pseudonym `P31`), life-date hint agreement, and sitelink prominence; falls back to Open Library search when Wikidata misses; cross-links all 3 sources and merges into existing entities via `author_external_ids`.
- **Confidence threshold & ambiguity guardrails:**
  - Minimum match confidence: `0.55`. Below threshold → `unresolved` (never forces a low-confidence match).
  - **Single-token guardrails:** Genuine mononyms/pseudonyms (`Voltaire`, `Molière`, `Homer`, `Clarín`, `Azorín`, `Rumi`, `Dante`) and overwhelmingly dominant literary icons (`Dostoyevsky` 258 sitelinks) match cleanly, while bare ambiguous surnames/given names with competing prominent authors (`Shelley`, `Machado`, `Brontë`, `Goytisolo`, `Guillén`, `Rosalía`) are parked as `ambiguous` with competing candidates saved in `resolution_details`.
  - **Authoritative-ID conflict guard & curated lookup index (caught via live DQ testing):** Early runs over-merged `Tom Wolfe` (`Q216195`) with `Thomas Wolfe` (`Q314256`), `Alexandre Dumas` père (`Q38337`) with fils (`Q169150`), and `Emily Brontë` (`Q80528`) with `Anne Brontë` (`Q80137`) due to noisy Open Library `alternate_names` and crowd-edited aliases leaking into `authors.normalized_keys`. Fixing `storage.py` to refuse merges across conflicting authoritative IDs (`Q38337 != Q169150`) and restricting `normalized_keys` to structured Wikidata identity properties (`labels`, `P742`, `P1449`, `P1477`, `P1559`) eliminated all false merges while keeping full display aliases in `authors.aliases[]`.
  - **Collective/house pen names:** Recognized via Wikidata `P31` (`Q16017119` collective pseudonym, `Q10648343` literary duo) so `Franklin W. Dixon` and `H. Bustos Domecq` resolve cleanly without corrupting individual author records.

---

## 5. Storage and DWH Model
- **Database choice:** **PostgreSQL 16** (Docker Compose) + committed exports (`authors_postgres.dump`, `authors_enriched.parquet`, CSVs, DQ reports). Postgres gives native `TEXT[]` + GIN indexes for incremental alias lookup, `JSONB` for the flexible extra box, strict PKs, and ACID advisory locks — matching an operational entity registry backing ongoing scrapers while exposing analytical exports.
- **No single ground truth — Data Vault–inspired Hub & Append-Only Satellite (`sql/schema.sql`, `sql/views.sql`):**
  - `authors` (**Hub**): identity, `aliases[]`, `normalized_keys[]`, `merged_into_author_id` — deliberately holds **zero factual claims**.
  - `author_external_ids` (**Link + Concurrency Barrier**): `PRIMARY KEY (id_type, id_value)` + `pg_advisory_xact_lock(hashtext(lock_key))` guarantees zero duplicate authors even when two parallel scrapers resolve `"Lucila Godoy"` and `"Gabriela Mistral"` at the same millisecond.
  - `author_source_records` (**Append-Only Satellite**): one immutable row per `(source_name, source_entity_id, payload_hash)` — scales cleanly to 600+ sources and gives free version history on periodic refreshes.
  - `ingest_mentions` (**Audit Fact**): 100% seed/scraper traceability.
  - `authors_enriched` (**Persisted Physical Serving Table**): materialized via 3-source **majority voting (`2/3` wins; true tie → `NULL` + `conflicts JSONB`)** with precision-aware date comparison (`1909-08-08` vs `1909` is precision enrichment, not a conflict). Persisted physically (rather than an ephemeral view) with `enriched_by` and `source_hashes_used[]` so expensive future AI synthesis (`gemini-N.n`) is stored permanently and skipped when upstream hashes are unchanged.
  - `v_author_conflicts` & `v_dq_summary`: live SQL audit views over the physical tables.
- **Optional Redis coordinator (`src/coordinator.py`):** Feature-flagged via `REDIS_ENABLED` (`NoOpCoordinator` default; `RedisCoordinator` under `docker compose --profile redis`) providing hot alias caching and `SET NX` singleflight locking to coalesce burst API/LLM calls, while PostgreSQL remains the strict ACID correctness barrier across aliases.

---

## 6. Data Quality
- **Checks implemented (96 passing tests):**
  - 89 offline unit tests (`test_normalize`, `test_coordinator`, `test_http_client`, `test_sources`, `test_reconcile`, `test_resolver`, `test_export_and_storage`, `test_dashboard`).
  - 7 live PostgreSQL DQ integration tests (`tests/test_dq_integration.py`) verifying 100% seed traceability (650/650), non-person filtering, 20 duplicate/pen-name merge groups, role & life-date hint application, homonym separation (`Tom Wolfe` ≠ `Thomas Wolfe`), all 6 ambiguous single-token surnames, chronological validity (`birth_year <= death_year`), and `has_conflicts` ↔ `v_author_conflicts` parity.
- **Observed results (`seed_run_v1`):**
  - **650** mentions → **632** matched (**553** canonical authors, **79** duplicates/aliases merged), **8** ambiguous (`Shelley`, `Machado`, `Brontë`, `Goytisolo`, `Guillén`, `Rosalía`, `John Williams`, `Mary Wollstonecraft Godwin`), **4** unresolved (`Jorge Luis Borges y Adolfo Bioy Casares` co-author string, `Cide Hamete Benengeli` fictional narrator, `Lucía Benavente Ortuño` & `Tomás Ibarrola Sáenz` unlisted names), **6** non-person/blank.
  - **547 / 553 (98.9%)** enriched by all 3 sources; `short_bio` **99.82%**, `birth_year` **97.47%**, `work_count` **95.30%**, `nationality` **84.27%**.
  - **52** real field conflicts resolved via 2-vs-1 majority (e.g., Julian vs. Gregorian birth dates for Dostoyevsky/Tolstoy, Open Library BCE sign error on Herodotus, catalog typos on Onetti/García Márquez) and **116** genuine ties set `NULL` with full source provenance (e.g., Ferdowsi, Isaac Bashevis Singer, B. Traven, Cervantes burial vs. death date).
- **Known limitations:**
  - **Historical vs. modern polities (`nationality`):** 83 of the 116 ties are historical-vs-modern nationality pairs (e.g., Wikidata `Crown of Castile` vs. Wikipedia `Spain`, `Republic of Florence` vs. `Italy`, `Czechoslovakia` vs. `Czech Republic`). Kept transparent rather than over-normalizing historical states away; easily addressed with a historical-polity crosswalk table if downstream BI wants modern ISO country codes.
  - **Wikimedia correlation:** Wikidata and Wikipedia are independently edited (and visibly diverge on dates like García Márquez `1927` vs `1928` or Lorca `1936-08-19` vs `1936-08-18`), but share an editorial ecosystem; production voting should apply correlation-aware source weights.
  - **Multi-author strings:** `"Jorge Luis Borges y Adolfo Bioy Casares"` is intentionally left `unresolved` rather than guessed to one author; splitting compound credits belongs in a dedicated mention-parser stage.

---

## 7. Reproducibility
- **From scratch:** `docker compose up -d --wait postgres && docker compose run --rm pipeline python -m src.main` reproduces the full database and `data/processed/` exports identically.
- **Caching & offline replay:** `CachedHttpClient` persists SHA-256 keyed JSON responses atomically to `.cache/http/` (including 404 negative caching), and `WikidataClient` persists individual entities per QID (`entities/{qid}.json`) + QID labels (`_qid_labels.json`) so `--offline` replays deterministically in **~3.5 seconds** with `0` HTTP misses and `553/553` unchanged reconciliations skipped via `source_hashes_used`.
- **Snapshot:** `data/processed/authors_postgres.dump` (`pg_dump -Fc`, 6.0 MB) allows instant restore without external API calls.

---

## 8. Trade-Offs and Next Steps (Defense Topics)
- **Scaling (100k–millions of authors / 600+ scrapers):**
  - Replace live per-author API searches with periodic **Wikidata JSON** and **Open Library TSV bulk dumps** loaded into Parquet/DuckDB for 90%+ local offline recall, hitting live APIs only for long-tail misses.
  - Partition ingestion queues (Kafka/Redpanda) by `normalized_key`, turn on `REDIS_ENABLED=true` for hot alias caching + singleflight API coalescing, and rely on PostgreSQL `author_external_ids PK` + `pg_advisory_xact_lock` for cross-alias ACID safety.
  - Keep PostgreSQL as the operational OLTP entity registry and stream the 4 core tables via **CDC (Debezium)** into a Cloud DWH (**BigQuery / Snowflake**) where **dbt** materializes partitioned Gold marts.
- **Periodic updates:** `UNIQUE(source_name, source_entity_id, payload_hash)` already detects upstream changes idempotently. Schedule tiered refresh TTLs (e.g., living authors refreshed monthly for `work_count`/death/new aliases; historical deceased authors refreshed annually) and re-reconcile only entities whose `source_hashes_used` changed.
- **Contradictory sources & paid AI enrichment:** Upgrade unweighted majority voting to **weighted quorum** (down-weighting correlated Wikimedia sources and noisy scrapers). Route only unresolved `conflict_tie` (`NULL`) fields to a 4th authority or a targeted paid LLM call (`source_name = 'gemini-N.n'`) persisted permanently in `author_source_records` — automatically breaking ties while `v_author_conflicts` audits LLM hallucinations.
- **Late-discovered duplicates:** Use `authors.merged_into_author_id` (already built into schema and `storage.py`'s merge-chain resolver) to execute non-destructive background entity merges without breaking historical foreign keys.
