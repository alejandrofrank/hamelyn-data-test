# Hamelyn Data Test: Enriched Authors Database

Technical test for the Hamelyn Senior Data Engineer process.

**Goal:** build an enriched database of book authors from public internet sources, starting from the seed file `data/raw/authors_seed.csv` (one column, `author_name`). The test is about scoping an open problem, making clear decisions, and defending the quality of the generated data. It is not about a perfect or exhaustive database.

**Deadline:** Monday, Dec 21, 2026. Recommended effort: 2 to 3 hours.

Original prompt: [docs/Prueba_Tecnica_Data.pdf](docs/Prueba_Tecnica_Data.pdf)

## Onboarding checklist

- [ ] Read [docs/ONBOARDING.md](docs/ONBOARDING.md): requirements, seed file quirks, defense topics
- [ ] Set up the environment (fill in once the stack is chosen)
  ```bash
  python -m venv .venv
  # Windows: .venv\Scripts\activate
  source .venv/bin/activate
  pip install -r requirements.txt
  ```
- [ ] Run the pipeline (fill in)
  ```bash
  # e.g. python -m src.main --input data/raw/authors_seed.csv --output data/processed/authors.db
  ```
- [ ] Check the output and the data quality report
- [ ] Fill in [docs/DECISIONS.md](docs/DECISIONS.md)
- [ ] Log AI usage in [ai-usage/](ai-usage/README.md), if used

## Repo layout

```
.
|-- README.md                  # this file
|-- data/
|   |-- raw/authors_seed.csv   # Hamelyn seed file, unchanged
|   `-- processed/             # resulting database or export
|-- docs/
|   |-- Prueba_Tecnica_Data.pdf
|   |-- ONBOARDING.md          # requirements and findings
|   `-- DECISIONS.md           # technical decisions
|-- src/                       # pipeline code
|-- tests/                     # tests and data quality checks
`-- ai-usage/                  # AI usage log
```

## Deliverables checklist

- [ ] Code needed to generate the database
- [ ] Resulting database or export
- [ ] Instructions to run the project
- [ ] Short explanation of technical decisions
- [ ] Record of AI usage, if applicable (`ai-usage/`)
