# curagent manual

curagent fills the empty cells of a radiotracer table from open-access papers and keeps the sentence behind every value. This manual covers the idea, the two modes, the rules, and the commands. How the modes are compared is on the page [Evaluation](evaluation.md).

## Background

### What a radiotracer record has to contain

A radiotracer is a molecule carrying a radionuclide, used in positron emission tomography (PET) or single-photon emission computed tomography (SPECT). Two facts carry the meaning of the image:

- **The protein mechanism.** The tracer binds a receptor, antigen, or enzyme (`binds`), enters cells through a transporter (`transported_by`), or stays in the cell after an enzyme step (`trapped_by`). Some tracers, such as fluoride taken up into bone mineral, have no protein target (`no_protein_target`).
- **The disease context.** The diseases in which the tracer was used in patients or models.

### Why a sentence and not a paper

Inside one paper the same protein can be the target of this tracer, a biomarker measured in the patients, the target of another tracer in a comparison, or background in the introduction. A disease can be the study population, a comparison group, or background. A citation of the whole paper does not tell them apart. A sentence does.

The table is a **reference**, not the truth. It can be wrong. When a run finds something else, the next step is to read the sentence.

## The two modes

| | `--mode agent` | `--mode pipeline` |
| --- | --- | --- |
| Search | The model writes the queries and repeats them if needed | One target query and one disease query, fixed in code |
| Papers | The model opens the ones it wants | The first 5 readable hits, target and disease hits in turn |
| Sentences | The model asks for them by term or by position | Every sentence that names the tracer next to a target or disease term, with one neighbour on each side |
| Model calls | Up to 40 tool calls | One extraction per paper |
| Rejected finding | The model reads the error and tries again | Dropped |
| ID | The model chooses from the lookup candidates | The first candidate |

Everything else is shared: the literature source, the lookups, both checks, and the file format. A run in one mode does not see the results of the other.

### Rules for a finding

1. **Known answers stay hidden.** `Target protein_ID` and `Disease name` never appear in a prompt or a tool result. The prompts contain no example that names a tracer with its target.
2. **IDs come from a lookup.** UniProt and MONDO return candidates. An ID that was not returned in the same run is rejected.
3. **Check 1, in code.** The finding cites 1 to 3 consecutive sentences of one paragraph of one paper that was read. They name the tracer, and they name the protein outside the tracer's own name, or the disease.
4. **Check 2, the judge.** A second model call sees only the finding and the cited sentences. It returns `supported`, `partial`, or `unsupported`, and whether relation and role are right.
5. **A person decides.** Accept or Reject in the review screen.

A finding **fills a cell** when its role is `target_of_entity`, its relation is `no_protein_target`, or its disease role is `study_population`. Other roles stay in `findings.jsonl` and show which traps a run recognised.

### Where the text comes from

[Europe PMC](https://europepmc.org/) is searched with `OPEN_ACCESS:y AND IN_PMC:y`. Full text comes from PMC BioC, then from Europe PMC JATS. If both fail, the article is open access, and `OLOSTEP_API_KEY` is set, the public PMC page is read through [Olostep](https://olostep.com/). Tables and references are dropped. The text is split into sentences with stable IDs such as `PMC13057127:s0096`, and the abbreviations a paper defines are collected.

Papers, HTTP answers and model replies are stored under `data/`. A batch can be stopped and started again, and a finished run can be replayed without a key.

## The tables

`fill` writes the table of its mode. Accept and Reject write all of them again. For an input `radiopharm_tracers.csv`:

```text
result/
  agent_unreviewed/      what the agent found and the judge supports
  pipeline_unreviewed/   the same for the fixed pipeline
  reviewed/              only what a person accepted, from either mode
    radiopharm_tracers.csv            the table
    radiopharm_tracers_evidence.csv   for every new value: origin, paper, sentence IDs, quote, link
    radiopharm_tracers_to_check.csv   contradictions, findings the judge doubts, disease IDs to check
```

The reviewed table has exactly the columns of the input. The unreviewed ones have one more, `Curation status`:

| `Curation status` | Meaning |
| --- | --- |
| `unreviewed` | At least one new value in the row waits for a decision |
| `reviewed` | A person accepted every new value from papers in the row |
| `lookup` | Only IDs or species of values that were already there were added |
| empty | Nothing new |

### How a cell is filled

A cell with a value is never changed. What contradicts it goes to the `to_check` file.

| Column | Value |
| --- | --- |
| `Target protein_ID`, `Target gene_ID` | UniProt and NCBI Gene IDs of the found targets, joined with `;` in the same order |
| `Target_species` | Organism of the UniProt entry. The species of a study is not used |
| `Mechanism` | The relation, for example `binds`. One value if it is the same for all targets, otherwise in target order. `binds (P30536)` if only some of the known targets were confirmed. `no protein target` if papers state that |
| `Disease name`, `Disease_ID` | MONDO label and ID. The first new disease goes into the tracer's row without a disease, each further one into a new row. If the paper words it differently from MONDO, the ID is also listed in `to_check` |
| `Disease_ID` of a disease that was already there | Only if exactly one MONDO term has this name or synonym. Spelling, plural, an abbreviation in brackets and "NOS" do not matter. Otherwise the closest term is listed in `to_check` |
| `Year` | Only for a new disease: the year of the earliest cited paper |
| `Source (URL)` | The links of the cited papers are added |
| `Evidence Level`, `CID`, `SID`, `Radiopharm_ID` | Not filled. A new row leaves `Evidence Level` empty |

## Usage

### Install

```bash
uv sync --extra ui
uv run pytest -q
```

Without `--extra ui` everything works except the review screen.

### Settings

Settings come from the environment, then from `.env` in the repository root. `.env` is not committed. A value may point to a variable: `LLM_API_KEY=${DEEPSEEK_API_KEY}`.

| Variable | Meaning |
| --- | --- |
| `LLM_BASE_URL`, `LLM_MODEL`, `LLM_API_KEY` | OpenAI-compatible endpoint with tool calling. The key is needed for new calls only |
| `JUDGE_BASE_URL`, `JUDGE_MODEL`, `JUDGE_API_KEY` | The judge. An empty value falls back to `LLM_*`. A different model than the agent is better |
| `OLOSTEP_API_KEY` | Optional third source of full text |
| `CURAGENT_PRICE_IN`, `CURAGENT_PRICE_OUT` | Optional, EUR per million tokens, for the cost column of `eval` |
| `CURAGENT_USECASE`, `CURAGENT_DATA` | Default use case (`tracers`) and data folder (`data/`) |

Each run names itself in an `x-opencode-session` header, so a subscription that routes by conversation, such as
OpenCode Go, accepts the calls. The name is the run ID and stays out of the reply cache, so a stored reply is
still replayed. `.env.example` has the settings for it.

### Commands

```bash
uv run curagent fill --mode agent                     # tracers without a target or without a disease
uv run curagent fill --mode pipeline --papers 8       # more papers per tracer
uv run curagent fill --ids "[18F]NaF,[123I]MIBG"      # these tracers, also if nothing is missing
uv run curagent fill --mode agent -n 5 --workers 2    # the first 5, two at a time
uv run --extra ui streamlit run app.py                # review
uv run curagent export                                # write the tables again
uv run curagent judge                                 # judge findings whose judge call failed
```

| Option of `fill` | Effect |
| --- | --- |
| `--mode agent` or `pipeline` | The route. Default `agent` |
| `--ids`, `--eval`, `--all`, `-n` | Which tracers. Default: those with a gap |
| `--redo` | Also tracers that already have a completed run in this mode. Stored model replies are used |
| `--fresh` | Do not use stored model replies |
| `--workers` | Tracers at the same time, default 4 |
| `--papers`, `--steps` | Papers per tracer in mode `pipeline` (5), tool calls per tracer in mode `agent` (40) |
| `--table` | Another table: a path, or a name under `resources/` |

A tracer with a completed run is skipped. A failed one is tried again the next time, and it does not stop the others. If a tracer has several runs in one mode, the newest completed one counts. Decisions of a person stay.

`uv run curagent TABLE --limit 10` only stores papers for each tracer, without a model.

Another use case is `--usecase drugs`. It is one module in `curagent/usecases/` with a table, the allowed relations, and notes for the prompts.

### Review screen

- **Table**: the three tables, only the rows with new values, with evidence and open questions.
- **Review**: one tracer at a time, with the sentences and the judge's reason. Accept or Reject takes one click and writes the tables again. If a table is open in Excel, the decision is kept and the screen says which file to close.
- **Compare**: agent, pipeline and plain model next to each other.
- **Runs**: every tool call of a run.

### Files

```text
data/
  papers/PMC123.json          one paper: sentences and abbreviations
  cache/                      HTTP answers and model replies
  tracers/
    findings.jsonl            every finding that passed check 1, with verdict and decision
    runs/<run>.json           every tool call, tokens, time, status
    baselines/l0.jsonl        the plain model's answers with checked citations
    eval/eval_set.csv         reference for the evaluation
    eval/manual.csv           optional: curation by hand
    eval/metrics.md           written by `curagent eval`
```

`data/`, `result/` and the tables in `resources/` are not committed.

### Code

```text
curagent/cli.py            commands
curagent/fill.py           which tracers run, several at a time
curagent/agent.py          mode agent
curagent/pipeline.py       mode pipeline
curagent/run.py            tools, trace and findings of one run, shared by both modes
curagent/checks.py         check 1 and the judge
curagent/table.py          findings into cells
curagent/usecase.py        what a use case defines; usecases/ holds tracers and drugs
curagent/names.py          spellings of a tracer name
curagent/lookups.py        UniProt and MONDO
curagent/literature.py     search, full text, sentences (parse_*.py, assemble.py, olostep.py)
curagent/llm.py            model calls with cache
curagent/baselines.py      plain model without tools
curagent/evaluate.py       report
curagent/store.py          findings and runs on disk
app.py                     review screen
```

Tests are offline: `uv run pytest -q`.
