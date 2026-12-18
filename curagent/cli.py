"""Find papers for a tracer table, and run the evaluation commands."""

import argparse
import sys
from pathlib import Path

from curagent.config import config
from curagent.entities import load_entities, search_names
from curagent.evaluate import load_source_table, select_entities, write_eval_set, write_metrics
from curagent.files import usecase_dir
from curagent.fill import fill_table
from curagent.literature import accept_hit, query_slug, search_papers
from curagent.context import ContextError
from curagent.llm import LLMError
from curagent.schema import Entity, QueryPaper
from curagent.store import export_accepted
from curagent.verify import verify_paper, write_verifications

MAX_SYNONYM_QUERIES = 5
_EVAL_COMMANDS = {"eval-set", "eval", "export", "verify", "fill"}


def resolve_table(name: str) -> Path:
    """A path to an existing file is used as given. A bare name is looked up in `resources/`."""
    path = Path(name)
    if path.is_file():
        return path
    if "/" not in name and "\\" not in name:
        for folder in (config.input_dir, config.input_dir.parent / "input", config.data_dir / "input"):
            direct = folder / name
            if direct.is_file():
                return direct
            if not name.lower().endswith(".csv"):
                with_suffix = folder / f"{name}.csv"
                if with_suffix.is_file():
                    return with_suffix
    raise FileNotFoundError(f"No table named {name}")


def collect_table(table: str, limit: int = 10) -> dict[str, dict]:
    """Load a table, search each tracer, and store the papers."""
    entities = load_entities(resolve_table(table))
    return {entity_id: collect_entity(entity, limit=limit) for entity_id, entity in entities.items()}


def collect_entity(entity: Entity, limit: int = 10) -> dict:
    """Search the tracer ID, then synonyms until `limit` papers are stored."""
    names = search_names(entity)
    folder = query_slug(entity.entity_id)
    size = max(1, min(int(limit), config.SEARCH_LIMIT))
    saved: list[str] = []
    skipped: list[dict[str, str]] = []
    seen: set[str] = set()
    queries = 0
    synonym_queries = 0
    for index, name in enumerate(names):
        if len(saved) >= size:
            break
        if index > 0:
            if synonym_queries >= MAX_SYNONYM_QUERIES:
                break
            synonym_queries += 1
        queries += 1
        for hit in search_papers(_quote(name), limit=size):
            accept_hit(folder, hit, saved, skipped, seen, limit=size, remember_failures=True)
    return {"saved": saved, "skipped": skipped, "queries": queries}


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


def cmd_fill(args) -> int:
    """Fill answer cells of the input table from stored papers."""

    table = resolve_table(args.table)
    dest = Path(args.output) if args.output else config.result_dir / "filled.csv"
    print(f"fill {table} -> {dest}", flush=True)
    try:
        counts = fill_table(table, dest, limit=args.limit, n=args.n)
    except (FileNotFoundError, ValueError, LLMError) as exc:
        print(exc, file=sys.stderr)
        return 1
    print(
        f"filled {counts['rows']} rows for {counts['entities']} entities "
        f"({counts['with_target']} with a target, {counts['with_disease']} with a disease) to {dest}"
    )
    return 0


def cmd_verify(args) -> int:
    """Judge claims from excerpts around the tracer. One paper unless --limit says otherwise."""

    names = [args.entity]
    if args.table:
        entities = load_entities(Path(args.table))
        found = entities.get(args.entity)
        if found is None:
            print(f"unknown entity id: {args.entity}", file=sys.stderr)
            return 1
        names = [found.entity_id, *found.synonyms]
    folder = config.queries_dir / query_slug(args.entity)
    paths = sorted(folder.glob("*.json"))
    if not paths:
        print(f"no stored papers for {args.entity} in {folder}", file=sys.stderr)
        return 1
    chosen = paths[: max(1, args.limit)]
    records = []
    try:
        for path in chosen:
            paper = QueryPaper.model_validate_json(path.read_text(encoding="utf-8"))
            records.extend(verify_paper(args.entity, names, paper))
    except (LLMError, ContextError) as exc:
        print(exc, file=sys.stderr)
        return 1
    dest = Path(args.output) if args.output else _root(args) / "verification.jsonl"
    added = write_verifications(dest, records)
    for record in records:
        judgement = record.judgement
        print(
            f"{record.pmcid}  {record.kind}  {record.name}  {judgement.verdict}  {judgement.reason}"
        )
    print(f"wrote {added} verified claims to {dest}")
    return 0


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

    verify = sub.add_parser(
        "verify",
        help="judge claims from excerpts around the tracer, without UniProt or MONDO lookups",
    )
    verify.add_argument("--entity", required=True, help="tracer or drug id, as stored by the paper search")
    verify.add_argument("--table", default=None, help="source CSV, used only for name variants")
    verify.add_argument("--limit", type=int, default=1, help="papers to verify (default 1)")
    verify.add_argument("-o", "--output", default=None)
    verify.set_defaults(func=cmd_verify)

    fill = sub.add_parser("fill", help="fill the input table from stored papers")
    fill.add_argument(
        "--table",
        default="10_diseases_expanded",
        help="CSV path, or a name under resources/ (default 10_diseases_expanded)",
    )
    fill.add_argument("--limit", type=int, default=3, help="stored papers to read per entity (default 3)")
    fill.add_argument("-n", type=int, default=None, help="fill only the first N entities")
    fill.add_argument("-o", "--output", default=None)
    fill.set_defaults(func=cmd_fill)
    return parser


def _is_eval(argv: list[str]) -> bool:
    for arg in argv:
        if arg in _EVAL_COMMANDS:
            return True
        if arg in {"--usecase", "--root"} or arg.startswith("--usecase=") or arg.startswith("--root="):
            return True
    return False


def _collect_main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(
        prog="curagent",
        description="Find and store papers for each tracer in a table. Evaluation commands: eval-set, eval, export, verify, fill.",
    )
    parser.add_argument("table", help="Table name under input/, or a path to a CSV")
    parser.add_argument("--limit", type=int, default=10, help="Papers to store per tracer (max 20)")
    args = parser.parse_args(argv)
    try:
        results = collect_table(args.table, limit=args.limit)
    except FileNotFoundError as exc:
        print(exc, file=sys.stderr)
        return 1
    total_saved = 0
    total_skipped = 0
    for entity_id, result in results.items():
        saved = len(result["saved"])
        skipped = len(result["skipped"])
        total_saved += saved
        total_skipped += skipped
        print(f"{entity_id}  saved {saved}  skipped {skipped}  queries {result['queries']}")
    print(f"{len(results)} tracers  saved {total_saved}  skipped {total_skipped}")
    return 0


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else list(argv)
    if _is_eval(args):
        parsed = build_parser().parse_args(args)
        code = parsed.func(parsed)
        return 0 if code is None else code
    return _collect_main(args)


def _quote(name: str) -> str:
    return '"' + name.replace('"', "") + '"'


if __name__ == "__main__":
    sys.exit(main())
