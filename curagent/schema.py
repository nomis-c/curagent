"""Data shapes for literature search and stored papers."""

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
