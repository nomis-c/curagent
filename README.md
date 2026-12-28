# curagent

curagent fills the empty cells of a radiotracer table from open-access papers. For each tracer it looks for the protein target and the diseases the tracer was studied in, and it keeps the sentences that state them. A person accepts or rejects each value.

## The problem

A PET or SPECT image means something only when two facts are known: which protein the tracer binds, is carried by, or is trapped by, and in which diseases it was used.

Tables that list these facts have empty cells, and their filled cells usually cite a whole article. A protein in that article may be the tracer's own target, a biomarker measured in the patients, the target of another tracer in a comparison, or background. A language model asked directly gives plausible answers with papers that do not say so.

## Two modes, one parameter

```bash
uv run curagent fill --mode agent      # the model searches, reads and decides when to stop
uv run curagent fill --mode pipeline   # the route is fixed in code, the model only extracts
```

```mermaid
flowchart TD
  table["Table: tracers without target or disease"] --> mode{"--mode"}
  mode -->|agent| agent["Model picks queries, papers and sentences<br/>and corrects a rejected finding"]
  mode -->|pipeline| fixed["Two fixed queries, 5 papers,<br/>one extraction per paper"]
  agent --> ids["IDs only from UniProt and MONDO lookups"]
  fixed --> ids
  ids --> check1["Check 1, code: the cited sentences name<br/>the tracer and the protein or disease"]
  check1 --> check2["Check 2, second model: sees only the cited sentences"]
  check2 --> unreviewed["agent_unreviewed or pipeline_unreviewed"]
  unreviewed --> click["Accept or Reject"]
  click -->|Update tables| reviewed["reviewed"]
```

Both modes use the same sources, lookups, checks and judge, so a difference in the result comes from the route. Values that are already in the table are never shown to a model and never changed.

## Quick start

Python 3.11 and [uv](https://docs.astral.sh/uv/). Put the table at `resources/radiopharm_tracers.csv` and the model settings in `.env` (see `.env.example`).

```bash
uv sync --extra ui
uv run curagent fill --mode agent -n 5
uv run --extra ui streamlit run app.py
```

| Folder in `result/` | Content |
| --- | --- |
| `agent_unreviewed`, `pipeline_unreviewed` | The table with everything the judge supports, plus a column `Curation status` |
| `reviewed` | The table with accepted values only, same columns as the input |

Next to each table there is a file with the evidence for every new value and a file with contradictions and open questions.

## Manual

Commands, rules and evaluation: **[curagent manual](https://nomis-c.github.io/curagent/)**, built from `docs/`. Locally: `uv sync --group docs`, then `uv run --group docs mkdocs serve`.
