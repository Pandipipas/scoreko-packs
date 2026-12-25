from __future__ import annotations

import json
import subprocess
import sys
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path

import manage

from .http_client import HttpClient
from .models import ApplyResult, CharacterCandidate, PackAnalysis
from .portraits import download_portrait_webp
from .sources.mediawiki import find_wiki_portrait_url


def update_registry_metadata(
    repo_root: Path,
    pack_id: str,
    *,
    new_version: str | None = None,
    character_count: int | None = None,
) -> bool:
    registry_path = repo_root / "registry.json"
    registry = json.loads(registry_path.read_text(encoding="utf-8"))
    changed = False

    for entry in registry.get("packs", []):
        if entry.get("id") == pack_id:
            if new_version is not None and entry.get("gameVersion") != new_version:
                entry["gameVersion"] = new_version
                changed = True
            if character_count is not None and entry.get("characterCount") != character_count:
                entry["characterCount"] = character_count
                changed = True
            break

    if changed:
        registry["updatedAt"] = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        manage.atomic_write_text(
            registry_path,
            json.dumps(registry, indent=2, ensure_ascii=False) + "\n",
        )
    return changed


def _append_character(manifest: dict, cand: CharacterCandidate) -> None:
    manifest.setdefault("characters", []).append(
        {
            "name": cand.name,
            "slug": cand.slug,
            "dlc": cand.dlc,
            "sizeBytes": 0,
            "sha256": "",
            "thumbSha256": "",
        }
    )
    manifest["characters"].sort(key=lambda c: str(c.get("name", "")).lower())


def apply_pack_analysis(
    repo_root: Path,
    analysis: PackAnalysis,
    client: HttpClient,
    *,
    dry_run: bool = False,
) -> ApplyResult:
    pack = analysis.pack
    result = ApplyResult(pack_id=pack.pack_id)
    if not analysis.has_changes:
        return result

    manifest = json.loads(pack.manifest_path.read_text(encoding="utf-8"))
    manifest_modified = False

    if analysis.version_update is not None:
        new_ver = analysis.version_update.version
        if manifest.get("gameVersion") != new_ver:
            manifest["gameVersion"] = new_ver
            manifest_modified = True
            result.version_updated_to = new_ver

    existing_slugs = {c.get("slug") for c in manifest.get("characters", [])}
    for cand in analysis.new_characters:
        if cand.slug in existing_slugs:
            continue

        if not cand.released:
            result.upcoming_characters.append(cand)
            if not dry_run:
                if cand.portrait_url:
                    dest = pack.pack_dir / "characters" / f"{cand.slug}.webp"
                    ok, detail = download_portrait_webp(client, cand.portrait_url, dest)
                    if not ok:
                        result.warnings.append(f"Portrait for {cand.name}: {detail}")
                _append_character(manifest, cand)
                existing_slugs.add(cand.slug)
                manifest_modified = True
            continue

        portrait_url = cand.portrait_url
        if not portrait_url and cand.wiki_api_url and cand.wiki_page:
            portrait_url = find_wiki_portrait_url(client, cand.wiki_api_url, cand.wiki_page)

        if not portrait_url:
            result.pending_characters.append(cand)
            continue

        resolved = replace(cand, portrait_url=portrait_url)

        if dry_run:
            result.added_characters.append(resolved)
            continue

        dest = pack.pack_dir / "characters" / f"{cand.slug}.webp"
        ok, detail = download_portrait_webp(client, portrait_url, dest)
        if not ok:
            result.warnings.append(f"Portrait for {cand.name}: {detail}")
            result.pending_characters.append(resolved)
            continue

        _append_character(manifest, cand)
        existing_slugs.add(cand.slug)
        manifest_modified = True
        result.added_characters.append(resolved)

    if dry_run:
        result.files_changed = bool(
            result.version_updated_to or result.added_characters or result.upcoming_characters
        )
        return result

    if manifest_modified:
        manage.atomic_write_text(pack.manifest_path, manage.format_manifest_content(manifest))
        result.files_changed = True

    has_new_portraits = bool(result.added_characters) or any(
        (pack.pack_dir / "characters" / f"{c.slug}.webp").is_file()
        for c in result.upcoming_characters
    )
    if has_new_portraits:
        proc = subprocess.run(
            [sys.executable, str(repo_root / "manage.py"), "all", "--pack", pack.pack_id, "--no-color"],
            cwd=str(repo_root),
            capture_output=True,
            text=True,
            check=False,
        )
        if proc.returncode != 0:
            result.files_changed = False
            result.warnings.append(
                f"manage.py all failed ({proc.returncode}): {proc.stderr.strip() or proc.stdout.strip()}"
            )
    if result.version_updated_to or result.upcoming_characters:
        update_registry_metadata(
            repo_root,
            pack.pack_id,
            new_version=result.version_updated_to,
            character_count=len(manifest.get("characters", [])) if result.upcoming_characters else None,
        )

    return result
