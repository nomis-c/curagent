from curagent.entities import load_entities, search_names
from curagent.schema import Entity

TABLE = """\
Tracer_ID,Synonyms,Type,Modality,Radionuclide_ID,Target protein_ID,Disease name
[18F]PSMA-1007,PSMA-1007;CHEBI:9;FDG,peptide,PET,18F,Q04609,"Prostate cancer"
[18F]PSMA-1007,PSMA-1007;PSMA1007,,SPECT,,P99999;q04609,prostate cancer
,orphan,peptide,PET,18F,Q00000,Ignored
[18F]FDG,18F-FDG,small molecule,,,P11111,"Bone, cancer"
"""


def test_rows_with_the_same_tracer_id_are_merged(tmp_path):
    path = tmp_path / "tracers.csv"
    path.write_text(TABLE, encoding="utf-8")
    entities = load_entities(path)

    assert list(entities) == ["[18F]PSMA-1007", "[18F]FDG"]
    tracer = entities["[18F]PSMA-1007"]
    assert tracer.type == "peptide"
    assert tracer.attributes == {"modality": "PET", "radionuclide": "18F"}
    assert tracer.synonyms == ["PSMA-1007", "CHEBI:9", "FDG"]
    assert tracer.known_uniprot == ["Q04609", "P99999"]
    assert tracer.known_diseases == ["Prostate cancer"]
    assert entities["[18F]FDG"].known_diseases == ["Bone, cancer"]


def test_a_drug_table_uses_drug_id_and_matches_the_eval_key(tmp_path):
    from curagent.evaluate import load_source_table

    path = tmp_path / "drugs.csv"
    path.write_text(
        "Drug_ID,Synonyms,Type,Target protein_ID,Disease name\n"
        "Gefitinib,Iressa,small molecule,P00533;p00533,Lung cancer\n"
        "Gefitinib,,, ,lung cancer\n",
        encoding="utf-8",
    )
    entities = load_entities(path)
    gold = load_source_table(path)

    assert list(entities) == ["Gefitinib"]
    drug = entities["Gefitinib"]
    assert drug.type == "small molecule"
    assert drug.synonyms == ["Iressa"]
    assert drug.known_uniprot == ["P00533"]
    assert drug.known_diseases == ["Lung cancer"]
    assert [(entity.entity_id, entity.type, entity.known_uniprot, entity.known_diseases) for entity in gold] == [
        ("Gefitinib", "small molecule", ["P00533"], ["Lung cancer"])
    ]


def test_search_names_put_the_tracer_id_first_and_drop_registry_codes():
    entity = Entity(
        entity_id="PSMA-11",
        synonyms=[
            "psma 11",
            "AB",
            "ABC",
            "A" * 60,
            "A" * 61,
            "CHEBI:31617",
            "CHEMBL1808698",
            "UNII-0Z5B2CJX4D",
            "SCHEMBL29355171",
            "DTXSID40212908",
            "DTXCID801324219",
            "RefChem:56268",
            "DB09502",
            "NSC723398",
            "NSC-743445",
            "63503-12-8",
            "18F-FDG",
            "Fludeoxyglucose F 18",
        ],
    )
    assert search_names(entity) == ["PSMA-11", "ABC", "A" * 60, "18F-FDG", "Fludeoxyglucose F 18"]
