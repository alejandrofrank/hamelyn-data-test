# AI Conversation Transcript (`conversation-01`)

Sanitized record of the full conversation (prompts, architectural pushbacks, design decisions, and iterative verification) used to build this repository.
Internal tool-execution dumps, reasoning traces, and local machine paths are excluded; no keys, tokens, or sensitive data are included.

---

## 1. User (`2026-12-20 17:59:04`)

Hey, check the repo and see what the assignement is. Ask me a few questions and then I will give you a little bit of context on how I think it will be achieved (It needs to be a short development without much into it) and then I need a little bit of input in the output database/dwh and how the architecture could be made.

---

## 2. Assistant (`2026-12-20 17:59:41`)

I reviewed the repo — [Prueba_Tecnica_Data.pdf](../docs/Prueba_Tecnica_Data.pdf), [ONBOARDING.md](../docs/ONBOARDING.md), [DECISIONS.md](../docs/DECISIONS.md), [README.md](../README.md), [ai-usage/README.md](../ai-usage/README.md), and [authors_seed.csv](../data/raw/authors_seed.csv).

### Assignment Snapshot
- **Goal:** Build a reproducible pipeline that enriches 649 non-blank seed author names (+ 1 blank row) from public internet sources into an enriched authors database.
- **What's evaluated:** Scoping an open problem in ~2–3 hours, defending technical decisions, and demonstrating data quality — not building an exhaustive catalog.
- **Seed traps already profiled:** Exact/fuzzy dupes (whitespace, NBSP, accents, combining diacritics, Cyrillic, inverted library format + dates, initials), real-name vs. pen-name pairs, house/collective pen names, unknown/collective labels (`Anónimo`, `VV.AA.`), role tags (`(traductor)`), and single-token ambiguous surnames (`Shelley`, `Machado`, `Brontë`).
- **Defense topics to design around:** Scaling (100k–millions), periodic updates, data quality, contradictory sources, and ambiguous authors.
- **Deliverables:** Code, generated DB/export, run instructions, [DECISIONS.md](../docs/DECISIONS.md), and [ai-usage/](../ai-usage/README.md).

---

### A Few Questions Before You Share Your Plan

1. **Runtime & infra footprint:** Are you aiming for a zero-infra local setup (single CLI command, embedded DB / files) so the reviewer can run and inspect it effortlessly, or are you considering Docker, dbt, Postgres, or a cloud DWH?
2. **Data sources & conflict story:** Which public APIs/sources are you leaning toward (e.g., Wikidata, Open Library, Wikipedia, VIAF)? Do you want **2 sources** so conflict resolution & provenance are actually implemented (great for the defense), or 1 primary source + a lightweight fallback?
3. **Target enrichment depth:** Which author fields feel like the right MVP (e.g., canonical name, birth/death dates, nationality, bio, external IDs, aliases/pen names, work count / notable works), and do you want to stay strictly author-level or also capture works/books?
4. **Entity resolution & ambiguity policy:** For pen-name/real-name pairs (e.g., `Lucila Godoy Alcayaga` & `Gabriela Mistral`, `Mark Twain` & `Samuel Clemens`), would you merge them into one canonical author entity or keep separate records linked together? And are you aligned with explicitly flagging ambiguous/collective/unknown rows instead of forcing matches?
5. **Time & packaging constraint:** How much actual build time do you want to budget before tomorrow's deadline, and do you plan to commit the final DB/export directly under `data/processed/` (plus cached API responses or fast offline replay)?

Share your thoughts and how you envision tackling it, and I'll give you focused input on the output database/DWH design and a lean architecture to match.

---

## 3. User (`2026-12-20 18:14:39`)

I don't think the infra decision is that important at the moment. If it were a thing I was doing in a company, I would just use the cloud providers or infra setup they have and build something that makes sense for them. But I really think the case is just aimed at the entire thing as a whole. 
(source + treatment + storing) and it doesnt need to go that much deeper but of course, in the last paragraph of the case they will want me to discuss in the post-interview different topics on how to bring this to scale, get more info, better infra, etc. 

QA:
1. I don't know if zero infra, I think we can use docker for them to have some sort of reproducable runnable thing and we can have a short db for them in there. 
2. Let's go with at least 2 sources for the conflict resolution, that seems good. I think it's better to have no real ground primary source. In practice maybe we would have 600 different sources and we don't really know which is the truth, it's what they tell us. So I wouldn't also try to get the truth in here, rather I want to keep the data with great lineage so we know what comes from what. Does it make sense?
3. For this first approach we can have a set amount of columns for the enrichment and a extra box for extra information we might get that may be unstructured. 
4. I think entity resolution doesnt really make much sense in this exercise because the data is not that fast. But place it in a scenario that Lucila Godoy is active today and she is speaking in X, Linkedin, new forum, new app, etc and we are scraping all that. If we already have a Lucila Godoy stored and we see a X Lucila Godoy we would like to match it instead of creating a new entity. That is the piece of software that I want to develop here so we don't make mistakes on duplicating authors. Saying that, I think we could treat them as same authors and just highlight different aliases in a column with array in it. 
5. Let's not think of that, I will manage it accordingly myself. Let's just build and keep the architecture of the repo in a place where it makes sense. 
If you need more answers from this, we could go into another round before discussing the actual implementation

---

## 4. Assistant (`2026-12-20 18:14:40`)

Your instincts here are spot-on — especially for a Senior Data Engineer evaluation. Let me validate a couple of key points, give you concrete input on the **database/DWH** and **architecture**, and leave you with **3 quick decisions** to lock in before we build.

---

### 1. Does the "No Ground Truth, Full Lineage" Model Make Sense?

**Yes — 100%.** In fact, it's a much stronger Senior/Staff-level framing than hardcoding "Source A always wins":

- **In real MDM (Master Data Management), truth is contextual and mutable.** If you overwrite or discard conflicting values at ingestion time, you lose auditability and have to re-scrape whenever you add source #3 or change trust rules.
- **The clean pattern:** Separate **source assertions** (immutable facts *as claimed by each source*, with provenance + timestamp) from a **serving projection** (a queryable `authors` table derived deterministically from those assertions, plus an explicit `conflicts` table showing every field disagreement).
- **Defense payoff:** In the interview, you can explain that swapping from 2 sources to 600 sources — or switching from simple precedence to weighted voting / ML confidence — only changes the Silver→Gold projection SQL, never the ingestion layer.

---

### 2. Output Database / DWH Recommendation

Since you want **Docker reproducibility**, **arrays (`aliases`)**, **a flexible JSON box (`extra_metadata`)**, and a clean **DWH story** for the defense, two options clearly beat SQLite here:

| Option | How it works | Pros | Trade-offs |
|---|---|---|---|
| **Option A: DuckDB** *(Recommended)* | Embedded analytical DWH (`data/processed/authors.duckdb`) + single `Dockerfile` to run the pipeline (+ optional Parquet exports) | - Native **medallion schemas** (`raw`, `staging`, `mart`), native `VARCHAR[]` arrays, native `JSON`<br>- Zero server orchestration: a single `.duckdb` file can be committed in `data/processed/` so reviewers can query it immediately *or* re-run via `docker run`<br>- Maps 1-to-1 to BigQuery / Snowflake / Databricks in the defense | Less "operational OLTP service" feel than Postgres (no concurrent multi-writer daemon — though easy to explain as the DWH/analytical store). |
| **Option B: PostgreSQL** | `docker compose up` spins up Postgres + pipeline container, plus exports `.parquet`/`.csv` or `.sql` dump to `data/processed/` | - Native `TEXT[]`, `JSONB`, strict FKs, `pg_trgm`, ACID upserts<br>- Fits your "live entity registry backing ongoing scraping (X, LinkedIn, etc.)" mental model really naturally | Slightly heavier setup (2 containers + healthcheck) and you still want a file export in `data/processed/` for reviewers who don't boot Docker just to inspect results. |

**My take:**
- Pick **DuckDB** if you want the leanest, most DWH-aligned submission where the `.duckdb` file *is* both the warehouse and the inspectable artifact.
- Pick **Postgres (Docker Compose)** if you want to lean hard into the **operational entity-registry** story (where scrapers continuously resolve new mentions against a live transactional store, later synced to a DWH).

---

### 3. Proposed Lean Architecture (`source → treatment → storing`)

Everything stays small (~6–7 clean Python modules + SQL views/tables + Docker), with **disk-cached HTTP responses** so re-runs are fast and deterministic:

```text
authors_seed.csv
      │
      ▼
[1. Ingest & Normalize]
  - Clean Unicode (NFC), whitespace/NBSP, combining accents
  - Flip "Surname, Name", normalize initials ("J.R.R." -> "j r r")
  - Extract metadata hints instead of losing them:
      • life dates: "Dumas, Alexandre, 1802-1870" -> name + hint(1802, 1870)
      • role tags:  "Julio Cortázar (traductor)"  -> name + role="translator"
  - Classify non-person sentinels ("Anónimo", "VV.AA.", "Desconocido", blank)
      │
      ▼
[2. Incremental Entity Resolution Engine]   ◄── core software component
  For each incoming mention:
    Step A (Local Registry Hit - O(1), 0 API calls):
      Match normalized name against existing entities' canonical names & aliases[]
      (e.g., if "Lucila Godoy Alcayaga" was already enriched with alias "Gabriela Mistral",
       an incoming "Gabriela Mistral" resolves locally without creating a duplicate)
    Step B (Multi-Source Enrichment + Cross-ID Linking):
      Query Source 1 (Wikidata) + Source 2 (Open Library) via rate-limited, cached clients
      Link across sources via shared external IDs (Wikidata QID <-> OpenLibrary ID / VIAF / ISNI)
      Check if resolved external ID already exists in DB -> merge & append alias instead of duplicating
    Step C (Ambiguity Guardrail):
      High confidence -> link/create entity
      Competing candidates (e.g., "Brontë", "Shelley", "Machado") -> flag `ambiguous` + store candidates
      No match -> flag `unresolved` (never force a bad match)
      │
      ▼
[3. Layered Storage (3 Schemas in DB)]
  ├── raw (Bronze — immutable)
  │     • raw_seed_rows        (row_num, raw_author_name, ingested_at)
  │     • raw_source_payloads  (source_name, source_entity_id, query_used, payload_json, payload_hash, fetched_at)
  │
  ├── staging (Silver — lineage & resolution audit)
  │     • seed_resolution      (row_num -> author_id, normalized_name, extracted_role, status,
  │                             match_method, confidence, candidate_details_json)
  │     • source_assertions    (author_id, source_name, source_entity_id, source_url,
  │                             canonical_name, aliases[], birth_year, death_year, nationality,
  │                             bio, work_count, external_ids_json, extra_json, fetched_at)
  │
  └── mart (Gold — serving & data quality)
        • dim_authors          (author_id, canonical_name, aliases[], birth_year, death_year,
                                nationality, bio, work_count, wikidata_id, openlibrary_id,
                                viaf_id, isni_id, extra_metadata JSON, field_provenance JSON,
                                source_count, has_conflicts, updated_at)
        • author_conflicts     (author_id, field_name, values_by_source JSON, detected_at)
        • dq_summary           (counts & rates: matched, merged_dupes, ambiguous, unresolved,
                                non_person, conflict_count)
```

Notice how cleanly this handles your **"extra box"**:
- **Fixed structured columns** in `dim_authors` cover the core analytical attributes (`canonical_name`, `aliases[]`, `birth_year`, `death_year`, `nationality`, `bio`, `work_count`, key authority IDs).
- **`extra_metadata` (`JSON`/`JSONB`)** holds heterogeneous, source-specific or sparse enrichment without schema churn (`top_works`, `top_subjects`, `occupations`, `awards`, `wikipedia_url`, `image_url`, etc.).

---

### 3 Quick Questions to Lock In Before Implementation

1. **DuckDB vs. PostgreSQL:** Which one feels like the better fit for how you want to present this — **DuckDB** (embedded DWH file + single Docker container) or **PostgreSQL** (`docker compose` live entity DB + file export)?
2. **Two sources:** Are you happy with **Wikidata + Open Library**? Both are free with no API keys, have strong Spanish/LatAm/international coverage matching `authors_seed.csv`, cross-link via shared IDs (`P648` ↔ `wikidata`), and naturally produce complementary + occasionally conflicting fields.
3. **Gold-layer conflict behavior (`dim_authors`):** Since `source_assertions` + `author_conflicts` already preserve every source's exact value with full lineage, when two sources disagree on a scalar column like `birth_year`, in `dim_authors` would you prefer:
   - **A:** Populate a deterministic best-available value *and* record which source supplied each field in `field_provenance` JSON + set `has_conflicts = true`, or
   - **B:** Leave conflicted scalar fields as `NULL` in `dim_authors` (forcing consumers to inspect `author_conflicts` / `source_assertions`) so Gold never picks a winner?

---

## 5. User (`2026-12-20 18:36:56`)

For the database:
In the case that we have those 600++ scrapers, does it make sense to have a redis layer that handles a batch of them before processing? Because there is a place in which there is a hard limit of the processing seconds of the stream and if two new records come as events in the same queue, one processor could pick one up, the other one two, write into the DB and when they both read, they wont see anything created in the DB and create it at almost the same time. I know this exercise doesnt need to cover this, but I want that to be there in case we need to turn it on or off just because it would create chaos and I dont think it would add that much in case it doesnt

3. Proposed architecture: I want a graph with an actual skill graph made for this, we would need to go over it with technical components before building it. 

QA.
1. PostgreSQL
2. I agree on those two sources, I haven't really taken a deep look into the authors, Idk if there are authors that could be made up or like asian ones that are not covered in those libraries, but let's assume for this version they are covered and the ones that are not, we just say there is no info and thats it. Doesn't need to be perfect.
3. I want to go over the DWH table architecture again. I'm not sold on that one.

---

## 6. Assistant (`2026-12-20 18:39:44`)

I put together an interactive visual blueprint for us to review before writing any code: [architecture_blueprint.html](../docs/diagrams/architecture_blueprint.html).

It has 3 tabs you can click through:
1. **System Architecture Graph** — clickable technical components with a live `REDIS_ENABLED` toggle (`false` vs `true`).
2. **PostgreSQL & DWH Schema** — redesigned ER diagram + column/index inspector.
3. **Redis vs. Postgres Concurrency** — step-by-step walkthrough of the 2 parallel scraper race conditions.

---

### Quick Answer on Your Redis Question

Your race-condition instinct is spot-on — and yes, putting Redis behind a clean feature flag (`REDIS_ENABLED=false` by default, opt-in via `docker compose --profile redis up` with a `NoOpCoordinator` vs `RedisCoordinator` interface) costs almost nothing and gives you a great story in the defense.

The one subtle point worth nailing (illustrated in **Tab 3**):
- **Where Redis shines:** Absorbing burst reads (hot alias cache) and **singleflight locking (`SET lock:{norm_key} NX PX`)** so two workers processing `"Lucila Godoy"` at the same millisecond don't both hammer Wikidata/Open Library.
- **Where Redis alone isn't enough:** If Worker A scrapes `"Lucila Godoy"` and Worker B scrapes `"Gabriela Mistral"` simultaneously, they have **different normalized keys**, so a Redis key lock lets both through. They only collide *after* external enrichment discovers both map to `wikidata:Q80871`.
- **What actually guarantees zero duplicates:** A PostgreSQL ACID barrier — `PRIMARY KEY (id_type, id_value)` on `author_external_ids` + `pg_advisory_xact_lock` — serializes the commit so Worker B cleanly attaches `"Gabriela Mistral"` as an alias onto Worker A's `author_id`.

---

### What Changed in the PostgreSQL / DWH Table Design (Tab 2)

To fix what felt bloated in the first draft — and actually honor *"no ground truth, full lineage"* — I cut it down to **4 lean base tables + 3 derived SQL views** with zero duplicated storage:
- **`authors`** owns **identity only** (`author_id`, `canonical_name`, `aliases[]`, `normalized_keys[]`, `merged_into_author_id`) — no factual columns, so it never invents a single truth.
- **`author_external_ids`** acts as both the cross-source bridge and the concurrency barrier (`PK(id_type, id_value)`).
- **`author_source_records`** is the append-only lineage store (fixed core enrichment columns + your `extra_data JSONB` unstructured box + `raw_payload JSONB` + `payload_hash` for change history across 2 to 600 sources).
- **`ingest_mentions`** logs every raw input row/event with its normalization hints, status (`matched`/`ambiguous`/`unresolved`/`non_person`), confidence, and FK to `authors`.
- **3 SQL Views** (`v_authors_enriched`, `v_author_conflicts`, `v_dq_summary`) compute the analytical DWH layer live over the 4 tables.

---

### Decisions to Confirm Before We Build

1. **Schema critique (Tab 2):** Does this 4-table + 3-view model feel right, or would you change anything? Specifically, in `v_authors_enriched`, when sources disagree on a scalar field (like `birth_year`), do you prefer the column to show `NULL` (with all competing values exposed in `v_author_conflicts` / a `conflicts` JSONB column) so it strictly never guesses?
2. **Core enrichment columns vs. `extra_data` JSONB:** Do the fixed columns in `author_source_records` (`birth_year`, `death_year`, `nationality`, `primary_language`, `short_bio`, `work_count`) + `extra_data` JSONB (`top_works`, `subjects`, `occupations`, `awards`, `wikipedia_url`, raw dates) match the split you had in mind?
3. **Architecture graph & Redis toggle (Tab 1):** Anything you'd add, cut, or simplify in the component flow before we scaffold the repo?

---

## 7. User (`2026-12-20 19:15:09`)

In the ingestion part didn't we forget the API call per author?

---

## 8. Assistant (`2026-12-20 19:16:15`)

Good catch — we didn't drop it from the design, I just made it look buried under Zone 2 with a one-way arrow instead of showing the per-author API extraction loop clearly. I've updated [architecture_blueprint.html](../docs/diagrams/architecture_blueprint.html) (**Tab 1**) to make that request/response flow explicit.

### Why the Per-Author API Call Sits *After* Pre-Clean & Local Registry Check

Instead of firing API calls blindly on raw CSV rows during Step 1, gating them right behind normalization + local lookup gives us three wins:

1. **No wasted API calls on obvious junk/dupes:** Pre-cleaning + batch pre-dedup strips whitespace/NBSP/accents, flips `"Surname, Name"`, filters non-persons (`Anónimo`, `VV.AA.`, blank row), and collapses ~650 raw rows into ~600 unique clean lookup keys before making a single HTTP request.
2. **Much cleaner search queries:** Calling Wikidata/Open Library with `"Alexandre Dumas"` (plus extracted date hint `1802–1870`) and `"Julio Cortázar"` (plus extracted `role=translator`) gets far better recall than sending raw `"Dumas, Alexandre, 1802-1870"` or `"Julio Cortázar (traductor)"`.
3. **Incremental hit short-circuit:** If `Lucila Godoy Alcayaga` was already resolved and indexed with alias `"Gabriela Mistral"`, when `"Gabriela Mistral"` comes in next, it hits the local registry (`authors.normalized_keys` / optional Redis) and **skips the external API calls completely** — which is the exact behavior you want when 600 scrapers hit the pipeline later.

### Exact API Calls Per Unresolved Author (On a Registry Miss)

- **Wikidata:** `wbsearchentities` (candidate search) → `wbgetentities` (structured claims, multilingual aliases/pseudonyms, `P648` Open Library ID, `P214` VIAF, `P213` ISNI).
- **Open Library:** `/search/authors.json` → `/authors/{olid}.json` (or direct `/authors/{P648}.json` lookup if Wikidata already gives us the Open Library ID, then cross-check!).
- Both sit behind a **rate-limited HTTP client + disk cache** (`.cache/`), so the full cold run finishes politely in ~1–2 minutes and any re-run replays offline in seconds.

How does the updated **Tab 1** flow + the **Tab 2** 4-table / 3-view PostgreSQL schema look to you now? Anything you want to tweak before we start building?

---

## 9. User (`2026-12-20 19:21:01`)

Explain me the DWH model you chose

---

## 10. Assistant (`2026-12-20 19:21:01`)

### The Pattern: Data Vault–Inspired Hub & Satellite (Exposed as Analytical Views)

Instead of a classic flat `dim_authors` table (which forces you to overwrite values and invent a "single ground truth"), this model borrows the core idea of **Data Vault 2.0 / MDM Entity-Assertion modeling**, kept down to **4 tables + 3 SQL views**:

| Role | Table / View | DWH Equivalent | What It Owns |
|---|---|---|---|
| **Identity** | `authors` | **Hub** | *Only* who the author is (`author_id`, `canonical_name`, `aliases[]`, `normalized_keys[]`, `merged_into_author_id`). **Zero factual claims.** |
| **Crosswalk & Lock** | `author_external_ids` | **Link / Same-As** | Maps external IDs (`wikidata`, `openlibrary`, `viaf`, `isni`) → `author_id`. Its `PK(id_type, id_value)` prevents parallel workers from creating duplicates. |
| **Source Lineage** | `author_source_records` | **Append-Only Satellite** | One immutable row per `(author, source, payload_hash)`. Holds that source's fixed columns + flexible `extra_data JSONB` box + `raw_payload JSONB` + `fetched_at`. |
| **Input Audit** | `ingest_mentions` | **Event / Staging Log** | Every raw row from `authors_seed.csv` (or future scrapers), extracted hints (`role`, dates), status (`matched`/`ambiguous`/`unresolved`/`non_person`), confidence, and FK to `authors`. |
| **Serving / Mart** | `v_authors_enriched`, `v_author_conflicts`, `v_dq_summary` | **Presentation / Gold Layer** | Read-time SQL views giving analysts a clean 1-row-per-author DWH view, live conflict report, and DQ KPIs — with **zero duplicated storage**. |

---

### Why This Beats a Flat Star Schema Here

1. **Truly no forced "ground truth":** Facts live exclusively inside `author_source_records`, tagged with `(source_name, source_entity_id, fetched_at)`. You never overwrite Wikidata with Open Library or vice versa.
2. **Scales from 2 sources to 600 with zero schema changes:** Adding an X scraper or LinkedIn scraper just appends rows to `author_source_records` with a new `source_name`.
3. **Periodic updates & history come for free:** Because of `UNIQUE (source_name, source_entity_id, payload_hash)`, re-running next month inserts a new version row *only* if a source's data actually changed — preserving full temporal history without messy SCD Type 2 triggers.
4. **Structured + Unstructured ("extra box") cleanly separated:** Core queryable fields (`birth_year`, `death_year`, `nationality`, `primary_language`, `short_bio`, `work_count`) are typed SQL columns; sparse/heterogeneous source fields (`top_works`, `subjects`, `occupations`, `awards`, `wikipedia_url`) go into GIN-indexed `extra_data JSONB`.
5. **Re-computable conflict rules:** If downstream consumers change how they want conflicts resolved (strict consensus vs. majority vote vs. source weights), you change a SQL view — zero re-scraping, zero data loss.

---

### Concrete Example: `Lucila Godoy Alcayaga` (row 13) + `Gabriela Mistral` (row 27)

- **`ingest_mentions`** (2 rows — 100% traceability):
  - Row 13 (`"Lucila Godoy Alcayaga"`) → `status='matched'`, `match_method='multi_source_confirmed'`, `author_id = u1`
  - Row 27 (`"Gabriela Mistral"`) → `status='matched'`, `match_method='local_alias_hit'` *(0 API calls)*, `author_id = u1`
- **`authors`** (1 row — zero duplicates):
  - `author_id = u1`, `canonical_name = 'Gabriela Mistral'`, `aliases = ['Gabriela Mistral', 'Lucila Godoy Alcayaga', ...]`
- **`author_external_ids`** (crosswalk rows → `u1`):
  - `('wikidata', 'Q80871') → u1`, `('openlibrary', 'OL284290A') → u1`, `('viaf', '...') → u1`
- **`author_source_records`** (2 lineage rows for `u1`):
  - `source='wikidata'`: `birth_year=1889`, `death_year=1957`, `nationality='Chile'`, `extra_data={"awards": ["Nobel Prize in Literature"], ...}`
  - `source='openlibrary'`: `birth_year=1889`, `death_year=1957`, `work_count=142`, `extra_data={"top_work": "Desolación", "subjects": [...]}`
- **`v_authors_enriched` + `v_author_conflicts`**:
  - Since both agree on `1889`, `v_authors_enriched` surfaces `birth_year = 1889`, `work_count = 142` (provenance: `openlibrary`), and `has_conflicts = false`.
  - If Open Library instead claimed `1890`, `v_authors_enriched` flags `has_conflicts = true`, and `v_author_conflicts` automatically outputs `field='birth_year'`, `values_by_source='{"wikidata": 1889, "openlibrary": 1890}'`.

---

### How This Scales in the Defense Interview

- **In this test:** PostgreSQL cleanly serves both the operational entity registry (the 4 base tables) and the analytical mart (the 3 SQL views + Parquet/CSV exports).
- **At production scale:** PostgreSQL stays the transactional entity registry backing the 600 scrapers; CDC (Debezium/Fivetran) streams the 4 append-only tables into a cloud DWH (BigQuery/Snowflake), where dbt materializes `v_authors_enriched` and `v_author_conflicts` into partitioned Gold marts.

---

Does this model click with what you're looking for — and one tiny detail before we build: in `v_authors_enriched`, when two sources disagree on a scalar field (like `birth_year`), should that column display **`NULL`** (strict no-guess, forcing consumers to check `v_author_conflicts` / `conflicts` JSON) or stay populated with a consensus rule?

---

## 11. User (`2026-12-20 19:24:30`)

Give me one graph also for the DWH. Both of these htmls need to be stored for us to consult

---

## 12. Assistant (`2026-12-20 19:26:31`)

I created the dedicated interactive DWH graph and stored **both** HTML blueprints in the repo (with standalone light/dark browser styling so you can open them directly anytime, outside this chat too):

- **System Architecture & Concurrency:**
  - Artifact: [architecture_blueprint.html](../docs/diagrams/architecture_blueprint.html)
  - Stored in repo: [docs/diagrams/architecture_blueprint.html](../docs/diagrams/architecture_blueprint.html)
- **DWH Model, Lineage & Conflict Trace:**
  - Artifact: [dwh_model_blueprint.html](../docs/diagrams/dwh_model_blueprint.html)
  - Stored in repo: [docs/diagrams/dwh_model_blueprint.html](../docs/diagrams/dwh_model_blueprint.html)

Take a quick look at **Tab 1** (*Today vs. Scale toggle*) and **Tab 2** (*Live Row & Conflict Trace*) in `dwh_model_blueprint.html`. Two quick things to confirm before we start coding:

1. **Conflict display in `v_authors_enriched`:** Do you prefer **Strict `NULL` on conflict** (never guessing in the scalar column; consumers check `v_author_conflicts`) or **Prefer rule + flag**?
2. **Green light on components & schema:** Any edits you want in either blueprint before I scaffold Docker, PostgreSQL schema/views, and the Python pipeline?

---

## 13. User (`2026-12-20 19:41:41`)

v_authors_enriched I agree that for the old tech world this was to be a view, but in the future, where we use AI model calls to enrich data, we should keep it as a view rather, storing it in a table. 

What happens if I call a model like gemini to enrich a single value like "Shakespear" and ask it to fill 10 columns. It will most likely fill it right and then of course we can highlight that the source is "gemini N.n"
So, if that enriching cost money, why wouldnt we store it properly?

---

## 14. Assistant (`2026-12-20 19:41:41`)

100% agree — if an enrichment call costs money (like calling `gemini-N.n` on `"Shakespear"` to fill 10 columns), you **never** leave it ephemeral or recompute it on read. You persist it once and track its lineage forever.

In our model, that actually works in **two clean places**:

### 1. LLM as an Enrichment Source → Persisted in `author_source_records`
When you call Gemini to fill missing fields (or handle an obscure author that Wikidata/Open Library missed), Gemini is simply **another source** persisted permanently in `author_source_records`:
- `source_name = 'gemini-2.5-pro'` (exact model version in lineage!)
- The 10 filled columns land in the structured columns + `extra_data JSONB` (along with `prompt_version`, `tokens`, `cost_usd`)
- `raw_payload JSONB` stores the raw LLM output + `payload_hash` prevents paying twice
- **Bonus for your defense:** Because Gemini sits in `author_source_records` right alongside Wikidata and Open Library, if Gemini ever hallucinates a birth year or nationality that disagrees with Wikidata, **`v_author_conflicts` catches the hallucination automatically.**

### 2. Serving Layer → Make `authors_enriched` a Physical Table (Not Just a View)
You also have a great point on the serving layer itself:
- Today, `authors_enriched` is populated deterministically from `authors` + `author_source_records`.
- Tomorrow, if an AI model also does **cross-source synthesis / conflict adjudication** (e.g., reading 10 conflicting scraper records and writing a clean golden bio/summary), that synthesized row costs money too.
- Making **`authors_enriched` a physical persisted table** (instead of a live view) solves both:
  - Fast direct reads for BI/apps/reviewers (shows right up in `\dt`!)
  - Stores `source_hashes_used` + `enriched_by` (`'sql_consensus'` today, `'gemini-N.n'` tomorrow) so you **only re-trigger a paid LLM call when an upstream source record's `payload_hash` actually changes**
  - Keep `v_author_conflicts` and `v_dq_summary` as lightweight SQL views over the physical tables since they're pure cheap audit queries

---

### Quick Confirmation to Start Building

If that clicks:
1. I'll update both saved HTML blueprints (`docs/diagrams/`) to reflect **`authors_enriched` as a physical serving table** + **`gemini-N.n` as a first-class source / synthesis plug-in**.
2. In `authors_enriched`, when Wikidata and Open Library disagree on a scalar column (`birth_year`, `death_year`, `nationality`), should we store **`NULL`** in the scalar column (strict no-guess, with exact per-source values in `conflicts JSONB` + `v_author_conflicts`), or populate a fallback value?
3. Ready for me to scaffold and build the Docker + PostgreSQL + Python pipeline right after?

---

## 15. User (`2026-12-20 19:45:28`)

1. Great, sounds good.
2. This is a great question, and I don't really know how to answer it now. How would you store it? If the answer comes for a birthday as 08-08-1909 or 07-07-1910 for the same author? 
3. Let's answer the questions first

---

## 16. Assistant (`2026-12-20 19:45:28`)

This is honestly one of the best real-world data engineering questions in the whole assignment — and your `08-08-1909` vs `07-07-1910` example hits the exact tension between **usability** (analysts want a typed `birth_year` column they can filter/sort on) and **honesty** (we don't want to silently guess a truth we don't have).

Here is how I'd store it — and why it works cleanly both today (2 sources) and at scale (600 scrapers + LLMs):

---

### Recommended Rule: **"Majority Wins; True Tie → `NULL` + `conflicts` JSONB"**

First, remember **`author_source_records` already keeps both raw assertions permanently** (row 1: Wikidata `1909-08-08`, row 2: Open Library `1910-07-07`), so nothing is ever lost.

Then, when materializing the serving table **`authors_enriched`**, apply one simple, scale-proof rule per scalar column:

| Case | Example | Stored in `authors_enriched.birth_year` | Stored in `conflicts` JSONB & `v_author_conflicts` |
|---|---|---|---|
| **Single source** | Wikidata=`1909`, Open Library=`NULL` | `1909` *(provenance: `["wikidata"]`)* | *(none)* |
| **Sources agree** | Wikidata=`1909`, Open Library=`1909` | `1909` *(provenance: `["wikidata", "openlibrary"]`)* | *(none)* |
| **True tie (1 vs 1)** | Wikidata=`1909-08-08`, Open Library=`1910-07-07` | **`NULL`** *(strict — never presents a coin-flip as fact)* | `{"birth_year": {"wikidata": 1909, "openlibrary": 1910}, "birth_date": {"wikidata": "1909-08-08", "openlibrary": "1910-07-07"}}` |
| **Quorum (at 600-source scale)** | 599 sources=`1909-08-08`, 1 noisy scraper=`1910-07-07` | **`1909`** *(majority wins — 1 bad scraper doesn't break analytics)* | Still logged as a minority dissent / anomaly in `v_author_conflicts` |

### Why This Specific Rule Is So Good

1. **Zero coin-flipping today:** With 2 sources, a `1909` vs `1910` disagreement is a genuine 1-vs-1 tie. Putting `NULL` in `birth_year` guarantees an analyst running `WHERE birth_year >= 1910` never quietly gets poisoned by a 50/50 guess, while `has_conflicts = true` + `conflicts JSONB` makes both dates immediately readable.
2. **Naturally unlocks your AI / tie-breaker story:** If you later want to resolve those `NULL` ties, you simply add a 3rd source (VIAF, Wikipedia, a paid `gemini-N.n` check, or a `manual_override` row) into `author_source_records`. That turns a 1-vs-1 tie into a **2-vs-1 majority**, automatically populating `authors_enriched` on the next refresh with zero schema changes.
3. **Keeps SQL ergonomics intact:** Instead of turning `birth_year` into a messy JSON map (which breaks `BETWEEN`, `ORDER BY`, indexes, and BI charts), you get **typed scalar columns** for the ~95% agreed/single-source rows *and* structured **`conflicts` + `field_provenance` JSONB** for full transparency.

---

### One Extra Real-World Date Catch (Precision ≠ Conflict)

In practice, Wikidata often returns **`1909-08-08`** while Open Library returns just **`1909`** (or `"August 1909"`).
- Those do **not** contradict each other — one is just more granular.
- So we should compare dates at **overlapping granularity**:
  - `1909-08-08` vs `1909` → **No conflict** (`birth_year = 1909`, keep the more precise `birth_date = '1909-08-08'` tagged to Wikidata).
  - `1909-08-08` vs `1910-07-07` (or `1909-08-08` vs `1909-09-12`) → **Real conflict** → `NULL` on tie + logged in `conflicts` / `v_author_conflicts`.

---

Does that **"Majority Wins, True Tie → `NULL` + `conflicts` JSONB + precision-aware date check"** approach feel solid to you? If so, I'll update both HTML blueprints (`docs/diagrams/`) to lock in the physical `authors_enriched` table + Gemini source plug-in + conflict rule, and we can jump straight into building the repo.

---

## 17. User (`2026-12-20 19:47:52`)

Then let's gather from 3 sources, so majority can actually be implemented

---

## 18. Assistant (`2026-12-20 19:52:00`)

Smart call — having **3 sources** makes 2-vs-1 majority voting real instead of theoretical.

I live-tested the candidate public endpoints to pick the cleanest 3rd source:
- **Wikidata API** — `200 OK` (labels, multilingual aliases, pen names, ISO dates, nationality, `P648`/`VIAF`/`ISNI`, Wikipedia sitelinks)
- **Open Library API** — `200 OK` (independent Internet Archive catalog: `work_count`, `top_work`, `subjects`, alternate names, dates, `remote_ids`)
- **Wikipedia MediaWiki API (EN + ES fallback)** — `200 OK` (clean 2-sentence `short_bio`, description, thumbnail, and structured `Category:YYYY births` / `Category:YYYY deaths` + Spanish equivalents — batchable up to 50 pages per call)
- **VIAF** — returned **`403 Forbidden`** on programmatic requests *(good empirical finding to log under discarded sources in `DECISIONS.md`)*
- *(Defense nuance to keep in mind: Wikidata and Wikipedia are both Wikimedia projects, so in production you'd weight correlated sources lower than independent library authorities — while today they still diverge often enough in practice to exercise majority voting and conflict tracking alongside independent Open Library.)*

Both blueprints are updated to **v2** (3 sources, persisted physical `authors_enriched` table with `source_hashes_used` / `enriched_by`, `gemini-N.n` plug-in seam, and the 3-source majority simulator in Tab 2):
- **System Architecture:** [architecture_blueprint.html](../docs/diagrams/architecture_blueprint.html) · stored in [docs/diagrams/architecture_blueprint.html](../docs/diagrams/architecture_blueprint.html)
- **DWH Model & Majority Simulator:** [dwh_model_blueprint.html](../docs/diagrams/dwh_model_blueprint.html) · stored in [docs/diagrams/dwh_model_blueprint.html](../docs/diagrams/dwh_model_blueprint.html)

Are we good to start building the repo (Docker + PostgreSQL + optional Redis profile + Python pipeline + tests + exports)?

---

## 19. User (`2026-12-20 20:01:10`)

Start building. If you use multi agents, make use of git worktree to build the features in parallel. If not, I would still want different feature branches per feature or tech advancement and then merge them by yourself but it's for me to keep in record throught github

---

## 20. Assistant (`2026-12-20 20:02:13`)

Committed the architecture and DWH blueprints on `docs/architecture-blueprints` and merged to `main`. Next, I'm spinning up two parallel `git worktree` agents to build the Docker/PostgreSQL schema (`feat/postgres-schema-docker`) and the normalization, coordinator, and cached HTTP core (`feat/normalization-and-coordinator`) simultaneously.

---

## 21. Assistant (`2026-12-20 20:03:24`)

Two parallel `git worktree` agents are now building:
- `feat/postgres-schema-docker` (`..\hamelyn-wt-infra`): `Dockerfile`, `docker-compose.yml` (with optional `--profile redis`), PostgreSQL DDL/views, and `src/config.py`.
- `feat/normalization-and-coordinator` (`..\hamelyn-wt-core`): `src/models.py`, `src/normalize.py`, `src/coordinator.py` (`NoOpCoordinator` / `RedisCoordinator`), `src/http_client.py`, and unit tests.

I'll merge both into `main` once they finish, then launch Wave 2 in parallel worktrees.

---

## 22. Assistant (`2026-12-20 20:06:55`)

Merged `feat/postgres-schema-docker` into `main` (Docker Compose with optional `--profile redis`, PostgreSQL DDL/views, and `src/config.py`). Waiting on the parallel worktree agent to finish `feat/normalization-and-coordinator`.

---

## 23. Assistant (`2026-12-20 20:07:01`)

Standing by for the `feat/normalization-and-coordinator` worktree agent to finish so we can merge it and launch Wave 2 in parallel.

---

## 24. Assistant (`2026-12-20 20:09:25`)

Merged `feat/normalization-and-coordinator` into `main` (34/34 unit tests passed across all 650 seed quirks). Launching Wave 2 in two parallel `git worktree` branches:
- `feat/enrichment-sources` (`..\hamelyn-wt-sources`): Wikidata, Open Library, and Wikipedia (EN + ES) source clients + tests.
- `feat/storage-and-reconciliation` (`..\hamelyn-wt-storage`): PostgreSQL ACID repository (`pg_advisory_xact_lock` + `author_external_ids` barrier), 3-source majority-voting engine, Parquet/CSV/DQ exporters + tests.

---

## 25. Assistant (`2026-12-20 20:10:16`)

Wave 2 parallel `git worktree` agents are building `feat/enrichment-sources` and `feat/storage-and-reconciliation` now. I'll merge both into `main` as soon as they finish, then wire up the entity resolution engine and CLI pipeline.

---

## 26. Assistant (`2026-12-20 20:18:49`)

Merged `feat/storage-and-reconciliation` into `main` (66/66 tests passing). Waiting on the `feat/enrichment-sources` worktree agent to finish the Wikidata, Open Library, and Wikipedia clients.

---

## 27. Assistant (`2026-12-20 20:23:27`)

Merged `feat/entity-resolution-pipeline` into `main` (86/86 unit tests passing). Next, I'm creating `feat/tests-and-pipeline-run`, starting Docker Desktop for PostgreSQL, adding the live data-quality integration test suite, and running the full 650-row enrichment pipeline.

---

## 28. Assistant (`2026-12-20 20:24:38`)

Checking Docker Desktop status and local Python packages now — standing by for the check to complete.

---

## 29. Assistant (`2026-12-20 20:25:34`)

Docker Desktop started (`29.1.3`) — waiting for the 19-author edge-case smoke test to finish and then I'll spin up PostgreSQL and run the full pipeline.

---

## 30. Assistant (`2026-12-20 20:26:58`)

The 19-author live edge-case smoke test passed 19/19 (including `Gabo` → `Gabriel García Márquez`, `Lucila Godoy Alcayaga` → `Gabriela Mistral` via `local_alias_hit`, `Tom Wolfe` vs `Thomas Wolfe` kept distinct, `Dumas, Alexandre, 1802-1870` disambiguated to père, collective pen names resolved, and all 6 ambiguous single-token names guarded).

Next, I'm running the full 650-row pipeline end-to-end inside Docker against live PostgreSQL, verifying the optional Redis profile, and executing the complete test + live DQ suite.

---

## 31. Assistant (`2026-12-20 20:27:48`)

Full Docker + PostgreSQL + 650-row pipeline run is underway (building container → initializing PostgreSQL → fetching 3 public sources → running majority reconciliation & exports → testing optional `--profile redis` → executing live DQ tests). I'll report the results and inspect any anomalies as soon as it finishes.

---

## 32. Assistant (`2026-12-20 20:35:01`)

Pipeline is halfway through the cold API fetch (`300/627` unique author keys resolved at ~50 authors/min, politely backing off on Wikipedia rate limits and caching every response to `.cache/http`). Standing by for the full run, Redis check, and live DQ test suite to complete.

---

## 33. Assistant (`2026-12-20 20:42:17`)

Fixed the alias-index pollution bug we caught in the DQ audit (noisy Open Library `alternate_names` and bare surnames were being expanded into `authors.normalized_keys`, causing false merges on `Tom Wolfe`/`Thomas Wolfe`, `Carolyn Keene`/`Franklin W. Dixon`, and 4 bare surnames) plus added `PYTHONPATH=/app` and `pytest.ini`. Re-running the full pipeline from cache against a fresh PostgreSQL instance and executing the complete unit + live DQ `pytest` suite now.

---

## 34. Assistant (`2026-12-20 20:45:56`)

The live DQ test suite caught 3 subtle cross-entity merge bugs (`Tom Wolfe` vs `Thomas Wolfe`, `Alexandre Dumas` père vs fils, and `Emily Brontë` vs `Anne Brontë`) caused by broad `normalized_keys` overlap across crowd-edited aliases. I added an authoritative external-ID conflict guard (`Q38337 != Q169150` refuses merging), restricted `normalized_keys` to structured identity fields, and bypassed name-only local shortcuts when life-date hints are present. Re-running the cached pipeline and the full 93-test suite now.

---

## 35. Assistant (`2026-12-20 20:48:17`)

Added per-QID Wikidata entity disk caching (for 100% order-independent `--offline` replay) and the universal literary-icon dominance rule (`Dante` → `Dante Alighieri`). Running the cached pipeline, Redis offline replay, and full 93-test suite now.

---

## 36. Assistant (`2026-12-20 20:49:50`)

Merged `feat/tests-and-pipeline-run` into `main` with **93/93 tests passing** (including all live PostgreSQL DQ integration checks and `--profile redis` offline replay) and all deliverables exported under `data/processed/`. Moving to the final branch (`docs/deliverables-and-ai-log`) to complete `README.md`, `docs/DECISIONS.md`, and `ai-usage/README.md`.

---

## 37. Assistant (`2026-12-20 20:51:40`)

Everything is built, verified end-to-end against live PostgreSQL + optional Redis in Docker, and merged cleanly into `main` across 8 feature branches.

### Branch & Worktree History on `main`
Built with parallel `git worktree` subagents (Waves 1 & 2) and merged with `--no-ff` so GitHub preserves the full feature graph:
1. `docs/architecture-blueprints` — [architecture_blueprint.html](../docs/diagrams/architecture_blueprint.html) & [dwh_model_blueprint.html](../docs/diagrams/dwh_model_blueprint.html)
2. `feat/postgres-schema-docker` *(worktree)* — [Dockerfile](../Dockerfile), [docker-compose.yml](../docker-compose.yml) (with optional `--profile redis`), [sql/schema.sql](../sql/schema.sql), [sql/views.sql](../sql/views.sql), [src/config.py](../src/config.py)
3. `feat/normalization-and-coordinator` *(worktree)* — [src/models.py](../src/models.py), [src/normalize.py](../src/normalize.py), [src/coordinator.py](../src/coordinator.py), [src/http_client.py](../src/http_client.py) + unit tests
4. `feat/storage-and-reconciliation` *(worktree)* — [src/reconcile.py](../src/reconcile.py), [src/storage.py](../src/storage.py), [src/export.py](../src/export.py) + unit tests
5. `feat/enrichment-sources` *(worktree)* — [src/sources/wikidata.py](../src/sources/wikidata.py), [src/sources/openlibrary.py](../src/sources/openlibrary.py), [src/sources/wikipedia.py](../src/sources/wikipedia.py), [src/sources/_dates.py](../src/sources/_dates.py) + unit tests
6. `feat/entity-resolution-pipeline` — [src/resolver.py](../src/resolver.py), [src/main.py](../src/main.py), [tests/test_resolver.py](../tests/test_resolver.py)
7. `feat/tests-and-pipeline-run` — [tests/test_dq_integration.py](../tests/test_dq_integration.py), alias-index & authoritative-ID conflict fixes caught by live DQ testing, and generated database/exports in `data/processed/`
8. `docs/deliverables-and-ai-log` — [README.md](../README.md), [docs/DECISIONS.md](../docs/DECISIONS.md), [ai-usage/README.md](../ai-usage/README.md)

*(All temporary worktrees have been removed and the working tree on `main` is completely clean.)*

---

### Verified Pipeline & Test Results
- **Full test suite inside Docker against live PostgreSQL:** **93 passed, 0 failed** (86 unit tests + 7 live PostgreSQL DQ integration checks in `0.90s`).
- **Offline replay + Redis toggle verified:** `docker compose --profile redis run --rm -e REDIS_ENABLED=true pipeline python -m src.main --batch-id seed_run_v1_redis --offline` completed in **`3.46s`** with `0` HTTP misses and `553/553` unchanged reconciliations skipped via `source_hashes_used`.
- **Seed coverage (`650 / 650` traced):**
  - **632** matched → **553** unique canonical authors (**79** duplicates/pen names/cross-language aliases merged, including `Lucila Godoy Alcayaga` ↔ `Gabriela Mistral`, `Gabo` ↔ `Gabriel García Márquez`, `Mark Twain` ↔ `Samuel Clemens`, `Фёдор Достоевский` ↔ `Dostoyevsky`)
  - **8** ambiguous guarded (`Shelley`, `Machado`, `Brontë`, `Goytisolo`, `Guillén`, `Rosalía`, `John Williams`, `Mary Wollstonecraft Godwin`)
  - **4** unresolved (`Jorge Luis Borges y Adolfo Bioy Casares`, `Cide Hamete Benengeli`, `Lucía Benavente Ortuño`, `Tomás Ibarrola Sáenz`)
  - **6** non-person/blank (`Anónimo`, `Desconocido`, `VV.AA.`, `Anonymous`, `Various Authors`, blank)
  - **547 / 553 (98.9%)** backed by all 3 public sources; **52** conflicts resolved by 2-vs-1 majority (e.g., Julian/Gregorian dates on Dostoyevsky & Tolstoy, BCE sign fix on Herodotus, catalog typos on Onetti & García Márquez) and **116** genuine ties kept `NULL` with per-source values in `v_author_conflicts`.

### Generated Deliverables (`data/processed/`)
- [authors_postgres.dump](../data/processed/authors_postgres.dump) (6.0 MB compressed `pg_dump -Fc`)
- [authors_enriched.parquet](../data/processed/authors_enriched.parquet) (1.2 MB) & [authors_enriched.csv](../data/processed/authors_enriched.csv) (3.5 MB)
- [author_conflicts.csv](../data/processed/author_conflicts.csv) & [ingest_mentions.csv](../data/processed/ingest_mentions.csv)
- [dq_report.md](../data/processed/dq_report.md) & [dq_report.json](../data/processed/dq_report.json)

Whenever you've reviewed everything and want to publish to GitHub, run `git push origin main` (or `git push --all origin` if you also want the individual feature branch refs visible on GitHub). Let me know if you want to review or adjust anything before pushing!

---

## 38. User (`2026-12-20 21:42:15`)

Merge and push all the branches. You can delete all that are already in main

---

## 39. Assistant (`2026-12-20 21:42:31`)

Done:
- Confirmed all 8 feature branches were fully merged into `main` with `--no-ff` merge commits (preserving the full feature-branch graph on GitHub).
- Pushed `main` (`94955e8..ad0b1ec`) to https://github.com/alejandrofrank/hamelyn-data-test.git.
- Safely deleted all 8 merged local feature branches (`docs/architecture-blueprints`, `feat/postgres-schema-docker`, `feat/normalization-and-coordinator`, `feat/storage-and-reconciliation`, `feat/enrichment-sources`, `feat/entity-resolution-pipeline`, `feat/tests-and-pipeline-run`, `docs/deliverables-and-ai-log`).

Only `main` remains locally and on `origin`, with a clean working tree. Good luck with the submission and the technical defense!

---

## 40. User (`2026-12-20 21:43:54`)

Can you make a little web dashboard to look into the data that we have? I don't really know what interface would be better for this. But I want to have the way to check the authors, info about them and lineage and stuff. Just a simple one, no bs buzzwords, just straight technical information dashboard

---

## 41. Assistant (`2026-12-20 21:46:59`)

Built a zero-dependency technical inspection dashboard and started it locally — open http://127.0.0.1:8000 to browse the data right now.

### What's In It
- **Backend ([src/dashboard.py](../src/dashboard.py)):** Stdlib Python HTTP + JSON API (`/api/summary`, `/api/authors`, `/api/authors/{id}`, `/api/conflicts`, `/api/mentions`). Connects automatically to **live PostgreSQL** when running (also exposing raw `author_source_records` rows with `payload_hash` and `fetched_at`) and falls back to `data/processed/` when Postgres is stopped.
- **UI ([src/dashboard_static/index.html](../src/dashboard_static/index.html)):** Self-contained HTML/CSS/JS (no external CDNs, auto/dark/light toggle) with 3 views:
  1. **Authors (553):** Search by name, alias, QID/OLID, nationality, or UUID; filter by `Has conflicts`, `Merged (>1 mention)`, `< 3 sources`, or missing/tied fields; sortable columns.
  2. **Conflicts (168):** Filter by field and outcome (`majority_resolved` vs `conflict_tie`), with Wikidata / Open Library / Wikipedia values side-by-side.
  3. **Seed Audit / Mentions (650):** Every raw CSV row with normalized key, `extracted_hints` (`role`, life dates), status (`matched`/`ambiguous`/`unresolved`/`non_person`), match method, confidence, linked author, and competing candidates for ambiguous/unresolved rows.
- **Author Lineage Drawer (click any author or conflict row):** Shows `author_id`, direct external links (Wikidata, Open Library, Wikipedia, VIAF, ISNI), core fields with per-field voting status & provenance, field conflicts, upstream `ingest_mentions` rows, full `aliases[]`, per-source `extra_data` JSONB, and `source_hashes_used` / `enriched_by`.

### Running Anytime
- Local (instant, no Docker needed): `python -m src.dashboard`
- Docker (live PostgreSQL): `docker compose --profile dashboard up dashboard`

Tested ([tests/test_dashboard.py](../tests/test_dashboard.py), 89/89 unit tests passing), merged to `main` via `feat/technical-dashboard`, pushed to GitHub (`ad0b1ec..bf09dba`), and deleted the merged local branch.

---

## 42. User (`2026-12-20 21:58:43`)

Looks awful, good enough ahah. Let's do the final touches on the repo so the structure looks clean and include the conversation into the ai-usage folder

---
