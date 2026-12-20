"""Unicode-aware author name cleaning, normalization, and alias deduplication."""

from __future__ import annotations

import re
import unicodedata
from typing import Any, Iterable

from src.models import NormalizedMention

# Space-like and zero-width characters normalized to ASCII spaces.
_SPACE_TRANSLATION = str.maketrans(
    {
        "\u00a0": " ",  # NO-BREAK SPACE
        "\u200b": " ",  # ZERO WIDTH SPACE
        "\ufeff": " ",  # BYTE ORDER MARK / ZWNBSP
        "\u202f": " ",  # NARROW NO-BREAK SPACE
        "\u3000": " ",  # IDEOGRAPHIC SPACE
        "\t": " ",
        "\r": " ",
        "\n": " ",
    }
)

# Curly apostrophes/quotes and typographic dashes normalized to ASCII equivalents.
_TYPOGRAPHIC_TRANSLATION = str.maketrans(
    {
        "\u2019": "'",  # RIGHT SINGLE QUOTATION MARK
        "\u2018": "'",  # LEFT SINGLE QUOTATION MARK
        "\u02bc": "'",  # MODIFIER LETTER APOSTROPHE
        "\u2032": "'",  # PRIME
        "`": "'",
        "\u2010": "-",  # HYPHEN
        "\u2011": "-",  # NON-BREAKING HYPHEN
        "\u2012": "-",  # FIGURE DASH
        "\u2013": "-",  # EN DASH
        "\u2014": "-",  # EM DASH
        "\u2212": "-",  # MINUS SIGN
    }
)

# Special Latin letters that Unicode NFD does not decompose into ASCII base letters,
# plus Cyrillic ё/Ё -> е (Russian routinely omits diaeresis on ё while retaining й).
_SPECIAL_FOLD_MAP: dict[str, str] = {
    "ł": "l",
    "Ł": "l",
    "đ": "d",
    "Đ": "d",
    "ð": "d",
    "Ð": "d",
    "ø": "o",
    "Ø": "o",
    "ß": "ss",
    "ẞ": "ss",
    "ı": "i",
    "æ": "ae",
    "Æ": "ae",
    "œ": "oe",
    "Œ": "oe",
    "þ": "th",
    "Þ": "th",
    "ħ": "h",
    "Ħ": "h",
    "ŧ": "t",
    "Ŧ": "t",
    "ŋ": "n",
    "Ŋ": "n",
    "ё": "е",
    "Ё": "е",
}

NON_PERSON_SENTINELS: frozenset[str] = frozenset(
    {
        "anonimo",
        "anonymous",
        "desconocido",
        "unknown",
        "vv aa",
        "vvaa",
        "varios autores",
        "various authors",
        "autores varios",
        "et al",
        "sin autor",
        "n a",
        "none",
    }
)

ROLE_ANNOTATIONS: dict[str, str] = {
    "traductor": "translator",
    "traductora": "translator",
    "translator": "translator",
    "trad": "translator",
    "editor": "editor",
    "editora": "editor",
    "ed": "editor",
    "ilustrador": "illustrator",
    "ilustradora": "illustrator",
    "illustrator": "illustrator",
    "prologo": "prologue",
    "compilador": "compiler",
    "compiladora": "compiler",
    "adaptador": "adapter",
    "adaptadora": "adapter",
    "director": "director",
    "directora": "director",
}

LOWERCASE_PARTICLES: frozenset[str] = frozenset(
    {
        "de",
        "del",
        "la",
        "las",
        "los",
        "von",
        "van",
        "da",
        "do",
        "dos",
        "das",
        "wa",
        "y",
        "e",
    }
)

NAME_SUFFIXES: frozenset[str] = frozenset(
    {
        "jr",
        "sr",
        "ii",
        "iii",
        "iv",
        "v",
        "vi",
        "esq",
        "phd",
        "md",
    }
)

_WHITESPACE_RE = re.compile(r"\s+")
_TRAILING_PAREN_RE = re.compile(r"^(?P<base>.+?)\s*\((?P<inner>[^()]+)\)\s*$")

# Trailing comma-separated life dates in library authority formats.
_LIFE_RANGE_RE = re.compile(
    r"^(?P<base>.+?),\s*(?P<birth>\d{3,4})\s*-\s*(?P<death>\d{3,4})?\.?\s*$"
)
_LIFE_DEATH_ONLY_DASH_RE = re.compile(
    r"^(?P<base>.+?),\s*-\s*(?P<death>\d{3,4})\.?\s*$"
)
_LIFE_BORN_RE = re.compile(
    r"^(?P<base>.+?),\s*(?:b\.|born|n\.|nac\.)\s*(?P<birth>\d{3,4})\.?\s*$",
    re.IGNORECASE,
)
_LIFE_DIED_RE = re.compile(
    r"^(?P<base>.+?),\s*(?:d\.|died|m\.|f\.)\s*(?P<death>\d{3,4})\.?\s*$",
    re.IGNORECASE,
)

# Compact single-letter initials like J.R.R. or J.K. (not multi-letter abbreviations like Dr. or Sr.).
_COMPACT_INITIAL_RE = re.compile(r"(?<!\w)([A-Z]\.)(?=[A-ZÀ-ÖØ-Þ])")
_COMPACT_INITIAL_ANYCASE_RE = re.compile(r"(?<!\w)([A-Za-z]\.)(?=[A-Za-z]\.)")


def _clean_whitespace(text: str) -> str:
    """Normalize to NFC and collapse all whitespace/NBSP/control spaces."""
    nfc = unicodedata.normalize("NFC", text)
    replaced = nfc.translate(_SPACE_TRANSLATION)
    return _WHITESPACE_RE.sub(" ", replaced).strip()


def _is_latin_char(ch: str) -> bool:
    """Return True if a character belongs to the Latin Unicode script."""
    if not ch.isalpha():
        return False
    if "a" <= ch <= "z" or "A" <= ch <= "Z":
        return True
    return "LATIN" in unicodedata.name(ch, "")


def _fold_characters(text: str) -> str:
    """Fold diacritics on Latin letters and Cyrillic ё while preserving other scripts."""
    out: list[str] = []
    last_base_was_latin = False
    for ch in text:
        if ch in _SPECIAL_FOLD_MAP:
            out.append(_SPECIAL_FOLD_MAP[ch])
            last_base_was_latin = ch not in ("ё", "Ё")
            continue

        cat = unicodedata.category(ch)
        if cat == "Mn":
            # Drop stray combining marks attached to Latin letters; preserve on non-Latin scripts.
            if not last_base_was_latin:
                out.append(ch)
            continue

        if _is_latin_char(ch):
            decomposed = unicodedata.normalize("NFD", ch)
            for dch in decomposed:
                if unicodedata.category(dch) != "Mn":
                    out.append(dch)
            last_base_was_latin = True
        else:
            out.append(ch)
            last_base_was_latin = False

    return "".join(out)


def fold_key(text: str) -> str:
    """Compute a case-, accent-, whitespace-, and punctuation-folded lookup key.

    Examples:
        - ``"Arturo Pe\\u0301rez-Reverte"`` -> ``"arturo perez reverte"``
        - ``"J.R.R. Tolkien"`` -> ``"j r r tolkien"``
        - ``"Flannery O’Connor"`` -> ``"flannery o'connor"``
        - ``"Фёдор Достоевский"`` -> ``"федор достоевский"``
    """
    if not text:
        return ""

    cleaned = _clean_whitespace(text).translate(_TYPOGRAPHIC_TRANSLATION)
    if not cleaned:
        return ""

    folded = _fold_characters(cleaned).lower()

    # Keep word characters and internal apostrophes; convert hyphens, dots, and
    # other punctuation to spaces so initials (j.r.r. -> j r r), hyphenation
    # variants (perez-reverte -> perez reverte), and sentinels (vv.aa. -> vv aa)
    # fold consistently.
    chars: list[str] = []
    length = len(folded)
    for idx, ch in enumerate(folded):
        if ch.isalnum():
            chars.append(ch)
        elif ch == "'":
            prev_ok = idx > 0 and folded[idx - 1].isalnum()
            next_ok = idx + 1 < length and folded[idx + 1].isalnum()
            chars.append("'" if (prev_ok and next_ok) else " ")
        elif unicodedata.category(ch) == "Mn":
            chars.append(ch)
        else:
            chars.append(" ")

    return _WHITESPACE_RE.sub(" ", "".join(chars)).strip()


def _is_all_caps(text: str) -> bool:
    """Return True only when text contains >= 2 alphabetic chars and all cased chars are uppercase."""
    letters = [ch for ch in text if ch.isalpha()]
    return len(letters) >= 2 and text == text.upper() and any(ch.isupper() for ch in letters)


def _capitalize_word_piece(piece: str) -> str:
    """Title-case a single word segment, preserving O'Connor / D'Annunzio apostrophe casing."""
    if not piece:
        return piece

    if "'" in piece:
        parts = piece.split("'")
        # Capitalize segment after a single-letter prefix (O'Connor, D'Annunzio, L'Engle),
        # but keep trailing suffixes lowercase (Thiong'o).
        rebuilt = [parts[0][:1].upper() + parts[0][1:].lower()]
        for prev, seg in zip(parts, parts[1:]):
            if len(prev) == 1 and prev.isalpha():
                rebuilt.append(seg[:1].upper() + seg[1:].lower())
            else:
                rebuilt.append(seg.lower())
        return "'".join(rebuilt)

    return piece[:1].upper() + piece[1:].lower()


def _smart_title_case(text: str) -> str:
    """Convert an ALL-CAPS author name to natural casing, preserving particles and initials."""
    tokens = text.split(" ")
    result: list[str] = []

    for idx, token in enumerate(tokens):
        if not token:
            continue

        # Preserve single-letter initials (e.g., "J.", "K.") in uppercase.
        if len(token) == 2 and token[0].isalpha() and token[1] == ".":
            result.append(token[0].upper() + ".")
            continue

        lower_token = token.lower()
        # Keep European/Spanish/African particles lowercase unless they start the name.
        if idx > 0 and "." not in token and lower_token in LOWERCASE_PARTICLES:
            result.append(lower_token)
            continue

        if "-" in token:
            subparts = token.split("-")
            titled_subparts = [
                _capitalize_word_piece(sp) if sp else "" for sp in subparts
            ]
            result.append("-".join(titled_subparts))
        else:
            result.append(_capitalize_word_piece(token))

    return " ".join(result)


def _standardize_initials(text: str) -> str:
    """Ensure compact single-letter initials are space-separated (e.g., J.R.R. -> J. R. R.)."""
    standardized = _COMPACT_INITIAL_RE.sub(r"\1 ", text)
    return _WHITESPACE_RE.sub(" ", standardized).strip()


def _extract_role_annotation(text: str, hints: dict[str, Any]) -> str:
    """Strip a recognized trailing parenthetical book role and record it in hints."""
    match = _TRAILING_PAREN_RE.match(text)
    if not match:
        return text

    raw_inner = match.group("inner").strip()
    role_key = fold_key(raw_inner)
    if role_key in ROLE_ANNOTATIONS:
        hints["role"] = ROLE_ANNOTATIONS[role_key]
        hints["raw_role"] = raw_inner
        return match.group("base").strip()

    return text


def _extract_comma_dates_and_invert(text: str, hints: dict[str, Any]) -> str:
    """Strip trailing library life dates and flip 'Surname, Given' inverted forms."""
    working = text

    # 1. Strip trailing comma-separated life dates (", 1802-1870", ", 1802-", ", b. 1950", ", d. 1870").
    match = _LIFE_RANGE_RE.match(working)
    if match:
        hints["birth_year"] = int(match.group("birth"))
        if match.group("death"):
            hints["death_year"] = int(match.group("death"))
        working = match.group("base").strip()
    else:
        match = _LIFE_DEATH_ONLY_DASH_RE.match(working)
        if match:
            hints["death_year"] = int(match.group("death"))
            working = match.group("base").strip()
        else:
            match = _LIFE_BORN_RE.match(working)
            if match:
                hints["birth_year"] = int(match.group("birth"))
                working = match.group("base").strip()
            else:
                match = _LIFE_DIED_RE.match(working)
                if match:
                    hints["death_year"] = int(match.group("death"))
                    working = match.group("base").strip()

    # 2. Flip single-comma "Surname, Given" unless the right side is a suffix (Jr., Sr., III...).
    parts = [part.strip() for part in working.split(",")]
    if len(parts) == 2 and parts[0] and parts[1]:
        if fold_key(parts[1]) not in NAME_SUFFIXES:
            hints["inverted_format"] = True
            working = f"{parts[1]} {parts[0]}"

    return _WHITESPACE_RE.sub(" ", working).strip()


def normalize_mention(row_num: int, raw_name: str) -> NormalizedMention:
    """Clean and normalize a single raw author mention from the seed file."""
    raw_str = "" if raw_name is None else str(raw_name)
    cleaned_name = _clean_whitespace(raw_str)

    if not cleaned_name:
        return NormalizedMention(
            row_num=row_num,
            raw_name=raw_str,
            cleaned_name="",
            query_name="",
            normalized_key="",
            token_count=0,
            is_non_person=True,
            non_person_reason="blank_row",
            extracted_hints={},
        )

    hints: dict[str, Any] = {}
    working = cleaned_name.translate(_TYPOGRAPHIC_TRANSLATION)

    prelim_key = fold_key(working)
    if prelim_key in NON_PERSON_SENTINELS:
        return NormalizedMention(
            row_num=row_num,
            raw_name=raw_str,
            cleaned_name=cleaned_name,
            query_name=cleaned_name,
            normalized_key=prelim_key,
            token_count=len(prelim_key.split()),
            is_non_person=True,
            non_person_reason="collective_or_unknown",
            extracted_hints=hints,
        )

    working = _extract_role_annotation(working, hints)

    post_role_key = fold_key(working)
    if post_role_key in NON_PERSON_SENTINELS:
        return NormalizedMention(
            row_num=row_num,
            raw_name=raw_str,
            cleaned_name=cleaned_name,
            query_name=working,
            normalized_key=post_role_key,
            token_count=len(post_role_key.split()),
            is_non_person=True,
            non_person_reason="collective_or_unknown",
            extracted_hints=hints,
        )

    working = _extract_comma_dates_and_invert(working, hints)
    working = _standardize_initials(working)

    if _is_all_caps(working):
        working = _smart_title_case(working)

    query_name = _WHITESPACE_RE.sub(" ", working).strip()
    normalized_key = fold_key(query_name)
    token_count = len(normalized_key.split()) if normalized_key else 0

    return NormalizedMention(
        row_num=row_num,
        raw_name=raw_str,
        cleaned_name=cleaned_name,
        query_name=query_name,
        normalized_key=normalized_key,
        token_count=token_count,
        is_non_person=False,
        non_person_reason=None,
        extracted_hints=hints,
    )


def _display_quality_score(name: str) -> int:
    """Rank display variants sharing the same fold_key, favoring proper casing and accents."""
    score = 0
    letters = [ch for ch in name if ch.isalpha()]

    if _is_all_caps(name):
        score -= 100
    elif len(letters) >= 2 and name == name.lower() and any(ch.islower() for ch in letters):
        score -= 50
    elif any(ch.isupper() for ch in letters) and any(ch.islower() for ch in letters):
        score += 20

    non_ascii_letters = sum(1 for ch in letters if ord(ch) > 127)
    score += non_ascii_letters * 10

    if _COMPACT_INITIAL_ANYCASE_RE.search(name):
        score -= 5

    if "-" in name:
        score += 2

    return score


def deduplicate_aliases(names: Iterable[str]) -> tuple[list[str], list[str]]:
    """Deduplicate display aliases by folded key, preserving preferred forms and order.

    Returns a tuple of ``(aliases, normalized_keys)`` with matching indices.
    """
    best_by_key: dict[str, tuple[str, int]] = {}
    key_order: list[str] = []

    for raw in names:
        if not raw:
            continue
        cleaned = _clean_whitespace(str(raw))
        if not cleaned:
            continue
        key = fold_key(cleaned)
        if not key:
            continue

        candidate_score = _display_quality_score(cleaned)
        if key not in best_by_key:
            key_order.append(key)
            best_by_key[key] = (cleaned, candidate_score)
        else:
            _, existing_score = best_by_key[key]
            if candidate_score > existing_score:
                best_by_key[key] = (cleaned, candidate_score)

    aliases = [best_by_key[k][0] for k in key_order]
    return aliases, key_order
