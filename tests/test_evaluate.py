"""Offline tests for the eval set and the metrics report."""

import csv
import json
from pathlib import Path

from curagent.cli import main
from curagent.evaluate import (
    load_eval_set,
    load_source_table,
    select_entities,
    write_eval_set,
    write_metrics,
)
from curagent.schema import (
    Finding,
    FindingRecord,
    Judgement,
    L0Citation,
    L0Claim,
    L0Result,
    Sentence,
)

def _source_table(path: Path) -> Path:
    """A small stand-in for the private tracer table. Tests must not need input/."""

    rows = [
        "Tracer_ID,Synonyms,Type,Target protein_ID,Disease name",
        "[68Ga]Ga-PSMA-11,PSMA-11,peptide,Q04609,Prostate cancer",
        "[68Ga]Ga-PSMA-11,PSMA-11,peptide,Q04609,Prostate cancer",
        "[68Ga]Ga-FAPI-46,FAPI-46,small molecule,Q12884;P11362;P30874,Pancreatic cancer",
        '[99mTc]Sodium pertechnetate,,small molecule,,"Bone Diseases; Bone Neoplasms"',
        "[99mTc]Sodium pertechnetate,,small molecule,,Thyroid carcinoma",
        "[18F]NaF,,small molecule,,Bone Diseases",
    ]
    for index in range(24):
        rows.append(f"T{index:02d},,peptide,Q{index:04d},Disease {index}")
    for index in range(5):
        rows.append(f"E{index:02d},,peptide,,Empty {index}")
    path.write_text("\n".join(rows) + "\n", encoding="utf-8")
    return path


def test_source_table_merges_indications_and_keeps_semicolons_inside_a_name(tmp_path):
    entities = load_source_table(_source_table(tmp_path / "table.csv"))
    by_id = {entity.entity_id: entity for entity in entities}

    assert len(entities) == 33
    psma = by_id["[68Ga]Ga-PSMA-11"]
    assert psma.type == "peptide"
    assert psma.known_uniprot == ["Q04609"]
    assert psma.known_diseases == ["Prostate cancer"]

    fapi = by_id["[68Ga]Ga-FAPI-46"]
    assert fapi.known_uniprot == ["Q12884", "P11362", "P30874"]

    pertechnetate = by_id["[99mTc]Sodium pertechnetate"]
    assert "Bone Diseases; Bone Neoplasms" in pertechnetate.known_diseases
    assert "Thyroid carcinoma" in pertechnetate.known_diseases
    assert "Bone Diseases" not in pertechnetate.known_diseases


def test_sample_is_stable_and_keeps_entities_with_no_target(tmp_path):
    entities = load_source_table(_source_table(tmp_path / "table.csv"))
    first = select_entities(entities, n=25)
    second = select_entities(entities, n=25)
    assert [entity.entity_id for entity in first] == [entity.entity_id for entity in second]
    assert len(first) == 25
    assert sum(1 for entity in first if entity.known_uniprot) == 20
    assert sum(1 for entity in first if not entity.known_uniprot) == 5

    chosen = select_entities(entities, ids=["[18F]NaF", "[68Ga]Ga-PSMA-11"])
    assert [entity.entity_id for entity in chosen] == ["[18F]NaF", "[68Ga]Ga-PSMA-11"]


def test_eval_set_roundtrip_accepts_the_old_header(tmp_path):
    dest = tmp_path / "eval_set.csv"
    write_eval_set(
        dest,
        select_entities(load_source_table(_source_table(tmp_path / "table.csv")), ids=["[68Ga]Ga-PSMA-11"]),
    )
    text = dest.read_text(encoding="utf-8").replace("entity_id", "tracer_id", 1)
    legacy = tmp_path / "legacy.csv"
    legacy.write_text(text, encoding="utf-8")
    loaded = load_eval_set(legacy)
    assert loaded[0].entity_id == "[68Ga]Ga-PSMA-11"
    assert loaded[0].known_uniprot == ["Q04609"]


def _sentence(pmcid: str) -> Sentence:
    return Sentence(id=f"{pmcid}:s0001", section="results", paragraph=1, text="Cited sentence.")


def _judgement(verdict: str) -> Judgement:
    return Judgement(verdict=verdict, relation_ok=True, role_ok=True, reason="checked")


def _target(entity, run_id, uniprot, pmcid, verdict="supported", role="target_of_entity", review="pending", seconds=None, suffix="0"):
    finding = Finding(
        kind="target",
        relation="binds",
        target_name="protein",
        uniprot=uniprot,
        protein_role=role,
        sentence_ids=[f"{pmcid}:s0001"],
        study_type="human",
    )
    return FindingRecord(
        id=f"{run_id}:{suffix}",
        run_id=run_id,
        entity_id=entity,
        finding=finding,
        pmcid=pmcid,
        paper_title="Paper",
        evidence=[_sentence(pmcid)],
        judgement=_judgement(verdict),
        review=review,
        review_seconds=seconds,
    )


def _disease(entity, run_id, name, role, suffix):
    finding = Finding(
        kind="disease",
        disease_name=name,
        mondo="MONDO:0008315",
        disease_role=role,
        sentence_ids=["PMC1:s0002"],
        study_type="human",
    )
    return FindingRecord(
        id=f"{run_id}:{suffix}",
        run_id=run_id,
        entity_id=entity,
        finding=finding,
        pmcid="PMC1",
        paper_title="Paper",
        evidence=[_sentence("PMC1")],
        judgement=_judgement("supported"),
        disease_label=name,
    )


def _run(entity, mode="agent", steps=None, **extra):
    return {
        "run_id": f"run-{mode}-{entity}",
        "mode": mode,
        "entity_id": entity,
        "tokens": {"prompt_tokens": 100, "completion_tokens": 20},
        "steps": steps or [],
        **extra,
    }


def _bundle():
    from curagent.evaluate import GoldEntity, ManualRow

    gold = [
        GoldEntity("E1", "peptide", ["Q1"], ["Prostate cancer"]),
        GoldEntity("E2", "peptide", ["Q1", "Q2"], []),
        GoldEntity("E3", "peptide", ["Q1"], []),
        GoldEntity("E4", "peptide", ["Q1"], []),
        GoldEntity("E5", "peptide", ["Q1"], []),
        GoldEntity("E6", "small molecule", [], ["Glioma"]),
        GoldEntity("E7", "peptide", ["Q1"], []),
    ]
    e1_steps = [
        {"tool": "record_finding", "result": json.dumps({"status": "accepted", "finding": 0})},
        {
            "tool": "record_finding",
            "result": json.dumps(
                {"status": "rejected", "errors": ["The cited sentences do not name the tracer."]}
            ),
        },
    ]
    runs = [_run(entity, steps=e1_steps if entity == "E1" else None) for entity in ("E1", "E2", "E3", "E4", "E5", "E6")]
    runs.append(_run("E1", mode="corroborate"))
    findings = [
        _target("E1", "run-agent-E1", "Q1", "PMC1", review="accepted", seconds=120, suffix="t"),
        _target("E2", "run-agent-E2", "Q1", "PMC3", suffix="t"),
        _target("E3", "run-agent-E3", "Q1", "PMC4", suffix="t1"),
        _target("E3", "run-agent-E3", "Q9", "PMC5", suffix="t2"),
        _target("E4", "run-agent-E4", "Q9", "PMC6", suffix="t"),
        _target("E5", "run-agent-E5", "Q1", "PMC7", verdict="partial", suffix="t"),
        _target("E6", "run-agent-E6", "Q1", "PMC8", suffix="t"),
        _disease("E1", "run-agent-E1", "prostate cancer", "study_population", "d1"),
        _disease("E1", "run-agent-E1", "headache", "background", "d2"),
        _target("E2", "run-agent-E2", "P999", "PMC3", role="biomarker", suffix="trap"),
        _target("E1", "run-corroborate-E1", "Q1", "PMC2", suffix="c"),
    ]
    l0 = {
        "E1": L0Result(
            entity_id="E1",
            usecase="tracers",
            model="grok",
            created="2026-12-18T00:00:00+00:00",
            claims=[
                L0Claim(
                    kind="target",
                    name="FOLH1",
                    relation="binds",
                    claim="binds",
                    uniprot="Q1",
                    verdict="supported",
                    citations=[
                        L0Citation(pmid="1", exists=True, mentions_entity=False),
                        L0Citation(pmid="2", exists=True, mentions_entity=True),
                    ],
                )
            ],
        ),
        "E4": L0Result(
            entity_id="E4",
            usecase="tracers",
            model="grok",
            created="2026-12-18T00:00:00+00:00",
            claims=[
                L0Claim(
                    kind="target",
                    name="PSMA",
                    relation="binds",
                    claim="binds",
                    verdict="no_citation",
                    citations=[],
                )
            ],
        ),
    }
    manual = [
        ManualRow("E1", "Q1", "binds", "PMC1", "sentence", 9),
        ManualRow("E1", "Q1", "binds", "PMC9", "sentence", 0),
        ManualRow("E5", "", "", "", "", 3),
    ]
    return gold, findings, runs, l0, manual


def _plant(root: Path, gold, findings, runs, l0, manual) -> None:
    write_eval_set(root / "eval" / "eval_set.csv", gold)
    if findings:
        (root / "findings.jsonl").write_text(
            "".join(record.model_dump_json() + "\n" for record in findings),
            encoding="utf-8",
        )
    if runs:
        runs_dir = root / "runs"
        runs_dir.mkdir(parents=True, exist_ok=True)
        for run in runs:
            (runs_dir / f"{run['run_id']}.json").write_text(json.dumps(run), encoding="utf-8")
    if l0:
        baseline = root / "baselines" / "l0.jsonl"
        baseline.parent.mkdir(parents=True, exist_ok=True)
        baseline.write_text(
            "".join(result.model_dump_json() + "\n" for result in l0.values()),
            encoding="utf-8",
        )
    if manual:
        with (root / "eval" / "manual.csv").open("w", newline="", encoding="utf-8") as handle:
            writer = csv.DictWriter(
                handle,
                fieldnames=["entity_id", "uniprot", "relation", "pmcid", "sentence", "minutes"],
            )
            writer.writeheader()
            for row in manual:
                writer.writerow(
                    {
                        "entity_id": row.entity_id,
                        "uniprot": row.uniprot,
                        "relation": row.relation,
                        "pmcid": row.pmcid,
                        "sentence": row.sentence,
                        "minutes": row.minutes,
                    }
                )


def _row(markdown: str, label: str) -> str:
    for line in markdown.splitlines():
        if line.startswith(f"| {label} |"):
            return line
    raise AssertionError(f"no row for {label}")


def test_score_covers_every_status(monkeypatch, tmp_path):
    monkeypatch.setenv("CURAGENT_PRICE_IN", "1")
    monkeypatch.setenv("CURAGENT_PRICE_OUT", "2")
    root = tmp_path / "tracers"
    _plant(root, *_bundle())
    markdown = write_metrics(root)

    assert _row(markdown, "A agent") == (
        "| A agent | 80% (4/5) | 50% (3/6) | 60% (3/5) | 50% (1/2) | 86% (6/7) | 2 | 0.7 | 0.3 | — | 120 | 0.0001 |"
    )
    assert _row(markdown, "L1 pipeline") == (
        "| L1 pipeline | — | — | — | — | — | — | — | — | — | — | — |"
    )
    assert _row(markdown, "L0 plain LLM") == (
        "| L0 plain LLM | 100% (2/2) | 50% (1/2) | 50% (1/2) | 50% (1/2) | 100% (1/1) | — | — | — | — | — | — |"
    )
    assert _row(markdown, "M manual") == (
        "| M manual | 50% (1/2) | 50% (1/2) | 100% (1/1) | — | — | — | 12.0 | 6.0 | — | — | — |"
    )
    assert "Before corroboration: 0% (0/6). After: 17% (1/6)." in markdown
    assert "Check 1 accepted 10 findings and rejected 1" in markdown
    assert "Disease precision" in markdown
    assert "100% (1/1)" in markdown
    assert "- `E2`: Q2" in markdown
    assert "- `E4`: Q1" in markdown
    assert "| E1 | Q1 | correct | Q1 | not run | — | correct | Q1 | correct | Q1 |" in markdown
    assert "| E2 | Q1;Q2 | correct | Q1 | not run | — | not run | — | not run | — |" in markdown
    assert "| E3 | Q1 | partly | Q1;Q9 |" in markdown
    assert "| E4 | Q1 | conflict | Q9 |" in markdown
    assert "| E5 | Q1 | none | — |" in markdown
    assert "| E6 | — | new | Q1 |" in markdown
    assert "| E7 | Q1 | not run | — | not run | — | not run | — | not run | — |" in markdown
    assert "| no_citation | 1 |" in markdown
    assert "Corroborate runs do not add predictions." in markdown


def test_partial_verdicts_count_only_when_asked(tmp_path):
    from curagent.evaluate import GoldEntity

    root = tmp_path / "tracers"
    gold = [GoldEntity("E5", "peptide", ["Q1"], [])]
    findings = [_target("E5", "run-agent-E5", "Q1", "PMC7", verdict="partial")]
    runs = [_run("E5")]
    _plant(root, gold, findings, runs, {}, [])
    plain = write_metrics(root)
    partial = write_metrics(root, partial=True)
    assert "| E5 | Q1 | none | — |" in plain
    assert "| E5 | Q1 | correct | Q1 |" in partial


def test_last_l0_line_wins_and_metrics_file_is_written(tmp_path):
    from curagent.evaluate import GoldEntity

    root = tmp_path / "tracers"
    write_eval_set(root / "eval" / "eval_set.csv", [GoldEntity("E1", "peptide", ["Q1"], [])])
    baseline = root / "baselines" / "l0.jsonl"
    baseline.parent.mkdir(parents=True)
    first = L0Result(
        entity_id="E1", usecase="tracers", model="grok", created="t",
        claims=[L0Claim(kind="target", name="wrong", relation="binds", claim="c", uniprot="Q9", verdict="supported", citations=[])],
    )
    second = L0Result(
        entity_id="E1", usecase="tracers", model="grok", created="t",
        claims=[L0Claim(kind="target", name="right", relation="binds", claim="c", uniprot="Q1", verdict="supported", citations=[])],
    )
    baseline.write_text(first.model_dump_json() + "\n" + second.model_dump_json() + "\n", encoding="utf-8")
    markdown = write_metrics(root)
    assert (root / "eval" / "metrics.md").read_text(encoding="utf-8") == markdown
    assert "| E1 | Q1 | not run | — | not run | — | correct | Q1 | not run | — |" in markdown


def test_cli_writes_the_eval_set_and_refuses_unknown_ids(tmp_path, capsys):
    table = _source_table(tmp_path / "table.csv")
    dest = tmp_path / "eval_set.csv"
    main(["--root", str(tmp_path), "eval-set", "--table", str(table), "--ids", "[68Ga]Ga-PSMA-11", "-o", str(dest)])
    assert "Q04609" in dest.read_text(encoding="utf-8")
    assert main(["--root", str(tmp_path), "eval-set", "--table", str(table), "--ids", "no-such-tracer", "-o", str(dest)]) == 1
    captured = capsys.readouterr()
    assert "no-such-tracer" in captured.err
    assert "wrote 1 entity" in captured.out


def test_only_the_newest_completed_run_counts(tmp_path):
    from curagent.evaluate import GoldEntity

    root = tmp_path / "tracers"
    gold = [GoldEntity("E1", "peptide", ["Q1"], []), GoldEntity("E2", "peptide", ["Q1"], [])]
    runs = [
        _run("E1", run_id="1", status="finished", seconds=600),
        _run("E1", run_id="2", status="finished", seconds=120),
        _run("E1", run_id="3", status="failed", seconds=5),
        _run("E2", run_id="4", status="failed", seconds=5),
    ]
    findings = [_target("E1", "1", "Q9", "PMC1"), _target("E1", "2", "Q1", "PMC2"), _target("E1", "3", "Q8", "PMC3")]
    _plant(root, gold, findings, runs, {}, [])
    markdown = write_metrics(root)
    assert "| E1 | Q1 | correct | Q1 |" in markdown and "| E2 | Q1 | not run | — |" in markdown
    assert _row(markdown, "A agent").split(" | ")[-3:-1] == ["2.0", "120"]
    assert "No completed run, so not counted: E2 (agent)" in markdown
    assert "no run trace" not in markdown


def test_a_replayed_run_has_no_run_time(tmp_path):
    from curagent.evaluate import GoldEntity

    root = tmp_path / "tracers"
    _plant(root, [GoldEntity("E1", "peptide", ["Q1"], [])], [], [_run("E1", status="finished", seconds=2, llm_cached=9)], {}, [])
    assert _row(write_metrics(root), "A agent").split(" | ")[-3] == "—"
