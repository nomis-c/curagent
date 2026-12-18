import subprocess

from agentsync.cli import main
from agentsync.findings import MARKER, NOTICE_MARKER
from agentsync.gh import PullRequest
from agentsync.gitops import current_branch
from agentsync.state import load_board_cache, save_board_cache
from agentsync.status import FileEntry, Status, render_block


def test_warning_posts_one_findings_comment(repo, fake_gh, monkeypatch, capsys):
    monkeypatch.chdir(repo)
    assert main(["claim", "edit schema", "--files", "curagent/schema.py"]) in {0, 20}
    capsys.readouterr()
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
                goal="same file",
                heartbeat="2026-12-18T13:04:00Z",
                files=[FileEntry(path="curagent/schema.py", status="touched", ranges=[[1, 1]])],
            )
        ),
        author="bob",
        labels=["agent-live"],
    )
    fake_gh.seed_pr(other)
    code = main(["check", "curagent/schema.py"])
    assert code == 20
    own = fake_gh.pr_for_branch(current_branch(repo))
    comments = fake_gh.comments[own.number]
    assert len(comments) == 1
    assert MARKER in comments[0].body
    assert "WARNING" in comments[0].body

    # A second check updates the same comment instead of adding another one.
    main(["check", "curagent/schema.py"])
    assert len(fake_gh.comments[own.number]) == 1


def test_line_warning_notifies_without_replacing_their_findings(repo, fake_gh, monkeypatch, capsys):
    monkeypatch.chdir(repo)
    assert main(["claim", "edit readme", "--files", "README.md"]) in {0, 20}
    capsys.readouterr()
    readme = repo / "README.md"
    readme.write_text("changed by alice\n", encoding="utf-8")
    subprocess.run(["git", "add", "README.md"], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-m", "touch readme"], cwd=repo, check=True)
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
                goal="same lines",
                heartbeat="2026-12-18T13:04:00Z",
                files=[FileEntry(path="README.md", status="touched", ranges=[[1, 1]])],
            )
        ),
        author="bob",
        labels=["agent-live"],
    )
    fake_gh.seed_pr(other)
    fake_gh.create_comment(other.number, f"{MARKER}\n### agentsync findings\n\nkept\n")
    cache = load_board_cache(repo)
    cache["fetched_at"] = 0
    save_board_cache(cache, repo)
    assert main(["check", "README.md"]) == 20
    bodies = [comment.body for comment in fake_gh.comments[other.number]]
    assert any(body.startswith(MARKER) and "kept" in body for body in bodies)
    assert any(NOTICE_MARKER in body for body in bodies)
    main(["check", "README.md"])
    notices = [comment for comment in fake_gh.comments[other.number] if NOTICE_MARKER in comment.body]
    assert len(notices) == 1
