import csv

from curagent.cli import main
from curagent.config import config
from curagent.fill import fill_table
from curagent.literature import query_slug
from curagent.schema import Judgement, QueryPaper
from curagent.verify import VerificationRecord


TABLE = """\
Tracer_ID,Synonyms,Type,Target protein_ID,Disease name,Mechanism,Source (URL)
[68Ga]Ga-PSMA-11,PSMA-11,peptide,Q04609,Prostate cancer,,
[18F]FDG,FDG,small molecule,,,,
"""


def _paper(folder, pmcid: str) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    paper = QueryPaper(
        pmcid=pmcid,
        title="Paper",
        source="bioc",
        full_text="The tracer binds PSMA in prostate cancer.",
    )
    (folder / f"{pmcid}.json").write_text(paper.model_dump_json(), encoding="utf-8")


def test_fill_writes_supported_claims_and_hides_the_answer_key(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(config, "_data_dir", tmp_path / "data")
    table = tmp_path / "input.csv"
    table.write_text(TABLE, encoding="utf-8")
    _paper(config.queries_dir / query_slug("[68Ga]Ga-PSMA-11"), "PMC1")
    seen = []

    def fake(entity_id, names, paper):
        seen.append((entity_id, names, paper.pmcid))
        if entity_id != "[68Ga]Ga-PSMA-11":
            return []
        return [
            VerificationRecord(
                entity_id=entity_id,
                pmcid=paper.pmcid,
                title=paper.title,
                kind="target",
                name="PSMA",
                relation="binds",
                claim="It binds PSMA.",
                judgement=Judgement(verdict="supported", relation_ok=True, role_ok=True, reason="yes"),
            ),
            VerificationRecord(
                entity_id=entity_id,
                pmcid=paper.pmcid,
                title=paper.title,
                kind="disease",
                name="prostate cancer",
                relation=None,
                claim="Patients had prostate cancer.",
                judgement=Judgement(verdict="supported", relation_ok=True, role_ok=True, reason="yes"),
            ),
            VerificationRecord(
                entity_id=entity_id,
                pmcid=paper.pmcid,
                title=paper.title,
                kind="target",
                name="PSA",
                relation="binds",
                claim="PSA was measured.",
                judgement=Judgement(verdict="unsupported", relation_ok=True, role_ok=False, reason="biomarker"),
            ),
        ]

    monkeypatch.setattr("curagent.fill.verify_paper", fake)
    dest = tmp_path / "filled.csv"
    counts = fill_table(table, dest, limit=1)
    rows = list(csv.DictReader(dest.open(encoding="utf-8")))

    assert counts == {"entities": 2, "with_target": 1, "with_disease": 1, "rows": 2}
    assert rows[0]["Target protein_ID"] == "PSMA"
    assert rows[0]["Disease name"] == "prostate cancer"
    assert rows[0]["Mechanism"] == "binds"
    assert rows[0]["Source (URL)"] == "https://europepmc.org/article/PMC/PMC1"
    assert rows[1]["Target protein_ID"] == ""
    assert rows[1]["Disease name"] == ""
    assert "Q04609" not in dest.read_text(encoding="utf-8")
    assert seen[0][0] == "[68Ga]Ga-PSMA-11"
    assert "PSMA-11" in seen[0][1]
    log = capsys.readouterr().out
    assert "filling 2 entities" in log
    assert "[1/2] [68Ga]Ga-PSMA-11  1 papers" in log
    assert "paper 1/1 PMC1" in log
    assert "keep  target  PSMA  supported" in log
    assert "skip  target  PSA  unsupported" in log
    assert "[2/2] [18F]FDG  0 papers" in log


def test_fill_command_writes_the_table(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(config, "_data_dir", tmp_path / "data")
    table = tmp_path / "input.csv"
    table.write_text(TABLE, encoding="utf-8")
    dest = tmp_path / "out.csv"

    def fake(table_path, dest_path, limit=3, n=None):
        dest_path.write_text("Tracer_ID\nfilled\n", encoding="utf-8")
        return {"entities": 1, "with_target": 1, "with_disease": 0, "rows": 1}

    monkeypatch.setattr("curagent.cli.fill_table", fake)
    code = main(["fill", "--table", str(table), "-o", str(dest)])
    captured = capsys.readouterr()
    assert code == 0
    assert dest.read_text(encoding="utf-8") == "Tracer_ID\nfilled\n"
    assert "fill " in captured.out
    assert "filled 1 rows" in captured.out


def test_fill_defaults_to_the_table_in_resources(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "_data_dir", tmp_path / "data")
    monkeypatch.setattr(config, "_input_dir", tmp_path / "resources")
    monkeypatch.setattr(config, "_result_dir", tmp_path / "result")
    folder = config.input_dir
    folder.mkdir()
    table = folder / "10_diseases_expanded.csv"
    table.write_text(TABLE, encoding="utf-8")
    seen = {}

    def fake(table_path, dest_path, limit=3, n=None):
        seen["table"] = table_path
        seen["dest"] = dest_path
        dest_path.parent.mkdir(parents=True, exist_ok=True)
        dest_path.write_text("ok\n", encoding="utf-8")
        return {"entities": 1, "with_target": 0, "with_disease": 0, "rows": 1}

    monkeypatch.setattr("curagent.cli.fill_table", fake)
    assert main(["fill"]) == 0
    assert seen["table"] == table
    assert seen["dest"] == tmp_path / "result" / "filled.csv"


def test_fill_n_keeps_only_the_first_entities(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(config, "_data_dir", tmp_path / "data")
    table = tmp_path / "input.csv"
    table.write_text(TABLE, encoding="utf-8")
    _paper(config.queries_dir / query_slug("[68Ga]Ga-PSMA-11"), "PMC1")
    seen = []

    def fake(entity_id, names, paper):
        seen.append(entity_id)
        return [
            VerificationRecord(
                entity_id=entity_id,
                pmcid=paper.pmcid,
                title=paper.title,
                kind="target",
                name="PSMA",
                relation="binds",
                claim="It binds PSMA.",
                judgement=Judgement(verdict="supported", relation_ok=True, role_ok=True, reason="yes"),
            )
        ]

    monkeypatch.setattr("curagent.fill.verify_paper", fake)
    dest = tmp_path / "filled.csv"
    counts = fill_table(table, dest, limit=1, n=1)
    rows = list(csv.DictReader(dest.open(encoding="utf-8")))

    assert counts == {"entities": 1, "with_target": 1, "with_disease": 0, "rows": 1}
    assert [row["Tracer_ID"] for row in rows] == ["[68Ga]Ga-PSMA-11"]
    assert rows[0]["Target protein_ID"] == "PSMA"
    assert seen == ["[68Ga]Ga-PSMA-11"]
    assert "filling 1 entities" in capsys.readouterr().out


def test_fill_command_passes_n(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "_data_dir", tmp_path / "data")
    table = tmp_path / "input.csv"
    table.write_text(TABLE, encoding="utf-8")
    dest = tmp_path / "out.csv"
    seen = {}

    def fake(table_path, dest_path, limit=3, n=None):
        seen["n"] = n
        dest_path.write_text("ok\n", encoding="utf-8")
        return {"entities": 1, "with_target": 0, "with_disease": 0, "rows": 1}

    monkeypatch.setattr("curagent.cli.fill_table", fake)
    assert main(["fill", "--table", str(table), "-n", "5", "-o", str(dest)]) == 0
    assert seen["n"] == 5
