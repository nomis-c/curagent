"""Mode `agent`: the model decides what to search, which papers and sentences to read, and when to stop.

It can only write through `record_finding`, which runs check 1 and returns errors to fix.
"""

import json
from collections.abc import Callable
from pathlib import Path

from curagent.llm import assistant_message, chat_tools
from curagent.run import Run, _short, judge_records, tools
from curagent.schema import Entity
from curagent.usecase import UseCase

MAX_STEPS = 40  # tool calls per entity
MAX_DISEASES = 5

SYSTEM = """You are a biocuration agent. For ONE {entity} you find, in open-access full-text papers,
(1) its protein target(s) and mechanism, (2) the diseases it was studied in.

Every fact you record must be stated in 1-3 consecutive sentences of a paper you read, cited by sentence ID.
Your background knowledge is useful to decide WHERE to look, never as evidence.

Workflow:
1. get_entity -> names and synonyms.
2. search_papers with the name (try a few variants). Prefer primary studies about this {entity}; reviews are
   fine to find the target but mark study_type "review".
3. read_paper on 2-4 promising papers, then find_sentences with terms such as {terms}.
   Use read_sentences for context.
4. lookup_uniprot with the protein name as written in the paper; choose the right candidate.
5. record_finding. If it returns errors, fix the finding (other sentences, other candidate) or drop it.
6. Diseases, only after the target is done: find_sentences with terms such as {disease_terms}; lookup_mondo;
   record_finding. Stop after {max_diseases} diseases with role study_population.
7. finish with a one-line note when the target is supported by sentences from 2 papers and the diseases are done,
   or when nothing more can be found.

A cited span is checked by code. It must
- be 1-3 sentences with consecutive IDs from ONE paragraph,
- name this {entity} itself, and
- name the protein (outside the {entity}'s own name) or the disease, as you give it in target_name / disease_name.
If one sentence does not have all of this, look at its neighbours with read_sentences before you record.

Relations (a {entity} can have several targets with different relations: record each one):
{relations}
Roles: protein_role "target_of_entity" only for the protein THIS {entity} acts on. A biomarker, the target of
another {entity} in a comparison, or a background protein is NOT a target; you may record it with that role
if it is prominent, it will not fill a cell.
disease_role "study_population" only if the {entity} was used in patients or models with that disease; not for
background or comparison diseases.
If papers state a mechanism that needs no protein, record relation "no_protein_target" with that sentence, without
target_name and uniprot.
Never type an ID that a lookup did not return.
To save context, results of older tool calls are shortened ("shortened": true): sentence texts are cut, paper
outlines and synonym lists dropped. The IDs stay valid; use read_sentences to see a sentence in full again.

Domain notes:
{notes}"""


def system_prompt(uc: UseCase) -> str:
    return SYSTEM.format(entity=uc.entity, terms=", ".join(uc.target_terms), relations=uc.relation_lines(),
                         disease_terms=", ".join(uc.disease_terms), max_diseases=MAX_DISEASES, notes=uc.agent_notes)


KEEP_FULL = 3   # the model sees the tool results of its last 3 turns in full, older ones shortened


def _compact(name: str, result) -> dict:
    """Short form of an old tool result: what the agent needs to go on (IDs, titles, candidates), not the text.
    Without this every paper text is sent again with every later call (~320k tokens per tracer)."""
    if not isinstance(result, dict) or "error" in result:
        return result
    if name == "search_papers":
        out = {"hits": [{"pmcid": h.get("pmcid"), "title": _short(h.get("title") or "", 80), "year": h.get("year")}
                        for h in result.get("hits", [])]}
    elif name == "read_paper":
        out = {"pmcid": result.get("pmcid"), "title": _short(result.get("title") or "", 80)}
    elif name in ("find_sentences", "read_sentences"):
        out = {"sentences": [{"id": x["id"], "text": _short(x["text"], 120)} for x in result.get("sentences", [])]}
    elif name == "lookup_uniprot":
        out = {"candidates": [{k: c.get(k) for k in ("uniprot", "gene", "protein", "organism")}
                              for c in result.get("candidates", [])[:5]]}
    elif name == "lookup_mondo":
        out = {"candidates": [{k: c.get(k) for k in ("mondo", "label")} for c in result.get("candidates", [])[:5]]}
    else:
        return result
    return {**out, "shortened": True}


def _context(messages: list[dict], results: dict, keep: int = KEEP_FULL) -> list[dict]:
    """The messages the model gets: tool results older than its last `keep` turns are shortened.
    `messages` itself keeps the full results. Deterministic, so the LLM cache still replays a run."""
    turns = [i for i, m in enumerate(messages) if m["role"] == "assistant"]
    if len(turns) <= keep:
        return messages
    cutoff = turns[-keep]
    return [{**m, "content": json.dumps(_compact(*results[m["tool_call_id"]]), ensure_ascii=False)}
            if i < cutoff and m["role"] == "tool" and m["tool_call_id"] in results else m
            for i, m in enumerate(messages)]


def run_agent(
    entity: Entity,
    uc: UseCase,
    root: Path,
    max_steps: int = MAX_STEPS,
    use_cache: bool = True,
    with_judge: bool = True,
    log: Callable[[str], None] | None = None,
) -> Run:
    run = Run(entity, uc, root, "agent", log)
    tool_list = tools(uc)
    messages = [{"role": "system", "content": system_prompt(uc)},
                {"role": "user", "content": f"Curate {uc.entity}: {entity.entity_id}. Budget: {max_steps} tool calls."}]
    run.messages = messages          # kept for debugging, not saved
    steps, warned, results = 0, False, {}
    with run.recorded():
        while steps < max_steps and not run.finished:
            step = chat_tools(_context(messages, results), tool_list, use_cache=use_cache, session=run.run_id)
            run.add_usage(step["usage"], step["cached"])
            messages.append(assistant_message(step))
            if not step["tool_calls"]:
                run.note = run.note or _short(step["content"], 300)
                break
            for tc in step["tool_calls"]:
                # every tool call needs an answer, also the ones past the budget (parallel calls in one step)
                if steps >= max_steps or run.finished:
                    result = {"error": "Not executed: tool budget used up." if steps >= max_steps
                              else "Not executed: the run is finished."}
                else:
                    try:
                        args = json.loads(tc["arguments"] or "{}")
                    except json.JSONDecodeError:
                        args = {}
                    result = run.call(tc["name"], args if isinstance(args, dict) else {})
                    results[tc["id"]] = (tc["name"], result)
                    steps += 1
                    run.log(f"[{steps:02d}] {tc['name']}({_short(json.dumps(args, ensure_ascii=False), 120)})"
                            f" -> {_short(json.dumps(result, ensure_ascii=False), 160)}")
                messages.append({"role": "tool", "tool_call_id": tc["id"],
                                 "content": json.dumps(result, ensure_ascii=False)})
            if not warned and steps >= max_steps - 3 and not run.finished:
                messages.append({"role": "user", "content": "Budget almost used: record what is supported, then finish."})
                warned = True
        run.status = "finished" if run.finished else "stopped"
    if with_judge:
        judge_records(run.records, uc, root / "findings.jsonl", run.log)
    return run
