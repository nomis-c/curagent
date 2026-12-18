"""findings.jsonl: one FindingRecord per line, plus the accepted-cell export."""

import csv
from datetime import datetime
from pathlib import Path

from curagent.files import atomic_write, file_lock
from curagent.schema import FindingRecord

MAX_REVIEW_GAP = 600.0

EXPORT_COLUMNS = [
    "Entity_ID",
    "Kind",
    "Relation",
    "Target protein_ID",
    "Target gene_ID",
    "Target_species",
    "Disease_ID",
    "Disease name",
    "Evidence",
    "Quote",
    "Source (URL)",
]


def load_findings(path: Path) -> list[FindingRecord]:
    if not path.exists():
        return []
    records = []
    for line_number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        if not line.strip():
            continue
        try:
            records.append(FindingRecord.model_validate_json(line))
        except Exception as exc:
            raise ValueError(f"{path}:{line_number}: {exc}") from exc
    return records


def _dump(records: list[FindingRecord]) -> str:
    return "".join(record.model_dump_json() + "\n" for record in records)


def append_finding(path: Path, record: FindingRecord) -> None:
    with file_lock(path):
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as handle:
            handle.write(record.model_dump_json() + "\n")


def save_findings(path: Path, records: list[FindingRecord]) -> None:
    with file_lock(path):
        atomic_write(path, _dump(records))


def review_gap_seconds(previous: datetime | None, now: datetime) -> float:
    """Time since the previous decision in this session. A pause over 10 minutes counts as a break."""

    if previous is None:
        return 0.0
    elapsed = (now - previous).total_seconds()
    return float(min(MAX_REVIEW_GAP, max(0.0, elapsed)))


def update_review(
    path: Path,
    record_id: str,
    review: str,
    reviewed_at: str,
    review_seconds: float,
) -> FindingRecord:
    if review not in ("accepted", "rejected"):
        raise ValueError(f"review must be accepted or rejected, got {review!r}")
    with file_lock(path):
        records = load_findings(path)
        found = None
        for record in records:
            if record.id == record_id:
                record.review = review
                record.reviewed_at = reviewed_at
                record.review_seconds = review_seconds
                found = record
                break
        if found is None:
            raise KeyError(record_id)
        atomic_write(path, _dump(records))
        return found


def _paper_url(pmcid: str) -> str:
    # /article/{source}/{id}; source is PMC and the id already starts with PMC.
    return f"https://europepmc.org/article/PMC/{pmcid}"


def export_row(record: FindingRecord) -> dict[str, str]:
    finding = record.finding
    sentence_ids = [sentence.id for sentence in record.evidence] or list(finding.sentence_ids)
    quote = " ".join(sentence.text for sentence in record.evidence)
    disease_name = record.disease_label or (finding.disease_name or "")
    return {
        "Entity_ID": record.entity_id,
        "Kind": finding.kind,
        "Relation": finding.relation or "",
        "Target protein_ID": finding.uniprot or "",
        "Target gene_ID": record.gene_id,
        "Target_species": finding.species or "",
        "Disease_ID": finding.mondo or "",
        "Disease name": disease_name,
        "Evidence": ";".join(sentence_ids),
        "Quote": quote,
        "Source (URL)": _paper_url(record.pmcid),
    }


def export_accepted(findings_path: Path, dest: Path) -> list[dict[str, str]]:
    """Accepted records that fill a cell. Other roles stay in findings.jsonl only."""

    rows = [
        export_row(record)
        for record in load_findings(findings_path)
        if record.review == "accepted" and record.fills_cell
    ]
    dest.parent.mkdir(parents=True, exist_ok=True)
    with dest.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=EXPORT_COLUMNS)
        writer.writeheader()
        writer.writerows(rows)
    return rows
