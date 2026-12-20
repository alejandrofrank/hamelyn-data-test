"""Core data models for the author normalization and enrichment pipeline."""

from __future__ import annotations

from dataclasses import dataclass, field
import hashlib
import json
from typing import Any


def compute_payload_hash(payload: dict[str, Any]) -> str:
    """Compute a deterministic SHA-256 hex digest of a JSON-serializable payload."""
    canonical = json.dumps(
        payload,
        sort_keys=True,
        ensure_ascii=False,
        separators=(",", ":"),
        default=str,
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


@dataclass
class NormalizedMention:
    """A single raw seed row paired with its cleaned and normalized representations."""

    row_num: int
    raw_name: str
    cleaned_name: str
    query_name: str
    normalized_key: str
    token_count: int
    is_non_person: bool = False
    non_person_reason: str | None = None
    extracted_hints: dict[str, Any] = field(default_factory=dict)


@dataclass
class SourceObservation:
    """Structured evidence about an author retrieved from an external source."""

    source_name: str  # 'wikidata' | 'openlibrary' | 'wikipedia' | future 'gemini-N.n'
    source_entity_id: str
    source_url: str | None = None
    claimed_name: str | None = None
    claimed_aliases: list[str] = field(default_factory=list)
    birth_year: int | None = None
    death_year: int | None = None
    birth_date: str | None = None
    death_date: str | None = None
    nationality: str | None = None
    primary_language: str | None = None
    short_bio: str | None = None
    work_count: int | None = None
    external_ids: dict[str, str] = field(default_factory=dict)
    extra_data: dict[str, Any] = field(default_factory=dict)
    raw_payload: dict[str, Any] = field(default_factory=dict)
    payload_hash: str = ""

    def __post_init__(self) -> None:
        if not self.payload_hash:
            self.payload_hash = compute_payload_hash(self.raw_payload)


@dataclass
class CandidateSummary:
    """Compact summary of a candidate entity evaluated during disambiguation."""

    source_name: str
    entity_id: str
    label: str
    description: str | None = None
    score: float = 0.0
    sitelinks: int | None = None
    work_count: int | None = None

    def to_dict(self) -> dict[str, Any]:
        """Serialize the candidate summary to a JSON-compatible dictionary."""
        return {
            "source_name": self.source_name,
            "entity_id": self.entity_id,
            "label": self.label,
            "description": self.description,
            "score": self.score,
            "sitelinks": self.sitelinks,
            "work_count": self.work_count,
        }


@dataclass
class ResolutionDecision:
    """Outcome of resolving a normalized seed mention against external sources."""

    mention: NormalizedMention
    status: str  # 'matched' | 'ambiguous' | 'unresolved' | 'non_person'
    match_method: str
    confidence: float
    canonical_name: str | None = None
    aliases: list[str] = field(default_factory=list)
    normalized_keys: list[str] = field(default_factory=list)
    external_ids: dict[str, str] = field(default_factory=dict)
    observations: list[SourceObservation] = field(default_factory=list)
    candidates: list[CandidateSummary] = field(default_factory=list)
    matched_author_id: str | None = None
