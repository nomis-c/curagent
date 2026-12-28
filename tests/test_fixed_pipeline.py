"""Mode `pipeline`: the route is fixed in code, the model only extracts. Same checks as the agent."""

import json

import pytest

from curagent import pipeline
from curagent import run as run_module
from curagent.http import HTTPError
from curagent.pipeline import run_pipeline
from curagent.schema import DiseaseCandidate, Entity, Paper, PaperHit, ProteinCandidate, Sentence
from curagent.store import load_findings
from curagent.usecases import tracers

UC = tracers.USECASE
TRACER = Entity(entity_id="[68Ga]Ga-PSMA-11", known_uniprot=["P99999"], known_diseases=["Hidden disease"])
FOLH1 = ProteinCandidate(uniprot="Q04609", gene="FOLH1", gene_id="2346", names=["FOLH1", "PSMA"])
CANCER = DiseaseCandidate(mondo="MONDO:0008315", label="prostate cancer")
TEXTS = [
    "Nothing to see here.",
    "[68Ga]Ga-PSMA-11 bound to PSMA with high affinity.",
    "[68Ga]Ga-PSMA-11 was given to patients with prostate cancer.",
    "Renal clearance of 68Ga-PSMA-11 is glomerular filtration, uptake there needs no protein.",
    "Unrelated closing words.",
    "Far away sentence.",
]


def _paper(pmcid):
    return Paper(pmcid=pmcid, title="PET", source="test", sentences=[
        Sentence(id=f"{pmcid}:s{n:04d}", section="results", paragraph=n // 5, text=text)
        for n, text in enumerate(TEXTS, start=1)])


def _finding(**values):
    return {"study_type": "human", "species": "human", **values}


ANSWER = {"findings": [
    _finding(kind="target", name="PSMA", relation="binds", role="target_of_entity", sentence_ids=["PMC1:s0002"]),
    _finding(kind="disease", name="prostate cancer", role="study_population", sentence_ids=["PMC1:s0003"]),
    _finding(kind="target", name="", relation="no_protein_target", role="", sentence_ids=["PMC1:s0004"]),
    _finding(kind="target", name="PSMA", relation="binds", role="target_of_entity", sentence_ids=["PMC1:s0005"]),
    _finding(kind="target", name="unknown thing", relation="binds", role="target_of_entity", sentence_ids=["PMC1:s0002"]),
    _finding(kind="target", name="PSMA", relation="binds", role="made up", sentence_ids=["PMC1:s0002"]),
]}


@pytest.fixture
def scripted(monkeypatch):
    seen = {"queries": [], "prompts": [], "papers": []}

    def search(query, limit=10):
        seen["queries"].append(query)
        ids = ["PMC1", "PMC2", "PMC3"] if len(seen["queries"]) == 1 else ["PMC2", "PMC4", "PMC5"]
        return [PaperHit(pmcid=pmcid, title="PET") for pmcid in ids]

    def paper(pmcid):
        seen["papers"].append(pmcid)
        if pmcid == "PMC2":
            raise HTTPError("HTTPError: No full text for PMC2")
        return _paper(pmcid)

    def chat(prompt, system, model, role="agent", use_cache=True, on_usage=None, session=""):
        seen["prompts"].append(system + prompt)
        on_usage({"prompt_tokens": 50, "completion_tokens": 5}, False)
        return model.model_validate(ANSWER if "PMC1:" in prompt else {"findings": []})

    monkeypatch.setattr(run_module, "search_papers", search)
    monkeypatch.setattr(run_module, "get_paper", paper)
    monkeypatch.setattr(run_module, "lookup_uniprot", lambda name, organism="human": [FOLH1] if name == "PSMA" else [])
    monkeypatch.setattr(run_module, "lookup_mondo", lambda name: [CANCER])
    monkeypatch.setattr(pipeline, "chat_json", chat)
    return seen


def test_one_extraction_fills_target_disease_and_no_target(scripted, tmp_path):
    run = run_pipeline(TRACER, UC, tmp_path, n_papers=3, with_judge=False)
    found = [(r.finding.kind, r.finding.uniprot or r.finding.mondo or r.finding.relation) for r in run.records]
    assert found == [("target", "Q04609"), ("disease", "MONDO:0008315"), ("target", "no_protein_target")]
    assert run.records[0].gene_id == "2346"
    assert [r.id for r in load_findings(tmp_path / "findings.jsonl")] == [r.id for r in run.records]
    trace = json.loads((tmp_path / "runs" / f"{run.run_id}.json").read_text(encoding="utf-8"))
    assert trace["mode"] == "pipeline" and trace["status"] == "finished"
    rejected = [s for s in trace["steps"] if '"rejected"' in s["result"]]
    assert len(rejected) == 2  # the sentence without the tracer, and the made-up role
    assert trace["tokens"] == {"prompt_tokens": 50 * 3, "completion_tokens": 5 * 3}


def test_the_route_is_fixed(scripted, tmp_path):
    run_pipeline(TRACER, UC, tmp_path, n_papers=3, with_judge=False)
    target, disease = scripted["queries"]
    assert '"PSMA-11"' in target and "affinity" in target
    assert '"PSMA-11"' in disease and "patients" in disease
    # target and disease hits take turns, no paper twice, an unreadable paper is replaced by the next one
    assert scripted["papers"] == ["PMC1", "PMC2", "PMC4", "PMC3"]


def test_the_model_sees_the_tracer_sentences_with_their_neighbours_only(scripted, tmp_path):
    run_pipeline(TRACER, UC, tmp_path, n_papers=1, with_judge=False)
    prompt = scripted["prompts"][0]
    assert "PMC1:s0001" in prompt and "PMC1:s0002" in prompt
    assert "PMC1:s0006" not in prompt
    assert "P99999" not in prompt and "Hidden disease" not in prompt


def test_no_working_search_is_a_failed_run(tmp_path, monkeypatch):
    def down(query, limit=10):
        raise HTTPError("HTTPError: 503 for search")

    monkeypatch.setattr(run_module, "search_papers", down)
    with pytest.raises(HTTPError):
        run_pipeline(TRACER, UC, tmp_path)
    trace = json.loads(next((tmp_path / "runs").glob("*.json")).read_text(encoding="utf-8"))
    assert trace["status"] == "failed"


def test_short_sentence_ids_and_the_papers_abbreviations_are_resolved(monkeypatch, tmp_path):
    looked_up = []

    def paper(pmcid):
        text = "[68Ga]Ga-PSMA-11 was given to patients with PCa and with renal cell carcinoma (RCC)."
        return Paper(pmcid=pmcid, title="PET", source="test", abbreviations={"PCa": "prostate cancer"},
                     sentences=[Sentence(id=f"{pmcid}:s0001", section="results", paragraph=1, text=text)])

    def chat(prompt, system, model, role="agent", use_cache=True, on_usage=None, session=""):
        return model.model_validate({"findings": [
            _finding(kind="disease", name="PCa", role="study_population", sentence_ids=["s0001"]),
            _finding(kind="disease", name="renal cell carcinoma (RCC)", role="study_population", sentence_ids=["[PMC1:s0001]"]),
        ]})

    def mondo(name):
        looked_up.append(name)
        return [DiseaseCandidate(mondo=f"MONDO:{len(looked_up)}", label=name)]

    monkeypatch.setattr(run_module, "search_papers", lambda query, limit=10: [PaperHit(pmcid="PMC1", title="PET")])
    monkeypatch.setattr(run_module, "get_paper", paper)
    monkeypatch.setattr(run_module, "lookup_mondo", mondo)
    monkeypatch.setattr(pipeline, "chat_json", chat)
    run = run_pipeline(TRACER, UC, tmp_path, with_judge=False)
    assert looked_up == ["prostate cancer", "renal cell carcinoma"]
    assert [r.finding.disease_name for r in run.records] == ["PCa", "renal cell carcinoma (RCC)"]
    assert [r.finding.sentence_ids for r in run.records] == [["PMC1:s0001"]] * 2
