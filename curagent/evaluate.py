"""Eval set and the metrics report (schema step 11).

The answer key is the use-case table, with known targets and diseases hidden
from the agent. Four approaches are scored against it:

- A: agent runs (trace mode ``agent``)
- L1: fixed pipeline runs (trace mode ``pipeline``)
- L0: plain LLM baseline (baselines/l0.jsonl, last line per entity)
- M: hand curation (eval/manual.csv)

A prediction for A and L1 is a target finding that fills a cell, carries a
UniProt ID, and was judged ``supported``. ``--partial`` also counts ``partial``.
Records from a corroborate run never count as a prediction. For L0 every
target the model names is a prediction. For M every manual row with a UniProt
ID is a prediction.

Status of one entity under one approach:

- correct: every predicted target is in our table
- partly: some predicted targets are in our table
- conflict: predicted targets, none in our table
- none: the approach ran and predicted nothing
- new: our table has no target and the approach found one (not scored)
- not run: the approach did not run on this entity

Coverage, hit rate, and precision use only entities the approach ran on that
have a gold target. ``new`` is left out of those three numbers.

Hit rate is micro recall: gold UniProt IDs that were predicted, over gold
UniProt IDs. Precision is the share of predicted UniProt IDs that are in the
table. Coverage is the share of those entities that received any prediction.
"In our table, not confirmed" lists gold targets an approach missed on an
entity where it did predict something else.
"""

from __future__ import annotations

import csv
import hashlib
import json
import os
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path

from curagent.schema import L0Result
from curagent.store import load_findings

APPROACHES = ("A", "L1", "L0", "M")
APPROACH_MODE = {"A": "agent", "L1": "pipeline"}
JUDGED = {"supported", "partial", "unsupported"}
TRAP_PROTEIN_ROLES = {"target_of_other", "biomarker", "background"}
TRAP_DISEASE_ROLES = {"comparison", "background"}


@dataclass
class GoldEntity:
    entity_id: str
    type: str = ""
    known_uniprot: list[str] = field(default_factory=list)
    known_diseases: list[str] = field(default_factory=list)


@dataclass
class ManualRow:
    entity_id: str
    uniprot: str
    relation: str
    pmcid: str
    sentence: str
    minutes: float


def _split_cell(value: str) -> list[str]:
    parts = []
    for item in (value or "").split(";"):
        item = item.strip()
        if item and item not in parts:
            parts.append(item)
    return parts


def _first(row: dict[str, str], names: tuple[str, ...]) -> str:
    for name in names:
        if name in row and row[name] is not None and str(row[name]).strip():
            return str(row[name]).strip()
    return ""


def load_source_table(path: Path) -> list[GoldEntity]:
    """Merge a tracer or drug table into one gold entity per ID.

    Rows that share an ID are one entity. Target accessions and disease names
    stay in first-seen order. Empty cells are skipped.
    """

    with path.open(newline="", encoding="utf-8") as handle:
        reader = csv.DictReader(handle)
        rows = list(reader)
        fieldnames = reader.fieldnames or []
    if not fieldnames:
        return []
    id_names = tuple(
        name for name in ("Tracer_ID", "Drug_ID", "entity_id", "tracer_id") if name in fieldnames
    )
    if not id_names:
        raise ValueError(f"{path} has no Tracer_ID, Drug_ID, or entity_id column")

    merged: dict[str, GoldEntity] = {}
    order: list[str] = []
    for row in rows:
        entity_id = _first(row, id_names)
        if not entity_id:
            continue
        entity = merged.get(entity_id)
        if entity is None:
            entity = GoldEntity(entity_id=entity_id)
            merged[entity_id] = entity
            order.append(entity_id)
        if not entity.type:
            entity.type = _first(row, ("Type", "type"))
        for accession in _split_cell(_first(row, ("Target protein_ID", "known_uniprot"))):
            if accession not in entity.known_uniprot:
                entity.known_uniprot.append(accession)
        # One source row is one indication. A disease name may itself contain ";".
        # The eval-set cell is the place that joins diseases with ";".
        if (row.get("Disease name") or "").strip():
            diseases = [row["Disease name"].strip()]
        else:
            diseases = _split_cell(row.get("known_diseases") or "")
        for disease in diseases:
            if disease not in entity.known_diseases:
                entity.known_diseases.append(disease)
    return [merged[entity_id] for entity_id in order]


def select_entities(
    entities: list[GoldEntity],
    n: int | None = None,
    ids: list[str] | None = None,
) -> list[GoldEntity]:
    """Pick the eval set.

    ``ids`` keeps the requested order and rejects unknown IDs. ``n`` takes a
    stable sample: about one fifth of the slots are entities with no gold
    target (so ``new`` can occur), the rest have a gold target. Order inside
    each group is sha1 of the entity ID, so the sample does not depend on
    hash randomisation. The written file keeps the table's own order.
    """

    by_id = {entity.entity_id: entity for entity in entities}
    if ids:
        missing = [entity_id for entity_id in ids if entity_id not in by_id]
        if missing:
            raise ValueError("unknown entity ids: " + ", ".join(missing))
        return [by_id[entity_id] for entity_id in ids]
    if n is None or n >= len(entities):
        return list(entities)
    if n < 0:
        raise ValueError(f"-n must be >= 0, got {n}")

    def stable_key(entity: GoldEntity) -> str:
        return hashlib.sha1(entity.entity_id.encode("utf-8")).hexdigest()

    with_target = sorted((entity for entity in entities if entity.known_uniprot), key=stable_key)
    without_target = sorted(
        (entity for entity in entities if not entity.known_uniprot), key=stable_key
    )
    n_without = 0
    if without_target and n >= 5:
        n_without = min(len(without_target), max(1, round(n * 0.2)))
    n_with = min(len(with_target), n - n_without)
    chosen = {entity.entity_id for entity in with_target[:n_with]}
    chosen.update(entity.entity_id for entity in without_target[: n - n_with])
    return [entity for entity in entities if entity.entity_id in chosen]


def write_eval_set(path: Path, entities: list[GoldEntity]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(
            handle, fieldnames=["entity_id", "type", "known_uniprot", "known_diseases"]
        )
        writer.writeheader()
        for entity in entities:
            writer.writerow(
                {
                    "entity_id": entity.entity_id,
                    "type": entity.type,
                    "known_uniprot": ";".join(entity.known_uniprot),
                    "known_diseases": ";".join(entity.known_diseases),
                }
            )


def load_eval_set(path: Path) -> list[GoldEntity]:
    """Read eval_set.csv. The old header ``tracer_id`` still reads."""

    if not path.exists():
        raise FileNotFoundError(path)
    with path.open(newline="", encoding="utf-8") as handle:
        reader = csv.DictReader(handle)
        fieldnames = set(reader.fieldnames or [])
        if "entity_id" in fieldnames:
            id_name = "entity_id"
        elif "tracer_id" in fieldnames:
            id_name = "tracer_id"
        else:
            raise ValueError(f"{path} needs an entity_id or tracer_id column")
        entities = []
        for row in reader:
            entity_id = (row.get(id_name) or "").strip()
            if not entity_id:
                continue
            entities.append(
                GoldEntity(
                    entity_id=entity_id,
                    type=(row.get("type") or "").strip(),
                    known_uniprot=_split_cell(row.get("known_uniprot") or ""),
                    known_diseases=_split_cell(row.get("known_diseases") or ""),
                )
            )
    return entities


def load_manual(path: Path) -> list[ManualRow]:
    if not path.exists():
        return []
    rows = []
    with path.open(newline="", encoding="utf-8") as handle:
        for raw in csv.DictReader(handle):
            entity_id = (raw.get("entity_id") or raw.get("tracer_id") or "").strip()
            if not entity_id:
                continue
            minutes_text = (raw.get("minutes") or "0").strip() or "0"
            rows.append(
                ManualRow(
                    entity_id=entity_id,
                    uniprot=(raw.get("uniprot") or "").strip(),
                    relation=(raw.get("relation") or "").strip(),
                    pmcid=(raw.get("pmcid") or "").strip(),
                    sentence=(raw.get("sentence") or "").strip(),
                    minutes=float(minutes_text),
                )
            )
    return rows


def load_runs(runs_dir: Path) -> list[dict]:
    if not runs_dir.exists():
        return []
    runs = []
    for path in sorted(runs_dir.glob("*.json")):
        runs.append(json.loads(path.read_text(encoding="utf-8")))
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


def _tool_payload(result: str) -> dict:
    try:
        payload = json.loads(result)
    except (json.JSONDecodeError, TypeError):
        return {}
    return payload if isinstance(payload, dict) else {}


def entity_status(gold: list[str], predicted: set[str] | None, ran: bool) -> str:
    if not ran:
        return "not run"
    predicted = predicted or set()
    gold_set = set(gold)
    if not gold_set and predicted:
        return "new"
    if not predicted:
        return "none"
    overlap = predicted & gold_set
    if not overlap:
        return "conflict"
    if predicted <= gold_set:
        return "correct"
    return "partly"


def _accepted_verdicts(partial: bool) -> set[str]:
    return {"supported", "partial"} if partial else {"supported"}


def _is_scored_target(record, verdicts: set[str]) -> bool:
    finding = record.finding
    if finding.kind != "target":
        return False
    if not record.fills_cell:
        return False
    if not finding.uniprot:
        return False
    if record.judgement is None or record.judgement.verdict not in verdicts:
        return False
    return True


def _disease_key(name: str) -> str:
    return " ".join(name.casefold().split())


def _prices() -> tuple[float, float] | None:
    """EUR per million tokens. Read at call time. Both sides are required."""

    def read(suffix: str) -> str | None:
        return os.environ.get(f"CURAGENT_{suffix}") or os.environ.get(f"AICER_{suffix}")

    price_in = read("PRICE_IN")
    price_out = read("PRICE_OUT")
    if not price_in or not price_out:
        return None
    return float(price_in), float(price_out)


def _fmt_ratio(numerator: int, denominator: int) -> str:
    if denominator == 0:
        return "—"
    percent = 100.0 * numerator / denominator
    return f"{percent:.0f}% ({numerator}/{denominator})"


def _fmt_number(value: float | None, digits: int = 1) -> str:
    if value is None:
        return "—"
    return f"{value:.{digits}f}"


def _cell(text: str) -> str:
    return text.replace("|", "/").replace("\n", " ")


class Score:
    """Numbers for one approach, filled by ``score``."""

    def __init__(self, name: str):
        self.name = name
        self.ran: set[str] = set()
        self.predicted: dict[str, set[str]] = defaultdict(set)
        self.gold_hits = 0
        self.gold_total = 0
        self.pred_hits = 0
        self.pred_total = 0
        self.covered = 0
        self.scored_entities = 0
        self.claims_supported = 0
        self.claims_judged = 0
        self.traps = 0
        self.papers_not_naming = 0
        self.papers_seen = 0
        self.check_accepted = 0
        self.check_rejected = 0
        self.judge_counts = {"supported": 0, "partial": 0, "unsupported": 0}
        self.review_counts: dict[tuple[str, str], int] = defaultdict(int)
        self.disease_hits = 0
        self.disease_preds = 0
        self.disease_records: list = []
        self.minutes = 0.0
        self.review_seconds = 0.0
        self.review_timed = False
        self.prompt_tokens = 0
        self.completion_tokens = 0
        self.no_target_cells = 0
        self.l0_verdicts: dict[str, int] = defaultdict(int)
        self.papers_before = 0
        self.cells_before = 0
        self.papers_after = 0
        self.cells_after = 0


def _tally_rates(score: Score, gold_by_id: dict[str, GoldEntity]) -> None:
    for entity_id in score.ran:
        gold = gold_by_id.get(entity_id)
        if gold is None or not gold.known_uniprot:
            continue
        predicted = score.predicted.get(entity_id, set())
        score.scored_entities += 1
        score.gold_total += len(gold.known_uniprot)
        score.pred_total += len(predicted)
        hits = len(set(gold.known_uniprot) & predicted)
        score.gold_hits += hits
        score.pred_hits += hits
        if predicted:
            score.covered += 1


def _not_confirmed(score: Score, gold_by_id: dict[str, GoldEntity]) -> list[tuple[str, list[str]]]:
    missed = []
    for entity_id in score.ran:
        gold = gold_by_id.get(entity_id)
        if gold is None or not gold.known_uniprot:
            continue
        predicted = score.predicted.get(entity_id, set())
        if not predicted:
            continue
        absent = [accession for accession in gold.known_uniprot if accession not in predicted]
        if absent:
            missed.append((entity_id, absent))
    return missed


def _in_set(entity_id: str, gold_ids: set[str]) -> bool:
    return entity_id in gold_ids


def _approach_rows(
    findings,
    runs: list[dict],
    l0: dict[str, L0Result],
    manual: list[ManualRow],
    partial: bool,
    gold_ids: set[str],
) -> tuple[dict[str, Score], list[str]]:
    verdicts = _accepted_verdicts(partial)
    mode_of: dict[str, str] = {}
    notes: list[str] = []
    scores = {name: Score(name) for name in APPROACHES}

    for run in runs:
        run_id = str(run.get("run_id") or "")
        mode = str(run.get("mode") or "")
        entity_id = str(run.get("entity_id") or "")
        if run_id:
            mode_of[run_id] = mode
        if not _in_set(entity_id, gold_ids):
            continue
        tokens = run.get("tokens") or {}
        for approach, mode_name in APPROACH_MODE.items():
            if mode == mode_name and entity_id:
                scores[approach].ran.add(entity_id)
                scores[approach].prompt_tokens += int(tokens.get("prompt_tokens") or 0)
                scores[approach].completion_tokens += int(tokens.get("completion_tokens") or 0)
        if mode in ("agent", "pipeline") and entity_id:
            approach = "A" if mode == "agent" else "L1"
            for step in run.get("steps") or []:
                if step.get("tool") != "record_finding":
                    continue
                payload = _tool_payload(step.get("result") or "")
                status = payload.get("status")
                if status not in ("accepted", "rejected"):
                    continue
                scores[approach].papers_seen += 1
                errors = [str(error) for error in (payload.get("errors") or [])]
                if status == "rejected":
                    scores[approach].check_rejected += 1
                    if any("do not name" in error for error in errors):
                        scores[approach].papers_not_naming += 1

    orphan_runs = []
    for record in findings:
        if not _in_set(record.entity_id, gold_ids):
            continue
        mode = mode_of.get(record.run_id)
        if mode is None:
            orphan_runs.append(record.id)
            continue
        approach_name = {"agent": "A", "pipeline": "L1"}.get(mode)
        if approach_name is None:
            continue
        score = scores[approach_name]
        score.check_accepted += 1
        if record.review_seconds is not None and record.review in ("accepted", "rejected"):
            score.review_seconds += record.review_seconds
            score.review_timed = True
        finding = record.finding
        if finding.kind == "target" and finding.protein_role in TRAP_PROTEIN_ROLES:
            score.traps += 1
        if finding.kind == "disease" and finding.disease_role in TRAP_DISEASE_ROLES:
            score.traps += 1
        if finding.kind == "target" and finding.relation == "no_protein_target" and record.fills_cell:
            if record.judgement is not None and record.judgement.verdict in verdicts:
                score.no_target_cells += 1
        if record.judgement is not None and record.judgement.verdict in score.judge_counts:
            score.judge_counts[record.judgement.verdict] += 1
            if record.review in ("accepted", "rejected"):
                score.review_counts[(record.judgement.verdict, record.review)] += 1
        if _is_scored_target(record, verdicts):
            score.predicted[record.entity_id].add(finding.uniprot or "")
        if (
            finding.kind == "target"
            and record.fills_cell
            and finding.uniprot
            and record.judgement is not None
            and record.judgement.verdict in JUDGED
        ):
            score.claims_judged += 1
            if record.judgement.verdict == "supported":
                score.claims_supported += 1
        if (
            finding.kind == "disease"
            and record.fills_cell
            and record.judgement is not None
            and record.judgement.verdict in verdicts
        ):
            score.disease_records.append(record)

    if orphan_runs:
        notes.append(
            "Findings with no run trace were left out of A and L1: " + ", ".join(orphan_runs)
        )

    for entity_id, result in l0.items():
        if not _in_set(entity_id, gold_ids):
            continue
        score = scores["L0"]
        score.ran.add(entity_id)
        for claim in result.claims:
            score.l0_verdicts[claim.verdict] += 1
            for citation in claim.citations:
                if not citation.exists:
                    continue
                score.papers_seen += 1
                if not citation.mentions_entity:
                    score.papers_not_naming += 1
            if claim.kind != "target":
                continue
            token = claim.uniprot or f"name:{claim.name}"
            score.predicted[entity_id].add(token)
            if claim.verdict in JUDGED:
                score.claims_judged += 1
                if claim.verdict == "supported":
                    score.claims_supported += 1

    minutes_by_entity: dict[str, float] = defaultdict(float)
    for row in manual:
        if not _in_set(row.entity_id, gold_ids):
            continue
        scores["M"].ran.add(row.entity_id)
        minutes_by_entity[row.entity_id] += row.minutes
        if row.uniprot:
            scores["M"].predicted[row.entity_id].add(row.uniprot)
    scores["M"].minutes = sum(minutes_by_entity.values())

    # Multi-paper support is reported for agent cells, before and after corroboration.
    agent_cells: dict[tuple[str, str], set[str]] = defaultdict(set)
    corroborate_cells: dict[tuple[str, str], set[str]] = defaultdict(set)
    for record in findings:
        finding = record.finding
        if finding.kind != "target" or not finding.uniprot or not record.fills_cell:
            continue
        if record.judgement is None or record.judgement.verdict != "supported":
            continue
        if finding.study_type == "review":
            continue
        if not _in_set(record.entity_id, gold_ids):
            continue
        key = (record.entity_id, finding.uniprot)
        mode = mode_of.get(record.run_id)
        if mode == "agent":
            agent_cells[key].add(record.pmcid)
        elif mode == "corroborate":
            corroborate_cells[key].add(record.pmcid)
    score_a = scores["A"]
    for key, pmcids in agent_cells.items():
        score_a.cells_before += 1
        score_a.cells_after += 1
        if len(pmcids) >= 2:
            score_a.papers_before += 1
        if len(pmcids | corroborate_cells.get(key, set())) >= 2:
            score_a.papers_after += 1
    return scores, notes


def _match_diseases(score: Score, gold_by_id: dict[str, GoldEntity]) -> None:
    for record in score.disease_records:
        gold = gold_by_id.get(record.entity_id)
        if gold is None:
            continue
        score.disease_preds += 1
        names = {_disease_key(name) for name in gold.known_diseases}
        label = record.disease_label or record.finding.disease_name or ""
        candidates = {_disease_key(label)} if label else set()
        candidates.update(_disease_key(name) for name in record.disease_synonyms)
        if names & candidates:
            score.disease_hits += 1


def _minutes_per_correct_cell(score: Score) -> float | None:
    if score.pred_hits == 0:
        return None
    if score.name == "M":
        if score.minutes == 0 and not score.ran:
            return None
        return score.minutes / score.pred_hits
    if score.name == "A" and score.review_timed:
        return (score.review_seconds / 60.0) / score.pred_hits
    return None


def _minutes_per_entity(score: Score) -> float | None:
    if not score.ran:
        return None
    if score.name == "M":
        return score.minutes / len(score.ran)
    if score.name == "A" and score.review_timed:
        return (score.review_seconds / 60.0) / len(score.ran)
    return None


def _tokens_per_entity(score: Score) -> float | None:
    if score.name not in ("A", "L1") or not score.ran:
        return None
    return (score.prompt_tokens + score.completion_tokens) / len(score.ran)


def _eur_per_entity(score: Score, prices: tuple[float, float] | None) -> float | None:
    if prices is None or score.name not in ("A", "L1") or not score.ran:
        return None
    price_in, price_out = prices
    euros = score.prompt_tokens / 1_000_000 * price_in + score.completion_tokens / 1_000_000 * price_out
    return euros / len(score.ran)


def render_metrics(
    gold: list[GoldEntity],
    findings,
    runs: list[dict],
    l0: dict[str, L0Result],
    manual: list[ManualRow],
    partial: bool = False,
) -> str:
    gold_by_id = {entity.entity_id: entity for entity in gold}
    scores, notes = _approach_rows(findings, runs, l0, manual, partial, set(gold_by_id))
    for score in scores.values():
        _tally_rates(score, gold_by_id)
        _match_diseases(score, gold_by_id)
    prices = _prices()

    n_with_target = sum(1 for entity in gold if entity.known_uniprot)
    n_targets = sum(len(entity.known_uniprot) for entity in gold)
    n_with_disease = sum(1 for entity in gold if entity.known_diseases)
    lines = [
        "# Evaluation",
        "",
        f"Eval set: {len(gold)} entities, {n_with_target} with a gold UniProt target "
        f"({n_targets} target cells), {n_with_disease} with at least one disease.",
        "",
        "A prediction is a target UniProt. "
        + (
            "Partial judgements count as predictions (`--partial`)."
            if partial
            else "Only a judgement of `supported` counts for A and L1. Pass `--partial` to count `partial` too."
        ),
        "L0 counts every target it names. M counts every manual row that has a UniProt ID. "
        "Corroborate runs do not add predictions.",
        "Coverage, hit rate, and precision skip entities with no gold target and entities the approach did not run.",
        "",
        "| Approach | Coverage | Hit rate | Precision | Papers not naming entity | Claims supported | Traps | Min / correct cell | Min / entity | Tokens / entity | EUR / entity |",
        "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    labels = {
        "A": "A agent",
        "L1": "L1 pipeline",
        "L0": "L0 plain LLM",
        "M": "M manual",
    }
    for name in APPROACHES:
        score = scores[name]
        if score.name == "L0":
            papers = _fmt_ratio(score.papers_not_naming, score.papers_seen)
        elif score.papers_seen:
            papers = _fmt_ratio(score.papers_not_naming, score.papers_seen)
        else:
            papers = "—"
        traps = str(score.traps) if name in ("A", "L1") and score.ran else "—"
        lines.append(
            "| {approach} | {coverage} | {hit} | {precision} | {papers} | {claims} | {traps} | {per_cell} | {per_entity} | {tokens} | {euros} |".format(
                approach=labels[name],
                coverage=_fmt_ratio(score.covered, score.scored_entities),
                hit=_fmt_ratio(score.gold_hits, score.gold_total),
                precision=_fmt_ratio(score.pred_hits, score.pred_total),
                papers=papers,
                claims=_fmt_ratio(score.claims_supported, score.claims_judged),
                traps=traps,
                per_cell=_fmt_number(_minutes_per_correct_cell(score)),
                per_entity=_fmt_number(_minutes_per_entity(score)),
                tokens=_fmt_number(_tokens_per_entity(score), 0),
                euros=_fmt_number(_eur_per_entity(score, prices), 4),
            )
        )

    lines.extend(["", "## L0 verdicts", ""])
    if scores["L0"].l0_verdicts:
        lines.append("| Verdict | Claims |")
        lines.append("| --- | --- |")
        for verdict in ("supported", "partial", "unsupported", "invalid_id", "no_citation"):
            lines.append(f"| {verdict} | {scores['L0'].l0_verdicts.get(verdict, 0)} |")
    else:
        lines.append("No L0 baseline has been written for this eval set.")

    lines.extend(["", "## Agent and pipeline details", ""])
    for name in ("A", "L1"):
        score = scores[name]
        lines.append(f"### {labels[name]}")
        lines.append("")
        lines.append(
            f"Check 1 accepted {score.check_accepted} findings and rejected {score.check_rejected} "
            f"`record_finding` calls."
        )
        counts = score.judge_counts
        lines.append(
            "Judge verdicts: "
            f"{counts['supported']} supported, {counts['partial']} partial, "
            f"{counts['unsupported']} unsupported."
        )
        reviewed = sum(score.review_counts.values())
        if reviewed == 0:
            lines.append("Judge vs curator: no reviewed findings yet.")
        else:
            agree = score.review_counts[("supported", "accepted")] + score.review_counts[
                ("unsupported", "rejected")
            ]
            decided = sum(
                score.review_counts[(verdict, review)]
                for verdict in ("supported", "unsupported")
                for review in ("accepted", "rejected")
            )
            lines.append(
                "Judge vs curator: "
                f"{score.review_counts[('supported', 'accepted')]} supported+accepted, "
                f"{score.review_counts[('supported', 'rejected')]} supported+rejected, "
                f"{score.review_counts[('unsupported', 'accepted')]} unsupported+accepted, "
                f"{score.review_counts[('unsupported', 'rejected')]} unsupported+rejected, "
                f"{score.review_counts[('partial', 'accepted')]} partial+accepted, "
                f"{score.review_counts[('partial', 'rejected')]} partial+rejected. "
                f"Agreement on supported/unsupported: {_fmt_ratio(agree, decided)}."
            )
        lines.append(
            f"Disease precision (study-population findings judged in the prediction set): "
            f"{_fmt_ratio(score.disease_hits, score.disease_preds)}."
        )
        if score.no_target_cells:
            lines.append(
                f"{score.no_target_cells} `no_protein_target` cells are kept out of the UniProt scores."
            )
        lines.append("")

    score_a = scores["A"]
    lines.extend(
        [
            "## Second paper",
            "",
            "Share of agent target cells with at least two supporting papers "
            "(supported, not a review). Corroborate records add papers and never add cells.",
            "",
            f"Before corroboration: {_fmt_ratio(score_a.papers_before, score_a.cells_before)}. "
            f"After: {_fmt_ratio(score_a.papers_after, score_a.cells_after)}.",
            "",
            "## In our table, not confirmed",
            "",
            "Gold targets the approach did not find on an entity where it found something else.",
            "",
        ]
    )
    for name in APPROACHES:
        missed = _not_confirmed(scores[name], gold_by_id)
        lines.append(f"### {labels[name]}")
        lines.append("")
        if not missed:
            lines.append("None.")
        else:
            for entity_id, accessions in missed:
                lines.append(f"- `{entity_id}`: {', '.join(accessions)}")
        lines.append("")

    lines.extend(["## Per entity", ""])
    header = "| Entity | Gold |"
    separator = "| --- | --- |"
    for name in APPROACHES:
        header += f" {labels[name]} status | {labels[name]} predicted |"
        separator += " --- | --- |"
    lines.append(header)
    lines.append(separator)
    for entity in gold:
        gold_ids = ";".join(entity.known_uniprot) or "—"
        row = f"| {_cell(entity.entity_id)} | {_cell(gold_ids)} |"
        for name in APPROACHES:
            score = scores[name]
            status = entity_status(
                entity.known_uniprot,
                score.predicted.get(entity.entity_id),
                entity.entity_id in score.ran,
            )
            predicted = ";".join(sorted(score.predicted.get(entity.entity_id, set()))) or "—"
            row += f" {status} | {_cell(predicted)} |"
        lines.append(row)
    if notes:
        lines.extend(["", "## Notes", ""])
        for note in notes:
            lines.append(f"- {note}")
    lines.append("")
    return "\n".join(lines)


def score_directory(root: Path, partial: bool = False) -> str:
    gold = load_eval_set(root / "eval" / "eval_set.csv")
    findings = load_findings(root / "findings.jsonl")
    runs = load_runs(root / "runs")
    l0 = load_l0(root / "baselines" / "l0.jsonl")
    manual = load_manual(root / "eval" / "manual.csv")
    return render_metrics(gold, findings, runs, l0, manual, partial=partial)


def write_metrics(root: Path, partial: bool = False) -> str:
    markdown = score_directory(root, partial=partial)
    dest = root / "eval" / "metrics.md"
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(markdown, encoding="utf-8")
    return markdown
