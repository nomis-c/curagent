"""One run for one entity: the tools, what was read and looked up, the trace, and the findings.

Both modes write through `Run.record_finding`, which runs check 1. So the agent and the fixed
pipeline differ only in who decides what to search and read.
"""

import json
import re
import time
from collections.abc import Callable
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

from curagent.checks import Context, check_finding, judge
from curagent.files import atomic_write
from curagent.http import HTTPError
from curagent.literature import find_sentences, get_paper, outline, search_papers, sentence_range
from curagent.llm import LLMError, model_for
from curagent.lookups import lookup_mondo, lookup_uniprot
from curagent.names import NameMatcher
from curagent.schema import NO_TARGET, Entity, Finding, FindingRecord
from curagent.store import append_finding, update_finding
from curagent.usecase import UseCase

MAX_SENTENCES = 25  # per find_sentences call


def _fn(name: str, description: str, properties: dict | None = None, required: list[str] | None = None) -> dict:
    params = {"type": "object", "properties": properties or {}}
    if required:
        params["required"] = required
    return {"type": "function", "function": {"name": name, "description": description, "parameters": params}}


def tools(uc: UseCase) -> list[dict]:
    sections = ["title", "abstract", "intro", "methods", "results", "discussion", "conclusion", "other"]
    record = {
        "kind": {"type": "string", "enum": ["target", "disease"]},
        "relation": {"type": "string", "enum": list(uc.relations)},
        "target_name": {"type": "string", "description": "protein name as written in the sentences"},
        "uniprot": {"type": "string", "description": "accession returned by lookup_uniprot"},
        "protein_role": {"type": "string", "enum": ["target_of_entity", "target_of_other", "biomarker", "background"]},
        "sentence_ids": {"type": "array", "items": {"type": "string"}, "description": "1-3 consecutive IDs from one paragraph"},
        "study_type": {"type": "string", "enum": ["in_vitro", "animal", "human", "review"]},
        "species": {"type": "string"},
        "note": {"type": "string", "description": "one line for the human reviewer"},
        "disease_name": {"type": "string", "description": "disease as written in the sentences"},
        "mondo": {"type": "string", "description": "MONDO ID returned by lookup_mondo"},
        "disease_role": {"type": "string", "enum": ["study_population", "comparison", "background"]},
    }
    return [
        _fn("get_entity", f"Names and synonyms of the {uc.entity} from our table."),
        _fn("search_papers", "Search open-access full-text papers (Europe PMC query syntax, e.g. "
                             "'\"PSMA-11\" AND PET').",
            {"query": {"type": "string"}, "limit": {"type": "integer", "default": 10}}, ["query"]),
        _fn("read_paper", f"Load a full paper. Returns its sections with sentence counts and {uc.entity_short} "
                          "mentions, and abbreviations defined in it. Use find_sentences/read_sentences to read text.",
            {"pmcid": {"type": "string"}}, ["pmcid"]),
        _fn("find_sentences", f"Sentences of a read paper that name the {uc.entity_short} (with_entity=true) and "
                              "contain any of the terms. Returns sentence IDs, section and text.",
            {"pmcid": {"type": "string"}, "terms": {"type": "array", "items": {"type": "string"}},
             "with_entity": {"type": "boolean", "default": True},
             "sections": {"type": "array", "items": {"type": "string", "enum": sections}}}, ["pmcid"]),
        _fn("read_sentences", "A range of sentences of a read paper (max 15), for context.",
            {"first_id": {"type": "string"}, "last_id": {"type": "string"}}, ["first_id", "last_id"]),
        _fn("lookup_uniprot", "UniProt candidates (reviewed) for a protein name as written.",
            {"name": {"type": "string"},
             "organism": {"type": "string", "enum": ["human", "mouse", "rat", "any"], "default": "human"}}, ["name"]),
        _fn("lookup_mondo", "MONDO disease candidates for a disease name as written.",
            {"name": {"type": "string"}}, ["name"]),
        _fn("record_finding", "Record one finding. Runs check 1; returns 'accepted' or errors to fix.",
            record, ["kind", "sentence_ids", "study_type"]),
        _fn("finish", f"End the run for this {uc.entity_short}.", {"note": {"type": "string"}}, ["note"]),
    ]


def _short(text: str, n: int = 500) -> str:
    return text if len(text) <= n else text[:n] + " ..."


class Run:
    """State of one agent run: what was read and looked up (for check 1), the trace and the records."""

    def __init__(self, entity: Entity, uc: UseCase, root: Path, mode: str, log: Callable[[str], None] | None = None):
        self.uc = uc
        self.entity = entity
        self.root = root
        self.mode = mode
        self.log = log or (lambda message: None)
        slug = re.sub(r"[^A-Za-z0-9]+", "-", entity.entity_id).strip("-")[:40]
        # Sortable by time. The mode keeps two routes apart that start in the same millisecond.
        self.run_id = f"{datetime.now():%Y%m%d-%H%M%S-%f}"[:-3] + f"-{mode}-{slug}"
        self.ctx = Context(matcher=NameMatcher.of(entity, uc), uc=self.uc)
        self.tool_names = {t["function"]["name"] for t in tools(self.uc)}
        self.trace: list[dict] = []
        self.llm: list[dict] = []        # usage per model step (tokens, cached or not)
        self.records: list[FindingRecord] = []
        self.finished = False
        self.status = "running"          # running | finished | stopped | failed
        self.note = ""
        self.started = time.time()
        self.searches = 0                # searches that worked
        self.search_error: Exception | None = None

    # --- tools (each returns a JSON-able dict) ---

    def get_entity(self) -> dict:
        e = self.entity  # known target/disease cells are deliberately NOT returned (blind evaluation)
        return {"entity_id": e.entity_id, "type": e.type, **e.attributes, "names": self.ctx.matcher.names[:25]}

    def search_papers(self, query: str, limit: int = 10) -> dict:
        try:
            hits = search_papers(query, min(int(limit), 20))
        except HTTPError as exc:
            self.search_error = exc
            raise
        self.searches += 1
        return {"hits": [h.model_dump() for h in hits]}

    def read_paper(self, pmcid: str) -> dict:
        paper = get_paper(pmcid)
        self.ctx.papers[paper.pmcid] = paper
        matcher = self.ctx.matcher.with_abbreviations(paper.abbreviations)
        out = outline(paper, matcher)
        out["abbreviations"] = dict(list(paper.abbreviations.items())[:40])
        return out

    def find_sentences(self, pmcid: str, terms: list[str] | None = None, with_entity: bool = True,
                       sections: list[str] | None = None) -> dict:
        paper = self.ctx.papers.get(str(pmcid).upper())
        if paper is None:
            return {"error": f"{pmcid} not read yet; call read_paper first."}
        include = self.ctx.matcher.with_abbreviations(paper.abbreviations).pattern if with_entity else None
        terms = [terms] if isinstance(terms, str) else terms
        also = re.compile("|".join(re.escape(t) for t in terms), re.I) if terms else None
        if include is None and also is None:
            return {"error": "Give terms, or set with_entity=true."}
        found = find_sentences(paper, include, also, sections, MAX_SENTENCES)
        return {"sentences": [{"id": s.id, "section": s.section, "text": _short(s.text)} for s in found],
                "note": f"showing max {MAX_SENTENCES}"}

    def read_sentences(self, first_id: str, last_id: str) -> dict:
        pmcid = str(first_id).split(":")[0].upper()
        paper = self.ctx.papers.get(pmcid)
        if paper is None:
            return {"error": f"{pmcid} not read yet; call read_paper first."}
        sents = sentence_range(paper, first_id, last_id)[:15]
        return {"sentences": [{"id": s.id, "section": s.section, "text": s.text} for s in sents]}

    def lookup_uniprot(self, name: str, organism: str = "human") -> dict:
        cands = lookup_uniprot(name, organism)
        for c in cands:
            self.ctx.proteins[c.uniprot] = c
        return {"candidates": [{"uniprot": c.uniprot, "gene": c.gene, "protein": c.protein,
                                "organism": c.organism, "names": c.names[:8]} for c in cands]}

    def lookup_mondo(self, name: str) -> dict:
        cands = lookup_mondo(name)
        for c in cands:
            self.ctx.diseases[c.mondo] = c
        return {"candidates": [{"mondo": c.mondo, "label": c.label, "synonyms": c.synonyms[:5]} for c in cands]}

    def record_finding(self, **kwargs) -> dict:
        try:
            f = Finding(**kwargs)
        except (ValueError, TypeError) as err:  # pydantic's ValidationError is a ValueError
            return {"status": "rejected", "errors": [f"Invalid finding: {err}"]}
        outcome = check_finding(f, self.ctx)
        if not outcome.ok:
            return {"status": "rejected", "errors": outcome.errors}
        prot = self.ctx.proteins.get(f.uniprot or "") if f.relation != NO_TARGET else None
        dis = self.ctx.diseases.get(f.mondo or "")
        rec = FindingRecord(
            id=f"{self.run_id}:{len(self.records)}", run_id=self.run_id, usecase=self.uc.name,
            entity_id=self.entity.entity_id, finding=f, pmcid=outcome.paper.pmcid, paper_title=outcome.paper.title,
            evidence=outcome.sentences, gene=prot.gene if prot else "", gene_id=prot.gene_id if prot else "",
            protein=prot.protein if prot else "", disease_label=dis.label if dis else "",
            disease_synonyms=dis.synonyms if dis else [], warnings=outcome.warnings,
        )
        self.ctx.recorded.add((f.kind, f.uniprot or f.mondo or f.relation, tuple(s.id for s in outcome.sentences)))
        self.records.append(rec)
        append_finding(self.root / "findings.jsonl", rec)
        # no run ID here: it holds a timestamp, and a different message would break replay from the LLM cache
        return {"status": "accepted", "finding": len(self.records) - 1, "warnings": outcome.warnings}

    def finish(self, note: str) -> dict:
        self.finished, self.note = True, note
        return {"status": "finished"}

    # --- dispatch + trace ---

    def call(self, name: str, args: dict) -> dict:
        t0 = time.time()
        fn = getattr(self, name, None) if name in self.tool_names else None
        try:
            result = fn(**args) if fn else {"error": f"Unknown tool {name}"}
        except (HTTPError, ValueError, TypeError, KeyError) as err:
            # Network trouble or bad arguments: the agent sees the error and can adapt. A bug is not caught.
            result = {"error": f"{type(err).__name__}: {_short(str(err), 300)}"}
        self.trace.append({"step": len(self.trace) + 1, "tool": name, "args": args,
                           "result": _short(json.dumps(result, ensure_ascii=False), 1500),
                           "seconds": round(time.time() - t0, 2)})
        self.save_trace()
        return result

    def save_trace(self) -> None:
        tokens = {k: sum(s["usage"].get(k, 0) for s in self.llm) for k in ("prompt_tokens", "completion_tokens")}
        atomic_write(self.root / "runs" / f"{self.run_id}.json", json.dumps({
            "run_id": self.run_id, "usecase": self.uc.name, "mode": self.mode, "entity_id": self.entity.entity_id,
            "status": self.status, "finished": self.finished, "note": self.note,
            "seconds": round(time.time() - self.started, 1), "tokens": tokens,
            "llm_steps": len(self.llm), "llm_cached": sum(s["cached"] for s in self.llm),
            "findings": [r.id for r in self.records], "steps": self.trace,
        }, indent=1, ensure_ascii=False))

    @contextmanager
    def recorded(self):
        """Every way out of a run leaves a trace with its final status."""
        try:
            yield
            if self.search_error is not None and not self.searches:
                # An outage must not look like "no evidence exists": a failed run is tried again.
                raise self.search_error
        except Exception as exc:
            self.status, self.note = "failed", f"{type(exc).__name__}: {_short(str(exc), 300)}"
            raise
        finally:
            self.save_trace()

    def add_usage(self, usage: dict, cached: bool) -> None:
        self.llm.append({"usage": usage, "cached": cached})


def judge_records(records: list[FindingRecord], uc: UseCase, findings: Path, log: Callable[[str], None]) -> int:
    """Check 2 for each record, stored in findings.jsonl. A failed call leaves the record unjudged."""
    judged = 0
    for record in records:
        try:
            model, judgement = model_for("judge"), judge(record, uc)
        except LLMError as exc:
            log(f"judge failed for {record.id}: {exc}")
            continue
        record.judgement = judgement
        record.judge_model = model
        update_finding(findings, record.id, judgement=judgement, judge_model=model)
        log(f"judge {record.id}: {judgement.verdict} ({judgement.reason})")
        judged += 1
    return judged
