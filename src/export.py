"""Export consolidated author data, conflict logs, mention audits, and DQ reports."""

from __future__ import annotations

from collections import Counter
import csv
from datetime import datetime, timezone
from decimal import Decimal
import json
from pathlib import Path
from typing import Any

import pyarrow as pa
import pyarrow.parquet as pq

from src.storage import PostgresRepository

ENRICHED_COLUMNS: tuple[str, ...] = (
    "author_id",
    "canonical_name",
    "aliases",
    "birth_year",
    "death_year",
    "birth_date",
    "death_date",
    "nationality",
    "primary_language",
    "short_bio",
    "work_count",
    "external_ids",
    "extra_data_by_source",
    "field_provenance",
    "conflicts",
    "has_conflicts",
    "sources",
    "source_count",
    "enriched_by",
    "source_hashes_used",
    "updated_at",
)

ENRICHED_PARQUET_SCHEMA = pa.schema(
    [
        pa.field("author_id", pa.string()),
        pa.field("canonical_name", pa.string()),
        pa.field("aliases", pa.list_(pa.string())),
        pa.field("birth_year", pa.int64()),
        pa.field("death_year", pa.int64()),
        pa.field("birth_date", pa.string()),
        pa.field("death_date", pa.string()),
        pa.field("nationality", pa.string()),
        pa.field("primary_language", pa.string()),
        pa.field("short_bio", pa.string()),
        pa.field("work_count", pa.int64()),
        pa.field("external_ids", pa.string()),
        pa.field("extra_data_by_source", pa.string()),
        pa.field("field_provenance", pa.string()),
        pa.field("conflicts", pa.string()),
        pa.field("has_conflicts", pa.bool_()),
        pa.field("sources", pa.list_(pa.string())),
        pa.field("source_count", pa.int64()),
        pa.field("enriched_by", pa.string()),
        pa.field("source_hashes_used", pa.list_(pa.string())),
        pa.field("updated_at", pa.string()),
    ]
)

CONFLICT_COLUMNS: tuple[str, ...] = (
    "author_id",
    "canonical_name",
    "field_name",
    "resolution_outcome",
    "winning_value",
    "values_by_source",
    "distinct_value_count",
    "updated_at",
)

MENTION_COLUMNS: tuple[str, ...] = (
    "mention_id",
    "batch_id",
    "source_origin",
    "source_row_num",
    "raw_name",
    "normalized_name",
    "extracted_hints",
    "author_id",
    "resolution_status",
    "match_method",
    "match_confidence",
    "resolution_details",
    "ingested_at",
)

_JSON_COLS_ENRICHED = frozenset(
    {"external_ids", "extra_data_by_source", "field_provenance", "conflicts"}
)
_LIST_COLS_ENRICHED = frozenset({"aliases", "sources", "source_hashes_used"})


def _json_dumps(value: Any) -> str:
    """Serialize any Python/JSONB object into a deterministic UTF-8 JSON string."""
    return json.dumps(value, ensure_ascii=False, sort_keys=True, default=_json_default)


def _json_default(obj: Any) -> Any:
    if isinstance(obj, datetime):
        return obj.isoformat()
    if isinstance(obj, Decimal):
        return float(obj)
    return str(obj)


def _format_timestamp(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.isoformat()
    return str(value)


def _to_json_safe(value: Any) -> Any:
    """Recursively coerce Decimals, datetimes, and non-primitive keys/values for JSON."""
    if isinstance(value, dict):
        return {str(k): _to_json_safe(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_to_json_safe(v) for v in value]
    if isinstance(value, tuple):
        return [_to_json_safe(v) for v in value]
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, datetime):
        return value.isoformat()
    return value


def _write_enriched_parquet(rows: list[dict[str, Any]], path: Path) -> None:
    """Write ``authors_enriched`` to Parquet with native list<string> and JSON string columns."""
    parquet_rows: list[dict[str, Any]] = []
    for row in rows:
        item: dict[str, Any] = {}
        for col in ENRICHED_COLUMNS:
            val = row.get(col)
            if col in _JSON_COLS_ENRICHED:
                item[col] = _json_dumps(val if val is not None else {})
            elif col in _LIST_COLS_ENRICHED:
                item[col] = [str(v) for v in (val or [])]
            elif col == "updated_at":
                item[col] = _format_timestamp(val)
            elif col in {"birth_year", "death_year", "work_count", "source_count"}:
                item[col] = int(val) if val is not None else None
            elif col == "has_conflicts":
                item[col] = bool(val) if val is not None else False
            else:
                item[col] = str(val) if val is not None else None
        parquet_rows.append(item)

    table = pa.Table.from_pylist(parquet_rows, schema=ENRICHED_PARQUET_SCHEMA)
    pq.write_table(table, path)


def _write_csv(
    rows: list[dict[str, Any]],
    columns: tuple[str, ...],
    path: Path,
    json_columns: frozenset[str],
) -> None:
    """Write rows to UTF-8 CSV, JSON-encoding structured columns cleanly."""
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(columns), extrasaction="ignore")
        writer.writeheader()
        for row in rows:
            serialized: dict[str, Any] = {}
            for col in columns:
                val = row.get(col)
                if val is None:
                    serialized[col] = ""
                elif col in json_columns or isinstance(val, (dict, list)):
                    serialized[col] = _json_dumps(val)
                elif isinstance(val, datetime):
                    serialized[col] = val.isoformat()
                elif isinstance(val, Decimal):
                    serialized[col] = float(val)
                else:
                    serialized[col] = val
            writer.writerow(serialized)


def _build_dq_report_payload(
    *,
    batch_id: str | None,
    dq_summary: dict[str, Any],
    conflicts: list[dict[str, Any]],
    non_matched: list[dict[str, Any]],
) -> dict[str, Any]:
    """Assemble structured JSON payload for ``dq_report.json``."""
    effective_batch_id = batch_id or dq_summary.get("latest_batch_id")

    conflicts_by_field: dict[str, dict[str, int]] = {}
    for row in conflicts:
        fname = str(row.get("field_name") or "unknown")
        outcome = str(row.get("resolution_outcome") or "unknown")
        bucket = conflicts_by_field.setdefault(
            fname,
            {"total": 0, "majority_resolved": 0, "conflict_tie": 0},
        )
        bucket["total"] += 1
        if outcome == "majority_resolved":
            bucket["majority_resolved"] += 1
        else:
            bucket["conflict_tie"] += 1

    sample_conflicts = [
        {
            "author_id": str(c.get("author_id") or ""),
            "canonical_name": c.get("canonical_name"),
            "field_name": c.get("field_name"),
            "resolution_outcome": c.get("resolution_outcome"),
            "winning_value": c.get("winning_value"),
            "values_by_source": _to_json_safe(c.get("values_by_source")),
            "distinct_value_count": c.get("distinct_value_count"),
        }
        for c in conflicts[:25]
    ]

    status_counts = Counter(str(r.get("resolution_status") or "unknown") for r in non_matched)
    method_counts = Counter(str(r.get("match_method") or "unknown") for r in non_matched)

    grouped_non_matched: dict[str, list[dict[str, Any]]] = {
        "ambiguous": [],
        "unresolved": [],
        "non_person": [],
    }
    for row in non_matched:
        status = str(row.get("resolution_status") or "unresolved")
        details = row.get("resolution_details") or {}
        entry = {
            "source_row_num": row.get("source_row_num"),
            "raw_name": row.get("raw_name"),
            "normalized_name": row.get("normalized_name"),
            "match_method": row.get("match_method"),
            "match_confidence": _to_json_safe(row.get("match_confidence")),
            "non_person_reason": details.get("non_person_reason")
            if isinstance(details, dict)
            else None,
            "candidate_count": len(details.get("candidates") or [])
            if isinstance(details, dict)
            else 0,
        }
        grouped_non_matched.setdefault(status, []).append(entry)

    return {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "batch_id": effective_batch_id,
        "summary": _to_json_safe(dq_summary),
        "conflicts_by_field": dict(sorted(conflicts_by_field.items())),
        "sample_conflicts": sample_conflicts,
        "non_matched_breakdown": {
            "counts_by_status": dict(sorted(status_counts.items())),
            "counts_by_match_method": dict(sorted(method_counts.items())),
            "items_by_status": grouped_non_matched,
        },
    }


def _md_escape(value: Any) -> str:
    """Escape pipe characters and newlines for clean Markdown table cells."""
    if value is None:
        return "—"
    text = str(value).replace("\r", " ").replace("\n", " ").replace("|", "\\|")
    return text


def _render_dq_markdown(report: dict[str, Any]) -> str:
    """Render a clean, human-readable Markdown Data Quality report."""
    summary = report.get("summary") or {}
    batch_id = report.get("batch_id") or "N/A"
    generated_at = report.get("generated_at") or ""

    def _pct(key: str) -> str:
        val = summary.get(key)
        return f"{float(val):.2f}%" if val is not None else "0.00%"

    def _int(key: str) -> int:
        val = summary.get(key)
        return int(val) if val is not None else 0

    lines: list[str] = [
        "# Author Enrichment Data Quality Report",
        "",
        f"- **Batch ID:** `{batch_id}`",
        f"- **Generated At (UTC):** `{generated_at}`",
        "",
        "## Pipeline Summary KPIs",
        "",
        "| Metric | Value |",
        "|---|---:|",
        f"| Total seed mentions | {_int('total_mentions')} |",
        f"| Matched mentions | {_int('matched_mentions')} |",
        f"| Ambiguous mentions | {_int('ambiguous_mentions')} |",
        f"| Unresolved mentions | {_int('unresolved_mentions')} |",
        f"| Non-person / blank mentions | {_int('non_person_mentions')} |",
        f"| Unique canonical authors | {_int('unique_canonical_authors')} |",
        f"| Duplicates / aliases merged | {_int('duplicates_merged')} |",
        f"| Authors with >= 3 sources | {_int('authors_3_sources')} |",
        f"| Authors with 2 sources | {_int('authors_2_sources')} |",
        f"| Authors with 1 source | {_int('authors_1_source')} |",
        f"| Authors with any conflict | {_int('authors_with_conflicts')} |",
        f"| Field conflicts majority-resolved | {_int('conflicts_majority_resolved')} |",
        f"| Field conflicts tied (set NULL) | {_int('conflicts_tied_null')} |",
        f"| `birth_year` completeness | {_pct('pct_birth_year_filled')} |",
        f"| `nationality` completeness | {_pct('pct_nationality_filled')} |",
        f"| `short_bio` completeness | {_pct('pct_bio_filled')} |",
        f"| `work_count` completeness | {_pct('pct_work_count_filled')} |",
        "",
        "## Cross-Source Conflicts by Field",
        "",
    ]

    conflicts_by_field = report.get("conflicts_by_field") or {}
    if conflicts_by_field:
        lines.extend(
            [
                "| Field | Total Conflicts | Majority Resolved | Tied (NULL) |",
                "|---|---:|---:|---:|",
            ]
        )
        for field_name, counts in conflicts_by_field.items():
            lines.append(
                f"| `{_md_escape(field_name)}` | {counts.get('total', 0)} "
                f"| {counts.get('majority_resolved', 0)} | {counts.get('conflict_tie', 0)} |"
            )
    else:
        lines.append("_No cross-source conflicts detected._")

    sample_conflicts = report.get("sample_conflicts") or []
    if sample_conflicts:
        lines.extend(
            [
                "",
                "### Sample Conflicts",
                "",
                "| Author | Field | Outcome | Winning Value | Values by Source |",
                "|---|---|---|---|---|",
            ]
        )
        for sample in sample_conflicts[:15]:
            vals_str = _json_dumps(sample.get("values_by_source") or {})
            lines.append(
                f"| {_md_escape(sample.get('canonical_name'))} "
                f"| `{_md_escape(sample.get('field_name'))}` "
                f"| `{_md_escape(sample.get('resolution_outcome'))}` "
                f"| {_md_escape(sample.get('winning_value'))} "
                f"| `{_md_escape(vals_str)}` |"
            )

    lines.extend(
        [
            "",
            "## Non-Matched Mentions Breakdown (Ambiguous / Unresolved / Non-Person)",
            "",
        ]
    )

    non_matched = report.get("non_matched_breakdown") or {}
    items_by_status = non_matched.get("items_by_status") or {}
    counts_by_status = non_matched.get("counts_by_status") or {}

    if any(counts_by_status.values()):
        lines.extend(
            [
                "| Resolution Status | Count | Sample Raw Names |",
                "|---|---:|---|",
            ]
        )
        for status in ("ambiguous", "unresolved", "non_person"):
            items = items_by_status.get(status) or []
            count = int(counts_by_status.get(status, len(items)))
            sample_names = ", ".join(
                f"`{_md_escape(it.get('raw_name') or '<blank>')}`"
                for it in items[:8]
            )
            lines.append(
                f"| `{status}` | {count} | {sample_names or '—'} |"
            )
    else:
        lines.append("_All seed mentions were matched cleanly._")

    lines.append("")
    return "\n".join(lines)


def export_all(
    repo: PostgresRepository,
    output_dir: Path,
    batch_id: str | None = None,
) -> dict[str, Path]:
    """Export Parquet, CSVs, and JSON/Markdown Data Quality reports from PostgreSQL."""
    out_dir = Path(output_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    enriched_rows = repo.fetch_authors_enriched()
    conflict_rows = repo.fetch_author_conflicts()
    mention_rows = repo.fetch_latest_mentions(batch_id=batch_id)
    dq_summary = repo.fetch_dq_summary()
    non_matched_rows = repo.fetch_ambiguous_and_unresolved(batch_id=batch_id)

    parquet_path = out_dir / "authors_enriched.parquet"
    enriched_csv_path = out_dir / "authors_enriched.csv"
    conflicts_csv_path = out_dir / "author_conflicts.csv"
    mentions_csv_path = out_dir / "ingest_mentions.csv"
    dq_json_path = out_dir / "dq_report.json"
    dq_md_path = out_dir / "dq_report.md"

    _write_enriched_parquet(enriched_rows, parquet_path)
    _write_csv(
        enriched_rows,
        ENRICHED_COLUMNS,
        enriched_csv_path,
        json_columns=_JSON_COLS_ENRICHED | _LIST_COLS_ENRICHED,
    )
    _write_csv(
        conflict_rows,
        CONFLICT_COLUMNS,
        conflicts_csv_path,
        json_columns=frozenset({"values_by_source"}),
    )
    _write_csv(
        mention_rows,
        MENTION_COLUMNS,
        mentions_csv_path,
        json_columns=frozenset({"extracted_hints", "resolution_details"}),
    )

    dq_payload = _build_dq_report_payload(
        batch_id=batch_id,
        dq_summary=dq_summary,
        conflicts=conflict_rows,
        non_matched=non_matched_rows,
    )
    dq_json_path.write_text(
        json.dumps(dq_payload, ensure_ascii=False, indent=2, default=_json_default) + "\n",
        encoding="utf-8",
    )
    dq_md_path.write_text(_render_dq_markdown(dq_payload), encoding="utf-8")

    return {
        "authors_enriched_parquet": parquet_path,
        "authors_enriched_csv": enriched_csv_path,
        "author_conflicts_csv": conflicts_csv_path,
        "ingest_mentions_csv": mentions_csv_path,
        "dq_report_json": dq_json_path,
        "dq_report_md": dq_md_path,
    }
