"""Temp git repo with a bare origin, plus a FakeGitHub fixture."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest


def git(cwd: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", *args],
        cwd=cwd,
        text=True,
        capture_output=True,
        check=True,
    )
    return proc.stdout


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    origin = tmp_path / "origin.git"
    work = tmp_path / "work"
    subprocess.run(["git", "init", "--bare", str(origin)], check=True, capture_output=True)
    subprocess.run(["git", "init", str(work)], check=True, capture_output=True)
    git(work, "config", "user.name", "Test User")
    git(work, "config", "user.email", "test@example.com")
    git(work, "checkout", "-b", "main")
    (work / "README.md").write_text("hello\n", encoding="utf-8")
    (work / "curagent").mkdir()
    (work / "curagent" / "http.py").write_text(
        "\n".join(f"line {i}" for i in range(1, 121)) + "\n", encoding="utf-8"
    )
    (work / "curagent" / "schema.py").write_text("schema\n", encoding="utf-8")
    git(work, "add", "README.md", "curagent/http.py", "curagent/schema.py")
    git(work, "commit", "-m", "init")
    git(work, "remote", "add", "origin", str(origin))
    git(work, "push", "-u", "origin", "main")
    return work


@pytest.fixture
def fake_gh():
    from agentsync.gh import FakeGitHub, set_client_factory

    client = FakeGitHub(login="alice", owner="nomis-c", name="curagent")
    set_client_factory(lambda: client)
    yield client
    set_client_factory(None)
