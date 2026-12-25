#!/usr/bin/env python3
"""
Scoreko Packs Maintenance CLI.

Unified tool for managing pack assets:
- Image renaming & slug matching
- Thumbnail generation for character portraits
- Hero & Logo image optimization
- Steam asset fetching (header.webp, hero.webp, logo.webp)
- Manifest & Registry byte size / SHA-256 updating

Usage:
    python manage.py [action] [options]

Actions:
    rename       Rename character images according to manifest slugs
    thumbs       Generate character thumbnails (-thumb.webp)
    optimize     Optimize hero.webp (max 1920x620) and logo.webp (max 640px)
    sizes        Recalculate sizeBytes, sha256, and thumbSha256 in manifests/registry
    steam        Fetch and optimize header.webp, hero.webp, and logo.webp from Steam
    all          Run rename, thumbs, optimize, and sizes in sequence

Options:
    -i, --interactive  Launch interactive menu mode
    --dry-run          Preview changes without modifying files
    --pack PACK        Specify a pack ID (e.g. street-fighter-6). Default: process all
    --assets LIST      Comma-separated Steam assets to update (header,hero,logo)
    --force            Force regenerate thumbnails even when up-to-date
    -v, --verbose      Show skipped/unchanged items and extra details
    -q, --quiet        Only show warnings, errors, and the final summary
    --no-color         Disable ANSI colors in terminal output
"""

from __future__ import annotations

import argparse
import copy
import ctypes
import hashlib
import io
import json
import logging
import os
import re
import shutil
import sys
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import TextIO

from PIL import Image

LOGGER_NAME = "scoreko.manage"
REGISTRY_FILENAME = "registry.json"
ACTIONS = ("rename", "thumbs", "optimize", "sizes", "steam", "all")
IMAGE_EXTENSIONS = (".png", ".jpg", ".jpeg", ".webp", ".avif")

# Optimization settings
HEADER_MAX_SIZE = (920, 430)
HEADER_QUALITY = 85

HERO_MAX_SIZE = (1920, 620)
HERO_QUALITY = 82
HERO_SIZE_THRESHOLD = 500 * 1024  # 500 KB

LOGO_MAX_WIDTH = 640
LOGO_SIZE_THRESHOLD = 200 * 1024  # 200 KB
LOGO_QUALITY = 85

THUMB_SIZE = (220, 220)
THUMB_QUALITY = 75

# Steam asset fetching (same resolution strategy as steampoacher.com)
STEAM_ASSETS = ("header", "hero", "logo")
STEAM_STORE_BROWSE_URL = "https://api.steampowered.com/IStoreBrowseService/GetItems/v1/"
STEAM_STORE_ASSETS_BASE = "https://shared.steamstatic.com/store_item_assets/"
STEAM_CDN_BASE = "https://cdn.cloudflare.steamstatic.com/steam/apps/"
STEAM_REQUEST_TIMEOUT = 15
STEAM_USER_AGENT = "scoreko-packs-manage/1.0"


@dataclass(frozen=True)
class PackPaths:
    pack_dir: Path
    manifest_path: Path
    characters_dir: Path


@dataclass(frozen=True)
class RunConfig:
    action: str
    dry_run: bool = False
    force: bool = False
    steam_assets: tuple[str, ...] = STEAM_ASSETS


@dataclass
class StepResult:
    step: str
    processed: int = 0
    changed: int = 0
    skipped: int = 0
    warnings: int = 0
    errors: int = 0
    detail: str = ""


@dataclass
class PackResult:
    pack_id: str
    pack_name: str
    steps: list[StepResult] = field(default_factory=list)

    @property
    def changed(self) -> int:
        return sum(s.changed for s in self.steps)

    @property
    def warnings(self) -> int:
        return sum(s.warnings for s in self.steps)

    @property
    def errors(self) -> int:
        return sum(s.errors for s in self.steps)



def _enable_windows_vt() -> bool:
    """Enable Virtual Terminal Processing on Windows stdout without spawning a shell."""
    if sys.platform != "win32":
        return True
    try:
        kernel32 = ctypes.windll.kernel32
        std_output_handle = -11
        enable_vt_processing = 0x0004
        handle = kernel32.GetStdHandle(std_output_handle)
        if handle in (0, -1):
            return False
        mode = ctypes.c_uint32()
        if not kernel32.GetConsoleMode(handle, ctypes.byref(mode)):
            return False
        if mode.value & enable_vt_processing:
            return True
        return bool(kernel32.SetConsoleMode(handle, mode.value | enable_vt_processing))
    except Exception:
        return False


def _supports_unicode(stream: TextIO) -> bool:
    encoding = getattr(stream, "encoding", None) or "ascii"
    try:
        "✓·→─".encode(encoding)
        return True
    except (LookupError, UnicodeEncodeError):
        return False


class Terminal:
    """TTY-aware ANSI styling and symbol helper with NO_COLOR and ASCII fallbacks."""

    _CODES = {
        "reset": "\033[0m",
        "bold": "\033[1m",
        "dim": "\033[2m",
        "red": "\033[91m",
        "green": "\033[92m",
        "yellow": "\033[93m",
        "blue": "\033[94m",
        "cyan": "\033[96m",
    }

    def __init__(self, stream: TextIO = sys.stdout, no_color: bool = False) -> None:
        self.stream = stream
        self.is_tty = bool(getattr(stream, "isatty", lambda: False)())
        self.use_color = self._detect_color(no_color)
        self.use_unicode = _supports_unicode(stream)

        if self.use_unicode:
            self.sym_ok = "✓"
            self.sym_skip = "·"
            self.sym_warn = "!"
            self.sym_err = "✗"
            self.sym_arrow = "→"
            self.sym_rule = "─"
        else:
            self.sym_ok = "+"
            self.sym_skip = "-"
            self.sym_warn = "!"
            self.sym_err = "x"
            self.sym_arrow = "->"
            self.sym_rule = "-"

    def _detect_color(self, no_color: bool) -> bool:
        if no_color or os.environ.get("NO_COLOR", "") != "":
            return False
        if os.environ.get("FORCE_COLOR", "") not in ("", "0"):
            return True
        if not self.is_tty:
            return False
        if sys.platform == "win32":
            return _enable_windows_vt() or bool(
                os.environ.get("WT_SESSION") or os.environ.get("TERM")
            )
        return True

    @property
    def width(self) -> int:
        cols = shutil.get_terminal_size((80, 24)).columns
        return min(max(cols, 60), 88)

    def style(self, text: str, *styles: str) -> str:
        if not self.use_color or not styles:
            return text
        prefix = "".join(self._CODES[s] for s in styles if s in self._CODES)
        if not prefix:
            return text
        return f"{prefix}{text}{self._CODES['reset']}"

    def bold(self, text: str) -> str:
        return self.style(text, "bold")

    def dim(self, text: str) -> str:
        return self.style(text, "dim")

    def ok(self, text: str) -> str:
        return self.style(text, "green")

    def warn(self, text: str) -> str:
        return self.style(text, "yellow")

    def err(self, text: str) -> str:
        return self.style(text, "red")

    def accent(self, text: str) -> str:
        return self.style(text, "cyan")

    def rule(self, width: int | None = None) -> str:
        return self.dim(self.sym_rule * (width or self.width))

    def clear(self) -> None:
        if self.is_tty and self.use_color:
            self.stream.write("\033[H\033[2J")
            self.stream.flush()


class CliFormatter(logging.Formatter):
    """Formats structured log records into clean, aligned CLI lines."""

    def __init__(self, term: Terminal) -> None:
        super().__init__()
        self.term = term

    def format(self, record: logging.LogRecord) -> str:
        msg = record.getMessage()
        kind: str = getattr(record, "kind", "")
        step: str = getattr(record, "step", "")
        indent: int = getattr(record, "indent", 0)

        if not kind:
            if record.levelno >= logging.ERROR:
                kind = "err"
            elif record.levelno >= logging.WARNING:
                kind = "warn"
            elif record.levelno <= logging.DEBUG:
                kind = "skip"
            else:
                kind = "plain"

        pad = "  " * indent
        if kind == "plain":
            return f"{pad}{msg}"

        badge = self._format_badge(kind)
        if step:
            step_col = f"{step:<9}"
            step_styled = self.term.dim(step_col) if kind == "skip" else self.term.bold(step_col)
            return f"{pad}{badge} {step_styled} {msg}"
        return f"{pad}{badge} {msg}"

    def _format_badge(self, kind: str) -> str:
        if kind == "ok":
            return self.term.ok(f"{self.term.sym_ok:<3}")
        if kind == "dry":
            return self.term.warn("DRY")
        if kind == "skip":
            return self.term.dim(f"{self.term.sym_skip:<3}")
        if kind == "warn":
            return self.term.warn("WRN")
        if kind == "err":
            return self.term.err("ERR")
        return "   "


def configure_logging(term: Terminal, verbosity: int = 0) -> logging.Logger:
    """Configure the unified scoreko.manage logger on stdout."""
    log = logging.getLogger(LOGGER_NAME)
    log.handlers.clear()
    log.propagate = False

    if verbosity < 0:
        level = logging.WARNING
    elif verbosity > 0:
        level = logging.DEBUG
    else:
        level = logging.INFO

    handler = logging.StreamHandler(term.stream)
    handler.setFormatter(CliFormatter(term))
    handler.setLevel(level)

    log.setLevel(level)
    log.addHandler(handler)
    return log


class ConsoleUI:
    """High-level reporting facade backed by the unified logger."""

    def __init__(self, term: Terminal, logger: logging.Logger, verbosity: int = 0) -> None:
        self.term = term
        self.logger = logger
        self.verbosity = verbosity

    def emit(
        self,
        message: str,
        *,
        kind: str = "plain",
        step: str = "",
        indent: int = 0,
        level: int = logging.INFO,
    ) -> None:
        self.logger.log(level, message, extra={"kind": kind, "step": step, "indent": indent})

    def ok(self, step: str, message: str, indent: int = 1) -> None:
        self.emit(message, kind="ok", step=step, indent=indent, level=logging.INFO)

    def dry(self, step: str, message: str, indent: int = 1) -> None:
        self.emit(message, kind="dry", step=step, indent=indent, level=logging.INFO)

    def skip(self, step: str, message: str, indent: int = 1, verbose_only: bool = False) -> None:
        level = logging.DEBUG if verbose_only else logging.INFO
        self.emit(
            self.term.dim(message),
            kind="skip",
            step=step,
            indent=indent,
            level=level,
        )

    def warn(self, step: str, message: str, indent: int = 1) -> None:
        self.emit(message, kind="warn", step=step, indent=indent, level=logging.WARNING)

    def err(self, step: str, message: str, indent: int = 1) -> None:
        self.emit(message, kind="err", step=step, indent=indent, level=logging.ERROR)

    def run_header(self, config: RunConfig, pack_count: int) -> None:
        mode = self.term.warn("DRY-RUN") if config.dry_run else self.term.ok("LIVE")
        parts = [
            self.term.bold("scoreko-packs"),
            f"{self.term.dim('action=')}{self.term.accent(config.action)}",
            f"{self.term.dim('packs=')}{pack_count}",
            f"{self.term.dim('mode=')}{mode}",
        ]
        if config.force and config.action in ("thumbs", "all"):
            parts.append(f"{self.term.dim('force=')}{self.term.warn('on')}")
        if config.action == "steam":
            parts.append(f"{self.term.dim('assets=')}{','.join(config.steam_assets)}")
        self.emit("  ".join(parts))
        self.emit(self.term.rule())

    def pack_header(self, index: int, total: int, name: str, pack_id: str) -> None:
        counter = self.term.accent(f"[{index}/{total}]")
        title = self.term.bold(name)
        slug = self.term.dim(f"({pack_id})")
        self.emit(f"\n{counter} {title}  {slug}")

    def run_summary(
        self,
        results: list[PackResult],
        elapsed_s: float,
        dry_run: bool,
        registry_note: str = "",
    ) -> None:
        total_packs = len(results)
        total_changed = sum(r.changed for r in results)
        total_warnings = sum(r.warnings for r in results)
        total_errors = sum(r.errors for r in results)

        if registry_note:
            self.emit("")
            self.emit(registry_note, kind="dry" if dry_run else "ok", step="registry", indent=0)

        self.emit("")
        self.emit(self.term.rule(), level=logging.WARNING if self.verbosity < 0 else logging.INFO)

        def plural(n: int, singular: str, plural_form: str) -> str:
            return f"{n} {singular if n == 1 else plural_form}"

        changes_text = (
            f"{total_changed} planned"
            if dry_run
            else plural(total_changed, "change", "changes")
        )
        warn_text = plural(total_warnings, "warning", "warnings")
        err_text = plural(total_errors, "error", "errors")

        warn_str = self.term.warn(warn_text) if total_warnings else self.term.dim(warn_text)
        err_str = self.term.err(err_text) if total_errors else self.term.dim(err_text)
        chg_str = (
            self.term.ok(changes_text)
            if total_changed and not dry_run
            else (
                self.term.warn(changes_text)
                if total_changed
                else self.term.dim(changes_text)
            )
        )

        sep = self.term.dim(f" {self.term.sym_skip} ")
        line = (
            f"{self.term.bold('Summary')}  "
            f"{plural(total_packs, 'pack', 'packs')}{sep}{chg_str}{sep}{warn_str}{sep}{err_str}"
            f"  {self.term.dim(f'({elapsed_s:.2f}s)')}"
        )
        summary_level = logging.WARNING if self.verbosity < 0 else logging.INFO
        self.emit(line, level=summary_level)



def get_root() -> Path:
    return Path(__file__).parent.resolve()


def get_registry_path(root: Path) -> Path:
    return root / REGISTRY_FILENAME


def atomic_write_text(path: Path, content: str) -> None:
    temp_path = path.with_name(f".{path.name}.tmp")
    try:
        temp_path.write_text(content, encoding="utf-8")
        temp_path.replace(path)
    except Exception:
        if temp_path.exists():
            temp_path.unlink(missing_ok=True)
        raise


def atomic_write_bytes(path: Path, data: bytes) -> None:
    temp_path = path.with_name(f".{path.name}.tmp")
    try:
        temp_path.write_bytes(data)
        temp_path.replace(path)
    except Exception:
        if temp_path.exists():
            temp_path.unlink(missing_ok=True)
        raise


def load_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def save_json(path: Path, data: dict, dry_run: bool = False) -> bool:
    content = json.dumps(data, indent=2, ensure_ascii=False) + "\n"
    if path.exists() and path.read_text(encoding="utf-8") == content:
        return False
    if not dry_run:
        atomic_write_text(path, content)
    return True


def format_bytes(size: int) -> str:
    if size < 1024:
        return f"{size} B"
    if size < 1024 * 1024:
        return f"{size / 1024:.1f} KB"
    return f"{size / (1024 * 1024):.1f} MB"


def get_file_sha256(path: Path) -> str:
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def normalize(text: str) -> str:
    text = Path(text).stem.lower().strip()
    text = unicodedata.normalize("NFKD", text)
    text = text.encode("ascii", "ignore").decode("ascii")
    return re.sub(r"[^a-z0-9]", "", text)


def encode_webp(img: Image.Image, quality: int, method: int = 6) -> bytes:
    has_alpha = img.mode in ("RGBA", "LA", "PA") or (
        img.mode == "P" and "transparency" in img.info
    )
    output_img = img.convert("RGBA") if has_alpha else img.convert("RGB")
    buffer = io.BytesIO()
    output_img.save(buffer, "WEBP", quality=quality, method=method)
    return buffer.getvalue()


def get_pack_paths(root: Path, pack_id: str) -> PackPaths:
    pack_dir = root / pack_id
    return PackPaths(
        pack_dir=pack_dir,
        manifest_path=pack_dir / "manifest.json",
        characters_dir=pack_dir / "characters",
    )


def validate_pack_paths(paths: PackPaths, ui: ConsoleUI, step: str) -> bool:
    if not paths.manifest_path.exists():
        ui.err(step, f"{paths.pack_dir.name}: manifest.json not found")
        return False
    if not paths.characters_dir.exists():
        ui.err(step, f"{paths.pack_dir.name}: characters folder not found")
        return False
    return True


def get_image_files(characters_dir: Path) -> list[Path]:
    return sorted(
        (
            file
            for file in characters_dir.iterdir()
            if file.is_file()
            and file.suffix.lower() in IMAGE_EXTENSIONS
            and not file.name.lower().endswith("-thumb.webp")
        ),
        key=lambda p: p.name.lower(),
    )


def build_character_lookup(characters: list[dict]) -> dict[str, str]:
    lookup: dict[str, str] = {}
    for character in characters:
        name = character.get("name")
        slug = character.get("slug")
        if not name or not slug:
            continue
        lookup[normalize(name)] = slug
    return lookup


def find_character_image(characters_dir: Path, slug: str) -> Path | None:
    for ext in IMAGE_EXTENSIONS:
        candidate = characters_dir / f"{slug}{ext}"
        if candidate.exists():
            return candidate
    return None


def ordered_character_payload(character: dict) -> dict:
    ordered: dict = {}
    for key in ("name", "slug", "dlc", "sizeBytes", "sha256", "thumbSha256"):
        if key in character:
            ordered[key] = character[key]
    for key, value in character.items():
        if key not in ordered:
            ordered[key] = value
    return ordered


def format_manifest_content(manifest: dict) -> str:
    manifest_copy = dict(manifest)
    characters = manifest_copy.pop("characters", [])

    base_json = json.dumps(manifest_copy, indent=2, ensure_ascii=False)
    if base_json.endswith("\n}"):
        base_json = base_json[:-2]
    else:
        base_json = base_json[:-1]

    if characters:
        character_lines = [
            "    " + json.dumps(ordered_character_payload(c), ensure_ascii=False)
            for c in characters
        ]
        characters_json = '  "characters": [\n' + ",\n".join(character_lines) + "\n  ]\n}"
    else:
        characters_json = '  "characters": []\n}'

    return base_json + ",\n" + characters_json + "\n"


def write_manifest(manifest_path: Path, manifest: dict, dry_run: bool = False) -> bool:
    final_content = format_manifest_content(manifest)
    if manifest_path.exists() and manifest_path.read_text(encoding="utf-8") == final_content:
        return False
    if not dry_run:
        atomic_write_text(manifest_path, final_content)
    return True



def rename_images(paths: PackPaths, ui: ConsoleUI, dry_run: bool = False) -> StepResult:
    result = StepResult(step="rename")
    if not validate_pack_paths(paths, ui, "rename"):
        result.errors += 1
        return result

    manifest = load_json(paths.manifest_path)
    characters = manifest.get("characters", [])
    lookup = build_character_lookup(characters)
    image_files = get_image_files(paths.characters_dir)

    if not image_files:
        ui.warn("rename", f"no character images found in {paths.pack_dir.name}")
        result.warnings += 1
        return result

    arrow = ui.term.sym_arrow
    for image_file in image_files:
        result.processed += 1
        normalized_filename = normalize(image_file.name)
        matched_slug: str | None = None

        if normalized_filename in lookup:
            matched_slug = lookup[normalized_filename]
        else:
            matches = [
                slug
                for normalized_name, slug in lookup.items()
                if normalized_name in normalized_filename
                or normalized_filename in normalized_name
            ]
            if len(matches) == 1:
                matched_slug = matches[0]
            elif len(matches) > 1:
                ui.warn("rename", f"multiple matches for {image_file.name}")
                result.warnings += 1
                continue

        if matched_slug is None:
            ui.warn("rename", f"no character match for {image_file.name}")
            result.warnings += 1
            continue

        new_filename = matched_slug + image_file.suffix.lower()
        new_path = paths.characters_dir / new_filename

        if image_file.name == new_filename:
            result.skipped += 1
            ui.skip("rename", f"{image_file.name} (already matched)", verbose_only=True)
            continue

        if image_file.name.lower() != new_filename.lower() and new_path.exists():
            ui.warn("rename", f"target already exists: {new_filename}")
            result.warnings += 1
            continue

        if dry_run:
            ui.dry("rename", f"{image_file.name} {arrow} {new_filename}")
        else:
            image_file.rename(new_path)
            ui.ok("rename", f"{image_file.name} {arrow} {new_filename}")
        result.changed += 1

    if result.changed == 0 and result.warnings == 0:
        ui.skip("rename", f"0 renamed ({result.processed} checked)")
    return result


def generate_thumbnails(
    paths: PackPaths,
    ui: ConsoleUI,
    dry_run: bool = False,
    force: bool = False,
) -> StepResult:
    result = StepResult(step="thumbs")
    if not paths.characters_dir.exists():
        ui.err("thumbs", f"{paths.pack_dir.name}: characters folder not found")
        result.errors += 1
        return result

    source_files = sorted(
        (
            file
            for file in paths.characters_dir.iterdir()
            if file.is_file()
            and file.suffix.lower() in IMAGE_EXTENSIONS
            and not file.name.lower().endswith("-thumb.webp")
        ),
        key=lambda p: p.name.lower(),
    )

    for file in source_files:
        result.processed += 1
        thumb_name = f"{file.stem}-thumb.webp"
        thumb_path = paths.characters_dir / thumb_name

        needs_generate = force or not thumb_path.exists()

        if not needs_generate:
            result.skipped += 1
            ui.skip("thumbs", f"{thumb_name} (up-to-date)", verbose_only=True)
            continue

        if dry_run:
            result.changed += 1
            ui.skip("thumbs", f"would generate {thumb_name}", verbose_only=True)
            continue

        try:
            with Image.open(file) as img:
                img.thumbnail(THUMB_SIZE, Image.Resampling.LANCZOS)
                webp_bytes = encode_webp(img, quality=THUMB_QUALITY, method=4)
            atomic_write_bytes(thumb_path, webp_bytes)
            result.changed += 1
            ui.skip("thumbs", f"generated {thumb_name}", verbose_only=True)
        except Exception as exc:
            ui.err("thumbs", f"failed for {file.name}: {exc}")
            result.errors += 1

    if result.changed > 0:
        if dry_run:
            ui.dry("thumbs", f"{result.changed} to generate ({result.skipped} up-to-date)")
        else:
            ui.ok("thumbs", f"{result.changed} generated ({result.skipped} up-to-date)")
    elif result.errors == 0:
        ui.skip("thumbs", f"0 generated ({result.skipped} up-to-date)")

    return result


def _optimize_image(
    image_path: Path,
    label: str,
    max_size: tuple[int, int],
    size_threshold: int,
    quality: int,
    ui: ConsoleUI,
    dry_run: bool,
    enforce_dims: bool = True,
) -> tuple[bool, bool]:
    """Optimize a single pack asset. Returns (changed, errored)."""
    if not image_path.exists():
        return False, False

    arrow = ui.term.sym_arrow
    try:
        original_size = image_path.stat().st_size
        with Image.open(image_path) as img:
            original_dims = img.size
            needs_resize = enforce_dims and (
                img.width > max_size[0] or img.height > max_size[1]
            )

            if not needs_resize and original_size <= size_threshold:
                ui.skip(
                    "optimize",
                    f"{label} already optimal ({original_dims[0]}x{original_dims[1]}, {format_bytes(original_size)})",
                    verbose_only=True,
                )
                return False, False

            if img.width <= max_size[0] and img.height <= max_size[1]:
                target_box = original_dims
            else:
                target_box = max_size

            if dry_run:
                ui.dry(
                    "optimize",
                    f"{label}: {original_dims[0]}x{original_dims[1]} ({format_bytes(original_size)}) {arrow} max {max_size[0]}x{max_size[1]}",
                )
                return True, False

            img.thumbnail(target_box, Image.Resampling.LANCZOS)
            new_dims = img.size
            webp_bytes = encode_webp(img, quality=quality, method=6)

        atomic_write_bytes(image_path, webp_bytes)
        new_size = len(webp_bytes)
        ui.ok(
            "optimize",
            f"{label}: {original_dims[0]}x{original_dims[1]} {arrow} {new_dims[0]}x{new_dims[1]} "
            f"({format_bytes(original_size)} {arrow} {format_bytes(new_size)})",
        )
        return True, False
    except Exception as exc:
        ui.err("optimize", f"{label}: {exc}")
        return False, True


def optimize_pack_images(paths: PackPaths, ui: ConsoleUI, dry_run: bool = False) -> StepResult:
    result = StepResult(step="optimize")
    hero_path = paths.pack_dir / "hero.webp"
    logo_path = paths.pack_dir / "logo.webp"

    logo_max_height = 10_000
    specs = (
        (hero_path, "hero.webp", HERO_MAX_SIZE, HERO_SIZE_THRESHOLD, HERO_QUALITY, True),
        (logo_path, "logo.webp", (LOGO_MAX_WIDTH, logo_max_height), LOGO_SIZE_THRESHOLD, LOGO_QUALITY, False),
    )

    for path, label, max_size, threshold, quality, enforce_dims in specs:
        if not path.exists():
            continue
        result.processed += 1
        changed, errored = _optimize_image(
            path,
            label=label,
            max_size=max_size,
            size_threshold=threshold,
            quality=quality,
            ui=ui,
            dry_run=dry_run,
            enforce_dims=enforce_dims,
        )
        if errored:
            result.errors += 1
        elif changed:
            result.changed += 1
        else:
            result.skipped += 1

    if result.changed == 0 and result.errors == 0:
        ui.skip("optimize", "already optimal")
    return result



def parse_steam_assets(raw: str | None) -> tuple[str, ...]:
    if not raw:
        return STEAM_ASSETS

    selected: list[str] = []
    for part in raw.split(","):
        asset = part.strip().lower()
        if not asset:
            continue
        if asset not in STEAM_ASSETS:
            valid = ", ".join(STEAM_ASSETS)
            raise argparse.ArgumentTypeError(
                f"Invalid asset '{asset}'. Valid options: {valid}"
            )
        if asset not in selected:
            selected.append(asset)

    return tuple(selected) if selected else STEAM_ASSETS


def fetch_steam_store_assets(app_id: int, ui: ConsoleUI) -> dict | None:
    payload = {
        "ids": [{"appid": app_id}],
        "context": {"language": "english", "country_code": "US"},
        "data_request": {"include_assets": True},
    }
    query = urllib.parse.urlencode({"input_json": json.dumps(payload, separators=(",", ":"))})
    url = f"{STEAM_STORE_BROWSE_URL}?{query}"
    req = urllib.request.Request(url, headers={"User-Agent": STEAM_USER_AGENT})

    try:
        with urllib.request.urlopen(req, timeout=STEAM_REQUEST_TIMEOUT) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        items = data.get("response", {}).get("store_items", [])
        if not items:
            return None
        return items[0].get("assets")
    except Exception as exc:
        ui.warn("steam", f"Steam API lookup failed for AppID {app_id}: {exc}")
        return None


def build_steam_api_asset_url(assets: dict | None, api_key: str) -> str | None:
    if not assets:
        return None
    template = assets.get("asset_url_format")
    if not template:
        return None
    filename = assets.get(f"{api_key}_2x") or assets.get(api_key)
    if not filename:
        return None
    path = template.replace("${FILENAME}", filename)
    return f"{STEAM_STORE_ASSETS_BASE}{path}"


def get_steam_asset_candidates(
    app_id: int, asset_kind: str, assets: dict | None
) -> list[str]:
    candidates: list[str | None] = []

    if asset_kind == "header":
        candidates.extend([
            build_steam_api_asset_url(assets, "header"),
            f"{STEAM_CDN_BASE}{app_id}/header_2x.jpg",
            f"{STEAM_CDN_BASE}{app_id}/header.jpg",
        ])
    elif asset_kind == "hero":
        candidates.extend([
            build_steam_api_asset_url(assets, "library_hero"),
            f"{STEAM_CDN_BASE}{app_id}/library_hero_2x.jpg",
            f"{STEAM_CDN_BASE}{app_id}/library_hero.jpg",
        ])
    elif asset_kind == "logo":
        candidates.extend([
            build_steam_api_asset_url(assets, "library_logo"),
            f"{STEAM_STORE_ASSETS_BASE}steam/apps/{app_id}/logo_2x.png",
            f"{STEAM_CDN_BASE}{app_id}/logo_2x.png",
            f"{STEAM_STORE_ASSETS_BASE}steam/apps/{app_id}/logo.png",
            f"{STEAM_CDN_BASE}{app_id}/logo.png",
        ])

    deduped: list[str] = []
    for url in candidates:
        if url and url not in deduped:
            deduped.append(url)
    return deduped


def download_steam_image(urls: list[str]) -> tuple[str, bytes] | None:
    for url in urls:
        req = urllib.request.Request(url, headers={"User-Agent": STEAM_USER_AGENT})
        try:
            with urllib.request.urlopen(req, timeout=STEAM_REQUEST_TIMEOUT) as resp:
                if resp.status != 200:
                    continue
                raw = resp.read()
        except (urllib.error.URLError, TimeoutError, OSError):
            continue

        try:
            with Image.open(io.BytesIO(raw)) as img:
                img.verify()
            return url, raw
        except Exception:
            continue

    return None


def encode_steam_asset_webp(raw_bytes: bytes, asset_kind: str) -> tuple[bytes, tuple[int, int]]:
    with Image.open(io.BytesIO(raw_bytes)) as img:
        if asset_kind == "header":
            img.thumbnail(HEADER_MAX_SIZE, Image.Resampling.LANCZOS)
            quality = HEADER_QUALITY
        elif asset_kind == "hero":
            img.thumbnail(HERO_MAX_SIZE, Image.Resampling.LANCZOS)
            quality = HERO_QUALITY
        elif asset_kind == "logo":
            if img.width > LOGO_MAX_WIDTH:
                target_height = max(1, int(img.height * LOGO_MAX_WIDTH / img.width))
                img.thumbnail((LOGO_MAX_WIDTH, target_height), Image.Resampling.LANCZOS)
            quality = LOGO_QUALITY
        else:
            raise ValueError(f"Unsupported Steam asset kind: {asset_kind}")

        dims = img.size
        return encode_webp(img, quality=quality, method=6), dims


def update_steam_assets(
    paths: PackPaths,
    ui: ConsoleUI,
    assets_to_fetch: tuple[str, ...] = STEAM_ASSETS,
    dry_run: bool = False,
) -> StepResult:
    result = StepResult(step="steam")
    if not paths.manifest_path.exists():
        ui.err("steam", f"{paths.pack_dir.name}: manifest.json not found")
        result.errors += 1
        return result

    manifest = load_json(paths.manifest_path)
    app_id = manifest.get("steamAppId")
    if app_id is None:
        ui.skip("steam", "no steamAppId configured")
        result.skipped += 1
        return result

    try:
        app_id_int = int(app_id)
    except (TypeError, ValueError):
        ui.err("steam", f"invalid steamAppId '{app_id}'")
        result.errors += 1
        return result

    store_assets = fetch_steam_store_assets(app_id_int, ui)
    arrow = ui.term.sym_arrow

    for asset_kind in assets_to_fetch:
        result.processed += 1
        candidates = get_steam_asset_candidates(app_id_int, asset_kind, store_assets)
        downloaded = download_steam_image(candidates)
        if downloaded is None:
            ui.warn("steam", f"{asset_kind}.webp not found on Steam (AppID {app_id_int})")
            result.warnings += 1
            continue

        source_url, raw_bytes = downloaded
        webp_bytes, dims = encode_steam_asset_webp(raw_bytes, asset_kind)
        target_path = paths.pack_dir / f"{asset_kind}.webp"
        size_label = f"{dims[0]}x{dims[1]}, {format_bytes(len(webp_bytes))}"

        if target_path.exists() and target_path.read_bytes() == webp_bytes:
            result.skipped += 1
            ui.skip("steam", f"{asset_kind}.webp unchanged ({size_label})", verbose_only=True)
            continue

        url_suffix = f"  {ui.term.dim(source_url)}" if ui.verbosity > 0 else ""
        if dry_run:
            ui.dry("steam", f"{asset_kind}.webp {arrow} {size_label}{url_suffix}")
        else:
            atomic_write_bytes(target_path, webp_bytes)
            ui.ok("steam", f"{asset_kind}.webp {arrow} {size_label}{url_suffix}")
        result.changed += 1

    if result.changed == 0 and result.warnings == 0 and result.errors == 0:
        ui.skip("steam", f"all {result.skipped} asset(s) unchanged (AppID {app_id_int})")

    return result



def update_pack_sizes(
    paths: PackPaths,
    registry: dict,
    ui: ConsoleUI,
    dry_run: bool = False,
) -> StepResult:
    result = StepResult(step="sizes")
    if not validate_pack_paths(paths, ui, "sizes"):
        result.errors += 1
        return result

    manifest = load_json(paths.manifest_path)
    characters = manifest.get("characters", [])

    total_size_bytes = 0
    valid_character_count = 0

    for character in characters:
        result.processed += 1
        slug = character.get("slug")
        if not slug:
            character["sizeBytes"] = 0
            continue

        image_path = find_character_image(paths.characters_dir, slug)
        if image_path is None:
            character["sizeBytes"] = 0
            ui.warn("sizes", f"missing image for slug '{slug}'")
            result.warnings += 1
            continue

        size = image_path.stat().st_size
        sha256 = get_file_sha256(image_path)

        thumb_path = paths.characters_dir / f"{slug}-thumb.webp"
        if thumb_path.exists():
            size += thumb_path.stat().st_size
            character["thumbSha256"] = get_file_sha256(thumb_path)

        character["sizeBytes"] = size
        character["sha256"] = sha256
        total_size_bytes += size
        valid_character_count += 1

    registry_pack = next(
        (p for p in registry.get("packs", []) if p.get("id") == manifest.get("id")),
        None,
    )
    if registry_pack is not None:
        registry_pack["totalSizeBytes"] = total_size_bytes
        registry_pack["characterCount"] = valid_character_count
        if "gameVersion" in manifest:
            registry_pack["gameVersion"] = manifest["gameVersion"]
        if "palette" in manifest:
            registry_pack["palette"] = copy.deepcopy(manifest["palette"])

    manifest_changed = write_manifest(paths.manifest_path, manifest, dry_run=dry_run)
    sep = ui.term.sym_skip
    stats = f"{valid_character_count} chars {sep} {format_bytes(total_size_bytes)}"

    if manifest_changed:
        result.changed += 1
        if dry_run:
            ui.dry("sizes", f"{stats}  (would update manifest.json)")
        else:
            ui.ok("sizes", f"{stats}  (manifest.json updated)")
    else:
        result.skipped += 1
        ui.skip("sizes", f"{stats}  (manifest.json unchanged)")

    return result



def process_pack(
    root: Path,
    registry: dict,
    pack_id: str,
    pack_name: str,
    config: RunConfig,
    ui: ConsoleUI,
) -> PackResult:
    paths = get_pack_paths(root, pack_id)
    pack_result = PackResult(pack_id=pack_id, pack_name=pack_name)

    if config.action == "rename":
        pack_result.steps.append(rename_images(paths, ui, dry_run=config.dry_run))
    elif config.action == "thumbs":
        pack_result.steps.append(
            generate_thumbnails(paths, ui, dry_run=config.dry_run, force=config.force)
        )
    elif config.action == "optimize":
        pack_result.steps.append(optimize_pack_images(paths, ui, dry_run=config.dry_run))
    elif config.action == "sizes":
        pack_result.steps.append(update_pack_sizes(paths, registry, ui, dry_run=config.dry_run))
    elif config.action == "steam":
        pack_result.steps.append(
            update_steam_assets(
                paths,
                ui,
                assets_to_fetch=config.steam_assets,
                dry_run=config.dry_run,
            )
        )
    elif config.action == "all":
        pack_result.steps.append(rename_images(paths, ui, dry_run=config.dry_run))
        pack_result.steps.append(
            generate_thumbnails(paths, ui, dry_run=config.dry_run, force=config.force)
        )
        pack_result.steps.append(optimize_pack_images(paths, ui, dry_run=config.dry_run))
        pack_result.steps.append(update_pack_sizes(paths, registry, ui, dry_run=config.dry_run))

    return pack_result


def execute_run(
    root: Path,
    registry: dict,
    pack_ids: list[str],
    config: RunConfig,
    ui: ConsoleUI,
) -> list[PackResult]:
    started = time.perf_counter()
    registry_before = copy.deepcopy(registry)
    pack_names = {p["id"]: p.get("name", p["id"]) for p in registry.get("packs", [])}

    ui.run_header(config, len(pack_ids))

    results: list[PackResult] = []
    total = len(pack_ids)
    for idx, pack_id in enumerate(pack_ids, start=1):
        name = pack_names.get(pack_id, pack_id)
        ui.pack_header(idx, total, name, pack_id)
        results.append(process_pack(root, registry, pack_id, name, config, ui))

    registry_note = ""
    if config.action in ("sizes", "all"):
        registry_changed = registry != registry_before
        if registry_changed:
            registry["updatedAt"] = datetime.now().strftime("%Y-%m-%d")
            save_json(get_registry_path(root), registry, dry_run=config.dry_run)
            registry_note = (
                "would update registry.json" if config.dry_run else "registry.json updated"
            )
        else:
            ui.skip("registry", "registry.json unchanged", indent=0, verbose_only=True)

    elapsed = time.perf_counter() - started
    ui.run_summary(results, elapsed_s=elapsed, dry_run=config.dry_run, registry_note=registry_note)
    return results



def interactive_menu(
    root: Path,
    ui: ConsoleUI,
    initial_pack: str | None = None,
    initial_dry_run: bool = False,
    initial_force: bool = False,
    steam_assets: tuple[str, ...] = STEAM_ASSETS,
) -> None:
    """Interactive console interface for Scoreko Packs maintenance."""
    term = ui.term
    selected_pack_id: str | None = initial_pack
    dry_run: bool = initial_dry_run
    force_thumbs: bool = initial_force
    first_run = True

    action_map = {
        "4": "all",
        "5": "rename",
        "6": "thumbs",
        "7": "optimize",
        "8": "sizes",
        "9": "steam",
    }

    while True:
        registry = load_json(get_registry_path(root))
        available_packs = [p for p in registry.get("packs", []) if (root / p["id"]).is_dir()]

        if selected_pack_id and not any(p["id"] == selected_pack_id for p in available_packs):
            ui.warn("menu", f"pack '{selected_pack_id}' not found; resetting to ALL PACKS", indent=0)
            selected_pack_id = None

        if first_run:
            term.clear()
            first_run = False

        if selected_pack_id:
            match = next((p for p in available_packs if p["id"] == selected_pack_id), None)
            display_name = match.get("name", selected_pack_id) if match else selected_pack_id
            pack_label = f"{term.bold(display_name)} {term.dim(f'({selected_pack_id})')}"
        else:
            pack_label = f"{term.bold('ALL PACKS')} {term.dim(f'({len(available_packs)} packs)')}"

        mode_label = (
            f"{term.warn('DRY-RUN')} {term.dim('(preview only)')}"
            if dry_run
            else f"{term.ok('LIVE')} {term.dim('(writes to disk)')}"
        )
        force_label = term.warn("ON") if force_thumbs else term.dim("OFF")

        w = 64
        print(f"\n{term.bold('SCOREKO PACKS MAINTENANCE')}")
        print(term.rule(w))
        print(f"  {term.dim('Target       :')} {pack_label}")
        print(f"  {term.dim('Mode         :')} {mode_label}")
        print(f"  {term.dim('Force thumbs :')} {force_label}")
        print(f"  {term.dim('Steam assets :')} {term.dim(', '.join(steam_assets))}")
        print(term.rule(w))
        print(f"  {term.accent('CONFIG')}")
        print(f"   [{term.accent('1')}] Select Target Pack")
        print(f"   [{term.accent('2')}] Toggle Dry-Run Mode")
        print(f"   [{term.accent('3')}] Toggle Force Regenerate Thumbnails")
        print()
        print(f"  {term.accent('ACTIONS')}")
        print(f"   [{term.accent('4')}] {term.bold('Run ALL')} {term.dim('(rename + thumbs + optimize + sizes)')}")
        print(f"   [{term.accent('5')}] Rename Character Images {term.dim('(match manifest slugs)')}")
        print(f"   [{term.accent('6')}] Generate Thumbnails {term.dim('(-thumb.webp)')}")
        print(f"   [{term.accent('7')}] Optimize Hero & Logo {term.dim('(resize & compress)')}")
        print(f"   [{term.accent('8')}] Update Sizes & SHA-256 {term.dim('(manifest & registry)')}")
        print(f"   [{term.accent('9')}] Update Steam Assets {term.dim(f'({', '.join(steam_assets)})')}")
        print()
        print(f"   [{term.accent('0')}] Exit")
        print(term.rule(w))

        try:
            choice = input(f"{term.bold(' > Select [0-9]: ')}").strip()
        except (KeyboardInterrupt, EOFError):
            print(f"\n{term.dim('Exiting interactive mode.')}")
            return

        if choice == "0":
            return

        if choice == "1":
            term.clear()
            print(f"\n{term.bold('SELECT TARGET PACK')}")
            print(term.rule(w))
            all_mark = f" {term.ok('< active')}" if selected_pack_id is None else ""
            print(
                f"  [{term.accent(' 0')}] {term.bold('ALL PACKS')} "
                f"{term.dim(f'({len(available_packs)} packs)')}{all_mark}\n"
            )
            for idx, pack in enumerate(available_packs, start=1):
                p_name = pack.get("name", pack["id"])
                p_id = pack["id"]
                mark = f" {term.ok('< active')}" if p_id == selected_pack_id else ""
                print(
                    f"  [{term.accent(f'{idx:2d}')}] {term.bold(p_name)} "
                    f"{term.dim(f'({p_id})')}{mark}"
                )
            print(term.rule(w))

            try:
                pack_choice = input(
                    f"{term.bold(f' > Pack number [0-{len(available_packs)}] or ID (Enter to cancel): ')}"
                ).strip()
            except (KeyboardInterrupt, EOFError):
                term.clear()
                continue

            term.clear()
            if not pack_choice:
                continue
            if pack_choice == "0":
                selected_pack_id = None
                ui.ok("menu", "target set to ALL PACKS", indent=0)
            elif pack_choice.isdigit():
                num = int(pack_choice)
                if 1 <= num <= len(available_packs):
                    selected_pack_id = available_packs[num - 1]["id"]
                    ui.ok("menu", f"target set to {selected_pack_id}", indent=0)
                else:
                    ui.err("menu", f"invalid pack number '{pack_choice}'", indent=0)
            elif any(p["id"] == pack_choice for p in available_packs):
                selected_pack_id = pack_choice
                ui.ok("menu", f"target set to {selected_pack_id}", indent=0)
            else:
                ui.err("menu", f"pack '{pack_choice}' not found", indent=0)
            continue

        if choice == "2":
            dry_run = not dry_run
            term.clear()
            status = "DRY-RUN (preview only)" if dry_run else "LIVE (writes to disk)"
            ui.ok("menu", f"mode set to {status}", indent=0)
            continue

        if choice == "3":
            force_thumbs = not force_thumbs
            term.clear()
            ui.ok("menu", f"force thumbnails set to {'ON' if force_thumbs else 'OFF'}", indent=0)
            continue

        if choice in action_map:
            action = action_map[choice]
            pack_ids = (
                [selected_pack_id]
                if selected_pack_id
                else [p["id"] for p in available_packs]
            )
            config = RunConfig(
                action=action,
                dry_run=dry_run,
                force=force_thumbs,
                steam_assets=steam_assets,
            )
            print()
            execute_run(root, registry, pack_ids, config, ui)
            try:
                input(f"\n{term.dim('Press Enter to return to menu...')}")
            except (KeyboardInterrupt, EOFError):
                pass
            term.clear()
            continue

        term.clear()
        ui.err("menu", f"invalid selection '{choice}' (expected 0-9)", indent=0)



def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Scoreko Packs Maintenance CLI",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="If run without an action argument, interactive mode is launched automatically.",
    )
    parser.add_argument(
        "action",
        choices=ACTIONS,
        nargs="?",
        default=None,
        help="Action to execute (omit for interactive mode)",
    )
    parser.add_argument("-i", "--interactive", action="store_true", help="Launch interactive menu mode")
    parser.add_argument("--dry-run", action="store_true", help="Preview changes without writing files")
    parser.add_argument("--pack", type=str, help="Specific pack ID to process")
    parser.add_argument(
        "--assets",
        type=parse_steam_assets,
        default=STEAM_ASSETS,
        help="Comma-separated Steam assets to update: header,hero,logo (default: all three)",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="Force regenerate thumbnails even when already up-to-date",
    )
    verbosity = parser.add_mutually_exclusive_group()
    verbosity.add_argument(
        "-v", "--verbose", action="store_true", help="Show skipped/unchanged items and extra details"
    )
    verbosity.add_argument(
        "-q", "--quiet", action="store_true", help="Only show warnings, errors, and final summary"
    )
    parser.add_argument("--no-color", action="store_true", help="Disable ANSI color output")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    verbosity = 1 if args.verbose else (-1 if args.quiet else 0)
    term = Terminal(sys.stdout, no_color=args.no_color)
    logger = configure_logging(term, verbosity=verbosity)
    ui = ConsoleUI(term, logger, verbosity=verbosity)

    root = get_root()
    registry_path = get_registry_path(root)

    if not registry_path.exists():
        ui.err("init", f"{REGISTRY_FILENAME} not found in {root}", indent=0)
        return 1

    try:
        registry = load_json(registry_path)
    except (OSError, json.JSONDecodeError) as exc:
        ui.err("init", f"failed to read {REGISTRY_FILENAME}: {exc}", indent=0)
        return 1

    if args.interactive or args.action is None:
        interactive_menu(
            root,
            ui,
            initial_pack=args.pack,
            initial_dry_run=args.dry_run,
            initial_force=args.force,
            steam_assets=args.assets,
        )
        return 0

    available_ids = [p["id"] for p in registry.get("packs", []) if (root / p["id"]).is_dir()]
    if args.pack:
        pack_dir = root / args.pack
        if not pack_dir.is_dir():
            ui.err("init", f"pack '{args.pack}' not found in {root}", indent=0)
            return 1
        pack_ids = [args.pack]
    else:
        pack_ids = available_ids

    if not pack_ids:
        ui.warn("init", "no pack directories found to process", indent=0)
        return 0

    config = RunConfig(
        action=args.action,
        dry_run=args.dry_run,
        force=args.force,
        steam_assets=args.assets,
    )
    results = execute_run(root, registry, pack_ids, config, ui)
    total_errors = sum(r.errors for r in results)
    return 1 if total_errors > 0 else 0


if __name__ == "__main__":
    sys.exit(main())
