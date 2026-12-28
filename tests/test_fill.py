"""`curagent fill`: which tracers run, what is skipped, and one failure does not stop the rest."""

import json

import pytest

from curagent import fill as fill_module
from curagent.fill import fill, judge_open, select
from curagent.llm import LLMError
from curagent.schema import Entity, Finding, FindingRecord, Judgement, Sentence
from curagent.store import append_finding, load_findings, load_runs, newest_runs
from curagent.usecases import tracers

UC = tracers.USECASE
ENTITIES = {
    entity.entity_id: entity
    for entity in (
        Entity(entity_id="full", known_uniprot=["Q1"], known_diseases=["a"]),
        Entity(entity_id="no target", known_diseases=["a"]),
        Entity(entity_id="no disease", known_uniprot=["Q1"]),
        Entity(entity_id="empty"),
    )
}


def _ids(entities):
    return [entity.entity_id for entity in entities]


def test_only_tracers_with_a_gap_run_by_default():
    assert _ids(select(ENTITIES)) == ["no target", "no disease", "empty"]
    assert _ids(select(ENTITIES, n=2)) == ["no target", "no disease"]
    assert _ids(select(ENTITIES, everything=True)) == list(ENTITIES)
    assert _ids(select(ENTITIES, ids=["empty", "full"])) == ["empty", "full"]
    with pytest.raises(ValueError, match="planet"):
        select(ENTITIES, ids=["planet"])
    with pytest.raises(ValueError, match="at least 1"):
        select(ENTITIES, n=0)


def _write_run(root, run_id, entity, mode="agent", status="finished"):
    (root / "runs").mkdir(parents=True, exist_ok=True)
    trace = {"run_id": run_id, "mode": mode, "entity_id": entity, "status": status, "seconds": 90}
    (root / "runs" / f"{run_id}.json").write_text(json.dumps(trace), encoding="utf-8")


def test_the_newest_completed_run_counts(tmp_path):
    _write_run(tmp_path, "1", "a")
    _write_run(tmp_path, "2", "a", status="stopped")
    _write_run(tmp_path, "3", "a", status="failed")
    _write_run(tmp_path, "4", "a", status="running")
    _write_run(tmp_path, "5", "a", mode="pipeline")
    _write_run(tmp_path, "6", "b", status="failed")
    newest = newest_runs(load_runs(tmp_path / "runs"))
    assert sorted(run.run_id for run in newest) == ["2", "5"]


@pytest.fixture
def modes(monkeypatch):
    """Both modes replaced by a recorder. The tracer named `broken` fails."""
    started = []

    def runner(mode):
        def run(entity, uc, root, **options):
            started.append((mode, entity.entity_id, options))
            failed = entity.entity_id == "broken"
            _write_run(root, f"{len(started)}-{mode}", entity.entity_id, mode, "failed" if failed else "finished")
            if failed:
                raise LLMError("HTTP 500")

        return run

    monkeypatch.setenv("LLM_MODEL", "model-a")
    monkeypatch.setattr(fill_module, "run_agent", runner("agent"))
    monkeypatch.setattr(fill_module, "run_pipeline", runner("pipeline"))
    return started


def test_one_failure_does_not_stop_the_batch_and_is_tried_again(modes, tmp_path):
    batch = [Entity(entity_id=name) for name in ("a", "broken", "b")]
    report = fill("agent", batch, UC, tmp_path, workers=2)
    assert sorted(report.done) == ["a", "b"] and report.failed == {"broken": "LLMError: HTTP 500"}

    modes.clear()
    again = fill("agent", batch, UC, tmp_path, workers=2)
    assert [entity for _, entity, _ in modes] == ["broken"]
    assert again.skipped == ["a", "b"]


def test_the_modes_are_independent_and_redo_runs_again(modes, tmp_path):
    batch = [Entity(entity_id="a")]
    fill("agent", batch, UC, tmp_path)
    fill("pipeline", batch, UC, tmp_path, n_papers=7)
    fill("agent", batch, UC, tmp_path, redo=True, use_cache=False, max_steps=9)
    assert [mode for mode, _, _ in modes] == ["agent", "pipeline", "agent"]
    assert modes[1][2]["n_papers"] == 7 and "max_steps" not in modes[1][2]
    assert modes[2][2]["max_steps"] == 9 and modes[2][2]["use_cache"] is False


def test_missing_model_settings_stop_before_the_first_tracer(modes, tmp_path, monkeypatch):
    monkeypatch.setattr(fill_module, "model_for", lambda role: (_ for _ in ()).throw(LLMError("Set LLM_MODEL")))
    with pytest.raises(LLMError):
        fill("agent", [Entity(entity_id="a")], UC, tmp_path)
    assert modes == []


def _finding(record_id, run_id, judgement=None):
    return FindingRecord(
        id=record_id, run_id=run_id, entity_id="a", pmcid="PMC1", paper_title="t", judgement=judgement,
        evidence=[Sentence(id="PMC1:s0001", section="results", paragraph=1, text="text")],
        finding=Finding(kind="target", relation="binds", uniprot="Q1", sentence_ids=["PMC1:s0001"], study_type="human"),
    )


def test_open_findings_are_judged_later(tmp_path, monkeypatch):
    done = Judgement(verdict="partial", relation_ok=True, role_ok=True, reason="r")
    _write_run(tmp_path, "old", "a")
    _write_run(tmp_path, "run", "a")
    path = tmp_path / "findings.jsonl"
    for record in (_finding("0", "old"), _finding("1", "run"), _finding("2", "run", done), _finding("3", "run")):
        append_finding(path, record)
    fresh = Judgement(verdict="supported", relation_ok=True, role_ok=True, reason="r")
    monkeypatch.setenv("LLM_MODEL", "model-a")
    monkeypatch.setattr("curagent.run.judge", lambda record, uc: fresh)
    assert judge_open(UC, tmp_path) == (2, 2)
    verdicts = [r.judgement.verdict if r.judgement else None for r in load_findings(path)]
    assert verdicts == [None, "supported", "partial", "supported"]
