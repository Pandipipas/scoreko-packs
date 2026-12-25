from __future__ import annotations

import json
from pathlib import Path

import manage


def validate_repository(repo_root: Path) -> list[str]:
    errors: list[str] = []

    registry_path = repo_root / "registry.json"
    if not registry_path.is_file():
        return ["registry.json not found"]

    try:
        registry = json.loads(registry_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        return [f"registry.json invalid JSON: {exc}"]

    packs = registry.get("packs")
    if not isinstance(packs, list) or not packs:
        errors.append("registry.json: 'packs' must be a non-empty list")
        return errors

    seen_pack_ids: set[str] = set()
    for entry in packs:
        pack_id = entry.get("id")
        if not pack_id:
            errors.append("registry.json: pack entry missing 'id'")
            continue
        if pack_id in seen_pack_ids:
            errors.append(f"registry.json: duplicate pack id '{pack_id}'")
            continue
        seen_pack_ids.add(pack_id)

        pack_dir = repo_root / pack_id
        manifest_path = pack_dir / "manifest.json"
        if not manifest_path.is_file():
            errors.append(f"{pack_id}: missing manifest.json")
            continue

        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            errors.append(f"{pack_id}/manifest.json: invalid JSON: {exc}")
            continue

        if manifest.get("id") != pack_id:
            errors.append(f"{pack_id}: manifest id '{manifest.get('id')}' != '{pack_id}'")
        if manifest.get("gameVersion") != entry.get("gameVersion"):
            errors.append(
                f"{pack_id}: registry gameVersion '{entry.get('gameVersion')}' "
                f"!= manifest '{manifest.get('gameVersion')}'"
            )

        characters_dir = pack_dir / "characters"
        characters = manifest.get("characters", [])
        seen_slugs: set[str] = set()
        total_bytes = 0

        for char in characters:
            slug = char.get("slug")
            if not slug:
                errors.append(f"{pack_id}: character missing slug: {char}")
                continue
            if slug in seen_slugs:
                errors.append(f"{pack_id}: duplicate character slug '{slug}'")
                continue
            seen_slugs.add(slug)

            img_path = manage.find_character_image(characters_dir, slug)
            if img_path is None:
                errors.append(f"{pack_id}: missing portrait image for '{slug}'")
                continue

            img_size = img_path.stat().st_size
            if char.get("sha256") != manage.get_file_sha256(img_path):
                errors.append(f"{pack_id}/{slug}: sha256 mismatch")

            thumb_path = characters_dir / f"{slug}-thumb.webp"
            if not thumb_path.is_file():
                errors.append(f"{pack_id}/{slug}: missing thumbnail '{thumb_path.name}'")
                continue

            thumb_size = thumb_path.stat().st_size
            if char.get("thumbSha256") != manage.get_file_sha256(thumb_path):
                errors.append(f"{pack_id}/{slug}: thumbSha256 mismatch")

            expected_size = img_size + thumb_size
            if char.get("sizeBytes") != expected_size:
                errors.append(
                    f"{pack_id}/{slug}: sizeBytes {char.get('sizeBytes')} != {expected_size}"
                )
            total_bytes += expected_size

        if entry.get("characterCount") != len(seen_slugs):
            errors.append(
                f"{pack_id}: registry characterCount {entry.get('characterCount')} != {len(seen_slugs)}"
            )
        if entry.get("totalSizeBytes") != total_bytes:
            errors.append(
                f"{pack_id}: registry totalSizeBytes {entry.get('totalSizeBytes')} != {total_bytes}"
            )

    return errors
