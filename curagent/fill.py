"""Run one mode over many tracers, several at a time.

A tracer with a completed run in this mode is skipped, so an interrupted batch continues where it
stopped. A failed run does not count as completed and is tried again.
"""

from __future__ import annotations

from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from pathlib import Path

from curagent.agent import run_agent
from curagent.llm import model_for
from curagent.pipeline import run_pipeline
from curagent.run import judge_records
from curagent.schema import Entity
from curagent.store import load_findings, load_runs, newest_runs
from curagent.usecase import UseCase

MODES = ("agent", "pipeline")
WORKERS = 4


@dataclass
class Report:
    done: list[str] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)
    failed: dict[str, str] = field(default_factory=dict)


def select(
    entities: dict[str, Entity],
    ids: list[str] | None = None,
    everything: bool = False,
    n: int | None = None,
) -> list[Entity]:
    """The tracers to run. Without `ids` or `everything`: those without a target or without a disease."""

    if n is not None and n < 1:
        raise ValueError("-n must be at least 1")
    if ids:
        unknown = [entity_id for entity_id in ids if entity_id not in entities]
        if unknown:
            raise ValueError("unknown entity ids: " + ", ".join(unknown))
        chosen = [entities[entity_id] for entity_id in ids]
    else:
        chosen = [e for e in entities.values() if everything or not e.known_uniprot or not e.known_diseases]
    return chosen[:n]


def fill(
    mode: str,
    entities: list[Entity],
    uc: UseCase,
    root: Path,
    workers: int = WORKERS,
    redo: bool = False,
    use_cache: bool = True,
    n_papers: int | None = None,
    max_steps: int | None = None,
    log: Callable[[str], None] = print,
) -> Report:
    if mode not in MODES:
        raise ValueError(f"mode must be one of {', '.join(MODES)}, got {mode!r}")
    model_for("agent")  # a missing setting stops here, not once per tracer
    model_for("judge")
    runner = run_agent if mode == "agent" else run_pipeline
    option = {"max_steps": max_steps} if mode == "agent" else {"n_papers": n_papers}
    options = {name: value for name, value in option.items() if value is not None}
    completed = {run.entity_id for run in newest_runs(load_runs(root / "runs")) if run.mode == mode}
    report = Report()
    todo = []
    for entity in entities:
        if entity.entity_id in completed and not redo:
            report.skipped.append(entity.entity_id)
        else:
            todo.append(entity)

    def one(entity: Entity) -> None:
        runner(entity, uc, root, use_cache=use_cache, log=lambda text: log(f"{entity.entity_id}  {text}"), **options)

    batch(todo, one, report, workers, log)
    return report


def batch(
    entities: list[Entity],
    one: Callable[[Entity], object],
    report: Report,
    workers: int = WORKERS,
    log: Callable[[str], None] = print,
) -> None:
    """Call `one` for each entity, several at a time. A failure is reported and does not stop the rest."""

    with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        futures = {pool.submit(one, entity): entity.entity_id for entity in entities}
        try:
            for number, future in enumerate(as_completed(futures), start=1):
                entity_id = futures[future]
                try:
                    future.result()
                except Exception as exc:
                    report.failed[entity_id] = f"{type(exc).__name__}: {exc}"
                    log(f"{entity_id}  FAILED ({number}/{len(entities)})  {report.failed[entity_id]}")
                else:
                    report.done.append(entity_id)
                    log(f"{entity_id}  done ({number}/{len(entities)})")
        except KeyboardInterrupt:
            pool.shutdown(wait=False, cancel_futures=True)
            raise


def judge_open(
    uc: UseCase,
    root: Path,
    workers: int = WORKERS,
    log: Callable[[str], None] = lambda message: None,
    redo: bool = False,
) -> tuple[int, int]:
    """Judge the findings of the counting runs that have no verdict yet. Returns (judged, open before).

    `redo` also takes findings that another model judged. If the call fails, they keep their old verdict.
    """

    model = model_for("judge")
    path = root / "findings.jsonl"
    counting = {run.run_id for run in newest_runs(load_runs(root / "runs"))}
    waiting = [
        r for r in load_findings(path)
        if r.run_id in counting and (r.judgement is None or (redo and r.judge_model != model))
    ]
    with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        judged = sum(pool.map(lambda record: judge_records([record], uc, path, log), waiting))
    return judged, len(waiting)
