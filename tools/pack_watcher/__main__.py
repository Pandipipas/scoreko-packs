from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path

from .config import discover_packs
from .github_ops import (
    ensure_clean_worktree,
    ensure_labels,
    publish_pack_pr,
    publish_pending_issue,
    reset_to_base,
)
from .http_client import HttpClient, HttpError
from .models import CharacterCandidate, PackAnalysis, PackState
from .sources.mediawiki import fetch_wiki_roster, fetch_wiki_version
from .sources.steam import extract_steam_characters, extract_steam_version, fetch_steam_news
from .sources.streamhelper import fetch_assets_index, fetch_streamhelper_characters
from .updater import apply_pack_analysis
from .validator import validate_repository
from .versions import is_newer_version


def analyze_pack(
    pack: PackState,
    client: HttpClient,
    streamhelper_index: dict | None = None,
) -> PackAnalysis:
    analysis = PackAnalysis(pack=pack)
    chars_by_slug: dict[str, CharacterCandidate] = {}

    if pack.steam_app_id is not None:
        try:
            news = fetch_steam_news(client, pack.steam_app_id)
            steam_ver = extract_steam_version(pack, news)
            if steam_ver is not None:
                analysis.version_update = steam_ver
            for cand in extract_steam_characters(pack, news):
                chars_by_slug.setdefault(cand.slug, cand)
        except HttpError as exc:
            analysis.warnings.append(f"Steam News failed: {exc}")

    if pack.override.wiki_version is not None:
        try:
            wiki_ver = fetch_wiki_version(client, pack)
            if wiki_ver is not None and (
                analysis.version_update is None
                or is_newer_version(analysis.version_update.version, wiki_ver.version)
            ):
                analysis.version_update = wiki_ver
        except HttpError as exc:
            analysis.warnings.append(f"MediaWiki version failed: {exc}")

    if pack.override.wiki_roster is not None:
        try:
            for cand in fetch_wiki_roster(client, pack):
                chars_by_slug[cand.slug] = cand
        except HttpError as exc:
            analysis.warnings.append(f"MediaWiki roster failed: {exc}")

    # StreamHelperAssets wins for names/portraits; keep Steam's unreleased status.
    if streamhelper_index:
        try:
            for cand in fetch_streamhelper_characters(client, pack, streamhelper_index):
                prev = chars_by_slug.get(cand.slug)
                if prev is not None and not prev.released:
                    chars_by_slug[cand.slug] = replace(
                        cand, released=False, release_date=prev.release_date
                    )
                else:
                    chars_by_slug[cand.slug] = cand
        except HttpError as exc:
            analysis.warnings.append(f"StreamHelperAssets failed: {exc}")

    analysis.new_characters = sorted(chars_by_slug.values(), key=lambda c: c.name.lower())
    return analysis


def cmd_validate(repo_root: Path) -> int:
    errors = validate_repository(repo_root)
    if errors:
        print(f"Validation failed with {len(errors)} error(s):")
        for err in errors:
            print(f"  - {err}")
        return 1
    print("All packs and registry.json are valid.")
    return 0


def cmd_run(args: argparse.Namespace, repo_root: Path) -> int:
    packs = discover_packs(repo_root, pack_filter=args.pack)
    if not packs:
        print(f"No matching packs found (filter={args.pack!r}).")
        return 1

    live_github = not args.dry_run and not args.no_github
    if live_github:
        try:
            ensure_clean_worktree(repo_root)
        except RuntimeError as exc:
            print(f"Error: {exc}")
            return 1

    client = HttpClient()
    mode = "DRY-RUN" if args.dry_run else "LIVE"
    print(f"pack-watcher: scanning {len(packs)} pack(s) [{mode}]")

    if live_github:
        ensure_labels(repo_root)

    streamhelper_index: dict = {}
    try:
        streamhelper_index = fetch_assets_index(client)
    except HttpError as exc:
        print(f"  [WARN] StreamHelperAssets index failed: {exc}")

    with ThreadPoolExecutor(max_workers=min(6, len(packs))) as pool:
        analyses = list(pool.map(lambda p: analyze_pack(p, client, streamhelper_index), packs))

    prs_opened = 0
    issues_opened = 0
    packs_with_updates = 0

    for analysis in analyses:
        pack = analysis.pack
        for warn in analysis.warnings:
            print(f"  [WARN] {pack.pack_id}: {warn}")

        if not analysis.has_changes:
            print(f"  [OK]   {pack.pack_id}: up to date (v{pack.game_version}, {len(pack.characters)} chars)")
            continue

        packs_with_updates += 1
        summary_parts: list[str] = []
        if analysis.version_update:
            summary_parts.append(
                f"version {pack.game_version} -> {analysis.version_update.version} "
                f"({analysis.version_update.source_name})"
            )
        if analysis.new_characters:
            names = ", ".join(c.name for c in analysis.new_characters)
            summary_parts.append(f"new character(s): {names}")
        print(f"  [UPD]  {pack.pack_id}: {'; '.join(summary_parts)}")

        if args.dry_run:
            result = apply_pack_analysis(repo_root, analysis, client, dry_run=True)
            if result.added_characters:
                print(
                    f"         -> would download portrait & open PR for: "
                    f"{', '.join(c.name for c in result.added_characters)}"
                )
            if result.pending_characters:
                print(
                    f"         -> no auto-portrait found for: "
                    f"{', '.join(c.name for c in result.pending_characters)}"
                )
            if result.upcoming_characters:
                desc = ", ".join(
                    f"{c.name} ({c.release_date or 'TBD'})" for c in result.upcoming_characters
                )
                print(f"         -> upcoming (would open Draft PR): {desc}")
            continue

        if prs_opened >= args.max_prs:
            print(f"         -> skipped (reached --max-prs={args.max_prs})")
            continue

        if live_github:
            reset_to_base(repo_root, base_branch=args.base_branch)

        result = apply_pack_analysis(repo_root, analysis, client, dry_run=False)
        for warn in result.warnings:
            print(f"  [WARN] {pack.pack_id}: {warn}")

        if not live_github:
            continue

        if result.files_changed or result.upcoming_characters:
            msg = publish_pack_pr(repo_root, analysis, result, base_branch=args.base_branch)
            prs_opened += 1
            print(f"         -> {msg}")
        elif result.pending_characters:
            msg = publish_pending_issue(repo_root, analysis, result)
            issues_opened += 1
            print(f"         -> {msg}")

        reset_to_base(repo_root, base_branch=args.base_branch)

    print(
        f"Done: {len(packs)} scanned, {packs_with_updates} with updates, "
        f"{prs_opened} PR(s), {issues_opened} issue(s)."
    )
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python3 -m tools.pack_watcher",
        description="Watch and validate scoreko-packs.",
    )
    parser.add_argument(
        "--root",
        type=Path,
        default=Path.cwd(),
        help="Repository root directory (default: current working directory)",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("validate", help="Validate registry.json, manifests, images, and hashes")

    run_p = sub.add_parser("run", help="Scan packs for new game versions and characters")
    run_p.add_argument("--pack", default=None, help="Only inspect a single pack ID")
    run_p.add_argument("--dry-run", action="store_true", help="Report findings without writing or pushing")
    run_p.add_argument("--max-prs", type=int, default=5, help="Maximum PRs to open/update per run")
    run_p.add_argument("--base-branch", default="main", help="Base git branch for PRs")
    run_p.add_argument(
        "--no-github",
        action="store_true",
        help="Apply local file changes without creating git branches/PRs",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    repo_root = args.root.resolve()

    if args.command == "validate":
        return cmd_validate(repo_root)
    if args.command == "run":
        return cmd_run(args, repo_root)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
