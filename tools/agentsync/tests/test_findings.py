from agentsync.cli import main
from agentsync.findings import MARKER
from agentsync.gh import PullRequest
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
    own = fake_gh.pr_for_branch(
        __import__("agentsync.gitops", fromlist=["current_branch"]).current_branch(repo)
    )
    comments = fake_gh.comments[own.number]
    assert len(comments) == 1
    assert MARKER in comments[0].body
    assert "WARNING" in comments[0].body

    # A second check updates the same comment instead of adding another one.
    main(["check", "curagent/schema.py"])
    assert len(fake_gh.comments[own.number]) == 1
