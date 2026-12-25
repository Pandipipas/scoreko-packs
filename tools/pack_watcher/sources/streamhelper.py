from __future__ import annotations

from typing import Any

from ..config import normalize_alnum, slugify
from ..http_client import HttpClient, HttpError
from ..models import CharacterCandidate, PackState
from . import is_known_character

RAW_BASE = "https://raw.githubusercontent.com/joaorb64/StreamHelperAssets/main"
REPO_BLOB_BASE = "https://github.com/joaorb64/StreamHelperAssets/tree/main"
ASSETS_INDEX_URL = f"{RAW_BASE}/assets.json"
PREFERRED_ASSET_FOLDERS = ("full", "art", "portrait", "vs_renders", "full_new", "full_website")


def fetch_assets_index(client: HttpClient) -> dict[str, Any]:
    data = client.get_json(ASSETS_INDEX_URL)
    return data if isinstance(data, dict) else {}


def resolve_game_code(pack: PackState, assets_index: dict[str, Any]) -> str | None:
    target = normalize_alnum(pack.name)
    if not target:
        return None

    exact: str | None = None
    partial: list[str] = []
    for code, entry in assets_index.items():
        if not isinstance(entry, dict):
            continue
        name_norm = normalize_alnum(str(entry.get("name", "")))
        if not name_norm:
            continue
        if name_norm == target:
            exact = code
            break
        if target in name_norm or name_norm in target:
            partial.append(code)

    if exact:
        return exact
    return partial[0] if len(partial) == 1 else None


def _pick_asset_folder(game_entry: dict[str, Any]) -> str | None:
    available = game_entry.get("assets") or {}
    for folder in PREFERRED_ASSET_FOLDERS:
        if folder in available:
            return folder
    return None


def _resolve_portrait_url(
    client: HttpClient,
    game_code: str,
    folder: str,
    folder_cfg: dict[str, Any],
    codename: str,
) -> str | None:
    prefix = str(folder_cfg.get("prefix", ""))
    postfix = str(folder_cfg.get("postfix", ""))
    for ext in ("png", "webp"):
        url = f"{RAW_BASE}/games/{game_code}/{folder}/{prefix}{codename}{postfix}0.{ext}"
        try:
            client.get_bytes(url)
            return url
        except HttpError:
            continue
    return None


def fetch_streamhelper_characters(
    client: HttpClient,
    pack: PackState,
    assets_index: dict[str, Any],
) -> list[CharacterCandidate]:
    game_code = resolve_game_code(pack, assets_index)
    if not game_code:
        return []

    base_url = f"{RAW_BASE}/games/{game_code}/base_files/config.json"
    base_cfg = client.get_json(base_url)
    char_map = base_cfg.get("character_to_codename") or {}
    if not isinstance(char_map, dict):
        return []

    new_entries: list[tuple[str, str, str]] = []
    seen_slugs: set[str] = set()
    for char_name, info in char_map.items():
        clean = str(char_name).strip()
        if not clean or clean.lower() == "random":
            continue
        if is_known_character(clean, pack):
            continue
        slug = slugify(clean)
        if not slug or slug in seen_slugs:
            continue
        codename = str((info or {}).get("codename") or clean) if isinstance(info, dict) else clean
        seen_slugs.add(slug)
        new_entries.append((clean, slug, codename))

    if not new_entries:
        return []

    folder = _pick_asset_folder(assets_index.get(game_code, {}))
    folder_cfg: dict[str, Any] = {}
    if folder:
        try:
            folder_cfg = client.get_json(f"{RAW_BASE}/games/{game_code}/{folder}/config.json")
        except HttpError:
            folder = None

    candidates: list[CharacterCandidate] = []
    source_url = f"{REPO_BLOB_BASE}/games/{game_code}"
    for name, slug, codename in new_entries:
        portrait_url = (
            _resolve_portrait_url(client, game_code, folder, folder_cfg, codename)
            if folder
            else None
        )
        # Skip entries without portraits (supports, NPCs, placeholders).
        if not portrait_url:
            continue
        candidates.append(
            CharacterCandidate(
                name=name,
                slug=slug,
                dlc=True,
                source_name="StreamHelperAssets",
                source_url=source_url,
                portrait_url=portrait_url,
                released=True,
            )
        )

    return candidates
