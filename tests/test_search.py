import json

import httpx
import pytest

from curagent.http import HTTPError
from curagent.literature import SEARCH_URL, query_slug, search_papers


def _transport(cfg, body: str, calls: list):
    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(200, text=body)

    cfg.HTTP_TRANSPORT = httpx.MockTransport(handler)


def test_query_is_wrapped_and_limited(cfg):
    calls: list = []
    _transport(cfg, '{"resultList": {"result": []}}', calls)
    assert search_papers("PSMA-11") == []
    params = calls[0].url.params
    assert str(calls[0].url).startswith(SEARCH_URL)
    assert params["query"] == '(PSMA-11) AND OPEN_ACCESS:y AND IN_PMC:y'
    assert params["format"] == "json"
    assert params["resultType"] == "lite"
    assert params["synonym"] == "false"
    assert params["pageSize"] == "10"
    assert "sort" not in params

    calls.clear()
    search_papers("PSMA-11", limit=100)
    assert calls[0].url.params["pageSize"] == "20"
    calls.clear()
    search_papers("PSMA-11", limit=0)
    assert calls[0].url.params["pageSize"] == "1"


def test_hits_are_cleaned_and_hits_without_pmcid_are_dropped(cfg):
    payload = {
        "resultList": {
            "result": [
                {
                    "id": "43073600",
                    "source": "MED",
                    "pmid": "43073600",
                    "pmcid": "PMC111",
                    "title": "<i>PSMA</i> &amp; PET",
                    "pubYear": "2020",
                    "pubType": "comparative study; research-article; journal article",
                },
                {
                    "id": "2",
                    "source": "MED",
                    "pmid": "2",
                    "title": "No PMCID here",
                    "pubYear": "2021",
                    "pubType": "review-article; journal article",
                },
                {
                    "id": "PMC222",
                    "source": "PMC",
                    "pmcid": "PMC222",
                    "title": "A review",
                    "firstPublicationDate": "2026-12-18",
                    "pubType": "review-article; review; journal article",
                },
            ]
        }
    }
    _transport(cfg, json.dumps(payload), [])
    hits = search_papers("PSMA")
    assert [hit.pmcid for hit in hits] == ["PMC111", "PMC222"]
    assert hits[0].pmid == "43073600"
    assert hits[0].title == "PSMA & PET"
    assert hits[0].year == 2020
    assert hits[0].pub_type == "research-article"
    assert hits[1].pmid is None
    assert hits[1].year == 2026
    assert hits[1].pub_type == "review-article"


def test_single_object_result_and_empty_result(cfg):
    one = {"resultList": {"result": {"pmcid": "PMC5", "title": "One", "pubYear": "1999"}}}
    _transport(cfg, json.dumps(one), [])
    hits = search_papers("one", limit=1)
    assert len(hits) == 1
    assert hits[0].pmcid == "PMC5"
    assert hits[0].year == 1999

    _transport(cfg, "{}", [])
    assert search_papers("none") == []


def test_invalid_json_is_cached_and_replay_stays_offline(cfg):
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        return httpx.Response(200, text="not-json")

    cfg.HTTP_TRANSPORT = httpx.MockTransport(handler)
    with pytest.raises(HTTPError, match="invalid JSON"):
        search_papers("PSMA")
    with pytest.raises(HTTPError, match="invalid JSON"):
        search_papers("PSMA")
    assert calls["n"] == 1


def test_blank_query_does_not_call_the_network(cfg):
    def handler(request: httpx.Request) -> httpx.Response:
        raise AssertionError(request.url)

    cfg.HTTP_TRANSPORT = httpx.MockTransport(handler)
    with pytest.raises(ValueError):
        search_papers("   ")


def test_query_slug():
    assert query_slug('"PSMA-11" AND affinity') == "PSMA-11-AND-affinity"
    assert query_slug("***") == "query"
    assert len(query_slug("a" * 200)) <= 80
