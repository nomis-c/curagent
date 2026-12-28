"""Shared data shapes. Change them only together with the rest of the team."""

from datetime import datetime, timezone
from typing import Literal, Optional

from pydantic import BaseModel, Field

NO_TARGET = "no_protein_target"

Section = Literal[
    "title",
    "abstract",
    "intro",
    "methods",
    "results",
    "discussion",
    "conclusion",
    "other",
]


class Entity(BaseModel):
    """One table row. Rows with the same ID are merged before the agent sees them."""

    entity_id: str
    type: str = ""
    synonyms: list[str] = Field(default_factory=list)
    attributes: dict[str, str] = Field(default_factory=dict)
    known_uniprot: list[str] = Field(default_factory=list)  # answer key: never shown to the agent
    known_diseases: list[str] = Field(default_factory=list)  # answer key: never shown to the agent


class PaperHit(BaseModel):
    pmcid: str
    pmid: Optional[str] = None
    title: str
    year: Optional[int] = None
    pub_type: str = ""


class Sentence(BaseModel):
    id: str
    section: Section
    paragraph: int
    text: str


class Paper(BaseModel):
    pmcid: str
    pmid: Optional[str] = None
    title: str
    year: Optional[int] = None
    source: str
    abbreviations: dict[str, str] = Field(default_factory=dict)
    sentences: list[Sentence] = Field(default_factory=list)


class QueryPaper(BaseModel):
    """One paper as stored under `data/queries/<slug>/{pmcid}.json`.

    `abstract` and `full_text` are the sentences joined at write time.
    `data/papers/{pmcid}.json` stores `Paper` and does not repeat them.
    """

    pmcid: str
    pmid: Optional[str] = None
    title: str = ""
    year: Optional[int] = None
    pub_type: str = ""
    source: str = ""
    abstract: str = ""
    full_text: str = ""
    abbreviations: dict[str, str] = Field(default_factory=dict)
    sentences: list[Sentence] = Field(default_factory=list)


class ProteinCandidate(BaseModel):
    uniprot: str
    gene: str = ""
    gene_id: str = ""
    protein: str = ""
    names: list[str] = []
    organism: str = ""


class DiseaseCandidate(BaseModel):
    mondo: str
    label: str
    synonyms: list[str] = []


class Finding(BaseModel):
    """What the agent submits through record_finding."""

    kind: Literal["target", "disease"]
    relation: Optional[str] = None
    target_name: Optional[str] = None
    uniprot: Optional[str] = None
    protein_role: Optional[
        Literal["target_of_entity", "target_of_other", "biomarker", "background"]
    ] = None
    disease_name: Optional[str] = None
    mondo: Optional[str] = None
    disease_role: Optional[Literal["study_population", "comparison", "background"]] = None
    sentence_ids: list[str] = Field(min_length=1)
    study_type: Literal["in_vitro", "animal", "human", "review"]
    species: Optional[str] = None
    note: str = ""


class Judgement(BaseModel):
    verdict: Literal["supported", "partial", "unsupported"]
    relation_ok: bool
    role_ok: bool
    reason: str


class FindingRecord(BaseModel):
    """One line of findings.jsonl."""

    id: str
    run_id: str
    usecase: str = ""
    entity_id: str
    finding: Finding
    pmcid: str
    paper_title: str
    evidence: list[Sentence]
    gene: str = ""
    gene_id: str = ""
    protein: str = ""
    disease_label: str = ""
    disease_synonyms: list[str] = []
    warnings: list[str] = []
    judgement: Optional[Judgement] = None
    judge_model: str = ""  # who gave the judgement, empty in older records
    review: Literal["pending", "accepted", "rejected"] = "pending"
    reviewed_at: Optional[str] = None
    review_seconds: Optional[float] = None
    created: str = Field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat(timespec="seconds")
    )

    @property
    def fills_cell(self) -> bool:
        """Roles other than these only document traps the agent avoided."""

        finding = self.finding
        if finding.kind == "target":
            return finding.protein_role == "target_of_entity" or finding.relation == NO_TARGET
        return finding.disease_role == "study_population"


class L0Citation(BaseModel):
    pmid: str
    exists: bool
    title: str = ""
    mentions_entity: bool = False
    mentions_object: bool = False


class L0Claim(BaseModel):
    kind: Literal["target", "disease"]
    name: str
    relation: Optional[str] = None
    claim: str
    uniprot: str = ""
    gene: str = ""
    mondo: str = ""
    disease_label: str = ""
    disease_synonyms: list[str] = []
    citations: list[L0Citation]
    verdict: Literal["supported", "partial", "unsupported", "invalid_id", "no_citation"]
    reason: str = ""


class L0Result(BaseModel):
    entity_id: str
    usecase: str
    model: str
    claims: list[L0Claim]
    created: str
