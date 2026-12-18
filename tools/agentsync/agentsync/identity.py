"""Resolve login, repo, and role. Cached in me.json."""

from __future__ import annotations

from pathlib import Path

from agentsync.config import Config
from agentsync.gh import GitHubClient
from agentsync.state import load_me, save_me


def resolve_identity(client: GitHubClient, cfg: Config, cwd: Path | None = None) -> dict:
    cached = load_me(cwd)
    login = cached.get("login")
    repo = cached.get("repo")
    if not login or not repo:
        login = client.me()
        owner, name = client.repo()
        repo = f"{owner}/{name}"
        cached = {"login": login, "repo": repo, "label_ok": bool(cached.get("label_ok"))}
        save_me(cached, cwd=cwd)
    role = cfg.role_for_login(str(login))
    return {"login": login, "repo": repo, "role": role, "label_ok": bool(cached.get("label_ok"))}


def mark_label_ok(cwd: Path | None = None) -> None:
    cached = load_me(cwd)
    cached["label_ok"] = True
    save_me(cached, cwd=cwd)
