from __future__ import annotations

import hashlib
import io
import json
import tempfile
import unittest
from pathlib import Path

from PIL import Image

from tools.pack_watcher.config import discover_packs
from tools.pack_watcher.http_client import HttpClient
from tools.pack_watcher.models import PackAnalysis, VersionCandidate
from tools.pack_watcher.updater import apply_pack_analysis
from tools.pack_watcher.validator import validate_repository


def _make_webp_bytes(size: tuple[int, int] = (240, 240)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", size, color=(40, 120, 200)).save(buf, format="WEBP")
    return buf.getvalue()


class TestUpdaterAndValidator(unittest.TestCase):
    def _build_temp_repo(self, root: Path) -> None:
        pack_dir = root / "sample-game"
        chars_dir = pack_dir / "characters"
        chars_dir.mkdir(parents=True)

        img_bytes = _make_webp_bytes((300, 300))
        thumb_bytes = _make_webp_bytes((220, 220))
        (chars_dir / "ryu.webp").write_bytes(img_bytes)
        (chars_dir / "ryu-thumb.webp").write_bytes(thumb_bytes)

        img_sha = hashlib.sha256(img_bytes).hexdigest()
        thumb_sha = hashlib.sha256(thumb_bytes).hexdigest()
        total = len(img_bytes) + len(thumb_bytes)

        manifest = {
            "id": "sample-game",
            "name": "Sample Game",
            "gameVersion": "1.00",
            "steamAppId": 12345,
            "characters": [
                {
                    "name": "Ryu",
                    "slug": "ryu",
                    "dlc": False,
                    "sizeBytes": total,
                    "sha256": img_sha,
                    "thumbSha256": thumb_sha,
                }
            ],
        }
        (pack_dir / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")

        registry = {
            "schemaVersion": 1,
            "updatedAt": "2026-01-01",
            "packs": [
                {
                    "id": "sample-game",
                    "name": "Sample Game",
                    "gameVersion": "1.00",
                    "totalSizeBytes": total,
                    "logoPath": "sample-game/logo.webp",
                    "characterCount": 1,
                }
            ],
        }
        (root / "registry.json").write_text(json.dumps(registry), encoding="utf-8")

    def test_validate_and_version_update(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._build_temp_repo(root)

            self.assertEqual(validate_repository(root), [])

            packs = discover_packs(root)
            self.assertEqual(len(packs), 1)
            analysis = PackAnalysis(
                pack=packs[0],
                version_update=VersionCandidate(
                    version="1.10",
                    source_name="Steam News",
                    source_url="https://steam.example/110",
                    title="Patch 1.10",
                ),
            )
            res = apply_pack_analysis(root, analysis, HttpClient(), dry_run=False)
            self.assertTrue(res.files_changed)
            self.assertEqual(res.version_updated_to, "1.10")
            self.assertEqual(validate_repository(root), [])

            reg = json.loads((root / "registry.json").read_text(encoding="utf-8"))
            self.assertEqual(reg["packs"][0]["gameVersion"], "1.10")


if __name__ == "__main__":
    unittest.main()
