"""Wikipedia MediaWiki API client for EN and ES author pages, dates, and nationality hints."""

from __future__ import annotations

import re
from typing import Any
import unicodedata
from urllib.parse import quote

from src.http_client import CachedHttpClient
from src.models import SourceObservation
from src.sources._dates import MONTH_NAME_TO_NUM, format_iso_date, parse_year_and_date

WIKIPEDIA_API_URLS: dict[str, str] = {
    "en": "https://en.wikipedia.org/w/api.php",
    "es": "https://es.wikipedia.org/w/api.php",
}

# Priority 1: Structured Wikipedia birth/death/living categories (EN + ES).
_EN_BIRTH_CAT_RE = re.compile(
    r"^Category:(?P<year>\d{1,4})(?:\s*(?P<era>BC|BCE))?\s+births$",
    re.IGNORECASE,
)
_EN_DEATH_CAT_RE = re.compile(
    r"^Category:(?P<year>\d{1,4})(?:\s*(?P<era>BC|BCE))?\s+deaths$",
    re.IGNORECASE,
)
_ES_BIRTH_CAT_RE = re.compile(
    r"^Categor[ií]a:Nacidos en (?P<year>\d{1,4})(?:\s*(?P<era>a\.?\s*C\.?|a\.?\s*e\.?\s*c\.?|BC|BCE))?$",
    re.IGNORECASE,
)
_ES_DEATH_CAT_RE = re.compile(
    r"^Categor[ií]a:Fallecidos en (?P<year>\d{1,4})(?:\s*(?P<era>a\.?\s*C\.?|a\.?\s*e\.?\s*c\.?|BC|BCE))?$",
    re.IGNORECASE,
)
_LIVING_CATEGORIES: frozenset[str] = frozenset(
    {
        "category:living people",
        "categoría:personas vivas",
        "categoria:personas vivas",
    }
)

# Priority 2: Parenthetical life-date extraction from opening sentences.
_MONTH_ALT = "|".join(sorted(MONTH_NAME_TO_NUM.keys(), key=len, reverse=True))
_BCE_ERA_STRICT = r"(?:b\.?\s*c\.?\s*e\.?|b\.?\s*c\.?|a\.\s*e\.\s*c\.?|a\.\s*c\.?)(?!\w)"
_BCE_ERA_OPT = rf"(?:\s*(?:{_BCE_ERA_STRICT}|(?:c\.?\s*e\.?|a\.?\s*d\.?|d\.\s*c\.?)(?!\w)))?"
_APPROX_PREFIX = r"(?:(?:c|ca|circa|b|born|n|nac|fl)\.?\s+)?"

_DATE_TOKEN_PATTERN = (
    rf"{_APPROX_PREFIX}"
    r"(?:"
    rf"\d{{1,2}}(?:st|nd|rd|th|º|°)?\.?\s+(?:de\s+)?(?:{_MONTH_ALT})\.?\s*,?\s*(?:de\s+|del\s+)?\d{{1,4}}{_BCE_ERA_OPT}"
    r"|"
    rf"(?:{_MONTH_ALT})\.?\s+\d{{1,2}}(?:st|nd|rd|th)?\.?\s*,?\s+\d{{1,4}}{_BCE_ERA_OPT}"
    r"|"
    rf"(?:{_MONTH_ALT})\.?\s*,?\s*(?:de\s+|del\s+)?\d{{3,4}}{_BCE_ERA_OPT}"
    r"|"
    rf"\d{{1,4}}\s*{_BCE_ERA_STRICT}"
    r"|"
    r"\d{3,4}(?!\d|[sS]\b)"
    r")"
)

# Matches "(<birth> – <death>)" or ES "(Place, <birth> - Place, <death>)"
_DATE_RANGE_RE = re.compile(
    rf"(?P<birth>{_DATE_TOKEN_PATTERN})\s*[–—-]\s*(?:[^;()–—]{{1,60}}?,\s*)?(?P<death>{_DATE_TOKEN_PATTERN})",
    re.IGNORECASE,
)

# Matches short BCE year ranges like "(70 – 19 BC)" or "(c. 470 – 399 BC)"
_BCE_SHORT_RANGE_RE = re.compile(
    rf"(?P<birth>{_APPROX_PREFIX}\d{{1,4}})\s*[–—-]\s*(?P<death>{_APPROX_PREFIX}\d{{1,4}}\s*{_BCE_ERA_STRICT})",
    re.IGNORECASE,
)

# Matches "(born 2 August 1942)", "(b. 1950)", "(nacido el 25 de noviembre de 1951)"
_BORN_ONLY_RE = re.compile(
    rf"\b(?:born|b\.|n\.|nac\.|nacid[oa]\s+(?:el|en))\s+(?P<birth>{_DATE_TOKEN_PATTERN})",
    re.IGNORECASE,
)

# Matches ES "(Lima, 2 de agosto de 1942)" living bio parenthetical with full date and no death date
_SINGLE_FULL_DATE_RE = re.compile(
    rf"(?P<birth>"
    rf"\d{{1,2}}(?:st|nd|rd|th|º|°)?\.?\s+(?:de\s+)?(?:{_MONTH_ALT})\.?\s*,?\s*(?:de\s+|del\s+)?\d{{1,4}}{_BCE_ERA_OPT}"
    r"|"
    rf"(?:{_MONTH_ALT})\.?\s+\d{{1,2}}(?:st|nd|rd|th)?\.?\s*,?\s+\d{{1,4}}{_BCE_ERA_OPT}"
    r")",
    re.IGNORECASE,
)

_BRACKET_NOTE_RE = re.compile(r"\[[^\]]{1,50}\]")
_INLINE_PAREN_NOTE_RE = re.compile(r"\([^()]{1,40}\)")
_MULTISPACE_RE = re.compile(r"\s+")
_BCE_SUFFIX_RE = re.compile(rf"{_BCE_ERA_STRICT}\s*$", re.IGNORECASE)
_LANGUAGE_QUALIFIER_RE = re.compile(
    r"\b(?:[a-z]+-language|(?:en|de)\s+(?:lengua|habla|idioma)\s+[a-z]+|"
    r"(?:latin|south|central|north|spanish|hispanic)[\s-]+american)\b",
    re.IGNORECASE,
)

# Curated English & Spanish demonym -> canonical country name mappings.
# Keys are accent-folded lowercase strings matched on word boundaries.
_DEMONYM_TO_COUNTRY: dict[str, str] = {
    # Multi-word demonyms first (checked longest-first)
    "ancient greek": "Greece",
    "antigua grecia": "Greece",
    "ancient roman": "Ancient Rome",
    "antigua roma": "Ancient Rome",
    "south african": "South Africa",
    "sudafricano": "South Africa",
    "sudafricana": "South Africa",
    "south korean": "South Korea",
    "surcoreano": "South Korea",
    "surcoreana": "South Korea",
    "new zealand": "New Zealand",
    "neozelandes": "New Zealand",
    "neozelandesa": "New Zealand",
    "puerto rican": "Puerto Rico",
    "puertorriqueno": "Puerto Rico",
    "puertorriquena": "Puerto Rico",
    "dominican republic": "Dominican Republic",
    "costa rican": "Costa Rica",
    "costarricense": "Costa Rica",
    "el salvador": "El Salvador",
    "salvadoran": "El Salvador",
    "salvadoreno": "El Salvador",
    "salvadorena": "El Salvador",
    # English single-word demonyms
    "chilean": "Chile",
    "colombian": "Colombia",
    "spanish": "Spain",
    "castilian": "Spain",
    "catalan": "Spain",
    "galician": "Spain",
    "basque": "Spain",
    "argentine": "Argentina",
    "argentinian": "Argentina",
    "mexican": "Mexico",
    "british": "United Kingdom",
    "english": "United Kingdom",
    "scottish": "United Kingdom",
    "welsh": "United Kingdom",
    "american": "United States",
    "canadian": "Canada",
    "french": "France",
    "german": "Germany",
    "austrian": "Austria",
    "swiss": "Switzerland",
    "russian": "Russia",
    "soviet": "Russia",
    "japanese": "Japan",
    "chinese": "China",
    "korean": "South Korea",
    "brazilian": "Brazil",
    "portuguese": "Portugal",
    "peruvian": "Peru",
    "uruguayan": "Uruguay",
    "cuban": "Cuba",
    "venezuelan": "Venezuela",
    "nicaraguan": "Nicaragua",
    "ecuadorian": "Ecuador",
    "guatemalan": "Guatemala",
    "bolivian": "Bolivia",
    "paraguayan": "Paraguay",
    "honduran": "Honduras",
    "panamanian": "Panama",
    "dominican": "Dominican Republic",
    "italian": "Italy",
    "irish": "Ireland",
    "polish": "Poland",
    "swedish": "Sweden",
    "norwegian": "Norway",
    "danish": "Denmark",
    "finnish": "Finland",
    "icelandic": "Iceland",
    "dutch": "Netherlands",
    "belgian": "Belgium",
    "czech": "Czech Republic",
    "bohemian": "Czech Republic",
    "hungarian": "Hungary",
    "romanian": "Romania",
    "greek": "Greece",
    "turkish": "Turkey",
    "indian": "India",
    "pakistani": "Pakistan",
    "nigerian": "Nigeria",
    "kenyan": "Kenya",
    "angolan": "Angola",
    "mozambican": "Mozambique",
    "algerian": "Algeria",
    "moroccan": "Morocco",
    "egyptian": "Egypt",
    "vietnamese": "Vietnam",
    "iranian": "Iran",
    "persian": "Iran",
    "israeli": "Israel",
    "lebanese": "Lebanon",
    "australian": "Australia",
    "ukrainian": "Ukraine",
    "belarusian": "Belarus",
    "serbian": "Serbia",
    "croatian": "Croatia",
    "albanian": "Albania",
    "bulgarian": "Bulgaria",
    "bosnian": "Bosnia and Herzegovina",
    # Spanish demonyms (accent-folded)
    "chileno": "Chile",
    "chilena": "Chile",
    "colombiano": "Colombia",
    "colombiana": "Colombia",
    "espanol": "Spain",
    "espanola": "Spain",
    "castellano": "Spain",
    "castellana": "Spain",
    "catalan": "Spain",
    "catalana": "Spain",
    "gallego": "Spain",
    "gallega": "Spain",
    "vasco": "Spain",
    "vasca": "Spain",
    "argentino": "Argentina",
    "argentina": "Argentina",
    "mexicano": "Mexico",
    "mexicana": "Mexico",
    "mejicano": "Mexico",
    "mejicana": "Mexico",
    "britanico": "United Kingdom",
    "britanica": "United Kingdom",
    "ingles": "United Kingdom",
    "inglesa": "United Kingdom",
    "escoces": "United Kingdom",
    "escocesa": "United Kingdom",
    "gales": "United Kingdom",
    "galesa": "United Kingdom",
    "estadounidense": "United States",
    "norteamericano": "United States",
    "norteamericana": "United States",
    "canadiense": "Canada",
    "frances": "France",
    "francesa": "France",
    "aleman": "Germany",
    "alemana": "Germany",
    "austriaco": "Austria",
    "austriaca": "Austria",
    "suizo": "Switzerland",
    "suiza": "Switzerland",
    "ruso": "Russia",
    "rusa": "Russia",
    "sovietico": "Russia",
    "sovietica": "Russia",
    "japones": "Japan",
    "japonesa": "Japan",
    "chino": "China",
    "china": "China",
    "coreano": "South Korea",
    "coreana": "South Korea",
    "brasileno": "Brazil",
    "brasilena": "Brazil",
    "brasilero": "Brazil",
    "brasilera": "Brazil",
    "portugues": "Portugal",
    "portuguesa": "Portugal",
    "peruano": "Peru",
    "peruana": "Peru",
    "uruguayo": "Uruguay",
    "uruguaya": "Uruguay",
    "cubano": "Cuba",
    "cubana": "Cuba",
    "venezolano": "Venezuela",
    "venezolana": "Venezuela",
    "nicaraguense": "Nicaragua",
    "ecuatoriano": "Ecuador",
    "ecuatoriana": "Ecuador",
    "guatemalteco": "Guatemala",
    "guatemalteca": "Guatemala",
    "boliviano": "Bolivia",
    "boliviana": "Bolivia",
    "paraguayo": "Paraguay",
    "paraguaya": "Paraguay",
    "dominicano": "Dominican Republic",
    "dominicana": "Dominican Republic",
    "italiano": "Italy",
    "italiana": "Italy",
    "irlandes": "Ireland",
    "irlandesa": "Ireland",
    "polaco": "Poland",
    "polaca": "Poland",
    "sueco": "Sweden",
    "sueca": "Sweden",
    "noruego": "Norway",
    "noruega": "Norway",
    "danes": "Denmark",
    "danesa": "Denmark",
    "finlandes": "Finland",
    "finlandesa": "Finland",
    "islandes": "Iceland",
    "islandesa": "Iceland",
    "neerlandes": "Netherlands",
    "neerlandesa": "Netherlands",
    "holandes": "Netherlands",
    "holandesa": "Netherlands",
    "belga": "Belgium",
    "checo": "Czech Republic",
    "checa": "Czech Republic",
    "hungaro": "Hungary",
    "hungara": "Hungary",
    "rumano": "Romania",
    "rumana": "Romania",
    "griego": "Greece",
    "griega": "Greece",
    "turco": "Turkey",
    "turca": "Turkey",
    "indio": "India",
    "india": "India",
    "nigeriano": "Nigeria",
    "nigeriana": "Nigeria",
    "keniano": "Kenya",
    "keniana": "Kenya",
    "keniata": "Kenya",
    "angoleno": "Angola",
    "angolena": "Angola",
    "mozambiqueno": "Mozambique",
    "mozambiquena": "Mozambique",
    "argelino": "Algeria",
    "argelina": "Algeria",
    "marroqui": "Morocco",
    "egipcio": "Egypt",
    "egipcia": "Egypt",
    "vietnamita": "Vietnam",
    "irani": "Iran",
    "persa": "Iran",
    "israeli": "Israel",
    "libanes": "Lebanon",
    "libanesa": "Lebanon",
    "australiano": "Australia",
    "australiana": "Australia",
    "ucraniano": "Ukraine",
    "ucraniana": "Ukraine",
    "bielorruso": "Belarus",
    "bielorrusa": "Belarus",
    "serbio": "Serbia",
    "serbia": "Serbia",
    "croata": "Croatia",
    "albanes": "Albania",
    "albanesa": "Albania",
    "bulgaro": "Bulgaria",
    "bulgara": "Bulgaria",
}

# Spanish country names used in categories like "Categoría:Escritores de Colombia"
_ES_COUNTRY_TO_CANONICAL: dict[str, str] = {
    "espana": "Spain",
    "chile": "Chile",
    "colombia": "Colombia",
    "argentina": "Argentina",
    "mexico": "Mexico",
    "peru": "Peru",
    "uruguay": "Uruguay",
    "cuba": "Cuba",
    "venezuela": "Venezuela",
    "nicaragua": "Nicaragua",
    "ecuador": "Ecuador",
    "guatemala": "Guatemala",
    "bolivia": "Bolivia",
    "paraguay": "Paraguay",
    "puerto rico": "Puerto Rico",
    "republica dominicana": "Dominican Republic",
    "brasil": "Brazil",
    "portugal": "Portugal",
    "angola": "Angola",
    "mozambique": "Mozambique",
    "reino unido": "United Kingdom",
    "inglaterra": "United Kingdom",
    "escocia": "United Kingdom",
    "gales": "United Kingdom",
    "estados unidos": "United States",
    "canada": "Canada",
    "francia": "France",
    "alemania": "Germany",
    "austria": "Austria",
    "suiza": "Switzerland",
    "italia": "Italy",
    "irlanda": "Ireland",
    "rusia": "Russia",
    "polonia": "Poland",
    "suecia": "Sweden",
    "noruega": "Norway",
    "dinamarca": "Denmark",
    "finlandia": "Finland",
    "islandia": "Iceland",
    "paises bajos": "Netherlands",
    "belgica": "Belgium",
    "republica checa": "Czech Republic",
    "checoslovaquia": "Czech Republic",
    "hungria": "Hungary",
    "rumania": "Romania",
    "grecia": "Greece",
    "antigua grecia": "Greece",
    "turquia": "Turkey",
    "japon": "Japan",
    "china": "China",
    "corea del sur": "South Korea",
    "india": "India",
    "nigeria": "Nigeria",
    "kenia": "Kenya",
    "sudafrica": "South Africa",
    "vietnam": "Vietnam",
    "iran": "Iran",
    "egipto": "Egypt",
    "argelia": "Algeria",
    "marruecos": "Morocco",
    "australia": "Australia",
    "israel": "Israel",
    "libano": "Lebanon",
    "ucrania": "Ukraine",
}

_DEMONYM_PATTERN = re.compile(
    r"\b(" + "|".join(re.escape(k) for k in sorted(_DEMONYM_TO_COUNTRY.keys(), key=len, reverse=True)) + r")\b"
)

_EN_BIO_CAT_ROLE_RE = re.compile(
    r"\b(writers|authors|novelists|poets|playwrights|dramatists|essayists|"
    r"journalists|philosophers|historians|biographers|screenwriters|critics|"
    r"songwriters|translators|nobel laureates|literature|people)\b",
    re.IGNORECASE,
)
_CAT_EXCLUDE_RE = re.compile(
    r"\b(expatriates|immigrants|language|translators of|books about|films about|"
    r"works about|adaptations|fictional|deaths in|births in|burials)\b",
    re.IGNORECASE,
)
_ES_CAT_ROLE_COUNTRY_RE = re.compile(
    r"^categoria:(?:escritor(?:es|as)|poetas|novelistas|dramaturg(?:os|as)|"
    r"ensayistas|periodistas|filosof(?:os|as)|historiador(?:es|as)|"
    r"cuentistas|traductor(?:es|as))\s+de\s+(?:la\s+|los\s+|las\s+|el\s+)?"
    r"(?P<country>[a-z ]+?)(?:\s+del\s+siglo.*|\s+\(.*\))?$"
)


def _fold_lower(text: str) -> str:
    decomposed = unicodedata.normalize("NFD", text)
    stripped = "".join(ch for ch in decomposed if unicodedata.category(ch) != "Mn")
    return stripped.lower()


def _extract_category_titles(page: dict[str, Any]) -> list[str]:
    raw_cats = page.get("categories") or []
    titles: list[str] = []
    for cat in raw_cats:
        if isinstance(cat, dict) and isinstance(cat.get("title"), str) and cat["title"].strip():
            titles.append(cat["title"].strip())
        elif isinstance(cat, str) and cat.strip():
            titles.append(cat.strip())
    return titles


def _iter_top_level_parens(text: str, max_len: int = 300) -> list[str]:
    """Return top-level ``(...)`` contents from lead text, preserving balanced nested parens."""
    blocks: list[str] = []
    depth = 0
    start = -1
    for idx, ch in enumerate(text):
        if ch == "(":
            if depth == 0:
                start = idx + 1
            depth += 1
        elif ch == ")" and depth > 0:
            depth -= 1
            if depth == 0 and start >= 0:
                inner = text[start:idx].strip()
                if 3 <= len(inner) <= max_len:
                    blocks.append(inner)
                start = -1
    return blocks


def _parse_parenthetical_dates(
    extract: str,
) -> tuple[int | None, int | None, str | None, str | None]:
    """Extract ``(birth_year, death_year, birth_date, death_date)`` from intro parentheticals."""
    if not extract:
        return None, None, None, None

    # Focus on the lead biographical sentence / opening clause.
    lead = extract[:450]
    folded_lead = _fold_lower(lead)

    for raw_inner in _iter_top_level_parens(folded_lead):
        # Strip inline bracketed Old Style dates ("[O.S. 30 October]") and minor nested notes ("(assumed)").
        cleaned_inner = _BRACKET_NOTE_RE.sub(" ", raw_inner)
        cleaned_inner = _INLINE_PAREN_NOTE_RE.sub(" ", cleaned_inner)
        cleaned_inner = _MULTISPACE_RE.sub(" ", cleaned_inner).strip()
        if not cleaned_inner:
            continue

        # Check semicolon-delimited segments right-to-left (pronunciation/native name comes first).
        segments = [seg.strip() for seg in cleaned_inner.split(";") if seg.strip()]
        for seg in reversed(segments):
            range_match = _DATE_RANGE_RE.search(seg) or _BCE_SHORT_RANGE_RE.search(seg)
            if range_match:
                birth_token = range_match.group("birth").strip()
                death_token = range_match.group("death").strip()

                b_year, b_date = parse_year_and_date(birth_token)
                d_year, d_date = parse_year_and_date(death_token)

                # Propagate shared trailing BCE era in ranges like "(c. 470 – 399 BC)" or "(70 – 19 BC)".
                if (
                    d_year is not None
                    and d_year < 0
                    and _BCE_SUFFIX_RE.search(death_token)
                    and (b_year is None or (b_year > 0 and b_year >= abs(d_year)))
                ):
                    b_year, b_date = parse_year_and_date(f"{birth_token} BC")

                if (
                    b_year is not None
                    and d_year is not None
                    and b_year <= d_year
                    and (d_year - b_year) <= 130
                ):
                    return b_year, d_year, b_date, d_date

            born_match = _BORN_ONLY_RE.search(seg)
            if born_match:
                b_year, b_date = parse_year_and_date(born_match.group("birth").strip())
                if b_year is not None:
                    return b_year, None, b_date, None

            # Spanish Wikipedia living author format: "(Lima, 2 de agosto de 1942)"
            single_full = _SINGLE_FULL_DATE_RE.search(seg)
            if single_full:
                b_year, b_date = parse_year_and_date(single_full.group("birth").strip())
                if b_year is not None:
                    return b_year, None, b_date, None

    return None, None, None, None


class WikipediaClient:
    """Client for English and Spanish Wikipedia via the MediaWiki Action API."""

    def __init__(self, http_client: CachedHttpClient) -> None:
        self.http_client = http_client

    @staticmethod
    def _api_url(lang: str) -> str:
        normalized_lang = (lang or "en").strip().lower()
        if normalized_lang in WIKIPEDIA_API_URLS:
            return WIKIPEDIA_API_URLS[normalized_lang]
        return f"https://{normalized_lang}.wikipedia.org/w/api.php"

    def fetch_page(self, title: str, lang: str = "en") -> dict[str, Any] | None:
        """Fetch intro extract, categories, description, thumbnail, and URL for a page."""
        cleaned_title = (title or "").strip()
        if not cleaned_title:
            return None

        payload = self.http_client.get_json(
            self._api_url(lang),
            params={
                "action": "query",
                "titles": cleaned_title,
                "prop": "extracts|categories|description|pageimages|info",
                "inprop": "url",
                "exintro": "1",
                "explaintext": "1",
                "exsentences": "3",
                "cllimit": "100",
                "pithumbsize": "300",
                "format": "json",
                "redirects": "1",
            },
            cache_namespace="wikipedia",
        )
        if not isinstance(payload, dict):
            return None

        query_obj = payload.get("query")
        if not isinstance(query_obj, dict):
            return None

        pages = query_obj.get("pages")
        page: dict[str, Any] | None = None
        if isinstance(pages, dict):
            for candidate in pages.values():
                if isinstance(candidate, dict):
                    page = candidate
                    break
        elif isinstance(pages, list) and pages and isinstance(pages[0], dict):
            page = pages[0]

        if page is None or "missing" in page or "invalid" in page or not page.get("title"):
            return None

        return page

    def search_title(self, query: str, lang: str = "en", limit: int = 3) -> list[str]:
        """Fallback MediaWiki title search when a Wikidata sitelink is unavailable."""
        cleaned_query = (query or "").strip()
        if not cleaned_query or limit <= 0:
            return []

        payload = self.http_client.get_json(
            self._api_url(lang),
            params={
                "action": "query",
                "list": "search",
                "srsearch": cleaned_query,
                "srlimit": limit,
                "format": "json",
            },
            cache_namespace="wikipedia",
        )
        if not isinstance(payload, dict):
            return []

        search_hits = (payload.get("query") or {}).get("search") or []
        titles: list[str] = []
        for hit in search_hits:
            if isinstance(hit, dict) and isinstance(hit.get("title"), str) and hit["title"].strip():
                titles.append(hit["title"].strip())
        return titles

    def extract_years_from_page(
        self,
        page: dict[str, Any],
        lang: str = "en",
    ) -> tuple[int | None, int | None, str | None, str | None]:
        """Extract ``(birth_year, death_year, birth_date, death_date)`` from categories & extract.

        Priority 1 uses structured Wikipedia categories (``Category:1889 births``,
        ``Categoría:Nacidos en 1889``, ``Category:Living people``). Priority 2 parses
        parenthetical dates in the lead extract to fill missing years and upgrade
        year-only values to full ISO ``YYYY-MM-DD`` dates when consistent.
        """
        categories = _extract_category_titles(page)
        cat_birth_year: int | None = None
        cat_death_year: int | None = None
        is_living = False

        for title in categories:
            if title.lower() in _LIVING_CATEGORIES:
                is_living = True
                continue

            if cat_birth_year is None:
                m_birth = _EN_BIRTH_CAT_RE.match(title) or _ES_BIRTH_CAT_RE.match(title)
                if m_birth:
                    year_val = int(m_birth.group("year"))
                    if year_val > 0:
                        cat_birth_year = -year_val if m_birth.group("era") else year_val
                    continue

            if cat_death_year is None:
                m_death = _EN_DEATH_CAT_RE.match(title) or _ES_DEATH_CAT_RE.match(title)
                if m_death:
                    year_val = int(m_death.group("year"))
                    if year_val > 0:
                        cat_death_year = -year_val if m_death.group("era") else year_val

        extract = str(page.get("extract") or "").strip()
        p_by, p_dy, p_bd, p_dd = _parse_parenthetical_dates(extract)

        # Combine Priority 1 (categories) with Priority 2 (parenthetical precision/fallback).
        birth_year = cat_birth_year if cat_birth_year is not None else p_by
        if birth_year is None:
            birth_date = None
        elif p_bd is not None and p_by == birth_year:
            birth_date = p_bd
        else:
            birth_date = format_iso_date(birth_year)

        if is_living:
            death_year: int | None = None
            death_date: str | None = None
        else:
            death_year = cat_death_year if cat_death_year is not None else p_dy
            if death_year is None:
                death_date = None
            elif p_dd is not None and p_dy == death_year:
                death_date = p_dd
            else:
                death_date = format_iso_date(death_year)

        return birth_year, death_year, birth_date, death_date

    def extract_nationality_hint(
        self,
        description: str | None,
        categories: list[str],
        lang: str = "en",
    ) -> str | None:
        """Map clear Wikipedia description or biographical category demonyms to a country."""
        # 1. Inspect short Wikipedia description first (highest precision).
        if description and isinstance(description, str):
            cleaned_desc = _LANGUAGE_QUALIFIER_RE.sub(" ", _fold_lower(description))
            match = _DEMONYM_PATTERN.search(cleaned_desc)
            if match:
                return _DEMONYM_TO_COUNTRY[match.group(1)]

        # 2. Inspect structured biographical categories when description lacks a clear demonym.
        for raw_cat in categories or []:
            if not isinstance(raw_cat, str) or not raw_cat.strip():
                continue
            folded_cat = _fold_lower(raw_cat.strip())
            if _CAT_EXCLUDE_RE.search(folded_cat):
                continue

            # Spanish biographical categories: "Categoría:Escritores de Colombia"
            es_match = _ES_CAT_ROLE_COUNTRY_RE.match(folded_cat)
            if es_match:
                country_key = es_match.group("country").strip()
                if country_key in _ES_COUNTRY_TO_CANONICAL:
                    return _ES_COUNTRY_TO_CANONICAL[country_key]

            # English biographical categories: "Category:20th-century Chilean poets"
            if folded_cat.startswith("category:") and _EN_BIO_CAT_ROLE_RE.search(folded_cat):
                cat_body = _LANGUAGE_QUALIFIER_RE.sub(" ", folded_cat[len("category:") :])
                match = _DEMONYM_PATTERN.search(cat_body)
                if match:
                    return _DEMONYM_TO_COUNTRY[match.group(1)]

        return None

    def build_observation(
        self,
        page: dict[str, Any],
        lang: str = "en",
    ) -> SourceObservation | None:
        """Build a normalized ``SourceObservation`` from a MediaWiki page payload."""
        if not isinstance(page, dict) or "missing" in page or "invalid" in page:
            return None
        title = str(page.get("title") or "").strip()
        if not title:
            return None

        normalized_lang = (lang or "en").strip().lower()
        categories = _extract_category_titles(page)
        description_raw = page.get("description")
        description = (
            description_raw.strip()
            if isinstance(description_raw, str) and description_raw.strip()
            else None
        )
        extract_raw = page.get("extract")
        extract = (
            extract_raw.strip()
            if isinstance(extract_raw, str) and extract_raw.strip()
            else None
        )

        birth_year, death_year, birth_date, death_date = self.extract_years_from_page(
            page, lang=normalized_lang
        )
        nationality = self.extract_nationality_hint(
            description, categories, lang=normalized_lang
        )

        thumbnail = page.get("thumbnail")
        thumbnail_url = (
            thumbnail.get("source")
            if isinstance(thumbnail, dict) and isinstance(thumbnail.get("source"), str)
            else None
        )

        fullurl = page.get("fullurl")
        source_url = (
            fullurl
            if isinstance(fullurl, str) and fullurl.strip()
            else f"https://{normalized_lang}.wikipedia.org/wiki/{quote(title.replace(' ', '_'))}"
        )

        return SourceObservation(
            source_name="wikipedia",
            source_entity_id=f"{normalized_lang}:{title}",
            source_url=source_url,
            claimed_name=title,
            claimed_aliases=[title],
            birth_year=birth_year,
            death_year=death_year,
            birth_date=birth_date,
            death_date=death_date,
            nationality=nationality,
            primary_language=None,
            short_bio=extract,
            work_count=None,
            external_ids={f"wikipedia_{normalized_lang}": title},
            extra_data={
                "lang": normalized_lang,
                "description": description,
                "categories": categories,
                "thumbnail_url": thumbnail_url,
                "pageid": page.get("pageid"),
            },
            raw_payload=page,
        )
