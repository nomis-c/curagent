"""GitHub Action: check live branches for merge conflicts and keep one comment per PR."""

from __future__ import annotations

from datetime import datetime, timezone

from agentsync.board import fetch_board
from agentsync.config import load_config
from agentsync.findings import upsert_marked_comment
from agentsync.gh import get_client
from agentsync.gitops import fetch_all_heads, merge_tree_conflicts, repo_root


MARKER = "<!-- agentsync:conflicts -->"


def _comment_body(rows: list[tuple[str, list[str]]], base: str) -> str:
    now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    lines = [MARKER]
    if not rows:
        lines.append(f"✅ No merge conflicts with {base} or other live agent PRs.")
    else:
        lines.append("| with | files |")
        lines.append("|---|---|")
        for label, files in rows:
            file_text = ", ".join(f"`{name}`" for name in files) if files else "—"
            lines.append(f"| {label} | {file_text} |")
    lines.append("")
    lines.append(f"_Updated {now} by the agentsync workflow._")
    return "\n".join(lines) + "\n"


def run_ci() -> int:
    root = repo_root()
    cfg = load_config(root)
    client = get_client()
    fetch_all_heads(root)
    entries = fetch_board(client, cfg, cwd=root)

    conflicts: dict[int, list[tuple[str, list[str]]]] = {entry.number: [] for entry in entries}
    failed: set[int] = set()

    for entry in entries:
        files = merge_tree_conflicts(f"origin/{cfg.base}", f"origin/{entry.head}", cwd=root)
        if files is None:
            failed.add(entry.number)
        elif files:
            conflicts[entry.number].append((f"`{cfg.base}`", files))

    for i, left in enumerate(entries):
        for right in entries[i + 1 :]:
            files = merge_tree_conflicts(f"origin/{left.head}", f"origin/{right.head}", cwd=root)
            if files is None:
                failed.add(left.number)
                failed.add(right.number)
            elif files:
                conflicts[left.number].append((f"#{right.number} @{right.status.login}", files))
                conflicts[right.number].append((f"#{left.number} @{left.status.login}", files))

    for entry in entries:
        if entry.number in failed:
            continue
        rows = conflicts[entry.number]
        body = _comment_body(rows, cfg.base)
        upsert_marked_comment(
            client,
            entry.number,
            MARKER,
            body,
            create=bool(rows),
        )
    return 0
