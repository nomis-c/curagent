import json

import httpx
import pytest

from curagent.http import HTTPError
from curagent.literature import get_paper
from curagent.olostep import paper_from_markdown, scrape_markdown

MARKDOWN = """# Tracer uptake

## Abstract

Prostate-specific membrane antigen (PSMA) is the target.

## Results

Uptake was high.

## References

Smith J. A paper.
"""


def test_markdown_keeps_sections_and_drops_references():
    paper = paper_from_markdown("PMC555", MARKDOWN)
    assert paper.source == "olostep"
    assert paper.pmcid == "PMC555"
    assert paper.title == "Tracer uptake"
    sections = {sentence.text: sentence.section for sentence in paper.sentences}
    assert sections["Prostate-specific membrane antigen (PSMA) is the target."] == "abstract"
    assert sections["Uptake was high."] == "results"
    assert "Smith J. A paper." not in sections
    assert paper.abbreviations["PSMA"] == "Prostate-specific membrane antigen"


def test_scrape_is_cached(cfg, monkeypatch):
    monkeypatch.setenv("OLOSTEP_API_KEY", "test-key")
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        assert request.headers["authorization"] == "Bearer test-key"
        return httpx.Response(200, json={"result": {"markdown_content": "# Title\n\nOne sentence here."}})

    cfg.HTTP_TRANSPORT = httpx.MockTransport(handler)
    first = scrape_markdown("https://pmc.ncbi.nlm.nih.gov/articles/PMC1/")
    second = scrape_markdown("https://pmc.ncbi.nlm.nih.gov/articles/PMC1/")
    assert first == second
    assert "One sentence here." in first
    assert calls["n"] == 1


def test_empty_scrape_is_not_cached(cfg, monkeypatch):
    monkeypatch.setenv("OLOSTEP_API_KEY", "test-key")
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        return httpx.Response(200, json={"result": {"markdown_content": "  "}})

    cfg.HTTP_TRANSPORT = httpx.MockTransport(handler)
    with pytest.raises(HTTPError, match="empty scrape"):
        scrape_markdown("https://pmc.ncbi.nlm.nih.gov/articles/PMC2/")
    with pytest.raises(HTTPError, match="empty scrape"):
        scrape_markdown("https://pmc.ncbi.nlm.nih.gov/articles/PMC2/")
    assert calls["n"] == 2


def _search_hit(pmcid: str) -> dict:
    return {
        "resultList": {
            "result": {
                "pmcid": pmcid,
                "pmid": "9",
                "title": "Tracer uptake",
                "pubYear": "2024",
                "pubType": "research-article",
            }
        }
    }


def test_get_paper_uses_olostep_after_both_pmc_sources_fail(cfg, monkeypatch):
    monkeypatch.setenv("OLOSTEP_API_KEY", "test-key")

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if "api.olostep.com" in url:
            body = json.loads(request.content)
            assert body["url_to_scrape"] == "https://pmc.ncbi.nlm.nih.gov/articles/PMC555/"
            return httpx.Response(200, json={"result": {"markdown_content": MARKDOWN}})
        if "/search" in url:
            return httpx.Response(200, json=_search_hit("PMC555"))
        return httpx.Response(404, text="missing")

    cfg.HTTP_TRANSPORT = httpx.MockTransport(handler)
    paper = get_paper("555")
    assert paper.pmcid == "PMC555"
    assert paper.source == "olostep"
    assert paper.title == "Tracer uptake"
    stored = json.loads((cfg.papers_dir / "PMC555.json").read_text(encoding="utf-8"))
    assert stored["source"] == "olostep"
    assert "abstract" not in stored


def test_closed_access_is_not_scraped(cfg, monkeypatch):
    monkeypatch.setenv("OLOSTEP_API_KEY", "test-key")

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if "olostep" in url:
            raise AssertionError(url)
        if "/search" in url:
            return httpx.Response(200, json={"resultList": {"result": []}})
        return httpx.Response(404, text="missing")

    cfg.HTTP_TRANSPORT = httpx.MockTransport(handler)
    with pytest.raises(HTTPError, match=r"No full text for PMC444"):
        get_paper("PMC444")


def test_missing_key_does_not_call_olostep(cfg):
    def handler(request: httpx.Request) -> httpx.Response:
        if "olostep" in str(request.url):
            raise AssertionError(request.url)
        return httpx.Response(404, text="missing")

    cfg.HTTP_TRANSPORT = httpx.MockTransport(handler)
    with pytest.raises(HTTPError, match=r"No full text for PMC444"):
        get_paper("PMC444")
