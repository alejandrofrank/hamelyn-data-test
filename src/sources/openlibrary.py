"""Open Library API client for author search, detail retrieval, and observation building."""

from __future__ import annotations

import re
from typing import Any
from urllib.parse import unquote, urlsplit

from src.http_client import CachedHttpClient
from src.models import SourceObservation
from src.normalize import deduplicate_aliases
from src.sources._dates import parse_year_and_date

OPENLIBRARY_BASE_URL = "https://openlibrary.org"
_MAX_BIO_CHARS = 1000
_MAX_TOP_SUBJECTS = 15

# Markdown reference definitions like "[1]: https://en.wikipedia.org/..."
_MD_REF_DEF_RE = re.compile(r"(?m)^\s*\[\d+\]:\s*\S+.*$")
# Inline markdown links: [text](url) -> text
_MD_INLINE_LINK_RE = re.compile(r"\[([^\]]+)\]\([^)]+\)")
# Reference-style markdown links: [text][1] -> text
_MD_REF_LINK_RE = re.compile(r"\[([^\]]+)\]\[[^\]]*\]")
# Bold/italic wrappers around words: **text** or __text__
_MD_STRONG_RE = re.compile(r"(\*\*|__)(.+?)\1")
_WHITESPACE_RE = re.compile(r"\s+")

_WIKIPEDIA_HOST_RE = re.compile(r"^(?P<lang>[a-z]{2,3})\.wikipedia\.org$", re.IGNORECASE)


def normalize_olid(raw_id: str | None) -> str:
    """Normalize an Open Library author key/ID to bare ``OL...A`` form."""
    if not raw_id or not isinstance(raw_id, str):
        return ""
    cleaned = raw_id.strip()
    if cleaned.startswith("/authors/"):
        cleaned = cleaned[len("/authors/") :]
    elif cleaned.startswith("authors/"):
        cleaned = cleaned[len("authors/") :]
    cleaned = cleaned.strip("/")
    if cleaned.endswith(".json"):
        cleaned = cleaned[: -len(".json")]
    return cleaned


def clean_openlibrary_bio(raw_bio: Any, max_chars: int = _MAX_BIO_CHARS) -> str | None:
    """Extract and sanitize an Open Library author bio (string or ``{"value": ...}`` dict)."""
    if isinstance(raw_bio, dict):
        text = raw_bio.get("value")
    elif isinstance(raw_bio, str):
        text = raw_bio
    else:
        return None

    if not isinstance(text, str) or not text.strip():
        return None

    cleaned = _MD_REF_DEF_RE.sub("", text)
    cleaned = _MD_INLINE_LINK_RE.sub(r"\1", cleaned)
    cleaned = _MD_REF_LINK_RE.sub(r"\1", cleaned)
    cleaned = _MD_STRONG_RE.sub(r"\2", cleaned)
    cleaned = _WHITESPACE_RE.sub(" ", cleaned).strip()
    if not cleaned:
        return None

    if len(cleaned) <= max_chars:
        return cleaned

    truncated = cleaned[: max_chars - 3]
    # Prefer cutting at a sentence boundary near the end, otherwise at a word boundary.
    sentence_cut = max(truncated.rfind(". "), truncated.rfind("! "), truncated.rfind("? "))
    if sentence_cut >= int(max_chars * 0.6):
        return truncated[: sentence_cut + 1].strip()
    word_cut = truncated.rfind(" ")
    if word_cut >= int(max_chars * 0.5):
        truncated = truncated[:word_cut]
    return truncated.rstrip(" ,;:-") + "..."


def _extract_wikipedia_from_url(url: str | None) -> tuple[str, str] | None:
    """Parse ``(lang, title)`` from a Wikipedia article URL."""
    if not url or not isinstance(url, str):
        return None
    parts = urlsplit(url.strip())
    host_match = _WIKIPEDIA_HOST_RE.match(parts.netloc)
    if not host_match:
        return None
    path = parts.path or ""
    if "/wiki/" not in path:
        return None
    raw_title = path.split("/wiki/", 1)[1].strip("/")
    if not raw_title:
        return None
    lang = host_match.group("lang").lower()
    title = unquote(raw_title).replace("_", " ").strip()
    if not title:
        return None
    return lang, title


def _select_best_date(
    primary_raw: str | None,
    fallback_raw: str | None,
) -> tuple[int | None, str | None]:
    """Parse primary and fallback date strings, preferring fuller precision when years agree."""
    p_year, p_date = parse_year_and_date(primary_raw)
    f_year, f_date = parse_year_and_date(fallback_raw)

    if p_year is None:
        return f_year, f_date
    if f_year is None:
        return p_year, p_date
    if p_year == f_year and len(f_date or "") > len(p_date or ""):
        return f_year, f_date
    return p_year, p_date


class OpenLibraryClient:
    """Client for Open Library's Author Search and Author Detail JSON APIs."""

    def __init__(self, http_client: CachedHttpClient) -> None:
        self.http_client = http_client

    def search_authors(self, query: str, limit: int = 6) -> list[dict[str, Any]]:
        """Search Open Library authors via ``/search/authors.json``."""
        cleaned_query = (query or "").strip()
        if not cleaned_query or limit <= 0:
            return []

        payload = self.http_client.get_json(
            f"{OPENLIBRARY_BASE_URL}/search/authors.json",
            params={"q": cleaned_query, "limit": limit},
            cache_namespace="openlibrary",
        )
        if not isinstance(payload, dict):
            return []

        candidates: list[dict[str, Any]] = []
        for doc in payload.get("docs") or []:
            if not isinstance(doc, dict):
                continue
            olid = normalize_olid(doc.get("key"))
            if not olid:
                continue

            raw_work_count = doc.get("work_count")
            work_count = int(raw_work_count) if isinstance(raw_work_count, int) and raw_work_count >= 0 else None

            candidates.append(
                {
                    "key": olid,
                    "name": str(doc.get("name") or "").strip(),
                    "alternate_names": [
                        str(n).strip()
                        for n in (doc.get("alternate_names") or [])
                        if isinstance(n, str) and n.strip()
                    ],
                    "birth_date": doc.get("birth_date"),
                    "death_date": doc.get("death_date"),
                    "top_work": doc.get("top_work"),
                    "work_count": work_count,
                    "top_subjects": [
                        str(s).strip()
                        for s in (doc.get("top_subjects") or [])
                        if isinstance(s, str) and s.strip()
                    ],
                }
            )
        return candidates

    def fetch_author_detail(self, olid: str) -> dict[str, Any] | None:
        """Fetch an Open Library author JSON record, following a single redirect stub if present."""
        normalized_id = normalize_olid(olid)
        if not normalized_id:
            return None

        payload = self.http_client.get_json(
            f"{OPENLIBRARY_BASE_URL}/authors/{normalized_id}.json",
            cache_namespace="openlibrary",
        )
        if not isinstance(payload, dict):
            return None

        # Follow one Open Library merged-record redirect stub if encountered.
        type_obj = payload.get("type")
        if (
            isinstance(type_obj, dict)
            and type_obj.get("key") == "/type/redirect"
            and isinstance(payload.get("location"), str)
        ):
            target_id = normalize_olid(payload["location"])
            if target_id and target_id != normalized_id:
                redirected = self.http_client.get_json(
                    f"{OPENLIBRARY_BASE_URL}/authors/{target_id}.json",
                    cache_namespace="openlibrary",
                )
                if isinstance(redirected, dict):
                    return redirected

        return payload

    def build_observation(
        self,
        detail: dict[str, Any] | None,
        search_doc: dict[str, Any] | None = None,
    ) -> SourceObservation | None:
        """Combine Open Library detail JSON and optional search doc into a ``SourceObservation``."""
        detail_dict = detail if isinstance(detail, dict) and detail else None
        search_dict = search_doc if isinstance(search_doc, dict) and search_doc else None
        if detail_dict is None and search_dict is None:
            return None

        olid = normalize_olid(
            (detail_dict or {}).get("key") or (search_dict or {}).get("key")
        )
        if not olid:
            return None

        claimed_name_raw = (
            (detail_dict or {}).get("name")
            or (detail_dict or {}).get("personal_name")
            or (search_dict or {}).get("name")
        )
        claimed_name = str(claimed_name_raw).strip() if isinstance(claimed_name_raw, str) and claimed_name_raw.strip() else None

        alias_pool: list[str] = []
        if claimed_name:
            alias_pool.append(claimed_name)
        if detail_dict:
            for field_name in ("personal_name", "fuller_name"):
                val = detail_dict.get(field_name)
                if isinstance(val, str) and val.strip():
                    alias_pool.append(val.strip())
            for alt in detail_dict.get("alternate_names") or []:
                if isinstance(alt, str) and alt.strip():
                    alias_pool.append(alt.strip())
        if search_dict:
            s_name = search_dict.get("name")
            if isinstance(s_name, str) and s_name.strip():
                alias_pool.append(s_name.strip())
            for alt in search_dict.get("alternate_names") or []:
                if isinstance(alt, str) and alt.strip():
                    alias_pool.append(alt.strip())

        claimed_aliases, _ = deduplicate_aliases(alias_pool)

        detail_birth_raw = (detail_dict or {}).get("birth_date")
        search_birth_raw = (search_dict or {}).get("birth_date")
        detail_death_raw = (detail_dict or {}).get("death_date")
        search_death_raw = (search_dict or {}).get("death_date")

        birth_year, birth_date = _select_best_date(detail_birth_raw, search_birth_raw)
        death_year, death_date = _select_best_date(detail_death_raw, search_death_raw)

        short_bio = clean_openlibrary_bio((detail_dict or {}).get("bio"))

        work_count: int | None = None
        if search_dict is not None and isinstance(search_dict.get("work_count"), int):
            if search_dict["work_count"] >= 0:
                work_count = search_dict["work_count"]

        external_ids: dict[str, str] = {"openlibrary": olid}
        remote_ids = (detail_dict or {}).get("remote_ids")
        cleaned_remote_ids: dict[str, str] = {}
        if isinstance(remote_ids, dict):
            for key, raw_val in remote_ids.items():
                if not isinstance(raw_val, str) or not raw_val.strip():
                    continue
                val = raw_val.strip()
                cleaned_remote_ids[str(key)] = val

            if "wikidata" in cleaned_remote_ids:
                external_ids["wikidata"] = cleaned_remote_ids["wikidata"].upper()
            if "viaf" in cleaned_remote_ids:
                external_ids["viaf"] = cleaned_remote_ids["viaf"]
            if "isni" in cleaned_remote_ids:
                cleaned_isni = re.sub(r"\s+", "", cleaned_remote_ids["isni"])
                if cleaned_isni:
                    external_ids["isni"] = cleaned_isni

        wikipedia_url = (detail_dict or {}).get("wikipedia")
        wiki_parsed = _extract_wikipedia_from_url(wikipedia_url if isinstance(wikipedia_url, str) else None)
        if wiki_parsed is None and detail_dict:
            for link in detail_dict.get("links") or []:
                if isinstance(link, dict) and isinstance(link.get("url"), str):
                    wiki_parsed = _extract_wikipedia_from_url(link["url"])
                    if wiki_parsed is not None:
                        wikipedia_url = link["url"]
                        break

        if wiki_parsed is not None:
            wiki_lang, wiki_title = wiki_parsed
            if wiki_lang in {"en", "es"}:
                external_ids[f"wikipedia_{wiki_lang}"] = wiki_title

        top_subjects_raw = (search_dict or {}).get("top_subjects") or []
        top_subjects = [
            str(s).strip()
            for s in top_subjects_raw
            if isinstance(s, str) and s.strip()
        ][:_MAX_TOP_SUBJECTS]

        extra_data: dict[str, Any] = {
            "top_work": (search_dict or {}).get("top_work"),
            "top_subjects": top_subjects,
            "personal_name": (detail_dict or {}).get("personal_name"),
            "fuller_name": (detail_dict or {}).get("fuller_name"),
            "wikipedia_url": wikipedia_url if isinstance(wikipedia_url, str) else None,
            "remote_ids": cleaned_remote_ids,
            "raw_birth_date": detail_birth_raw or search_birth_raw,
            "raw_death_date": detail_death_raw or search_death_raw,
        }

        raw_payload: dict[str, Any] = {}
        if detail_dict is not None:
            raw_payload["detail"] = detail_dict
        if search_dict is not None:
            raw_payload["search_doc"] = search_dict

        return SourceObservation(
            source_name="openlibrary",
            source_entity_id=olid,
            source_url=f"{OPENLIBRARY_BASE_URL}/authors/{olid}",
            claimed_name=claimed_name,
            claimed_aliases=claimed_aliases,
            birth_year=birth_year,
            death_year=death_year,
            birth_date=birth_date,
            death_date=death_date,
            nationality=None,
            primary_language=None,
            short_bio=short_bio,
            work_count=work_count,
            external_ids=external_ids,
            extra_data=extra_data,
            raw_payload=raw_payload,
        )
