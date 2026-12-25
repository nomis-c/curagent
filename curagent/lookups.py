"""Names to IDs. A model has to choose from these candidates; it never types an ID itself.

UniProt REST for proteins (reviewed entries, human by default), EBI OLS4 for MONDO diseases.
"""

import json
import re
from difflib import SequenceMatcher

from curagent.http import HTTPError, get
from curagent.schema import DiseaseCandidate, ProteinCandidate

UNIPROT = "https://rest.uniprot.org/uniprotkb/search"
OLS = "https://www.ebi.ac.uk/ols4/api/search"
TAXA = {"human": "9606", "mouse": "10090", "rat": "10116"}
_FIELDS = "accession,gene_names,protein_name,organism_name,xref_geneid"
_ACCESSION = re.compile(r"^(?:[OPQ][0-9][A-Z0-9]{3}[0-9]|[A-NR-Z][0-9](?:[A-Z][A-Z0-9]{2}[0-9]){1,2})$")


def _get_json(url: str, params: dict) -> dict:
    try:
        data = json.loads(get(url, params))
    except json.JSONDecodeError as exc:
        raise HTTPError(f"HTTPError: invalid JSON from {url}") from exc
    return data if isinstance(data, dict) else {}


def _norm(s: str) -> str:
    return re.sub(r"[\s\-_]+", " ", s.lower()).strip()


def similarity(query: str, names: list[str]) -> float:
    """Best match of the query against any name, 0-1. Mostly word overlap (so "transporter 1" does not
    match "transporter member 14"), plus character similarity; containment in a short name counts high."""
    q = _norm(query)
    q_words = set(re.findall(r"[a-z0-9]+", q))
    best = 0.0
    for n in map(_norm, names):
        if not n:
            continue
        words = set(re.findall(r"[a-z0-9]+", n))
        recall = len(q_words & words) / len(q_words) if q_words else 0
        r = 0.7 * recall + 0.3 * SequenceMatcher(None, q, n).ratio()
        if len(q) >= 4 and q in n:          # contained: the shorter the name, the better
            r = max(r, 0.6 + 0.4 * len(q) / len(n))
        best = max(best, r)
    return best


def _clean(q: str) -> str:
    if not isinstance(q, str):
        raise TypeError(f"a name must be text, got {q!r}")
    return re.sub(r"[():\[\]{}\"^~*?\\/]", " ", q.replace("’", "'")).strip()


def _protein_names(r: dict) -> list[str]:
    names = []
    for g in r.get("genes", []):
        if "geneName" in g:
            names.append(g["geneName"]["value"])
        names += [s["value"] for s in g.get("synonyms", [])]
    desc = r.get("proteinDescription", {})
    for block in [desc.get("recommendedName")] + desc.get("alternativeNames", []):
        if not block:
            continue
        if "fullName" in block:
            names.append(block["fullName"]["value"])
        names += [s["value"] for s in block.get("shortNames", [])]
    seen, out = set(), []
    for n in names:
        if n.lower() not in seen:
            seen.add(n.lower())
            out.append(n)
    return out


def _uniprot_search(query: str, organism: str) -> list[dict]:
    query = f"({query}) AND (reviewed:true)"
    if organism in TAXA:
        query += f" AND (organism_id:{TAXA[organism]})"
    return _get_json(UNIPROT, {"query": query, "format": "json", "size": 25, "fields": _FIELDS}).get("results", [])


def _candidate(r: dict) -> ProteinCandidate:
    genes = [g["geneName"]["value"] for g in r.get("genes", []) if "geneName" in g]
    gene_ids = [x["id"] for x in r.get("uniProtKBCrossReferences", []) if x.get("database") == "GeneID"]
    name = (r.get("proteinDescription", {}).get("recommendedName") or {}).get("fullName", {}).get("value", "")
    return ProteinCandidate(
        uniprot=r["primaryAccession"], gene=genes[0] if genes else "", gene_id=gene_ids[0] if gene_ids else "",
        protein=name, names=_protein_names(r), organism=r.get("organism", {}).get("scientificName", ""),
    )


def protein_by_accession(accession: str) -> ProteinCandidate | None:
    """The entry of a known accession, for its gene and organism."""
    if not _ACCESSION.match(accession):
        return None
    results = _get_json(UNIPROT, {"query": f"accession:{accession}", "format": "json", "fields": _FIELDS}).get("results", [])
    return _candidate(results[0]) if results else None


def lookup_uniprot(name: str, organism: str = "human", limit: int = 5) -> list[ProteinCandidate]:
    """Exact gene name / protein-name phrase hits plus free-text hits, ranked by name similarity.
    (Free text alone ranks FGFRs above FAP; the phrase alone misses GLUT1 = SLC2A1.)"""
    n = _clean(name)
    results, seen = [], set()
    for r in _uniprot_search(f'gene_exact:"{n}" OR protein_name:"{n}"', organism) + _uniprot_search(n, organism):
        if r["primaryAccession"] not in seen:
            seen.add(r["primaryAccession"])
            results.append(r)
    out = [_candidate(r) for r in results]
    # exact name first ("PSMA" -> FOLH1 before PSMA8), then the most similar names
    key = name.strip().lower()
    out.sort(key=lambda c: (key not in {n.lower() for n in c.names}, -similarity(name, c.names)))
    return out[:limit]


def _mondo_search(name: str, exact: bool = False) -> list[DiseaseCandidate]:
    """OLS4 hits. `exact` matches a whole label or synonym. The broad search misses general terms behind subtypes."""
    q = _clean(name)
    singular = re.sub(r"(?<=[a-rt-z])s$", "", q.replace("tumour", "tumor"))
    params = {"ontology": "mondo", "rows": 30, "queryFields": "label,synonym", "fieldList": "obo_id,label,synonym"}
    found: dict[str, DiseaseCandidate] = {}
    for query in dict.fromkeys([q, singular]) if exact else [q]:
        data = _get_json(OLS, {"q": query, **params, **({"exact": "true"} if exact else {})})
        for d in data.get("response", {}).get("docs", []):
            mondo, label = str(d.get("obo_id", "")), d.get("label", "")
            if mondo.startswith("MONDO:") and "non-human animal" not in label:
                found.setdefault(mondo, DiseaseCandidate(mondo=mondo, label=label, synonyms=d.get("synonym") or []))
    return list(found.values())


def lookup_mondo(name: str, limit: int = 5) -> list[DiseaseCandidate]:
    """Exact label, then exact synonym first; hereditary/susceptibility entries last unless asked for."""
    q = _clean(name)
    out = list({c.mondo: c for c in _mondo_search(name, exact=True) + _mondo_search(name)}.values())
    key = name_key(q)
    genetic = re.compile(r"susceptibility|familial|hereditary|syndrome")

    def rank(c: DiseaseCandidate) -> tuple:
        return (name_key(c.label) != key, key not in {name_key(s) for s in c.synonyms},
                bool(genetic.search(c.label.lower())) and not genetic.search(key),
                -round(similarity(q, [c.label] + c.synonyms), 1))

    out.sort(key=rank)
    return out[:limit]


def name_key(name: str) -> str:
    """A disease name without spelling differences: case, hyphens, plural s, tumour/tumor, anaemia/anemia."""
    text = _norm(name.replace("’", "'")).replace("tumour", "tumor").replace("ae", "e").replace("oe", "e")
    return re.sub(r"(?<=[^s])s\b", "", text)


def exact_mondo(name: str) -> DiseaseCandidate | None:
    """The one term with this label, or the one term with this synonym. Similar names do not count."""
    # "Multiple myeloma (MM)", "Neuroendocrine tumour, NOS" (not otherwise specified: the general term)
    name = re.sub(r"\s*\([A-Za-z]*[A-Z][A-Za-z]*\)$|,?\s+NOS$", "", name)
    key = name_key(name)
    for exact in (True, False):
        found = _mondo_search(name, exact)
        for matches in (
            [c for c in found if name_key(c.label) == key],
            [c for c in found if key in {name_key(s) for s in c.synonyms}],
        ):
            if matches:
                return matches[0] if len(matches) == 1 else None
    return None
