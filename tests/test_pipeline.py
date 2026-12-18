import json
import re

import httpx

from curagent.cli import MAX_SYNONYM_QUERIES, collect_entity, collect_table, main, resolve_table
from curagent.schema import Entity, Paper

BIOC = json.dumps(
    {
        "documents": [
            {
                "infons": {"year": "2020"},
                "passages": [
                    {"infons": {"section_type": "TITLE", "type": "front"}, "text": "A tracer paper"},
                    {
                        "infons": {"section_type": "ABSTRACT", "type": "abstract"},
                        "text": "The tracer was studied.",
                    },
                ],
            }
        ]
    }
)


def _quote(name: str) -> str:
    return f'("{name}") AND OPEN_ACCESS:y AND IN_PMC:y'


def _search(pmids: list[str]) -> str:
    return json.dumps(
        {
            "resultList": {
                "result": [
                    {"pmcid": pmcid, "title": pmcid, "pubYear": "2020", "pubType": "research-article"}
                    for pmcid in pmids
                ]
            }
        }
    )


def _transport(cfg, searches: dict[str, str], calls: list[str]):
    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if "/search" in url:
            query = request.url.params["query"]
            calls.append(query)
            return httpx.Response(200, text=searches[query])
        match = re.search(r"BioC_json/(PMC\d+)/", url)
        if match and match.group(1) != "PMC444":
            return httpx.Response(200, text=BIOC)
        return httpx.Response(404, text="missing")

    cfg.HTTP_TRANSPORT = httpx.MockTransport(handler)


def test_tracer_id_search_is_enough_so_synonyms_are_not_queried(cfg):
    entity = Entity(entity_id="[18F]PSMA-1007", synonyms=["PSMA-1007", "DCFPyL"])
    calls: list[str] = []
    _transport(cfg, {_quote("[18F]PSMA-1007"): _search(["PMC111", "PMC222"])}, calls)

    result = collect_entity(entity, limit=2)

    assert calls == [_quote("[18F]PSMA-1007")]
    assert result["saved"] == ["PMC111", "PMC222"]
    assert result["queries"] == 1
    folder = cfg.queries_dir / "18F-PSMA-1007"
    document = json.loads((folder / "PMC111.json").read_text(encoding="utf-8"))
    assert document["pmcid"] == "PMC111"
    assert document["abstract"] == "The tracer was studied."
    Paper.model_validate_json((cfg.papers_dir / "PMC111.json").read_text(encoding="utf-8"))


def test_synonyms_fill_up_to_the_limit_and_then_stop(cfg):
    entity = Entity(entity_id="[18F]PSMA-1007", synonyms=["PSMA-1007", "DCFPyL"])
    calls: list[str] = []
    _transport(
        cfg,
        {
            _quote("[18F]PSMA-1007"): _search(["PMC111"]),
            _quote("PSMA-1007"): _search(["PMC111", "PMC222"]),
            _quote("DCFPyL"): _search(["PMC333"]),
        },
        calls,
    )

    result = collect_entity(entity, limit=2)

    assert calls == [_quote("[18F]PSMA-1007"), _quote("PSMA-1007")]
    assert result["saved"] == ["PMC111", "PMC222"]
    assert result["queries"] == 2


def test_an_unreadable_paper_is_skipped_and_the_next_name_is_searched(cfg):
    entity = Entity(entity_id="[18F]FDG", synonyms=["FDG"])
    calls: list[str] = []
    _transport(
        cfg,
        {_quote("[18F]FDG"): _search(["PMC444"]), _quote("FDG"): _search(["PMC111"])},
        calls,
    )

    result = collect_entity(entity, limit=1)

    assert calls == [_quote("[18F]FDG"), _quote("FDG")]
    assert result["saved"] == ["PMC111"]
    assert result["skipped"][0]["pmcid"] == "PMC444"
    assert "No full text for PMC444" in result["skipped"][0]["error"]
    assert (cfg.queries_dir / "18F-FDG" / "PMC111.json").is_file()


def test_synonym_searches_stop_after_the_cap(cfg):
    synonyms = [f"name{i}xx" for i in range(MAX_SYNONYM_QUERIES + 1)]
    entity = Entity(entity_id="TRACER", synonyms=synonyms)
    calls: list[str] = []
    searches = {_quote("TRACER"): _search([])}
    searches.update({_quote(name): _search([f"PMC{index + 10}"]) for index, name in enumerate(synonyms)})
    _transport(cfg, searches, calls)

    result = collect_entity(entity, limit=20)

    assert calls == [_quote("TRACER"), *[_quote(name) for name in synonyms[:MAX_SYNONYM_QUERIES]]]
    assert result["saved"] == [f"PMC{index + 10}" for index in range(MAX_SYNONYM_QUERIES)]
    assert result["queries"] == MAX_SYNONYM_QUERIES + 1


def test_a_bare_table_name_is_read_from_data_input(cfg, capsys):
    folder = cfg.data_dir / "input"
    folder.mkdir()
    (folder / "tracers.csv").write_text(
        "Tracer_ID,Synonyms,Type,Modality,Radionuclide_ID,Target protein_ID,Disease name\n"
        "[18F]FDG,FDG,small molecule,PET,18F,,Glioma\n",
        encoding="utf-8",
    )
    assert resolve_table("tracers") == folder / "tracers.csv"
    calls: list[str] = []
    _transport(cfg, {_quote("[18F]FDG"): _search(["PMC111"])}, calls)

    assert main(["tracers", "--limit", "1"]) == 0

    output = capsys.readouterr().out
    assert "[18F]FDG  saved 1  skipped 0  queries 1" in output
    assert "1 tracers  saved 1  skipped 0" in output
    assert calls == [_quote("[18F]FDG")]


def test_a_table_path_is_used_as_given(cfg, tmp_path):
    path = tmp_path / "mine.csv"
    path.write_text(
        "Tracer_ID,Synonyms,Type,Modality,Radionuclide_ID,Target protein_ID,Disease name\n"
        "PSMA-11,PSMA11,peptide,PET,68Ga,Q04609,Prostate cancer\n",
        encoding="utf-8",
    )
    calls: list[str] = []
    _transport(cfg, {_quote("PSMA-11"): _search(["PMC111"])}, calls)

    result = collect_table(str(path), limit=1)

    assert list(result) == ["PSMA-11"]
    assert result["PSMA-11"]["saved"] == ["PMC111"]
    assert calls == [_quote("PSMA-11")]


def test_a_missing_table_is_an_error(cfg, capsys):
    assert main(["missing.csv"]) == 1
    assert "No table named missing.csv" in capsys.readouterr().err
