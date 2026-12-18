"""Fill the empty answer cells of an input table from stored papers.

The model sees the entity id, its names, and the paper text. It does not see
Target protein_ID, Disease name, or the other answer columns.
"""

from __future__ import annotations

import csv
from pathlib import Path

from curagent.config import config
from curagent.entities import load_entities, search_names
from curagent.literature import query_slug
from curagent.schema import QueryPaper
from curagent.verify import VerificationRecord, verify_paper

ANSWER_COLUMNS = (
    "Target protein_ID",
    "Target gene_ID",
    "Disease_ID",
    "Disease name",
    "known_uniprot",
    "known_diseases",
)
_ID_COLUMNS = ("Tracer_ID", "Drug_ID", "entity_id", "tracer_id")


def fill_table(table: Path, dest: Path, limit: int = 3, n: int | None = None) -> dict[str, int]:
    """Write `dest` with the same columns as `table`. Answer cells come from supported claims."""

    with table.open(newline="", encoding="utf-8") as handle:
        reader = csv.DictReader(handle)
        fieldnames = list(reader.fieldnames or [])
        rows = list(reader)
    if not fieldnames:
        raise ValueError(f"{table} has no header")
    id_column = next((name for name in _ID_COLUMNS if name in fieldnames), "")
    if not id_column:
        raise ValueError(f"{table} has no Tracer_ID, Drug_ID, or entity_id column")

    entities = load_entities(table)
    if n is not None:
        if n < 1:
            raise ValueError("--n must be at least 1")
        entities = dict(list(entities.items())[:n])
        keep = set(entities)
        rows = [row for row in rows if (row.get(id_column) or "").strip() in keep]
    print(f"filling {len(entities)} entities, up to {limit} papers each", flush=True)
    filled = {}
    total = len(entities)
    for index, (entity_id, entity) in enumerate(entities.items(), start=1):
        filled[entity_id] = _fill_entity(entity_id, entity, limit, index, total)
    for row in rows:
        entity_id = (row.get(id_column) or "").strip()
        values = filled.get(entity_id)
        if values is None:
            continue
        for column in ANSWER_COLUMNS:
            if column in row:
                row[column] = ""
        if "Target protein_ID" in row:
            row["Target protein_ID"] = values["target"]
        elif "known_uniprot" in row:
            row["known_uniprot"] = values["target"]
        if "Disease name" in row:
            row["Disease name"] = values["disease"]
        elif "known_diseases" in row:
            row["known_diseases"] = values["disease"]
        if "Mechanism" in row and not (row.get("Mechanism") or "").strip():
            row["Mechanism"] = values["mechanism"]
        if "Source (URL)" in row and values["source"]:
            row["Source (URL)"] = values["source"]

    dest.parent.mkdir(parents=True, exist_ok=True)
    with dest.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)
    return {
        "entities": len(entities),
        "with_target": sum(1 for item in filled.values() if item["target"]),
        "with_disease": sum(1 for item in filled.values() if item["disease"]),
        "rows": len(rows),
    }


def _fill_entity(entity_id: str, entity, limit: int, index: int, total: int) -> dict[str, str]:
    names = search_names(entity)
    papers = _papers(entity_id, limit)
    print(f"[{index}/{total}] {entity_id}  {len(papers)} papers", flush=True)
    targets: list[str] = []
    diseases: list[str] = []
    relations: list[str] = []
    sources: list[str] = []
    for paper_index, paper in enumerate(papers, start=1):
        print(f"  paper {paper_index}/{len(papers)} {paper.pmcid}", flush=True)
        records = verify_paper(entity_id, names, paper)
        if not records:
            print("    no claims", flush=True)
        for record in records:
            kept = _kept(record)
            print(
                f"    {'keep' if kept else 'skip'}  {record.kind}  {record.name}  {record.judgement.verdict}",
                flush=True,
            )
            if not kept:
                continue
            if record.kind == "target":
                _add(targets, record.name)
                if record.relation:
                    _add(relations, record.relation)
                _add(sources, _paper_url(record))
            elif record.kind == "disease":
                _add(diseases, record.name)
                _add(sources, _paper_url(record))
    return {
        "target": ";".join(targets),
        "disease": ";".join(diseases),
        "mechanism": ";".join(relations),
        "source": ";".join(sources),
    }


def _papers(entity_id: str, limit: int) -> list[QueryPaper]:
    folder = config.queries_dir / query_slug(entity_id)
    if not folder.is_dir():
        return []
    papers = []
    for path in sorted(folder.glob("*.json"))[: max(1, limit)]:
        papers.append(QueryPaper.model_validate_json(path.read_text(encoding="utf-8")))
    return papers


def _paper_url(record: VerificationRecord) -> str:
    return f"https://europepmc.org/article/PMC/{record.pmcid}"


def _kept(record: VerificationRecord) -> bool:
    if record.judgement.verdict != "supported" or not record.judgement.role_ok:
        return False
    if record.kind == "target":
        return record.judgement.relation_ok
    return record.kind == "disease"


def _add(values: list[str], item: str) -> None:
    text = item.strip()
    if text and text not in values:
        values.append(text)
