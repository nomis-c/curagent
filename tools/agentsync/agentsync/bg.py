"""Detached background work: refresh the board, sync if due, post WARNING comments."""

from __future__ import annotations

import time
from pathlib import Path

from agentsync.board import board_age, fetch_board, load_cached_board
from agentsync.cli import collect_files, current_findings, write_status
from agentsync.config import load_config
from agentsync.findings import publish_findings
from agentsync.gh import get_client
from agentsync.gitops import current_branch, repo_root
from agentsync.identity import resolve_identity
from agentsync.state import append_bg_log, file_lock, load_state, save_state, shared_dir


def run_bg() -> int:
    try:
        root = repo_root()
    except Exception:
        return 0
    lock_path = shared_dir(root) / "lock"
    with file_lock(lock_path, blocking=False) as acquired:
        if not acquired:
            return 0
        try:
            _run_bg_locked(root)
        except Exception as exc:
            append_bg_log(f"error: {exc}", root)
    return 0


def _run_bg_locked(root: Path) -> None:
    cfg = load_config(root)
    client = get_client()
    ident = resolve_identity(client, cfg, cwd=root)
    if board_age(root) > cfg.board_ttl:
        fetch_board(client, cfg, cwd=root)
        append_bg_log("board refreshed", root)
    else:
        append_bg_log("board cache still fresh", root)

    state = load_state(root, branch=current_branch(root))
    if not state.get("live"):
        return

    collect_files(cfg, state, root)
    due = (not state.get("last_sync")) or (time.time() - float(state["last_sync"]) >= cfg.sync_interval)
    if due:
        write_status(client, cfg, ident, state, root)
        append_bg_log("status synced", root)

    board, _ = load_cached_board(root)
    paths = list(dict.fromkeys([*(state.get("planned") or []), *list((state.get("touched") or {}).keys())]))
    findings = current_findings(cfg, ident, state, board, paths)
    warnings = [f for f in findings if f.level == "WARNING"]
    if warnings and state.get("pr"):
        keys, action = publish_findings(
            client,
            own_pr=int(state["pr"]),
            own_login=ident["login"],
            findings=warnings,
            commented_keys=state.get("commented_keys") or [],
        )
        state["commented_keys"] = keys
        if action in {"created", "updated"}:
            append_bg_log(f"findings comment {action}", root)
    save_state(state, root)
