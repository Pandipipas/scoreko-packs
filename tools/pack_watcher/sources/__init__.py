from __future__ import annotations

import re

from ..config import normalize_alnum, slugify
from ..models import PackState

_GREEK_TRANSLIT = str.maketrans(
    {"μ": "mu", "Μ": "mu", "ν": "nu", "Ν": "nu", "λ": "lambda", "Λ": "lambda", "ᴧ": "lambda"}
)
_SHORT_NAME_STOPWORDS = frozenset(
    {"the", "and", "for", "new", "man", "red", "big", "kid", "old", "one", "two", "sub", "pro", "max"}
)


def _canonical_text(text: str) -> str:
    out = text.translate(_GREEK_TRANSLIT).lower()
    out = re.sub(r"\bno\.?\s*(?=\d)", "", out)
    out = re.sub(r"\bssj?\s*(\d+)\b", r"super saiyan \1", out)
    return re.sub(r"\bssj\b", "super saiyan", out)


def _canonical_alnum(text: str) -> str:
    alnum = normalize_alnum(_canonical_text(text))
    # Fold Japanese long-vowel romanization variants (ou/oo -> o, uu -> u).
    return re.sub(r"uu", "u", re.sub(r"ou|oo", "o", alnum))


def _initials_match(left_words: list[str], right_words: list[str]) -> bool:
    if len(left_words) < 2 or len(left_words) != len(right_words):
        return False
    exact_long = False
    for lw, rw in zip(left_words, right_words):
        if lw == rw:
            if len(lw) >= 3:
                exact_long = True
            continue
        if (len(lw) == 1 and rw.startswith(lw)) or (len(rw) == 1 and lw.startswith(rw)):
            continue
        return False
    return exact_long


def is_known_character(name: str, pack: PackState) -> bool:
    clean = name.strip()
    if not clean:
        return True

    cand_slug = slugify(clean)
    cand_canon = _canonical_alnum(clean)
    if not cand_slug and not cand_canon:
        return True

    for ignored in pack.override.ignore_characters:
        if _canonical_alnum(ignored) == cand_canon or slugify(ignored) == cand_slug:
            return True

    existing_slugs = {c.slug for c in pack.characters}
    if cand_slug in existing_slugs:
        return True

    existing_canons = {_canonical_alnum(c.name) for c in pack.characters} | {
        _canonical_alnum(c.slug) for c in pack.characters
    }
    if cand_canon and cand_canon in existing_canons:
        return True

    for nick in re.findall(r'["“]([^"”]+)["”]', clean):
        if slugify(nick) in existing_slugs or _canonical_alnum(nick) in existing_canons:
            return True

    cand_lower = _canonical_text(clean)
    cand_words = re.findall(r"[a-z0-9]+", cand_lower)
    for char in pack.characters:
        base = _canonical_text(char.name.strip())
        if _initials_match(cand_words, re.findall(r"[a-z0-9]+", base)):
            return True
        if len(base) >= 4 and (
            re.search(rf"(?:^|\s){re.escape(base)}(?:\s|$)", cand_lower)
            or (len(cand_lower) >= 4 and re.search(rf"(?:^|\s){re.escape(cand_lower)}(?:\s|$)", base))
        ):
            return True
        if len(base) == 3 and base not in _SHORT_NAME_STOPWORDS and base in cand_words:
            return True
        if len(char.slug) >= 4 and "-" not in char.slug and char.slug in cand_words:
            return True

    return False
