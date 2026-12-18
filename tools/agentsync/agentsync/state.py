"""Local state files, atomic writes, and locking. Everything lives inside .git/."""

from __future__ import annotations

import json
import os
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

from agentsync.gitops import git_common_dir, git_dir, is_windows


def shared_dir(cwd: Path | str | None = None) -> Path:
    path = git_common_dir(cwd) / "agentsync"
    path.mkdir(parents=True, exist_ok=True)
    return path


def local_dir(cwd: Path | str | None = None) -> Path:
    path = git_dir(cwd) / "agentsync"
    path.mkdir(parents=True, exist_ok=True)
    return path


def atomic_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + f".{os.getpid()}.tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def read_json(path: Path, default: Any) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return default


def write_json(path: Path, data: Any) -> None:
    atomic_write(path, json.dumps(data, indent=2, sort_keys=True) + "\n")


@contextmanager
def file_lock(path: Path, blocking: bool = True) -> Iterator[bool]:
    path.parent.mkdir(parents=True, exist_ok=True)
    if is_windows():
        yield True
        return
    import fcntl

    fh = open(path, "a+", encoding="utf-8")
    flags = fcntl.LOCK_EX
    if not blocking:
        flags |= fcntl.LOCK_NB
    try:
        try:
            fcntl.flock(fh.fileno(), flags)
        except BlockingIOError:
            yield False
            return
        yield True
    finally:
        try:
            fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
        except OSError:
            pass
        fh.close()


def default_state() -> dict[str, Any]:
    return {
        "branch": "",
        "pr": None,
        "live": False,
        "goal": "",
        "planned": [],
        "touched": {},
        "acks": [],
        "last_sync": 0,
        "last_fetch": 0,
        "commented_keys": [],
        "pending_findings": [],
    }


def load_state(cwd: Path | str | None = None, branch: str | None = None) -> dict[str, Any]:
    path = local_dir(cwd) / "state.json"
    state = default_state()
    stored = read_json(path, {})
    if isinstance(stored, dict):
        state.update(stored)
    if branch is not None and state.get("branch") and state.get("branch") != branch:
        state["pr"] = None
        state["live"] = False
        state["touched"] = {}
        state["acks"] = []
        state["commented_keys"] = []
        state["pending_findings"] = []
        state["branch"] = branch
    return state


def save_state(state: dict[str, Any], cwd: Path | str | None = None) -> None:
    write_json(local_dir(cwd) / "state.json", state)


def load_me(cwd: Path | str | None = None) -> dict[str, Any]:
    return read_json(shared_dir(cwd) / "me.json", {})


def save_me(data: dict[str, Any], cwd: Path | str | None = None) -> None:
    write_json(shared_dir(cwd) / "me.json", data)


def load_board_cache(cwd: Path | str | None = None) -> dict[str, Any]:
    return read_json(shared_dir(cwd) / "board.json", {"fetched_at": 0, "repo": "", "entries": []})


def save_board_cache(data: dict[str, Any], cwd: Path | str | None = None) -> None:
    write_json(shared_dir(cwd) / "board.json", data)


def append_bg_log(message: str, cwd: Path | str | None = None) -> None:
    path = shared_dir(cwd) / "bg.log"
    try:
        if path.exists() and path.stat().st_size > 1_000_000:
            path.write_text("", encoding="utf-8")
        with path.open("a", encoding="utf-8") as fh:
            fh.write(f"{time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())} {message}\n")
    except OSError:
        return
