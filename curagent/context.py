"""Excerpts around one tracer for the verification calls.

`en_ner_bc5cdr_md` labels CHEMICAL and DISEASE. On these papers it marks plain
drug words (octreotide, furosemide, and the bare acronym FDG) and misses the
bracketed forms the papers actually use, such as `[68Ga]Ga-PSMA-11` and
`[18F]FDG`. A chemical span is an anchor only when it is this tracer.
The tracer's own names are searched as well, so a radioligand the model misses
is still found. Other drugs in the same paper are not anchors.

The window is the title, the abstract, and `WINDOW_RADIUS` sentences on either
side of each hit. On 1035 stored papers the name search hits 975. Radius 6
keeps 27.8% of the characters. Of 94 mid-length papers that state a mechanism,
the nearest such sentence is inside that radius in 81% (76% at radius 4, 84%
at radius 8). The checked PSMA-11 claim sits three sentences from a name, so
radius 4 already holds it; radius 6 is the last step that still pays for itself.
"""

from __future__ import annotations

import os
import re
from functools import lru_cache

from curagent.entities import _usable_synonym
from curagent.schema import QueryPaper, Sentence

# Title and abstract, plus this many sentences on either side of a name.
# Measured on the stored corpus: radius 6 keeps 27.8% of characters and the
# nearest mechanism sentence in 81% of mid-length papers that have one.
WINDOW_RADIUS = 6
_SENTENCE_CAP = 1200
_SYMBOLS = {
    "ga", "tc", "zr", "cu", "in", "tl", "lu", "sc", "rb", "re",
    "f", "c", "n", "o", "i", "y", "h", "al",
}
_ELEMENT_WORDS = {
    "gallium", "indium", "fluorine", "carbon", "technetium", "copper",
    "zirconium", "lutetium", "yttrium", "scandium", "rubidium", "rhenium",
    "thallium", "oxygen", "nitrogen", "hydrogen", "iodine",
}
_FILLERS = {
    "labeled", "labelled", "labeling", "labelling", "injection", "kit",
    "acid", "hydron", "sodium", "chloride", "citrate", "impurity",
    "preparation", "solution", "hydrogen",
}
_CHELATORS = {"alf", "dfo", "dota", "dtpa", "nota", "nodaga", "hbed", "dfosq"}
_MASSES = {
    "11", "13", "14", "15", "18", "32", "64", "67", "68", "82", "89",
    "99", "99m", "111", "123", "124", "125", "131", "177", "201", "203",
}
# A single token of one of these is not a drug name. A long phrase may still
# contain "antigen" or "membrane".
_WORD_STOP = _ELEMENT_WORDS | _FILLERS | {
    "ligand", "antigen", "membrane", "prostate", "specific", "glucose",
    "fluoro", "deoxy", "phenol", "antibody", "monoclonal", "chelate",
    "amine", "oxime", "imaging", "disease", "methyl", "tryptophan",
    "cancer", "tumor", "tumour", "protein", "tracer", "radiotracer",
    "patient", "patients", "group", "study", "agent", "compound",
    "derivative", "analog", "analogue", "acetate", "sulfate", "phosphate",
    "dihydrate", "hydrate", "monohydrate", "monochloride",
    "water", "human", "cells", "salt",
}
_PHRASE_STOP = _FILLERS | {
    "imaging", "disease", "methyl", "fluoro", "deoxy", "hydroxy", "phenyl",
    "ethyl", "amino", "patients", "study", "group", "derivative", "analog",
    "analogue", "acetate", "sulfate", "phosphate", "water", "human",
    "chelate", "amine", "oxime", "antibody", "monoclonal", "ligand", "medicated",
}
_ACRONYM_STOP = {
    "usp", "who", "inn", "jan", "usan", "mib", "doi", "pmc", "pmid", "pet",
    "spect", "mri", "and", "the", "for", "with",
}
_AMINO = {
    "phe", "tyr", "thr", "lys", "glu", "asp", "ala", "gly", "ser", "trp",
    "his", "arg", "pro", "val", "leu", "ile", "met", "cys", "asn", "gln",
}
_CODE_STOP = _WORD_STOP | {
    "who", "usan", "usp", "inn", "jan", "vandf", "orange", "book", "einecs",
}
_FOLD = str.maketrans({
    "\u00ad": "-", "\u2010": "-", "\u2011": "-", "\u2012": "-", "\u2013": "-",
    "\u2014": "-", "\u2212": "-", "\ufe63": "-", "\uff0d": "-",
    "\u00a0": " ",
    "α": "a", "β": "b", "γ": "g", "δ": "d", "ε": "e",
    "Α": "A", "Β": "B", "Γ": "G", "Δ": "D",
    "⁰": "0", "¹": "1", "²": "2", "³": "3", "⁴": "4",
    "⁵": "5", "⁶": "6", "⁷": "7", "⁸": "8", "⁹": "9",
    "₀": "0", "₁": "1", "₂": "2", "₃": "3", "₄": "4",
    "₅": "5", "₆": "6", "₇": "7", "₈": "8", "₉": "9",
})
_nlp = None


class ContextError(RuntimeError):
    """The local NER model could not be loaded."""


def tracer_variants(entity_id: str, names: list[str]) -> list[str]:
    """Forms of this tracer worth searching for. Registry codes are left out."""

    found: list[str] = []
    seen: set[str] = set()

    def add(value: str, *, element: bool = False, chelator: bool = False) -> None:
        text = _canon(value)
        key = re.sub(r"[^a-z0-9]+", "", text.casefold())
        short_code = re.fullmatch(r"[A-Za-z]{1,3}-\d{1,2}", text) is not None
        if key in seen or len(key) < 2 or (len(key) < 3 and not short_code):
            return
        if key in _SYMBOLS or key in _FILLERS:
            return
        if key in _CHELATORS and not chelator:
            return
        if key in _ELEMENT_WORDS and not element:
            return
        if not re.search(r"[A-Za-z]", text):
            return
        seen.add(key)
        found.append(text)

    entity_names = _entity_names(entity_id)
    entity_keys = set()
    for value, element in entity_names:
        before = len(found)
        add(value, element=element, chelator=value.casefold() in _CHELATORS)
        if len(found) > before:
            entity_keys.add(re.sub(r"[^a-z0-9]+", "", found[-1].casefold()))
    for name in names:
        if name.strip() == entity_id.strip() or not _usable_synonym(name):
            continue
        for value in _synonym_names(name):
            add(value)
    return _drop_numbered_stems(found, entity_keys)


def extract_context(paper: QueryPaper, names: list[str], nlp=None, radius: int = WINDOW_RADIUS) -> str:
    """Text the verification calls should see, or "" when the tracer never appears."""

    sentences = _sentences(paper)
    if not sentences or not names:
        return ""
    variants = tracer_variants(names[0], names)
    if not variants:
        return ""
    tagger = nlp if nlp is not None else load_ner()
    anchors = _anchors(sentences, variants, tagger)
    if not anchors:
        return ""
    keep: set[int] = set()
    for index, sentence in enumerate(sentences):
        if sentence.section in {"title", "abstract"}:
            keep.add(index)
    count = len(sentences)
    for index in anchors:
        keep.update(range(max(0, index - radius), min(count, index + radius + 1)))
    lines = []
    for index in sorted(keep):
        sentence = sentences[index]
        text = _clip(sentence.text, variants)
        if text:
            lines.append(f"[{sentence.id}] ({sentence.section}) {text}")
    return "\n".join(lines)


def load_ner():
    """Load `en_ner_bc5cdr_md` once. `CURAGENT_NER_MODEL` may be a path."""

    global _nlp
    if _nlp is not None:
        return _nlp
    try:
        import spacy
    except ImportError as exc:
        raise ContextError("spaCy is not installed, so en_ner_bc5cdr_md cannot run.") from exc
    override = os.environ.get("CURAGENT_NER_MODEL", "").strip()
    name = override or "en_ner_bc5cdr_md"
    try:
        nlp = spacy.load(name)
    except OSError as exc:
        raise ContextError(
            "The local model en_ner_bc5cdr_md is not installed. "
            "Set CURAGENT_NER_MODEL to its path, or install the model."
        ) from exc
    for pipe in ("parser", "lemmatizer", "attribute_ruler"):
        if pipe in nlp.pipe_names:
            nlp.disable_pipe(pipe)
    _nlp = nlp
    return nlp


def _entity_names(entity_id: str) -> list[tuple[str, bool]]:
    tokens = _strip_chelators(_content_tokens(entity_id))
    if not tokens:
        return [(name, True) for name in _salt_names(entity_id)]
    glued = _glue(tokens)
    names = ["-".join(glued)]
    for token in glued:
        letters = sum(ch.isalpha() for ch in token)
        if letters >= 3 and any(ch.isdigit() for ch in token):
            names.append(token)
    cleaned = []
    for name in names:
        charge = re.fullmatch(r"(?i)(DTPA|DOTA|EDTA)\d", name)
        cleaned.append(charge.group(1) if charge else name)
    return [(name, False) for name in cleaned]


def _synonym_names(name: str) -> list[str]:
    tokens = _content_tokens(name)
    if not tokens:
        return []
    found = []
    words = [token for token in tokens if token.isalpha()]
    if (
        2 <= len(words) <= 4
        and all(len(word) >= 5 and not _formula_word(word) for word in words)
        and sum(len(word) for word in words) >= 15
    ):
        found.append("-".join(words))
    glued = _glue(tokens)
    if len(glued) == 1 and glued[0].isalpha() and not _stuck_element(glued[0]):
        token = glued[0]
        if 7 <= len(token) <= 24 and not _formula_word(token) and token.casefold() not in _WORD_STOP:
            found.append(token)
        mixed = any(ch.isupper() for ch in token) and any(ch.islower() for ch in token)
        uppers = sum(ch.isupper() for ch in token)
        acronym = re.fullmatch(r"[A-Z]{3,12}", token) is not None or (
            mixed and uppers >= 2 and 4 <= len(token) <= 12
        )
        if acronym and token.casefold() not in _ACRONYM_STOP and not _formula_word(token):
            found.append(token)
    for token in glued:
        if _stuck_element(token):
            continue
        if _good_code(token):
            found.append(token)
        elif (mixed := re.fullmatch(r"([A-Za-z]{3,})(\d{1,6})", token)) and not _formula_word(mixed.group(1)):
            stem = mixed.group(1).casefold()
            if (
                stem not in _AMINO
                and stem not in _CHELATORS
                and stem not in _CODE_STOP
                and not stem.endswith("yl")
            ):
                found.append(token)
    return found


def _salt_names(entity_id: str) -> list[str]:
    folded = _fold(entity_id)
    words = [
        word
        for word in re.findall(r"[A-Za-z]{5,}", folded)
        if word.casefold() in _ELEMENT_WORDS
    ]
    if not words:
        return []
    found = [words[0]]
    match = re.search(r"\[(\d{2,3})(m?)([A-Za-z]{1,2})\]", folded, re.I)
    if match:
        mass = match.group(1) + match.group(2).casefold()
        symbol = match.group(3)
        found.append(f"{mass}{symbol}")
        found.append(f"{symbol}-{mass}")
    return found


def _content_tokens(name: str) -> list[str]:
    text = _fold_name(name)
    text = re.sub(r"\[[^\]]*\]", " ", text)
    text = re.sub(r"\([^()]{0,24}\d[^()]{0,24}\)", " ", text)
    tokens: list[str] = []
    for token in re.findall(r"[A-Za-z0-9]+", text):
        if re.fullmatch(r"[A-Z0-9]{10}", token) and any(ch.isdigit() for ch in token):
            continue
        tokens.extend(_explode(token))
    return _drop_nuclides(tokens)


def _explode(token: str) -> list[str]:
    if re.fullmatch(r"(Rb|Tl|Ga|In|Tc|Cu|Zr|Lu|Y|Sc|Re)(Cl|Br)?", token, re.I):
        return []
    match = re.fullmatch(r"(\d{2,3})(m?)([A-Za-z].*)", token)
    if match and (match.group(1) + match.group(2)).casefold() in _MASSES:
        mass = match.group(1) + match.group(2)
        return [mass, *_explode(match.group(3))]
    glued = _split_glued(token)
    if len(glued) == 1:
        return glued
    return [part for piece in glued for part in _explode(piece)]


def _split_glued(token: str) -> list[str]:
    match = re.fullmatch(r"(Tc|Ga|In|Zr|Cu|Lu|Tl|Rb)([A-Z][A-Za-z0-9]{2,})", token)
    if match and match.group(1).casefold() in _SYMBOLS:
        return [match.group(1), match.group(2)]
    return [token]


def _stuck_element(token: str) -> bool:
    """FluorideF is fluoride with one element letter glued on. DCFPyL is a real code."""

    match = re.fullmatch(r"([A-Za-z]+)(\d+)?", token)
    if not match:
        return False
    return re.fullmatch(r"[A-Z][a-z]{4,}[A-Z]", match.group(1)) is not None


def _formula_word(word: str) -> bool:
    folded = word.casefold()
    if folded in _PHRASE_STOP:
        return True
    return any(part in folded for part in ("hydroxy", "oxo", "fluoro", "chloro"))


def _good_code(token: str) -> bool:
    match = re.fullmatch(r"([A-Za-z]{2,12})-(\d{1,6})", token)
    if not match:
        return False
    stem, number = match.group(1), match.group(2)
    # fluoranyl-3 is an IUPAC fragment. DCFPyL never reaches this check.
    if stem.casefold() in _CODE_STOP or stem.casefold() in _AMINO or _formula_word(stem):
        return False
    if stem.casefold().endswith("yl"):
        return False
    if len(stem) <= 2 and number in _MASSES and int(number) >= 18:
        return False
    if len(number) == 1 and len(stem) < 4 and not (stem.isupper() and len(stem) >= 3):
        return False
    return True


def _drop_nuclides(tokens: list[str]) -> list[str]:
    drop: set[int] = set()
    for index, token in enumerate(tokens):
        folded = token.casefold()
        if folded in _ELEMENT_WORDS or folded in _FILLERS:
            drop.add(index)
            _drop_adjacent_mass(tokens, index, drop)
            continue
        if folded in _SYMBOLS and (index == 0 or _beside_mass(tokens, index)):
            drop.add(index)
            _drop_adjacent_mass(tokens, index, drop)
    return [token for index, token in enumerate(tokens) if index not in drop]


def _drop_adjacent_mass(tokens: list[str], index: int, drop: set[int]) -> None:
    if index > 0 and _is_mass(tokens[index - 1]):
        drop.add(index - 1)
    if index + 1 < len(tokens) and _is_mass(tokens[index + 1]):
        drop.add(index + 1)


def _beside_mass(tokens: list[str], index: int) -> bool:
    return (index > 0 and _is_mass(tokens[index - 1])) or (
        index + 1 < len(tokens) and _is_mass(tokens[index + 1])
    )


def _is_mass(token: str) -> bool:
    return token.casefold() in _MASSES


def _strip_chelators(tokens: list[str]) -> list[str]:
    kept = list(tokens)
    while kept and kept[0].casefold() in _CHELATORS and _substantial(kept[1:]):
        kept = kept[1:]
    while kept and kept[-1].casefold() in _CHELATORS and _substantial(kept[:-1]):
        kept = kept[:-1]
    return kept


def _substantial(tokens: list[str]) -> bool:
    body = "".join(tokens)
    return sum(ch.isalnum() for ch in body) >= 6 and sum(ch.isalpha() for ch in body) >= 4


def _glue(tokens: list[str]) -> list[str]:
    glued: list[str] = []
    index = 0
    while index < len(tokens):
        token = tokens[index]
        if (
            index + 1 < len(tokens)
            and re.fullmatch(r"\d{1,6}", tokens[index + 1])
            and re.search(r"[A-Za-z]", token)
            and token.casefold() not in _CODE_STOP
        ):
            number = tokens[index + 1]
            digits = re.sub(r"\D", "", number)
            # 68 in "DOTATATE 68" is the isotope. 11 in "PSMA 11" is the compound.
            if number.casefold() in _MASSES and digits and int(digits) >= 18:
                glued.append(token)
                index += 2
                continue
            glued.append(f"{token}-{number}")
            index += 2
            continue
        glued.append(token)
        index += 1
    return glued


def _drop_numbered_stems(found: list[str], entity_keys: set[str]) -> list[str]:
    """Drop PSMA when the entity itself is PSMA-11. A synonym kit code must not."""

    kept = []
    for item in found:
        key = re.sub(r"[^a-z0-9]+", "", item.casefold())
        if any(
            other != key and other.startswith(key) and other[len(key):len(key) + 1].isdigit()
            for other in entity_keys
        ):
            continue
        kept.append(item)
    return kept


def _canon(value: str) -> str:
    text = " ".join(_fold(value).split()).strip(" -")
    letters = "".join(ch for ch in text if ch.isalpha())
    # FDG and fdg are the same acronym. NaF stays mixed so the pattern is not case-locked to NAF.
    if (
        letters
        and not any(ch.isdigit() for ch in text)
        and len(letters) <= 3
        and (letters.isupper() or letters.islower())
    ):
        return text.upper()
    return text


def _fold(text: str) -> str:
    """Normalize paper text. Greek letters become Latin, including a lone α."""

    text = text.translate(_FOLD)
    return re.sub(r"[\u200b\u200c\u200d\ufeff]", "", text)


def _fold_name(text: str) -> str:
    """Normalize a tracer name. A lone α is a prefix, not the letter a in αvβ6."""

    text = text.translate(_FOLD)
    text = re.sub(r"[\u200b\u200c\u200d\ufeff]", "", text)
    # Standalone greek was folded to a single letter. Drop that letter when it
    # is not glued to the rest of the name: α-methyl is "methyl", αvβ6 is "avb6".
    text = re.sub(r"(?<![A-Za-z0-9])[abgde](?![A-Za-z0-9])", " ", text, flags=re.I)
    return text


def _sentences(paper: QueryPaper) -> list[Sentence]:
    if paper.sentences:
        return list(paper.sentences)
    text = paper.full_text.strip() or paper.abstract.strip()
    if not text:
        return []
    parts = [part.strip() for part in re.split(r"(?<=[.!?])\s+", text) if part.strip()]
    return [
        Sentence(id=f"{paper.pmcid}:s{number:04d}", section="other", paragraph=number, text=part)
        for number, part in enumerate(parts, start=1)
    ]


def _anchors(sentences: list[Sentence], variants: list[str], nlp) -> set[int]:
    texts = [sentence.text for sentence in sentences]
    found = {index for index, text in enumerate(texts) if _contains_variant(text, variants)}
    capped = [text[:_SENTENCE_CAP] for text in texts]
    for index, doc in enumerate(nlp.pipe(capped, batch_size=32)):
        for ent in doc.ents:
            if ent.label_ == "CHEMICAL" and _contains_variant(ent.text, variants):
                found.add(index)
    return found


def _contains_variant(text: str, variants: list[str]) -> bool:
    folded = _fold(text)
    return any(_pattern(variant).search(folded) for variant in variants)


@lru_cache(maxsize=512)
def _pattern(variant: str) -> re.Pattern[str]:
    chunks = re.findall(r"[A-Za-z]+|\d+", _fold(variant))
    if not chunks:
        return re.compile(r"a^")
    body = r"[^A-Za-z0-9]*".join(re.escape(chunk) for chunk in chunks)
    letters = "".join(ch for ch in variant if ch.isalpha())
    sensitive = bool(letters) and letters.isupper() and len(letters) <= 3 and not any(ch.isdigit() for ch in variant)
    flags = 0 if sensitive else re.IGNORECASE
    guard = ""
    ends_with_digit = bool(re.search(r"\d$", variant))
    stem = bool(letters) and letters.isupper() and len(letters) >= 4 and not any(ch.isdigit() for ch in variant)
    if ends_with_digit or stem:
        guard = r"(?!-\d)"
    return re.compile(rf"(?<![A-Za-z0-9]){body}(?![A-Za-z0-9]){guard}", flags)


def _clip(text: str, variants: list[str]) -> str:
    if len(text) <= _SENTENCE_CAP:
        return text.strip()
    folded = _fold(text).casefold()
    position = None
    for variant in variants:
        match = _pattern(variant).search(_fold(text))
        if match and (position is None or match.start() < position):
            position = match.start()
        if position == 0:
            break
    if position is None:
        found = folded.find(_fold(variants[0]).casefold()) if variants else -1
        position = found if found >= 0 else 0
    start = max(0, position - _SENTENCE_CAP // 2)
    end = min(len(text), start + _SENTENCE_CAP)
    return text[start:end].strip()
