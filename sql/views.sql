-- Hamelyn Author Enrichment — Live Analytical & Data-Quality Views

-- 1. Latest observation per (author_id, source_name) from the append-only satellite.
CREATE OR REPLACE VIEW v_latest_source_records AS
SELECT DISTINCT ON (author_id, source_name)
    *
FROM author_source_records
ORDER BY author_id, source_name, fetched_at DESC, record_id DESC;

-- 2. Live conflict and minority-outlier monitor unpacked from authors_enriched.conflicts.
CREATE OR REPLACE VIEW v_author_conflicts AS
SELECT
    ae.author_id,
    ae.canonical_name,
    c.field_name,
    (c.detail->>'outcome') AS resolution_outcome,
    (c.detail->>'winning_value') AS winning_value,
    (c.detail->'values_by_source') AS values_by_source,
    COALESCE((c.detail->>'distinct_value_count')::INT, 0) AS distinct_value_count,
    ae.updated_at
FROM authors_enriched ae
CROSS JOIN LATERAL jsonb_each(ae.conflicts) AS c(field_name, detail)
WHERE ae.has_conflicts = TRUE
  AND ae.conflicts <> '{}'::jsonb;

-- 3. Single-row pipeline data-quality scoreboard (safe even on an empty database).
CREATE OR REPLACE VIEW v_dq_summary AS
WITH latest_batch AS (
    SELECT batch_id
    FROM ingest_mentions
    GROUP BY batch_id
    ORDER BY MAX(ingested_at) DESC, batch_id DESC
    LIMIT 1
),
mention_stats AS (
    SELECT
        (SELECT batch_id FROM latest_batch) AS latest_batch_id,
        COUNT(*)::INT AS total_mentions,
        COUNT(*) FILTER (WHERE resolution_status = 'matched')::INT AS matched_mentions,
        COUNT(*) FILTER (WHERE resolution_status = 'ambiguous')::INT AS ambiguous_mentions,
        COUNT(*) FILTER (WHERE resolution_status = 'unresolved')::INT AS unresolved_mentions,
        COUNT(*) FILTER (WHERE resolution_status = 'non_person')::INT AS non_person_mentions
    FROM ingest_mentions
    WHERE batch_id = (SELECT batch_id FROM latest_batch)
),
author_stats AS (
    SELECT
        COUNT(*)::INT AS unique_canonical_authors
    FROM authors
    WHERE merged_into_author_id IS NULL
),
enriched_stats AS (
    SELECT
        COUNT(*) FILTER (WHERE source_count >= 3)::INT AS authors_3_sources,
        COUNT(*) FILTER (WHERE source_count = 2)::INT AS authors_2_sources,
        COUNT(*) FILTER (WHERE source_count = 1)::INT AS authors_1_source,
        COUNT(*) FILTER (WHERE has_conflicts)::INT AS authors_with_conflicts,
        COALESCE(
            ROUND(
                100.0 * COUNT(*) FILTER (WHERE birth_year IS NOT NULL)
                / NULLIF(COUNT(*), 0),
                2
            ),
            0.00
        ) AS pct_birth_year_filled,
        COALESCE(
            ROUND(
                100.0 * COUNT(*) FILTER (
                    WHERE nationality IS NOT NULL AND BTRIM(nationality) <> ''
                ) / NULLIF(COUNT(*), 0),
                2
            ),
            0.00
        ) AS pct_nationality_filled,
        COALESCE(
            ROUND(
                100.0 * COUNT(*) FILTER (
                    WHERE short_bio IS NOT NULL AND BTRIM(short_bio) <> ''
                ) / NULLIF(COUNT(*), 0),
                2
            ),
            0.00
        ) AS pct_bio_filled,
        COALESCE(
            ROUND(
                100.0 * COUNT(*) FILTER (WHERE work_count IS NOT NULL)
                / NULLIF(COUNT(*), 0),
                2
            ),
            0.00
        ) AS pct_work_count_filled
    FROM authors_enriched
),
conflict_stats AS (
    SELECT
        COUNT(*) FILTER (WHERE resolution_outcome = 'majority_resolved')::INT AS conflicts_majority_resolved,
        COUNT(*) FILTER (
            WHERE resolution_outcome IN ('conflict_tie', 'tied_null', 'tie')
        )::INT AS conflicts_tied_null
    FROM v_author_conflicts
)
SELECT
    ms.latest_batch_id,
    ms.total_mentions,
    ms.matched_mentions,
    ms.ambiguous_mentions,
    ms.unresolved_mentions,
    ms.non_person_mentions,
    ast.unique_canonical_authors,
    GREATEST(ms.matched_mentions - ast.unique_canonical_authors, 0) AS duplicates_merged,
    es.authors_3_sources,
    es.authors_2_sources,
    es.authors_1_source,
    es.authors_with_conflicts,
    cs.conflicts_majority_resolved,
    cs.conflicts_tied_null,
    es.pct_birth_year_filled,
    es.pct_nationality_filled,
    es.pct_bio_filled,
    es.pct_work_count_filled
FROM mention_stats ms
CROSS JOIN author_stats ast
CROSS JOIN enriched_stats es
CROSS JOIN conflict_stats cs;
