"""Verify claims against excerpts of a paper. No UniProt or MONDO lookup.

One call proposes claims from the excerpts around the tracer's name. A second
call, the judge, decides whether those same excerpts support each claim.
Identifiers are left empty.
"""

from __future__ import annotations

import json
from pathlib import Path

from pydantic import BaseModel

from curagent.context import extract_context
from curagent.files import atomic_write, file_lock
from curagent.llm import chat_json
from curagent.schema import Judgement, QueryPaper

MAX_CLAIMS = 4

_PROPOSE_SYSTEM = """You extract claims about one radiotracer from excerpts of a paper.
The excerpts are the title, the abstract, and a few sentences around each mention of the tracer.
A target claim names the protein the tracer binds, is transported by, or is trapped by.
A disease claim names the patients who were studied, not a comparison group and not background.
Use the protein or disease name as written in the excerpts.
Do not invent UniProt accessions or MONDO ids.
At most 4 claims. relation is binds, transported_by, trapped_by, or no_protein_target for a target, and null for a disease.
"""

_JUDGE_SYSTEM = """You verify one claim about a radiotracer against the excerpts you are given.
The excerpts are the title, the abstract, and a few sentences around each mention of the tracer.
Relations: binds (the tracer binds a protein), transported_by (uptake through a transporter), trapped_by (retained after an enzyme step), no_protein_target (no protein mediates the signal).
A target is supported only when the text says this tracer acts through that protein, not when the protein is only a biomarker or another tracer's target.
A disease is supported only when those patients are the study population.
relation_ok is always true for a disease claim.
Judge only the text in the prompt. Do not look up identifiers.
"""


class ClaimDraft(BaseModel):
    kind: str
    name: str
    relation: str | None = None
    claim: str


class ClaimList(BaseModel):
    claims: list[ClaimDraft] = []


class VerificationRecord(BaseModel):
    entity_id: str
    pmcid: str
    title: str = ""
    kind: str
    name: str
    relation: str | None = None
    claim: str
    judgement: Judgement


def verify_paper(entity_id: str, names: list[str], paper: QueryPaper) -> list[VerificationRecord]:
    """Propose claims from excerpts around the tracer, then judge each one against those excerpts."""

    text = extract_context(paper, [entity_id, *names])
    if not text:
        return []
    proposed = chat_json(_propose_prompt(entity_id, names, paper, text), _PROPOSE_SYSTEM, ClaimList)
    records = []
    for draft in proposed.claims[:MAX_CLAIMS]:
        if draft.kind not in ("target", "disease") or not draft.name.strip() or not draft.claim.strip():
            continue
        judgement = chat_json(
            _judge_prompt(entity_id, names, paper, text, draft),
            _JUDGE_SYSTEM,
            Judgement,
            role="judge",
        )
        if draft.kind == "disease":
            judgement.relation_ok = True
        records.append(
            VerificationRecord(
                entity_id=entity_id,
                pmcid=paper.pmcid,
                title=paper.title,
                kind=draft.kind,
                name=draft.name.strip(),
                relation=draft.relation,
                claim=draft.claim.strip(),
                judgement=judgement,
            )
        )
    return records


def write_verifications(path: Path, records: list[VerificationRecord]) -> int:
    """Append records that are not already stored. Returns how many were added."""

    fresh = [record for record in records if _key(record) not in _existing_keys(path)]
    if not fresh:
        return 0
    with file_lock(path):
        seen = _existing_keys(path)
        adding = [record for record in fresh if _key(record) not in seen]
        if not adding:
            return 0
        path.parent.mkdir(parents=True, exist_ok=True)
        existing = path.read_text(encoding="utf-8") if path.is_file() else ""
        body = existing + "".join(record.model_dump_json() + "\n" for record in adding)
        atomic_write(path, body)
    return len(adding)


def _existing_keys(path: Path) -> set[tuple]:
    if not path.is_file():
        return set()
    keys = set()
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        try:
            item = json.loads(line)
        except json.JSONDecodeError:
            continue
        keys.add((item.get("entity_id"), item.get("pmcid"), item.get("kind"), item.get("name"), item.get("claim")))
    return keys


def _key(record: VerificationRecord) -> tuple:
    return (record.entity_id, record.pmcid, record.kind, record.name, record.claim)


def _also_known(names: list[str], entity_id: str) -> str:
    extras = [name for name in names if name and name != entity_id]
    if not extras:
        return ""
    return "Also known as: " + "; ".join(extras) + "\n"


def _paper_block(paper: QueryPaper, text: str) -> str:
    return f"PAPER {paper.pmcid}: {paper.title}\n{text}"


def _propose_prompt(entity_id: str, names: list[str], paper: QueryPaper, text: str) -> str:
    return (
        f"RADIOTRACER: {entity_id}\n"
        f"{_also_known(names, entity_id)}\n"
        f"{_paper_block(paper, text)}"
    )


def _judge_prompt(entity_id: str, names: list[str], paper: QueryPaper, text: str, draft: ClaimDraft) -> str:
    if draft.kind == "target":
        relation = draft.relation or "unspecified"
        finding = (
            f"{entity_id} {relation} {draft.name}.\n"
            f"Claim: {draft.claim}\n"
            "Claimed role of the protein: target of this tracer.\n"
            "No identifier lookup was done."
        )
    else:
        finding = (
            f"Disease named for {entity_id}: {draft.name}.\n"
            f"Claim: {draft.claim}\n"
            "Claimed role: study population.\n"
            "No identifier lookup was done."
        )
    return (
        f"ENTITY: {entity_id}\n"
        f"{_also_known(names, entity_id)}\n"
        f"FINDING:\n{finding}\n\n"
        f"{_paper_block(paper, text)}"
    )
