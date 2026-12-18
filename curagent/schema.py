"""Data shapes for a loaded table row and for stored papers."""

from typing import Literal, Optional

from pydantic import BaseModel, Field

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
    entity_id: str
    type: str = ""
    synonyms: list[str] = Field(default_factory=list)
    attributes: dict[str, str] = Field(default_factory=dict)
    known_uniprot: list[str] = Field(default_factory=list)
    known_diseases: list[str] = Field(default_factory=list)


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
