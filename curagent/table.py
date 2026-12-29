"""Write findings into the empty cells of the input table.

Three tables come out, each with the evidence for every new value and a list of things to check:

- `agent_unreviewed` and `pipeline_unreviewed`: what the judge supports, from the newest completed runs.
  One extra column says whether a person has confirmed the row.
- `reviewed`: only findings a person accepted, from either mode. Same columns as the input.

A cell that already has a value is never changed. A finding that contradicts it is listed instead.
"""

from __future__ import annotations

import csv
import io
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path

from curagent.config import config
from curagent.entities import row_id
from curagent.files import atomic_write
from curagent.http import HTTPError
from curagent.literature import search_papers
from curagent.lookups import exact_mondo, lookup_mondo, name_key, protein_by_accession
from curagent.schema import NO_TARGET, FindingRecord, Paper
from curagent.store import load_findings, load_runs, newest_runs, paper_url

TARGET, GENE, SPECIES, MECHANISM = "Target protein_ID", "Target gene_ID", "Target_species", "Mechanism"
DISEASE, DISEASE_ID, YEAR, LEVEL, SOURCE = "Disease name", "Disease_ID", "Year", "Evidence Level", "Source (URL)"
STATUS = "Curation status"
FILLED = (STATUS, TARGET, GENE, SPECIES, MECHANISM, DISEASE, DISEASE_ID, YEAR, SOURCE)  # what a run can change
NO_TARGET_TEXT = "no protein target"
REVIEWED = "reviewed"
EVIDENCE_COLUMNS = ["Entity_ID", "Row", "Column", "Value", "Origin", "Review", "Paper", "Sentence IDs", "Quote", SOURCE, "Finding"]
CHECK_COLUMNS = ["Entity_ID", "Column", "In table", "Found", "Reason", "Paper", "Quote", SOURCE, "Finding"]
LOOKUP_WORKERS = 8
LOOKUP_FAILURES = 5  # then the service counts as down, so a click in the review screen does not wait for it


@dataclass
class Result:
    fieldnames: list[str]
    rows: list[dict[str, str]] = field(default_factory=list)
    evidence: list[dict[str, str]] = field(default_factory=list)
    to_check: list[dict[str, str]] = field(default_factory=list)


def table_name(mode: str) -> str:
    return f"{mode}_unreviewed"


def build(
    table: Path,
    findings: list[FindingRecord],
    modes: dict[str, str],
    status: bool = False,
    doubtful: list[FindingRecord] | None = None,
) -> Result:
    """`findings` go into the table. `doubtful` ones are only listed. `modes` maps a run ID to its mode."""

    with table.open(newline="", encoding="utf-8") as handle:
        reader = csv.DictReader(handle, restval="")
        fieldnames = list(reader.fieldnames or [])
        rows = list(reader)
    builder = _Builder(fieldnames, rows, modes)
    by_entity: dict[str, list[FindingRecord]] = defaultdict(list)
    for record in findings:
        if record.fills_cell:  # other roles only document traps
            by_entity[record.entity_id].append(record)
    for entity_id in list(builder.blocks):
        about_target = builder.targets(entity_id, by_entity[entity_id])
        builder.diseases(entity_id, by_entity[entity_id])
        # The links of a disease row count as evidence for that disease, so papers about the target stay out of it.
        # The evidence file has them for every tracer.
        without_disease = [row for row in builder.blocks[entity_id] if not (row.get(DISEASE) or "").strip()]
        builder.link(without_disease, about_target)
    builder.unmatched_names()
    for record in doubtful or []:
        if record.entity_id in builder.blocks:
            builder.doubt(record)
    return builder.result(status)


class _Lookups:
    """UniProt entries of the known targets and exact MONDO terms of the known diseases, fetched once."""

    def __init__(self, accessions: list[str], names: list[str]):
        self.proteins = self.fetch("UniProt", protein_by_accession, accessions)
        self.diseases = self.fetch("MONDO", exact_mondo, names)

    @staticmethod
    def fetch(service: str, function, keys: list[str]) -> dict:
        failures: list[str] = []

        def one(key: str):
            if len(failures) >= LOOKUP_FAILURES:
                return HTTPError(service)
            try:
                return function(key)
            except HTTPError as exc:
                failures.append(key)
                return exc

        with ThreadPoolExecutor(max_workers=LOOKUP_WORKERS) as pool:
            return dict(zip(keys, pool.map(one, keys)))


class _Builder:
    def __init__(self, fieldnames: list[str], rows: list[dict[str, str]], modes: dict[str, str]):
        self.fieldnames = fieldnames
        self.modes = modes
        self.blocks: dict[str, list[dict[str, str]]] = {}
        self.order: list[list[dict[str, str]]] = []  # keeps rows without an ID in place
        for row in rows:
            entity_id = row_id(row, fieldnames)
            if entity_id and entity_id in self.blocks:
                self.blocks[entity_id].append(row)
                continue
            block = [row]
            self.order.append(block)
            if entity_id:
                self.blocks[entity_id] = block
        accessions = {a: None for row in rows for a in _split(row.get(TARGET))} if SPECIES in fieldnames else {}
        names = {}
        if DISEASE_ID in fieldnames:
            names = {row[DISEASE]: None for row in rows if row.get(DISEASE) and not row[DISEASE_ID]}
        self.lookups = _Lookups(list(accessions), list(names))
        self.used: dict[int, list[FindingRecord]] = defaultdict(list)  # id(row) -> findings that filled a cell in it
        self.looked_up: set[int] = set()
        self.evidence: list[tuple[dict[str, str], dict[str, str]]] = []
        self.checks: list[dict[str, str]] = []
        self.no_match: dict[str, list[str]] = {}

    # --- writing ---

    def put(self, rows: list[dict[str, str]], column: str, value: str, records: list[FindingRecord]) -> bool:
        """Fill the empty cells of `column`. No records means the value comes from a lookup alone."""

        if column not in self.fieldnames or not value:
            return False
        empty = [row for row in rows if not (row.get(column) or "").strip()]
        if not empty:
            return False
        for row in empty:
            row[column] = value
            if records:
                self.used[id(row)] += records
            else:
                self.looked_up.add(id(row))
        first = empty[0]
        line = {"Entity_ID": row_id(first, self.fieldnames), "Column": column, "Value": value}
        for record in records:
            origin = {"Origin": self.modes.get(record.run_id, ""), "Review": record.review}
            self.evidence.append((first, {**line, **origin, **_source(record)}))
        if not records:
            self.evidence.append((first, {**line, "Origin": "lookup"}))
        return True

    def link(self, rows: list[dict[str, str]], records: list[FindingRecord]) -> None:
        if SOURCE not in self.fieldnames:
            return
        for row in rows:
            links = _split(row.get(SOURCE))
            links += [url for url in dict.fromkeys(paper_url(r.pmcid) for r in records) if url not in links]
            row[SOURCE] = ";".join(links)

    def check(self, entity_id: str, column: str, known: str, found: str, reason: str, record: FindingRecord | None = None) -> None:
        line = {"Entity_ID": entity_id, "Column": column, "In table": known, "Found": found, "Reason": reason}
        self.checks.append({**line, **(_source(record) if record else {})})

    # --- targets ---

    def targets(self, entity_id: str, records: list[FindingRecord]) -> list[FindingRecord]:
        """Fill the target columns. Returns the findings whose papers a row may cite for it."""

        rows = self.blocks[entity_id]
        found: dict[str, list[FindingRecord]] = defaultdict(list)
        without = []
        for record in records:
            if record.finding.kind != "target":
                continue
            if record.finding.relation == NO_TARGET:
                without.append(record)
            elif record.finding.uniprot:
                found[record.finding.uniprot].append(record)
        known = list(dict.fromkeys(a for row in rows for a in _split(row.get(TARGET))))
        filled = False
        if known:
            for accession, support in found.items():
                if accession not in known:
                    self.check(entity_id, TARGET, ";".join(known), _protein(support[0]), "another target was found", support[0])
            if without:
                self.check(entity_id, TARGET, ";".join(known), NO_TARGET_TEXT, "the table has a target", without[0])
        elif found:
            everything = [record for support in found.values() for record in support]
            filled |= self.put(rows, TARGET, ";".join(found), everything)
            genes = [support[0].gene_id for support in found.values()]
            filled |= self.put(rows, GENE, ";".join(gene for gene in genes if gene), everything)
            for accession, gene in zip(found, genes):
                if not gene and GENE in self.fieldnames:
                    self.check(entity_id, GENE, "", accession, "UniProt lists no gene ID", found[accession][0])
            if without:
                self.check(entity_id, MECHANISM, "", NO_TARGET_TEXT, "a protein target was found too", without[0])
        elif without:
            return without if self.put(rows, MECHANISM, NO_TARGET_TEXT, without) else []
        targets = known or list(found)
        self._species(entity_id, rows, targets, found if not known else {})
        filled |= self._mechanism(entity_id, rows, targets, found)
        return [r for accession in targets for r in found.get(accession, [])] if filled else []

    def _species(self, entity_id: str, rows, targets: list[str], found: dict[str, list[FindingRecord]]) -> None:
        """The organism of the UniProt entries. The species of a study says nothing about the target."""

        if SPECIES not in self.fieldnames or not targets or all((row.get(SPECIES) or "").strip() for row in rows):
            return
        new = [accession for accession in targets if accession not in self.lookups.proteins]
        self.lookups.proteins.update(self.lookups.fetch("UniProt", protein_by_accession, new))
        entries = [self.lookups.proteins[accession] for accession in targets]
        for accession, entry in zip(targets, entries):
            if isinstance(entry, HTTPError):
                self.check(entity_id, SPECIES, "", accession, "UniProt was not reachable, run `curagent export` again")
            elif entry is None or not entry.organism:
                self.check(entity_id, SPECIES, "", accession, "UniProt has no such entry")
            else:
                continue
            return
        self.put(rows, SPECIES, _combine([entry.organism for entry in entries]), [r for s in found.values() for r in s])

    def _mechanism(self, entity_id: str, rows, targets: list[str], found: dict[str, list[FindingRecord]]) -> bool:
        words: dict[str, str] = {}
        support = []
        for accession in targets:
            by_relation: dict[str, list[FindingRecord]] = defaultdict(list)
            for record in found.get(accession, []):
                by_relation[(record.finding.relation or "").replace("_", " ")].append(record)
            if not by_relation:
                continue
            # The relation with the most papers wins, the first one on a tie.
            words[accession] = max(by_relation, key=lambda word: len({r.pmcid for r in by_relation[word]}))
            for word, claims in by_relation.items():
                if word == words[accession]:
                    support += claims
                else:
                    reason = f"the table says {words[accession]}, which has at least as many papers"
                    self.check(entity_id, MECHANISM, "", f"{word} ({accession})", reason, claims[0])
        if not words:
            return False
        if len(words) == len(targets):
            value = _combine([words[accession] for accession in targets])
        else:
            value = ";".join(f"{word} ({accession})" for accession, word in words.items())
        return self.put(rows, MECHANISM, value, support)

    # --- diseases ---

    def diseases(self, entity_id: str, records: list[FindingRecord]) -> None:
        rows = self.blocks[entity_id]
        copied = list(self.used[id(rows[0])])  # findings behind the target columns, which a new row takes over
        present: set[str] = set()
        for row in rows:
            name = row.get(DISEASE) or ""
            if not name:
                continue
            if DISEASE_ID in self.fieldnames and not row[DISEASE_ID]:
                term = self.lookups.diseases.get(name)
                if isinstance(term, HTTPError):
                    self.check(entity_id, DISEASE_ID, name, "", "MONDO was not reachable, run `curagent export` again")
                elif term is None:
                    entities = self.no_match.setdefault(name, [])
                    if entity_id not in entities:
                        entities.append(entity_id)
                else:
                    self.put([row], DISEASE_ID, term.mondo, [])
            present |= {name_key(name), row.get(DISEASE_ID) or name_key(name)}
        found: dict[str, list[FindingRecord]] = defaultdict(list)
        for record in records:
            if record.finding.kind == "disease" and record.finding.mondo:
                found[record.finding.mondo].append(record)
        for mondo, support in found.items():
            names = {name_key(n) for r in support for n in (r.disease_label, r.finding.disease_name or "", *r.disease_synonyms) if n}
            if mondo in present or names & present:
                continue
            present |= names | {mondo}
            row = next((row for row in rows if not (row.get(DISEASE) or "").strip()), None)
            if row is None:
                row = dict(rows[0])
                self.used[id(row)] += copied
                for column in (DISEASE, DISEASE_ID, YEAR, LEVEL, SOURCE):
                    if column in row:
                        row[column] = ""
                rows.append(row)
            label = support[0].disease_label or support[0].finding.disease_name or ""
            self.put([row], DISEASE, label[:1].upper() + label[1:], support)
            self.put([row], DISEASE_ID, mondo, support)
            if all(_doubtful_id(record) for record in support) and DISEASE_ID in self.fieldnames:
                written = support[0].finding.disease_name
                self.check(entity_id, DISEASE_ID, "", f"{mondo} {label}", f"the paper says '{written}', check the ID", support[0])
            years = [year for year in (_year(r.pmcid) for r in support) if year]
            if years:
                self.put([row], YEAR, str(min(years)), support)
            self.link([row], support)

    def unmatched_names(self) -> None:
        for name, entities in self.no_match.items():
            try:
                closest = lookup_mondo(name, limit=1)
            except HTTPError:
                closest = []
            found = f"{closest[0].mondo} {closest[0].label}" if closest else ""
            self.check(";".join(entities), DISEASE_ID, name, found, "no exact MONDO name, closest match shown")

    # --- result ---

    def doubt(self, record: FindingRecord) -> None:
        if record.judgement is None:
            reason = "not judged yet, run `curagent judge`"
        else:
            reason = f"judge: {record.judgement.verdict}, {record.judgement.reason}"
        finding = record.finding
        if finding.kind == "disease":
            column, found = DISEASE, f"{finding.mondo} {record.disease_label or finding.disease_name}"
        elif finding.relation == NO_TARGET:
            column, found = MECHANISM, NO_TARGET_TEXT
        else:
            column, found = TARGET, _protein(record)
        self.check(record.entity_id, column, "", found, reason, record)

    def result(self, status: bool) -> Result:
        rows = [row for block in self.order for row in block]
        numbers = {id(row): str(number) for number, row in enumerate(rows, start=2)}  # row 1 is the header
        evidence = [{**line, "Row": numbers[id(row)]} for row, line in self.evidence]
        if status:
            for row in rows:
                row[STATUS] = self._status(row)
        return Result(self.fieldnames + ([STATUS] if status else []), rows, evidence, self.checks)

    def _status(self, row: dict[str, str]) -> str:
        used = self.used.get(id(row))
        if used:
            return REVIEWED if all(record.review == "accepted" for record in used) else "unreviewed"
        return "lookup" if id(row) in self.looked_up else ""


def write_tables(table: Path, root: Path, only: str | None = None) -> dict[str, Result]:
    """Write the result tables of one use case. A mode that never ran gets no table."""

    every_run = load_runs(root / "runs")
    runs = newest_runs(every_run)
    all_modes = {run.run_id: run.mode for run in every_run}
    findings = [record for record in load_findings(root / "findings.jsonl") if record.fills_cell]
    results = {}
    for mode in ("agent", "pipeline"):
        counting = {run.run_id for run in runs if run.mode == mode}
        if not counting or only not in (None, table_name(mode)):
            continue
        open_ = [r for r in findings if r.run_id in counting and r.review != "rejected"]
        results[table_name(mode)] = build(
            table, [r for r in open_ if _supported(r)], all_modes, status=True, doubtful=[r for r in open_ if not _supported(r)]
        )
    if only in (None, REVIEWED):
        results[REVIEWED] = build(table, [r for r in findings if r.review == "accepted"], all_modes)
    for name, result in results.items():
        folder = config.result_dir / name
        _write(folder / f"{table.stem}.csv", result.fieldnames, result.rows)
        _write(folder / f"{table.stem}_evidence.csv", EVIDENCE_COLUMNS, result.evidence)
        _write(folder / f"{table.stem}_to_check.csv", CHECK_COLUMNS, result.to_check)
    return results


def _supported(record: FindingRecord) -> bool:
    """A person's yes counts more than the judge's no."""

    judgement = record.judgement
    judged = judgement is not None and judgement.verdict == "supported" and judgement.relation_ok and judgement.role_ok
    return record.review == "accepted" or judged


def _write(path: Path, fieldnames: list[str], rows: list[dict[str, str]]) -> None:
    out = io.StringIO()
    writer = csv.DictWriter(out, fieldnames=fieldnames, restval="", extrasaction="ignore", lineterminator="\n")
    writer.writeheader()
    writer.writerows(rows)
    atomic_write(path, out.getvalue())


def _source(record: FindingRecord) -> dict[str, str]:
    return {
        "Paper": record.pmcid,
        "Sentence IDs": ";".join(sentence.id for sentence in record.evidence),
        "Quote": " ".join(sentence.text for sentence in record.evidence),
        SOURCE: paper_url(record.pmcid),
        "Finding": record.id,
    }


def _doubtful_id(record: FindingRecord) -> bool:
    """Check 1 did not find the MONDO name in the sentences, and it is not just another spelling."""

    names = {name_key(name) for name in (record.disease_label, *record.disease_synonyms)}
    warned = any("check the mapping" in warning for warning in record.warnings)
    return warned and name_key(record.finding.disease_name or "") not in names


def _protein(record: FindingRecord) -> str:
    return f"{record.finding.uniprot} ({record.gene or record.finding.target_name})"


def _split(cell: str | None) -> list[str]:
    return [part.strip() for part in (cell or "").split(";") if part.strip()]


def _combine(values: list[str]) -> str:
    return values[0] if len(set(values)) == 1 else ";".join(values)


def _year(pmcid: str) -> int | None:
    path = config.papers_dir / f"{pmcid}.json"
    year = Paper.model_validate_json(path.read_text(encoding="utf-8")).year if path.is_file() else None
    if year:
        return year
    try:  # many full-text files have no year, the search record has it
        return next((hit.year for hit in search_papers(f"PMCID:{pmcid}", 1) if hit.pmcid == pmcid), None)
    except HTTPError:
        return None
