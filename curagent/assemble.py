"""Turn kept paragraphs into one Paper."""

import html
import re
import threading

import pysbd

from curagent.abbreviations import find_abbreviations
from curagent.schema import Paper, Section, Sentence

_TAGS = re.compile(r"<[^>]+>")
_WS = re.compile(r"\s+")
_YEAR = re.compile(r"\d{4}")
_SECTIONS: dict[str, Section] = {
    "title": "title",
    "abstract": "abstract",
    "intro": "intro",
    "methods": "methods",
    "results": "results",
    "discussion": "discussion",
    "conclusion": "conclusion",
    "other": "other",
}

# pysbd keeps the current text on the object, so every thread needs its own.
_local = threading.local()


def clean_text(raw: str) -> str:
    text = _TAGS.sub("", html.unescape(raw or ""))
    return _WS.sub(" ", text).strip()


def digits(value: object) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text if text.isdigit() else None


def year(value: object) -> int | None:
    if value is None:
        return None
    match = _YEAR.search(str(value))
    if not match:
        return None
    found = int(match.group(0))
    if 1800 <= found <= 2100:
        return found
    return None


def section_text(paper: Paper, section: str) -> str:
    return " ".join(sentence.text for sentence in paper.sentences if sentence.section == section)


def full_text(paper: Paper) -> str:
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


def assemble(
    pmcid: str,
    pmid: str | None,
    year_value: int | None,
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
        year=year_value,
        source=source,
        abbreviations=abbreviations,
        sentences=sentences,
    )


def _split_sentences(text: str) -> list[str]:
    if not hasattr(_local, "segmenter"):
        _local.segmenter = pysbd.Segmenter(language="en", clean=False)
    return [part.strip() for part in _local.segmenter.segment(text) if part and part.strip()]


def _as_section(name: str) -> Section:
    return _SECTIONS.get(name, "other")
