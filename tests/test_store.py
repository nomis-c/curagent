"""Offline tests for findings.jsonl writes and the accepted-cell export."""

import json
from datetime import datetime, timedelta, timezone

from curagent.schema import Finding, FindingRecord, Sentence
from curagent.store import (
    append_finding,
    export_accepted,
    load_findings,
    load_runs,
    review_gap_seconds,
    update_review,
)


def _record(record_id: str, role: str = "target_of_entity") -> FindingRecord:
    finding = Finding(
        kind="target",
        relation="binds",
        target_name="FAP",
        uniprot="Q12884",
        protein_role=role,
        sentence_ids=["PMC1:s0001"],
        study_type="human",
        species="human",
    )
    return FindingRecord(
        id=record_id,
        run_id="run-1",
        usecase="tracers",
        entity_id="[68Ga]Ga-FAPI-46",
        finding=finding,
        pmcid="PMC1",
        paper_title="A paper",
        evidence=[Sentence(id="PMC1:s0001", section="results", paragraph=1, text="It bound FAP.")],
        gene="FAP",
        gene_id="2191",
    )


def test_review_screen_skips_shared_data_directories(monkeypatch, tmp_path):
    from app import usecase_choices

    monkeypatch.delenv("AICER_DATA", raising=False)
    monkeypatch.setenv("CURAGENT_DATA", str(tmp_path))
    for name in ("cache", "input", "papers", "queries", "tracers", "drugs"):
        (tmp_path / name).mkdir()
    assert usecase_choices() == ["drugs", "tracers"]


def test_append_and_review_roundtrip(tmp_path):
    path = tmp_path / "findings.jsonl"
    append_finding(path, _record("run-1:0"))
    append_finding(path, _record("run-1:1", role="biomarker"))
    now = datetime(2026, 12, 18, 12, 0, tzinfo=timezone.utc)
    update_review(path, "run-1:0", "accepted", now.isoformat(timespec="seconds"), 12.5)

    records = load_findings(path)
    assert [record.id for record in records] == ["run-1:0", "run-1:1"]
    assert records[0].review == "accepted"
    assert records[0].review_seconds == 12.5
    assert records[1].review == "pending"
    assert records[0].gene_id == "2191"


def test_review_gap_caps_a_long_pause():
    now = datetime(2026, 12, 18, 12, 0, tzinfo=timezone.utc)
    assert review_gap_seconds(None, now) == 0
    assert review_gap_seconds(now - timedelta(seconds=30), now) == 30
    assert review_gap_seconds(now - timedelta(seconds=1000), now) == 600


def test_export_keeps_accepted_cells_only(tmp_path):
    path = tmp_path / "findings.jsonl"
    accepted = _record("run-1:0")
    accepted.review = "accepted"
    pending = _record("run-1:1")
    trap = _record("run-1:2", role="biomarker")
    trap.review = "accepted"
    append_finding(path, accepted)
    append_finding(path, pending)
    append_finding(path, trap)

    dest = tmp_path / "accepted.csv"
    rows = export_accepted(path, dest)
    assert len(rows) == 1
    assert rows[0]["Entity_ID"] == "[68Ga]Ga-FAPI-46"
    assert rows[0]["Target protein_ID"] == "Q12884"
    assert rows[0]["Target gene_ID"] == "2191"
    assert rows[0]["Evidence"] == "PMC1:s0001"
    assert rows[0]["Quote"] == "It bound FAP."
    assert rows[0]["Source (URL)"] == "https://europepmc.org/article/PMC/PMC1"
    assert dest.read_text(encoding="utf-8").count("\n") == 2


def test_load_runs_keeps_check_results_and_drops_step_json(tmp_path):
    runs = tmp_path / "runs"
    runs.mkdir()
    (runs / "b.json").write_text(
        json.dumps(
            {
                "run_id": "b",
                "mode": "agent",
                "entity_id": "E1",
                "tokens": {"prompt_tokens": 3, "completion_tokens": 4},
                "steps": [
                    {"tool": "search_papers", "result": "{}"},
                    {
                        "tool": "record_finding",
                        "result": json.dumps(
                            {"status": "rejected", "errors": ["The cited sentences do not name the tracer."]}
                        ),
                    },
                ],
            }
        ),
        encoding="utf-8",
    )
    loaded = load_runs(runs)
    assert len(loaded) == 1
    assert loaded[0].prompt_tokens == 3
    assert loaded[0].completion_tokens == 4
    assert len(loaded[0].record_findings) == 1
    assert loaded[0].record_findings[0].status == "rejected"
    assert loaded[0].record_findings[0].does_not_name
