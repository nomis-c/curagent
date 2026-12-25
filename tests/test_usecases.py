"""The core is general: a use case is one module and one table."""

import pytest

from curagent import usecases
from curagent.entities import load_entities
from curagent.names import NameMatcher
from curagent.usecases import drugs


def test_registry(monkeypatch):
    assert set(usecases.USECASES) == {"tracers", "drugs"}
    assert usecases.get("drugs") is drugs.USECASE
    monkeypatch.delenv("CURAGENT_USECASE", raising=False)
    monkeypatch.delenv("AICER_USECASE", raising=False)
    assert usecases.get().name == "tracers"
    with pytest.raises(ValueError, match="unknown use case"):
        usecases.get("planets")


def test_the_drug_table_ships_with_the_package():
    entities = load_entities(drugs.USECASE.table())
    assert len(entities) == 14
    assert entities["Gefitinib"].known_uniprot == ["P00533"]
    assert "Iressa" in NameMatcher.of(entities["Gefitinib"], drugs.USECASE).names
