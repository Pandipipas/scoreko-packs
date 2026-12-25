from __future__ import annotations

import io
from pathlib import Path

from PIL import Image

import manage

from .http_client import HttpClient

MIN_PORTRAIT_DIM = 200
MAX_PORTRAIT_DIM = 1600
PORTRAIT_WEBP_QUALITY = 85


def download_portrait_webp(
    client: HttpClient,
    url: str,
    dest_path: Path,
) -> tuple[bool, str]:
    try:
        raw = client.get_bytes(url)
    except Exception as exc:
        return False, f"download failed: {exc}"

    try:
        with Image.open(io.BytesIO(raw)) as img:
            img.load()
            width, height = img.size
            if min(width, height) < MIN_PORTRAIT_DIM:
                return False, f"image too small ({width}x{height})"

            if max(width, height) > MAX_PORTRAIT_DIM:
                img.thumbnail((MAX_PORTRAIT_DIM, MAX_PORTRAIT_DIM), Image.Resampling.LANCZOS)

            webp_bytes = manage.encode_webp(img, quality=PORTRAIT_WEBP_QUALITY, method=6)
    except Exception as exc:
        return False, f"invalid image: {exc}"

    dest_path.parent.mkdir(parents=True, exist_ok=True)
    manage.atomic_write_bytes(dest_path, webp_bytes)
    return True, f"saved {dest_path.name} ({len(webp_bytes)} bytes)"
