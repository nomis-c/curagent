"""Fetch live PRs, validate status blocks, cache, and compute staleness."""

from __future__ import annotations

import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from agentsync.config import Config
from agentsync.gh import GitHubClient, PullRequest
from agentsync.state import load_board_cache, save_board_cache
from agentsync.status import Status, parse_block, parse_heartbeat


ALLOWED_ASSOCIATIONS = {"OWNER", "MEMBER", "COLLABORATOR"}


@dataclass
class BoardEntry:
    number: int
    title: str
    url: str
    head: str
    author: str
    status: Status
    updated_at: str = ""

    def computed_state(self, stale_minutes: int) -> str:
        return self.status.computed_state(stale_minutes)

    def age_seconds(self, now: datetime | None = None) -> int:
        now = now or datetime.now(timezone.utc)
        if not self.status.heartbeat:
            return 0
        return max(0, int((now - parse_heartbeat(self.status.heartbeat)).total_seconds()))


def _clean_entry(pr: PullRequest) -> BoardEntry | None:
    if pr.author_association not in ALLOWED_ASSOCIATIONS:
        return None
    status = parse_block(pr.body or "")
    if status is None:
        return None
    return BoardEntry(
        number=pr.number,
        title=pr.title,
        url=pr.url,
        head=pr.head,
        author=pr.author or status.login,
        status=status,
        updated_at=pr.updated_at,
    )


def fetch_board(client: GitHubClient, cfg: Config, cwd: Path | None = None) -> list[BoardEntry]:
    owner, name = client.repo()
    entries: list[BoardEntry] = []
    for pr in client.list_live_prs(cfg.label):
        cleaned = _clean_entry(pr)
        if cleaned:
            entries.append(cleaned)
    save_board_cache(
        {
            "fetched_at": time.time(),
            "repo": f"{owner}/{name}",
            "entries": [_entry_to_cache(e) for e in entries],
        },
        cwd=cwd,
    )
    return entries


def _entry_to_cache(entry: BoardEntry) -> dict[str, Any]:
    return {
        "number": entry.number,
        "title": entry.title,
        "url": entry.url,
        "head": entry.head,
        "author": entry.author,
        "updated_at": entry.updated_at,
        "status": entry.status.to_data(),
    }


def _entry_from_cache(raw: dict[str, Any]) -> BoardEntry | None:
    data = raw.get("status") or {}
    files = []
    from agentsync.status import FileEntry

    for item in data.get("files") or []:
        files.append(
            FileEntry(
                path=str(item.get("path", "")),
                status=str(item.get("status", "touched")),
                ranges=item.get("ranges") or [],
                count=item.get("count"),
            )
        )
    try:
        status = Status(
            login=str(data.get("login") or raw.get("author") or ""),
            goal=str(data.get("goal") or ""),
            state=str(data.get("state") or "active"),
            heartbeat=str(data.get("heartbeat") or ""),
            role=data.get("role"),
            tool=str(data.get("tool") or "grok-build"),
            base=str(data.get("base") or "main"),
            session=str(data.get("session") or ""),
            files=files,
        )
    except Exception:
        return None
    return BoardEntry(
        number=int(raw["number"]),
        title=str(raw.get("title") or ""),
        url=str(raw.get("url") or ""),
        head=str(raw.get("head") or ""),
        author=str(raw.get("author") or status.login),
        status=status,
        updated_at=str(raw.get("updated_at") or ""),
    )


def load_cached_board(cwd: Path | None = None) -> tuple[list[BoardEntry], float]:
    cache = load_board_cache(cwd)
    entries = []
    for raw in cache.get("entries") or []:
        entry = _entry_from_cache(raw)
        if entry:
            entries.append(entry)
    return entries, float(cache.get("fetched_at") or 0)


def board_age(cwd: Path | None = None) -> float:
    cache = load_board_cache(cwd)
    fetched = float(cache.get("fetched_at") or 0)
    if not fetched:
        return 1e9
    return time.time() - fetched


def refresh_if_stale(
    client: GitHubClient,
    cfg: Config,
    max_age: float,
    cwd: Path | None = None,
) -> list[BoardEntry]:
    if board_age(cwd) <= max_age:
        entries, _ = load_cached_board(cwd)
        return entries
    return fetch_board(client, cfg, cwd=cwd)


def format_age(seconds: int) -> str:
    if seconds < 60:
        return f"{seconds}s ago"
    minutes = seconds // 60
    if minutes < 60:
        return f"{minutes} min ago"
    hours = minutes // 60
    if hours < 48:
        return f"{hours} h ago"
    return f"{hours // 24} d ago"


def format_board_lines(
    entries: list[BoardEntry],
    cfg: Config,
    own_pr: int | None = None,
) -> list[str]:
    lines = []
    for entry in entries:
        state = entry.computed_state(cfg.stale_minutes)
        role = f" ({entry.status.role})" if entry.status.role else ""
        mine = " (you)" if own_pr and entry.number == own_pr else ""
        lines.append(
            f'#{entry.number} @{entry.status.login}{role} {state} {format_age(entry.age_seconds())} "{entry.status.goal}"{mine}'
        )
        files = []
        for item in entry.status.files:
            if item.status == "more":
                files.append(f"... {item.count} more")
            elif item.ranges:
                ranges = ", ".join(f"{a}-{b}" for a, b in item.ranges)
                files.append(f"{item.path} {ranges}")
            elif item.status == "planned":
                files.append(f"{item.path} (planned)")
            else:
                files.append(item.path)
        if files:
            lines.append("  " + " · ".join(files))
    return lines
