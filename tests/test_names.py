"""Name variants: which spellings count as this tracer, and which do not."""

import pytest

from curagent.names import NameMatcher, name_variants, terms_regex
from curagent.schema import Entity
from curagent.usecases import tracers

UC = tracers.USECASE


def Tracer(tracer_id, **kw):
    return Entity(entity_id=tracer_id, **kw)


@pytest.mark.parametrize("tracer_id, text", [
    ("[68Ga]Ga-PSMA-11", "PET with 68Ga-PSMA-11 was performed"),
    ("[68Ga]Ga-PSMA-11", "Ga-68 PSMA-11 PET/CT"),
    ("[68Ga]Ga-DOTA-TATE", "imaging with 68Ga-DOTATATE"),
    ("[99mTc]TcMDP", "bone scan with 99mTc-MDP"),
    ("[18F]FDG", "18F-FDG PET"),
    ("[18F]AlF-FAPI-74", "Al18F-FAPI-74 uptake"),
    ("[18F]-rhPSMA-7.3", "18F-rhPSMA-7.3 PET"),
])
def test_variants_match(tracer_id, text):
    assert NameMatcher.of(Tracer(tracer_id), UC).mentions(text)


@pytest.mark.parametrize("tracer_id, text", [
    ("[68Ga]Ga-PSMA-11", "PSMA expression was high"),       # the target, not the tracer
    ("[68Ga]Ga-PSMA-11", "68Ga-PSMA-617 was used"),          # a different ligand
    ("[18F]FDG", "18F-FDGal is a galactose analogue"),        # word boundary
])
def test_variants_do_not_overmatch(tracer_id, text):
    assert not NameMatcher.of(Tracer(tracer_id), UC).mentions(text)


def test_registry_codes_are_not_names():
    t = Tracer(tracer_id="[18F]FDG", synonyms=["63503-12-8", "CHEBI:12345", "Fludeoxyglucose F-18", "0Z5B2CJX4D"])
    v = name_variants(t, UC)
    assert "Fludeoxyglucose F-18" in v and "63503-12-8" not in v and "0Z5B2CJX4D" not in v


def test_generic_synonym_does_not_match_other_ligand():
    t = Tracer(tracer_id="[68Ga]Ga-PSMA-11", synonyms=["(68)Ga-PSMA"])
    m = NameMatcher.of(t, UC)
    assert m.mentions("68Ga-PSMA PET/CT was performed")
    assert not m.mentions("68Ga-PSMA-617 PET/CT was performed")


# --- core names: the nuclide rule must not cut real names ("[11C]Choline" is not "holine") ---

@pytest.mark.parametrize("tracer_id, core", [
    ("[68Ga]Ga-PSMA-11", "PSMA-11"),
    ("[18F]AlF-FAPI-74", "FAPI-74"),
    ("[99mTc]TcMDP", "MDP"),
    ("[99mTc]Tc-3PRGD2", "3PRGD2"),
    ("[89Zr]Zr- DFO-Pembrolizumab", "DFO-Pembrolizumab"),
    ("[11C]Choline", "Choline"),
    ("[18F]Fluciclovine", "Fluciclovine"),
    ("[18F]FDOPA", "FDOPA"),
    ("[18F]FP-CIT", "FP-CIT"),
    ("[18F]FACT", "FACT"),
    ("[18F]-F0502B", "F0502B"),
    ("[67Ga]Gallium citrate", "Gallium citrate"),
    ("[123I]Iomazenil", "Iomazenil"),
    ("[13N]NH3", "NH3"),
    ("[99mTc]Tilmanocept", "Tilmanocept"),
])
def test_core_name(tracer_id, core):
    assert tracers.core_name(tracer_id) == core


@pytest.mark.parametrize("tracer_id, text", [
    ("[11C]Choline", "Choline PET detected the recurrence"),
    ("[18F]Fluciclovine", "Fluciclovine uptake was mediated by LAT1"),
    ("[18F]FACT", "FACT showed high plaque binding"),
])
def test_core_names_match_in_text(tracer_id, text):
    assert NameMatcher.of(Tracer(tracer_id), UC).mentions(text)


@pytest.mark.parametrize("tracer_id, text", [
    ("[18F]FDOPA", "Patients received L-DOPA before the scan"),       # was "DOPA" before the fix
    ("[18F]FACT", "In fact, the act of binding was not measured"),     # was "ACT", case-insensitive
    ("[11C]CURB", "to curb the uptake"),
])
def test_short_names_do_not_match_english_words(tracer_id, text):
    assert not NameMatcher.of(Tracer(tracer_id), UC).mentions(text)


def test_short_upper_case_protein_names_are_case_sensitive():
    pat = terms_regex(["MET", "WAS", "Hepatocyte growth factor receptor"])
    assert pat.search("MET amplification was found")
    assert not pat.search("the criteria were met and it was positive")
    assert pat.search("hepatocyte growth factor receptor expression")


def test_labelled_antibody_is_found_without_chelator():
    t = Tracer("[89Zr]Zr-DFO-Atezolizumab")
    m = NameMatcher.of(t, UC)
    assert m.mentions("89Zr-atezolizumab imaging as a non-invasive approach")
    assert m.mentions("PET with [89Zr]atezolizumab")
    assert not m.mentions("patients received atezolizumab therapy")     # the drug, not the tracer
    assert tracers.extra_names("[68Ga]Ga-DOTA-TATE") == []
