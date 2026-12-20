"""Shared date and year parsing helpers across public enrichment sources."""

from __future__ import annotations

import re
import unicodedata

_MAX_DAYS_IN_MONTH: tuple[int, ...] = (
    0,
    31,
    29,
    31,
    30,
    31,
    30,
    31,
    31,
    30,
    31,
    30,
    31,
)

# Month names (lowercase, accent-folded) in English, Spanish, Portuguese, and French.
MONTH_NAME_TO_NUM: dict[str, int] = {
    # English
    "january": 1,
    "jan": 1,
    "february": 2,
    "feb": 2,
    "march": 3,
    "mar": 3,
    "april": 4,
    "apr": 4,
    "may": 5,
    "june": 6,
    "jun": 6,
    "july": 7,
    "jul": 7,
    "august": 8,
    "aug": 8,
    "september": 9,
    "sept": 9,
    "sep": 9,
    "october": 10,
    "oct": 10,
    "november": 11,
    "nov": 11,
    "december": 12,
    "dec": 12,
    # Spanish
    "enero": 1,
    "ene": 1,
    "febrero": 2,
    "marzo": 3,
    "abril": 4,
    "abr": 4,
    "mayo": 5,
    "junio": 6,
    "julio": 7,
    "agosto": 8,
    "ago": 8,
    "septiembre": 9,
    "setiembre": 9,
    "set": 9,
    "octubre": 10,
    "noviembre": 11,
    "diciembre": 12,
    "dic": 12,
    # Portuguese
    "janeiro": 1,
    "fevereiro": 2,
    "marco": 3,
    "maio": 5,
    "junho": 6,
    "julho": 7,
    "setembro": 9,
    "outubro": 10,
    "out": 10,
    "novembro": 11,
    "dezembro": 12,
    "dez": 12,
    # French
    "janvier": 1,
    "fevrier": 2,
    "fevr": 2,
    "mars": 3,
    "avril": 4,
    "avr": 4,
    "mai": 5,
    "juin": 6,
    "juillet": 7,
    "juil": 7,
    "aout": 8,
    "septembre": 9,
    "octobre": 10,
    "novembre": 11,
    "decembre": 12,
}

_MONTH_ALT = "|".join(sorted(MONTH_NAME_TO_NUM.keys(), key=len, reverse=True))

_BCE_ERA_PATTERN = r"(?:b\.?\s*c\.?\s*e\.?|b\.?\s*c\.?|a\.\s*e\.\s*c\.?|a\.\s*c\.?)"
_CE_ERA_PATTERN = r"(?:c\.?\s*e\.?|a\.?\s*d\.?|d\.\s*c\.?)"
_ANY_ERA_PATTERN = rf"(?P<era>{_BCE_ERA_PATTERN}|{_CE_ERA_PATTERN})(?!\w)"

_WIKIDATA_TIME_RE = re.compile(
    r"^\s*(?P<sign>[+-])?(?P<year>\d{1,6})-(?P<month>\d{2})-(?P<day>\d{2})T"
)

_ISO_DATE_RE = re.compile(
    r"^\s*(?P<sign>[+-])?(?P<year>\d{1,4})[-/](?P<month>\d{1,2})"
    r"(?:[-/](?P<day>\d{1,2}))?(?!\d)\s*$"
)

# Examples: "7 April 1889", "07 Apr. 1889", "7th April 1889", "7 de abril de 1889", "15 October 70 BC"
_DMY_RE = re.compile(
    rf"(?<!\d)(?P<day>\d{{1,2}})(?:st|nd|rd|th|º|°)?\.?\s+(?:de\s+)?"
    rf"(?P<month>{_MONTH_ALT})\.?\s*,?\s*(?:de\s+|del\s+)?"
    rf"(?P<year>\d{{1,4}})\b(?:\s*{_ANY_ERA_PATTERN})?",
    re.IGNORECASE,
)

# Examples: "April 7, 1889", "Apr. 7th, 1889", "March 6 1927", "October 15, 70 BC"
_MDY_RE = re.compile(
    rf"\b(?P<month>{_MONTH_ALT})\.?\s+(?P<day>\d{{1,2}})(?:st|nd|rd|th)?\.?\s*,?\s+"
    rf"(?P<year>\d{{1,4}})\b(?:\s*{_ANY_ERA_PATTERN})?",
    re.IGNORECASE,
)

# Examples: "April 1889", "abril de 1889"
_MY_RE = re.compile(
    rf"\b(?P<month>{_MONTH_ALT})\.?\s*,?\s*(?:de\s+|del\s+)?"
    rf"(?P<year>\d{{3,4}})\b(?:\s*{_ANY_ERA_PATTERN})?",
    re.IGNORECASE,
)

# Explicit era year: "469 B.C.", "70 BC", "c. 470 BCE", "19 a. C.", "AD 79", "79 CE"
_YEAR_WITH_POST_ERA_RE = re.compile(
    rf"(?<!\d)(?P<year>\d{{1,4}})\s*{_ANY_ERA_PATTERN}",
    re.IGNORECASE,
)
_YEAR_WITH_PRE_ERA_RE = re.compile(
    rf"(?<!\w)(?P<era>a\.?\s*d\.?)\s*(?P<year>\d{{1,4}})\b",
    re.IGNORECASE,
)

# Explicit negative ISO year: "-0469", "-750"
_SIGNED_YEAR_RE = re.compile(r"^\s*(?P<sign>[+-])(?P<year>\d{1,4})\s*$")

# Plain 3-to-4-digit year (avoiding decade suffixes like "1950s" or ordinal centuries like "19th").
_PLAIN_YEAR_RE = re.compile(
    r"(?<!\d)(?P<year>\d{3,4})(?!\d|[sS]\b|st\b|nd\b|rd\b|th\b)"
)

_CENTURY_ONLY_RE = re.compile(
    r"\b(?:century|siglo|siècle|siecle|s[eé]culo)\b",
    re.IGNORECASE,
)

_BCE_CHECK_RE = re.compile(rf"^{_BCE_ERA_PATTERN}$", re.IGNORECASE)


def _fold_ascii_lower(text: str) -> str:
    """Fold Latin diacritics to ASCII and lowercase for month/era matching."""
    decomposed = unicodedata.normalize("NFD", text)
    stripped = "".join(ch for ch in decomposed if unicodedata.category(ch) != "Mn")
    return stripped.lower()


def _is_valid_year(year: int) -> bool:
    return year != 0 and -5000 <= year <= 2100


def _is_valid_month_day(month: int | None, day: int | None) -> tuple[int | None, int | None]:
    if month is None or not (1 <= month <= 12):
        return None, None
    if day is None or not (1 <= day <= _MAX_DAYS_IN_MONTH[month]):
        return month, None
    return month, day


def format_iso_date(
    year: int,
    month: int | None = None,
    day: int | None = None,
) -> str:
    """Format a parsed year and optional month/day as an ISO-8601 date or year string.

    Uses 4-digit zero-padded years including for BCE dates (e.g. ``-0469``,
    ``1889-04-07``, ``1889``) so all enrichment sources agree on canonical date strings.
    """
    year_str = f"-{abs(year):04d}" if year < 0 else f"{year:04d}"
    valid_month, valid_day = _is_valid_month_day(month, day)
    if valid_month is not None:
        if valid_day is not None:
            return f"{year_str}-{valid_month:02d}-{valid_day:02d}"
        return f"{year_str}-{valid_month:02d}"
    return year_str


def parse_wikidata_time(
    time_str: str | None,
    precision: int | None = None,
) -> tuple[int | None, str | None]:
    """Parse a Wikidata time string (e.g. ``+1889-04-07T00:00:00Z``) with optional precision.

    Precision follows the Wikibase time precision scale:
        - 11: day precision (``YYYY-MM-DD``)
        - 10: month precision (``YYYY-MM``)
        - 9: year precision (``YYYY`` or ``-YYYY``)
        - 7-8: century/decade precision (year-only, ignoring placeholder month/day)
        - <= 6: millennium or coarser (returns ``(None, None)``)
    """
    if not time_str or not isinstance(time_str, str):
        return None, None

    match = _WIKIDATA_TIME_RE.match(time_str.strip())
    if not match:
        return parse_year_and_date(time_str)

    if precision is not None and precision <= 6:
        return None, None

    sign = match.group("sign") or "+"
    raw_year = int(match.group("year"))
    year = -raw_year if sign == "-" else raw_year
    if not _is_valid_year(year):
        return None, None

    month = int(match.group("month"))
    day = int(match.group("day"))

    if precision is not None:
        if precision <= 9:
            return year, format_iso_date(year)
        if precision == 10:
            return year, format_iso_date(year, month if month > 0 else None)
        # precision >= 11
        return year, format_iso_date(
            year,
            month if month > 0 else None,
            day if day > 0 else None,
        )

    # No explicit precision supplied: rely on non-zero month/day components.
    if month <= 0:
        return year, format_iso_date(year)
    if day <= 0:
        return year, format_iso_date(year, month)
    return year, format_iso_date(year, month, day)


def _apply_era(raw_year: int, era: str | None) -> int | None:
    if raw_year == 0:
        return None
    if era and _BCE_CHECK_RE.match(era.strip()):
        year = -raw_year
    else:
        year = raw_year
    return year if _is_valid_year(year) else None


def parse_year_and_date(raw: str | None) -> tuple[int | None, str | None]:
    """Parse heterogeneous date strings into ``(year_int, iso_or_year_str)``.

    Handles Wikidata ISO timestamps, ISO dates (``YYYY-MM-DD`` / ``YYYY-MM``),
    English and Spanish natural-language dates (``7 April 1889``, ``April 7, 1889``,
    ``7 de abril de 1889``), approximate dates (``c. 1802``), and BCE/BC/a.C.
    historical dates (``469 B.C.`` -> ``(-469, "-0469")``).
    """
    if not raw or not isinstance(raw, str):
        return None, None

    text = raw.strip()
    if not text:
        return None, None

    # 1. Wikidata ISO timestamp: +1889-04-07T00:00:00Z, +1889-00-00T00:00:00Z, -0750-00-00T00:00:00Z
    if _WIKIDATA_TIME_RE.match(text):
        return parse_wikidata_time(text)

    # 2. ISO / slash date: 1927-03-06, 1927-03, -0469-05-01
    iso_match = _ISO_DATE_RE.match(text)
    if iso_match:
        sign = iso_match.group("sign") or "+"
        raw_year = int(iso_match.group("year"))
        year = -raw_year if sign == "-" else raw_year
        if _is_valid_year(year):
            month = int(iso_match.group("month"))
            day = int(iso_match.group("day")) if iso_match.group("day") is not None else None
            if month == 0:
                return year, format_iso_date(year)
            if 1 <= month <= 12:
                if day is not None and day == 0:
                    return year, format_iso_date(year, month)
                valid_month, valid_day = _is_valid_month_day(month, day)
                if day is None or valid_day is not None:
                    return year, format_iso_date(year, valid_month, valid_day)

    # 3. Signed year only: -0469, -750, +1889
    signed_match = _SIGNED_YEAR_RE.match(text)
    if signed_match:
        raw_year = int(signed_match.group("year"))
        year = -raw_year if signed_match.group("sign") == "-" else raw_year
        if _is_valid_year(year):
            return year, format_iso_date(year)
        return None, None

    folded = _fold_ascii_lower(text)

    # 4. Natural-language full dates: Day Month Year ("7 April 1889", "7 de abril de 1889", "15 October 70 BC")
    dmy_match = _DMY_RE.search(folded)
    if dmy_match:
        raw_year = int(dmy_match.group("year"))
        era = dmy_match.group("era")
        if era or raw_year >= 100:
            year = _apply_era(raw_year, era)
            month = MONTH_NAME_TO_NUM.get(dmy_match.group("month").lower())
            day = int(dmy_match.group("day"))
            if year is not None and month is not None:
                valid_month, valid_day = _is_valid_month_day(month, day)
                if valid_day is not None:
                    return year, format_iso_date(year, valid_month, valid_day)

    # 5. Natural-language full dates: Month Day, Year ("April 7, 1889")
    mdy_match = _MDY_RE.search(folded)
    if mdy_match:
        raw_year = int(mdy_match.group("year"))
        era = mdy_match.group("era")
        if era or raw_year >= 100:
            year = _apply_era(raw_year, era)
            month = MONTH_NAME_TO_NUM.get(mdy_match.group("month").lower())
            day = int(mdy_match.group("day"))
            if year is not None and month is not None:
                valid_month, valid_day = _is_valid_month_day(month, day)
                if valid_day is not None:
                    return year, format_iso_date(year, valid_month, valid_day)

    # 6. Natural-language Month Year ("April 1889", "abril de 1889")
    my_match = _MY_RE.search(folded)
    if my_match:
        year = _apply_era(int(my_match.group("year")), my_match.group("era"))
        month = MONTH_NAME_TO_NUM.get(my_match.group("month").lower())
        if year is not None and month is not None:
            return year, format_iso_date(year, month)

    # 7. Year with explicit era marker ("469 B.C.", "70 BC", "19 a. C.", "AD 79")
    post_era_match = _YEAR_WITH_POST_ERA_RE.search(folded)
    if post_era_match:
        year = _apply_era(int(post_era_match.group("year")), post_era_match.group("era"))
        if year is not None:
            return year, format_iso_date(year)

    pre_era_match = _YEAR_WITH_PRE_ERA_RE.search(folded)
    if pre_era_match:
        year = _apply_era(int(pre_era_match.group("year")), pre_era_match.group("era"))
        if year is not None:
            return year, format_iso_date(year)

    # Reject strings that only describe a century (e.g. "19th century", "siglo VIII").
    if _CENTURY_ONLY_RE.search(folded) and not _PLAIN_YEAR_RE.search(folded):
        return None, None

    # 8. Plain or approximate 3-to-4-digit year ("1889", "c. 1802", "b. 1950", "[1889]")
    plain_match = _PLAIN_YEAR_RE.search(folded)
    if plain_match:
        year = int(plain_match.group("year"))
        if _is_valid_year(year):
            return year, format_iso_date(year)

    return None, None
