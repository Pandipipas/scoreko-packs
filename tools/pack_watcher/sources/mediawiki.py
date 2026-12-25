from __future__ import annotations

import re
import urllib.parse

from ..config import slugify
from ..http_client import HttpClient
from ..models import CharacterCandidate, PackState, VersionCandidate
from ..versions import extract_version_from_announcement, is_newer_version
from . import is_known_character

_UTILITY_PAGES = {
    "controls",
    "damage",
    "defense",
    "dlc",
    "faq",
    "frame data",
    "getting started",
    "glossary",
    "hud",
    "links",
    "mechanics",
    "movement",
    "notation",
    "offense",
    "overview",
    "patch notes",
    "patches",
    "resources",
    "stages",
    "strategy",
    "system",
    "system data",
    "tier list",
    "update history",
    "updates",
    "universal mechanics",
    "champions",
    "characters",
    "roster",
    "fuse",
    "fuses",
    "assists",
    "gameplay",
    "guides",
    "beginner guide",
    "combos",
    "tournaments",
    "news",
    "home",
    "main page",
}

_SKIP_IMAGE_RE = re.compile(
    r"(?:icon|logo|badge|button|input|hitbox|hurtbox|frame|arrow|rank|tier|bg|background|stage|banner|thumb|sprite|chibi|mini|emote|sticker|card|ui_|hud_)",
    re.IGNORECASE,
)

_PREFER_IMAGE_RE = re.compile(
    r"(?:portrait|render|artwork|art|key[_ ]?art|full|splash|character|stand|bust)",
    re.IGNORECASE,
)


def _build_page_url(base_url: str, page_title: str) -> str:
    if not base_url:
        return ""
    encoded = urllib.parse.quote(page_title.replace(" ", "_"), safe="/:()")
    return f"{base_url.rstrip('/')}/{encoded}"


def _is_utility_name(name: str) -> bool:
    low = name.strip().lower()
    if low in _UTILITY_PAGES:
        return True
    return any(
        token in low
        for token in (
            "patch ",
            "version ",
            "season ",
            "update ",
            "category:",
            "template:",
            "file:",
            "user:",
            "guide",
            "mechanic",
            "glossary",
            "system",
            "control",
            "stage",
            "mode",
            "ranked",
            "lobby",
            "training",
            "tutorial",
            "command list",
            "move list",
            "frame data",
            "hitbox",
            "changelog",
        )
    )


def _filter_by_character_template(
    client: HttpClient,
    api_url: str,
    template_title: str,
    candidates: list[CharacterCandidate],
) -> list[CharacterCandidate]:
    verified_pages: set[str] = set()
    for idx in range(0, len(candidates), 40):
        batch = candidates[idx : idx + 40]
        titles = "|".join(c.wiki_page for c in batch if c.wiki_page)
        if not titles:
            continue
        data = client.get_json(
            api_url,
            params={
                "action": "query",
                "titles": titles,
                "prop": "templates",
                "tltemplates": template_title,
                "tllimit": "max",
                "format": "json",
            },
        )
        for page in data.get("query", {}).get("pages", {}).values():
            if page.get("templates"):
                verified_pages.add(str(page.get("title", "")))

    return [c for c in candidates if c.wiki_page in verified_pages]


def _filter_by_required_subpage(
    client: HttpClient,
    api_url: str,
    subpage_suffix: str,
    candidates: list[CharacterCandidate],
) -> list[CharacterCandidate]:
    suffix = subpage_suffix if subpage_suffix.startswith("/") else f"/{subpage_suffix}"
    verified_pages: set[str] = set()
    for idx in range(0, len(candidates), 40):
        batch = candidates[idx : idx + 40]
        subpages = [f"{c.wiki_page}{suffix}" for c in batch if c.wiki_page]
        if not subpages:
            continue
        data = client.get_json(
            api_url,
            params={
                "action": "query",
                "titles": "|".join(subpages),
                "format": "json",
            },
        )
        for page in data.get("query", {}).get("pages", {}).values():
            if "missing" not in page:
                title = str(page.get("title", ""))
                if title.endswith(suffix):
                    verified_pages.add(title[: -len(suffix)])

    return [c for c in candidates if c.wiki_page in verified_pages]


def fetch_wiki_roster(client: HttpClient, pack: PackState) -> list[CharacterCandidate]:
    cfg = pack.override.wiki_roster
    if cfg is None:
        return []

    data = client.get_json(
        cfg.api_url,
        params={
            "action": "parse",
            "page": cfg.target,
            "prop": "links",
            "format": "json",
        },
    )

    candidates: dict[str, CharacterCandidate] = {}
    for link in data.get("parse", {}).get("links", []):
        if link.get("ns") != 0 or "exists" not in link:
            continue
        title = str(link.get("*", "")).strip()
        if not title:
            continue
        if cfg.prefix:
            if not title.startswith(cfg.prefix):
                continue
            display_name = title[len(cfg.prefix) :].strip()
        else:
            display_name = title

        if not display_name or "/" in display_name or _is_utility_name(display_name):
            continue
        if is_known_character(display_name, pack):
            continue

        slug = slugify(display_name)
        if not slug or slug in candidates:
            continue

        candidates[slug] = CharacterCandidate(
            name=display_name,
            slug=slug,
            dlc=True,
            source_name="MediaWiki",
            source_url=_build_page_url(cfg.page_base_url, title),
            wiki_api_url=cfg.api_url,
            wiki_page=title,
        )

    result = list(candidates.values())
    if cfg.character_template and result:
        result = _filter_by_character_template(client, cfg.api_url, cfg.character_template, result)
    if cfg.required_subpage and result:
        result = _filter_by_required_subpage(client, cfg.api_url, cfg.required_subpage, result)
    return result


def fetch_wiki_version(client: HttpClient, pack: PackState) -> VersionCandidate | None:
    cfg = pack.override.wiki_version
    if cfg is None:
        return None

    data = client.get_json(
        cfg.api_url,
        params={
            "action": "query",
            "list": "allpages",
            "apprefix": cfg.prefix,
            "aplimit": 100,
            "format": "json",
        },
    )
    best: VersionCandidate | None = None

    for page in data.get("query", {}).get("allpages", []):
        title = str(page.get("title", "")).strip()
        cand_ver = extract_version_from_announcement(
            title,
            "",
            current_version=pack.game_version,
        )
        if not cand_ver:
            continue
        if best is None or is_newer_version(best.version, cand_ver):
            best = VersionCandidate(
                version=cand_ver,
                source_name="MediaWiki",
                source_url=_build_page_url(cfg.page_base_url, title),
                title=title,
            )

    return best


def find_wiki_portrait_url(
    client: HttpClient,
    api_url: str,
    page_title: str,
) -> str | None:
    try:
        data = client.get_json(
            api_url,
            params={
                "action": "query",
                "titles": page_title,
                "prop": "pageimages",
                "piprop": "original",
                "format": "json",
            },
        )
        for page in data.get("query", {}).get("pages", {}).values():
            src = (page.get("original") or {}).get("source")
            if src and not _SKIP_IMAGE_RE.search(src):
                return str(src)
    except Exception:
        pass

    try:
        data = client.get_json(
            api_url,
            params={
                "action": "query",
                "titles": page_title,
                "prop": "images",
                "imlimit": 30,
                "format": "json",
            },
        )
        image_titles: list[str] = []
        for page in data.get("query", {}).get("pages", {}).values():
            for img in page.get("images", []):
                title = str(img.get("title", ""))
                if title.lower().endswith((".png", ".webp", ".jpg", ".jpeg")) and not _SKIP_IMAGE_RE.search(title):
                    image_titles.append(title)

        if not image_titles:
            return None

        image_titles.sort(key=lambda t: (0 if _PREFER_IMAGE_RE.search(t) else 1, len(t)))
        for img_title in image_titles[:5]:
            info = client.get_json(
                api_url,
                params={
                    "action": "query",
                    "titles": img_title,
                    "prop": "imageinfo",
                    "iiprop": "url|size",
                    "format": "json",
                },
            )
            for p in info.get("query", {}).get("pages", {}).values():
                ii = (p.get("imageinfo") or [None])[0]
                if ii and min(int(ii.get("width", 0)), int(ii.get("height", 0))) >= 220 and ii.get("url"):
                    return str(ii["url"])
    except Exception:
        return None

    return None
