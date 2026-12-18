"""Command line for the evaluation slice: eval-set, eval, export."""

import argparse
from pathlib import Path

from curagent.evaluate import load_source_table, select_entities, write_eval_set, write_metrics
from curagent.files import usecase_dir
from curagent.store import export_accepted


def _root(args) -> Path:
    if args.root:
        return Path(args.root)
    return usecase_dir(args.usecase)


def cmd_eval_set(args) -> None:
    entities = load_source_table(Path(args.table))
    ids = [item.strip() for item in (args.ids or "").split(",") if item.strip()] or None
    chosen = select_entities(entities, n=None if args.all else args.n, ids=ids)
    dest = Path(args.output) if args.output else _root(args) / "eval" / "eval_set.csv"
    write_eval_set(dest, chosen)
    with_target = sum(1 for entity in chosen if entity.known_uniprot)
    noun = "entity" if len(chosen) == 1 else "entities"
    print(f"wrote {len(chosen)} {noun} ({with_target} with a gold target) to {dest}")


def cmd_eval(args) -> None:
    markdown = write_metrics(_root(args), partial=args.partial)
    print(markdown, end="" if markdown.endswith("\n") else "\n")


def cmd_export(args) -> None:
    root = _root(args)
    dest = Path(args.output) if args.output else root / "accepted.csv"
    rows = export_accepted(root / "findings.jsonl", dest)
    print(f"wrote {len(rows)} accepted cells to {dest}")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="curagent")
    parser.add_argument("--usecase", default=None, help="use case folder under data/ (default tracers)")
    parser.add_argument("--root", default=None, help="use-case directory, overrides --usecase")
    sub = parser.add_subparsers(dest="command", required=True)

    eval_set = sub.add_parser("eval-set", help="write eval/eval_set.csv from a tracer or drug table")
    eval_set.add_argument("--table", required=True, help="source CSV (Tracer_ID or Drug_ID)")
    eval_set.add_argument("-n", type=int, default=25, help="sample size (default 25)")
    eval_set.add_argument("--all", action="store_true", help="keep every entity in the table")
    eval_set.add_argument("--ids", default="", help="comma-separated entity ids, in this order")
    eval_set.add_argument("-o", "--output", default=None)
    eval_set.set_defaults(func=cmd_eval_set)

    evaluate = sub.add_parser("eval", help="score A, L1, L0, and M and write eval/metrics.md")
    evaluate.add_argument("--partial", action="store_true", help="count judge verdict partial as a prediction")
    evaluate.set_defaults(func=cmd_eval)

    export = sub.add_parser("export", help="write accepted cells that fill a column to accepted.csv")
    export.add_argument("-o", "--output", default=None)
    export.set_defaults(func=cmd_export)
    return parser


def main(argv: list[str] | None = None) -> None:
    parser = build_parser()
    args = parser.parse_args(argv)
    args.func(args)


if __name__ == "__main__":
    main()
