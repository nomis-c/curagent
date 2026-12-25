"""Use case 2 (shows the core is general): drug -> protein target -> disease.

Only this file and drugs.csv are new: same tools, same checks, same review screen, same evaluation.
The table is a small hand-made answer key of well-known drugs (UniProt accessions checked against UniProt).
"""

from pathlib import Path

from curagent.usecase import UseCase

AGENT_NOTES = """Look for mechanism-of-action sentences ("X is a selective inhibitor of", "X targets", "X binds").
Typical traps:
- Off-target kinases in a selectivity panel are background unless the paper calls them targets.
- Downstream signalling proteins (e.g. phosphorylated ERK or AKT measured after treatment) are background.
- Resistance mutations and the proteins of combination partners belong to other drugs.
- Diseases: the indication studied in patients, not diseases named as background."""

USECASE = UseCase(
    name="drugs",
    entity="drug",
    entity_short="drug",
    table=lambda: Path(__file__).with_name("drugs.csv"),
    relations={
        "inhibits": "blocks the activity of an enzyme, kinase or receptor",
        "binds": "agonist, antagonist or antibody binds a receptor or antigen",
        "no_protein_target": "the effect is not mediated by a protein target",
    },
    agent_notes=AGENT_NOTES,
    judge_notes="A protein only measured as a downstream readout is role_ok=false.",
    target_terms=("inhibit", "target", "bind", "affinity", "IC50", "Kd", "selective", "antagonist", "agonist"),
    disease_terms=("patients", "cancer", "disease", "treatment of", "trial"),
    target_search=("inhibitor", "target", "binding", "mechanism"),
    disease_search=("patients", "trial"),
    generic_reference=r"\b(drug|compound|inhibitor|antibody|agent)s?\b",
)
