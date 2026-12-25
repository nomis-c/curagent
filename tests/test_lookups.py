"""UniProt and MONDO answers are turned into candidates the model has to choose from."""

import httpx
import pytest

from curagent.lookups import exact_mondo, lookup_mondo, lookup_uniprot, protein_by_accession


def _entry(accession, gene, name, synonyms=(), organism="Homo sapiens", gene_id="1"):
    return {
        "primaryAccession": accession,
        "organism": {"scientificName": organism},
        "genes": [{"geneName": {"value": gene}, "synonyms": [{"value": item} for item in synonyms]}],
        "proteinDescription": {"recommendedName": {"fullName": {"value": name}}},
        "uniProtKBCrossReferences": [{"database": "GeneID", "id": gene_id}],
    }


FOLH1 = _entry("Q04609", "FOLH1", "Glutamate carboxypeptidase 2", ["PSMA"], gene_id="2346")
PSMA8 = _entry("Q8TAA3", "PSMA8", "Proteasome subunit alpha-type 8")


def _serve(cfg, monkeypatch, reply):
    seen = []

    def handler(request):
        seen.append(request)
        return httpx.Response(200, json=reply(request))

    monkeypatch.setattr(cfg, "HTTP_TRANSPORT", httpx.MockTransport(handler))
    return seen


def test_the_exact_synonym_comes_before_a_similar_gene_name(cfg, monkeypatch):
    seen = _serve(cfg, monkeypatch, lambda request: {"results": [PSMA8, FOLH1]})
    found = lookup_uniprot("PSMA")
    assert [item.uniprot for item in found] == ["Q04609", "Q8TAA3"]
    assert found[0].gene == "FOLH1" and found[0].gene_id == "2346" and found[0].organism == "Homo sapiens"
    assert "PSMA" in found[0].names
    assert all("organism_id:9606" in request.url.params["query"] for request in seen)


def test_protein_by_accession(cfg, monkeypatch):
    _serve(cfg, monkeypatch, lambda request: {"results": [FOLH1] if "Q04609" in str(request.url) else []})
    assert protein_by_accession("Q04609").organism == "Homo sapiens"
    assert protein_by_accession("P00000") is None
    assert protein_by_accession("not an accession") is None


def _terms(*docs):
    return {"response": {"docs": [{"obo_id": a, "label": b, "synonym": c} for a, b, c in docs]}}


PROSTATE = ("MONDO:0008315", "prostate cancer", ["malignant tumor of prostate"])
FAMILIAL = ("MONDO:0023122", "familial prostate cancer", [])


def test_mondo_puts_the_exact_label_first_and_ignores_other_ontologies(cfg, monkeypatch):
    _serve(cfg, monkeypatch, lambda request: _terms(FAMILIAL, ("DOID:1", "prostate cancer", []), PROSTATE))
    assert [item.mondo for item in lookup_mondo("Prostate cancer")] == ["MONDO:0008315", "MONDO:0023122"]


@pytest.mark.parametrize(
    "name, docs, expected",
    [
        ("Prostate cancer", [FAMILIAL, PROSTATE], "MONDO:0008315"),
        ("Malignant tumour of prostate", [PROSTATE], "MONDO:0008315"),  # synonym, British spelling
        ("Cancer of the prostate gland", [PROSTATE], None),  # similar is not enough
        ("Shared name", [("MONDO:1", "a", ["shared name"]), ("MONDO:2", "b", ["shared name"])], None),
        ("Shared name", [("MONDO:1", "a", ["shared name"]), ("MONDO:2", "shared name", [])], "MONDO:2"),
    ],
)
def test_exact_mondo_only_accepts_an_unambiguous_name(cfg, monkeypatch, name, docs, expected):
    _serve(cfg, monkeypatch, lambda request: _terms(*docs))
    found = exact_mondo(name)
    assert (found.mondo if found else None) == expected


def test_a_curly_apostrophe_finds_the_same_disease(cfg, monkeypatch):
    docs = [("MONDO:2", "Alzheimer disease 2", []), ("MONDO:1", "Alzheimer disease", ["Alzheimer's disease"])]
    seen = _serve(cfg, monkeypatch, lambda request: _terms(*docs))
    assert lookup_mondo("Alzheimer’s disease")[0].mondo == "MONDO:1"
    assert seen[0].url.params["q"] == "Alzheimer's disease"
