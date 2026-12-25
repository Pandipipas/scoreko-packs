from __future__ import annotations

import re
from datetime import date, datetime, timezone
from typing import Any

from ..config import slugify
from ..http_client import HttpClient
from ..models import CharacterCandidate, PackState, VersionCandidate
from ..versions import extract_version_from_announcement, parse_natural_date
from . import is_known_character

STEAM_NEWS_URL = "https://api.steampowered.com/ISteamNews/GetNewsForApp/v2/"

_CHARACTER_ANNOUNCE_PATTERNS = (
    re.compile(
        r'\b(?:DLC|Playable|Additional|New)\s+(?:Character|Fighter)(?:\s*#\d+)?\s*["“](?P<name>[^"”]{2,36})["”]',
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:Year|Season)\s+\d+\s+(?:DLC\s+)?(?:character|fighter),\s*(?P<name>[A-Z][A-Za-z0-9 .'\-&]{1,32}),",
    ),
    re.compile(
        r"^(?P<name>[A-Z][A-Za-z0-9 .'\-&]{1,32})\s+"
        r"(?:Makes\s+(?:Her|His|Their)\s+Debut|Joins\s+the\s+(?:Roster|Fight)|"
        r"Is\s+Available\s+Now\s+as\s+a\s+(?:DLC|Playable)\s+(?:Character|Fighter))",
    ),
    re.compile(
        r"^Patch\s+\d+(?:\.\d+)*\s+is\s+LIVE:\s*(?P<name>[A-Z][A-Za-z0-9 .'\-]{1,28})\s+"
        r"(?:breaks\s+free|joins|arrives)",
    ),
    re.compile(
        r'\bNew\s+(?:Character|Fighter|Champion)\s*[:\-]?\s*["“](?P<name>[^"”]{2,36})["”]',
        re.IGNORECASE,
    ),
)

_RELEASED_NOW_RE = re.compile(
    r"\b(?:available\s+now|out\s+now|is\s+live|now\s+available|live\s+now)\b",
    re.IGNORECASE,
)

_UPCOMING_HINT_RE = re.compile(
    r"\b(?:arrives\s+on|releases\s+on|launches\s+on|coming\s+soon|coming\s+in|trailer|teaser|revealed)\b",
    re.IGNORECASE,
)

_NON_CHARACTER_WORDS = re.compile(
    r"\b(?:pass|bundle|pack|edition|costume|outfit|skin|stage|color|soundtrack|ost|music|avatar|beta|demo|trial|patch|update)\b",
    re.IGNORECASE,
)


def fetch_steam_news(
    client: HttpClient,
    app_id: int,
    *,
    count: int = 15,
    maxlength: int = 500,
) -> list[dict[str, Any]]:
    data = client.get_json(
        STEAM_NEWS_URL,
        params={
            "appid": app_id,
            "count": count,
            "maxlength": maxlength,
            "format": "json",
        },
    )
    # feed_type 1 = official publisher announcements
    return [item for item in data.get("appnews", {}).get("newsitems", []) if item.get("feed_type") == 1]


def extract_steam_version(
    pack: PackState,
    news_items: list[dict[str, Any]],
) -> VersionCandidate | None:
    ordered = sorted(news_items, key=lambda it: int(it.get("date", 0) or 0), reverse=True)

    for item in ordered:
        title = str(item.get("title", "")).strip()
        contents = str(item.get("contents", "")).strip()
        published_at = int(item.get("date", 0) or 0)
        url = str(item.get("url", "")).strip()

        candidate_ver = extract_version_from_announcement(
            title,
            contents,
            current_version=pack.game_version,
            published_at=published_at,
        )
        if not candidate_ver:
            continue

        return VersionCandidate(
            version=candidate_ver,
            source_name="Steam News",
            source_url=url,
            title=title,
        )

    return None


def _infer_release_status(
    title: str,
    contents: str,
    *,
    today: date | None = None,
) -> tuple[bool, str | None]:
    ref_today = today or datetime.now(timezone.utc).date()
    if _RELEASED_NOW_RE.search(title):
        return True, None

    nat = parse_natural_date(title) or parse_natural_date(contents[:300])
    if nat is not None:
        rel_date = date(nat[0], nat[1], nat[2])
        return rel_date <= ref_today, rel_date.isoformat()

    if _UPCOMING_HINT_RE.search(title):
        return False, None

    return True, None


def extract_steam_characters(
    pack: PackState,
    news_items: list[dict[str, Any]],
    *,
    today: date | None = None,
) -> list[CharacterCandidate]:
    found: dict[str, CharacterCandidate] = {}

    for item in news_items:
        title = str(item.get("title", "")).strip()
        contents = str(item.get("contents", "")).strip()
        url = str(item.get("url", "")).strip()
        if not title:
            continue

        for pattern in _CHARACTER_ANNOUNCE_PATTERNS:
            match = pattern.search(title)
            if not match:
                continue
            raw_name = match.group("name").strip(" -–—:!,.")
            if not raw_name or _NON_CHARACTER_WORDS.search(raw_name):
                continue
            if is_known_character(raw_name, pack):
                continue

            slug = slugify(raw_name)
            if not slug:
                continue

            released, release_date = _infer_release_status(title, contents, today=today)
            prev = found.get(slug)
            if prev is not None and (prev.released or not released):
                continue

            found[slug] = CharacterCandidate(
                name=raw_name,
                slug=slug,
                dlc=True,
                source_name="Steam News",
                source_url=url,
                released=released,
                release_date=release_date,
            )

    return list(found.values())
