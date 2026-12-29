"""Review screen: `streamlit run app.py --server.address localhost`

Table    the result tables, only the rows with new values, with evidence and open questions
Review   accept or reject a finding, grouped by value; a click saves the decision, `Update tables` writes the tables
Compare  agent, fixed pipeline and plain model next to each other
Runs     every tool call of a run

Reads findings.jsonl, runs/*.json, baselines/l0.jsonl and pre_review.csv of the use case. A decision writes review,
reviewed_at and review_seconds. A pause of more than 10 minutes counts as a break.
"""

import csv
import html
import json
import re
from datetime import datetime, timezone
from pathlib import Path

from curagent.config import config
from curagent.entities import load_entities
from curagent.files import data_dir, usecase_dir, usecase_name
from curagent.names import NameMatcher, terms_regex
from curagent.schema import NO_TARGET, Entity, FindingRecord
from curagent.store import Run, load_findings, load_l0, load_runs, newest_runs, paper_url, review_gap_seconds, update_review
from curagent.table import FILLED, REVIEWED, table_name, write_tables
from curagent.usecases import USECASES

# papers, cache, and queries are shared. input holds source tables. None of them is a use case.
_SHARED_DIRS = {"cache", "input", "papers", "queries"}
VERDICT = {"supported": "🟢", "partial": "🟡", "unsupported": "🔴"}
STUDY = ["human", "animal", "in_vitro", "review"]
REVIEW = {"accepted": "✅", "rejected": "❌", "pending": ""}
PRE_REVIEW = {"clear": ("success", "clear"), "unsure": ("warning", "unsure"), "wrong": ("error", "probably wrong")}
# Streamlit has one colour for all primary buttons. It adds the key of a button to the page as the class st-key-<key>.
BUTTON_COLORS = "<style>" + "".join(
    f"""
[class*="st-key-{name}-"] button:enabled {{ background: {color}; border-color: {color}; color: #fff; }}
[class*="st-key-{name}-"] button:enabled:is(:hover, :active) {{ background: {dark}; border-color: {dark}; color: #fff; }}
""" for name, color, dark in (("accept", "#1a7f37", "#116329"), ("reject", "#cf222e", "#a40e26"))) + "</style>"
TABLES = {
    "Agent, unreviewed": table_name("agent"),
    "Pipeline, unreviewed": table_name("pipeline"),
    "Reviewed": REVIEWED,
}


def usecase_choices() -> list[str]:
    root = data_dir()
    if not root.exists():
        return [usecase_name()]
    names = sorted(
        path.name
        for path in root.iterdir()
        if path.is_dir() and path.name not in _SHARED_DIRS and not path.name.startswith(".")
    )
    return names or [usecase_name()]


def highlight(text: str, entity: re.Pattern, other: re.Pattern) -> str:
    """Escaped text with the entity in blue and the protein or disease in orange."""

    spans = [(*m.span(), "#cfe3ff") for m in entity.finditer(text)] + [(*m.span(), "#ffe1b8") for m in other.finditer(text)]
    out, position = [], 0
    for start, end, color in sorted(spans):
        if start < position:
            continue
        out.append(html.escape(text[position:start]))
        out.append(f"<mark style='background:{color};color:#111'>{html.escape(text[start:end])}</mark>")
        position = end
    return "".join(out) + html.escape(text[position:])


def value_of(record: FindingRecord) -> str:
    finding = record.finding
    if finding.kind == "disease":
        return record.disease_label or finding.disease_name or ""
    if finding.relation == NO_TARGET:
        return "no protein target"
    return record.gene or finding.target_name or ""


def describe(record: FindingRecord) -> str:
    finding = record.finding
    if finding.kind == "disease":
        return f"studied in **{value_of(record)}** ({finding.mondo}) · {finding.disease_role}"
    if finding.relation == NO_TARGET:
        return "**no protein target**"
    link = f"[{finding.uniprot}](https://www.uniprot.org/uniprotkb/{finding.uniprot}/entry)"
    return f"{(finding.relation or '').replace('_', ' ')} **{value_of(record)}** ({link}) · {finding.protein_role}"


def value_key(record: FindingRecord) -> tuple[str, str, str]:
    """Findings with the same key propose the same value for the same entity."""

    finding = record.finding
    if finding.kind == "disease":
        return record.entity_id, "disease", finding.mondo or value_of(record)
    return record.entity_id, "target", NO_TARGET if finding.relation == NO_TARGET else finding.uniprot or value_of(record)


def is_missing(record: FindingRecord, entity: Entity | None) -> bool:
    """The source table has no target, or no disease, for this entity yet."""

    if entity is None:
        return True
    return not (entity.known_diseases if record.finding.kind == "disease" else entity.known_uniprot)


def by_value(records: list[FindingRecord]) -> list[list[FindingRecord]]:
    """One group per value, targets before diseases. The best evidence comes first in its group."""

    def quality(record: FindingRecord) -> tuple[int, int, int]:
        verdict = list(VERDICT).index(record.judgement.verdict) if record.judgement else len(VERDICT)
        return verdict, len(record.warnings), STUDY.index(record.finding.study_type)

    groups: dict[tuple[str, str, str], list[FindingRecord]] = {}
    for record in sorted(records, key=quality):
        groups.setdefault(value_key(record), []).append(record)
    return sorted(groups.values(), key=lambda group: (group[0].finding.kind == "disease", value_of(group[0]).lower()))


def badge(record: FindingRecord) -> str:
    verdict = VERDICT.get(record.judgement.verdict, "") if record.judgement else "⚪"
    return f"{verdict}{REVIEW[record.review]} {value_of(record)}"


def read_csv(path: Path) -> list[dict[str, str]]:
    if not path.is_file():
        return []
    with path.open(newline="", encoding="utf-8") as handle:
        return list(csv.DictReader(handle))


def tables_outdated(findings: Path, stem: str) -> bool:
    """findings.jsonl changed after the tables were written. The reviewed table's last file marks a complete write."""

    last = config.result_dir / REVIEWED / f"{stem}_to_check.csv"
    if not findings.is_file():
        return False
    return not last.is_file() or findings.stat().st_mtime_ns > last.stat().st_mtime_ns


def main() -> None:
    import streamlit as st

    @st.cache_resource(max_entries=4, show_spinner=False)
    def cached_runs(folder: str, changed: int) -> list[Run]:
        """Reading hundreds of run files takes about a second. `changed` is new whenever a run file is written."""

        return load_runs(Path(folder))

    st.set_page_config(page_title="curagent", layout="wide")
    st.html(BUTTON_COLORS)
    with st.sidebar:
        choices = [name for name in usecase_choices() if name in USECASES] or [usecase_name()]
        choice = st.selectbox("Use case", choices, index=choices.index(usecase_name()) if usecase_name() in choices else 0)
    if choice not in USECASES:
        st.error(f"Unknown use case: {choice}")
        return
    uc, root, source = USECASES[choice], usecase_dir(choice), USECASES[choice].table()
    entities = load_entities(source) if source.is_file() else {}
    records = load_findings(root / "findings.jsonl")
    runs_dir = root / "runs"
    # A run file is renamed into place, which changes the time of the folder.
    all_runs = cached_runs(str(runs_dir), runs_dir.stat().st_mtime_ns) if runs_dir.is_dir() else []
    modes = {run.run_id: run.mode for run in all_runs}
    newest = {run.run_id for run in newest_runs(all_runs)}
    # An older run of the same tracer is replaced by the newer one. What a person decided stays.
    # Optional advice per value, written outside the app. It decides nothing.
    advice = {(line["Entity_ID"], line["Kind"], line["Value"]): line for line in read_csv(root / "pre_review.csv")}
    current = [r for r in records if r.run_id in newest or r.review != "pending"]
    with st.sidebar:
        st.caption(f"{len(entities)} {uc.entity}s in {source}")
        st.write(f"{len(newest)} runs, {len(current)} findings")
        st.write(f"{sum(r.review == 'pending' and r.fills_cell for r in current)} waiting for review")
    if not entities:
        st.error(f"No table at {source}")

    def update_tables() -> None:
        try:
            write_tables(source, root)
        except OSError as exc:  # on Windows a table that is open in Excel cannot be replaced
            st.session_state["table_error"] = f"The tables were not updated: {exc}. Close the file and press Update tables."
        else:
            st.session_state.pop("table_error", None)

    def decide(record_id: str, decision: str) -> None:
        now = datetime.now(timezone.utc)
        seconds = review_gap_seconds(st.session_state.get("last_review_at"), now)
        update_review(root / "findings.jsonl", record_id, decision, now.isoformat(timespec="seconds"), seconds)
        st.session_state["last_review_at"] = now

    def card(record: FindingRecord, key: str = "", buttons: bool = False) -> None:
        finding, judgement = record.finding, record.judgement
        with st.container(border=True):
            st.markdown(f"**{html.escape(record.entity_id)}** {describe(record)}")
            study = " · ".join(dict.fromkeys(text for text in (finding.study_type.replace("_", " "), finding.species) if text))
            verdict = f"{VERDICT[judgement.verdict]} {judgement.verdict}: {judgement.reason}" if judgement else "⚪ not judged"
            st.markdown(f"{verdict}  \n{modes.get(record.run_id, '?')} · {study} · {REVIEW[record.review]} {record.review}")
            entity = entities.get(record.entity_id)
            entity_terms = NameMatcher.of(entity, uc).pattern if entity else terms_regex([record.entity_id])
            words = [finding.target_name, record.gene, record.protein, finding.disease_name, record.disease_label]
            other = terms_regex([word for word in words if word and len(word) > 1])
            lines = [f"<small>{s.id} · {s.section}</small><br>{highlight(s.text, entity_terms, other)}" for s in record.evidence]
            st.markdown(f"<blockquote>{'<br>'.join(lines)}</blockquote>", unsafe_allow_html=True)
            st.markdown(f"[{record.paper_title or record.pmcid}]({paper_url(record.pmcid)})")
            for warning in record.warnings:
                st.warning(warning)
            if buttons:
                accept, reject, _ = st.columns([1, 1, 6])
                accept.button("Accept", key=f"accept-{record.id}", disabled=record.review == "accepted",
                              on_click=decide, args=(record.id, "accepted"))
                reject.button("Reject", key=f"reject-{record.id}", disabled=record.review == "rejected",
                              on_click=decide, args=(record.id, "rejected"))

    with st.sidebar:
        if tables_outdated(root / "findings.jsonl", source.stem):
            st.warning("Your decisions are saved. The tables do not contain the latest changes yet.")
        st.button("Update tables", on_click=update_tables)
    if "table_error" in st.session_state:
        st.error(st.session_state["table_error"])
    tab_table, tab_review, tab_compare, tab_runs = st.tabs(["Table", "Review", "Compare", "Runs"])

    with tab_table:
        left, middle = st.columns([3, 3])
        shown = left.radio("Table", list(TABLES), horizontal=True)
        only_new = middle.toggle("Only rows with new values from papers", value=True)
        folder = config.result_dir / TABLES[shown]
        rows = read_csv(folder / f"{source.stem}.csv")
        evidence = read_csv(folder / f"{source.stem}_evidence.csv")
        if not rows:
            st.info(f"No table yet. `curagent fill` writes it, or press Update tables. Place: {folder}")
        else:
            st.caption(str(folder / f"{source.stem}.csv"))
            new = {int(line["Row"]) for line in evidence if line["Origin"] != "lookup"}
            first = [name for name in rows[0] if name in ("Tracer_ID", "Drug_ID")] + [name for name in FILLED if name in rows[0]]
            order = first + [name for name in rows[0] if name not in first]
            visible = [row for number, row in enumerate(rows, start=2) if number in new or not only_new]
            st.dataframe(visible, hide_index=True, column_order=order)
            with st.expander(f"Evidence ({len(evidence)})"):
                st.dataframe(evidence, hide_index=True)
            checks = read_csv(folder / f"{source.stem}_to_check.csv")
            with st.expander(f"To check ({len(checks)})"):
                st.dataframe(checks, hide_index=True)

    with tab_review:
        left, middle, right = st.columns([3, 2, 2])
        status = middle.radio("Show", ["pending", "accepted", "rejected"], horizontal=True)
        verdict = middle.radio("Judge", [*VERDICT, "all"], horizontal=True, key="review-judge",
                               format_func=lambda name: f"{VERDICT.get(name, '')} {name}".strip())
        only_cells = right.checkbox("Only findings that fill a cell", value=True)
        only_missing = right.checkbox("Only targets and diseases the table lacks", value=True, key="review-only-missing",
                                      disabled=status != "pending")
        hide_accepted = right.checkbox("Hide values that are already accepted", value=True, key="review-hide-accepted",
                                       disabled=status != "pending")
        listed = [r for r in current if r.review == status and (r.fills_cell or not only_cells)
                  and (verdict == "all" or (r.judgement and r.judgement.verdict == verdict))]
        if status == "pending" and only_missing:
            listed = [r for r in listed if is_missing(r, entities.get(r.entity_id))]
        if status == "pending" and hide_accepted:
            accepted = {value_key(r) for r in current if r.review == "accepted" and r.fills_cell}
            listed = [r for r in listed if value_key(r) not in accepted]
        if not listed:
            st.info(f"No {status} findings with this selection.")
        else:
            waiting = list(dict.fromkeys(r.entity_id for r in listed))
            entity_id = left.selectbox(f"{uc.entity.capitalize()} ({len(waiting)})", waiting)
            right.caption(f"{len({value_key(r) for r in listed})} values from {len(listed)} findings")
            for best, *others in by_value([r for r in listed if r.entity_id == entity_id]):
                st.markdown(f"#### {best.finding.kind.capitalize()}: {value_of(best)}")
                if (line := advice.get(value_key(best))) and line["Assessment"] in PRE_REVIEW:
                    box, label = PRE_REVIEW[line["Assessment"]]
                    getattr(st, box)(f"Pre-review, {label}: {line['Reason']}")
                card(best, buttons=True)
                if others:
                    with st.expander(f"{len(others)} more finding{'s' if len(others) > 1 else ''} for this value"):
                        for record in others:
                            card(record, buttons=True)

    with tab_compare:
        baselines = load_l0(root / "baselines" / "l0.jsonl")
        ran = list(dict.fromkeys([r.entity_id for r in all_runs if r.run_id in newest] + list(baselines)))
        if not ran:
            st.info("Nothing to compare yet: `curagent fill --mode agent`, `curagent fill --mode pipeline`, `curagent l0`.")
        else:
            cells = {(mode, e): [r for r in records if r.run_id in newest and modes[r.run_id] == mode and r.entity_id == e and r.fills_cell]
                     for mode in ("agent", "pipeline") for e in ran}

            def summary(found: list[FindingRecord], kind: str) -> str:
                return " · ".join(dict.fromkeys(badge(r) for r in found if r.finding.kind == kind))

            overview = []
            for e in ran:
                known = entities.get(e)
                line = {uc.entity_short: e, "table: target": ", ".join(known.known_uniprot) if known else ""}
                for kind in ("target", "disease"):
                    for mode in ("agent", "pipeline"):
                        line[f"{mode}: {kind}"] = summary(cells[mode, e], kind)
                    claims = baselines[e].claims if e in baselines else []
                    line[f"plain model: {kind}"] = " · ".join(
                        f"{VERDICT.get(c.verdict, '⚫')} {c.gene or c.disease_label or c.name}" for c in claims if c.kind == kind)
                overview.append(line)
            st.caption("🟢 supported 🟡 partial 🔴 not supported ⚪ not judged ⚫ cited paper missing or invalid")
            st.dataframe(overview, hide_index=True)
            entity_id = st.selectbox("Details", ran)
            for column, mode in zip(st.columns(2), ("agent", "pipeline")):
                with column:
                    st.subheader(mode.capitalize())
                    if not cells[mode, entity_id]:
                        st.info("No finding, or this mode has not run.")
                    for record in cells[mode, entity_id]:
                        card(record)
            if entity_id in baselines:
                st.subheader("Plain model, from memory")
                for claim in baselines[entity_id].claims:
                    with st.container(border=True):
                        st.markdown(f"**{claim.name}**: {claim.claim}  \n{VERDICT.get(claim.verdict, '⚫')} {claim.verdict}: {claim.reason}")
                        for cited in claim.citations:
                            state = "does not exist" if not cited.exists else "names it" if cited.mentions_entity else f"does not name the {uc.entity_short}"
                            st.markdown(f"[PMID {cited.pmid}](https://pubmed.ncbi.nlm.nih.gov/{cited.pmid}/) {state}. {cited.title}")
            metrics = root / "eval" / "metrics.md"
            if metrics.is_file():
                with st.expander("Evaluation"):
                    st.markdown(metrics.read_text(encoding="utf-8"))

    with tab_runs:
        if not all_runs:
            st.info("No runs yet: `curagent fill --mode agent`.")
        else:
            labels = {run.run_id: f"{run.entity_id} · {run.mode} · {run.status} · {run.run_id}" for run in reversed(all_runs)}
            run_id = st.selectbox("Run", list(labels), format_func=labels.get)
            trace = json.loads((root / "runs" / f"{run_id}.json").read_text(encoding="utf-8"))
            tokens = sum((trace.get("tokens") or {}).values())
            st.write(f"{len(trace['steps'])} tool calls · {trace.get('seconds', '?')} s · {tokens} tokens · {trace.get('note', '')}")
            for step in trace["steps"]:
                recorded = step["tool"] == "record_finding"
                mark = "❌ " if recorded and '"rejected"' in step["result"] else "✅ " if recorded else ""
                with st.expander(f"{mark}{step['step']:02d} {step['tool']} ({step.get('seconds', '?')} s)"):
                    st.json(step["args"])
                    st.code(step["result"], language="json")


if __name__ == "__main__":
    main()
