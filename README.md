# Hamelyn Data Test: Enriched Authors Database

Technical test for the Hamelyn Senior Data Engineer process.

**Goal:** Build a reproducible, lineage-first PostgreSQL database of enriched book authors from public internet sources starting from [data/raw/authors_seed.csv](data/raw/authors_seed.csv) (650 rows: 649 non-blank names + 1 blank row), defending scoping trade-offs, entity resolution behavior, and data quality.

Original prompt: [docs/Prueba_Tecnica_Data.pdf](docs/Prueba_Tecnica_Data.pdf)

---

## Architecture & DWH Overview

Instead of guessing a single "ground truth" at ingestion time, the system separates **identity**, **immutable multi-source lineage**, and **recomputable reconciliation**:

- **3 public enrichment sources (no API keys):** **Wikidata**, **Open Library**, and **Wikipedia (EN + ES fallback)** — enabling real **2-vs-1 majority voting** alongside strict `NULL` on true ties.
- **Incremental Entity Resolution Engine:** Pre-cleans Unicode/inverted names/hints, short-circuits known aliases in O(1) (`Lucila Godoy Alcayaga` → `Gabriela Mistral`, `Gabo` → `Gabriel García Márquez`), enforces an authoritative-ID conflict guard (`Q38337 != Q169150`), and parks ambiguous/non-person rows instead of forcing bad matches.
- **PostgreSQL Data Vault–inspired model + persisted serving table:**
  - `authors` (**Hub** — identity, `aliases[]`, curated `normalized_keys[]`, `merged_into_author_id`; zero factual columns)
  - `author_external_ids` (**Link & ACID Concurrency Barrier** — `PK(id_type, id_value)` + `pg_advisory_xact_lock`)
  - `author_source_records` (**Append-Only Satellite** — core structured columns + `extra_data JSONB` + `raw_payload JSONB` + `payload_hash` change history; scales from 3 sources to 600 scrapers or paid LLM `gemini-N.n` calls)
  - `ingest_mentions` (**Audit Trail** — 100% seed row traceability)
  - `authors_enriched` (**Persisted Physical Serving Table** — 3-source majority voting, `field_provenance`, `conflicts`, `source_hashes_used`, `enriched_by`)
  - `v_author_conflicts` & `v_dq_summary` (**Live SQL Audit Views**)
- **Optional toggleable Redis layer (`REDIS_ENABLED=false` by default):** Clean `Coordinator` seam (`NoOpCoordinator` vs `RedisCoordinator` with hot alias cache + `SET NX` singleflight locking via `docker compose --profile redis`).

Interactive visual blueprints (open directly in any browser):
- [docs/diagrams/architecture_blueprint.html](docs/diagrams/architecture_blueprint.html) — System components, optional Redis toggle, PostgreSQL schema, and scraper race-condition walkthrough
- [docs/diagrams/dwh_model_blueprint.html](docs/diagrams/dwh_model_blueprint.html) — DWH lineage model, local vs. Cloud DWH scale-out view, and 3-source majority/conflict simulator

---

## Results Snapshot (`seed_run_v1`)

Full report: [data/processed/dq_report.md](data/processed/dq_report.md)

| Metric | Result |
|---|---:|
| Total seed mentions traced | **650 / 650 (100%)** |
| Matched mentions | **632** |
| Unique canonical authors | **553** |
| Duplicates / pen names / cross-language aliases merged | **79** |
| Ambiguous mentions guarded (`Shelley`, `Machado`, `Brontë`, `Goytisolo`, `Guillén`, `Rosalía`, `John Williams`, `Mary Wollstonecraft Godwin`) | **8** |
| Unresolved mentions (`Jorge Luis Borges y Adolfo Bioy Casares`, `Cide Hamete Benengeli`, `Lucía Benavente Ortuño`, `Tomás Ibarrola Sáenz`) | **4** |
| Non-person / blank mentions (`Anónimo`, `Desconocido`, `VV.AA.`, `Anonymous`, `Various Authors`, blank) | **6** |
| Authors enriched by **all 3 sources** | **547 / 553 (98.9%)** |
| Field conflicts resolved by **2-vs-1 majority** | **52** |
| Field conflicts left **`NULL` on true tie** (preserved in `v_author_conflicts`) | **116** |
| Completeness (`short_bio` / `birth_year` / `work_count` / `nationality`) | **99.8% / 97.5% / 95.3% / 84.3%** |
| Automated test suite (89 unit + 7 live PostgreSQL DQ integration tests) | **96 passed, 0 failed** |

---

## Quick Start (Docker — Recommended)

Requires Docker and Docker Compose.

### 1. Run the full pipeline against PostgreSQL (default: `REDIS_ENABLED=false`)

```bash
docker compose up -d --wait postgres
docker compose run --rm pipeline python -m src.main --batch-id seed_run_v1
```

- Cold run (fetching 3 public APIs politely with rate limiting and saving `.cache/http/`): ~10–12 minutes.
- Cached re-run (`--offline` replays 100% from disk cache and skips unchanged reconciliations via `source_hashes_used`): **~3.5 seconds**:

```bash
docker compose run --rm pipeline python -m src.main --batch-id seed_run_v1 --offline
```

- Quick smoke test on the first 25 rows:

```bash
docker compose run --rm pipeline python -m src.main --limit 25
```

### 2. Optional Redis coordination mode (`REDIS_ENABLED=true`)

Demonstrates hot alias caching + `SET NX` singleflight locking for multi-scraper concurrency:

```bash
docker compose --profile redis up -d --wait postgres redis
docker compose --profile redis run --rm -e REDIS_ENABLED=true pipeline python -m src.main --batch-id seed_run_v1_redis --offline
```

### 3. Run all unit + live PostgreSQL Data Quality tests

```bash
docker compose run --rm pipeline pytest -v
```

### 4. Inspect PostgreSQL directly or restore the committed DB snapshot

Query the live container:

```bash
docker compose exec postgres psql -U hamelyn -d hamelyn_authors -c "SELECT * FROM v_dq_summary;"
docker compose exec postgres psql -U hamelyn -d hamelyn_authors -c "SELECT canonical_name, field_name, resolution_outcome, winning_value, values_by_source FROM v_author_conflicts LIMIT 10;"
```

Or restore the committed PostgreSQL dump ([data/processed/authors_postgres.dump](data/processed/authors_postgres.dump)) without running any API calls:

```bash
docker compose up -d --wait postgres
docker compose exec -T postgres pg_restore -U hamelyn -d hamelyn_authors --clean --if-exists --no-owner < data/processed/authors_postgres.dump
```

### 5. Inspect Data Locally (Technical Web Dashboard)

Zero-dependency local inspection console for browsing all 553 canonical authors, per-field provenance, 3-source conflicts, upstream seed mentions, aliases, and `extra_data` JSONB lineage. Automatically connects to live PostgreSQL when running, or falls back directly to `data/processed/`:

```bash
# Instant local run (stdlib Python, no Docker required):
python -m src.dashboard
# -> open http://127.0.0.1:8000

# Or via Docker (connected to live Postgres):
docker compose --profile dashboard up dashboard
```

### 6. Local Python (without Docker)

```bash
python -m venv .venv
# Windows: .venv\Scripts\activate
source .venv/bin/activate
pip install -r requirements.txt
python -m unittest discover -s tests -v
```

*(Live PostgreSQL DQ tests skip cleanly when no PostgreSQL instance is reachable at `DATABASE_URL`.)*

---

## Repo Layout

```text
.
|-- README.md
|-- Dockerfile
|-- docker-compose.yml            # postgres + pipeline (+ optional --profile redis)
|-- .env.example                  # documented configuration defaults
|-- requirements.txt
|-- pytest.ini
|-- sql/
|   |-- schema.sql                # 5 physical tables + GIN/UNIQUE indexes
|   `-- views.sql                 # v_latest_source_records, v_author_conflicts, v_dq_summary
|-- src/
|   |-- config.py                 # env-driven Settings dataclass
|   |-- models.py                 # core typed dataclasses + SHA-256 payload hashing
|   |-- normalize.py              # Unicode/NBSP/inverted-name/date/role cleaning & sentinels
|   |-- coordinator.py            # NoOpCoordinator & toggleable RedisCoordinator (SET NX lock)
|   |-- http_client.py            # rate-limited, retry/backoff, atomic disk-cached HTTP client
|   |-- sources/
|   |   |-- wikidata.py           # Wikidata search, per-QID cached entities, signals & labels
|   |   |-- openlibrary.py        # Open Library search, redirects, detail & bio cleaning
|   |   |-- wikipedia.py          # Wikipedia EN + ES categories, lead dates & nationality hints
|   |   `-- _dates.py             # shared ISO/natural-language/BCE date parser
|   |-- resolver.py               # incremental entity resolution & ambiguity guardrails
|   |-- reconcile.py              # 3-source majority voting, tie->NULL, precision-aware dates
|   |-- storage.py                # Postgres ACID repository (advisory locks & ID conflict guard)
|   |-- export.py                 # Parquet, CSV, conflict audit & DQ report exporters
|   |-- dashboard.py              # stdlib HTTP + JSON server for technical data inspection
|   |-- dashboard_static/         # zero-CDN single-page technical inspection UI
|   `-- main.py                   # CLI pipeline entrypoint
|-- tests/                        # 89 unit tests + 7 live PostgreSQL DQ integration tests
|-- data/
|   |-- raw/authors_seed.csv      # Hamelyn seed input, untouched
|   `-- processed/
|       |-- authors_enriched.parquet
|       |-- authors_enriched.csv
|       |-- authors_postgres.dump # compressed pg_dump (-Fc) snapshot
|       |-- author_conflicts.csv
|       |-- ingest_mentions.csv
|       |-- dq_report.json
|       `-- dq_report.md
|-- docs/
|   |-- Prueba_Tecnica_Data.pdf
|   |-- ONBOARDING.md
|   |-- DECISIONS.md              # technical decisions & defense notes
|   `-- diagrams/
|       |-- architecture_blueprint.html
|       `-- dwh_model_blueprint.html
`-- ai-usage/
    |-- README.md                 # transparent AI usage & validation log
    `-- conversation-01.md        # full sanitized prompt & design conversation transcript
```

---

## Deliverables Checklist

- [x] Code needed to generate the database (`src/`, `sql/`, `Dockerfile`, `docker-compose.yml`)
- [x] Resulting database and exports (`data/processed/authors_postgres.dump`, `authors_enriched.parquet`, `authors_enriched.csv`, `author_conflicts.csv`, `ingest_mentions.csv`, `dq_report.md`)
- [x] Instructions to run the project (`README.md`)
- [x] Short explanation of technical decisions ([docs/DECISIONS.md](docs/DECISIONS.md))
- [x] Record of AI usage ([ai-usage/README.md](ai-usage/README.md))
