"""Train the small judge and write metrics. Eval tracers are held out."""

from __future__ import annotations

import argparse
import json
from collections import Counter
from pathlib import Path

from curagent.entities import load_entities
from curagent.judge_data import (
    build_examples,
    eval_holdout_ids,
    examples_from_findings,
    load_name_map,
)
from curagent.judge_model import LABELS, JudgeModel


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="curagent.train_judge")
    parser.add_argument("--table", required=True)
    parser.add_argument("--queries", required=True)
    parser.add_argument("--out", required=True)
    parser.add_argument("--findings", default="")
    parser.add_argument("--epochs", type=int, default=8)
    args = parser.parse_args(argv)

    table = Path(args.table)
    queries = Path(args.queries)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)

    holdout = set(eval_holdout_ids(table))
    entities = load_entities(table)
    accessions = sorted({uid for entity in entities.values() for uid in entity.known_uniprot})
    name_map = load_name_map(accessions, out / "uniprot")
    train, held_weak, holdout_papers = build_examples(table, queries, name_map, holdout)
    findings = examples_from_findings(Path(args.findings)) if args.findings else []

    (out / "holdout_ids.json").write_text(json.dumps(sorted(holdout), indent=2), encoding="utf-8")
    _write_jsonl(out / "train.jsonl", train)
    _write_jsonl(out / "eval_weak.jsonl", held_weak)
    _write_jsonl(out / "eval_findings.jsonl", findings)

    if not train:
        raise SystemExit("no training examples")

    model = JudgeModel()
    history = model.fit(train, epochs=args.epochs)
    model.save(out / "model.json")

    report = {
        "train_n": len(train),
        "train_labels": dict(Counter(row["verdict"] for row in train)),
        "holdout_ids": sorted(holdout),
        "holdout_papers": len(holdout_papers),
        "epochs": args.epochs,
        "loss": history,
        "eval_weak": score(model, held_weak),
        "eval_findings": score(model, findings),
        "majority_weak": _majority(held_weak),
        "majority_findings": _majority(findings),
    }
    (out / "metrics.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    (out / "metrics.md").write_text(_markdown(report), encoding="utf-8")
    print(_markdown(report), end="")
    return 0


def score(model: JudgeModel, rows: list[dict]) -> dict:
    if not rows:
        return {"n": 0}
    confusion = {gold: {pred: 0 for pred in LABELS} for gold in LABELS}
    correct = 0
    for row in rows:
        pred = model.predict(row["entity_id"], row["kind"], row["name"], row["claim"], row["text"])
        confusion[row["verdict"]][pred["verdict"]] += 1
        if pred["verdict"] == row["verdict"]:
            correct += 1
    per_label = {}
    for label in LABELS:
        tp = confusion[label][label]
        fp = sum(confusion[gold][label] for gold in LABELS if gold != label)
        fn = sum(confusion[label][pred] for pred in LABELS if pred != label)
        precision = tp / (tp + fp) if tp + fp else 0.0
        recall = tp / (tp + fn) if tp + fn else 0.0
        f1 = 2 * precision * recall / (precision + recall) if precision + recall else 0.0
        per_label[label] = {"precision": precision, "recall": recall, "f1": f1, "support": tp + fn}
    return {
        "n": len(rows),
        "accuracy": correct / len(rows),
        "macro_f1": sum(item["f1"] for item in per_label.values()) / len(LABELS),
        "labels": dict(Counter(row["verdict"] for row in rows)),
        "per_label": per_label,
        "confusion": confusion,
    }


def _majority(rows: list[dict]) -> dict:
    if not rows:
        return {"n": 0}
    label, count = Counter(row["verdict"] for row in rows).most_common(1)[0]
    return {"n": len(rows), "label": label, "accuracy": count / len(rows)}


def _write_jsonl(path: Path, rows: list[dict]) -> None:
    path.write_text("".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows), encoding="utf-8")


def _markdown(report: dict) -> str:
    weak = report["eval_weak"]
    findings = report["eval_findings"]
    lines = [
        "# Small judge",
        "",
        f"Train examples: {report['train_n']} {report['train_labels']}",
        f"Held-out tracers: {len(report['holdout_ids'])}",
        f"Held-out papers kept out of training: {report['holdout_papers']}",
        f"Final train loss: {report['loss'][-1]:.4f}" if report["loss"] else "Final train loss: —",
        "",
        "## Held-out weak labels",
        _score_line(weak, report["majority_weak"]),
        "",
        "## Held-out aicer findings",
        _score_line(findings, report["majority_findings"]),
        "",
    ]
    return "\n".join(lines)


def _score_line(score_row: dict, majority: dict) -> str:
    if not score_row.get("n"):
        return "No examples."
    return (
        f"n={score_row['n']} accuracy={score_row['accuracy']:.3f} "
        f"macro_f1={score_row['macro_f1']:.3f} "
        f"majority={majority.get('accuracy', 0):.3f} ({majority.get('label', '')})"
    )


if __name__ == "__main__":
    raise SystemExit(main())
