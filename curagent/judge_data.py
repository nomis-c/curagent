"""Build judge examples from stored papers. Eval tracers stay out of training."""

from __future__ import annotations

import json
import re
import urllib.request
from pathlib import Path

from curagent.entities import load_entities, search_names
from curagent.evaluate import load_source_table, select_entities
from curagent.literature import query_slug

HOLD_OUT_EXTRA = (
    "[68Ga]Ga-FAPI-46",
    "[68Ga]Ga-PSMA-11",
    "[68Ga]Ga-DOTA-TATE",
    "[68Ga]Ga-Pentixafor",
    "[18F]Fluciclovine",
    "[89Zr]Zr-DFO-Atezolizumab",
    "[11C]UCB-J",
    "[123I]MIBG",
)
_SKIP_PROTEIN_NAMES = {
    "protein",
    "receptor",
    "antigen",
    "enzyme",
    "precursor",
    "isoform",
}
_BIND = re.compile(
    r"bind|target|affinit|ligand|inhibitor|uptake|transport|substrate|agonist|antagonist",
    re.I,
)
_STUDY = re.compile(r"patient|cohort|pet|spect|imaging|staging|diagnos", re.I)
_ALNUM = re.compile(r"[A-Za-z0-9]")


def eval_holdout_ids(table: Path, n: int = 25) -> list[str]:
    chosen = select_entities(load_source_table(table), n=n)
    ids = [entity.entity_id for entity in chosen]
    for extra in HOLD_OUT_EXTRA:
        if extra not in ids:
            ids.append(extra)
    return ids


def name_pattern(name: str) -> re.Pattern[str] | None:
    chars = [char for char in name if char.isalnum()]
    if len(chars) < 3:
        return None
    body = r"[^A-Za-z0-9]*".join(re.escape(char) for char in chars)
    flags = 0 if name.isupper() and len(chars) <= 6 else re.I
    return re.compile(r"(?<![A-Za-z0-9])" + body + r"(?![A-Za-z0-9])", flags)


def mentions(text: str, names: list[str]) -> bool:
    for name in names:
        pattern = name_pattern(name)
        if pattern is not None and pattern.search(text):
            return True
    return False


def blank_names(text: str, names: list[str]) -> str:
    out = text
    ranked = sorted({name for name in names if name}, key=len, reverse=True)
    for name in ranked:
        pattern = name_pattern(name)
        if pattern is None:
            continue
        out = pattern.sub(" ", out)
    return out


def uniprot_names(accession: str, cache_dir: Path) -> list[str]:
    cache_dir.mkdir(parents=True, exist_ok=True)
    path = cache_dir / f"{accession}.json"
    if path.is_file():
        payload = json.loads(path.read_text(encoding="utf-8"))
    else:
        url = f"https://rest.uniprot.org/uniprotkb/{accession}.json"
        with urllib.request.urlopen(url, timeout=30) as response:
            payload = json.loads(response.read().decode("utf-8"))
        path.write_text(json.dumps(payload), encoding="utf-8")
    names: list[str] = []
    for gene in payload.get("genes") or []:
        value = ((gene.get("geneName") or {}).get("value") or "").strip()
        if value:
            names.append(value)
        for synonym in gene.get("synonyms") or []:
            item = (synonym.get("value") or "").strip()
            if item:
                names.append(item)
    description = payload.get("proteinDescription") or {}
    recommended = description.get("recommendedName") or {}
    full = ((recommended.get("fullName") or {}).get("value") or "").strip()
    if full:
        names.append(full)
    for short in recommended.get("shortNames") or []:
        item = (short.get("value") or "").strip()
        if item:
            names.append(item)
    for alt in description.get("alternativeNames") or []:
        full_alt = ((alt.get("fullName") or {}).get("value") or "").strip()
        if full_alt:
            names.append(full_alt)
        for short in alt.get("shortNames") or []:
            item = (short.get("value") or "").strip()
            if item:
                names.append(item)
    cleaned = []
    seen = set()
    for name in names:
        key = name.casefold()
        if key in seen or key in _SKIP_PROTEIN_NAMES or len(_ALNUM.findall(name)) < 3:
            continue
        seen.add(key)
        cleaned.append(name)
    return cleaned


def load_name_map(accessions: list[str], cache_dir: Path) -> dict[str, list[str]]:
    return {accession: uniprot_names(accession, cache_dir) for accession in accessions}


def paper_paths(queries_dir: Path, entity_id: str) -> list[Path]:
    folder = queries_dir / query_slug(entity_id)
    if not folder.is_dir():
        return []
    return sorted(folder.glob("*.json"))


def load_paper(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def sentences_of(paper: dict) -> list[dict]:
    rows = paper.get("sentences") or []
    if rows:
        return rows
    text = (paper.get("full_text") or paper.get("abstract") or "").strip()
    if not text:
        return []
    return [{"id": "", "section": "other", "text": text[:1500]}]


def build_examples(
    table: Path,
    queries_dir: Path,
    name_map: dict[str, list[str]],
    holdout: set[str],
    max_per_entity: int = 36,
) -> tuple[list[dict], list[dict], set[str]]:
    entities = load_entities(table)
    holdout_papers: set[str] = set()
    for entity_id in holdout:
        for path in paper_paths(queries_dir, entity_id):
            holdout_papers.add(path.stem)

    other_targets = []
    for entity in entities.values():
        for accession in entity.known_uniprot:
            other_targets.append((accession, name_map.get(accession) or [accession]))

    train: list[dict] = []
    held: list[dict] = []
    for entity in entities.values():
        bucket = held if entity.entity_id in holdout else train
        made = _entity_examples(entity, queries_dir, name_map, other_targets, holdout_papers, holdout)
        bucket.extend(_cap(made, max_per_entity))
    return train, held, holdout_papers


def examples_from_findings(path: Path) -> list[dict]:
    if not path.is_file():
        return []
    rows = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        record = json.loads(line)
        judgement = record.get("judgement") or {}
        verdict = judgement.get("verdict")
        if verdict not in {"supported", "partial", "unsupported"}:
            continue
        finding = record.get("finding") or {}
        evidence = record.get("evidence") or []
        text = " ".join(item.get("text") or "" for item in evidence).strip()
        if not text:
            continue
        kind = finding.get("kind") or "target"
        name = finding.get("target_name") or finding.get("disease_name") or ""
        relation = finding.get("relation") or ""
        entity_id = record.get("entity_id") or ""
        if kind == "target":
            claim = f"{entity_id} {relation} {name}".strip()
        else:
            claim = f"{entity_id} studied in {name}".strip()
        rows.append(
            {
                "entity_id": entity_id,
                "kind": kind,
                "name": name,
                "claim": claim,
                "text": text,
                "verdict": verdict,
                "pmcid": record.get("pmcid") or "",
                "source": "aicer_finding",
            }
        )
    return rows


def _cap(rows: list[dict], limit: int) -> list[dict]:
    if len(rows) <= limit:
        return rows
    # Keep a mix of labels instead of the first sentences only.
    by_label: dict[str, list[dict]] = {}
    for row in rows:
        by_label.setdefault(row["verdict"], []).append(row)
    out: list[dict] = []
    while len(out) < limit and any(by_label.values()):
        for label in ("supported", "unsupported", "partial"):
            bucket = by_label.get(label) or []
            if bucket and len(out) < limit:
                out.append(bucket.pop(0))
    return out


def _entity_examples(entity, queries_dir, name_map, other_targets, holdout_papers, holdout) -> list[dict]:
    names = search_names(entity)
    examples: list[dict] = []
    gold_proteins = []
    for accession in entity.known_uniprot:
        aliases = name_map.get(accession) or []
        if aliases:
            gold_proteins.append((accession, aliases[0], aliases))
    for path in paper_paths(queries_dir, entity.entity_id):
        if entity.entity_id not in holdout and path.stem in holdout_papers:
            continue
        paper = load_paper(path)
        pmcid = paper.get("pmcid") or path.stem
        for sentence in sentences_of(paper):
            text = (sentence.get("text") or "").strip()
            if len(text) < 40:
                continue
            if not mentions(text, names):
                continue
            blanked = blank_names(text, names)
            examples.extend(
                _target_examples(entity.entity_id, text, blanked, gold_proteins, other_targets, pmcid)
            )
            examples.extend(_disease_examples(entity, text, pmcid))
            if len(examples) >= 80:
                return examples
    return examples


def _target_examples(entity_id, text, blanked, gold_proteins, other_targets, pmcid) -> list[dict]:
    rows = []
    mentioned = [
        (accession, label, aliases)
        for accession, label, aliases in gold_proteins
        if mentions(blanked, aliases)
    ]
    for accession, label, aliases in mentioned:
        verdict = "supported" if _BIND.search(text) else "partial"
        rows.append(
            _row(entity_id, "target", label, f"{entity_id} binds {label}", text, verdict, pmcid, "weak_target")
        )
        wrong = _wrong_protein(accession, other_targets)
        if wrong:
            rows.append(
                _row(
                    entity_id,
                    "target",
                    wrong,
                    f"{entity_id} binds {wrong}",
                    text,
                    "unsupported",
                    pmcid,
                    "weak_wrong_target",
                )
            )
    if "psma" in entity_id.casefold() and re.search(r"\bPSA\b", text):
        rows.append(
            _row(
                entity_id,
                "target",
                "PSA",
                f"{entity_id} binds PSA",
                text,
                "unsupported",
                pmcid,
                "weak_biomarker",
            )
        )
    if not mentioned and gold_proteins:
        label = gold_proteins[0][1]
        if not mentions(blanked, gold_proteins[0][2]):
            rows.append(
                _row(
                    entity_id,
                    "target",
                    label,
                    f"{entity_id} binds {label}",
                    text,
                    "unsupported",
                    pmcid,
                    "weak_missing_target",
                )
            )
    return rows


def _disease_examples(entity, text, pmcid) -> list[dict]:
    rows = []
    for disease in entity.known_diseases:
        if mentions(text, [disease]) or disease.casefold() in text.casefold():
            verdict = "supported" if _STUDY.search(text) else "partial"
            rows.append(
                _row(
                    entity.entity_id,
                    "disease",
                    disease,
                    f"{entity.entity_id} studied in {disease}",
                    text,
                    verdict,
                    pmcid,
                    "weak_disease",
                )
            )
    return rows


def _wrong_protein(gold: str, other_targets: list[tuple[str, list[str]]]) -> str:
    for accession, aliases in other_targets:
        if accession != gold and aliases:
            return aliases[0]
    return ""


def _row(entity_id, kind, name, claim, text, verdict, pmcid, source) -> dict:
    return {
        "entity_id": entity_id,
        "kind": kind,
        "name": name,
        "claim": claim,
        "text": text[:1200],
        "verdict": verdict,
        "pmcid": pmcid,
        "source": source,
    }
