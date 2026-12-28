"""Registered use cases. A new one is a module that builds a UseCase, added to USECASES."""

from curagent.files import usecase_name
from curagent.usecase import UseCase
from curagent.usecases import drugs, tracers

USECASES: dict[str, UseCase] = {uc.name: uc for uc in (tracers.USECASE, drugs.USECASE)}


def get(name: str | None = None) -> UseCase:
    name = name or usecase_name()
    if name not in USECASES:
        raise ValueError(f"unknown use case: {name} (known: {', '.join(USECASES)})")
    return USECASES[name]
