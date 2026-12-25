"""Eval set and the metrics report (schema step 11)."""

from __future__ import annotations

import csv
import hashlib
import os
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path

from curagent.entities import load_entities
from curagent.schema import L0Result
from curagent.lookups import name_key
from curagent.store import Run, load_findings, load_l0, load_runs, newest_runs

APPROACHES = ("A", "L1", "L0", "M")
LABELS = {"A": "A agent", "L1": "L1 pipeline", "L0": "L0 plain LLM", "M": "M manual"}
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


def _add_unique(values: list[str], item: str) -> None:
    """Keep the first spelling. A later cell that only differs by case is the same value."""

    marker = item.casefold()
    if marker and all(value.casefold() != marker for value in values):
        values.append(item)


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
    if "Tracer_ID" in fieldnames or "Drug_ID" in fieldnames:
        return [
            GoldEntity(
                entity_id=entity.entity_id,
                type=entity.type,
                known_uniprot=list(entity.known_uniprot),
                known_diseases=list(entity.known_diseases),
            )
            for entity in load_entities(path).values()
        ]
    id_names = tuple(name for name in ("entity_id", "tracer_id") if name in fieldnames)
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
            _add_unique(entity.known_uniprot, accession)
        # One source row is one indication. A disease name may itself contain ";".
        # The eval-set cell is the place that joins diseases with ";".
        if (row.get("Disease name") or "").strip():
            diseases = [row["Disease name"].strip()]
        else:
            diseases = _split_cell(row.get("known_diseases") or "")
        for disease in diseases:
            _add_unique(entity.known_diseases, disease)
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
        raise FileNotFoundError(f"No eval set at {path}. `curagent eval-set` writes one.")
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


def _entity_status(reference: list[str], predicted: set[str] | None, ran: bool) -> str:
    if not ran:
        return "not run"
    predicted = predicted or set()
    reference_ids = set(reference)
    if not reference_ids and predicted:
        return "new"
    if not predicted:
        return "none"
    overlap = predicted & reference_ids
    if not overlap:
        return "conflict"
    if predicted <= reference_ids:
        return "correct"
    return "partly"


def _accepted_verdicts(partial: bool) -> set[str]:
    return {"supported", "partial"} if partial else {"supported"}


def _judged_target_cell(record) -> bool:
    finding = record.finding
    judgement = record.judgement
    return bool(
        finding.kind == "target"
        and record.fills_cell
        and finding.uniprot
        and judgement is not None
        and judgement.verdict in JUDGED
    )


def _is_prediction(record, verdicts: set[str]) -> bool:
    return _judged_target_cell(record) and record.judgement.verdict in verdicts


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


@dataclass
class Predictions:
    ran: set[str] = field(default_factory=set)
    ids: dict[str, set[str]] = field(default_factory=lambda: defaultdict(set))


@dataclass
class Rates:
    gold_hits: int = 0
    gold_total: int = 0
    pred_hits: int = 0
    pred_total: int = 0
    covered: int = 0
    scored_entities: int = 0


@dataclass
class Checked:
    papers_seen: int = 0
    papers_not_naming: int = 0
    check_accepted: int = 0
    check_rejected: int = 0
    traps: int = 0
    claims_supported: int = 0
    claims_judged: int = 0
    no_target_cells: int = 0
    judge_counts: dict[str, int] = field(
        default_factory=lambda: {"supported": 0, "partial": 0, "unsupported": 0}
    )
    review_counts: dict[tuple[str, str], int] = field(default_factory=lambda: defaultdict(int))
    review_seconds: float = 0.0
    review_timed: bool = False
    prompt_tokens: int = 0
    completion_tokens: int = 0
    disease_hits: int = 0
    disease_preds: int = 0
    disease_records: list = field(default_factory=list)


@dataclass
class Plain:
    papers_seen: int = 0
    papers_not_naming: int = 0
    claims_supported: int = 0
    claims_judged: int = 0
    verdicts: dict[str, int] = field(default_factory=lambda: defaultdict(int))


def _rates(pred: Predictions, gold_by_id: dict[str, GoldEntity]) -> Rates:
    rates = Rates()
    for entity_id in pred.ran:
        gold = gold_by_id.get(entity_id)
        if gold is None or not gold.known_uniprot:
            continue
        predicted = pred.ids.get(entity_id, set())
        rates.scored_entities += 1
        rates.gold_total += len(gold.known_uniprot)
        rates.pred_total += len(predicted)
        hits = len(set(gold.known_uniprot) & predicted)
        rates.gold_hits += hits
        rates.pred_hits += hits
        if predicted:
            rates.covered += 1
    return rates


def _not_confirmed(pred: Predictions, gold_by_id: dict[str, GoldEntity]) -> list[tuple[str, list[str]]]:
    missed = []
    for entity_id in pred.ran:
        gold = gold_by_id.get(entity_id)
        if gold is None or not gold.known_uniprot:
            continue
        predicted = pred.ids.get(entity_id, set())
        if not predicted:
            continue
        absent = [accession for accession in gold.known_uniprot if accession not in predicted]
        if absent:
            missed.append((entity_id, absent))
    return missed


def _mode_of(runs: list[Run]) -> dict[str, str]:
    return {run.run_id: run.mode for run in runs if run.run_id}


def _predict_checked(runs: list[Run], findings, verdicts: set[str], gold_ids: set[str]) -> dict[str, Predictions]:
    predictions = {name: Predictions() for name in ("A", "L1")}
    for run in runs:
        approach = {"agent": "A", "pipeline": "L1"}.get(run.mode)
        if approach is None or run.entity_id not in gold_ids:
            continue
        predictions[approach].ran.add(run.entity_id)
    mode_of = _mode_of(runs)
    for record in findings:
        if record.entity_id not in gold_ids:
            continue
        approach = {"agent": "A", "pipeline": "L1"}.get(mode_of.get(record.run_id, ""))
        if approach is None or not _is_prediction(record, verdicts):
            continue
        predictions[approach].ids[record.entity_id].add(record.finding.uniprot)
    return predictions


def _checked_columns(
    runs: list[Run], findings, verdicts: set[str], gold_ids: set[str]
) -> tuple[dict[str, Checked], list[str]]:
    checked = {name: Checked() for name in ("A", "L1")}
    for run in runs:
        approach = {"agent": "A", "pipeline": "L1"}.get(run.mode)
        if approach is None or run.entity_id not in gold_ids:
            continue
        column = checked[approach]
        column.prompt_tokens += run.prompt_tokens
        column.completion_tokens += run.completion_tokens
        for call in run.record_findings:
            column.papers_seen += 1
            if call.status == "rejected":
                column.check_rejected += 1
                if call.does_not_name:
                    column.papers_not_naming += 1
    mode_of = _mode_of(runs)
    orphans = []
    for record in findings:
        if record.entity_id not in gold_ids:
            continue
        mode = mode_of.get(record.run_id)
        if mode is None:
            orphans.append(record.id)
            continue
        approach = {"agent": "A", "pipeline": "L1"}.get(mode)
        if approach is None:
            continue
        column = checked[approach]
        finding = record.finding
        column.check_accepted += 1
        if record.review_seconds is not None and record.review in ("accepted", "rejected"):
            column.review_seconds += record.review_seconds
            column.review_timed = True
        if finding.kind == "target" and finding.protein_role in TRAP_PROTEIN_ROLES:
            column.traps += 1
        if finding.kind == "disease" and finding.disease_role in TRAP_DISEASE_ROLES:
            column.traps += 1
        if finding.kind == "target" and finding.relation == "no_protein_target" and record.fills_cell:
            if record.judgement is not None and record.judgement.verdict in verdicts:
                column.no_target_cells += 1
        if record.judgement is not None and record.judgement.verdict in column.judge_counts:
            column.judge_counts[record.judgement.verdict] += 1
            if record.review in ("accepted", "rejected"):
                column.review_counts[(record.judgement.verdict, record.review)] += 1
        if _judged_target_cell(record):
            column.claims_judged += 1
            if record.judgement.verdict == "supported":
                column.claims_supported += 1
        if (
            finding.kind == "disease"
            and record.fills_cell
            and record.judgement is not None
            and record.judgement.verdict in verdicts
        ):
            column.disease_records.append(record)
    notes = []
    if orphans:
        notes.append("Findings with no run trace were left out of A and L1: " + ", ".join(orphans))
    return checked, notes


def _count_diseases(checked: dict[str, Checked], gold_by_id: dict[str, GoldEntity]) -> None:
    for column in checked.values():
        for record in column.disease_records:
            gold = gold_by_id.get(record.entity_id)
            if gold is None:
                continue
            column.disease_preds += 1
            names = {name_key(name) for name in gold.known_diseases}
            label = record.disease_label or record.finding.disease_name or ""
            candidates = {name_key(label)} if label else set()
            candidates.update(name_key(name) for name in record.disease_synonyms)
            if names & candidates:
                column.disease_hits += 1


def _l0_score(l0: dict[str, L0Result], gold_ids: set[str]) -> tuple[Predictions, Plain]:
    pred = Predictions()
    plain = Plain()
    for entity_id, result in l0.items():
        if entity_id not in gold_ids:
            continue
        pred.ran.add(entity_id)
        for claim in result.claims:
            plain.verdicts[claim.verdict] += 1
            for citation in claim.citations:
                if not citation.exists:
                    continue
                plain.papers_seen += 1
                if not citation.mentions_entity:
                    plain.papers_not_naming += 1
            if claim.kind != "target":
                continue
            pred.ids[entity_id].add(claim.uniprot or f"name:{claim.name}")
            if claim.verdict in JUDGED:
                plain.claims_judged += 1
                if claim.verdict == "supported":
                    plain.claims_supported += 1
    return pred, plain


def _manual_score(manual: list[ManualRow], gold_ids: set[str]) -> tuple[Predictions, float]:
    pred = Predictions()
    minutes = 0.0
    for row in manual:
        if row.entity_id not in gold_ids:
            continue
        pred.ran.add(row.entity_id)
        minutes += row.minutes
        if row.uniprot:
            pred.ids[row.entity_id].add(row.uniprot)
    return pred, minutes


def _second_paper(findings, runs: list[Run], gold_ids: set[str]) -> tuple[int, int, int]:
    mode_of = _mode_of(runs)
    agent: dict[tuple[str, str], set[str]] = defaultdict(set)
    corroborate: dict[tuple[str, str], set[str]] = defaultdict(set)
    for record in findings:
        finding = record.finding
        if finding.kind != "target" or not finding.uniprot or not record.fills_cell:
            continue
        if record.judgement is None or record.judgement.verdict != "supported":
            continue
        if finding.study_type == "review":
            continue
        if record.entity_id not in gold_ids:
            continue
        key = (record.entity_id, finding.uniprot)
        mode = mode_of.get(record.run_id)
        if mode == "agent":
            agent[key].add(record.pmcid)
        elif mode == "corroborate":
            corroborate[key].add(record.pmcid)
    before = 0
    after = 0
    for key, pmcids in agent.items():
        if len(pmcids) >= 2:
            before += 1
        if len(pmcids | corroborate.get(key, set())) >= 2:
            after += 1
    return before, after, len(agent)


def _metric_row(
    name: str,
    pred: Predictions,
    rates: Rates,
    *,
    papers_not_naming: int,
    papers_seen: int,
    claims_supported: int,
    claims_judged: int,
    traps: str,
    minutes: float | None,
    run_minutes: float | None = None,
    tokens: tuple[int, int] | None,
    prices: tuple[float, float] | None,
) -> str:
    per_cell = minutes / rates.pred_hits if minutes is not None and rates.pred_hits else None
    per_entity = minutes / len(pred.ran) if minutes is not None and pred.ran else None
    token_value = None
    euro_value = None
    if tokens is not None and pred.ran:
        prompt, completion = tokens
        token_value = (prompt + completion) / len(pred.ran)
        if prices is not None:
            euro_value = (
                prompt / 1_000_000 * prices[0] + completion / 1_000_000 * prices[1]
            ) / len(pred.ran)
    return (
        "| {approach} | {coverage} | {hit} | {precision} | {papers} | {claims} | {traps} | "
        "{per_cell} | {per_entity} | {run_minutes} | {tokens} | {euros} |"
    ).format(
        approach=LABELS[name],
        coverage=_fmt_ratio(rates.covered, rates.scored_entities),
        hit=_fmt_ratio(rates.gold_hits, rates.gold_total),
        precision=_fmt_ratio(rates.pred_hits, rates.pred_total),
        papers=_fmt_ratio(papers_not_naming, papers_seen),
        claims=_fmt_ratio(claims_supported, claims_judged),
        traps=traps,
        per_cell=_fmt_number(per_cell),
        per_entity=_fmt_number(per_entity),
        run_minutes=_fmt_number(run_minutes),
        tokens=_fmt_number(token_value, 0),
        euros=_fmt_number(euro_value, 4),
    )


def _run_minutes(runs: list[Run], approach: str, gold_ids: set[str]) -> float | None:
    """Mean time of a run. A replay from the cache takes seconds and says nothing about the time."""

    mode = {"A": "agent", "L1": "pipeline"}[approach]
    seconds = [r.seconds for r in runs if r.mode == mode and r.entity_id in gold_ids and r.seconds and not r.cached]
    return sum(seconds) / len(seconds) / 60 if seconds else None


def _render_metrics(
    gold: list[GoldEntity],
    findings,
    runs: list[Run],
    l0: dict[str, L0Result],
    manual: list[ManualRow],
    partial: bool = False,
    incomplete: list[str] | None = None,
) -> str:
    gold_by_id = {entity.entity_id: entity for entity in gold}
    gold_ids = set(gold_by_id)
    verdicts = _accepted_verdicts(partial)
    predictions = _predict_checked(runs, findings, verdicts, gold_ids)
    checked, notes = _checked_columns(runs, findings, verdicts, gold_ids)
    _count_diseases(checked, gold_by_id)
    predictions["L0"], plain = _l0_score(l0, gold_ids)
    predictions["M"], manual_minutes = _manual_score(manual, gold_ids)
    rates = {name: _rates(predictions[name], gold_by_id) for name in APPROACHES}
    prices = _prices()
    papers_before, papers_after, paper_cells = _second_paper(findings, runs, gold_ids)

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
        "| Approach | Coverage | Hit rate | Precision | Papers not naming entity | Claims supported | Traps | Person min / correct cell | Person min / entity | Run min / entity | Tokens / entity | EUR / entity |",
        "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    for name in ("A", "L1"):
        column = checked[name]
        pred = predictions[name]
        lines.append(
            _metric_row(
                name,
                pred,
                rates[name],
                papers_not_naming=column.papers_not_naming,
                papers_seen=column.papers_seen,
                claims_supported=column.claims_supported,
                claims_judged=column.claims_judged,
                traps=str(column.traps) if pred.ran else "—",
                minutes=(column.review_seconds / 60.0) if column.review_timed else None,
                run_minutes=_run_minutes(runs, name, gold_ids),
                tokens=(column.prompt_tokens, column.completion_tokens),
                prices=prices,
            )
        )
    lines.append(
        _metric_row(
            "L0",
            predictions["L0"],
            rates["L0"],
            papers_not_naming=plain.papers_not_naming,
            papers_seen=plain.papers_seen,
            claims_supported=plain.claims_supported,
            claims_judged=plain.claims_judged,
            traps="—",
            minutes=None,
            tokens=None,
            prices=prices,
        )
    )
    lines.append(
        _metric_row(
            "M",
            predictions["M"],
            rates["M"],
            papers_not_naming=0,
            papers_seen=0,
            claims_supported=0,
            claims_judged=0,
            traps="—",
            minutes=manual_minutes if predictions["M"].ran else None,
            tokens=None,
            prices=prices,
        )
    )

    lines.extend(["", "## L0 verdicts", ""])
    if plain.verdicts:
        lines.append("| Verdict | Claims |")
        lines.append("| --- | --- |")
        for verdict in ("supported", "partial", "unsupported", "invalid_id", "no_citation"):
            lines.append(f"| {verdict} | {plain.verdicts.get(verdict, 0)} |")
    else:
        lines.append("No L0 baseline has been written for this eval set.")

    lines.extend(["", "## Agent and pipeline details", ""])
    for name in ("A", "L1"):
        column = checked[name]
        lines.append(f"### {LABELS[name]}")
        lines.append("")
        lines.append(
            f"Check 1 accepted {column.check_accepted} findings and rejected {column.check_rejected} "
            f"`record_finding` calls."
        )
        counts = column.judge_counts
        lines.append(
            "Judge verdicts: "
            f"{counts['supported']} supported, {counts['partial']} partial, "
            f"{counts['unsupported']} unsupported."
        )
        reviewed = sum(column.review_counts.values())
        if reviewed == 0:
            lines.append("Judge vs curator: no reviewed findings yet.")
        else:
            agree = column.review_counts[("supported", "accepted")] + column.review_counts[
                ("unsupported", "rejected")
            ]
            decided = sum(
                column.review_counts[(verdict, review)]
                for verdict in ("supported", "unsupported")
                for review in ("accepted", "rejected")
            )
            lines.append(
                "Judge vs curator: "
                f"{column.review_counts[('supported', 'accepted')]} supported+accepted, "
                f"{column.review_counts[('supported', 'rejected')]} supported+rejected, "
                f"{column.review_counts[('unsupported', 'accepted')]} unsupported+accepted, "
                f"{column.review_counts[('unsupported', 'rejected')]} unsupported+rejected, "
                f"{column.review_counts[('partial', 'accepted')]} partial+accepted, "
                f"{column.review_counts[('partial', 'rejected')]} partial+rejected. "
                f"Agreement on supported/unsupported: {_fmt_ratio(agree, decided)}."
            )
        lines.append(
            f"Disease precision (study-population findings judged in the prediction set): "
            f"{_fmt_ratio(column.disease_hits, column.disease_preds)}."
        )
        if column.no_target_cells:
            lines.append(
                f"{column.no_target_cells} `no_protein_target` cells are kept out of the UniProt scores."
            )
        lines.append("")

    lines.extend(
        [
            "## Second paper",
            "",
            "Share of agent target cells with at least two supporting papers "
            "(supported, not a review). Corroborate records add papers and never add cells.",
            "",
            f"Before corroboration: {_fmt_ratio(papers_before, paper_cells)}. "
            f"After: {_fmt_ratio(papers_after, paper_cells)}.",
            "",
            "## In our table, not confirmed",
            "",
            "Gold targets the approach did not find on an entity where it found something else.",
            "",
        ]
    )
    for name in APPROACHES:
        missed = _not_confirmed(predictions[name], gold_by_id)
        lines.append(f"### {LABELS[name]}")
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
        header += f" {LABELS[name]} status | {LABELS[name]} predicted |"
        separator += " --- | --- |"
    lines.append(header)
    lines.append(separator)
    for entity in gold:
        reference_ids = ";".join(entity.known_uniprot) or "—"
        row = f"| {_cell(entity.entity_id)} | {_cell(reference_ids)} |"
        for name in APPROACHES:
            pred = predictions[name]
            status = _entity_status(
                entity.known_uniprot,
                pred.ids.get(entity.entity_id),
                entity.entity_id in pred.ran,
            )
            predicted = ";".join(sorted(pred.ids.get(entity.entity_id, set()))) or "—"
            row += f" {status} | {_cell(predicted)} |"
        lines.append(row)
    if incomplete:
        notes.append("No completed run, so not counted: " + ", ".join(incomplete))
    if notes:
        lines.extend(["", "## Notes", ""])
        for note in notes:
            lines.append(f"- {note}")
    lines.append("")
    return "\n".join(lines)


def _score_directory(root: Path, partial: bool = False) -> str:
    gold = load_eval_set(root / "eval" / "eval_set.csv")
    findings = load_findings(root / "findings.jsonl")
    all_runs = load_runs(root / "runs")
    runs = newest_runs(all_runs)
    counting = {run.run_id for run in runs}
    replaced = {run.run_id for run in all_runs} - counting
    findings = [record for record in findings if record.run_id not in replaced]
    completed = {(run.entity_id, run.mode) for run in runs}
    ids = {entity.entity_id for entity in gold}
    failed = {(r.entity_id, r.mode) for r in all_runs if r.entity_id in ids} - completed
    incomplete = [f"{entity_id} ({mode})" for entity_id, mode in sorted(failed)]
    l0 = load_l0(root / "baselines" / "l0.jsonl")
    manual = load_manual(root / "eval" / "manual.csv")
    return _render_metrics(gold, findings, runs, l0, manual, partial=partial, incomplete=incomplete)


def write_metrics(root: Path, partial: bool = False) -> str:
    markdown = _score_directory(root, partial=partial)
    dest = root / "eval" / "metrics.md"
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(markdown, encoding="utf-8")
    return markdown
