"""Local state files, atomic writes, and locking. Everything lives inside .git/."""

from __future__ import annotations

import json
import os
import time
from contextlib import contextmanager
from dataclasses import dataclass, field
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


@dataclass
class Session:
    """One working copy's live session. `live` is true only while the published state is active."""

    branch: str = ""
    pr: int | None = None
    live: bool = False
    goal: str = ""
    planned: list[str] = field(default_factory=list)
    touched: dict[str, list] = field(default_factory=dict)
    acks: list[str] = field(default_factory=list)
    last_sync: float = 0
    last_fetch: float = 0
    commented_keys: list[str] = field(default_factory=list)
    pending_findings: list = field(default_factory=list)
    published: str = "paused"

    def set_published(self, published: str) -> None:
        if published not in {"active", "paused", "done"}:
            published = "active"
        self.published = published
        self.live = published == "active"

    def to_dict(self) -> dict[str, Any]:
        return {
            "branch": self.branch,
            "pr": self.pr,
            "live": self.published == "active",
            "published": self.published,
            "goal": self.goal,
            "planned": list(self.planned),
            "touched": self.touched,
            "acks": list(self.acks),
            "last_sync": self.last_sync,
            "last_fetch": self.last_fetch,
            "commented_keys": list(self.commented_keys),
            "pending_findings": list(self.pending_findings),
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> Session:
        published = raw.get("published")
        if published not in {"active", "paused", "done"}:
            published = "active" if raw.get("live") else "paused"
        touched = raw.get("touched") if isinstance(raw.get("touched"), dict) else {}
        pr = raw.get("pr")
        return cls(
            branch=str(raw.get("branch") or ""),
            pr=int(pr) if pr else None,
            live=published == "active",
            goal=str(raw.get("goal") or ""),
            planned=[str(item) for item in raw.get("planned") or []],
            touched=touched,
            acks=[str(item) for item in raw.get("acks") or []],
            last_sync=float(raw.get("last_sync") or 0),
            last_fetch=float(raw.get("last_fetch") or 0),
            commented_keys=[str(item) for item in raw.get("commented_keys") or []],
            pending_findings=list(raw.get("pending_findings") or []),
            published=str(published),
        )


def load_state(cwd: Path | str | None = None, branch: str | None = None) -> Session:
    stored = read_json(local_dir(cwd) / "state.json", {})
    session = Session.from_dict(stored if isinstance(stored, dict) else {})
    if branch is not None and session.branch and session.branch != branch:
        return Session(branch=branch)
    return session


def save_state(session: Session, cwd: Path | str | None = None) -> None:
    write_json(local_dir(cwd) / "state.json", session.to_dict())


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
