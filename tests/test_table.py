"""Findings become cells of the input table. Filled cells stay as they are."""

import csv
import json

import pytest

from curagent import table as table_module
from curagent.http import HTTPError
from curagent.schema import DiseaseCandidate, Finding, FindingRecord, Judgement, Paper, PaperHit, ProteinCandidate, Sentence
from curagent.store import append_finding
from curagent.table import build, write_tables

HEADER = [
    "Tracer_ID", "Type", "Evidence Level", "Target protein_ID", "Target gene_ID", "Disease_ID", "Disease name",
    "Target_species", "Source (URL)", "Mechanism", "Year",
]
PAPER = "https://europepmc.org/article/PMC/"
PROTEINS = {
    "P1": ProteinCandidate(uniprot="P1", gene="G1", gene_id="11", organism="Homo sapiens"),
    "P2": ProteinCandidate(uniprot="P2", gene="G2", gene_id="22", organism="Homo sapiens"),
    "M1": ProteinCandidate(uniprot="M1", gene="g1", gene_id="33", organism="Mus musculus"),
}
DISEASES = {
    "Glioma": DiseaseCandidate(mondo="MONDO:7", label="glioma"),
    "Prostate cancer": DiseaseCandidate(mondo="MONDO:8", label="prostate cancer"),
}


@pytest.fixture(autouse=True)
def services(monkeypatch, cfg):
    monkeypatch.setattr(table_module, "protein_by_accession", PROTEINS.get)
    monkeypatch.setattr(table_module, "exact_mondo", DISEASES.get)
    monkeypatch.setattr(table_module, "lookup_mondo", lambda name, limit=1: [DiseaseCandidate(mondo="MONDO:99", label="closest")])
    monkeypatch.setattr(table_module, "search_papers", lambda query, limit: [])
    for number, year in ((1, 2019), (2, 2021)):
        paper = Paper(pmcid=f"PMC{number}", title="t", year=year, source="test")
        cfg.papers_dir.mkdir(parents=True, exist_ok=True)
        (cfg.papers_dir / f"PMC{number}.json").write_text(paper.model_dump_json(), encoding="utf-8")


def _table(tmp_path, *rows):
    path = tmp_path / "tracers.csv"
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=HEADER, restval="", lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)
    return path


def _row(entity="T", **cells):
    return {"Tracer_ID": entity, "Type": "peptide", "Source (URL)": "https://label.pdf", **cells}


_count = iter(range(10_000))


def _record(entity="T", pmc=1, review="pending", verdict="supported", run_id="run", **finding):
    judgement = Judgement(verdict=verdict, relation_ok=True, role_ok=True, reason="because") if verdict else None
    number = next(_count)
    return FindingRecord(
        id=f"{run_id}:{number}", run_id=run_id, entity_id=entity, pmcid=f"PMC{pmc}", paper_title="t",
        evidence=[Sentence(id=f"PMC{pmc}:s0001", section="results", paragraph=1, text=f"Sentence {number}.")],
        gene=PROTEINS[finding["uniprot"]].gene if finding.get("uniprot") else "",
        gene_id=PROTEINS[finding["uniprot"]].gene_id if finding.get("uniprot") else "",
        disease_label=finding.pop("label", ""), disease_synonyms=finding.pop("synonyms", []), warnings=finding.pop("warnings", []),
        judgement=judgement, review=review,
        finding=Finding(sentence_ids=[f"PMC{pmc}:s0001"], study_type="human", **finding),
    )


def _target(uniprot, relation="binds", **kw):
    return _record(kind="target", relation=relation, uniprot=uniprot, target_name=uniprot, protein_role="target_of_entity", **kw)


def _no_target(**kw):
    return _record(kind="target", relation="no_protein_target", **kw)


def _disease(mondo, label, role="study_population", **kw):
    return _record(kind="disease", mondo=mondo, disease_name=label, label=label, disease_role=role, **kw)


def _build(table, *records, **kw):
    return build(table, list(records), {"run": "agent"}, **kw)


def _checks(result):
    return [(line["Entity_ID"], line["Column"], line["In table"], line["Found"]) for line in result.to_check]


def test_an_empty_target_is_filled_on_every_row_of_the_tracer(tmp_path):
    table = _table(tmp_path, _row(**{"Disease name": "Glioma"}), _row(**{"Disease name": "Prostate cancer"}))
    result = _build(table, _target("P1", pmc=1), _target("P1", pmc=2))
    assert len(result.rows) == 2
    for row in result.rows:
        assert row["Target protein_ID"] == "P1" and row["Target gene_ID"] == "11"
        assert row["Target_species"] == "Homo sapiens" and row["Mechanism"] == "binds"
        assert row["Source (URL)"] == "https://label.pdf"  # the papers are about the target, not the disease
        assert row["Year"] == ""
    lines = [line for line in result.evidence if line["Column"] == "Target protein_ID"]
    assert [(line["Value"], line["Origin"], line["Paper"], line["Row"]) for line in lines] == [
        ("P1", "agent", "PMC1", "2"), ("P1", "agent", "PMC2", "2")]
    assert lines[0]["Quote"].startswith("Sentence")


def test_two_targets_keep_one_order_in_every_column(tmp_path):
    table = _table(tmp_path, _row())
    same = _build(table, _target("P2"), _target("P1")).rows[0]
    assert (same["Target protein_ID"], same["Target gene_ID"]) == ("P2;P1", "22;11")
    assert (same["Target_species"], same["Mechanism"]) == ("Homo sapiens", "binds")
    mixed = _build(table, _target("M1", "transported_by"), _target("P1")).rows[0]
    assert (mixed["Target_species"], mixed["Mechanism"]) == ("Mus musculus;Homo sapiens", "transported by;binds")


def test_a_filled_cell_is_never_changed_and_the_conflict_is_listed(tmp_path):
    table = _table(tmp_path, _row(**{"Target protein_ID": "P1", "Target gene_ID": "11", "Mechanism": "by hand"}))
    result = _build(table, _target("P1"), _target("P2"), _no_target())
    row = result.rows[0]
    assert (row["Target protein_ID"], row["Target gene_ID"], row["Mechanism"]) == ("P1", "11", "by hand")
    assert row["Target_species"] == "Homo sapiens"
    assert row["Source (URL)"] == "https://label.pdf"
    assert ("T", "Target protein_ID", "P1", "P2 (G2)") in _checks(result)
    assert ("T", "Target protein_ID", "P1", "no protein target") in _checks(result)


def test_the_mechanism_of_known_targets_names_the_protein_when_only_some_are_confirmed(tmp_path):
    table = _table(tmp_path, _row(**{"Target protein_ID": "P1;P2", "Target gene_ID": "11;22"}))
    assert _build(table, _target("P2")).rows[0]["Mechanism"] == "binds (P2)"
    assert _build(table, _target("P2"), _target("P1", "transported_by")).rows[0]["Mechanism"] == "transported by;binds"


def test_the_mechanism_with_more_papers_wins_and_the_other_is_listed(tmp_path):
    table = _table(tmp_path, _row())
    result = _build(table, _target("P1", "trapped_by", pmc=1), _target("P1", pmc=1), _target("P1", pmc=2))
    assert result.rows[0]["Mechanism"] == "binds"
    assert ("T", "Mechanism", "", "trapped by (P1)") in _checks(result)


def test_no_protein_target_is_a_mechanism_and_a_found_target_wins(tmp_path):
    table = _table(tmp_path, _row())
    row = _build(table, _no_target()).rows[0]
    assert (row["Target protein_ID"], row["Mechanism"]) == ("", "no protein target")
    both = _build(table, _no_target(), _target("P1"))
    assert (both.rows[0]["Target protein_ID"], both.rows[0]["Mechanism"]) == ("P1", "binds")
    assert ("T", "Mechanism", "", "no protein target") in _checks(both)


def test_diseases_fill_the_empty_row_first_and_then_add_rows(tmp_path):
    table = _table(tmp_path, _row(**{"Evidence Level": "4"}), _row("Other", **{"Disease name": "Glioma"}))
    result = _build(table, _disease("MONDO:7", "glioma", pmc=1), _disease("MONDO:8", "prostate cancer", pmc=2), _target("P1", pmc=1))
    assert [row["Tracer_ID"] for row in result.rows] == ["T", "T", "Other"]
    first, second, _ = result.rows
    assert (first["Disease_ID"], first["Disease name"], first["Year"]) == ("MONDO:7", "Glioma", "2019")
    assert (first["Evidence Level"], first["Source (URL)"]) == ("4", f"https://label.pdf;{PAPER}PMC1")
    assert (second["Disease_ID"], second["Disease name"], second["Year"]) == ("MONDO:8", "Prostate cancer", "2021")
    assert (second["Evidence Level"], second["Source (URL)"]) == ("", f"{PAPER}PMC2")
    assert (second["Target protein_ID"], second["Type"], second["Mechanism"]) == ("P1", "peptide", "binds")


def test_a_disease_row_does_not_cite_the_papers_of_the_target(tmp_path):
    table = _table(tmp_path, _row(), _row("Known", **{"Disease name": "Glioma"}), _row("No disease"))
    result = _build(table, _target("P1", pmc=1), _disease("MONDO:7", "glioma", pmc=2), _disease("MONDO:8", "prostate cancer", pmc=3),
                    _target("P1", entity="Known", pmc=1), _target("P1", entity="No disease", pmc=1), _target("P1", entity="No disease", pmc=2))
    assert [(row["Tracer_ID"], row["Source (URL)"]) for row in result.rows] == [
        ("T", f"https://label.pdf;{PAPER}PMC2"), ("T", f"{PAPER}PMC3"), ("Known", "https://label.pdf"),
        ("No disease", f"https://label.pdf;{PAPER}PMC1;{PAPER}PMC2")]
    # The evidence file keeps the paper of the target.
    assert {line["Paper"] for line in result.evidence if line["Column"] == "Target protein_ID"} == {"PMC1", "PMC2"}


def test_a_disease_that_is_already_there_adds_no_row(tmp_path):
    table = _table(tmp_path, _row(**{"Disease name": "Glioma"}), _row(**{"Disease name": "Tumours of the nerve"}))
    result = _build(
        table,
        _disease("MONDO:7", "glioma"),
        _disease("MONDO:55", "nerve tumor", synonyms=["tumor of the nerve"]),
        _disease("MONDO:8", "prostate cancer", role="comparison"),
    )
    assert len(result.rows) == 2


def test_a_disease_id_comes_only_from_an_exact_name(tmp_path):
    rows = [_row(e, **{"Disease name": name}) for e, name in (("A", "Glioma"), ("B", "Odd name"), ("C", "Odd name"))]
    result = _build(_table(tmp_path, *rows))
    assert [row["Disease_ID"] for row in result.rows] == ["MONDO:7", "", ""]
    assert result.evidence[0]["Origin"] == "lookup" and result.evidence[0]["Value"] == "MONDO:7"
    assert _checks(result) == [("B;C", "Disease_ID", "Odd name", "MONDO:99 closest")]


def test_an_unreachable_service_leaves_the_cell_empty_and_says_so(tmp_path, monkeypatch):
    def down(name):
        raise HTTPError("HTTPError: 503")

    monkeypatch.setattr(table_module, "exact_mondo", down)
    monkeypatch.setattr(table_module, "protein_by_accession", down)
    result = _build(_table(tmp_path, _row(**{"Target protein_ID": "P1", "Disease name": "Glioma"})))
    assert result.rows[0]["Disease_ID"] == "" and result.rows[0]["Target_species"] == ""
    assert {line["Reason"] for line in result.to_check} == {"MONDO was not reachable, run `curagent export` again", "UniProt was not reachable, run `curagent export` again"}


def test_the_status_column_follows_the_review(tmp_path):
    table = _table(tmp_path, _row("A"), _row("B"), _row("C", **{"Disease name": "Glioma"}), _row("D"))
    result = _build(
        table, _target("P1", entity="A", review="accepted"), _target("P1", entity="B", review="accepted"),
        _disease("MONDO:7", "glioma", entity="B"), status=True)
    assert [row["Curation status"] for row in result.rows] == ["reviewed", "unreviewed", "lookup", ""]


def test_a_new_row_waits_for_its_own_disease_and_the_target_only(tmp_path):
    table = _table(tmp_path, _row())
    result = _build(table, _target("P1", review="accepted"), _disease("MONDO:7", "glioma"),
                    _disease("MONDO:8", "prostate cancer", review="accepted"), status=True)
    assert [row["Curation status"] for row in result.rows] == ["unreviewed", "reviewed"]


def test_a_missing_year_comes_from_the_search_record(tmp_path, monkeypatch):
    asked = []

    def search(query, limit):
        asked.append(query)
        return [PaperHit(pmcid="PMC3", title="t", year=2024)]

    monkeypatch.setattr(table_module, "search_papers", search)
    result = _build(_table(tmp_path, _row()), _disease("MONDO:7", "glioma", pmc=3), _disease("MONDO:8", "prostate cancer", pmc=2))
    assert [row["Year"] for row in result.rows] == ["2024", "2021"]
    assert asked == ["PMCID:PMC3"]


def test_a_doubtful_disease_id_is_in_the_table_and_on_the_list(tmp_path):
    doubt = ["Neither the MONDO label 'x' nor a synonym occurs in the span; check the mapping."]
    result = _build(
        _table(tmp_path, _row()),
        _record(kind="disease", mondo="MONDO:5", disease_name="Lobular cancer", label="lobular syndrome", disease_role="study_population", warnings=doubt),
        _record(kind="disease", mondo="MONDO:7", disease_name="gliomas", label="glioma", disease_role="study_population", warnings=doubt),
    )
    assert [row["Disease_ID"] for row in result.rows] == ["MONDO:5", "MONDO:7"]
    assert [(c["Column"], c["Found"], c["Reason"]) for c in result.to_check] == [
        ("Disease_ID", "MONDO:5 lobular syndrome", "the paper says 'Lobular cancer', check the ID")]


# --- the three tables -------------------------------------------------------------------------------------------


def _write_run(root, run_id, mode, entity="T", status="finished"):
    (root / "runs").mkdir(parents=True, exist_ok=True)
    trace = {"run_id": run_id, "mode": mode, "entity_id": entity, "status": status}
    (root / "runs" / f"{run_id}.json").write_text(json.dumps(trace), encoding="utf-8")


def _read(path):
    with path.open(newline="", encoding="utf-8") as handle:
        return list(csv.DictReader(handle))


def test_unreviewed_and_reviewed_tables(tmp_path, cfg):
    root = tmp_path / "tracers"
    table = _table(tmp_path, _row())
    _write_run(root, "1-old", "agent")
    _write_run(root, "2-agent", "agent")
    _write_run(root, "3-pipe", "pipeline")
    for record in (
        _target("M1", run_id="1-old"),  # replaced by the newer run
        _target("P1", run_id="2-agent"),
        _target("P2", run_id="2-agent", review="rejected"),
        _disease("MONDO:7", "glioma", run_id="2-agent", verdict="partial"),
        _target("P2", run_id="3-pipe", review="accepted"),
    ):
        append_finding(root / "findings.jsonl", record)

    counts = write_tables(table, root)
    agent = _read(cfg.result_dir / "agent_unreviewed" / "tracers.csv")
    assert [(r["Target protein_ID"], r["Disease name"], r["Curation status"]) for r in agent] == [("P1", "", "unreviewed")]
    checks = _read(cfg.result_dir / "agent_unreviewed" / "tracers_to_check.csv")
    assert [(c["Found"], c["Reason"]) for c in checks] == [("MONDO:7 glioma", "judge: partial, because")]
    pipeline = _read(cfg.result_dir / "pipeline_unreviewed" / "tracers.csv")
    assert (pipeline[0]["Target protein_ID"], pipeline[0]["Curation status"]) == ("P2", "reviewed")

    reviewed = _read(cfg.result_dir / "reviewed" / "tracers.csv")
    assert list(reviewed[0]) == HEADER and reviewed[0]["Target protein_ID"] == "P2"
    assert _read(cfg.result_dir / "reviewed" / "tracers_evidence.csv")[0]["Origin"] == "pipeline"
    assert set(counts) == {"agent_unreviewed", "pipeline_unreviewed", "reviewed"}

    before = {path: path.read_bytes() for path in cfg.result_dir.rglob("*.csv")}
    write_tables(table, root)
    assert before == {path: path.read_bytes() for path in cfg.result_dir.rglob("*.csv")}


def test_an_unjudged_finding_waits_and_an_accepted_partial_one_counts(tmp_path, cfg):
    root = tmp_path / "tracers"
    table = _table(tmp_path, _row())
    _write_run(root, "2-agent", "agent")
    append_finding(root / "findings.jsonl", _target("P1", run_id="2-agent", verdict=None))
    append_finding(root / "findings.jsonl", _target("P2", run_id="2-agent", verdict="partial", review="accepted"))
    write_tables(table, root)
    assert _read(cfg.result_dir / "agent_unreviewed" / "tracers.csv")[0]["Target protein_ID"] == "P2"
    checks = _read(cfg.result_dir / "agent_unreviewed" / "tracers_to_check.csv")
    assert checks[0]["Reason"] == "not judged yet, run `curagent judge`"
    assert not (cfg.result_dir / "pipeline_unreviewed").exists()  # this mode never ran


def test_a_table_without_the_extra_columns_keeps_its_header(tmp_path):
    path = tmp_path / "drugs.csv"
    path.write_text("Drug_ID,Target protein_ID,Disease name\nT,,\n", encoding="utf-8")
    result = _build(path, _target("P1"), _disease("MONDO:7", "glioma"))
    assert result.fieldnames == ["Drug_ID", "Target protein_ID", "Disease name"]
    assert result.rows == [{"Drug_ID": "T", "Target protein_ID": "P1", "Disease name": "Glioma"}]
