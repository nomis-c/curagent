"""Check 1 on a hand-made paper with the typical traps. Offline: no network, no LLM."""

import re

import pytest

from curagent.checks import Context, check_finding, judge_prompt, judge_system
from curagent.names import NameMatcher
from curagent.schema import DiseaseCandidate, Entity, Finding, FindingRecord, Paper, ProteinCandidate, Sentence
from curagent.usecases import USECASES, drugs, tracers

UC = tracers.USECASE

PSMA11 = Entity(entity_id="[68Ga]Ga-PSMA-11", type="peptide", synonyms=["Gozetotide", "68Ga-PSMA-HBED-CC"])

FOLH1 = ProteinCandidate(uniprot="Q04609", gene="FOLH1", gene_id="2346", protein="Glutamate carboxypeptidase 2",
                         names=["FOLH1", "FOLH", "PSM", "PSMA", "Glutamate carboxypeptidase 2",
                                "Prostate-specific membrane antigen"])
KLK3 = ProteinCandidate(uniprot="P07288", gene="KLK3", protein="Prostate-specific antigen",
                        names=["KLK3", "APS", "Prostate-specific antigen", "PSA"])
SSTR2 = ProteinCandidate(uniprot="P30874", gene="SSTR2", protein="Somatostatin receptor type 2",
                         names=["SSTR2", "Somatostatin receptor type 2", "SS2R"])
PCA = DiseaseCandidate(mondo="MONDO:0008315", label="prostate cancer", synonyms=["prostate carcinoma"])

PARAGRAPHS = [
    ("title", "Diagnostic performance of [68Ga]Ga-PSMA-11 PET in recurrent prostate cancer"),
    ("intro", "Prostate-specific membrane antigen (PSMA) is overexpressed in prostate cancer. "
              "Somatostatin receptor imaging with [68Ga]Ga-DOTA-TATE targets SSTR2 in neuroendocrine tumours."),
    ("results", "[68Ga]Ga-PSMA-11 bound to PSMA with high affinity (Kd 12 nM) in LNCaP cells. "
                "Binding was blocked by excess 2-PMPA."),
    ("results", "Patients with PSA above 0.2 ng/mL underwent 68Ga-PSMA-11 PET/CT. "
                "Median PSA was 1.2 ng/mL."),
    ("methods", "We used the radiotracer gozetotide (GZT) in all scans. GZT showed PSMA-specific uptake."),
    ("discussion", "In patients with prostate cancer, the tracer detected recurrence in 75% of cases."),
]


def _sentences(pmcid, paragraphs):
    out = []
    for number, (section, text) in enumerate(paragraphs):
        for part in re.split(r"(?<=\.) (?=[A-Z])", text):
            out.append(Sentence(id=f"{pmcid}:s{len(out):04d}", section=section, paragraph=number, text=part))
    return out


@pytest.fixture
def paper():
    return Paper(pmcid="PMC0000001", title=PARAGRAPHS[0][1], source="test",
                 abbreviations={"PSMA": "Prostate-specific membrane antigen", "GZT": "gozetotide"},
                 sentences=_sentences("PMC0000001", PARAGRAPHS))


@pytest.fixture
def ctx(paper):
    c = Context(matcher=NameMatcher.of(PSMA11, UC), uc=UC)
    c.papers[paper.pmcid] = paper
    c.proteins.update({p.uniprot: p for p in (FOLH1, KLK3, SSTR2)})
    c.diseases[PCA.mondo] = PCA
    return c


def sid(paper, startswith):
    return next(s.id for s in paper.sentences if s.text.startswith(startswith))


def target(ids, uniprot="Q04609", name="PSMA", role="target_of_entity", relation="binds"):
    return Finding(kind="target", relation=relation, target_name=name, uniprot=uniprot, protein_role=role,
                   sentence_ids=ids, study_type="in_vitro", species="human")


def test_true_binding_passes(ctx, paper):
    out = check_finding(target([sid(paper, "[68Ga]Ga-PSMA-11 bound")]), ctx)
    assert out.ok, out.errors


def test_invented_uniprot_is_rejected(ctx, paper):
    out = check_finding(target([sid(paper, "[68Ga]Ga-PSMA-11 bound")], uniprot="Q99999"), ctx)
    assert any("not returned by lookup_uniprot" in e for e in out.errors)


def test_unknown_sentence_id_is_rejected(ctx, paper):
    out = check_finding(target(["PMC0000001:s0999"]), ctx)
    assert any("not in PMC0000001" in e for e in out.errors)


def test_paper_not_read_is_rejected(ctx):
    out = check_finding(target(["PMC7777777:s0001"]), ctx)
    assert any("not read in this run" in e for e in out.errors)


def test_non_consecutive_span_is_rejected(ctx, paper):
    out = check_finding(target([sid(paper, "Diagnostic"), sid(paper, "[68Ga]Ga-PSMA-11 bound")]), ctx)
    assert any("consecutive" in e for e in out.errors)


def test_other_tracers_target_is_rejected(ctx, paper):
    # SSTR2 sentence names DOTA-TATE, not our tracer -> rule 3 fails
    out = check_finding(target([sid(paper, "Somatostatin receptor imaging")], uniprot="P30874", name="SSTR2"), ctx)
    assert any("do not name the tracer" in e for e in out.errors)


def test_wrong_protein_for_sentence_is_rejected(ctx, paper):
    # sentence names the tracer and PSMA, but the agent picked SSTR2
    out = check_finding(target([sid(paper, "[68Ga]Ga-PSMA-11 bound")], uniprot="P30874", name="SSTR2"), ctx)
    assert any("do not name SSTR2" in e for e in out.errors)


def test_psa_trap_passes_check1_but_cannot_fill_a_cell(ctx, paper):
    # tracer and PSA in one sentence: check 1 cannot tell the role, the role field and the judge must
    f = target([sid(paper, "Patients with PSA")], uniprot="P07288", name="PSA", role="biomarker")
    out = check_finding(f, ctx)
    assert out.ok
    rec = FindingRecord(id="r:0", run_id="r", entity_id=PSMA11.entity_id, finding=f, pmcid=paper.pmcid,
                        paper_title=paper.title, evidence=out.sentences, gene="KLK3")
    assert not rec.fills_cell


def test_tracer_named_by_paper_abbreviation_passes(ctx, paper):
    out = check_finding(target([sid(paper, "GZT showed")]), ctx)
    assert out.ok, out.errors


def test_generic_reference_passes_with_warning(ctx, paper):
    f = Finding(kind="disease", disease_name="prostate cancer", mondo="MONDO:0008315",
                disease_role="study_population", sentence_ids=[sid(paper, "In patients with prostate cancer")],
                study_type="human")
    out = check_finding(f, ctx)
    assert out.ok, out.errors
    assert any("only in the paper title" in w for w in out.warnings)


def test_disease_not_in_span_is_rejected(ctx, paper):
    f = Finding(kind="disease", disease_name="prostate cancer", mondo="MONDO:0008315",
                disease_role="study_population", sentence_ids=[sid(paper, "[68Ga]Ga-PSMA-11 bound")],
                study_type="human")
    out = check_finding(f, ctx)
    assert any("does not occur" in e for e in out.errors)


def test_judge_prompt_contains_only_cited_sentences(ctx, paper):
    f = target([sid(paper, "[68Ga]Ga-PSMA-11 bound")])
    out = check_finding(f, ctx)
    rec = FindingRecord(id="r:0", run_id="r", entity_id=PSMA11.entity_id, finding=f, pmcid=paper.pmcid,
                        paper_title=paper.title, evidence=out.sentences, gene="FOLH1", protein="GCP2")
    prompt = judge_prompt(rec)
    assert "Kd 12 nM" in prompt and "Median PSA" not in prompt


def test_target_named_only_inside_the_tracer_name_is_rejected():
    tracer = Entity(entity_id="[68Ga]Ga-PSMA-HBED-CC")
    paper = Paper(pmcid="PMC0000003", title="t", source="test", sentences=_sentences(
        "PMC0000003", [("results", "68Ga-PSMA-HBED-CC PET/CT was performed in 50 patients."),
                       ("results", "68Ga-PSMA-HBED-CC bound to PSMA-expressing LNCaP cells.")]))
    c = Context(matcher=NameMatcher.of(tracer, UC), uc=UC)
    c.papers[paper.pmcid] = paper
    c.proteins[FOLH1.uniprot] = FOLH1
    out = check_finding(target(["PMC0000003:s0000"]), c)
    assert any("outside the tracer's own name" in e for e in out.errors)
    assert check_finding(target(["PMC0000003:s0001"]), c).ok


def test_no_protein_target_needs_the_tracer_but_no_protein(ctx, paper):
    f = Finding(kind="target", relation="no_protein_target", sentence_ids=[sid(paper, "Patients with PSA")],
                study_type="human")
    assert check_finding(f, ctx).ok
    other = f.model_copy(update={"sentence_ids": [sid(paper, "Binding was blocked")]})
    assert any("do not name the tracer" in e for e in check_finding(other, ctx).errors)


def test_the_judge_only_knows_the_relations_of_the_use_case():
    assert "inhibits" in judge_system(drugs.USECASE) and "transported_by" not in judge_system(drugs.USECASE)


def test_a_drug_finding_uses_the_drug_relations():
    egfr = ProteinCandidate(uniprot="P00533", gene="EGFR", names=["EGFR", "Epidermal growth factor receptor"])
    paper = Paper(pmcid="PMC0000002", title="Gefitinib", source="test", sentences=_sentences("PMC0000002", [
        ("results", "Gefitinib inhibited EGFR autophosphorylation with an IC50 of 33 nM."),
        ("results", "Phosphorylated ERK was reduced after treatment.")]))
    c = Context(matcher=NameMatcher(["Gefitinib"]), uc=drugs.USECASE)
    c.papers[paper.pmcid] = paper
    c.proteins[egfr.uniprot] = egfr
    ok = Finding(kind="target", relation="inhibits", target_name="EGFR", uniprot="P00533",
                 protein_role="target_of_entity", sentence_ids=["PMC0000002:s0000"], study_type="in_vitro")
    assert check_finding(ok, c).ok
    wrong = ok.model_copy(update={"relation": "transported_by"})
    assert any("relation must be one of" in e for e in check_finding(wrong, c).errors)
    unnamed = ok.model_copy(update={"sentence_ids": ["PMC0000002:s0001"]})
    assert any("do not name the drug" in e for e in check_finding(unnamed, c).errors)
