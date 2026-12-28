import json
import re

import httpx
import pytest

from curagent.http import HTTPError
from curagent.literature import collect, find_sentences, get_paper, outline, sentence_range
from curagent.names import NameMatcher
from curagent.schema import Paper, Sentence

_SENTENCE_ID = re.compile(r"^PMC\d+:s\d+$")

BIOC = json.dumps(
    {
        "documents": [
            {
                "infons": {"article-id_pmid": "43073600", "year": "2026"},
                "passages": [
                    {"infons": {"section_type": "TITLE", "type": "front"}, "text": "[⁶⁸Ga]Ga-FAPI binds FAP"},
                    {
                        "infons": {"section_type": "ABSTRACT", "type": "abstract"},
                        "text": "Fibroblast activation protein (FAP) is the target.",
                    },
                    {"infons": {"section_type": "INTRO", "type": "title"}, "text": "Introduction"},
                    {
                        "infons": {"section_type": "INTRO", "type": "paragraph"},
                        "text": "Prior work is background.",
                    },
                    {
                        "infons": {"section_type": "METHODS", "type": "paragraph"},
                        "text": "We measured uptake.",
                    },
                    {
                        "infons": {"section_type": "RESULTS", "type": "paragraph"},
                        "text": "The tracer bound FAP in tumors.",
                    },
                    {
                        "infons": {"section_type": "CASE", "type": "paragraph"},
                        "text": "A patient was scanned.",
                    },
                    {
                        "infons": {"section_type": "DISCUSS", "type": "paragraph"},
                        "text": "This agrees with earlier work.",
                    },
                    {
                        "infons": {"section_type": "CONCL", "type": "paragraph"},
                        "text": "FAP imaging is feasible.",
                    },
                    {
                        "infons": {"section_type": "FIG", "type": "fig_caption"},
                        "text": "Figure 1. Tumor uptake.",
                    },
                    {
                        "infons": {"section_type": "TABLE", "type": "table_caption"},
                        "text": "Table 1. Doses.",
                    },
                    {"infons": {"section_type": "REF", "type": "ref"}, "text": "Smith J. A paper."},
                    {"infons": {"section_type": "AUTH_CONT", "type": "paragraph"}, "text": "Jane Doe wrote this."},
                ],
            }
        ]
    }
)

JATS = """<?xml version="1.0" encoding="UTF-8"?>
<article>
  <front>
    <article-meta>
      <article-id pub-id-type="pmid">12345</article-id>
      <title-group>
        <article-title>[<sup>68</sup>Ga]Ga-<italic>PSMA</italic></article-title>
      </title-group>
      <pub-date pub-type="ppub"><year>2023</year></pub-date>
      <pub-date pub-type="epub"><year>2024</year></pub-date>
      <abstract>
        <sec>
          <title>Background</title>
          <p>Prostate-specific membrane antigen (PSMA) was studied.</p>
        </sec>
      </abstract>
    </article-meta>
  </front>
  <body>
    <sec>
      <title>Materials and methods</title>
      <p>We prepared the tracer.</p>
    </sec>
    <sec>
      <title>Results</title>
      <p>Cells were treated<xref ref-type="bibr">1</xref> overnight.</p>
      <p>Uptake was high.</p>
      <table-wrap>
        <caption><p>Table 1. Doses given.</p></caption>
        <table><tr><td>secret dose table</td></tr></table>
      </table-wrap>
      <fig><caption><p>Figure 1. The scan.</p></caption></fig>
    </sec>
  </body>
  <back>
    <ref-list><ref><mixed-citation>Doe J. Old paper.</mixed-citation></ref></ref-list>
  </back>
</article>
"""


def _sections(paper: Paper) -> dict[str, str]:
    return {sentence.text: sentence.section for sentence in paper.sentences}


def test_bioc_paper_keeps_body_and_drops_front_matter(cfg):
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        assert "BioC_json/PMC111/unicode" in str(request.url)
        return httpx.Response(200, text=BIOC)

    cfg.HTTP_TRANSPORT = httpx.MockTransport(handler)
    paper = get_paper("pmc111")
    assert paper.pmcid == "PMC111"
    assert paper.pmid == "43073600"
    assert paper.year == 2026
    assert paper.source == "bioc"
    assert paper.title == "[⁶⁸Ga]Ga-FAPI binds FAP"
    assert paper.abbreviations["FAP"] == "Fibroblast activation protein"
    sections = _sections(paper)
    assert sections["Fibroblast activation protein (FAP) is the target."] == "abstract"
    assert sections["Prior work is background."] == "intro"
    assert sections["We measured uptake."] == "methods"
    assert sections["The tracer bound FAP in tumors."] == "results"
    assert sections["A patient was scanned."] == "results"
    assert sections["This agrees with earlier work."] == "discussion"
    assert sections["FAP imaging is feasible."] == "conclusion"
    assert all(_SENTENCE_ID.match(sentence.id) for sentence in paper.sentences)
    assert paper.sentences[0].id == "PMC111:s0001"
    assert paper.sentences[0].paragraph == 1
    blob = " ".join(sentence.text for sentence in paper.sentences)
    for dropped in ("Introduction", "Table 1. Doses.", "Smith J. A paper.", "Jane Doe wrote this."):
        assert dropped not in blob
    assert any(sentence.section == "other" and "Tumor uptake." in sentence.text for sentence in paper.sentences)

    again = get_paper("PMC111")
    assert again.pmcid == "PMC111"
    assert calls["n"] == 1
    stored = json.loads((cfg.papers_dir / "PMC111.json").read_text(encoding="utf-8"))
    assert "full_text" not in stored
    assert "abstract" not in stored


def test_xml_fallback_when_bioc_fails(cfg):
    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if "BioC_json/PMC333/" in url:
            return httpx.Response(404, text="missing")
        if "/PMC333/fullTextXML" in url:
            return httpx.Response(200, text=JATS)
        return httpx.Response(500, text=url)

    cfg.HTTP_TRANSPORT = httpx.MockTransport(handler)
    paper = get_paper("333")
    assert paper.pmcid == "PMC333"
    assert paper.source == "europepmc"
    assert paper.pmid == "12345"
    assert paper.year == 2024
    assert paper.title == "[68Ga]Ga-PSMA"
    assert paper.abbreviations["PSMA"] == "Prostate-specific membrane antigen"
    sections = _sections(paper)
    assert sections["Prostate-specific membrane antigen (PSMA) was studied."] == "abstract"
    assert sections["We prepared the tracer."] == "methods"
    assert sections["Cells were treated overnight."] == "results"
    assert sections["Uptake was high."] == "results"
    blob = " ".join(sentence.text for sentence in paper.sentences)
    for dropped in ("Materials and methods", "Table 1. Doses given.", "secret dose table", "Doe J. Old paper.", "Background"):
        assert dropped not in blob
    assert any(sentence.section == "other" and "The scan." in sentence.text for sentence in paper.sentences)


def test_both_sources_failing_raises(cfg):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(404, text="missing")

    cfg.HTTP_TRANSPORT = httpx.MockTransport(handler)
    with pytest.raises(HTTPError, match=r"HTTPError: No full text for PMC444"):
        get_paper("PMC444")
    assert not (cfg.papers_dir / "PMC444.json").exists()


def test_collect_writes_query_folder_and_skips_unreadable(cfg):
    search = {
        "resultList": {
            "result": [
                {
                    "pmid": "43073600",
                    "pmcid": "PMC111",
                    "title": "search title",
                    "pubYear": "2026",
                    "pubType": "research-article",
                },
                {"pmcid": "PMC222", "title": "unread", "pubYear": "2024", "pubType": "review-article"},
            ]
        }
    }

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if "/search" in url:
            return httpx.Response(200, text=json.dumps(search))
        if "BioC_json/PMC111/" in url:
            return httpx.Response(200, text=BIOC)
        if "PMC222" in url:
            return httpx.Response(404, text="missing")
        return httpx.Response(500, text=url)

    cfg.HTTP_TRANSPORT = httpx.MockTransport(handler)
    result = collect("PSMA-11")
    assert result["saved"] == ["PMC111"]
    assert result["skipped"][0]["pmcid"] == "PMC222"
    assert "No full text for PMC222" in result["skipped"][0]["error"]

    path = cfg.queries_dir / "PSMA-11" / "PMC111.json"
    document = json.loads(path.read_text(encoding="utf-8"))
    assert document["title"] == "[⁶⁸Ga]Ga-FAPI binds FAP"
    assert "Fibroblast activation protein (FAP) is the target." in document["abstract"]
    assert document["title"] in document["full_text"]
    assert "The tracer bound FAP in tumors." in document["full_text"]
    assert "Table 1. Doses." not in document["full_text"]
    assert document["pub_type"] == "research-article"
    assert document["source"] == "bioc"
    assert document["sentences"][0]["id"] == "PMC111:s0001"
    assert "created" not in document
    Paper.model_validate_json((cfg.papers_dir / "PMC111.json").read_text(encoding="utf-8"))


def test_collect_second_call_does_not_hit_the_network(cfg):
    search = {
        "resultList": {
            "result": [
                {"pmcid": "PMC111", "title": "search title", "pubYear": "2026", "pubType": "research-article"}
            ]
        }
    }
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        url = str(request.url)
        if "/search" in url:
            return httpx.Response(200, text=json.dumps(search))
        if "BioC_json/PMC111/" in url:
            return httpx.Response(200, text=BIOC)
        return httpx.Response(500, text=url)

    cfg.HTTP_TRANSPORT = httpx.MockTransport(handler)
    first = collect("PSMA-11")
    assert first["saved"] == ["PMC111"]
    assert calls["n"] >= 1

    def boom(request: httpx.Request) -> httpx.Response:
        raise AssertionError(request.url)

    cfg.HTTP_TRANSPORT = httpx.MockTransport(boom)
    second = collect("PSMA-11")
    assert second == {"saved": ["PMC111"], "skipped": []}


def _small_paper():
    rows = [("abstract", "PSMA-11 PET works."), ("results", "PSMA-11 bound to PSMA."), ("results", "Uptake was high.")]
    sentences = [
        Sentence(id=f"PMC1:s{n:04d}", section=section, paragraph=n, text=text)
        for n, (section, text) in enumerate(rows, start=1)
    ]
    return Paper(pmcid="PMC1", title="t", source="test", sentences=sentences)


def test_sentences_are_found_by_name_and_term():
    paper = _small_paper()
    name, term = re.compile("PSMA-11"), re.compile("bound|uptake", re.I)
    assert [s.id for s in find_sentences(paper, name)] == ["PMC1:s0001", "PMC1:s0002"]
    assert [s.id for s in find_sentences(paper, name, term)] == ["PMC1:s0002"]
    assert [s.id for s in find_sentences(paper, None, term, sections=["abstract"])] == []
    assert [s.id for s in find_sentences(paper, name, limit=1)] == ["PMC1:s0001"]


def test_sentence_range_accepts_both_directions_and_names_an_unknown_id():
    paper = _small_paper()
    assert len(sentence_range(paper, "PMC1:s0003", "PMC1:s0002")) == 2
    with pytest.raises(ValueError, match="PMC1:s0099"):
        sentence_range(paper, "PMC1:s0001", "PMC1:s0099")


def test_outline_counts_mentions_per_section():
    out = outline(_small_paper(), NameMatcher(["PSMA-11"]))
    assert out["sections"] == {"abstract": {"sentences": 1, "mentions": 1}, "results": {"sentences": 2, "mentions": 1}}
