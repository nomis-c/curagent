"""Status dataclass and the PR-body block: render, parse, splice."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any


BEGIN = "<!-- agentsync:begin -->"
END = "<!-- agentsync:end -->"
DATA_RE = re.compile(r"<!-- agentsync:data (.*?) -->", re.DOTALL)

STATE_ICONS = {
    "active": "🟢 active",
    "paused": "⏸ paused",
    "done": "✅ done",
    "inactive": "💤 inactive",
}


def utc_now() -> datetime:
    return datetime.now(timezone.utc).replace(microsecond=0)


def format_heartbeat(value: str | datetime | None) -> str:
    if isinstance(value, datetime):
        dt = value.astimezone(timezone.utc)
    elif value:
        dt = parse_heartbeat(value)
    else:
        dt = utc_now()
    return dt.strftime("%Y-%m-%d %H:%M UTC")


def parse_heartbeat(value: str) -> datetime:
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    dt = datetime.fromisoformat(text)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def clean_goal(goal: str) -> str:
    cleaned = "".join(ch for ch in goal if ch.isprintable() or ch in " \t")
    cleaned = " ".join(cleaned.split())
    return cleaned[:200]


def visible_goal(goal: str) -> str:
    return (
        clean_goal(goal)
        .replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
    )


def clean_path(path: str) -> str | None:
    text = path.replace("\\", "/").strip()
    if not text or text.startswith("/") or ".." in text.split("/"):
        return None
    return text


def escape_json_text(payload: str) -> str:
    return payload.replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")


@dataclass
class FileEntry:
    path: str
    status: str = "touched"
    ranges: list[list[int]] = field(default_factory=list)
    count: int | None = None

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {"path": self.path, "status": self.status, "ranges": self.ranges}
        if self.count is not None:
            data["count"] = self.count
        return data


@dataclass
class Status:
    login: str
    goal: str
    state: str = "active"
    heartbeat: str = ""
    role: str | None = None
    tool: str = "grok-build"
    base: str = "main"
    session: str = ""
    files: list[FileEntry] = field(default_factory=list)
    schema: int = 1

    def computed_state(self, stale_minutes: int, now: datetime | None = None) -> str:
        if self.state != "active":
            return self.state
        if not self.heartbeat:
            return "inactive"
        now = now or utc_now()
        age = (now - parse_heartbeat(self.heartbeat)).total_seconds()
        if age > stale_minutes * 60:
            return "inactive"
        return "active"

    def to_data(self, max_files: int = 50) -> dict[str, Any]:
        kept: list[FileEntry] = []
        for entry in self.files:
            if entry.status == "more":
                kept.append(entry)
                continue
            path = clean_path(entry.path)
            if not path:
                continue
            kept.append(FileEntry(path=path, status=entry.status, ranges=entry.ranges, count=entry.count))
        extra = 0
        if len(kept) > max_files:
            extra = len(kept) - max_files
            kept = kept[:max_files]
        files = [entry.to_dict() for entry in kept]
        if extra:
            files.append({"path": "...", "status": "more", "count": extra, "ranges": []})
        return {
            "schema": 1,
            "tool": self.tool,
            "login": self.login,
            "role": self.role,
            "goal": clean_goal(self.goal),
            "state": self.state if self.state in {"active", "paused", "done"} else "active",
            "heartbeat": self.heartbeat or utc_now().strftime("%Y-%m-%dT%H:%M:%SZ"),
            "base": self.base,
            "session": self.session,
            "files": files,
        }


def render_files(files: list[FileEntry]) -> str:
    parts = []
    for entry in files:
        if entry.status == "more":
            parts.append(f"… {entry.count or 0} more")
            continue
        if entry.status == "planned" or not entry.ranges:
            label = f"`{entry.path}`"
            if entry.status == "planned":
                label += " (planned)"
            parts.append(label)
            continue
        ranges = ", ".join(
            f"L{a}" if a == b else f"L{a}–{b}" for a, b in entry.ranges
        )
        parts.append(f"`{entry.path}` {ranges}")
    return " · ".join(parts) if parts else "—"


def render_block(status: Status, max_files: int = 50, stale_minutes: int = 20) -> str:
    data = status.to_data(max_files=max_files)
    shown_state = status.computed_state(stale_minutes)
    who = f"@{status.login}"
    if status.role:
        who += f" ({status.role})"
    who += f" · {status.tool}"
    icon = STATE_ICONS.get(shown_state, shown_state)
    files = [
        FileEntry(
            path=str(item.get("path", "")),
            status=str(item.get("status", "touched")),
            ranges=item.get("ranges") or [],
            count=item.get("count"),
        )
        for item in data["files"]
    ]
    payload = escape_json_text(json.dumps(data, ensure_ascii=False, separators=(",", ":")))
    lines = [
        BEGIN,
        "### 🤖 Agent live",
        "| | |",
        "|---|---|",
        f"| **Who** | {who} |",
        f"| **Goal** | {visible_goal(status.goal)} |",
        f"| **State** | {icon} · heartbeat {format_heartbeat(status.heartbeat)} |",
        f"| **Files** | {render_files(files)} |",
        f"<!-- agentsync:data {payload} -->",
        END,
    ]
    return "\n".join(lines)


def parse_block(body: str) -> Status | None:
    if not body or BEGIN not in body or END not in body:
        return None
    match = DATA_RE.search(body)
    if not match:
        return None
    raw = match.group(1).strip()
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        return None
    if not isinstance(data, dict) or data.get("schema") != 1:
        return None
    files = []
    for item in data.get("files") or []:
        if not isinstance(item, dict) or "path" not in item:
            continue
        files.append(
            FileEntry(
                path=str(item.get("path", "")),
                status=str(item.get("status", "touched")),
                ranges=item.get("ranges") or [],
                count=item.get("count"),
            )
        )
    return Status(
        login=str(data.get("login") or ""),
        goal=clean_goal(str(data.get("goal") or "")),
        state=str(data.get("state") or "active"),
        heartbeat=str(data.get("heartbeat") or ""),
        role=data.get("role"),
        tool=str(data.get("tool") or "grok-build"),
        base=str(data.get("base") or "main"),
        session=str(data.get("session") or ""),
        files=files,
    )


def splice_body(existing: str, block: str) -> str:
    text = existing or ""
    if BEGIN in text and END in text:
        start = text.index(BEGIN)
        stop = text.index(END) + len(END)
        return text[:start] + block + text[stop:]
    if not text:
        return block + "\n"
    return block + "\n\n" + text
