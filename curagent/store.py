"""findings.jsonl, run traces, and the L0 baseline."""

import json
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from curagent.files import atomic_write, file_lock
from curagent.schema import FindingRecord, L0Result

MAX_REVIEW_GAP = 600.0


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
    status: str = ""  # empty in traces written before the field existed
    seconds: float | None = None
    cached: bool = False  # at least one model reply came from the cache, so `seconds` is no run time
    note: str = ""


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
        status=str(data.get("status") or ""),
        seconds=data.get("seconds"),
        cached=bool(data.get("llm_cached")),
        note=str(data.get("note") or ""),
    )


def load_runs(runs_dir: Path) -> list[Run]:
    if not runs_dir.exists():
        return []
    runs = []
    for path in sorted(runs_dir.glob("*.json")):
        runs.append(_parse_run(json.loads(path.read_text(encoding="utf-8"))))
    return runs


def newest_runs(runs: list[Run]) -> list[Run]:
    """The newest completed run per entity and mode. Only these count in tables and evaluation.

    A failed or interrupted run is left out: its findings are incomplete. Run IDs start with the time.
    """

    newest: dict[tuple[str, str], Run] = {}
    for run in sorted(runs, key=lambda run: run.run_id):
        if run.status not in ("failed", "running"):
            newest[(run.entity_id, run.mode)] = run
    return list(newest.values())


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


def paper_url(pmcid: str) -> str:
    # /article/{source}/{id}; source is PMC and the id already starts with PMC.
    return f"https://europepmc.org/article/PMC/{pmcid}"
