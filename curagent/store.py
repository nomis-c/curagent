"""findings.jsonl, run traces, and the L0 baseline, plus the accepted-cell export."""

import csv
import json
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from curagent.files import atomic_write, file_lock
from curagent.schema import FindingRecord, L0Result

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


@dataclass(frozen=True)
class RecordFindingCall:
    """One record_finding result that check 1 accepted or rejected."""

    status: str
    does_not_name: bool


@dataclass(frozen=True)
class Run:
    """What evaluation reads from one runs/*.json trace. The file stays a tool trace."""

    run_id: str
    mode: str
    entity_id: str
    prompt_tokens: int
    completion_tokens: int
    record_findings: tuple[RecordFindingCall, ...]


def _tool_payload(result: str) -> dict:
    try:
        payload = json.loads(result)
    except (json.JSONDecodeError, TypeError):
        return {}
    return payload if isinstance(payload, dict) else {}


def _record_findings(steps) -> tuple[RecordFindingCall, ...]:
    calls = []
    for step in steps or []:
        if step.get("tool") != "record_finding":
            continue
        payload = _tool_payload(step.get("result") or "")
        status = payload.get("status")
        if status not in ("accepted", "rejected"):
            continue
        errors = [str(error) for error in (payload.get("errors") or [])]
        calls.append(
            RecordFindingCall(
                status=status,
                does_not_name=status == "rejected" and any("do not name" in error for error in errors),
            )
        )
    return tuple(calls)


def _parse_run(data: dict) -> Run:
    tokens = data.get("tokens") or {}
    return Run(
        run_id=str(data.get("run_id") or ""),
        mode=str(data.get("mode") or ""),
        entity_id=str(data.get("entity_id") or ""),
        prompt_tokens=int(tokens.get("prompt_tokens") or 0),
        completion_tokens=int(tokens.get("completion_tokens") or 0),
        record_findings=_record_findings(data.get("steps") or []),
    )


def load_runs(runs_dir: Path) -> list[Run]:
    if not runs_dir.exists():
        return []
    runs = []
    for path in sorted(runs_dir.glob("*.json")):
        runs.append(_parse_run(json.loads(path.read_text(encoding="utf-8"))))
    return runs


def load_l0(path: Path) -> dict[str, L0Result]:
    """Last line per entity wins."""

    if not path.exists():
        return {}
    last: dict[str, L0Result] = {}
    for line_number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        if not line.strip():
            continue
        try:
            result = L0Result.model_validate_json(line)
        except Exception as exc:
            raise ValueError(f"{path}:{line_number}: {exc}") from exc
        last[result.entity_id] = result
    return last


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


def update_finding(path: Path, record_id: str, **changes) -> FindingRecord:
    """Change fields of one record. Load, change and save happen under one lock."""

    with file_lock(path):
        records = load_findings(path)
        for index, record in enumerate(records):
            if record.id == record_id:
                records[index] = record.model_copy(update=changes)
                atomic_write(path, _dump(records))
                return records[index]
    raise KeyError(record_id)


def update_review(
    path: Path,
    record_id: str,
    review: str,
    reviewed_at: str,
    review_seconds: float,
) -> FindingRecord:
    if review not in ("accepted", "rejected"):
        raise ValueError(f"review must be accepted or rejected, got {review!r}")
    return update_finding(path, record_id, review=review, reviewed_at=reviewed_at, review_seconds=review_seconds)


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
