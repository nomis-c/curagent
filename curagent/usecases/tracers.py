"""Use case 1 (the test case): radiotracer -> protein target + mechanism -> disease.

Table: radiopharm_tracers.csv of the Tracer-Indication-Knowledge-Base pipeline (one row per tracer x indication).
"""

import re

from curagent.config import config
from curagent.usecase import UseCase

# "[68Ga]Ga-PSMA-11" -> nuclide "[68Ga]" + optional element / AlF prefix + core "PSMA-11"
_NUCLIDE = re.compile(r"^\[(\d+m?)([A-Z][a-z]?)\]\s*-?\s*")
_DASH = r"[\s\-\u2010-\u2015]+"


def core_name(tracer_id: str) -> str | None:
    """The name without the nuclide, as papers often write it.

    The element is only removed when a separator follows ("[68Ga]Ga-PSMA-11", "[18F]AlF-FAPI-74") or when a
    two-letter element is glued to an upper-case name ("[99mTc]TcMDP"). A one-letter element stays:
    "[11C]Choline" is "Choline" (not "holine"), "[18F]FDOPA" is "FDOPA" (not "DOPA").
    """
    m = _NUCLIDE.match(tracer_id)
    if not m:
        return None
    core, element = tracer_id[m.end():], m.group(2)
    stripped = re.sub(rf"^(?:{element}|AlF|Al18F){_DASH}(?=\S)", "", core)
    if stripped == core and len(element) == 2:
        stripped = re.sub(rf"^{element}(?=[A-Z0-9])", "", core)
    return stripped.strip() or None


_CHELATED_ANTIBODY = re.compile(r"^(?:DFO\*?|Df|DOTA|NOTA|DTPA|CHX-A''-DTPA)-(?P<name>[A-Za-z][A-Za-z0-9-]*mab)$", re.I)


def extra_names(tracer_id: str) -> list[str]:
    """Labelled antibodies are mostly written as nuclide + antibody, without the chelator:
    "[89Zr]Zr-DFO-Atezolizumab" -> "89Zr-Atezolizumab" (matches "89Zr-atezolizumab", "[89Zr]atezolizumab").
    The bare antibody name is never a variant: "atezolizumab" alone is the therapeutic drug."""
    m = _NUCLIDE.match(tracer_id)
    core = core_name(tracer_id)
    if not (m and core):
        return []
    ab = _CHELATED_ANTIBODY.match(core)
    return [f"{m.group(1)}{m.group(2)}-{ab.group('name')}"] if ab else []


# What papers call the protein, where UniProt has only the gene or the precursor. Each name belongs to one
# gene: "\u03b1-synuclein" is SNCA, never SNCB, so a lookup that returns the wrong entry is still rejected.
# A name for a whole family ("hexokinase", "glucose transporter") is deliberately absent: it does not say
# which member the cell uses, and the table stores one ID.
PROTEIN_ALIASES = {
    "MAPT": ("tau",),
    "APP": ("A\u03b2", "amyloid", "amyloid-\u03b2", "\u03b2-amyloid", "amyloid plaque", "amyloid plaques"),
    "SNCA": ("\u03b1-synuclein", "\u03b1-syn"),
    "CD8A": ("CD8",),
    "CD8B": ("CD8",),
    "CD3D": ("CD3",),
    "CD3E": ("CD3",),
    "CD3G": ("CD3",),
    "GRIA1": ("AMPAR", "AMPA receptor"),
    "GRIA2": ("AMPAR", "AMPA receptor"),
    "GRIA3": ("AMPAR", "AMPA receptor"),
    "GRIA4": ("AMPAR", "AMPA receptor"),
    "ATP1A1": ("Na+/K+-ATPase", "Na+/K+ ATPase", "Na/K-ATPase", "sodium-potassium ATPase"),
    "TFRC": ("transferrin receptor",),
    "ASGR1": ("asialoglycoprotein receptor",),
    "ABCB1": ("P-gp", "P-glycoprotein"),
    "FOLH1": ("PSMA",),
}

AGENT_NOTES = """Search with the name without the nuclide too (e.g. "PSMA-11" for [68Ga]Ga-PSMA-11).
Binding and uptake evidence sits mostly in results and methods; introductions and discussions name many
other proteins and diseases.
Typical traps:
- PSA (KLK3) in prostate cancer papers is a biomarker measured in patients, not a tracer target.
- In comparison papers (e.g. [18F]FDG vs. [68Ga]Ga-DOTA-TATE) a protein can belong to the other tracer.
- Ki-67, HER2 or other markers reported as patient covariates are biomarkers.
- "Bone metastases of prostate cancer": the disease is prostate cancer.
- Diseases named only in the introduction or discussion are background."""

JUDGE_NOTES = """PSA (KLK3) measured in patients is a biomarker, never the target of the tracer.
A protein that the sentences attribute to another tracer is role_ok=false."""

USECASE = UseCase(
    name="tracers",
    entity="radiotracer",
    entity_short="tracer",
    table=lambda: config.input_dir / "radiopharm_tracers.csv",
    # No example names a tracer or its target: the prompt would give away the answer key.
    relations={
        "binds": "ligand or antibody binds a receptor, antigen, enzyme or protein aggregate",
        "transported_by": "the cell takes the tracer up through a transporter protein",
        "trapped_by": "the tracer stays in the cell after an enzyme step such as phosphorylation",
        "no_protein_target": "the signal is not mediated by a protein (adsorption to a mineral, particle size, "
                             "blood flow, filtration)",
    },
    agent_notes=AGENT_NOTES,
    judge_notes=JUDGE_NOTES,
    target_terms=("bind", "affinit", "target", "receptor", "uptake", "transport", "Kd", "IC50", "antigen",
                  "express", "inhibit"),
    disease_terms=("patients", "cancer", "tumor", "tumour", "disease", "diagnos", "staging"),
    target_search=("affinity", "binding", "uptake", "target"),
    disease_search=("patients", "diagnosis", "staging"),
    generic_reference=r"\b(radio)?(tracer|ligand|radioligand|radiotracer|probe|imaging agent|compound|"
                      r"radiopharmaceutical)s?\b",
    core_name=core_name,
    extra_names=extra_names,
    protein_aliases=PROTEIN_ALIASES,
)
