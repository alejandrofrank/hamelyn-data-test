-- Hamelyn Author Enrichment — PostgreSQL Schema (Idempotent DDL)
-- Hub & Append-Only Source Satellite -> Physical Serving Table (3-Source Majority & AI-Ready)

CREATE EXTENSION IF NOT EXISTS pgcrypto;

-- 1. Identity Hub: owns canonical identity and lookup aliases only (zero factual claims).
CREATE TABLE IF NOT EXISTS authors (
    author_id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    canonical_name TEXT NOT NULL,
    aliases TEXT[] NOT NULL DEFAULT '{}',
    normalized_keys TEXT[] NOT NULL DEFAULT '{}',
    merged_into_author_id UUID NULL REFERENCES authors(author_id),
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_authors_normalized_keys
    ON authors USING GIN (normalized_keys);

CREATE INDEX IF NOT EXISTS idx_authors_aliases
    ON authors USING GIN (aliases);

-- 2. Link & ACID Concurrency Barrier: external authority crosswalk.
CREATE TABLE IF NOT EXISTS author_external_ids (
    id_type TEXT NOT NULL,
    id_value TEXT NOT NULL,
    author_id UUID NOT NULL REFERENCES authors(author_id) ON DELETE CASCADE,
    discovered_by_source TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (id_type, id_value)
);

CREATE INDEX IF NOT EXISTS idx_author_external_ids_author_id
    ON author_external_ids (author_id);

-- 3. Append-Only Source Satellite: preserves per-source structured claims, extra_data, and raw payloads.
CREATE TABLE IF NOT EXISTS author_source_records (
    record_id BIGSERIAL PRIMARY KEY,
    author_id UUID NOT NULL REFERENCES authors(author_id) ON DELETE CASCADE,
    source_name TEXT NOT NULL,
    source_entity_id TEXT NOT NULL,
    source_url TEXT,
    claimed_name TEXT,
    claimed_aliases TEXT[] NOT NULL DEFAULT '{}',
    birth_year INT,
    death_year INT,
    birth_date TEXT,
    death_date TEXT,
    nationality TEXT,
    primary_language TEXT,
    short_bio TEXT,
    work_count INT,
    extra_data JSONB NOT NULL DEFAULT '{}'::jsonb,
    raw_payload JSONB NOT NULL DEFAULT '{}'::jsonb,
    payload_hash TEXT NOT NULL,
    fetched_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (source_name, source_entity_id, payload_hash)
);

CREATE INDEX IF NOT EXISTS idx_source_records_author_source_latest
    ON author_source_records (author_id, source_name, fetched_at DESC, record_id DESC);

CREATE INDEX IF NOT EXISTS idx_source_records_extra_data
    ON author_source_records USING GIN (extra_data jsonb_path_ops);

-- 4. Input & Resolution Audit Log: 100% traceability from raw input row to resolution outcome.
CREATE TABLE IF NOT EXISTS ingest_mentions (
    mention_id BIGSERIAL PRIMARY KEY,
    batch_id TEXT NOT NULL,
    source_origin TEXT NOT NULL DEFAULT 'authors_seed.csv',
    source_row_num INT NOT NULL,
    raw_name TEXT NOT NULL,
    normalized_name TEXT,
    extracted_hints JSONB NOT NULL DEFAULT '{}'::jsonb,
    author_id UUID NULL REFERENCES authors(author_id) ON DELETE SET NULL,
    resolution_status TEXT NOT NULL CHECK (
        resolution_status IN ('matched', 'ambiguous', 'unresolved', 'non_person')
    ),
    match_method TEXT NOT NULL,
    match_confidence NUMERIC(4, 3),
    resolution_details JSONB NOT NULL DEFAULT '{}'::jsonb,
    ingested_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (batch_id, source_origin, source_row_num)
);

CREATE INDEX IF NOT EXISTS idx_ingest_mentions_author_id
    ON ingest_mentions (author_id);

CREATE INDEX IF NOT EXISTS idx_ingest_mentions_resolution_status
    ON ingest_mentions (resolution_status);

CREATE INDEX IF NOT EXISTS idx_ingest_mentions_batch_id
    ON ingest_mentions (batch_id);

-- 5. Physical Persisted Serving Table: majority-voted & AI-ready consolidated author view.
CREATE TABLE IF NOT EXISTS authors_enriched (
    author_id UUID PRIMARY KEY REFERENCES authors(author_id) ON DELETE CASCADE,
    canonical_name TEXT NOT NULL,
    aliases TEXT[] NOT NULL DEFAULT '{}',
    birth_year INT,
    death_year INT,
    birth_date TEXT,
    death_date TEXT,
    nationality TEXT,
    primary_language TEXT,
    short_bio TEXT,
    work_count INT,
    external_ids JSONB NOT NULL DEFAULT '{}'::jsonb,
    extra_data_by_source JSONB NOT NULL DEFAULT '{}'::jsonb,
    field_provenance JSONB NOT NULL DEFAULT '{}'::jsonb,
    conflicts JSONB NOT NULL DEFAULT '{}'::jsonb,
    has_conflicts BOOLEAN NOT NULL DEFAULT FALSE,
    sources TEXT[] NOT NULL DEFAULT '{}',
    source_count INT NOT NULL DEFAULT 0,
    enriched_by TEXT NOT NULL DEFAULT 'majority_vote_v1',
    source_hashes_used TEXT[] NOT NULL DEFAULT '{}',
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_authors_enriched_has_conflicts
    ON authors_enriched (has_conflicts);

CREATE INDEX IF NOT EXISTS idx_authors_enriched_source_count
    ON authors_enriched (source_count);

CREATE INDEX IF NOT EXISTS idx_authors_enriched_aliases
    ON authors_enriched USING GIN (aliases);
