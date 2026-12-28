"""Europe PMC search and full-text fetch.

`collect` writes one JSON per paper into `data/queries/<query>/` (title, abstract,
full text). The same paper is also stored at `data/papers/{pmcid}.json` for the
rest of the pipeline.
"""

import json
import re

from curagent.assemble import clean_text, digits, full_text, section_text, year
from curagent.config import config
from curagent.http import HTTPError, atomic_write, get
from curagent.olostep import paper_from_pmc
from curagent.parse_bioc import parse_bioc
from curagent.parse_jats import parse_jats
from curagent.schema import Paper, PaperHit, QueryPaper, Sentence

SEARCH_URL = "https://www.ebi.ac.uk/europepmc/webservices/rest/search"
BIOC_URL = "https://www.ncbi.nlm.nih.gov/research/bionlp/RESTful/pmcoa.cgi/BioC_json/{pmcid}/unicode"
XML_URL = "https://www.ebi.ac.uk/europepmc/webservices/rest/{pmcid}/fullTextXML"

_PMCID = re.compile(r"^(?:PMC)?(\d+)$", re.IGNORECASE)


def normalize_pmcid(pmcid: str) -> str:
    compact = re.sub(r"\s+", "", pmcid or "")
    match = _PMCID.match(compact)
    if not match:
        raise ValueError(f"Not a PMCID: {pmcid}")
    return f"PMC{match.group(1)}"


def search_papers(query: str, limit: int = 10) -> list[PaperHit]:
    """Search Europe PMC. The open-access full-text filter is always appended."""
    if query is None or not str(query).strip():
        raise ValueError("query is required")
    size = max(1, min(int(limit), config.SEARCH_LIMIT))
    params = {
        "query": f"({query.strip()}) AND OPEN_ACCESS:y AND IN_PMC:y",
        "format": "json",
        "resultType": "lite",
        "pageSize": str(size),
        "synonym": "false",
    }
    raw = get(SEARCH_URL, params)
    try:
        data = json.loads(raw.lstrip("\ufeff"))
    except json.JSONDecodeError as exc:
        raise HTTPError(f"HTTPError: invalid JSON from Europe PMC search: {exc}") from exc
    if not isinstance(data, dict):
        raise HTTPError("HTTPError: invalid JSON from Europe PMC search")
    result_list = data.get("resultList") or {}
    if not isinstance(result_list, dict):
        if data.get("error"):
            raise HTTPError(f"HTTPError: {data['error']}")
        return []
    rows = result_list.get("result") or []
    if isinstance(rows, dict):
        rows = [rows]
    if not isinstance(rows, list):
        return []
    hits: list[PaperHit] = []
    for row in rows:
        if isinstance(row, dict):
            hit = _hit_from_row(row)
            if hit is not None:
                hits.append(hit)
    return hits


def get_paper(pmcid: str) -> Paper:
    """Read one paper. A stored file is reused. Olostep runs only after BioC and JATS fail, and only for an open-access article when a key is set."""
    pmcid = normalize_pmcid(pmcid)
    path = config.papers_dir / f"{pmcid}.json"
    cached = _read_paper(path)
    if cached is not None:
        return cached
    errors: list[str] = []
    loaders = [_paper_from_bioc, _paper_from_xml]
    if config.olostep_api_key and _open_access(pmcid):
        loaders.append(_paper_from_olostep)
    for loader in loaders:
        try:
            paper = loader(pmcid)
        except Exception as exc:
            errors.append(str(exc))
            continue
        atomic_write(path, paper.model_dump_json(ensure_ascii=False))
        return paper
    detail = "; ".join(errors) if errors else "no full text"
    raise HTTPError(f"HTTPError: No full text for {pmcid}: {detail}")


def query_slug(query: str) -> str:
    slug = re.sub(r"[^A-Za-z0-9]+", "-", query or "").strip("-")
    slug = slug[:80].strip("-")
    return slug or "query"


def store_hit(folder_name: str, hit: PaperHit) -> tuple[str, str | None]:
    """Write one query JSON. A file that is already there is kept and not fetched again."""
    dest = config.queries_dir / folder_name / f"{hit.pmcid}.json"
    if dest.is_file():
        return hit.pmcid, None
    try:
        paper = get_paper(hit.pmcid)
    except (HTTPError, ValueError) as exc:
        return hit.pmcid, str(exc)
    document = _query_document(hit, paper)
    atomic_write(dest, json.dumps(document.model_dump(), ensure_ascii=False, indent=2) + "\n")
    return hit.pmcid, None


def accept_hit(
    folder_name: str,
    hit: PaperHit,
    saved: list[str],
    skipped: list[dict[str, str]],
    seen: set[str],
    *,
    limit: int | None = None,
    remember_failures: bool = False,
) -> None:
    """Store `hit` unless its PMCID was already accepted.

    A single search leaves failures out of `seen`, so a repeated hit can be tried
    again. A synonym search sets `remember_failures` and stops once `limit` papers
    are saved.
    """
    if hit.pmcid in seen:
        return
    if limit is not None and len(saved) >= limit:
        return
    if remember_failures:
        seen.add(hit.pmcid)
    pmcid, error = store_hit(folder_name, hit)
    if error is not None:
        skipped.append({"pmcid": pmcid, "error": error})
        return
    saved.append(pmcid)
    if not remember_failures:
        seen.add(pmcid)


def collect(query: str, limit: int = 10) -> dict:
    """Search, fetch full text, and write `data/queries/<slug>/{pmcid}.json`."""
    hits = search_papers(query, limit=limit)
    folder = query_slug(query)
    saved: list[str] = []
    skipped: list[dict[str, str]] = []
    seen: set[str] = set()
    for hit in hits:
        accept_hit(folder, hit, saved, skipped, seen)
    return {"saved": saved, "skipped": skipped}


def _hit_from_row(row: dict) -> PaperHit | None:
    try:
        pmcid = normalize_pmcid(str(row.get("pmcid") or ""))
    except ValueError:
        return None
    pmid = digits(row.get("pmid"))
    published = year(row.get("pubYear"))
    if published is None:
        published = year(row.get("firstPublicationDate"))
    return PaperHit(
        pmcid=pmcid,
        pmid=pmid,
        title=clean_text(str(row.get("title") or "")),
        year=published,
        pub_type=_pub_type(str(row.get("pubType") or "")),
    )


def _pub_type(raw: str) -> str:
    # Live values look like "review-article; review; journal article".
    # Corroboration later checks pub_type == "review-article".
    tokens = [part.strip().lower() for part in raw.split(";") if part.strip()]
    for preferred in ("review-article", "research-article"):
        if preferred in tokens:
            return preferred
    return tokens[0] if tokens else ""


def _paper_from_bioc(pmcid: str) -> Paper:
    return parse_bioc(get(BIOC_URL.format(pmcid=pmcid)), pmcid)


def _paper_from_xml(pmcid: str) -> Paper:
    return parse_jats(get(XML_URL.format(pmcid=pmcid)), pmcid)


def _open_access(pmcid: str) -> bool:
    """True when Europe PMC lists this PMCID as open access. A failed lookup is not."""
    try:
        hits = search_papers(f"PMCID:{pmcid}", limit=1)
    except HTTPError:
        return False
    return any(hit.pmcid == pmcid for hit in hits)


def _paper_from_olostep(pmcid: str) -> Paper:
    return paper_from_pmc(pmcid)


def _read_paper(path) -> Paper | None:
    if not path.is_file():
        return None
    try:
        return Paper.model_validate_json(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _query_document(hit: PaperHit, paper: Paper) -> QueryPaper:
    return QueryPaper(
        pmcid=paper.pmcid,
        pmid=paper.pmid or hit.pmid,
        title=paper.title or hit.title,
        year=paper.year if paper.year is not None else hit.year,
        pub_type=hit.pub_type,
        source=paper.source,
        abstract=section_text(paper, "abstract"),
        full_text=full_text(paper),
        abbreviations=dict(paper.abbreviations),
        sentences=list(paper.sentences),
    )


def find_sentences(
    paper: Paper,
    include: re.Pattern | None = None,
    also: re.Pattern | None = None,
    sections: list[str] | None = None,
    limit: int = 25,
) -> list[Sentence]:
    """Sentences that match `include` (the tracer) and, if given, `also` ("bind|affinity")."""
    found = []
    for sentence in paper.sentences:
        if sections and sentence.section not in sections:
            continue
        if include is not None and not include.search(sentence.text):
            continue
        if also is not None and not also.search(sentence.text):
            continue
        found.append(sentence)
        if len(found) >= limit:
            break
    return found


def sentence_range(paper: Paper, first_id: str, last_id: str) -> list[Sentence]:
    position = {sentence.id: index for index, sentence in enumerate(paper.sentences)}
    for sentence_id in (first_id, last_id):
        if sentence_id not in position:
            raise ValueError(f"{sentence_id} is not in {paper.pmcid}")
    first, last = sorted((position[first_id], position[last_id]))
    return paper.sentences[first : last + 1]


def outline(paper: Paper, matcher) -> dict:
    """What the agent sees of a paper it opened: sentences and tracer mentions per section."""
    sections: dict[str, dict[str, int]] = {}
    for sentence in paper.sentences:
        counts = sections.setdefault(sentence.section, {"sentences": 0, "mentions": 0})
        counts["sentences"] += 1
        counts["mentions"] += int(matcher.mentions(sentence.text))
    return {"pmcid": paper.pmcid, "title": paper.title, "year": paper.year, "sections": sections}
