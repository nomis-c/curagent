"""Europe PMC search and full-text fetch.

`collect` writes one JSON per paper into `data/queries/<query>/` (title, abstract,
full text). The same paper is also stored at `data/papers/{pmcid}.json` for the
rest of the pipeline.
"""

import html
import json
import re
import xml.etree.ElementTree as ET

import pysbd

from curagent.abbreviations import find_abbreviations
from curagent.config import config
from curagent.http import HTTPError, atomic_write, get
from curagent.schema import Paper, PaperHit, Section, Sentence

SEARCH_URL = "https://www.ebi.ac.uk/europepmc/webservices/rest/search"
BIOC_URL = "https://www.ncbi.nlm.nih.gov/research/bionlp/RESTful/pmcoa.cgi/BioC_json/{pmcid}/unicode"
XML_URL = "https://www.ebi.ac.uk/europepmc/webservices/rest/{pmcid}/fullTextXML"

_PMCID = re.compile(r"^(?:PMC)?(\d+)$", re.IGNORECASE)
_TAGS = re.compile(r"<[^>]+>")
_WS = re.compile(r"\s+")
_YEAR = re.compile(r"\d{4}")

_SECTIONS = {"title", "abstract", "intro", "methods", "results", "discussion", "conclusion", "other"}
_BIOC_SECTIONS = {
    "TITLE": "title",
    "ABSTRACT": "abstract",
    "INTRO": "intro",
    "INTRODUCTION": "intro",
    "METHODS": "methods",
    "METHOD": "methods",
    "RESULTS": "results",
    "RESULT": "results",
    "CASE": "results",
    "DISCUSS": "discussion",
    "DISCUSSION": "discussion",
    "CONCL": "conclusion",
    "CONCLUSION": "conclusion",
    "FIG": "other",
}
_DROP_BIOC_SECTIONS = {"TABLE", "REF", "REFERENCE", "AUTH_CONT", "COMP_INT", "AUTHOR"}
_DROP_BIOC_TYPES = {"table", "table_caption", "table_footnote", "ref", "footnote", "keyword"}
_SKIP_XML = {
    "table-wrap",
    "table",
    "ref-list",
    "supplementary-material",
    "fn-group",
    "glossary",
    "def-list",
    "media",
    "graphic",
    "inline-graphic",
    "tex-math",
}
_XML_CONTAINERS = {"disp-quote", "list", "list-item", "boxed-text", "statement"}
_YEAR_ORDER = ("epub", "electronic", "ppub")

_segmenter: pysbd.Segmenter | None = None


def normalize_pmcid(pmcid: str) -> str:
    compact = re.sub(r"\s+", "", pmcid or "")
    match = _PMCID.match(compact)
    if not match:
        raise ValueError(f"Not a PMCID: {pmcid}")
    return f"PMC{match.group(1)}"


def clean_text(raw: str) -> str:
    text = _TAGS.sub("", html.unescape(raw or ""))
    return _WS.sub(" ", text).strip()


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
    """Read one paper. A stored `data/papers/{pmcid}.json` is not fetched again."""
    pmcid = normalize_pmcid(pmcid)
    path = config.papers_dir / f"{pmcid}.json"
    cached = _read_paper(path)
    if cached is not None:
        return cached
    errors: list[str] = []
    for loader in (_paper_from_bioc, _paper_from_xml):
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
    """Write one paper into `data/queries/<folder_name>/{pmcid}.json`.

    Returns the PMCID and an error. The error is None when the file is written
    or was already there. A paper already in the folder is not fetched again.
    """
    dest = config.queries_dir / folder_name / f"{hit.pmcid}.json"
    if dest.is_file():
        return hit.pmcid, None
    try:
        paper = get_paper(hit.pmcid)
    except (HTTPError, ValueError) as exc:
        return hit.pmcid, str(exc)
    document = _query_document(hit, paper)
    atomic_write(dest, json.dumps(document, ensure_ascii=False, indent=2) + "\n")
    return hit.pmcid, None


def collect(query: str, limit: int = 10) -> dict:
    """Search, fetch full text, and write `data/queries/<slug>/{pmcid}.json`."""
    hits = search_papers(query, limit=limit)
    folder = query_slug(query)
    saved: list[str] = []
    skipped: list[dict[str, str]] = []
    for hit in hits:
        if hit.pmcid in saved:
            continue
        pmcid, error = store_hit(folder, hit)
        if error is not None:
            skipped.append({"pmcid": pmcid, "error": error})
        else:
            saved.append(pmcid)
    return {"saved": saved, "skipped": skipped}


def _hit_from_row(row: dict) -> PaperHit | None:
    try:
        pmcid = normalize_pmcid(str(row.get("pmcid") or ""))
    except ValueError:
        return None
    pmid = _digits(row.get("pmid"))
    year = _year(row.get("pubYear"))
    if year is None:
        year = _year(row.get("firstPublicationDate"))
    return PaperHit(
        pmcid=pmcid,
        pmid=pmid,
        title=clean_text(str(row.get("title") or "")),
        year=year,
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


def _digits(value: object) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text if text.isdigit() else None


def _year(value: object) -> int | None:
    if value is None:
        return None
    match = _YEAR.search(str(value))
    if not match:
        return None
    year = int(match.group(0))
    if 1800 <= year <= 2100:
        return year
    return None


def _paper_from_bioc(pmcid: str) -> Paper:
    return parse_bioc(get(BIOC_URL.format(pmcid=pmcid)), pmcid)


def _paper_from_xml(pmcid: str) -> Paper:
    return parse_jats(get(XML_URL.format(pmcid=pmcid)), pmcid)


def _read_paper(path) -> Paper | None:
    if not path.is_file():
        return None
    try:
        return Paper.model_validate_json(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def parse_bioc(raw: str, pmcid: str) -> Paper:
    try:
        data = json.loads(raw.lstrip("\ufeff"))
    except json.JSONDecodeError as exc:
        raise ValueError(f"invalid BioC JSON: {exc}") from exc
    document = _bioc_document(data)
    if document is None:
        raise ValueError("BioC JSON has no document")
    infons = document.get("infons") or {}
    blocks: list[tuple[str, str]] = []
    for passage in document.get("passages") or []:
        if not isinstance(passage, dict):
            continue
        section = _bioc_section(passage.get("infons") or {})
        text = clean_text(str(passage.get("text") or ""))
        if section and text:
            blocks.append((section, text))
    return _assemble(
        pmcid,
        _digits(infons.get("article-id_pmid") or infons.get("pmid")),
        _year(infons.get("year") or infons.get("pub-date_year")),
        "bioc",
        blocks,
    )


def parse_jats(raw: str, pmcid: str) -> Paper:
    try:
        root = ET.fromstring(raw.lstrip("\ufeff"))
    except ET.ParseError as exc:
        raise ValueError(f"invalid JATS XML: {exc}") from exc
    article = root if _local(root.tag) == "article" else _find(root, "article")
    if article is None:
        message = clean_text(_inner_text(root))[:300] or "no article"
        raise ValueError(message)
    meta = _article_meta(article)
    blocks: list[tuple[str, str]] = []
    title = _article_title(meta) if meta is not None else ""
    if title:
        blocks.append(("title", title))
    if meta is not None:
        for abstract in _children(meta, "abstract"):
            for paragraph in _abstract_paragraphs(abstract):
                blocks.append(("abstract", paragraph))
    body = _child(article, "body")
    if body is not None:
        blocks.extend(_walk_children(body, "other"))
    for floats in _children(article, "floats-group"):
        for caption in _captions(floats):
            blocks.append(("other", caption))
    back = _child(article, "back")
    if back is not None:
        for ack in _children(back, "ack"):
            blocks.extend(_walk_children(ack, "other"))
    return _assemble(
        pmcid,
        _article_pmid(meta) if meta is not None else None,
        _publication_year(meta) if meta is not None else None,
        "europepmc",
        blocks,
    )


def _assemble(
    pmcid: str,
    pmid: str | None,
    year: int | None,
    source: str,
    blocks: list[tuple[str, str]],
) -> Paper:
    kept = [(section, text) for section, text in blocks if text]
    if not kept:
        raise ValueError("no kept sentences")
    abbreviations = find_abbreviations("\n".join(text for _, text in kept))
    sentences: list[Sentence] = []
    number = 0
    paragraph = 0
    for section, text in kept:
        parts = _split_sentences(text)
        if not parts:
            continue
        paragraph += 1
        for part in parts:
            number += 1
            sentences.append(
                Sentence(
                    id=f"{pmcid}:s{number:04d}",
                    section=_as_section(section),
                    paragraph=paragraph,
                    text=part,
                )
            )
    if not sentences:
        raise ValueError("no kept sentences")
    title = " ".join(text for section, text in kept if section == "title")
    return Paper(
        pmcid=pmcid,
        pmid=pmid,
        title=title,
        year=year,
        source=source,
        abbreviations=abbreviations,
        sentences=sentences,
    )


def _query_document(hit: PaperHit, paper: Paper) -> dict:
    return {
        "pmcid": paper.pmcid,
        "pmid": paper.pmid or hit.pmid,
        "title": paper.title or hit.title,
        "year": paper.year if paper.year is not None else hit.year,
        "pub_type": hit.pub_type,
        "source": paper.source,
        "abstract": _joined(paper, "abstract"),
        "full_text": _full_text(paper),
        "abbreviations": paper.abbreviations,
        "sentences": [sentence.model_dump() for sentence in paper.sentences],
    }


def _joined(paper: Paper, section: str) -> str:
    return " ".join(sentence.text for sentence in paper.sentences if sentence.section == section)


def _full_text(paper: Paper) -> str:
    paragraphs: list[str] = []
    current: list[str] = []
    paragraph = None
    for sentence in paper.sentences:
        if paragraph is None or sentence.paragraph != paragraph:
            if current:
                paragraphs.append(" ".join(current))
            current = [sentence.text]
            paragraph = sentence.paragraph
        else:
            current.append(sentence.text)
    if current:
        paragraphs.append(" ".join(current))
    return "\n\n".join(paragraphs)


def _split_sentences(text: str) -> list[str]:
    global _segmenter
    if _segmenter is None:
        _segmenter = pysbd.Segmenter(language="en", clean=False)
    return [part.strip() for part in _segmenter.segment(text) if part and part.strip()]


def _as_section(name: str) -> Section:
    if name not in _SECTIONS:
        return "other"
    return name  # type: ignore[return-value]


def _bioc_document(data: object) -> dict | None:
    if isinstance(data, list):
        for item in data:
            found = _bioc_document(item)
            if found is not None:
                return found
        return None
    if not isinstance(data, dict):
        return None
    documents = data.get("documents")
    if isinstance(documents, dict):
        documents = [documents]
    if isinstance(documents, list):
        for document in documents:
            if isinstance(document, dict) and document.get("passages"):
                return document
    if data.get("passages"):
        return data
    return None


def _bioc_section(infons: dict) -> str | None:
    section_type = str(infons.get("section_type") or "").upper()
    passage_type = str(infons.get("type") or "").lower()
    if passage_type in _DROP_BIOC_TYPES or section_type in _DROP_BIOC_SECTIONS:
        return None
    if "title" in passage_type and section_type != "TITLE":
        return None
    if section_type == "TITLE":
        return "title"
    if section_type in _BIOC_SECTIONS:
        return _BIOC_SECTIONS[section_type]
    if section_type:
        return "other"
    if passage_type == "abstract":
        return "abstract"
    if passage_type in {"fig_caption", "paragraph"}:
        return "other"
    if passage_type == "front":
        return "title"
    return None


def _article_meta(article: ET.Element) -> ET.Element | None:
    front = _child(article, "front")
    if front is not None:
        meta = _child(front, "article-meta")
        if meta is not None:
            return meta
    return _child(article, "article-meta")


def _article_title(meta: ET.Element) -> str:
    group = _child(meta, "title-group")
    if group is None:
        group = meta
    title_el = _child(group, "article-title")
    if title_el is None:
        return ""
    title = clean_text(_inner_text(title_el))
    subtitle_el = _child(group, "subtitle")
    if subtitle_el is not None:
        subtitle = clean_text(_inner_text(subtitle_el))
        if subtitle:
            title = f"{title}: {subtitle}" if title else subtitle
    return title


def _article_pmid(meta: ET.Element) -> str | None:
    for el in meta.iter():
        if _local(el.tag) != "article-id":
            continue
        if (el.get("pub-id-type") or "").lower() == "pmid":
            return _digits(el.text)
    return None


def _publication_year(meta: ET.Element) -> int | None:
    found: list[tuple[str, int]] = []
    for el in meta.iter():
        if _local(el.tag) != "pub-date":
            continue
        year = None
        for child in el:
            if _local(child.tag) == "year":
                year = _year(child.text)
        if year is None:
            year = _year(el.get("iso-8601-date"))
        if year is not None:
            kind = (el.get("pub-type") or el.get("date-type") or "").lower()
            found.append((kind, year))
    for kind in _YEAR_ORDER:
        for pub_kind, year in found:
            if pub_kind == kind:
                return year
    return found[0][1] if found else None


def _abstract_paragraphs(el: ET.Element) -> list[str]:
    paragraphs: list[str] = []
    for child in el:
        name = _local(child.tag)
        if name in {"title", "label"}:
            continue
        if name == "p":
            text = clean_text(_inner_text(child))
            if text:
                paragraphs.append(text)
        elif name in {"sec", "list", "list-item", "disp-quote"}:
            paragraphs.extend(_abstract_paragraphs(child))
    if paragraphs or len(el):
        return paragraphs
    text = clean_text(el.text or "")
    return [text] if text else []


def _walk_children(el: ET.Element, section: str) -> list[tuple[str, str]]:
    blocks: list[tuple[str, str]] = []
    for child in el:
        name = _local(child.tag)
        if name in {"title", "label"}:
            continue
        if name == "p":
            text = clean_text(_inner_text(child))
            if text:
                blocks.append((section, text))
        elif name == "sec":
            blocks.extend(_walk_sec(child, section))
        elif name in {"fig", "fig-group"}:
            for caption in _captions(child):
                blocks.append(("other", caption))
        elif name in _XML_CONTAINERS:
            blocks.extend(_walk_children(child, section))
        # tables, reference lists, and other skipped tags are dropped
    return blocks


def _walk_sec(sec: ET.Element, inherited: str) -> list[tuple[str, str]]:
    title_el = _child(sec, "title")
    heading = clean_text(_inner_text(title_el)) if title_el is not None else ""
    section = _section_from_heading(heading) if heading else inherited
    return _walk_children(sec, section)


def _section_from_heading(heading: str) -> str:
    text = heading.lower()
    if "intro" in text or "background" in text:
        return "intro"
    if "method" in text or "material" in text:
        return "methods"
    if "result" in text:
        return "results"
    if "discussion" in text:
        return "discussion"
    if "conclusion" in text:
        return "conclusion"
    return "other"


def _captions(el: ET.Element) -> list[str]:
    texts: list[str] = []
    for child in el:
        name = _local(child.tag)
        if name == "caption":
            text = clean_text(_inner_text(child))
            if text:
                texts.append(text)
        elif name in {"fig", "fig-group"}:
            texts.extend(_captions(child))
    return texts


def _inner_text(el: ET.Element) -> str:
    """Text of an element. Citation markers (`xref`) are removed with their text."""
    parts: list[str] = []
    if el.text:
        parts.append(el.text)
    for child in el:
        if _local(child.tag) == "xref":
            if child.tail:
                parts.append(child.tail)
            continue
        parts.append(_inner_text(child))
        if child.tail:
            parts.append(child.tail)
    return "".join(parts)


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _child(el: ET.Element, name: str) -> ET.Element | None:
    for child in el:
        if _local(child.tag) == name:
            return child
    return None


def _children(el: ET.Element, name: str) -> list[ET.Element]:
    return [child for child in el if _local(child.tag) == name]


def _find(el: ET.Element, name: str) -> ET.Element | None:
    if _local(el.tag) == name:
        return el
    for child in el:
        found = _find(child, name)
        if found is not None:
            return found
    return None
