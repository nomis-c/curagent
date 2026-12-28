"""The review screen: one click writes the decision and the reviewed table."""

import csv
import json
from pathlib import Path

import pytest

pytest.importorskip("streamlit")
from streamlit.testing.v1 import AppTest  # noqa: E402

from curagent import table as table_module  # noqa: E402
from curagent.schema import Finding, FindingRecord, Judgement, ProteinCandidate, Sentence  # noqa: E402
from curagent.store import append_finding, load_findings  # noqa: E402

APP = str(Path(__file__).resolve().parents[1] / "app.py")


def _record(run_id, entity, uniprot, verdict="supported"):
    return FindingRecord(
        id=f"{run_id}:{uniprot}", run_id=run_id, entity_id=entity, pmcid="PMC1", paper_title="A paper", gene="FOLH1", gene_id="2346",
        evidence=[Sentence(id="PMC1:s0001", section="results", paragraph=1, text="T1 <b>bound</b> to PSMA.")],
        judgement=Judgement(verdict=verdict, relation_ok=True, role_ok=True, reason="stated"),
        finding=Finding(kind="target", relation="binds", target_name="PSMA", uniprot=uniprot, protein_role="target_of_entity",
                        sentence_ids=["PMC1:s0001"], study_type="human"))


@pytest.fixture
def screen(cfg, tmp_path, monkeypatch):
    monkeypatch.setenv("CURAGENT_DATA", str(tmp_path))
    monkeypatch.delenv("CURAGENT_USECASE", raising=False)
    monkeypatch.setattr(table_module, "protein_by_accession", lambda a: ProteinCandidate(uniprot=a, organism="Homo sapiens"))
    (tmp_path / "input").mkdir()
    (tmp_path / "input" / "radiopharm_tracers.csv").write_text(
        "Tracer_ID,Target protein_ID,Mechanism,Disease name\nT1,,,\nT2,,,\n", encoding="utf-8")
    root = tmp_path / "tracers"
    (root / "runs").mkdir(parents=True)
    for run_id, mode, entity in (("1-a", "agent", "T1"), ("2-p", "pipeline", "T1"), ("3-a", "agent", "T2")):
        (root / "runs" / f"{run_id}.json").write_text(json.dumps({
            "run_id": run_id, "mode": mode, "entity_id": entity, "status": "finished", "seconds": 60, "note": "done",
            "steps": [{"step": 1, "tool": "search_papers", "args": {"query": "T1"}, "result": "{}", "seconds": 1}]}), encoding="utf-8")
    append_finding(root / "findings.jsonl", _record("1-a", "T1", "Q04609"))
    append_finding(root / "findings.jsonl", _record("2-p", "T1", "P00001"))
    append_finding(root / "findings.jsonl", _record("3-a", "T2", "Q04609", verdict="partial"))
    return tmp_path


def _reviewed(tmp_path):
    with (tmp_path / "result" / "reviewed" / "radiopharm_tracers.csv").open(newline="", encoding="utf-8") as handle:
        return {row["Tracer_ID"]: row["Target protein_ID"] for row in csv.DictReader(handle)}


def _update_tables(app):
    return next(button for button in app.button if button.label == "Update tables").click().run()


def test_a_click_saves_the_decision_and_update_tables_writes_it(screen):
    app = AppTest.from_file(APP, default_timeout=30).run()
    assert not app.exception
    assert [tab.label for tab in app.tabs] == ["Table", "Review", "Compare", "Runs"]
    app.button(key="accept-1-a:Q04609").click().run()
    assert not app.exception
    records = {r.id: r for r in load_findings(screen / "tracers" / "findings.jsonl")}
    assert records["1-a:Q04609"].review == "accepted" and records["2-p:P00001"].review == "pending"
    assert not (screen / "result").exists()  # the decision alone writes no table, the sidebar says so
    assert any("do not contain the latest changes" in item.value for item in app.warning)

    _update_tables(app)
    assert not app.exception and not any("latest changes" in item.value for item in app.warning)
    assert _reviewed(screen) == {"T1": "Q04609", "T2": ""}

    app.button(key="reject-2-p:P00001").click().run()
    _update_tables(app)
    assert _reviewed(screen) == {"T1": "Q04609", "T2": ""}
    pipeline = (screen / "result" / "pipeline_unreviewed" / "radiopharm_tracers.csv").read_text(encoding="utf-8")
    assert "P00001" not in pipeline


def test_paper_text_is_escaped(screen):
    app = AppTest.from_file(APP, default_timeout=30).run()
    assert not any("<b>bound</b>" in item.value for item in app.markdown)
    assert any("&lt;b&gt;bound" in item.value for item in app.markdown)


def test_an_open_table_file_is_reported_and_the_decision_is_kept(screen, monkeypatch):
    def locked(path, text):
        raise PermissionError("open in Excel")

    monkeypatch.setattr(table_module, "atomic_write", locked)
    app = AppTest.from_file(APP, default_timeout=30).run()
    app.button(key="accept-1-a:Q04609").click().run()
    _update_tables(app)
    assert not app.exception and any("open in Excel" in item.value for item in app.error)
    assert load_findings(screen / "tracers" / "findings.jsonl")[0].review == "accepted"


def test_an_empty_project_opens(cfg, tmp_path, monkeypatch):
    monkeypatch.setenv("CURAGENT_DATA", str(tmp_path / "nothing"))
    app = AppTest.from_file(APP, default_timeout=30).run()
    assert not app.exception
