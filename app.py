"""Streamlit review screen.

Reads findings.jsonl, runs/*.json, and baselines/l0.jsonl for the use case
chosen in the sidebar. Accept and reject write review, reviewed_at, and
review_seconds back to findings.jsonl. A gap longer than 10 minutes counts
as a break and is stored as 600 seconds.

Run: streamlit run app.py
"""

from datetime import datetime, timezone

from curagent.files import data_dir, usecase_dir, usecase_name
from curagent.store import load_findings, load_l0, load_runs, review_gap_seconds, update_review


# papers, cache, and queries are shared. input holds source tables. None of them is a use case.
_SHARED_DIRS = {"cache", "input", "papers", "queries"}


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


def _paper_url(pmcid: str) -> str:
    return f"https://europepmc.org/article/PMC/{pmcid}"


def main() -> None:
    import streamlit as st

    st.set_page_config(page_title="curagent review", layout="wide")
    st.title("Review findings")

    with st.sidebar:
        choice = st.selectbox("Use case", usecase_choices(), index=0)
        root = usecase_dir(choice)
        st.caption(str(root))
        findings_path = root / "findings.jsonl"
        records = load_findings(findings_path)
        runs = load_runs(root / "runs")
        baselines = load_l0(root / "baselines" / "l0.jsonl")
        st.write(f"{len(records)} findings")
        st.write(f"{len(runs)} runs")
        st.write(f"{len(baselines)} L0 entities")
        pending = sum(1 for record in records if record.review == "pending")
        st.write(f"{pending} pending")
        view = st.radio("Show", ["pending", "accepted", "rejected", "all"], index=0)

    shown = records if view == "all" else [record for record in records if record.review == view]
    if not shown:
        st.info("Nothing in this view yet. Findings appear here after an agent run and the judge.")
        return

    labels = [
        f"{record.entity_id}  ·  {record.finding.kind}  ·  {record.review}  ·  {record.id}"
        for record in shown
    ]
    pick = st.selectbox("Finding", range(len(shown)), format_func=lambda index: labels[index])
    record = shown[pick]
    finding = record.finding

    column_main, column_side = st.columns([2, 1])
    with column_main:
        st.subheader(record.entity_id)
        st.write(record.paper_title)
        st.markdown(f"[Europe PMC]({_paper_url(record.pmcid)})")
        for sentence in record.evidence:
            st.markdown(f"**{sentence.id}** ({sentence.section})")
            st.write(sentence.text)
    with column_side:
        st.write(f"Kind: {finding.kind}")
        if finding.kind == "target":
            st.write(f"Relation: {finding.relation}")
            st.write(f"Target: {finding.target_name}")
            st.write(f"UniProt: {finding.uniprot}")
            st.write(f"Role: {finding.protein_role}")
            if record.gene:
                st.write(f"Gene: {record.gene} ({record.gene_id})")
        else:
            st.write(f"Disease: {finding.disease_name}")
            st.write(f"MONDO: {finding.mondo}")
            st.write(f"Role: {finding.disease_role}")
            if record.disease_label:
                st.write(f"Label: {record.disease_label}")
        st.write(f"Study: {finding.study_type}" + (f", {finding.species}" if finding.species else ""))
        st.write(f"Fills a cell: {'yes' if record.fills_cell else 'no'}")
        if finding.note:
            st.write(f"Note: {finding.note}")
        if record.warnings:
            st.warning("\n".join(record.warnings))
        if record.judgement is None:
            st.info("Not judged yet.")
        else:
            st.write(
                f"Judge: {record.judgement.verdict} "
                f"(relation {record.judgement.relation_ok}, role {record.judgement.role_ok})"
            )
            st.write(record.judgement.reason)
        st.write(f"Review: {record.review}")

    if "last_review_at" not in st.session_state:
        st.session_state.last_review_at = None

    accept, reject = st.columns(2)

    def decide(decision: str) -> None:
        now = datetime.now(timezone.utc)
        seconds = review_gap_seconds(st.session_state.last_review_at, now)
        update_review(
            findings_path,
            record.id,
            decision,
            now.isoformat(timespec="seconds"),
            seconds,
        )
        st.session_state.last_review_at = now
        st.rerun()

    with accept:
        if st.button("Accept", type="primary", disabled=record.review == "accepted"):
            decide("accepted")
    with reject:
        if st.button("Reject", disabled=record.review == "rejected"):
            decide("rejected")


if __name__ == "__main__":
    main()
