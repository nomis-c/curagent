from curagent.abbreviations import find_abbreviations


def test_long_form_in_parentheses():
    text = (
        "We used positron emission tomography (PET) and "
        "prostate-specific membrane antigen (PSMA)."
    )
    found = find_abbreviations(text)
    assert found["PET"] == "positron emission tomography"
    assert found["PSMA"] == "prostate-specific membrane antigen"


def test_first_definition_wins():
    text = "positron emission tomography (PET). Later PET means something else (PET)."
    assert find_abbreviations(text)["PET"] == "positron emission tomography"


def test_statistics_and_figure_panels_are_ignored():
    text = "The values were high (n = 12) in panel (A) and (Fig. 1)."
    assert find_abbreviations(text) == {}
