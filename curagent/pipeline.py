"""Mode `pipeline`: a fixed route in code. Search, read, pick sentences, one extraction call per paper.

The model never chooses a query, a paper or an ID, and it gets no second try. Everything it extracts
goes through the same check 1 and the same judge as a finding of the agent.
"""

import re
from collections.abc import Callable
from pathlib import Path

from pydantic import BaseModel

from curagent.checks import names_this_protein
from curagent.literature import find_sentences
from curagent.llm import chat_json
from curagent.names import NameMatcher
from curagent.run import MAX_SENTENCES, Run, judge_records
from curagent.names import terms_regex
from curagent.schema import NO_TARGET, DiseaseCandidate, Entity, Paper, ProteinCandidate, Sentence
from curagent.usecase import UseCase

N_PAPERS = 5
_QUERY_NAMES = 4

EXTRACT_SYSTEM = """You extract facts about ONE {entity} from numbered sentences of one paper.
Use ONLY the sentences, never background knowledge.
(1) Its protein target(s). Relations:
{relations}
    role: target_of_entity only for the protein THIS {entity} acts on; otherwise target_of_other, biomarker or background.
    For no_protein_target leave name and role empty and cite the sentence that states the mechanism.
(2) The diseases it was studied in.
    role: study_population only if the {entity} was used in patients or models with that disease; otherwise
    comparison or background.
For each fact cite 1-3 sentences with consecutive IDs from one paragraph. Together they must name the {entity} and
the protein or disease. Write the name exactly as it is written there.

Domain notes:
{notes}

Output JSON only:
{{"findings": [{{"kind": "target|disease", "name": "as written", "relation": "{relation_names} (null for a disease)",
  "role": "...", "sentence_ids": ["..."], "study_type": "in_vitro|animal|human|review", "species": "..."}}]}}
Return {{"findings": []}} if the sentences state nothing of this."""


class Extracted(BaseModel):
    kind: str = ""
    name: str | None = ""
    relation: str | None = None
    role: str | None = ""
    sentence_ids: list[str] = []
    study_type: str | None = ""
    species: str | None = None


class Extraction(BaseModel):
    findings: list[Extracted] = []


def extract_system(uc: UseCase) -> str:
    return EXTRACT_SYSTEM.format(entity=uc.entity, relations=uc.relation_lines(), notes=uc.agent_notes,
                                 relation_names="|".join(uc.relations))


def run_pipeline(
    entity: Entity,
    uc: UseCase,
    root: Path,
    n_papers: int = N_PAPERS,
    use_cache: bool = True,
    with_judge: bool = True,
    log: Callable[[str], None] | None = None,
) -> Run:
    run = Run(entity, uc, root, "pipeline", log)
    with run.recorded():
        read = 0
        for pmcid in _candidates(run):
            if read >= n_papers:
                break
            if "error" in run.call("read_paper", {"pmcid": pmcid}):
                continue
            read += 1
            paper = run.ctx.papers[pmcid]
            sentences = pick_sentences(paper, run.ctx.matcher.with_abbreviations(paper.abbreviations), uc)
            if not sentences:
                continue
            extraction = chat_json(_prompt(run, sentences), extract_system(uc), Extraction, role="agent",
                                   use_cache=use_cache, on_usage=run.add_usage, session=run.run_id)
            for item in extraction.findings:
                _record(run, item, paper)
        run.finished, run.status, run.note = True, "finished", f"{read} papers read"
    if with_judge:
        judge_records(run.records, uc, root / "findings.jsonl", run.log)
    return run


def _candidates(run: Run) -> list[str]:
    """PMCIDs of a target query and a disease query, taking turns, without repeats."""
    names = " OR ".join(f'"{name}"' for name in run.ctx.matcher.names[:_QUERY_NAMES])
    lists = []
    for words in (run.uc.target_search, run.uc.disease_search):
        result = run.call("search_papers", {"query": f"({names}) AND ({' OR '.join(words)})", "limit": 10})
        lists.append([hit["pmcid"] for hit in result.get("hits", [])])
    turns = [pmcid for index in range(max(map(len, lists))) for hits in lists for pmcid in hits[index : index + 1]]
    return list(dict.fromkeys(turns))


def pick_sentences(paper: Paper, matcher: NameMatcher, uc: UseCase) -> list[Sentence]:
    """Sentences that name the tracer next to a target or disease term, with one neighbour on each side."""
    chosen: set[str] = set()
    for terms in (uc.target_terms, uc.disease_terms):
        pattern = re.compile("|".join(re.escape(term) for term in terms), re.I)
        chosen.update(s.id for s in find_sentences(paper, matcher.pattern, pattern, limit=MAX_SENTENCES))
    keep: set[int] = set()
    for index, sentence in enumerate(paper.sentences):
        if sentence.id not in chosen:
            continue
        for near in (index - 1, index, index + 1):
            if 0 <= near < len(paper.sentences) and paper.sentences[near].paragraph == sentence.paragraph:
                keep.add(near)
    return [paper.sentences[index] for index in sorted(keep)]


def _prompt(run: Run, sentences: list[Sentence]) -> str:
    names = ", ".join(run.ctx.matcher.names[1:6]) or "-"
    lines = [f"[{s.id}] ({s.section}, paragraph {s.paragraph}) {s.text}" for s in sentences]
    return f"{run.uc.entity.upper()}: {run.entity.entity_id} (also: {names})\n\n" + "\n".join(lines)


def _full_name(name: str, paper: Paper) -> str:
    """The name to look up: "PCa" as the paper defines it, "renal cell carcinoma (RCC)" without the short form."""
    return paper.abbreviations.get(name) or re.sub(r"\s*\([^()]*\)$", "", name)


def _pick_protein(run: Run, candidates: list[dict], name: str) -> dict | None:
    """The first candidate this name really belongs to. UniProt ranks "CD3" above POLR1G (synonym CD3EAP)
    and "AMPAR" above a calcium-channel subunit; taking hit one would write that ID into the table."""
    for candidate in candidates:
        cand = ProteinCandidate.model_validate(candidate)
        if names_this_protein(name, cand, run.uc):
            return candidate
    return None


def _pick_disease(candidates: list[dict], name: str) -> dict | None:
    """The first term that really carries this name, else the best-ranked one. OLS puts "adult Refsum
    disease" above the respiratory syndrome for "ARDS"; only the second one has that synonym."""
    for candidate in candidates:
        cand = DiseaseCandidate.model_validate(candidate)
        if terms_regex([cand.label] + list(cand.synonyms)).search(name):
            return candidate
    return candidates[0] if candidates else None


def _record(run: Run, item: Extracted, paper: Paper) -> None:
    """Look the name up, take the candidate the name belongs to, and hand the finding to check 1."""
    name = (item.name or "").strip()
    query = _full_name(name, paper)
    # The model often drops the paper from an ID ("s0003"). There is only one paper it can mean.
    ids = [f"{paper.pmcid}:{sentence_id.strip('[] ').split(':')[-1]}" for sentence_id in item.sentence_ids]
    finding = {"kind": item.kind, "sentence_ids": ids, "study_type": item.study_type,
               "species": item.species}
    if item.kind == "disease":
        found = run.call("lookup_mondo", {"name": query}).get("candidates", []) if name else []
        chosen = _pick_disease(found, query) or _pick_disease(found, name)
        if chosen is None:
            return
        finding.update(disease_name=name, mondo=chosen["mondo"], disease_role=item.role)
    else:
        finding["relation"] = item.relation
        if item.relation != NO_TARGET:
            found = run.call("lookup_uniprot", {"name": query}).get("candidates", []) if name else []
            chosen = _pick_protein(run, found, query) or _pick_protein(run, found, name)
            if chosen is None:
                run.log(f"target {name}: no candidate of {len(found)} is called that, dropped")
                return
            finding.update(target_name=name, uniprot=chosen["uniprot"], protein_role=item.role)
    result = run.call("record_finding", finding)
    run.log(f"{item.kind} {name or item.relation}: {result['status'] if 'status' in result else result}")
