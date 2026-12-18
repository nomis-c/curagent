"""Europe PMC JATS full text into a Paper."""

import xml.etree.ElementTree as ET

from curagent.assemble import assemble, clean_text, digits, year

_XML_CONTAINERS = {"disp-quote", "list", "list-item", "boxed-text", "statement"}
_YEAR_ORDER = ("epub", "electronic", "ppub")


def parse_jats(raw: str, pmcid: str):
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
    return assemble(
        pmcid,
        _article_pmid(meta) if meta is not None else None,
        _publication_year(meta) if meta is not None else None,
        "europepmc",
        blocks,
    )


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
            return digits(el.text)
    return None


def _publication_year(meta: ET.Element) -> int | None:
    found: list[tuple[str, int]] = []
    for el in meta.iter():
        if _local(el.tag) != "pub-date":
            continue
        published = None
        for child in el:
            if _local(child.tag) == "year":
                published = year(child.text)
        if published is None:
            published = year(el.get("iso-8601-date"))
        if published is not None:
            kind = (el.get("pub-type") or el.get("date-type") or "").lower()
            found.append((kind, published))
    for kind in _YEAR_ORDER:
        for pub_kind, published in found:
            if pub_kind == kind:
                return published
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
