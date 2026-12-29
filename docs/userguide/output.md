# Output

## Overview

`curagent` writes the curated tables to `result/` and keeps everything behind them in `data/`:

```
result/
├── agent_unreviewed/       # What the agent found and the judge supports
├── pipeline_unreviewed/    # The same for the fixed pipeline
└── reviewed/               # Only what a person accepted, from either mode
data/
├── papers/                 # One file per paper: sentences and abbreviations
├── cache/                  # HTTP answers and model replies
├── queries/                # Papers per entity, only from `curagent {table} --limit N`
└── {usecase}/
    ├── findings.jsonl      # Every finding that passed check 1, with verdict and decision
    ├── pre_review.csv      # Advice for the reviewer (optional)
    ├── runs/               # Every tool call of a run
    ├── baselines/          # Answers of the plain model
    └── eval/               # Evaluation set and report
```

`data/` and `result/` are not committed.

### Understanding File Paths

Throughout this documentation, file paths use the following wildcards:

- `{folder}`: `agent_unreviewed`, `pipeline_unreviewed`, or `reviewed`
- `{table}`: Name of the input table without `.csv` (e.g., "radiopharm_tracers")
- `{usecase}`: Use case (e.g., "tracers")
- `{run_id}`: Start time, mode, and entity of a run (e.g., "20261226-001721-807-agent-11C-Choline")
- `{pmcid}`: PubMed Central ID of a paper (e.g., "PMC6450840")

The judge supports a finding if its verdict is `supported` and it confirms the relation and the role. A finding that a person accepted is in the unreviewed tables too, whatever the judge says.

`fill` writes the folder of its mode. **Update tables** in the review web interface and `curagent export` write all of them, except for a mode that has no completed run.

## Result Tables

### Filled Table

**File path:**

```
result/{folder}/{table}.csv
```

**Example output**, from the test case:

```
Tracer_ID     Target protein_ID  Target gene_ID  Target_species  Mechanism       Disease name     Disease_ID     Year
[11C]Choline  Q8WWI5             23446           Homo sapiens    transported by  Prostate cancer  MONDO:0008315  2012
```

The example shows a part of the columns. The reviewed table has exactly the columns of the input. IDs and species that a lookup adds to values already in the table appear there without a review. The unreviewed tables have one more, `Curation status`:

| Curation status | Description |
|-----------------|-------------|
| `unreviewed` | At least one new value in the row waits for a decision |
| `reviewed` | A person accepted every new value from papers in the row |
| `lookup` | Only IDs or species of values that were already there were added |
| empty | Nothing new |

### How a Cell Is Filled

A cell with a value is never changed. What contradicts it goes to the `to_check` file.

| Column | Description |
|--------|-------------|
| Target protein_ID, Target gene_ID | UniProt and NCBI Gene IDs of the found targets, joined with `;` in the same order |
| Target_species | Organism of the UniProt entry. The species of a study is not used |
| Mechanism | The relation, in the test case `binds`, `transported by`, or `trapped by`. One value if it is the same for all targets, otherwise in target order. `binds (P30536)` if only some of the known targets were confirmed. `no protein target` if papers state that |
| Disease name, Disease_ID | MONDO label and ID. The first new disease goes into the entity's row without a disease, each further one into a new row. If the paper words it differently from MONDO, the ID is also listed in `to_check` |
| Disease_ID of a disease that was already there | Only if exactly one MONDO term has this name or synonym. Spelling, plural, an abbreviation in brackets, and "NOS" do not matter. Otherwise the closest term is listed in `to_check` |
| Year | Only for a new disease: the year of the earliest cited paper |
| Source (URL) | The links of the cited papers are added. A row with a disease cites only the papers about that disease. The papers about the target are in the evidence file, and in this column only if the row has no disease |
| Evidence Level | Not filled. A new row leaves it empty, because the level of the new disease is not known |
| Every other column | Carried through unchanged. A new row inherits these cells from the entity's first row |

### Evidence

**File path:**

```
result/{folder}/{table}_evidence.csv
```

**Example output:**

```
Entity_ID     Row  Column             Value   Origin  Review    Paper       Sentence IDs
[11C]Choline  25   Target protein_ID  Q8WWI5  agent   accepted  PMC6450840  PMC6450840:s0156
```

The quote of this line reads: "As the level of CTL1 (CD92) expression was similar according to FCM, our findings suggest that the expression of CTL1 is dependent on the cell cycle and that 11C-choline is transported into cells via CTL1."

| Column | Description |
|--------|-------------|
| Entity_ID | Entity |
| Row | Line in the curated table, the header is line 1 |
| Column | Column of the new value |
| Value | New value |
| Origin | `agent`, `pipeline`, or `lookup` for an ID that was added without a paper |
| Review | `pending` or `accepted` |
| Paper | PubMed Central ID |
| Sentence IDs | Cited sentences |
| Quote | Text of the cited sentences |
| Source (URL) | Link to the paper |
| Finding | ID of the finding in `findings.jsonl` |

A value that several findings support has one line for each of them.

### Open Questions

**File path:**

```
result/{folder}/{table}_to_check.csv
```

**Example output:**

```
Entity_ID   Column      Found                                         Reason
[18F]UCB-H  Disease_ID  MONDO:0005301 multiple sclerosis              the paper says 'MS', check the ID
[18F]NML    Disease_ID  MONDO:0019037 progressive supranuclear palsy  the paper says 'PSP', check the ID
```

| Column | Description |
|--------|-------------|
| Entity_ID | Entity, or several joined with `;` |
| Column | Column in question |
| In table | Value in the table, if there is one |
| Found | What the run or the lookup found instead |
| Reason | Why the line is listed |
| Paper, Quote, Source (URL), Finding | As in the evidence file |

The file lists contradictions to the table, IDs to check, and disease names without an exact MONDO term. In the unreviewed folders it also lists the findings the judge doubts or has not judged yet.

## Findings

The following files are for tracing a value back or for your own analysis. You do not need them to use the tables.

**File path:**

```
data/{usecase}/findings.jsonl
```

One JSON object per line, one use case per folder. The review web interface and the judge write into this file, and all tables are built from it.

| Field | Description |
|-------|-------------|
| id | ID of the run and number of the finding |
| entity_id | Entity |
| finding | What the model submitted: kind, relation, role, IDs, study type, and species |
| evidence | Cited sentences with section and paragraph |
| warnings | Notes of check 1 that do not reject the finding |
| judgement | `supported`, `partial`, or `unsupported`, whether relation and role are right, and the reason |
| judge_model | Model that gave the judgement |
| review | `pending`, `accepted`, or `rejected` |
| reviewed_at, review_seconds | Time of the decision, and seconds since the previous one |

### Pre-Review Advice

**File path:**

```
data/{usecase}/pre_review.csv
```

This file is optional and written outside the software. The review web interface shows its advice above the value. It decides nothing.

| Column | Description |
|--------|-------------|
| Entity_ID | Entity |
| Kind | `target` or `disease` |
| Value | UniProt ID, `no_protein_target`, or MONDO ID |
| Assessment | `clear`, `unsure`, or `wrong` |
| Reason | Text for the reviewer |

## Runs

**File path:**

```
data/{usecase}/runs/{run_id}.json
```

One file per entity and run, with every tool call, its result, tokens, and time. The tab Runs of the review web interface shows it.

| Status | Description |
|--------|-------------|
| `finished` | The run is complete |
| `stopped` | The agent reached the limit of tool calls, or stopped without calling `finish`. Its findings count |
| `failed` | An error ended the run. It does not count and is tried again |
| `running` | The run is active or was interrupted. It does not count |

## Papers

**File path:**

```
data/papers/{pmcid}.json
```

The text of a paper, split into sentences with stable IDs such as `PMC6450840:s0156`, and the abbreviations the paper defines. Tables and references are dropped.
