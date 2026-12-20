"""Deterministic N-source majority-voting reconciliation engine.

Pure Python with zero database or network dependencies. Reconciles structured
``SourceObservation`` records from Wikidata, Open Library, Wikipedia, and any
future model/source (e.g., ``gemini-2.5-pro``) into a single ``ReconciledAuthor``
snapshot with full field-level provenance and explicit conflict accounting.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
import re
from typing import Any

from src.models import SourceObservation
from src.normalize import deduplicate_aliases, fold_key

BIO_SOURCE_PRIORITY: tuple[str, ...] = ("wikipedia", "openlibrary", "wikidata")

# Canonical country / nationality mapping keyed by fold_key(raw_value).
# Eliminates false conflicts caused by official state names, historical polities,
# abbreviations, or demonyms across Wikidata, Wikipedia, and Open Library.
COUNTRY_CANONICAL_MAP: dict[str, str] = {
    # United States
    "united states": "United States",
    "united states of america": "United States",
    "usa": "United States",
    "u s a": "United States",
    "us": "United States",
    "u s": "United States",
    "american": "United States",
    "estados unidos": "United States",
    "estados unidos de america": "United States",
    # United Kingdom
    "united kingdom": "United Kingdom",
    "united kingdom of great britain and northern ireland": "United Kingdom",
    "united kingdom of great britain and ireland": "United Kingdom",
    "kingdom of great britain": "United Kingdom",
    "great britain": "United Kingdom",
    "britain": "United Kingdom",
    "uk": "United Kingdom",
    "u k": "United Kingdom",
    "england": "United Kingdom",
    "kingdom of england": "United Kingdom",
    "scotland": "United Kingdom",
    "kingdom of scotland": "United Kingdom",
    "wales": "United Kingdom",
    "northern ireland": "United Kingdom",
    "british": "United Kingdom",
    "english": "United Kingdom",
    "scottish": "United Kingdom",
    "welsh": "United Kingdom",
    "northern irish": "United Kingdom",
    "reino unido": "United Kingdom",
    "inglaterra": "United Kingdom",
    "escocia": "United Kingdom",
    "gales": "United Kingdom",
    # Russia / Soviet Union / Russian Empire
    "russia": "Russia",
    "russian federation": "Russia",
    "russian empire": "Russia",
    "soviet union": "Russia",
    "union of soviet socialist republics": "Russia",
    "ussr": "Russia",
    "u s s r": "Russia",
    "russian soviet federative socialist republic": "Russia",
    "rsfsr": "Russia",
    "tsardom of russia": "Russia",
    "russian": "Russia",
    "soviet": "Russia",
    "rusia": "Russia",
    # Spain
    "spain": "Spain",
    "kingdom of spain": "Spain",
    "spanish empire": "Spain",
    "second spanish republic": "Spain",
    "first spanish republic": "Spain",
    "francoist spain": "Spain",
    "restoration spain": "Spain",
    "spanish": "Spain",
    "espana": "Spain",
    "reino de espana": "Spain",
    # France
    "france": "France",
    "french republic": "France",
    "french third republic": "France",
    "french fourth republic": "France",
    "french fifth republic": "France",
    "kingdom of france": "France",
    "first french empire": "France",
    "second french empire": "France",
    "french": "France",
    "francia": "France",
    # Germany
    "germany": "Germany",
    "federal republic of germany": "Germany",
    "west germany": "Germany",
    "east germany": "Germany",
    "german democratic republic": "Germany",
    "german empire": "Germany",
    "weimar republic": "Germany",
    "nazi germany": "Germany",
    "german confederation": "Germany",
    "kingdom of prussia": "Germany",
    "prussia": "Germany",
    "holy roman empire": "Germany",
    "german": "Germany",
    "alemania": "Germany",
    # Italy
    "italy": "Italy",
    "italian republic": "Italy",
    "kingdom of italy": "Italy",
    "italian": "Italy",
    "italia": "Italy",
    # Ireland
    "ireland": "Ireland",
    "republic of ireland": "Ireland",
    "irish free state": "Ireland",
    "eire": "Ireland",
    "irish": "Ireland",
    "irlanda": "Ireland",
    # Latin America & Iberia
    "argentina": "Argentina",
    "argentine republic": "Argentina",
    "argentine": "Argentina",
    "argentinian": "Argentina",
    "chile": "Chile",
    "republic of chile": "Chile",
    "chilean": "Chile",
    "colombia": "Colombia",
    "republic of colombia": "Colombia",
    "colombian": "Colombia",
    "mexico": "Mexico",
    "united mexican states": "Mexico",
    "mexican": "Mexico",
    "peru": "Peru",
    "republic of peru": "Peru",
    "peruvian": "Peru",
    "cuba": "Cuba",
    "republic of cuba": "Cuba",
    "cuban": "Cuba",
    "uruguay": "Uruguay",
    "oriental republic of uruguay": "Uruguay",
    "uruguayan": "Uruguay",
    "venezuela": "Venezuela",
    "bolivarian republic of venezuela": "Venezuela",
    "venezuelan": "Venezuela",
    "guatemala": "Guatemala",
    "guatemalan": "Guatemala",
    "nicaragua": "Nicaragua",
    "nicaraguan": "Nicaragua",
    "ecuador": "Ecuador",
    "ecuadorian": "Ecuador",
    "bolivia": "Bolivia",
    "bolivian": "Bolivia",
    "paraguay": "Paraguay",
    "paraguayan": "Paraguay",
    "dominican republic": "Dominican Republic",
    "dominican": "Dominican Republic",
    "puerto rico": "Puerto Rico",
    "puerto rican": "Puerto Rico",
    "costa rica": "Costa Rica",
    "costa rican": "Costa Rica",
    "panama": "Panama",
    "panamanian": "Panama",
    "honduras": "Honduras",
    "honduran": "Honduras",
    "el salvador": "El Salvador",
    "salvadoran": "El Salvador",
    "brazil": "Brazil",
    "brasil": "Brazil",
    "federative republic of brazil": "Brazil",
    "empire of brazil": "Brazil",
    "brazilian": "Brazil",
    "portugal": "Portugal",
    "portuguese republic": "Portugal",
    "kingdom of portugal": "Portugal",
    "portuguese": "Portugal",
    # Other Europe
    "austria": "Austria",
    "republic of austria": "Austria",
    "austrian empire": "Austria",
    "austria hungary": "Austria-Hungary",
    "austro hungarian empire": "Austria-Hungary",
    "austrian": "Austria",
    "switzerland": "Switzerland",
    "swiss confederation": "Switzerland",
    "swiss": "Switzerland",
    "suiza": "Switzerland",
    "netherlands": "Netherlands",
    "the netherlands": "Netherlands",
    "kingdom of the netherlands": "Netherlands",
    "holland": "Netherlands",
    "dutch": "Netherlands",
    "paises bajos": "Netherlands",
    "belgium": "Belgium",
    "kingdom of belgium": "Belgium",
    "belgian": "Belgium",
    "belgica": "Belgium",
    "poland": "Poland",
    "republic of poland": "Poland",
    "polish people's republic": "Poland",
    "polish people s republic": "Poland",
    "polish peoples republic": "Poland",
    "second polish republic": "Poland",
    "polish": "Poland",
    "polonia": "Poland",
    "czech republic": "Czech Republic",
    "czechia": "Czech Republic",
    "czech": "Czech Republic",
    "czechoslovakia": "Czechoslovakia",
    "sweden": "Sweden",
    "kingdom of sweden": "Sweden",
    "swedish": "Sweden",
    "suecia": "Sweden",
    "norway": "Norway",
    "kingdom of norway": "Norway",
    "norwegian": "Norway",
    "noruega": "Norway",
    "denmark": "Denmark",
    "kingdom of denmark": "Denmark",
    "danish": "Denmark",
    "dinamarca": "Denmark",
    "finland": "Finland",
    "republic of finland": "Finland",
    "finnish": "Finland",
    "iceland": "Iceland",
    "icelandic": "Iceland",
    "greece": "Greece",
    "hellenic republic": "Greece",
    "kingdom of greece": "Greece",
    "ancient greece": "Greece",
    "greek": "Greece",
    "grecia": "Greece",
    "hungary": "Hungary",
    "kingdom of hungary": "Hungary",
    "hungarian": "Hungary",
    "romania": "Romania",
    "romanian": "Romania",
    "bulgaria": "Bulgaria",
    "bulgarian": "Bulgaria",
    "serbia": "Serbia",
    "serbian": "Serbia",
    "croatia": "Croatia",
    "croatian": "Croatia",
    "albania": "Albania",
    "albanian": "Albania",
    "ukraine": "Ukraine",
    "ukrainian": "Ukraine",
    "belarus": "Belarus",
    "belarusian": "Belarus",
    "turkey": "Turkey",
    "turkiye": "Turkey",
    "republic of turkey": "Turkey",
    "ottoman empire": "Turkey",
    "turkish": "Turkey",
    # Asia, Middle East, Africa, Oceania, North America
    "canada": "Canada",
    "canadian": "Canada",
    "australia": "Australia",
    "commonwealth of australia": "Australia",
    "australian": "Australia",
    "new zealand": "New Zealand",
    "new zealander": "New Zealand",
    "japan": "Japan",
    "empire of japan": "Japan",
    "japanese": "Japan",
    "japon": "Japan",
    "china": "China",
    "people's republic of china": "China",
    "peoples republic of china": "China",
    "qing dynasty": "China",
    "chinese": "China",
    "taiwan": "Taiwan",
    "republic of china": "Taiwan",
    "taiwanese": "Taiwan",
    "south korea": "South Korea",
    "republic of korea": "South Korea",
    "south korean": "South Korea",
    "korea": "Korea",
    "korean": "Korea",
    "india": "India",
    "republic of india": "India",
    "british raj": "India",
    "british india": "India",
    "indian": "India",
    "pakistan": "Pakistan",
    "pakistani": "Pakistan",
    "vietnam": "Vietnam",
    "socialist republic of vietnam": "Vietnam",
    "vietnamese": "Vietnam",
    "iran": "Iran",
    "islamic republic of iran": "Iran",
    "persia": "Iran",
    "iranian": "Iran",
    "persian": "Iran",
    "israel": "Israel",
    "state of israel": "Israel",
    "israeli": "Israel",
    "lebanon": "Lebanon",
    "lebanese": "Lebanon",
    "egypt": "Egypt",
    "arab republic of egypt": "Egypt",
    "egyptian": "Egypt",
    "morocco": "Morocco",
    "moroccan": "Morocco",
    "algeria": "Algeria",
    "algerian": "Algeria",
    "south africa": "South Africa",
    "republic of south africa": "South Africa",
    "south african": "South Africa",
    "nigeria": "Nigeria",
    "nigerian": "Nigeria",
    "kenya": "Kenya",
    "kenyan": "Kenya",
    "senegal": "Senegal",
    "senegalese": "Senegal",
    "ghana": "Ghana",
    "ghanaian": "Ghana",
    "zimbabwe": "Zimbabwe",
    "zimbabwean": "Zimbabwe",
    "ancient rome": "Ancient Rome",
    "roman republic": "Ancient Rome",
    "roman empire": "Ancient Rome",
}

LANGUAGE_CANONICAL_MAP: dict[str, str] = {
    "spanish": "Spanish",
    "castilian": "Spanish",
    "castilian spanish": "Spanish",
    "castellano": "Spanish",
    "espanol": "Spanish",
    "es": "Spanish",
    "spa": "Spanish",
    "english": "English",
    "british english": "English",
    "american english": "English",
    "modern english": "English",
    "early modern english": "English",
    "en": "English",
    "eng": "English",
    "french": "French",
    "middle french": "French",
    "old french": "French",
    "frances": "French",
    "fr": "French",
    "fra": "French",
    "fre": "French",
    "german": "German",
    "standard german": "German",
    "high german": "German",
    "aleman": "German",
    "de": "German",
    "deu": "German",
    "ger": "German",
    "italian": "Italian",
    "italiano": "Italian",
    "it": "Italian",
    "ita": "Italian",
    "portuguese": "Portuguese",
    "brazilian portuguese": "Portuguese",
    "european portuguese": "Portuguese",
    "portugues": "Portuguese",
    "pt": "Portuguese",
    "por": "Portuguese",
    "russian": "Russian",
    "ruso": "Russian",
    "ru": "Russian",
    "rus": "Russian",
    "japanese": "Japanese",
    "japones": "Japanese",
    "ja": "Japanese",
    "jpn": "Japanese",
    "chinese": "Chinese",
    "mandarin": "Chinese",
    "mandarin chinese": "Chinese",
    "standard chinese": "Chinese",
    "classical chinese": "Chinese",
    "zh": "Chinese",
    "zho": "Chinese",
    "chi": "Chinese",
    "catalan": "Catalan",
    "valencian": "Catalan",
    "ca": "Catalan",
    "cat": "Catalan",
    "galician": "Galician",
    "gl": "Galician",
    "glg": "Galician",
    "basque": "Basque",
    "euskara": "Basque",
    "eu": "Basque",
    "eus": "Basque",
    "baq": "Basque",
    "arabic": "Arabic",
    "modern standard arabic": "Arabic",
    "classical arabic": "Arabic",
    "ar": "Arabic",
    "ara": "Arabic",
    "greek": "Greek",
    "modern greek": "Greek",
    "el": "Greek",
    "ell": "Greek",
    "gre": "Greek",
    "ancient greek": "Ancient Greek",
    "grc": "Ancient Greek",
    "latin": "Latin",
    "classical latin": "Latin",
    "medieval latin": "Latin",
    "la": "Latin",
    "lat": "Latin",
    "polish": "Polish",
    "pl": "Polish",
    "pol": "Polish",
    "czech": "Czech",
    "cs": "Czech",
    "ces": "Czech",
    "cze": "Czech",
    "dutch": "Dutch",
    "flemish": "Dutch",
    "nl": "Dutch",
    "nld": "Dutch",
    "dut": "Dutch",
    "swedish": "Swedish",
    "sv": "Swedish",
    "swe": "Swedish",
    "norwegian": "Norwegian",
    "norwegian bokmal": "Norwegian",
    "bokmal": "Norwegian",
    "nynorsk": "Norwegian",
    "no": "Norwegian",
    "nor": "Norwegian",
    "nb": "Norwegian",
    "nn": "Norwegian",
    "danish": "Danish",
    "da": "Danish",
    "dan": "Danish",
    "finnish": "Finnish",
    "fi": "Finnish",
    "fin": "Finnish",
    "icelandic": "Icelandic",
    "is": "Icelandic",
    "isl": "Icelandic",
    "ice": "Icelandic",
    "irish": "Irish",
    "irish gaelic": "Irish",
    "ga": "Irish",
    "gle": "Irish",
    "hungarian": "Hungarian",
    "hu": "Hungarian",
    "hun": "Hungarian",
    "romanian": "Romanian",
    "ro": "Romanian",
    "ron": "Romanian",
    "rum": "Romanian",
    "turkish": "Turkish",
    "ottoman turkish": "Turkish",
    "tr": "Turkish",
    "tur": "Turkish",
    "persian": "Persian",
    "farsi": "Persian",
    "fa": "Persian",
    "fas": "Persian",
    "per": "Persian",
    "hebrew": "Hebrew",
    "modern hebrew": "Hebrew",
    "he": "Hebrew",
    "heb": "Hebrew",
    "yiddish": "Yiddish",
    "yi": "Yiddish",
    "yid": "Yiddish",
    "hindi": "Hindi",
    "hi": "Hindi",
    "hin": "Hindi",
    "bengali": "Bengali",
    "bangla": "Bengali",
    "bn": "Bengali",
    "ben": "Bengali",
    "urdu": "Urdu",
    "ur": "Urdu",
    "urd": "Urdu",
    "korean": "Korean",
    "ko": "Korean",
    "kor": "Korean",
    "vietnamese": "Vietnamese",
    "vi": "Vietnamese",
    "vie": "Vietnamese",
    "ukrainian": "Ukrainian",
    "uk": "Ukrainian",
    "ukr": "Ukrainian",
    "serbian": "Serbian",
    "sr": "Serbian",
    "srp": "Serbian",
    "croatian": "Croatian",
    "hr": "Croatian",
    "hrv": "Croatian",
    "serbo croatian": "Serbo-Croatian",
    "bulgarian": "Bulgarian",
    "bg": "Bulgarian",
    "bul": "Bulgarian",
    "albanian": "Albanian",
    "sq": "Albanian",
    "sqi": "Albanian",
    "alb": "Albanian",
    "swahili": "Swahili",
    "sw": "Swahili",
    "swa": "Swahili",
    "kikuyu": "Kikuyu",
    "gikuyu": "Kikuyu",
    "sanskrit": "Sanskrit",
    "sa": "Sanskrit",
    "san": "Sanskrit",
}

_DATE_FULL_RE = re.compile(r"^(?P<sign>[+-])?(?P<year>\d{1,4})-(?P<month>\d{2})-(?P<day>\d{2})(?:[T ].*)?$")
_DATE_MONTH_RE = re.compile(r"^(?P<sign>[+-])?(?P<year>\d{1,4})-(?P<month>\d{2})$")
_DATE_YEAR_RE = re.compile(r"^(?P<sign>[+-])?(?P<year>\d{1,4})$")
_WHITESPACE_RE = re.compile(r"\s+")


@dataclass
class ReconciledAuthor:
    """Consolidated, majority-voted author record persisted to ``authors_enriched``."""

    author_id: str
    canonical_name: str
    aliases: list[str]
    birth_year: int | None
    death_year: int | None
    birth_date: str | None
    death_date: str | None
    nationality: str | None
    primary_language: str | None
    short_bio: str | None
    work_count: int | None
    external_ids: dict[str, str]
    extra_data_by_source: dict[str, Any]
    field_provenance: dict[str, Any]
    conflicts: dict[str, Any]
    has_conflicts: bool
    sources: list[str]
    source_count: int
    enriched_by: str = "majority_vote_v1"
    source_hashes_used: list[str] = field(default_factory=list)


def canonicalize_country(value: str | None) -> str | None:
    """Canonicalize country or nationality names for fair cross-source voting."""
    if value is None:
        return None
    cleaned = _WHITESPACE_RE.sub(" ", str(value)).strip()
    if not cleaned:
        return None
    key = fold_key(cleaned)
    if not key:
        return None
    return COUNTRY_CANONICAL_MAP.get(key, cleaned)


def canonicalize_language(value: str | None) -> str | None:
    """Canonicalize language names or ISO codes for fair cross-source voting."""
    if value is None:
        return None
    cleaned = _WHITESPACE_RE.sub(" ", str(value)).strip()
    if not cleaned:
        return None
    key = fold_key(cleaned)
    if not key:
        return None
    return LANGUAGE_CANONICAL_MAP.get(key, cleaned)


def _normalize_iso_date(date_str: str | None) -> str | None:
    """Normalize an ISO-like date string, stripping leading '+' and zeroed '-00' parts."""
    if date_str is None:
        return None
    cleaned = str(date_str).strip()
    if not cleaned:
        return None

    match = _DATE_FULL_RE.match(cleaned)
    if match:
        sign = "-" if match.group("sign") == "-" else ""
        year = match.group("year")
        month = match.group("month")
        day = match.group("day")
        if month == "00":
            return f"{sign}{year}"
        if day == "00":
            return f"{sign}{year}-{month}"
        return f"{sign}{year}-{month}-{day}"

    match = _DATE_MONTH_RE.match(cleaned)
    if match:
        sign = "-" if match.group("sign") == "-" else ""
        year = match.group("year")
        month = match.group("month")
        if month == "00":
            return f"{sign}{year}"
        return f"{sign}{year}-{month}"

    match = _DATE_YEAR_RE.match(cleaned)
    if match:
        sign = "-" if match.group("sign") == "-" else ""
        year = match.group("year")
        return f"{sign}{year}"

    return cleaned


def _date_precision(d: str | None) -> int:
    """Return ISO date precision: 3 (YYYY-MM-DD), 2 (YYYY-MM), 1 (YYYY), or 0 (missing/other)."""
    normalized = _normalize_iso_date(d)
    if not normalized:
        return 0
    if _DATE_FULL_RE.match(normalized):
        return 3
    if _DATE_MONTH_RE.match(normalized):
        return 2
    if _DATE_YEAR_RE.match(normalized):
        return 1
    return 0


def _extract_year_from_date(d: str | None) -> int | None:
    """Extract the signed integer year from an ISO-like date string, if parseable."""
    normalized = _normalize_iso_date(d)
    if not normalized:
        return None
    for pattern in (_DATE_FULL_RE, _DATE_MONTH_RE, _DATE_YEAR_RE):
        match = pattern.match(normalized)
        if match:
            year_int = int(match.group("year"))
            return -year_int if match.group("sign") == "-" else year_int
    return None


def _is_missing(value: Any) -> bool:
    """Return True if a field value is None or blank whitespace (0 is NOT missing)."""
    if value is None:
        return True
    if isinstance(value, str):
        return not value.strip()
    return False


def _display_casing_rank(text: str) -> tuple[int, int, str]:
    """Rank display strings inside a single normalized group (higher is better)."""
    letters = [ch for ch in text if ch.isalpha()]
    if not letters:
        return (0, 0, text)
    has_upper = any(ch.isupper() for ch in letters)
    has_lower = any(ch.islower() for ch in letters)
    if has_upper and has_lower:
        case_score = 3
    elif len(letters) == 1 and has_upper:
        case_score = 2
    elif not has_upper:
        case_score = 1
    else:
        case_score = 0  # ALL CAPS
    non_ascii = sum(1 for ch in letters if ord(ch) > 127)
    return (case_score, non_ascii, text)


def _pick_best_display(candidates: list[Any]) -> Any:
    """Choose the best deterministic display value from a list of equivalent values."""
    if not candidates:
        return None
    first = candidates[0]
    if not isinstance(first, str):
        return first
    # Prefer the most frequent display spelling, breaking ties by display casing quality.
    counts: dict[str, int] = {}
    for item in candidates:
        s = str(item)
        counts[s] = counts.get(s, 0) + 1
    return max(
        counts.keys(),
        key=lambda val: (counts[val], _display_casing_rank(val)),
    )


def vote_scalar(
    values_by_source: dict[str, Any],
    normalizer: Callable[[Any], Any] | None = None,
) -> tuple[Any | None, dict[str, Any], dict[str, Any] | None]:
    """Run deterministic N-source majority voting on a scalar field.

    Returns ``(winning_value, provenance_dict, conflict_entry_or_none)``.
    - 0 non-null sources -> ``(None, {"status": "missing", "sources": []}, None)``.
    - 1 distinct value across 1 source -> ``status="single_source"``, no conflict.
    - 1 distinct value across >=2 sources -> ``status="unanimous"``, no conflict.
    - >=2 distinct values with a strict winner (top votes > runner-up votes) ->
      ``status="majority"`` and ``conflict["outcome"] == "majority_resolved"``.
    - >=2 distinct values with a tie for first -> ``winning_value=None``,
      ``status="conflict_tie"``, and ``conflict["outcome"] == "conflict_tie"``.
    """
    non_null_raw: dict[str, Any] = {}
    groups: dict[Any, dict[str, Any]] = {}

    for source in sorted(values_by_source.keys()):
        raw_val = values_by_source[source]
        if _is_missing(raw_val):
            continue

        cleaned_raw = raw_val.strip() if isinstance(raw_val, str) else raw_val
        norm_val = normalizer(cleaned_raw) if normalizer is not None else cleaned_raw
        if _is_missing(norm_val):
            continue

        if isinstance(norm_val, str):
            norm_str = norm_val.strip()
            group_key: Any = norm_str.casefold()
            # If the normalizer explicitly canonicalized to a different token (e.g.
            # "USA" -> "United States"), keep the canonical string; if it only changed
            # casing (e.g. "chile" -> "Chile" or str.lower("Chile") -> "chile"), pick
            # whichever form has higher display-casing quality.
            if isinstance(cleaned_raw, str) and norm_str.casefold() == cleaned_raw.casefold():
                display_candidate: Any = (
                    norm_str
                    if _display_casing_rank(norm_str) >= _display_casing_rank(cleaned_raw)
                    else cleaned_raw
                )
            else:
                display_candidate = norm_str
        else:
            group_key = norm_val
            display_candidate = norm_val

        non_null_raw[source] = cleaned_raw
        bucket = groups.get(group_key)
        if bucket is None:
            groups[group_key] = {
                "sources": [source],
                "displays": [display_candidate],
            }
        else:
            bucket["sources"].append(source)
            bucket["displays"].append(display_candidate)

    if not groups:
        return None, {"status": "missing", "sources": []}, None

    if len(groups) == 1:
        only_bucket = next(iter(groups.values()))
        sources = sorted(only_bucket["sources"])
        winning_value = _pick_best_display(only_bucket["displays"])
        status = "single_source" if len(sources) == 1 else "unanimous"
        return winning_value, {"status": status, "sources": sources}, None

    ranked = sorted(
        groups.values(),
        key=lambda b: (-len(b["sources"]), sorted(b["sources"])),
    )
    top_bucket = ranked[0]
    second_bucket = ranked[1]

    if len(top_bucket["sources"]) > len(second_bucket["sources"]):
        winning_value = _pick_best_display(top_bucket["displays"])
        top_sources = sorted(top_bucket["sources"])
        other_sources = sorted(
            src for bucket in ranked[1:] for src in bucket["sources"]
        )
        provenance = {
            "status": "majority",
            "sources": top_sources,
            "dissenting_sources": other_sources,
        }
        conflict_entry = {
            "outcome": "majority_resolved",
            "winning_value": winning_value,
            "values_by_source": non_null_raw,
            "distinct_value_count": len(groups),
        }
        return winning_value, provenance, conflict_entry

    all_sources = sorted(non_null_raw.keys())
    provenance = {
        "status": "conflict_tie",
        "sources": all_sources,
    }
    conflict_entry = {
        "outcome": "conflict_tie",
        "winning_value": None,
        "values_by_source": non_null_raw,
        "distinct_value_count": len(groups),
    }
    return None, provenance, conflict_entry


def reconcile_date_pair(
    years_by_source: dict[str, int | None],
    dates_by_source: dict[str, str | None],
) -> tuple[
    int | None,
    str | None,
    dict[str, Any],
    dict[str, Any],
    dict[str, Any] | None,
    dict[str, Any] | None,
]:
    """Reconcile a ``(year, date)`` pair with precision-aware conflict detection.

    1. Vote on integer year first (inferring year from date string if a source omitted year).
    2. If the year is missing or tied, ``winning_date`` is ``None`` without logging a
       duplicate conflict on the date field.
    3. If a year won, filter date strings to sources agreeing with ``winning_year`` and
       select the highest available ISO precision (``YYYY-MM-DD`` > ``YYYY-MM`` > ``YYYY``).
       Coarser precision (e.g. ``1909`` alongside ``1909-08-08``) is NOT a conflict;
       disagreement at the same highest precision runs ``vote_scalar`` and logs a
       date-level conflict on tie or minority dissent while preserving ``winning_year``.
    """
    all_sources = sorted(set(years_by_source.keys()) | set(dates_by_source.keys()))
    normalized_dates: dict[str, str | None] = {
        src: _normalize_iso_date(dates_by_source.get(src)) for src in all_sources
    }
    effective_years: dict[str, int | None] = {}
    for src in all_sources:
        yr = years_by_source.get(src)
        if yr is not None:
            effective_years[src] = int(yr)
        else:
            effective_years[src] = _extract_year_from_date(normalized_dates[src])

    winning_year, year_prov, year_conflict = vote_scalar(effective_years)

    if winning_year is None:
        if year_conflict is not None:
            date_prov: dict[str, Any] = {
                "status": "conflict_tie_year",
                "sources": list(year_prov["sources"]),
            }
        else:
            date_prov = {"status": "missing", "sources": []}
        return None, None, year_prov, date_prov, year_conflict, None

    # Gather date strings from sources agreeing with winning_year.
    eligible_by_precision: dict[int, dict[str, str]] = {3: {}, 2: {}, 1: {}}
    for src in all_sources:
        if effective_years.get(src) != winning_year:
            continue
        date_val = normalized_dates.get(src)
        if not date_val:
            continue
        parsed_year = _extract_year_from_date(date_val)
        if parsed_year is not None and parsed_year != winning_year:
            continue
        prec = _date_precision(date_val)
        if prec in eligible_by_precision:
            eligible_by_precision[prec][src] = date_val

    for precision in (3, 2, 1):
        candidates = eligible_by_precision[precision]
        if not candidates:
            continue
        winning_date, date_prov, date_conflict = vote_scalar(candidates)
        coarser_sources = sorted(
            src
            for lower_prec in range(1, precision)
            for src in eligible_by_precision[lower_prec].keys()
        )
        date_prov["precision"] = precision
        if coarser_sources:
            date_prov["coarser_sources"] = coarser_sources
        return (
            winning_year,
            winning_date,
            year_prov,
            date_prov,
            year_conflict,
            date_conflict,
        )

    return (
        winning_year,
        None,
        year_prov,
        {"status": "missing", "sources": []},
        year_conflict,
        None,
    )


def select_short_bio(
    bios_by_source: dict[str, str | None],
    priority: Sequence[str] = BIO_SOURCE_PRIORITY,
) -> tuple[str | None, dict[str, Any]]:
    """Select the cleanest biographical summary by source prose quality priority."""
    available: dict[str, str] = {}
    for src, bio in bios_by_source.items():
        if bio is None:
            continue
        cleaned = _WHITESPACE_RE.sub(" ", str(bio)).strip()
        if cleaned:
            available[src] = cleaned

    if not available:
        return None, {"status": "missing", "sources": [], "available_sources": []}

    chosen_source: str | None = None
    for preferred in priority:
        if preferred in available:
            chosen_source = preferred
            break
    if chosen_source is None:
        chosen_source = sorted(available.keys())[0]

    provenance = {
        "status": "selected",
        "sources": [chosen_source],
        "available_sources": sorted(available.keys()),
    }
    return available[chosen_source], provenance


def needs_reconciliation(
    existing_hashes: Sequence[str] | None,
    new_hashes: Sequence[str],
) -> bool:
    """Return True if an author has never been reconciled or any source hash changed."""
    if existing_hashes is None:
        return True
    return sorted(existing_hashes) != sorted(new_hashes)


def reconcile_author(
    author_id: str,
    canonical_name: str,
    aliases: list[str],
    external_ids: dict[str, str],
    observations: list[SourceObservation],
    enriched_by: str = "majority_vote_v1",
) -> ReconciledAuthor:
    """Reconcile all latest source observations for one author into a ``ReconciledAuthor``."""
    # Guarantee at most one vote per source_name (keeping the latest observation in order).
    obs_by_source: dict[str, SourceObservation] = {}
    for obs in observations:
        obs_by_source[obs.source_name] = obs

    sources = sorted(obs_by_source.keys())
    source_hashes_used = sorted(
        obs_by_source[src].payload_hash
        for src in sources
        if obs_by_source[src].payload_hash
    )

    # Merge aliases while avoiding inserting canonical_name unless already passed in aliases.
    canonical_key = fold_key(canonical_name)
    alias_candidates: list[str] = list(aliases)
    for src in sources:
        obs = obs_by_source[src]
        if obs.claimed_name and fold_key(obs.claimed_name) != canonical_key:
            alias_candidates.append(obs.claimed_name)
        for alias in obs.claimed_aliases:
            if alias and fold_key(alias) != canonical_key:
                alias_candidates.append(alias)
    merged_aliases, _ = deduplicate_aliases(alias_candidates)

    # Merge external IDs across hub + observations deterministically.
    merged_external_ids: dict[str, str] = {}
    for src in sources:
        for id_type, id_value in sorted(obs_by_source[src].external_ids.items()):
            if id_type and id_value and id_type not in merged_external_ids:
                merged_external_ids[id_type] = str(id_value)
    for id_type, id_value in sorted(external_ids.items()):
        if id_type and id_value:
            merged_external_ids[id_type] = str(id_value)
    merged_external_ids = dict(sorted(merged_external_ids.items()))

    extra_data_by_source: dict[str, Any] = {
        src: dict(obs_by_source[src].extra_data)
        for src in sources
        if obs_by_source[src].extra_data
    }

    field_provenance: dict[str, Any] = {}
    conflicts: dict[str, Any] = {}

    # 1. Birth year & birth date (precision-aware)
    (
        birth_year,
        birth_date,
        birth_year_prov,
        birth_date_prov,
        birth_year_conflict,
        birth_date_conflict,
    ) = reconcile_date_pair(
        {src: obs_by_source[src].birth_year for src in sources},
        {src: obs_by_source[src].birth_date for src in sources},
    )
    field_provenance["birth_year"] = birth_year_prov
    field_provenance["birth_date"] = birth_date_prov
    if birth_year_conflict is not None:
        conflicts["birth_year"] = birth_year_conflict
    if birth_date_conflict is not None:
        conflicts["birth_date"] = birth_date_conflict

    # 2. Death year & death date (precision-aware)
    (
        death_year,
        death_date,
        death_year_prov,
        death_date_prov,
        death_year_conflict,
        death_date_conflict,
    ) = reconcile_date_pair(
        {src: obs_by_source[src].death_year for src in sources},
        {src: obs_by_source[src].death_date for src in sources},
    )
    field_provenance["death_year"] = death_year_prov
    field_provenance["death_date"] = death_date_prov
    if death_year_conflict is not None:
        conflicts["death_year"] = death_year_conflict
    if death_date_conflict is not None:
        conflicts["death_date"] = death_date_conflict

    # 3. Nationality (country canonicalized)
    nationality, nat_prov, nat_conflict = vote_scalar(
        {src: obs_by_source[src].nationality for src in sources},
        normalizer=canonicalize_country,
    )
    field_provenance["nationality"] = nat_prov
    if nat_conflict is not None:
        conflicts["nationality"] = nat_conflict

    # 4. Primary language (language canonicalized)
    primary_language, lang_prov, lang_conflict = vote_scalar(
        {src: obs_by_source[src].primary_language for src in sources},
        normalizer=canonicalize_language,
    )
    field_provenance["primary_language"] = lang_prov
    if lang_conflict is not None:
        conflicts["primary_language"] = lang_conflict

    # 5. Short bio (prose quality priority)
    short_bio, bio_prov = select_short_bio(
        {src: obs_by_source[src].short_bio for src in sources}
    )
    field_provenance["short_bio"] = bio_prov

    # 6. Work count (scalar voting for consistency)
    work_count, wc_prov, wc_conflict = vote_scalar(
        {src: obs_by_source[src].work_count for src in sources}
    )
    field_provenance["work_count"] = wc_prov
    if wc_conflict is not None:
        conflicts["work_count"] = wc_conflict

    return ReconciledAuthor(
        author_id=author_id,
        canonical_name=canonical_name,
        aliases=merged_aliases,
        birth_year=birth_year,
        death_year=death_year,
        birth_date=birth_date,
        death_date=death_date,
        nationality=nationality,
        primary_language=primary_language,
        short_bio=short_bio,
        work_count=work_count,
        external_ids=merged_external_ids,
        extra_data_by_source=extra_data_by_source,
        field_provenance=field_provenance,
        conflicts=conflicts,
        has_conflicts=bool(conflicts),
        sources=sources,
        source_count=len(sources),
        enriched_by=enriched_by,
        source_hashes_used=source_hashes_used,
    )
