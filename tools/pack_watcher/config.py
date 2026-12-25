from __future__ import annotations

import json
import re
import unicodedata
from pathlib import Path

from .models import (
    CharacterEntry,
    PackOverride,
    PackState,
    WikiRosterConfig,
    WikiVersionConfig,
)

_PACK_OVERRIDES: dict[str, PackOverride] = {
    "2xko": PackOverride(
        wiki_roster=WikiRosterConfig(
            api_url="https://wiki.play2xko.com/en-us/api.php",
            target="Champions",
            prefix="",
            page_base_url="https://wiki.play2xko.com/en-us",
            character_template="Template:Champion nav",
        ),
        wiki_version=WikiVersionConfig(
            api_url="https://wiki.play2xko.com/en-us/api.php",
            prefix="Patch ",
            page_base_url="https://wiki.play2xko.com/en-us",
        ),
    ),
    "blazblue-central-fiction": PackOverride(
        wiki_roster=WikiRosterConfig(
            api_url="https://www.dustloop.com/wiki/api.php",
            target="BBCF",
            prefix="BBCF/",
            page_base_url="https://www.dustloop.com/w",
            required_subpage="/Frame Data",
        ),
        ignore_characters=("Trinity Glassfille",),
    ),
    "dragon-ball-fighterz": PackOverride(
        wiki_roster=WikiRosterConfig(
            api_url="https://www.dustloop.com/wiki/api.php",
            target="DBFZ",
            prefix="DBFZ/",
            page_base_url="https://www.dustloop.com/w",
            required_subpage="/Frame Data",
        ),
    ),
    "granblue-fantasy-versus-rising": PackOverride(
        wiki_roster=WikiRosterConfig(
            api_url="https://www.dustloop.com/wiki/api.php",
            target="GBVSR",
            prefix="GBVSR/",
            page_base_url="https://www.dustloop.com/w",
            required_subpage="/Frame Data",
        ),
    ),
    "guilty-gear-strive": PackOverride(
        wiki_roster=WikiRosterConfig(
            api_url="https://www.dustloop.com/wiki/api.php",
            target="GGST",
            prefix="GGST/",
            page_base_url="https://www.dustloop.com/w",
            required_subpage="/Frame Data",
        ),
    ),
    "rivals-of-aether-ii": PackOverride(
        wiki_roster=WikiRosterConfig(
            api_url="https://dragdown.wiki/w/api.php",
            target="RoA2",
            prefix="RoA2/",
            page_base_url="https://dragdown.wiki/wiki",
            required_subpage="/Frame Data",
        ),
    ),
    "the-king-of-fighters-xv": PackOverride(
        ignore_characters=("Otoma=Raga", "Re Verse"),
    ),
}


def _ascii_lower(text: str) -> str:
    return unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode("ascii").lower()


def slugify(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", _ascii_lower(text)).strip("-")


def normalize_alnum(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", _ascii_lower(text))


def discover_packs(
    repo_root: Path,
    *,
    pack_filter: str | None = None,
) -> list[PackState]:
    registry = json.loads((repo_root / "registry.json").read_text(encoding="utf-8"))

    discovered: list[PackState] = []
    for entry in registry.get("packs", []):
        pack_id = entry.get("id")
        if not pack_id or (pack_filter and pack_id != pack_filter):
            continue

        pack_dir = repo_root / pack_id
        manifest_path = pack_dir / "manifest.json"
        if not manifest_path.is_file():
            continue

        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        steam_raw = manifest.get("steamAppId")
        steam_app_id = int(steam_raw) if isinstance(steam_raw, int) else None

        chars = tuple(
            CharacterEntry(
                name=str(c.get("name", "")),
                slug=str(c.get("slug", "")),
                dlc=bool(c.get("dlc", False)),
            )
            for c in manifest.get("characters", [])
            if c.get("slug")
        )

        discovered.append(
            PackState(
                pack_id=pack_id,
                name=str(manifest.get("name") or entry.get("name") or pack_id),
                game_version=str(manifest.get("gameVersion") or entry.get("gameVersion") or ""),
                steam_app_id=steam_app_id,
                pack_dir=pack_dir,
                manifest_path=manifest_path,
                characters=chars,
                override=_PACK_OVERRIDES.get(pack_id, PackOverride()),
            )
        )

    return discovered
