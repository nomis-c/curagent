"""Load .agentsync.toml from the repo root, with defaults."""

from __future__ import annotations

import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


DEFAULTS: dict[str, Any] = {
    "label": "agent-live",
    "base": "main",
    "branch_prefix": "agent/",
    "gate_level": "file",
    "require_claim": True,
    "padding": 5,
    "stale_minutes": 20,
    "sync_interval": 60,
    "board_ttl": 10,
    "max_files": 50,
    "ignore": [".idea/**", "pdocs/**", "data/**", ".env", "uv.lock", "*.lock", ".grok/**", "__pycache__/**", "*.pyc"],
    "contract": ["curagent/schema.py", "AGENTS.md"],
}


def _is_placeholder(value: str) -> bool:
    text = value.strip()
    return not text or (text.startswith("<") and text.endswith(">"))


@dataclass
class Config:
    label: str = "agent-live"
    base: str = "main"
    branch_prefix: str = "agent/"
    gate_level: str = "file"
    require_claim: bool = True
    padding: int = 5
    stale_minutes: int = 20
    sync_interval: int = 60
    board_ttl: int = 10
    max_files: int = 50
    ignore: list[str] = field(default_factory=lambda: list(DEFAULTS["ignore"]))
    contract: list[str] = field(default_factory=lambda: list(DEFAULTS["contract"]))
    people: dict[str, str] = field(default_factory=dict)
    owners: dict[str, list[str]] = field(default_factory=dict)
    root: Path | None = None

    def role_for_login(self, login: str | None) -> str | None:
        if not login:
            return None
        needle = login.lower()
        for role, value in self.people.items():
            if _is_placeholder(str(value)):
                continue
            if str(value).lower() == needle:
                return role
        return None

    def login_for_role(self, role: str | None) -> str | None:
        if not role:
            return None
        value = self.people.get(role)
        if value is None or _is_placeholder(str(value)):
            return None
        return str(value)


def load_config(root: Path) -> Config:
    path = root / ".agentsync.toml"
    data: dict[str, Any] = {}
    if path.is_file():
        with path.open("rb") as fh:
            data = tomllib.load(fh)

    cfg = Config(root=root)
    for key, default in DEFAULTS.items():
        if key in data and data[key] is not None:
            setattr(cfg, key, data[key])
        else:
            setattr(cfg, key, default if not isinstance(default, list) else list(default))

    people = data.get("people") or {}
    cfg.people = {str(k): str(v) for k, v in people.items()}

    owners_raw = data.get("owners") or {}
    owners: dict[str, list[str]] = {}
    for pattern, roles in owners_raw.items():
        if isinstance(roles, str):
            owners[str(pattern)] = [roles]
        else:
            owners[str(pattern)] = [str(r) for r in roles]
    cfg.owners = owners

    cfg.ignore = [str(x) for x in cfg.ignore]
    cfg.contract = [str(x) for x in cfg.contract]
    cfg.padding = int(cfg.padding)
    cfg.stale_minutes = int(cfg.stale_minutes)
    cfg.sync_interval = int(cfg.sync_interval)
    cfg.board_ttl = int(cfg.board_ttl)
    cfg.max_files = int(cfg.max_files)
    cfg.require_claim = bool(cfg.require_claim)
    cfg.gate_level = str(cfg.gate_level)
    return cfg
