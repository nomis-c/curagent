"""The commands. `curagent fill --mode agent|pipeline` fills the empty cells of a table."""

import argparse
import sys
from pathlib import Path

from curagent.baselines import run_l0
from curagent.config import config
from curagent.entities import load_entities, search_names
from curagent.evaluate import load_eval_set, load_source_table, select_entities, write_eval_set, write_metrics
from curagent.files import usecase_dir
from curagent.fill import MODES, WORKERS, Report, batch, fill, judge_open, select
from curagent.literature import accept_hit, query_slug, search_papers
from curagent.llm import LLMError
from curagent.schema import Entity
from curagent.store import load_l0
from curagent.table import table_name, write_tables
from curagent.usecase import UseCase
from curagent.usecases import get as get_usecase

MAX_SYNONYM_QUERIES = 5
_COMMANDS = {"fill", "export", "judge", "l0", "eval-set", "eval"}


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


def _table(args, uc: UseCase) -> Path:
    return resolve_table(args.table) if args.table else uc.table()


def _ids(text: str) -> list[str]:
    return [item.strip() for item in (text or "").split(",") if item.strip()]


def _selected(args, uc: UseCase) -> list[Entity]:
    ids = _ids(args.ids)
    if args.eval:
        ids += [entity.entity_id for entity in load_eval_set(_root(args) / "eval" / "eval_set.csv")]
    return select(load_entities(_table(args, uc)), ids=ids or None, everything=args.all, n=args.n)


def _finish(report: Report, what: str) -> int:
    print(f"{what}: {len(report.done)} done, {len(report.skipped)} already there, {len(report.failed)} failed")
    for entity_id, error in report.failed.items():
        print(f"failed: {entity_id}  {error}", file=sys.stderr)
    return 1 if report.failed else 0


def _write(table: Path, root: Path, only: str | None = None) -> None:
    for name, result in write_tables(table, root, only).items():
        cells = len({(line["Row"], line["Column"]) for line in result.evidence if line["Origin"] != "lookup"})
        print(f"{config.result_dir / name / table.name}  {cells} cells from papers, {len(result.to_check)} lines to check")


def cmd_fill(args) -> int:
    """Run one mode, then write its table."""

    uc = get_usecase(args.usecase)
    root = _root(args)
    entities = _selected(args, uc)
    print(f"{args.mode}: {len(entities)} {uc.entity_short}s", flush=True)
    report = fill(
        args.mode, entities, uc, root, workers=args.workers, redo=args.redo, use_cache=not args.fresh,
        n_papers=args.papers, max_steps=args.steps,
    )
    code = _finish(report, args.mode)
    _write(_table(args, uc), root, only=table_name(args.mode))
    return code


def cmd_export(args) -> None:
    _write(_table(args, get_usecase(args.usecase)), _root(args))


def cmd_judge(args) -> int:
    judged, waiting = judge_open(get_usecase(args.usecase), _root(args), args.workers, print, redo=args.redo)
    print(f"judged {judged} of {waiting} open findings")
    return 0 if judged == waiting else 1


def cmd_l0(args) -> int:
    """Ask the plain model without tools and check the papers it cites."""

    uc = get_usecase(args.usecase)
    root = _root(args)
    there = set() if args.redo else set(load_l0(root / "baselines" / "l0.jsonl"))
    entities = _selected(args, uc)
    report = Report(skipped=[entity.entity_id for entity in entities if entity.entity_id in there])
    todo = [entity for entity in entities if entity.entity_id not in there]
    batch(todo, lambda entity: run_l0(entity, uc, root, print), report, args.workers)
    return _finish(report, "l0")


def cmd_eval_set(args) -> None:
    entities = load_source_table(_table(args, get_usecase(args.usecase)))
    chosen = select_entities(entities, n=None if args.all else args.n, ids=_ids(args.ids) or None)
    dest = Path(args.output) if args.output else _root(args) / "eval" / "eval_set.csv"
    write_eval_set(dest, chosen)
    with_target = sum(1 for entity in chosen if entity.known_uniprot)
    noun = "entity" if len(chosen) == 1 else "entities"
    print(f"wrote {len(chosen)} {noun} ({with_target} with a gold target) to {dest}")


def cmd_eval(args) -> None:
    markdown = write_metrics(_root(args), partial=args.partial)
    print(markdown, end="" if markdown.endswith("\n") else "\n")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="curagent",
        description="Fill the empty cells of a table from papers, with a sentence as evidence for each value.",
        epilog="`curagent TABLE [--limit N]` only stores papers for each entity. "
        "`streamlit run app.py --server.address localhost` opens the review screen.",
    )
    parser.add_argument("--usecase", default=None, help="tracers (default) or drugs")
    parser.add_argument("--root", default=None, help="folder for runs and findings (default data/<usecase>)")
    sub = parser.add_subparsers(dest="command", required=True)

    def command(name: str, function, text: str) -> argparse.ArgumentParser:
        added = sub.add_parser(name, help=text, description=text)
        added.set_defaults(func=function)
        return added

    def table_option(to: argparse.ArgumentParser) -> None:
        to.add_argument("--table", default=None, help="CSV path or a name under resources/ (default: the table of the use case)")

    def selection(to: argparse.ArgumentParser) -> None:
        to.add_argument("--ids", default="", help="comma-separated entity ids, in this order")
        to.add_argument("--eval", action="store_true", help="the entities of eval/eval_set.csv")
        to.add_argument("--all", action="store_true", help="every entity, also those without a gap")
        to.add_argument("-n", type=int, default=None, help="only the first N")
        to.add_argument("--redo", action="store_true", help="also run entities that are already done")
        to.add_argument("--workers", type=int, default=WORKERS, help=f"entities at the same time (default {WORKERS})")

    one = command("fill", cmd_fill, "Search papers for each entity without a target or disease and write the table.")
    one.add_argument("--mode", choices=MODES, default="agent",
                     help="agent: the model searches and reads by itself. pipeline: the route is fixed in code")
    table_option(one)
    selection(one)
    one.add_argument("--fresh", action="store_true", help="ask the model again instead of using stored replies")
    one.add_argument("--papers", type=int, default=None, help="papers per entity in mode pipeline (default 5)")
    one.add_argument("--steps", type=int, default=None, help="tool calls per entity in mode agent (default 40)")

    one = command("export", cmd_export, "Write the unreviewed tables and the reviewed table again.")
    table_option(one)

    one = command("judge", cmd_judge, "Judge findings that have no verdict yet, for example after a failed call.")
    one.add_argument("--redo", action="store_true", help="also findings that another model judged, after a change of JUDGE_MODEL")
    one.add_argument("--workers", type=int, default=WORKERS)

    one = command("l0", cmd_l0, "Baseline: ask the plain model without tools and check the papers it cites.")
    table_option(one)
    selection(one)

    one = command("eval-set", cmd_eval_set, "Write eval/eval_set.csv from a table.")
    table_option(one)
    one.add_argument("-n", type=int, default=25, help="sample size (default 25)")
    one.add_argument("--all", action="store_true", help="keep every entity in the table")
    one.add_argument("--ids", default="", help="comma-separated entity ids, in this order")
    one.add_argument("-o", "--output", default=None)

    one = command("eval", cmd_eval, "Compare agent, pipeline, plain model and manual work, and write eval/metrics.md.")
    one.add_argument("--partial", action="store_true", help="count judge verdict partial as a prediction")
    return parser


def _is_command(argv: list[str]) -> bool:
    if not argv or argv[0] in {"-h", "--help"}:
        return True
    for arg in argv:
        if arg in _COMMANDS:
            return True
        if arg in {"--usecase", "--root"} or arg.startswith("--usecase=") or arg.startswith("--root="):
            return True
    return False


def _collect_main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(
        prog="curagent",
        description="Find and store papers for each entity in a table.",
    )
    parser.add_argument("table", help="Table name under resources/, or a path to a CSV")
    parser.add_argument("--limit", type=int, default=10, help="Papers to store per entity (max 20)")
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
    if _is_command(args):
        parser = build_parser()
        if not args:
            parser.print_help()
            return 0
        parsed = parser.parse_args(args)
        try:
            code = parsed.func(parsed)
        except (LLMError, OSError, ValueError) as exc:
            # A missing file or setting, an unknown ID, or a table that is open in Excel.
            print(exc, file=sys.stderr)
            return 1
        return 0 if code is None else code
    return _collect_main(args)


def _quote(name: str) -> str:
    return '"' + name.replace('"', "") + '"'


if __name__ == "__main__":
    sys.exit(main())
