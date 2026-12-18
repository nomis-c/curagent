"""Find and store papers for every tracer in a table."""

import argparse
import sys
from pathlib import Path

from curagent.config import config
from curagent.entities import load_entities, search_names
from curagent.literature import query_slug, search_papers, store_hit
from curagent.schema import Entity

MAX_SYNONYM_QUERIES = 5


def resolve_table(name: str) -> Path:
    """A path to an existing file is used as given. A bare name is looked up in `data/input`."""
    path = Path(name)
    if path.is_file():
        return path
    if "/" not in name and "\\" not in name:
        folder = config.data_dir / "input"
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
            if hit.pmcid in seen or len(saved) >= size:
                continue
            seen.add(hit.pmcid)
            pmcid, error = store_hit(folder, hit)
            if error is not None:
                skipped.append({"pmcid": pmcid, "error": error})
                continue
            saved.append(pmcid)
    return {"saved": saved, "skipped": skipped, "queries": queries}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Find and store papers for each tracer in a table."
    )
    parser.add_argument("table", help="Table name under data/input, or a path to a CSV")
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


def _quote(name: str) -> str:
    return '"' + name.replace('"', "") + '"'


if __name__ == "__main__":
    sys.exit(main())
