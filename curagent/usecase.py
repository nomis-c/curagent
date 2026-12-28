"""What a use case configures. The agent, the fixed pipeline, the checks and the judge read only this.

A new use case is one module in `curagent/usecases/`. The core covers tables of the form
entity -> protein target (UniProt) -> disease (MONDO). Another ID type needs a new lookup
and a new `Finding` field.
"""

from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path


@dataclass(frozen=True)
class UseCase:
    name: str  # also the data folder: data/tracers/
    entity: str  # what one row is, in prompts: "radiotracer"
    entity_short: str  # in error messages: "tracer"
    table: Callable[[], Path]  # default input table
    relations: dict[str, str]  # allowed relation -> definition with examples
    agent_notes: str  # where evidence is found, typical traps
    judge_notes: str = ""
    target_terms: tuple[str, ...] = ("bind", "affinity", "target", "receptor", "inhibit")  # sentence filters
    disease_terms: tuple[str, ...] = ("patients", "cancer", "disease", "diagnosis")
    target_search: tuple[str, ...] = ("binding", "affinity", "target")  # words of the fixed Europe PMC query
    disease_search: tuple[str, ...] = ("patients", "diagnosis")
    generic_reference: str = r"\b(compound|drug|agent)s?\b"  # how a paper refers to it without its name
    # Names papers use for a protein that UniProt does not list, per gene symbol: {"MAPT": ("tau",)}.
    # Check 1 accepts them for THIS gene only, so a wrong ID stays rejected.
    protein_aliases: dict[str, tuple[str, ...]] = field(default_factory=dict)
    core_name: Callable[[str], str | None] = lambda name: None  # "[68Ga]Ga-PSMA-11" -> "PSMA-11"
    extra_names: Callable[[str], list[str]] = lambda name: []  # more spellings: "89Zr-atezolizumab"

    def relation_lines(self) -> str:
        return "\n".join(f"- {name}: {text}" for name, text in self.relations.items())
