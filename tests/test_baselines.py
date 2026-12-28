"""L0: the plain model answers from memory, then its citations are fetched and checked."""

import json

import httpx
import pytest

from curagent import baselines
from curagent.baselines import run_l0
from curagent.schema import Entity, Judgement, ProteinCandidate
from curagent.store import load_l0
from curagent.usecases import tracers

TRACER = Entity(entity_id="[68Ga]Ga-PSMA-11", known_uniprot=["P99999"])
RECORDS = {
    "1": {"title": "&lt;sup&gt;68&lt;/sup&gt;Ga-PSMA-11 binds PSMA", "abstractText": "It binds."},
    "2": {"title": "Surgical lights", "abstractText": "Nothing about tracers."},
}


@pytest.fixture
def plain(cfg, monkeypatch):
    asked = {"judge": 0, "prompts": []}

    def handler(request):
        pmid = request.url.params["query"].split()[0].removeprefix("EXT_ID:")
        return httpx.Response(200, json={"resultList": {"result": [RECORDS[pmid]] if pmid in RECORDS else []}})

    def chat(prompt, system, model, role="agent", **_):
        asked["prompts"].append(prompt)
        if model is Judgement:
            asked["judge"] += 1
            assert "68Ga-PSMA-11 binds PSMA" in prompt
            return Judgement(verdict="supported", relation_ok=True, role_ok=True, reason="stated")
        item = {"kind": "target", "name": "PSMA", "relation": "binds", "claim": "It binds PSMA."}
        return model.model_validate({"items": [{**item, "pmids": p} for p in (["PMID: 1"], ["2"], ["999"], [])]})

    monkeypatch.setattr(cfg, "HTTP_TRANSPORT", httpx.MockTransport(handler))
    monkeypatch.setenv("LLM_MODEL", "model-a")
    monkeypatch.setattr(baselines, "chat_json", chat)
    monkeypatch.setattr(baselines, "lookup_uniprot", lambda name: [ProteinCandidate(uniprot="Q04609", gene="FOLH1", names=["PSMA"])])
    return asked


def test_every_citation_is_fetched_and_only_a_matching_one_reaches_the_judge(plain, tmp_path):
    result = run_l0(TRACER, tracers.USECASE, tmp_path)
    assert [claim.verdict for claim in result.claims] == ["supported", "unsupported", "invalid_id", "no_citation"]
    assert plain["judge"] == 1
    first = result.claims[0].citations[0]
    assert first.title == "68Ga-PSMA-11 binds PSMA" and first.mentions_entity and first.mentions_object
    assert result.claims[0].uniprot == "Q04609"
    assert load_l0(tmp_path / "baselines" / "l0.jsonl") == {TRACER.entity_id: result}
    assert "P99999" not in json.dumps(plain["prompts"])
