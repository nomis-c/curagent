import io
import json
from pathlib import Path

from agentsync.board import fetch_board
from agentsync.cli import main
from agentsync.config import load_config
from agentsync.gh import PullRequest
from agentsync.hooks import run_hook
from agentsync.state import load_state, save_board_cache, save_state
from agentsync.status import FileEntry, Status, render_block


def hook(repo: Path, monkeypatch, event: dict, capsys) -> tuple[int, str]:
    monkeypatch.chdir(repo)
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(event)))
    code = run_hook("pre-tool-use")
    out = capsys.readouterr().out
    return code, out


def edit_event(repo: Path, path: str, tool: str = "search_replace") -> dict:
    return {
        "hookEventName": "pre_tool_use",
        "cwd": str(repo),
        "workspaceRoot": str(repo),
        "toolName": tool,
        "toolInput": {"path": path},
    }


def go_live(repo: Path, fake_gh, monkeypatch, capsys):
    monkeypatch.chdir(repo)
    assert main(["claim", "edit http", "--files", "curagent/http.py"]) == 0
    capsys.readouterr()


def test_not_live_denies(repo: Path, fake_gh, monkeypatch, capsys):
    code, out = hook(repo, monkeypatch, edit_event(repo, "curagent/http.py"), capsys)
    assert code == 2
    payload = json.loads(out)
    assert payload["decision"] == "deny"
    assert "not live" in payload["reason"]


def test_live_without_findings_allows(repo: Path, fake_gh, monkeypatch, capsys):
    go_live(repo, fake_gh, monkeypatch, capsys)
    code, out = hook(repo, monkeypatch, edit_event(repo, "README.md"), capsys)
    assert code == 0
    assert out == ""


def test_unacked_finding_denies_then_ack_allows(repo: Path, fake_gh, monkeypatch, capsys):
    go_live(repo, fake_gh, monkeypatch, capsys)
    other = PullRequest(
        number=12,
        title="[agent] other",
        url="https://github.com/nomis-c/curagent/pull/12",
        is_draft=True,
        head="agent/bob/work",
        base="main",
        body=render_block(
            Status(
                login="bob",
                role="B",
                goal="Europe PMC search",
                heartbeat="2026-12-18T13:04:00Z",
                files=[FileEntry(path="README.md", status="touched", ranges=[[1, 1]])],
            )
        ),
        author="bob",
        labels=["agent-live"],
    )
    fake_gh.seed_pr(other)
    cfg = load_config(repo)
    fetch_board(fake_gh, cfg, cwd=repo)

    code, out = hook(repo, monkeypatch, edit_event(repo, "README.md"), capsys)
    assert code == 2
    assert "agentsync check README.md" in json.loads(out)["reason"]

    monkeypatch.chdir(repo)
    assert main(["ack", "README.md"]) == 0
    code, out = hook(repo, monkeypatch, edit_event(repo, "README.md"), capsys)
    assert code == 0


def test_gate_level_lines_lets_hint_through(repo: Path, fake_gh, monkeypatch, capsys):
    go_live(repo, fake_gh, monkeypatch, capsys)
    (repo / ".agentsync.toml").write_text('gate_level = "lines"\nrequire_claim = true\n', encoding="utf-8")
    other = PullRequest(
        number=12,
        title="[agent] other",
        url="https://github.com/nomis-c/curagent/pull/12",
        is_draft=True,
        head="agent/bob/work",
        base="main",
        body=render_block(
            Status(
                login="bob",
                goal="other lines",
                heartbeat="2026-12-18T13:04:00Z",
                files=[FileEntry(path="README.md", status="touched", ranges=[[1, 1]])],
            )
        ),
        author="bob",
        labels=["agent-live"],
    )
    fake_gh.seed_pr(other)
    fetch_board(fake_gh, load_config(repo), cwd=repo)
    # Own ranges empty vs their 1-1: no line overlap, so HINT only.
    code, out = hook(repo, monkeypatch, edit_event(repo, "README.md"), capsys)
    assert code == 0


def test_agentsync_off_allows(repo: Path, fake_gh, monkeypatch, capsys):
    monkeypatch.setenv("AGENTSYNC_OFF", "1")
    code, out = hook(repo, monkeypatch, edit_event(repo, "curagent/http.py"), capsys)
    assert code == 0


def test_malformed_stdin_allows(repo: Path, fake_gh, monkeypatch, capsys):
    monkeypatch.chdir(repo)
    monkeypatch.setattr("sys.stdin", io.StringIO("not-json"))
    assert run_hook("pre-tool-use") == 0


def test_path_outside_repo_allows(repo: Path, fake_gh, monkeypatch, capsys):
    go_live(repo, fake_gh, monkeypatch, capsys)
    code, out = hook(repo, monkeypatch, edit_event(repo, "/tmp/outside.txt"), capsys)
    assert code == 0


def test_absolute_path_inside_repo_is_checked(repo: Path, fake_gh, monkeypatch, capsys):
    code, out = hook(repo, monkeypatch, edit_event(repo, str(repo / "README.md")), capsys)
    assert code == 2
    assert "not live" in json.loads(out)["reason"]
