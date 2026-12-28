"""Recognise an entity's name in text.

Papers write [68Ga]Ga-PSMA-11 as "68Ga-PSMA-11", "PSMA 11", or an abbreviation of their own.
"""

import re

from curagent.schema import Entity
from curagent.usecase import UseCase

# Synonyms that never appear as a name in running text (registry codes, CAS numbers, ...)
_CODE = re.compile(r"^(\d+-\d+-\d|CHEBI:|CHEMBL|SCHEMBL|DTXSID|DTXCID|UNII|NSC|AKOS|ZINC|[A-Z0-9]{10}$|\d+$)")
_SEP = r"[\s\-\u2010-\u2015_\[\]()]*"
# right boundary also refuses "-<digit>": the name "68Ga-PSMA" must not match inside "68Ga-PSMA-617"
_BOUND_L, _BOUND_R = r"(?<![A-Za-z0-9])", r"(?![A-Za-z0-9]|[\-\u2010-\u2015]\d)"


def name_variants(entity: Entity, uc: UseCase) -> list[str]:
    """Names to look for in text: the table name, its core name (use case rule), and usable synonyms."""
    names = [entity.entity_id]
    core = uc.core_name(entity.entity_id)
    if core and len(re.sub(r"[^A-Za-z0-9]", "", core)) >= 3:
        names.append(core)
    names += uc.extra_names(entity.entity_id)
    for s in entity.synonyms:
        if 3 <= len(s) <= 60 and not _CODE.match(s):
            names.append(s)
    seen, out = set(), []
    for n in names:
        key = re.sub(r"[^a-z0-9]", "", n.lower())
        if key and key not in seen:
            seen.add(key)
            out.append(n)
    return out


def _case_sensitive(name: str) -> bool:
    """Short names without lower case ("ACT", "MET", "WAS", "PSA") match only as written: case-insensitive
    they would match the English words "act", "met", "was" and let check 1 accept any sentence.
    A digit makes a name unword-like ("MRP2", "GLUT1", "CD8A"), and papers write those in any case."""
    return (not re.search(r"[a-z]", name) and not re.search(r"\d", name)
            and len(re.sub(r"[^A-Za-z0-9]", "", name)) <= 6)


# Papers write a Greek letter where a database spells it out, and the other way round.
_GREEK = {"\u03b1": "alpha", "\u03b2": "beta", "\u03b3": "gamma", "\u03b4": "delta", "\u03b5": "epsilon",
          "\u03b6": "zeta", "\u03b7": "eta", "\u03b8": "theta", "\u03ba": "kappa", "\u03bb": "lambda",
          "\u03bc": "mu", "\u03c3": "sigma", "\u03c4": "tau", "\u03c6": "phi", "\u03c7": "chi",
          "\u03c9": "omega"}
_LATIN = {word: letter for letter, word in _GREEK.items()}
# a part is cut where a Greek letter stands and at every letter-digit border: "GLUT1" also matches "GLUT-1"
_TOKEN = re.compile(r"[" + "".join(_GREEK) + r"]|\d+|[^\W\d_]+|[^\w\s]+", re.UNICODE)


def _token_regex(token: str) -> str:
    """One piece of a name: a Greek letter and its spelled-out name count as the same piece."""
    both = _GREEK.get(token) or _LATIN.get(token.lower())
    if both:
        return f"(?:{re.escape(token)}|{re.escape(both)})"
    return re.escape(token)


def _to_regex(name: str) -> str:
    """'PSMA-11' -> regex that also matches 'PSMA 11', 'PSMA11', '[68Ga]Ga-PSMA-11' ...
    '\u03b1-synuclein' also matches 'alpha-synuclein', 'GLUT1' also matches 'GLUT-1'."""
    parts = [_token_regex(token) for part in re.split(r"[\s\-\u2010-\u2015_\[\]()]+", name) if part
             for token in _TOKEN.findall(part)]
    body = _BOUND_L + _SEP.join(parts) + "s?" + _BOUND_R  # "AMPA receptors" is the same protein
    return f"(?-i:{body})" if _case_sensitive(name) else body


def terms_regex(terms: list[str]) -> re.Pattern:
    """One pattern for a list of names (longest first); case-insensitive except for short upper-case names."""
    terms = sorted({t for t in terms if t and t.strip()}, key=len, reverse=True)
    if not terms:
        return re.compile(r"(?!x)x")  # matches nothing
    return re.compile("|".join(_to_regex(t) for t in terms), re.I)


class NameMatcher:
    """Finds an entity's mentions in text, including abbreviations a paper defines for it."""

    def __init__(self, names: list[str]):
        self.names = names
        self.pattern = terms_regex(self.names)

    def mentions(self, text: str) -> bool:
        return bool(self.pattern.search(text))

    def with_abbreviations(self, abbreviations: dict[str, str]) -> "NameMatcher":
        """A matcher that also accepts short forms whose long form names the entity (per paper)."""
        extra = [sf for sf, lf in abbreviations.items() if self.pattern.search(lf)]
        if not extra:
            return self
        return NameMatcher(self.names + extra)

    @classmethod
    def of(cls, entity: Entity, uc: UseCase) -> "NameMatcher":
        return cls(name_variants(entity, uc))
