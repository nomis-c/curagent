"""The agent loop end to end with a scripted model (no network, no API key): tool dispatch, check 1 rejection
and retry, the budget with parallel tool calls, the trace, and replay from the LLM cache."""

import json

import pytest

from curagent import agent
from curagent import run as run_module
from curagent.agent import run_agent, system_prompt
from curagent.checks import judge_system
from curagent.http import HTTPError
from curagent.llm import LLMError
from curagent.pipeline import extract_system
from curagent.baselines import l0_system
from curagent.run import tools
from curagent.schema import Entity, Judgement, Paper, ProteinCandidate, Sentence
from curagent.store import load_findings
from curagent.usecases import USECASES, drugs, tracers

UC = tracers.USECASE
PSMA11 = Entity(entity_id="[68Ga]Ga-PSMA-11", type="peptide", synonyms=["Gozetotide"],
                known_uniprot=["P99999"], known_diseases=["Hidden disease"])
FOLH1 = ProteinCandidate(uniprot="Q04609", gene="FOLH1", protein="Glutamate carboxypeptidase 2",
                         names=["FOLH1", "PSMA", "Glutamate carboxypeptidase 2", "Prostate-specific membrane antigen"])
SSTR2 = ProteinCandidate(uniprot="P30874", gene="SSTR2", names=["SSTR2", "Somatostatin receptor type 2"])
PAPER = Paper(pmcid="PMC0000001", title="[68Ga]Ga-PSMA-11 PET", source="test", sentences=[
    Sentence(id="PMC0000001:s0000", section="results", paragraph=1,
             text="[68Ga]Ga-PSMA-11 bound to PSMA with high affinity (Kd 12 nM)."),
    Sentence(id="PMC0000001:s0001", section="intro", paragraph=2, text="[68Ga]Ga-DOTA-TATE targets SSTR2.")])


def call(tool, **args):
    return {"name": tool, "arguments": json.dumps(args)}


def unanswered(messages):
    """Tool call IDs without a tool message: the API rejects the next request if there are any."""
    asked = {tc["id"] for m in messages if m["role"] == "assistant" for tc in m.get("tool_calls", [])}
    return asked - {m["tool_call_id"] for m in messages if m["role"] == "tool"}


SCRIPT = [
    [call("get_entity")],
    [call("read_paper", pmcid="PMC0000001")],
    [call("find_sentences", pmcid="PMC0000001", terms=["affinity"])],
    [call("lookup_uniprot", name="PSMA"), call("lookup_uniprot", name="SSTR2")],          # parallel calls
    [call("record_finding", kind="target", relation="binds", target_name="SSTR2", uniprot="P30874",
          protein_role="target_of_entity", sentence_ids=["PMC0000001:s0001"], study_type="human")],  # rejected
    [call("record_finding", kind="target", relation="binds", target_name="PSMA", uniprot="Q04609",
          protein_role="target_of_entity", sentence_ids=["PMC0000001:s0000"], study_type="in_vitro")],
    [call("finish", note="FOLH1 supported"), call("search_papers", query="never runs")],   # after finish
]


@pytest.fixture
def scripted(monkeypatch):
    """Replace the model with SCRIPT and the network tools with fixed data."""
    seen = []

    def fake_chat_tools(messages, tool_list, use_cache=True, session=""):
        seen.append([dict(m) for m in messages])
        i = sum(1 for m in messages if m["role"] == "assistant")
        calls = SCRIPT[i] if i < len(SCRIPT) else []
        return {"content": "" if calls else "done",
                "tool_calls": [{"id": f"c{i}-{k}", **c} for k, c in enumerate(calls)],
                "usage": {"prompt_tokens": 100, "completion_tokens": 10}, "cached": False}

    monkeypatch.setattr(agent, "chat_tools", fake_chat_tools)
    monkeypatch.setattr(run_module, "get_paper", lambda pmcid: PAPER)
    monkeypatch.setattr(run_module, "lookup_uniprot",
                        lambda name, organism="human": [FOLH1] if name == "PSMA" else [SSTR2])
    return seen


def test_agent_run_end_to_end(scripted, tmp_path):
    run = run_agent(PSMA11, UC, tmp_path, with_judge=False)
    assert run.status == "finished" and run.note == "FOLH1 supported"
    assert [r.finding.uniprot for r in run.records] == ["Q04609"]
    assert [r.id for r in load_findings(tmp_path / "findings.jsonl")] == [run.records[0].id]

    trace = json.loads((tmp_path / "runs" / f"{run.run_id}.json").read_text())
    tools_called = [s["tool"] for s in trace["steps"]]
    assert "search_papers" not in tools_called                     # not executed after finish
    rejected = [s for s in trace["steps"] if s["tool"] == "record_finding" and '"rejected"' in s["result"]]
    assert len(rejected) == 1 and "do not name the tracer" in rejected[0]["result"]
    assert trace["tokens"] == {"prompt_tokens": 700, "completion_tokens": 70}

    assert not unanswered(run.messages)          # the call after finish got an answer too


def test_every_call_of_one_run_names_the_same_session(scripted, tmp_path, monkeypatch):
    """The run ID is the conversation: one session per tracer, for endpoints that route by it."""

    seen = []
    real = agent.chat_tools
    monkeypatch.setattr(agent, "chat_tools",
                        lambda messages, tool_list, use_cache=True, session="": seen.append(session)
                        or real(messages, tool_list, use_cache=use_cache))
    run = run_agent(PSMA11, UC, tmp_path, with_judge=False)
    assert set(seen) == {run.run_id} and len(seen) > 1


def test_budget_answers_every_parallel_call(scripted, tmp_path):
    run = run_agent(PSMA11, UC, tmp_path, max_steps=4, with_judge=False)
    assert run.status == "stopped"
    assert len(run.trace) == 4                    # steps 4 and 5 arrive together; only one fits the budget
    assert not run.records
    assert not unanswered(run.messages)
    assert "budget used up" in run.messages[-1]["content"] or "Budget almost used" in run.messages[-1]["content"]


def test_old_tool_results_are_shortened_for_the_model(scripted, tmp_path):
    run = run_agent(PSMA11, UC, tmp_path, with_judge=False)
    sent = scripted[5]                                     # 6th model call: turns 0-1 are older than the last 3
    tool_msgs = {m["tool_call_id"]: json.loads(m["content"]) for m in sent if m["role"] == "tool"}
    assert tool_msgs["c1-0"] == {"pmcid": "PMC0000001", "title": "[68Ga]Ga-PSMA-11 PET", "shortened": True}
    assert "shortened" not in tool_msgs["c4-0"]            # the last turns stay complete
    assert "abbreviations" in json.loads(next(m["content"] for m in run.messages
                                              if m.get("tool_call_id") == "c1-0"))   # full history kept


def test_a_second_run_sees_the_same_messages(scripted, tmp_path):
    """Tool results must not depend on the run (IDs with timestamps): else the LLM cache never replays a run."""
    first = run_agent(PSMA11, UC, tmp_path, with_judge=False)
    n = len(scripted)
    second = run_agent(PSMA11, UC, tmp_path, with_judge=False, use_cache=True)
    assert first.run_id != second.run_id
    assert scripted[n:] == scripted[:n]


def test_known_cells_never_reach_the_model(scripted, tmp_path):
    run_agent(PSMA11, UC, tmp_path, with_judge=False)
    assert "P99999" not in json.dumps(scripted) and "Hidden disease" not in json.dumps(scripted)


@pytest.mark.parametrize("uc", USECASES.values(), ids=lambda uc: uc.name)
def test_no_prompt_gives_away_an_answer(uc):
    """An example such as "FAPI -> FAP" in a prompt would make the evaluation worthless."""
    prompts = system_prompt(uc) + judge_system(uc) + extract_system(uc) + l0_system(uc) + json.dumps(tools(uc))
    for answer in ("FOLH1", "SSTR", "FAP", "GLUT", "SLC", "hexokinase", "NaF", "MIBG", "EGFR", "PARP", "CD20", "PD-1"):
        assert answer not in prompts


def test_prompts_follow_the_use_case():
    prompt = system_prompt(drugs.USECASE)
    assert "drug" in prompt and "tracer" not in prompt.lower() and "radio" not in prompt.lower()
    record = next(t for t in tools(drugs.USECASE) if t["function"]["name"] == "record_finding")
    assert record["function"]["parameters"]["properties"]["relation"]["enum"] == ["inhibits", "binds", "no_protein_target"]


def _trace(tmp_path):
    return json.loads(next((tmp_path / "runs").glob("*.json")).read_text(encoding="utf-8"))


def test_a_model_error_marks_the_run_as_failed(tmp_path, monkeypatch):
    def broken(messages, tool_list, use_cache=True, session=""):
        raise LLMError("LLM request failed: HTTP 500")

    monkeypatch.setattr(agent, "chat_tools", broken)
    with pytest.raises(LLMError):
        run_agent(PSMA11, UC, tmp_path)
    assert _trace(tmp_path)["status"] == "failed" and "HTTP 500" in _trace(tmp_path)["note"]


def test_a_run_without_any_working_search_is_failed_not_empty(tmp_path, monkeypatch):
    """Otherwise an outage of Europe PMC would look like "no evidence exists"."""
    script = [[call("search_papers", query="PSMA-11")], [call("finish", note="nothing found")]]

    def model(messages, tool_list, use_cache=True, session=""):
        i = sum(1 for m in messages if m["role"] == "assistant")
        return {"content": "", "tool_calls": [{"id": f"c{i}", **c} for c in script[i]],
                "usage": {"prompt_tokens": 1, "completion_tokens": 1}, "cached": False}

    def down(query, limit=10):
        raise HTTPError("HTTPError: 503 for search")

    monkeypatch.setattr(agent, "chat_tools", model)
    monkeypatch.setattr(run_module, "search_papers", down)
    with pytest.raises(HTTPError):
        run_agent(PSMA11, UC, tmp_path)
    assert _trace(tmp_path)["status"] == "failed"


def test_the_judge_writes_its_verdict_and_a_judge_error_keeps_the_finding(scripted, tmp_path, monkeypatch):
    verdict = Judgement(verdict="supported", relation_ok=True, role_ok=True, reason="stated")
    monkeypatch.setenv("JUDGE_MODEL", "model-b")
    monkeypatch.setattr(run_module, "judge", lambda record, uc: verdict)
    run_agent(PSMA11, UC, tmp_path / "a")
    stored = load_findings(tmp_path / "a" / "findings.jsonl")[0]
    assert (stored.judgement, stored.judge_model) == (verdict, "model-b")

    def broken(record, uc):
        raise LLMError("busy")

    monkeypatch.setattr(run_module, "judge", broken)
    run_agent(PSMA11, UC, tmp_path / "b")
    assert load_findings(tmp_path / "b" / "findings.jsonl")[0].judgement is None


def test_a_bug_in_a_tool_is_not_reported_as_an_empty_result(scripted, tmp_path, monkeypatch):
    def buggy(pmcid):
        raise AttributeError("bug in our code")

    monkeypatch.setattr(run_module, "get_paper", buggy)
    with pytest.raises(AttributeError):
        run_agent(PSMA11, UC, tmp_path, with_judge=False)
    assert _trace(tmp_path)["status"] == "failed"


@pytest.mark.parametrize("tool, args", [
    ("find_sentences", {"pmcid": 1}), ("find_sentences", {"pmcid": None}), ("read_sentences", {"first_id": None, "last_id": 3}),
    ("read_paper", {"pmcid": None}), ("lookup_uniprot", {"name": None}), ("lookup_mondo", {"name": ["a"]}),
    ("search_papers", {"query": None}), ("search_papers", {"query": "x", "limit": "many"}),
    ("record_finding", {"kind": "target"}), ("finish", {}), ("no_such_tool", {}),
])
def test_wrong_arguments_are_an_answer_to_the_model_and_not_a_crash(tmp_path, tool, args):
    result = run_module.Run(PSMA11, UC, tmp_path, "agent").call(tool, args)
    assert "error" in result or result["status"] == "rejected"


def test_a_single_term_given_as_text_is_one_term(tmp_path):
    run = run_module.Run(PSMA11, UC, tmp_path, "agent")
    run.ctx.papers["PMC0000001"] = PAPER
    assert run.call("find_sentences", {"pmcid": "PMC0000001", "terms": "glucose"})["sentences"] == []
    assert len(run.call("find_sentences", {"pmcid": "PMC0000001", "terms": "affinity"})["sentences"]) == 1
