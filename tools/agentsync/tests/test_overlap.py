from agentsync.board import BoardEntry
from agentsync.config import Config
from agentsync.overlap import findings_for_path
from agentsync.status import FileEntry, Status


def cfg(**kwargs) -> Config:
    data = Config(
        padding=5,
        contract=["curagent/schema.py", "AGENTS.md"],
        ignore=["pdocs/**"],
        people={"A": "alice", "B": "bob"},
        owners={
            "curagent/http.py": ["B"],
            "curagent/**": ["A"],
            "curagent/literature.py": ["B"],
        },
    )
    for key, value in kwargs.items():
        setattr(data, key, value)
    return data


def entry(number=12, login="bob", role="B", path="curagent/http.py", ranges=None, state="active", heartbeat="2026-12-18T13:04:00Z"):
    return BoardEntry(
        number=number,
        title="[agent] work",
        url=f"https://example.test/{number}",
        head=f"agent/{login}/work",
        author=login,
        status=Status(
            login=login,
            role=role,
            goal="Europe PMC search with retries and disk cache",
            state=state,
            heartbeat=heartbeat,
            files=[FileEntry(path=path, status="touched", ranges=ranges or [[40, 88]])],
        ),
    )


def test_same_file_no_overlap_is_hint():
    findings = findings_for_path(
        "curagent/http.py",
        cfg(),
        [entry(ranges=[[1, 10]])],
        own_pr=1,
        own_role="B",
        own_ranges=[[80, 90]],
    )
    assert any(f.kind == "file" and f.level == "HINT" for f in findings)
    assert not any(f.kind == "lines" for f in findings)


def test_overlap_is_warning():
    findings = findings_for_path(
        "curagent/http.py",
        cfg(),
        [entry(ranges=[[40, 88]])],
        own_pr=1,
        own_role="B",
        own_ranges=[[70, 95]],
    )
    assert any(f.kind == "lines" and f.level == "WARNING" for f in findings)


def test_padding_creates_overlap():
    findings = findings_for_path(
        "curagent/http.py",
        cfg(padding=5),
        [entry(ranges=[[40, 50]])],
        own_pr=1,
        own_role="B",
        own_ranges=[[54, 60]],
    )
    assert any(f.kind == "lines" for f in findings)


def test_own_pr_ignored():
    findings = findings_for_path(
        "curagent/http.py",
        cfg(),
        [entry(number=7, login="alice", role="A")],
        own_pr=7,
        own_role="A",
        own_ranges=[[40, 88]],
    )
    assert not any(f.kind in {"file", "lines"} for f in findings)


def test_ignored_path_silent():
    findings = findings_for_path(
        "pdocs/secret.md",
        cfg(),
        [entry(path="pdocs/secret.md")],
        own_pr=1,
        own_role="A",
        own_ranges=[[1, 2]],
    )
    assert findings == []


def test_contract_warning():
    findings = findings_for_path(
        "curagent/schema.py",
        cfg(),
        [],
        own_pr=1,
        own_role="A",
        own_ranges=[],
    )
    assert any(f.kind == "contract" and f.level == "WARNING" for f in findings)


def test_owner_most_specific_and_unknown_role():
    findings = findings_for_path(
        "curagent/http.py",
        cfg(),
        [],
        own_pr=1,
        own_role="A",
        own_ranges=[],
    )
    assert any(f.kind == "owner" for f in findings)

    own = findings_for_path(
        "curagent/http.py",
        cfg(),
        [],
        own_pr=1,
        own_role="B",
        own_ranges=[],
    )
    assert not any(f.kind == "owner" for f in own)

    unknown = findings_for_path(
        "curagent/http.py",
        cfg(people={"A": "<github-login-of-A>", "B": "<github-login-of-B>"}),
        [],
        own_pr=1,
        own_role=None,
        own_ranges=[],
    )
    assert not any(f.kind == "owner" for f in unknown)


def test_paused_pr_still_reported():
    findings = findings_for_path(
        "curagent/http.py",
        cfg(),
        [entry(state="paused", ranges=[[1, 5]])],
        own_pr=1,
        own_role="B",
        own_ranges=[[80, 90]],
    )
    assert any("paused" in f.message for f in findings)
