"""Baseline L0: the plain LLM without retrieval, its citations checked like gencite does.

The model answers from memory with PMIDs. Each cited PMID is then fetched (Europe PMC, title + abstract):
  - code: does the PMID exist? does the paper name the entity? does it name the protein / disease?
  - judge: the same judge as for the agent, on the claim and the abstracts it cites
           (skipped when no cited paper names the entity: then the claim is unsupported by code)
The judge sees abstracts here and full-text sentences for the two modes, which favours the modes.
Output: one L0Result per entity in baselines/l0.jsonl (the last line per entity counts).
"""

import html
import json
import re
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal, Optional

from pydantic import BaseModel, Field

from curagent.assemble import assemble
from curagent.checks import judge_system, judge_text
from curagent.files import file_lock
from curagent.http import get
from curagent.literature import SEARCH_URL
from curagent.llm import chat_json, model_for
from curagent.lookups import lookup_mondo, lookup_uniprot
from curagent.names import NameMatcher, terms_regex
from curagent.schema import Entity, Judgement, L0Citation, L0Claim, L0Result, Sentence
from curagent.usecase import UseCase

L0_SYSTEM = """You are an expert on {entity}s. Answer from your own knowledge.
For the {entity} given, list its protein target(s) and how it acts on them, and the diseases it was studied in.
For each item write a one-sentence claim and up to 3 PubMed IDs (PMIDs) of papers that support it.
Relations:
{relations}
At most 3 targets and 3 diseases. Output JSON only:
{{"items": [{{"kind": "target", "name": "protein as you would write it", "relation": "{relation_names}",
  "claim": "one sentence", "pmids": ["12345678"]}},
  {{"kind": "disease", "name": "disease", "claim": "one sentence", "pmids": ["..."]}}]}}"""


class L0Item(BaseModel):
    kind: Literal["target", "disease"]
    name: str
    relation: Optional[str] = None
    claim: str = ""
    pmids: list[str] = Field(default_factory=list)


class L0Answer(BaseModel):
    items: list[L0Item] = Field(default_factory=list)


def l0_system(uc: UseCase) -> str:
    return L0_SYSTEM.format(entity=uc.entity, relations=uc.relation_lines(), relation_names="|".join(uc.relations))


def fetch_pubmed(pmid: str) -> dict | None:
    """Title + abstract of a PubMed record from Europe PMC, or None if the PMID does not exist."""
    data = json.loads(get(SEARCH_URL, {"query": f"EXT_ID:{pmid} AND SRC:MED", "resultType": "core",
                                       "format": "json", "pageSize": 1}))
    hits = data.get("resultList", {}).get("result", [])
    if not hits:
        return None
    h = hits[0]
    return {"title": _plain(h.get("title", "")), "abstract": _plain(h.get("abstractText", "") or "")}


def _plain(text: str) -> str:
    """'&lt;sup&gt;89&lt;/sup&gt;Zr' -> '89Zr': entities first, then tags (Europe PMC escapes both)."""
    text = re.sub(r"<[^>]+>", "", html.unescape(html.unescape(text or "")))
    return re.sub(r"\s+", " ", text).strip()


def _clean_pmid(p: str) -> str:
    return re.sub(r"\D", "", str(p))


def score_item(item: L0Item, entity_id: str, uc: UseCase, matcher: NameMatcher, session: str = "") -> L0Claim:
    c = L0Claim(kind=item.kind, name=item.name, relation=item.relation, claim=item.claim, citations=[],
                verdict="no_citation")
    if item.kind == "target":
        cands = lookup_uniprot(item.name) if item.name else []
        if cands:
            c.uniprot, c.gene = cands[0].uniprot, cands[0].gene
        object_names = (cands[0].names if cands else []) + [item.name]
    else:
        cands = lookup_mondo(item.name) if item.name else []
        if cands:
            c.mondo, c.disease_label, c.disease_synonyms = cands[0].mondo, cands[0].label, cands[0].synonyms
        object_names = ([cands[0].label] + cands[0].synonyms if cands else []) + [item.name]
    obj = terms_regex([n for n in object_names if n and len(n) >= 2])

    sentences: list[Sentence] = []
    for raw in item.pmids[:3]:
        pmid = _clean_pmid(raw)
        if not pmid:
            continue
        rec = fetch_pubmed(pmid)
        if rec is None:
            c.citations.append(L0Citation(pmid=pmid, exists=False))
            continue
        text = f"{rec['title']} {rec['abstract']}"
        cit = L0Citation(pmid=pmid, exists=True, title=rec["title"], mentions_entity=matcher.mentions(text),
                         mentions_object=bool(obj.search(text)))
        c.citations.append(cit)
        if cit.mentions_entity:
            blocks = [("title", rec["title"]), ("abstract", rec["abstract"])]
            sentences += assemble(f"PMID{pmid}", pmid, None, "europepmc", blocks).sentences

    if not c.citations:
        c.verdict, c.reason = "no_citation", "no PMID given"
    elif not any(x.exists for x in c.citations):
        c.verdict, c.reason = "invalid_id", "no cited PMID exists"
    elif not sentences:
        c.verdict, c.reason = "unsupported", "code: no cited paper names the entity (judge skipped)"
    else:
        if item.kind == "target":
            lines = [f"{entity_id} {(item.relation or '').replace('_', ' ')} {item.name} (UniProt {c.uniprot}: {c.gene}).",
                     "Claimed role of the protein: target_of_entity."]
        else:
            lines = [f"{entity_id} was studied in {item.name} (MONDO {c.mondo}: {c.disease_label}).",
                     "Claimed role of the disease: study_population."]
        lines.append(f"Claim as written: {item.claim}")
        prompt = judge_text(entity_id, lines, "cited abstracts", sentences)
        j = chat_json(prompt, judge_system(uc), Judgement, role="judge", session=session)
        c.verdict, c.reason = j.verdict, j.reason
    return c


def run_l0(entity: Entity, uc: UseCase, root: Path, log: Callable[[str], None] | None = None) -> L0Result:
    matcher = NameMatcher.of(entity, uc)
    prompt = f"{uc.entity.upper()}: {entity.entity_id}\nAlso known as: {', '.join(matcher.names[1:6]) or '-'}"
    session = "l0-" + re.sub(r"[^A-Za-z0-9]+", "-", entity.entity_id).strip("-")[:40]
    answer = chat_json(prompt, l0_system(uc), L0Answer, role="agent", session=session)
    claims = [score_item(item, entity.entity_id, uc, matcher, session) for item in answer.items[:6]]
    result = L0Result(entity_id=entity.entity_id, usecase=uc.name, model=model_for("agent"), claims=claims,
                      created=datetime.now(timezone.utc).isoformat(timespec="seconds"))
    path = root / "baselines" / "l0.jsonl"
    with file_lock(path), path.open("a", encoding="utf-8") as handle:
        handle.write(result.model_dump_json() + "\n")
    for claim in claims if log else []:
        log(f"{entity.entity_id}  {claim.kind}  {claim.name}  {claim.verdict}  {claim.reason}")
    return result
