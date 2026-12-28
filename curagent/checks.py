"""The two checks against hallucination. Both modes go through them; nothing here is specific to a use case.

Check 1 (code, runs inside the record_finding tool):
    input : Finding + what this run has actually read and looked up (Context)
    output: CheckOutcome(errors, warnings, cited sentences)
            errors -> the finding is refused and the errors go back to the agent to fix
Check 2 (LLM judge):
    input : FindingRecord (finding + only the cited sentences)
    output: Judgement(verdict, relation_ok, role_ok, reason)
"""

import re
from dataclasses import dataclass, field

from curagent.llm import chat_json
from curagent.names import NameMatcher, terms_regex
from curagent.schema import (NO_TARGET, DiseaseCandidate, Finding, FindingRecord, Judgement, Paper, ProteinCandidate,
                             Sentence)
from curagent.usecase import UseCase

MAX_SPAN = 3  # cited sentences per finding
_SENT_ID = re.compile(r"^(PMC\d+):s(\d+)$")


@dataclass
class Context:
    """Everything this run has seen. Check 1 only accepts evidence and IDs from here."""

    matcher: NameMatcher
    uc: UseCase
    papers: dict[str, Paper] = field(default_factory=dict)              # pmcid -> Paper (read_paper)
    proteins: dict[str, ProteinCandidate] = field(default_factory=dict)  # uniprot -> candidate (lookup_uniprot)
    diseases: dict[str, DiseaseCandidate] = field(default_factory=dict)  # mondo -> candidate (lookup_mondo)
    recorded: set = field(default_factory=set)                          # duplicate guard


def protein_names(cand: ProteinCandidate, uc: UseCase) -> list[str]:
    """Every name that stands for this entry: UniProt's own, plus what papers call this gene."""
    names = [n for n in cand.names if len(n) >= 2]
    return names + [n for n in uc.protein_aliases.get(cand.gene.upper(), ()) if n not in names]


def names_this_protein(text: str, cand: ProteinCandidate, uc: UseCase) -> bool:
    """Does `text` name this protein? Used by check 1 and when a route picks one of several candidates."""
    return bool(terms_regex(protein_names(cand, uc)).search(text))


@dataclass
class CheckOutcome:
    errors: list[str]
    warnings: list[str]
    paper: Paper | None = None
    sentences: list[Sentence] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.errors


def _resolve_span(f: Finding, ctx: Context, errors: list[str]) -> tuple[Paper | None, list[Sentence]]:
    """Rules 1+2: cited IDs exist in a paper read in this run; 1-3 consecutive sentences, one paragraph."""
    parsed = []
    for sid in f.sentence_ids:
        m = _SENT_ID.match(sid.strip())
        if not m:
            errors.append(f"'{sid}' is not a sentence ID (expected e.g. PMC1234567:s0042).")
            continue
        parsed.append((m.group(1), int(m.group(2)), sid.strip()))
    if errors:
        return None, []
    pmcids = {p for p, _, _ in parsed}
    if len(pmcids) != 1:
        errors.append("All cited sentences must come from the same paper.")
        return None, []
    pmcid = pmcids.pop()
    paper = ctx.papers.get(pmcid)
    if paper is None:
        errors.append(f"{pmcid} was not read in this run. Call read_paper first.")
        return None, []
    by_id = {s.id: s for s in paper.sentences}
    missing = [sid for _, _, sid in parsed if sid not in by_id]
    if missing:
        errors.append(f"Sentence IDs not in {pmcid}: {', '.join(missing)}.")
        return paper, []
    nums = sorted({n for _, n, _ in parsed})
    if len(nums) > MAX_SPAN:
        errors.append(f"Cite at most {MAX_SPAN} sentences; cite the ones that state the fact.")
    if nums != list(range(nums[0], nums[0] + len(nums))):
        errors.append("Cited sentences must be consecutive.")
    sentences = [by_id[f"{pmcid}:s{n:04d}"] for n in nums]
    if len({s.paragraph for s in sentences}) > 1:
        errors.append("Cited sentences must be in the same paragraph.")
    return paper, sentences


def check_finding(f: Finding, ctx: Context) -> CheckOutcome:
    errors: list[str] = []
    warnings: list[str] = []
    uc = ctx.uc
    who = uc.entity_short

    # required fields per kind
    if f.kind == "target":
        if not f.relation:
            errors.append("relation is required for a target finding.")
        elif f.relation not in uc.relations:
            errors.append(f"relation must be one of: {', '.join(uc.relations)}.")
        elif f.relation != NO_TARGET:
            if not (f.uniprot and f.target_name and f.protein_role):
                errors.append("target_name, uniprot and protein_role are required.")
            elif f.uniprot not in ctx.proteins:
                errors.append(f"{f.uniprot} was not returned by lookup_uniprot in this run. "
                              "Call lookup_uniprot and choose one of its candidates.")
    else:
        if not (f.disease_name and f.mondo and f.disease_role):
            errors.append("disease_name, mondo and disease_role are required for a disease finding.")
        elif f.mondo not in ctx.diseases:
            errors.append(f"{f.mondo} was not returned by lookup_mondo in this run. "
                          "Call lookup_mondo and choose one of its candidates.")

    paper, span = _resolve_span(f, ctx, errors)
    if errors or not span:
        return CheckOutcome(errors, warnings, paper, span)
    text = " ".join(s.text for s in span)

    # rule 3: the span names the entity
    matcher = ctx.matcher.with_abbreviations(paper.abbreviations)
    if not matcher.mentions(text):
        if matcher.mentions(paper.title) and re.search(uc.generic_reference, text, re.I):
            warnings.append(f"The {who} is named only in the paper title; the span refers to it generically.")
        else:
            errors.append(f"The cited sentences do not name the {who} ({', '.join(matcher.names[:4])} ...). "
                          "Cite a span that names it, or extend the span to the sentence that does.")

    # rule 4: the span names the target, as UniProt or the papers know it, outside the entity's own name
    # ("68Ga-PSMA-HBED-CC PET was performed" names the tracer, not its target PSMA)
    if f.kind == "target" and f.relation != NO_TARGET and f.uniprot in ctx.proteins:
        cand = ctx.proteins[f.uniprot]
        names = protein_names(cand, uc)
        names += [sf for sf, lf in paper.abbreviations.items() if terms_regex(names).fullmatch(lf.strip())]
        if not terms_regex(names).search(matcher.pattern.sub(" ", text)):
            errors.append(f"The cited sentences do not name {cand.gene or f.uniprot} by any of its names "
                          f"({', '.join(names[:6])}) outside the {who}'s own name. Wrong protein, or wrong "
                          "sentences?")
        if f.target_name and not terms_regex(names).search(f.target_name):
            warnings.append(f"target_name '{f.target_name}' is not a known name of {cand.gene or f.uniprot}.")

    # rule 6: disease named in the same span as the entity
    if f.kind == "disease" and f.mondo in ctx.diseases:
        if not terms_regex([f.disease_name]).search(text):
            errors.append(f"'{f.disease_name}' does not occur in the cited sentences.")
        d = ctx.diseases[f.mondo]
        if not terms_regex([d.label] + d.synonyms).search(text):
            warnings.append(f"Neither the MONDO label '{d.label}' nor a synonym occurs in the span; check the mapping.")
        if f.disease_role == "study_population" and f.study_type == "in_vitro":
            warnings.append("Study population from an in-vitro study (cell lines?).")

    if f.study_type == "review":
        warnings.append("Evidence from a review article, not a primary study.")

    key = (f.kind, f.uniprot or f.mondo or f.relation, tuple(s.id for s in span))
    if key in ctx.recorded:
        errors.append("This finding with these sentences is already recorded.")
    return CheckOutcome(errors, warnings, paper, span)


# --- Check 2: judge ---------------------------------------------------------

JUDGE_SYSTEM = """You check one curation finding about a {entity} against the text it cites.
Judge ONLY from the cited text. Ignore background knowledge, even if the finding is true in general.

For a TARGET finding:
- Does the text say that THIS {entity} has this relation to THIS protein?
- relation_ok: is the relation type right? The relations:
{relations}
- role_ok: is the claimed role right? target_of_entity is false for the target of another {entity}, a biomarker
  measured in patients, or a protein that is only background.
- A finding without a protein target is supported when the text names a mechanism that needs no protein.
For a DISEASE finding:
- Does the text connect the {entity} with THIS disease in the claimed role? study_population means that
  patients or models with this disease were studied with it.
- role_ok: is the claimed role right? A comparison group claimed as "comparison" is right; claimed as
  "study_population" it is not.
  relation_ok: always true for disease findings.
{notes}
verdict:
- "supported": every part of the finding is stated in the text, with the same strength.
- "partial": the core is there, but the finding overstates it (in vitro -> patients, one study -> general),
  or the relation or role is doubtful.
- "unsupported": the text does not say this, contradicts it, or is about another {entity}/protein/disease.
Output JSON only:
{{"verdict": "supported|partial|unsupported", "relation_ok": true, "role_ok": true, "reason": "one short sentence"}}"""


def judge_system(uc: UseCase) -> str:
    notes = f"\nDomain notes:\n{uc.judge_notes}\n" if uc.judge_notes else ""
    return JUDGE_SYSTEM.format(entity=uc.entity, relations=uc.relation_lines(), notes=notes)


def finding_lines(entity_id: str, f: Finding, gene: str = "", protein: str = "", disease_label: str = "") -> list[str]:
    """The finding in words, for the judge."""
    if f.kind == "target":
        if f.relation == NO_TARGET:
            lines = [f"{entity_id} has no protein target (the signal is not mediated by a protein)."]
        else:
            lines = [f"{entity_id} {(f.relation or '').replace('_', ' ')} {f.target_name} "
                     f"(UniProt {f.uniprot}: {gene}, {protein}).",
                     f"Claimed role of the protein: {f.protein_role}."]
    else:
        lines = [f"{entity_id} was studied in {f.disease_name} (MONDO {f.mondo}: {disease_label}).",
                 f"Claimed role of the disease: {f.disease_role}."]
    lines.append(f"Study type: {f.study_type}; species: {f.species or 'not given'}.")
    return lines


def judge_text(entity_id: str, lines: list[str], source: str, sentences: list[Sentence]) -> str:
    """Judge prompt: the finding and only the cited text (shared by the agent's findings and the L0 baseline)."""
    out = [f"ENTITY: {entity_id}", "", "FINDING:", *lines, "", f"CITED TEXT ({source}):"]
    out += [f"[{s.id}] ({s.section}) {s.text}" for s in sentences]
    return "\n".join(out)


def judge_prompt(rec: FindingRecord) -> str:
    lines = finding_lines(rec.entity_id, rec.finding, rec.gene, rec.protein, rec.disease_label)
    return judge_text(rec.entity_id, lines, f"paper {rec.pmcid}: {rec.paper_title}", rec.evidence)


def judge(rec: FindingRecord, uc: UseCase) -> Judgement:
    return chat_json(judge_prompt(rec), judge_system(uc), Judgement, role="judge", session=rec.run_id)
