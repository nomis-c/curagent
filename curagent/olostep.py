"""Scrape a PMC article page when BioC and JATS have no full text."""

import json
import re

import httpx

from curagent.assemble import assemble, clean_text
from curagent.config import config
from curagent.http import HTTPError, atomic_write, cache_key
from curagent.schema import Paper

API = "https://api.olostep.com/v1"
PMC_URL = "https://pmc.ncbi.nlm.nih.gov/articles/{pmcid}/"

_HEADING = re.compile(r"^(#{1,6})\s+(.*\S)\s*$")
_SKIP_HEADINGS = ("reference", "bibliograph", "acknowledg")


def scrape_markdown(url: str) -> str:
    """Return markdown for `url`. A successful scrape is cached and not requested again."""
    path = config.http_cache / f"{cache_key(url, {'format': 'markdown', 'source': 'olostep'})}.txt"
    if path.is_file():
        return path.read_text(encoding="utf-8")
    data = _post("/scrapes", {"url_to_scrape": url, "formats": ["markdown"]})
    result = data.get("result")
    text = ""
    if isinstance(result, dict):
        text = str(result.get("markdown_content") or "")
    if not text.strip():
        raise HTTPError(f"HTTPError: empty scrape for {url}")
    atomic_write(path, text)
    return text


def paper_from_pmc(pmcid: str) -> Paper:
    return paper_from_markdown(pmcid, scrape_markdown(PMC_URL.format(pmcid=pmcid)))


def paper_from_markdown(pmcid: str, markdown: str) -> Paper:
    blocks: list[tuple[str, str]] = []
    section = "other"
    titled = False
    buf: list[str] = []

    def flush() -> None:
        text = clean_text(" ".join(buf))
        buf.clear()
        if text and section != "skip":
            blocks.append((section, text))

    for raw in markdown.splitlines():
        line = raw.strip()
        heading = _HEADING.match(line)
        if heading:
            flush()
            name = heading.group(2)
            if not titled and heading.group(1) == "#" and _section_name(name) == "other":
                blocks.append(("title", clean_text(name)))
                titled = True
                section = "other"
                continue
            section = "skip" if _skipped(name) else _section_name(name)
            continue
        if not line:
            flush()
            continue
        if section != "skip":
            buf.append(line)
    flush()
    return assemble(pmcid, None, None, "olostep", blocks)


def _post(path: str, payload: dict) -> dict:
    key = config.olostep_api_key
    if not key:
        raise HTTPError("HTTPError: OLOSTEP_API_KEY is not set")
    kwargs: dict = {
        "timeout": 60.0,
        "headers": {
            "Authorization": f"Bearer {key}",
            "Content-Type": "application/json",
            "User-Agent": "curagent",
        },
        "follow_redirects": True,
    }
    if config.HTTP_TRANSPORT is not None:
        kwargs["transport"] = config.HTTP_TRANSPORT
    url = API + path
    try:
        with httpx.Client(**kwargs) as client:
            response = client.post(url, json=payload)
    except httpx.TransportError as exc:
        raise HTTPError(f"HTTPError: {exc}") from exc
    if response.status_code != 200:
        raise HTTPError(f"HTTPError: {response.status_code} for {url}")
    try:
        data = response.json()
    except json.JSONDecodeError as exc:
        raise HTTPError(f"HTTPError: invalid JSON from Olostep: {exc}") from exc
    if not isinstance(data, dict):
        raise HTTPError("HTTPError: invalid JSON from Olostep")
    return data


def _section_name(heading: str) -> str:
    text = heading.lower()
    if "abstract" in text:
        return "abstract"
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


def _skipped(heading: str) -> bool:
    text = heading.lower()
    return any(part in text for part in _SKIP_HEADINGS)
