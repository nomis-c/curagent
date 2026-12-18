"""PMC BioC JSON into a Paper."""

import json

from curagent.assemble import assemble, clean_text, digits, year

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


def parse_bioc(raw: str, pmcid: str):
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
    return assemble(
        pmcid,
        digits(infons.get("article-id_pmid") or infons.get("pmid")),
        year(infons.get("year") or infons.get("pub-date_year")),
        "bioc",
        blocks,
    )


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
