from __future__ import annotations

import calendar
import re
from datetime import date, datetime, timezone

_MMDDYYYY_RE = re.compile(r"^(?P<m>\d{2})\.(?P<d>\d{2})\.(?P<y>\d{4})$")
_DOTTED_RE = re.compile(r"^(?P<nums>\d+(?:\.\d+){1,3})(?P<suffix>[a-z])?$", re.IGNORECASE)

_EXPLICIT_VERSION_PATTERNS = (
    re.compile(
        r"\b(?:ver\.?|version|patch|update|hotfix|v)\s*[:#-]?\s*"
        r"(?P<version>\d+\.\d+(?:\.\d+){0,2}[a-z]?)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\[\s*(?:ver\.?|v)\s*(?P<version>\d+\.\d+(?:\.\d+){0,2}[a-z]?)\s*\]",
        re.IGNORECASE,
    ),
)

_MMDDYYYY_IN_TEXT_RE = re.compile(r"\b(?P<version>(?:0[1-9]|1[0-2])\.(?:0[1-9]|[12]\d|3[01])\.20\d{2})\b")

_MONTHS: dict[str, int] = {"sept": 9}
for _idx in range(1, 13):
    _MONTHS[calendar.month_abbr[_idx].lower()] = _idx
    _MONTHS[calendar.month_name[_idx].lower()] = _idx

_MONTH_PATTERN = "|".join(sorted(_MONTHS, key=len, reverse=True))
_NATURAL_DATE_RE = re.compile(
    rf"\b(?P<month>{_MONTH_PATTERN})\.?\s+(?P<day>\d{{1,2}})(?:st|nd|rd|th)?,?\s+(?P<year>20\d{{2}})\b",
    re.IGNORECASE,
)

_PATCH_CONTEXT_RE = re.compile(
    r"\b(?:patch|update|ver\.?|version|hotfix|balance|maintenance|notes|changelog|build)\b",
    re.IGNORECASE,
)

_NOISE_TITLE_RE = re.compile(
    r"\b(?:sale|discount|merch|tournament|esports|evo\b|world tour|collab|survey|stream|showcase|demo|beta test)\b",
    re.IGNORECASE,
)


def parse_natural_date(text: str) -> tuple[int, int, int] | None:
    match = _NATURAL_DATE_RE.search(text)
    if not match:
        return None
    month = _MONTHS.get(match.group("month").lower())
    day = int(match.group("day"))
    year = int(match.group("year"))
    if month is None:
        return None
    try:
        date(year, month, day)
    except ValueError:
        return None
    return (year, month, day)


def infer_scheme(current_version: str) -> str:
    val = (current_version or "").strip()
    if not val or val.upper() == "TBD":
        return "tbd"
    if _MMDDYYYY_RE.match(val):
        return "mmddyyyy"
    return "dotted"


def parse_version(raw: str, scheme: str) -> tuple | None:
    val = (raw or "").strip()
    if not val or val.upper() == "TBD":
        return None

    if scheme == "mmddyyyy":
        match = _MMDDYYYY_RE.match(val)
        if not match:
            return None
        month, day, year = int(match.group("m")), int(match.group("d")), int(match.group("y"))
        if not (1 <= month <= 12 and 1 <= day <= 31 and 2010 <= year <= 2100):
            return None
        return (year, month, day)

    match = _DOTTED_RE.match(val)
    if not match:
        return None
    nums = tuple(int(part) for part in match.group("nums").split("."))
    # Reject years (2026.01) or build IDs.
    if nums[0] > 99:
        return None
    return (nums, (match.group("suffix") or "").lower())


def _compare_dotted(left: tuple[tuple[int, ...], str], right: tuple[tuple[int, ...], str]) -> int:
    l_nums, l_suf = left
    r_nums, r_suf = right
    max_len = max(len(l_nums), len(r_nums))
    l_pad = l_nums + (0,) * (max_len - len(l_nums))
    r_pad = r_nums + (0,) * (max_len - len(r_nums))
    if l_pad != r_pad:
        return -1 if l_pad < r_pad else 1
    if l_suf != r_suf:
        return -1 if l_suf < r_suf else 1
    return 0


def is_newer_version(current: str, candidate: str) -> bool:
    scheme = infer_scheme(current)

    if scheme == "tbd":
        return (
            parse_version(candidate, "dotted") is not None
            or parse_version(candidate, "mmddyyyy") is not None
        )

    cur_parsed = parse_version(current, scheme)
    cand_parsed = parse_version(candidate, scheme)
    if cur_parsed is None or cand_parsed is None:
        return False

    if scheme == "mmddyyyy":
        return cand_parsed > cur_parsed

    return _compare_dotted(cur_parsed, cand_parsed) < 0


def format_timestamp_mmddyyyy(timestamp: int) -> str:
    return datetime.fromtimestamp(timestamp, tz=timezone.utc).strftime("%m.%d.%Y")


def extract_version_from_announcement(
    title: str,
    contents: str,
    *,
    current_version: str,
    published_at: int = 0,
) -> str | None:
    scheme = infer_scheme(current_version)
    clean_title = title.strip()

    if not _PATCH_CONTEXT_RE.search(clean_title):
        return None
    if _NOISE_TITLE_RE.search(clean_title) and "patch" not in clean_title.lower():
        return None

    if scheme == "mmddyyyy":
        for text in (clean_title, contents[:400]):
            match = _MMDDYYYY_IN_TEXT_RE.search(text)
            if match and is_newer_version(current_version, match.group("version")):
                return match.group("version")
        nat = parse_natural_date(clean_title)
        if nat is not None:
            cand = f"{nat[1]:02d}.{nat[2]:02d}.{nat[0]:04d}"
            if is_newer_version(current_version, cand):
                return cand
        if published_at > 0 and re.search(
            r"\b(?:patch notes|battle balance update|title update|balance patch|hotfix)\b",
            clean_title,
            re.IGNORECASE,
        ):
            cand = format_timestamp_mmddyyyy(published_at)
            if is_newer_version(current_version, cand):
                return cand
        return None

    for text in (clean_title, contents[:300]):
        for pattern in _EXPLICIT_VERSION_PATTERNS:
            for match in pattern.finditer(text):
                cand = match.group("version")
                if is_newer_version(current_version, cand):
                    return cand
        # Stop before body scraping if the title already states a version.
        if text is clean_title and any(p.search(clean_title) for p in _EXPLICIT_VERSION_PATTERNS):
            return None

    return None
