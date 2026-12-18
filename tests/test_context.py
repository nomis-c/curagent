"""Name variants and the excerpt window. The suite stays offline without the NER model."""

import sys

import pytest

from curagent.context import WINDOW_RADIUS, ContextError, extract_context, load_ner, tracer_variants
from curagent.schema import QueryPaper, Sentence
from curagent.verify import verify_paper


class _Ent:
    def __init__(self, text, label):
        self.text = text
        self.label_ = label


class _Doc:
    def __init__(self, ents=()):
        self.ents = list(ents)


class _Silent:
    def pipe(self, texts, batch_size=32):
        for _ in texts:
            yield _Doc()


class _Labeled:
    def __init__(self, labels):
        self.labels = labels

    def pipe(self, texts, batch_size=32):
        for text in texts:
            ents = [_Ent(key, label) for key, label in self.labels.items() if key in text]
            yield _Doc(ents)


def _paper(texts, section="discussion"):
    sentences = [
        Sentence(id=f"PMC1:s{index:04d}", section=section, paragraph=index, text=text)
        for index, text in enumerate(texts, start=1)
    ]
    return QueryPaper(pmcid="PMC1", title="T", source="bioc", sentences=sentences)


def _excerpt(text, names, nlp=None):
    return extract_context(_paper([text]), names, nlp=nlp or _Silent())


@pytest.mark.parametrize(
    ("entity_id", "synonyms", "expected"),
    [
        ("[68Ga]Ga-FAPI-46", [], ["FAPI-46"]),
        ("[18F]AlF-FAPI-74", [], ["FAPI-74"]),
        ("[18F]ISO-1", [], ["ISO-1"]),
        ("[11C]SB-13", [], ["SB-13"]),
        ("[18F]-BMS-986192", [], ["BMS-986192"]),
        ("[11C]UCB-J", [], ["UCB-J"]),
        ("[11C]K-2", [], ["K-2"]),
        ("[68Ga]Ga-PSMA-I&T", [], ["PSMA-I-T"]),
        ("[18F]αvβ6-BP", [], ["avb6-BP", "avb6"]),
        ("[99mTc]TcDTPA2-", [], ["DTPA"]),
        ("[111In]In-NeoBOMB1", [], ["NeoBOMB1"]),
        ("[89Zr]Zr-DFO-IAB22M2C", [], ["IAB22M2C"]),
        ("[68Ga]Ga-DOTA-5G", [], ["DOTA-5G"]),
        ("[89Zr]Zr-DFO-Atezolizumab", [], ["Atezolizumab"]),
        ("[68Ga]Ga-DOTA-TOC", ["Tyr3"], ["DOTA-TOC"]),
        ("[68Ga]Ga-DOTA-TATE", ["DOTATATE-68", "Gatate"], ["DOTA-TATE"]),
        ("[99mTc]TcHMPAO", ["exametazime"], ["HMPAO", "exametazime"]),
        ("[18F]FDG", ["fludeoxyglucose", "fluoranyl-3"], ["FDG", "fludeoxyglucose"]),
        ("[18F]Flutemetamol", ["Vizamyl"], ["Flutemetamol", "Vizamyl"]),
        ("[99mTc]TcMDP", ["Medronate", "MDP-10"], ["MDP", "Medronate", "MDP-10"]),
        ("[99mTc]TcSulfur Colloid", ["Sulfur Medicated"], ["Sulfur-Colloid"]),
        ("[18F]Piflufolastat", ["DCFPyL", "PYLARIFY"], ["Piflufolastat", "DCFPyL", "PYLARIFY"]),
        ("[18F]Flotufolastat", ["rhPSMA-7.3"], ["Flotufolastat", "rhPSMA-7"]),
        ("[123I]FP-CIT", ["ioflupane"], ["FP-CIT", "ioflupane"]),
        (
            "[111In]In-DTPA-Octreotide",
            ["pentetreotide", "OctreoScan", "Phe1", "ln-111"],
            ["Octreotide", "pentetreotide", "OctreoScan"],
        ),
        (
            "[82Rb]Rubidium chloride",
            ["USP", "Cardiogen"],
            ["Rubidium", "82Rb", "Rb-82", "Cardiogen"],
        ),
        (
            "[201Tl]Thallium chloride",
            ["Thallous chloride", "monochloride"],
            ["Thallium", "201Tl", "Tl-201", "Thallous"],
        ),
        (
            "α-[11C]-methyl-L-tryptophan",
            ["11C-AMT"],
            ["methyl-L-tryptophan", "AMT"],
        ),
    ],
)
def test_tracer_names_keep_the_drug_and_drop_the_isotope(entity_id, synonyms, expected):
    assert tracer_variants(entity_id, [entity_id, *synonyms]) == expected


def test_psma_keeps_the_expanded_name_and_drops_the_element():
    found = tracer_variants(
        "[68Ga]Ga-PSMA-11",
        [
            "[68Ga]Ga-PSMA-11",
            "Prostate-specific membrane antigen",
            "gozetotide",
            "Gallium Ga 68",
            "CHEMBL4297222",
            "gozetotide-68",
        ],
    )
    assert found == ["PSMA-11", "Prostate-specific-membrane-antigen", "gozetotide"]


def test_naf_stays_mixed_case_and_drops_a_glued_element_letter():
    found = tracer_variants(
        "[18F]NaF",
        ["[18F]NaF", "sodium fluoride", "Sodium FluorideF 18", "Sodium radiofluoride"],
    )
    assert found[0] == "NaF"
    assert "fluoride" in found
    assert "radiofluoride" in found
    assert "FluorideF" not in found
    assert "NAF" not in found


def test_window_keeps_the_title_the_abstract_and_the_radius():
    sentences = [
        Sentence(id="PMC1:title", section="title", paragraph=0, text="Title without the code."),
        Sentence(id="PMC1:abs", section="abstract", paragraph=1, text="Abstract without the code."),
    ]
    for index in range(WINDOW_RADIUS + 2):
        sentences.append(
            Sentence(
                id=f"PMC1:b{index}",
                section="discussion",
                paragraph=10 + index,
                text=f"Before filler {index}.",
            )
        )
    sentences.append(
        Sentence(id="PMC1:hit", section="results", paragraph=50, text="Binds PSMA-11 here.")
    )
    for index in range(WINDOW_RADIUS):
        sentences.append(
            Sentence(
                id=f"PMC1:a{index}",
                section="discussion",
                paragraph=60 + index,
                text=f"After filler {index}.",
            )
        )
    sentences.append(
        Sentence(
            id="PMC1:far",
            section="discussion",
            paragraph=90,
            text="The cafeteria changed its menu.",
        )
    )
    text = extract_context(_paper_from(sentences), ["[68Ga]Ga-PSMA-11"], nlp=_Silent())
    assert "(title)" in text
    assert "Title without the code." in text
    assert "Abstract without the code." in text
    assert "Binds PSMA-11 here." in text
    assert "Before filler 0." not in text
    assert "Before filler 1." not in text
    assert "Before filler 2." in text
    assert f"After filler {WINDOW_RADIUS - 1}." in text
    assert "cafeteria" not in text


def test_a_paper_with_no_hit_drops_the_title_too():
    paper = _paper(["Title without the code."], section="title")
    assert extract_context(paper, ["[68Ga]Ga-PSMA-11"], nlp=_Silent()) == ""


def test_names_match_across_hyphens_greek_and_case():
    assert "PSMA\u201011" in _excerpt("Injected [68Ga]Ga\u2010PSMA\u201011.", ["[68Ga]Ga-PSMA-11"])
    assert _excerpt("Compared with PSMA-617.", ["[68Ga]Ga-PSMA-11"]) == ""
    assert "FAPi-46" in _excerpt("The cohort received FAPi-46.", ["[68Ga]Ga-FAPI-46"])
    assert _excerpt("The other arm received FAPI-74.", ["[68Ga]Ga-FAPI-46"]) == ""
    assert "rhPSMA\u20107.3" in _excerpt(
        "We used rhPSMA\u20107.3.",
        ["[18F]Flotufolastat", "rhPSMA-7.3"],
    )
    assert "αvβ6" in _excerpt("The peptide targets αvβ6.", ["[18F]αvβ6-BP"])
    assert _excerpt("The amount was small.", ["α-[11C]-methyl-L-tryptophan", "11C-AMT"]) == ""
    assert "AMT" in _excerpt("Brain AMT uptake rose.", ["α-[11C]-methyl-L-tryptophan", "11C-AMT"])
    assert _excerpt("The fdg uptake was low.", ["[18F]FDG"]) == ""
    assert "FDG" in _excerpt("The FDG uptake was high.", ["[18F]FDG"])
    assert "naf" in _excerpt("We injected naf.", ["[18F]NaF"])
    assert "K-2" in _excerpt("The ligand was K-2.", ["[11C]K-2"])
    assert "PSMA-I&T" in _excerpt("Patients received PSMA-I&T.", ["[68Ga]Ga-PSMA-I&T"])


def test_a_long_sentence_is_clipped_around_the_name():
    body = "HEADTOKEN " + ("alpha " * 800) + "binds PSMA-11 today. " + ("omega " * 800) + "TAILTOKEN"
    text = _excerpt(body, ["[68Ga]Ga-PSMA-11"])
    assert "PSMA-11" in text
    assert "HEADTOKEN" not in text
    assert "TAILTOKEN" not in text
    assert len(text) < 1400


def test_chemical_spans_anchor_only_this_tracer():
    names = ["[111In]In-DTPA-Octreotide"]
    assert _excerpt("Furosemide protected the kidneys.", names, nlp=_Labeled({"Furosemide": "CHEMICAL"})) == ""
    assert "octreotide" in _excerpt("Infusion of octreotide.", names, nlp=_Silent())
    missed = "Dose was PSMA-11X overnight."
    assert _excerpt(missed, ["[68Ga]Ga-PSMA-11"], nlp=_Labeled({"PSMA-11": "DISEASE"})) == ""
    assert "PSMA-11X" in _excerpt(missed, ["[68Ga]Ga-PSMA-11"], nlp=_Labeled({"PSMA-11": "CHEMICAL"}))
    assert "PSMA-11" in _excerpt("It binds PSMA-11.", ["[68Ga]Ga-PSMA-11"], nlp=_Silent())


def test_a_blank_paper_does_not_load_the_model(monkeypatch):
    def boom():
        raise AssertionError("ner")

    monkeypatch.setattr("curagent.context.load_ner", boom)
    paper = QueryPaper(pmcid="PMC1", title="Empty", source="bioc")
    assert extract_context(paper, ["[18F]FDG"]) == ""


def test_an_unmentioned_tracer_makes_no_model_call(monkeypatch):
    monkeypatch.setattr("curagent.context.load_ner", lambda: _Silent())

    def boom(prompt, system, model, role="agent"):
        raise AssertionError("model")

    monkeypatch.setattr("curagent.verify.chat_json", boom)
    paper = _paper(["Furosemide was given for protection."], section="abstract")
    assert verify_paper("[68Ga]Ga-PSMA-11", ["[68Ga]Ga-PSMA-11"], paper) == []


def test_a_missing_model_raises(monkeypatch):
    import curagent.context as context

    context._nlp = None

    class Fake:
        def load(self, name):
            raise OSError(name)

    monkeypatch.setitem(sys.modules, "spacy", Fake())
    with pytest.raises(ContextError, match="en_ner_bc5cdr_md"):
        load_ner()
    assert context._nlp is None


def test_bc5cdr_marks_plain_drugs_and_misses_radioligands():
    """The local model marks some plain drug words and misses bracketed radioligands."""

    pytest.importorskip("spacy")
    import warnings

    import curagent.context as context

    context._nlp = None
    try:
        try:
            with warnings.catch_warnings():
                warnings.filterwarnings("ignore", category=FutureWarning, module="spacy")
                nlp = load_ner()
        except ContextError:
            pytest.skip("en_ner_bc5cdr_md is not installed")
        marked = ("Gefitinib", "octreotide", "fludeoxyglucose", "furosemide", "FDG")
        missed = ("[68Ga]Ga-PSMA-11", "PSMA-11", "[18F]FDG", "[111In]In-DTPA-Octreotide")
        for word in marked:
            spans = _chemicals(nlp, f"The patient received {word} today.")
            assert word.casefold() in spans
        for word in missed:
            spans = _chemicals(nlp, f"The patient received {word} today.")
            assert spans == []
    finally:
        context._nlp = None


def _paper_from(sentences):
    return QueryPaper(pmcid="PMC1", title="T", source="bioc", sentences=sentences)


def _chemicals(nlp, text):
    doc = next(nlp.pipe([text]))
    return [ent.text.casefold() for ent in doc.ents if ent.label_ == "CHEMICAL"]
