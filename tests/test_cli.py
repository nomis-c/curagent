"""The commands: `curagent fill --mode ...` and what follows from it."""

import csv

import pytest

from curagent import cli
from curagent.cli import main
from curagent.fill import Report
from curagent.schema import DiseaseCandidate, Finding, FindingRecord, Judgement, ProteinCandidate, Sentence
from curagent.store import append_finding
from curagent import table as table_module


@pytest.fixture
def project(cfg, monkeypatch, tmp_path):
    (tmp_path / "input").mkdir()
    (tmp_path / "input" / "radiopharm_tracers.csv").write_text(
        "Tracer_ID,Target protein_ID,Target gene_ID,Disease name,Disease_ID\nT1,,,Glioma,\nT2,Q1,1,Glioma,\n", encoding="utf-8")
    monkeypatch.setenv("CURAGENT_DATA", str(tmp_path))
    monkeypatch.delenv("CURAGENT_USECASE", raising=False)
    monkeypatch.setattr(table_module, "exact_mondo", lambda name: DiseaseCandidate(mondo="MONDO:7", label="glioma"))
    monkeypatch.setattr(table_module, "protein_by_accession", lambda a: ProteinCandidate(uniprot=a, organism="Homo sapiens"))
    return tmp_path


def _fake_fill(calls, failed=()):
    def run(mode, entities, uc, root, **options):
        calls.append((mode, [entity.entity_id for entity in entities], options))
        (root / "runs").mkdir(parents=True, exist_ok=True)
        for entity in entities:
            run_id = f"{len(calls)}-{mode}-{entity.entity_id}"
            (root / "runs" / f"{run_id}.json").write_text(
                f'{{"run_id": "{run_id}", "mode": "{mode}", "entity_id": "{entity.entity_id}", "status": "finished"}}', encoding="utf-8")
            append_finding(root / "findings.jsonl", FindingRecord(
                id=run_id, run_id=run_id, entity_id=entity.entity_id, pmcid="PMC1", paper_title="t", gene_id="2346",
                evidence=[Sentence(id="PMC1:s0001", section="results", paragraph=1, text="text")],
                judgement=Judgement(verdict="supported", relation_ok=True, role_ok=True, reason="r"),
                finding=Finding(kind="target", relation="binds", uniprot="Q04609", protein_role="target_of_entity",
                                sentence_ids=["PMC1:s0001"], study_type="human")))
        return Report(done=[e.entity_id for e in entities if e.entity_id not in failed], failed={name: "LLMError: x" for name in failed})

    return run


def _rows(path):
    with path.open(newline="", encoding="utf-8") as handle:
        return list(csv.DictReader(handle))


@pytest.mark.parametrize("mode", ["agent", "pipeline"])
def test_the_mode_parameter_switches_the_route_and_writes_its_table(project, monkeypatch, capsys, mode):
    calls = []
    monkeypatch.setattr(cli, "fill", _fake_fill(calls))
    assert main(["fill", "--mode", mode]) == 0
    assert [(m, ids) for m, ids, _ in calls] == [(mode, ["T1"])]  # T2 has no gap
    rows = _rows(project / "result" / f"{mode}_unreviewed" / "radiopharm_tracers.csv")
    assert [(r["Target protein_ID"], r["Disease_ID"], r["Curation status"]) for r in rows] == [
        ("Q04609", "MONDO:7", "unreviewed"), ("Q1", "MONDO:7", "lookup")]
    assert f"{mode}_unreviewed" in capsys.readouterr().out
    assert [p.name for p in (project / "result").iterdir()] == [f"{mode}_unreviewed"]


def test_the_options_reach_the_run(project, monkeypatch):
    calls = []
    monkeypatch.setattr(cli, "fill", _fake_fill(calls))
    main(["fill", "--mode", "pipeline", "--all", "-n", "1", "--redo", "--fresh", "--workers", "2", "--papers", "7"])
    main(["fill", "--ids", "T2,T1", "--steps", "9"])
    assert calls[0][2] == {"workers": 2, "redo": True, "use_cache": False, "n_papers": 7, "max_steps": None}
    assert calls[1][0] == "agent" and calls[1][1] == ["T2", "T1"] and calls[1][2]["max_steps"] == 9


def test_the_eval_set_can_be_the_selection(project, monkeypatch):
    calls = []
    monkeypatch.setattr(cli, "fill", _fake_fill(calls))
    assert main(["fill", "--eval"]) == 1  # no eval set yet
    main(["eval-set", "--ids", "T2"])
    assert main(["fill", "--eval"]) == 0
    assert calls[-1][1] == ["T2"]


def test_a_failed_tracer_gives_an_error_code_and_still_writes_the_table(project, monkeypatch, capsys):
    monkeypatch.setattr(cli, "fill", _fake_fill([], failed=("T1",)))
    assert main(["fill"]) == 1
    assert "T1" in capsys.readouterr().err
    assert (project / "result" / "agent_unreviewed" / "radiopharm_tracers.csv").is_file()


def test_wrong_input_is_a_message_and_not_a_traceback(project, monkeypatch, capsys):
    monkeypatch.setattr(cli, "fill", _fake_fill([]))
    assert main(["fill", "--ids", "planet"]) == 1
    assert main(["fill", "--table", "missing"]) == 1
    assert main(["--usecase", "planets", "fill"]) == 1
    err = capsys.readouterr().err
    assert "planet" in err and "missing" in err and "unknown use case" in err


def test_export_writes_the_reviewed_table(project, monkeypatch):
    monkeypatch.setattr(cli, "fill", _fake_fill([]))
    main(["fill"])
    assert main(["export"]) == 0
    reviewed = _rows(project / "result" / "reviewed" / "radiopharm_tracers.csv")
    assert [r["Target protein_ID"] for r in reviewed] == ["", "Q1"]
    assert "Curation status" not in reviewed[0]


def test_help_lists_the_commands(capsys):
    assert main([]) == 0
    out = capsys.readouterr().out
    assert "fill" in out and "export" in out and "l0" in out and "judge" in out
