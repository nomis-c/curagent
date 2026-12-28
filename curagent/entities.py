"""Load a tracer table and list the names used to search for each tracer."""

import csv
import re
from pathlib import Path

from curagent.schema import Entity

COLUMNS = {
    "synonyms": "Synonyms",
    "type": "Type",
    "targets": "Target protein_ID",
    "diseases": "Disease name",
    "attributes": {"modality": "Modality", "radionuclide": "Radionuclide_ID"},
}
# First nonempty cell wins, same order as the eval-set loader.
_ID_COLUMNS = ("Tracer_ID", "Drug_ID", "entity_id", "tracer_id")

_REGISTRY = re.compile(
    r"(?:CHEBI:\d+|CHEMBL\d+|UNII-[A-Z0-9]+|SCHEMBL\d+|DTXSID\d+|DTXCID\d+"
    r"|RefChem:\d+|DB\d+|NSC-?\d+|\d{2,7}-\d{2}-\d)",
    re.IGNORECASE,
)


def row_id(row: dict, fieldnames: list[str]) -> str:
    """The entity a row belongs to. Empty if the row has no ID."""
    for name in _ID_COLUMNS:
        if name not in fieldnames:
            continue
        value = (row.get(name) or "").strip()
        if value:
            return value
    return ""


def load_entities(table: str | Path) -> dict[str, Entity]:
    """Read a tracer or drug CSV. Rows with the same ID become one entity."""
    grouped: dict[str, dict] = {}
    with Path(table).open(newline="", encoding="utf-8") as handle:
        reader = csv.DictReader(handle)
        fieldnames = list(reader.fieldnames or [])
        for row in reader:
            entity_id = row_id(row, fieldnames)
            if not entity_id:
                continue
            item = grouped.get(entity_id)
            if item is None:
                item = {
                    "type": "",
                    "synonyms": [],
                    "attributes": {},
                    "known_uniprot": [],
                    "known_diseases": [],
                }
                grouped[entity_id] = item
            if not item["type"]:
                item["type"] = (row.get(COLUMNS["type"]) or "").strip()
            for key, column in COLUMNS["attributes"].items():
                if not item["attributes"].get(key):
                    value = (row.get(column) or "").strip()
                    if value:
                        item["attributes"][key] = value
            _extend(item["synonyms"], _split(row.get(COLUMNS["synonyms"]) or ""), _name_key)
            _extend(item["known_uniprot"], _split(row.get(COLUMNS["targets"]) or ""), str.casefold)
            disease = (row.get(COLUMNS["diseases"]) or "").strip()
            if disease:
                _extend(item["known_diseases"], [disease], str.casefold)
    return {
        entity_id: Entity(entity_id=entity_id, **item) for entity_id, item in grouped.items()
    }


def search_names(entity: Entity) -> list[str]:
    """Tracer ID first, then synonyms worth sending to Europe PMC."""
    names = [entity.entity_id]
    seen = {_name_key(entity.entity_id)}
    for synonym in entity.synonyms:
        if not _usable_synonym(synonym):
            continue
        key = _name_key(synonym)
        if not key or key in seen:
            continue
        seen.add(key)
        names.append(synonym)
    return names


def _split(cell: str) -> list[str]:
    return [part.strip() for part in cell.split(";") if part.strip()]


def _extend(values: list[str], extra: list[str], key) -> None:
    seen = {key(value) for value in values}
    for value in extra:
        marker = key(value)
        if not marker or marker in seen:
            continue
        seen.add(marker)
        values.append(value)


def _name_key(name: str) -> str:
    return re.sub(r"[^A-Za-z0-9]+", "", name).casefold()


def _usable_synonym(name: str) -> bool:
    text = name.strip()
    if not 3 <= len(text) <= 60:
        return False
    return _REGISTRY.fullmatch(text) is None
