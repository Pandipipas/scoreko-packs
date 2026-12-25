from __future__ import annotations

import json
import subprocess
from pathlib import Path

from .models import ApplyResult, PackAnalysis

LABELS = {
    "game-version": ("1d76db", "Game patch version bump"),
    "dlc": ("d93f0b", "New playable character"),
    "unreleased": ("ededed", "Announced character not yet released"),
}


def _run(cmd: list[str], cwd: Path, *, check: bool = True) -> subprocess.CompletedProcess[str]:
    return subprocess.run(cmd, cwd=str(cwd), capture_output=True, text=True, check=check)


def ensure_clean_worktree(repo_root: Path) -> None:
    status = _run(["git", "status", "--porcelain"], cwd=repo_root).stdout.strip()
    if status:
        raise RuntimeError(
            "Working tree has uncommitted changes; commit/stash them or run with --dry-run / --no-github."
        )


def ensure_labels(repo_root: Path) -> None:
    for name, (color, desc) in LABELS.items():
        _run(
            ["gh", "label", "create", name, "--color", color, "--description", desc, "--force"],
            cwd=repo_root,
            check=False,
        )


def build_pr_title(analysis: PackAnalysis, result: ApplyResult) -> str:
    name = analysis.pack.name
    chars = [c.name for c in result.added_characters + result.pending_characters + result.upcoming_characters]
    parts = [name]
    if result.version_updated_to:
        parts.append(f"v{result.version_updated_to}")
    if chars:
        parts.append(f"({', '.join(chars)})")
    return f"update: {' '.join(parts)}"


def build_pr_body(analysis: PackAnalysis, result: ApplyResult) -> str:
    pack = analysis.pack
    only_unreleased = bool(result.upcoming_characters) and not (
        result.version_updated_to or result.added_characters or result.pending_characters
    )
    if only_unreleased:
        intro = f"Adds unreleased character(s) to `{pack.pack_id}` (**{pack.name}**)."
    else:
        intro = f"Updates `{pack.pack_id}` (**{pack.name}**)."

    lines = [intro, ""]

    if analysis.version_update and result.version_updated_to:
        vu = analysis.version_update
        ref = f"[{vu.title}]({vu.source_url})" if vu.source_url else vu.title
        lines.extend(
            [
                "### Version",
                f"`{pack.game_version}` → `{result.version_updated_to}` ({ref})",
                "",
            ]
        )

    if result.added_characters:
        lines.append("### Characters added")
        for char in result.added_characters:
            src = f"[{char.source_name}]({char.source_url})" if char.source_url else char.source_name
            lines.append(f"- **{char.name}** (`{char.slug}`), portrait from {src}")
        lines.extend(["", "Check the downloaded portrait before merging.", ""])

    if result.pending_characters:
        lines.append("### Missing portraits")
        lines.append(
            f"Add `<slug>.webp` in `{pack.pack_id}/characters/` and run "
            f"`python3 manage.py all --pack {pack.pack_id}`:"
        )
        for char in result.pending_characters:
            src = f"[{char.source_name}]({char.source_url})" if char.source_url else char.source_name
            lines.append(f"- [ ] **{char.name}** (`{char.slug}`), from {src}")
        lines.append("")

    if result.upcoming_characters:
        lines.append("### Unreleased characters")
        for char in result.upcoming_characters:
            src = f"[{char.source_name}]({char.source_url})" if char.source_url else char.source_name
            when = f", releases `{char.release_date}`" if char.release_date else ""
            lines.append(f"- [ ] **{char.name}** (`{char.slug}`{when}), from {src}")
        lines.extend(["", "Kept as draft until release.", ""])

    if result.warnings:
        lines.append("### Warnings")
        for warn in result.warnings:
            lines.append(f"- {warn}")
        lines.append("")

    return "\n".join(lines).rstrip() + "\n"


def build_issue_title(analysis: PackAnalysis) -> str:
    return f"{analysis.pack.name}: missing portrait(s) for new character(s)"


def build_issue_body(analysis: PackAnalysis, result: ApplyResult) -> str:
    pack = analysis.pack
    lines = [
        f"New character(s) found for `{pack.pack_id}` (**{pack.name}**) with no portrait available.",
        "",
        "### Checklist",
    ]
    for char in result.pending_characters:
        src = f"[{char.source_name}]({char.source_url})" if char.source_url else char.source_name
        lines.append(f"- [ ] Add `{pack.pack_id}/characters/{char.slug}.webp` for **{char.name}** ({src})")
    lines.extend(
        [
            f"- [ ] Add the entry to `{pack.pack_id}/manifest.json`",
            f"- [ ] Run `python3 manage.py all --pack {pack.pack_id}`",
        ]
    )
    return "\n".join(lines) + "\n"


def reset_to_base(repo_root: Path, base_branch: str = "main") -> None:
    _run(["git", "checkout", base_branch], cwd=repo_root)
    _run(["git", "reset", "--hard", base_branch], cwd=repo_root)
    _run(["git", "clean", "-fd"], cwd=repo_root)


def publish_pack_pr(
    repo_root: Path,
    analysis: PackAnalysis,
    result: ApplyResult,
    *,
    base_branch: str = "main",
) -> str:
    pack_id = analysis.pack.pack_id
    branch = f"update/{pack_id}"
    title = build_pr_title(analysis, result)
    body = build_pr_body(analysis, result)
    is_draft = bool(result.upcoming_characters)

    labels: list[str] = []
    if result.version_updated_to:
        labels.append("game-version")
    if result.added_characters or result.pending_characters or result.upcoming_characters:
        labels.append("dlc")
    if result.upcoming_characters:
        labels.append("unreleased")

    _run(["git", "checkout", "-B", branch], cwd=repo_root)
    if result.files_changed:
        _run(["git", "add", pack_id, "registry.json"], cwd=repo_root)
        _run(["git", "commit", "-m", title], cwd=repo_root)
    else:
        # Empty commit allows opening a Draft PR without dummy files.
        _run(["git", "commit", "--allow-empty", "-m", title], cwd=repo_root)
    _run(["git", "push", "--force-with-lease", "-u", "origin", branch], cwd=repo_root)

    existing_proc = _run(
        ["gh", "pr", "list", "--head", branch, "--state", "open", "--json", "number,isDraft,url"],
        cwd=repo_root,
    )
    existing = json.loads(existing_proc.stdout or "[]")

    if existing:
        pr_num = str(existing[0]["number"])
        edit_cmd = ["gh", "pr", "edit", pr_num, "--title", title, "--body", body]
        for label in labels:
            edit_cmd.extend(["--add-label", label])
        _run(edit_cmd, cwd=repo_root)
        if existing[0].get("isDraft") and not is_draft:
            _run(["gh", "pr", "ready", pr_num], cwd=repo_root, check=False)
            _run(["gh", "pr", "edit", pr_num, "--remove-label", "unreleased"], cwd=repo_root, check=False)
        return f"updated PR #{pr_num}: {existing[0]['url']}"

    cmd = [
        "gh",
        "pr",
        "create",
        "--base",
        base_branch,
        "--head",
        branch,
        "--title",
        title,
        "--body",
        body,
    ]
    for label in labels:
        cmd.extend(["--label", label])
    if is_draft:
        cmd.append("--draft")

    created = _run(cmd, cwd=repo_root)
    return f"created {'draft ' if is_draft else ''}PR: {created.stdout.strip()}"


def publish_pending_issue(
    repo_root: Path,
    analysis: PackAnalysis,
    result: ApplyResult,
) -> str:
    title = build_issue_title(analysis)
    body = build_issue_body(analysis, result)

    existing_proc = _run(
        ["gh", "issue", "list", "--label", "dlc", "--state", "open", "--json", "number,title,url"],
        cwd=repo_root,
    )
    existing = json.loads(existing_proc.stdout or "[]")
    match = next((item for item in existing if item.get("title") == title), None)

    if match:
        issue_num = str(match["number"])
        _run(["gh", "issue", "edit", issue_num, "--body", body], cwd=repo_root)
        return f"updated issue #{issue_num}: {match['url']}"

    created = _run(
        [
            "gh",
            "issue",
            "create",
            "--title",
            title,
            "--body",
            body,
            "--label",
            "dlc",
        ],
        cwd=repo_root,
    )
    return f"created issue: {created.stdout.strip()}"
