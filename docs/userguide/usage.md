# Usage

`curagent` can be tried on a small example table, and it curates your own table with the same commands. The examples use the test case `tracers`, which looks for the protein target and the diseases of radiotracers. Another [use case](configuration.md#use-case) is curated the same way, with `--usecase` in front of the command.

## Quick Start with an Example Table

### 1. Set the Model

Edit `.env` in the repository root:

```bash
LLM_BASE_URL=https://api.deepseek.com
LLM_MODEL=deepseek-flash
LLM_API_KEY=your_key
JUDGE_MODEL=deepseek-v4-pro
```

Other endpoints and all settings are described in [Configuration](configuration.md#env).

### 2. Create an Example Table

```bash
cat > resources/example.csv <<'EOF'
entity_id,Synonyms,Target protein_ID,Target gene_ID,Disease_ID,Disease name,Target_species,Source (URL),Mechanism,Year
[11C]Choline,11C-choline;Choline C-11,,,,Prostate cancer,,,,
EOF
```

The entity has a disease but no protein target. The columns are described in [Configuration](configuration.md#input-table).

### 3. Curate the Table

```bash
# The model searches, reads, and decides when to stop
uv run curagent fill --mode agent --table example

# The route is fixed in code, the model only extracts
uv run curagent fill --mode pipeline --table example
```

This creates the following structure:

```
result/
├── agent_unreviewed/
│   ├── example.csv
│   ├── example_evidence.csv
│   └── example_to_check.csv
└── pipeline_unreviewed/
    ├── example.csv
    ├── example_evidence.csv
    └── example_to_check.csv
```

The files are described in [Output](output.md).

## Curating Your Own Table

### 1. Prepare Your Table

Save the table as `resources/{name}.csv`. Without `--table`, `curagent` takes the default table of the use case, which is `resources/radiopharm_tracers.csv` for `tracers`. That file comes from the [Tracer-Indication-Knowledge-Base](https://github.com/Duk34/Tracer-Indication-Knowledge-Base) and is not part of this repository.

**Requirements:**

- Comma-separated, UTF-8, with a header line
- A column `entity_id`, `Tracer_ID`, `Drug_ID`, or `tracer_id`; rows with the same ID belong to the same entity
- An empty cell for every value that is missing

Columns that `curagent` does not know are carried through unchanged.

!!! note
    `--table` applies to one command. The web interface always works with the table of the use case, and so does `export` without `--table`. For a table on your own topic, write a [use case](configuration.md#use-case) whose `table` returns your file. Then every command and the web interface use it.

### 2. Run the Agent, the Pipeline, or Both

```bash
# Try the first 5 entities that miss a target or a disease
uv run curagent fill --mode agent -n 5

# All entities that miss a target or a disease
uv run curagent fill --mode agent
uv run curagent fill --mode pipeline
```

| | Agent | Pipeline |
|---|-------|----------|
| Search | The model writes the queries and repeats them if needed | Two fixed queries, one for targets and one for diseases |
| Papers | The model opens the ones it wants | The first 5 that can be read |
| A finding fails the check | The model corrects it | It is dropped |
| Cost | High, up to 40 tool calls per entity | Low, one model call per paper |

Start with the pipeline if the cost matters or you mainly need diseases. The agent found more targets in the [test run](test-run.md#agent-or-pipeline).

An entity with a completed run is skipped, so an interrupted batch continues with the same command. A failed entity is tried again the next time and does not stop the others. A run in one mode does not see the results of the other.

### 3. Review the Findings

```bash
uv run --extra ui streamlit run app.py --server.address localhost
```

With `--server.address localhost`, only your own computer can open the web interface. Without it, anyone in the same network can open it and change decisions, because there is no login.

The web interface has four tabs:

| Tab | Content |
|-----|---------|
| Table | The three result tables, only the rows with new values, with evidence and open questions |
| Review | One entity at a time, with the cited sentences and the reason of the judge |
| Compare | Agent, pipeline, and plain model next to each other |
| Runs | Every tool call of a run |

**Accept** or **Reject** takes one click and saves the decision at once. Findings for the same value form one group with the best evidence on top. After a value is accepted, its other findings leave the list and stay `pending`.

The tab Review starts with the findings that matter most: supported by the judge, for entities that miss a target or a disease. The filters show the rest:

| Filter | Effect |
|--------|--------|
| Show | Pending, accepted, or rejected findings. A decision can be changed later |
| Judge | Supported, partial, or unsupported findings, or all |
| Only findings that fill a cell | Off: also biomarkers, comparisons, and background |
| Only targets and diseases the table lacks | Off: also entities that already have a value |
| Hide values that are already accepted | Off: also the other findings of an accepted value |

The use case is chosen in the sidebar, and it decides which findings and which table are shown.

### 4. Write the Curated Table

Press **Update tables** in the sidebar, or run:

```bash
uv run curagent export

# If the table was given with --table
uv run curagent export --table my_table
```

The table with the accepted values is `result/reviewed/{table}.csv`. The web interface shows a notice as long as the tables do not contain the latest decisions.

## Running Specific Entities

```bash
# Only these entities, also if nothing is missing
uv run curagent fill --ids "[18F]NaF,[123I]MIBG"

# Every entity in the table
uv run curagent fill --all

# More papers per entity
uv run curagent fill --mode pipeline --papers 8

# Another table: a path, or a name under resources/
uv run curagent fill --table my_table

# Another use case, with its own table and data folder
uv run curagent --usecase drugs fill --ids "Gefitinib"

# Only store papers for each entity (at most 20), without a model
uv run curagent radiopharm_tracers --limit 10
```

## Running Again

```bash
# Run completed entities again, with the stored model replies where they fit
uv run curagent fill --redo

# Run them again and ask the model anew
uv run curagent fill --redo --fresh

# Judge findings whose judge call failed
uv run curagent judge

# Judge again after a change of JUDGE_MODEL
uv run curagent judge --redo
```

If an entity has several runs in one mode, the newest completed one counts. Decisions of a person stay.

!!! warning
    `result/` can be deleted, `curagent export` writes it again. `data/{usecase}/findings.jsonl` holds every decision of a person. Back it up before you delete anything under `data/`.

## Command Options

| Command | Purpose |
|---------|---------|
| `fill` | Search papers for each entity and write the table of the mode |
| `export` | Write all tables again |
| `judge` | Judge findings that have no verdict yet |
| `l0` | Ask the plain model without sources, see [Test Run](test-run.md#testing-your-own-table) |
| `eval-set` | Choose the entities for the evaluation |
| `eval` | Write the evaluation report |

`--usecase` and `--root` (folder for runs and findings, default `data/{usecase}`) stand before the command. `export`, `l0`, and `eval-set` take `--table` as well.

Options of `fill`:

| Option | Purpose | Default |
|--------|---------|---------|
| `--mode` | `agent` or `pipeline` | `agent` |
| `--table` | Input table: a path, or a name under `resources/` | Table of the use case |
| `--ids` | Comma-separated entity IDs | Entities with a gap |
| `--eval` | The entities of the evaluation set | Off |
| `--all` | Every entity, also those without a gap | Off |
| `-n` | Only the first N | All |
| `--redo` | Also entities with a completed run in this mode | Off |
| `--fresh` | Do not use stored model replies | Off |
| `--workers` | Entities at the same time | 4 |
| `--papers` | Papers per entity, mode `pipeline` | 5 |
| `--steps` | Tool calls per entity, mode `agent` | 40 |

## Troubleshooting

**`Set LLM_MODEL in .env before a model call.`**

`.env` is missing or `LLM_MODEL` is empty. Copy `.env.example` to `.env` and fill it in.

**`The API rejected the key (HTTP 401).`**

`LLM_API_KEY` is wrong, or it points to an environment variable that is not set in this shell.

**`No table named ...`**

The file is neither a path nor a CSV under `resources/`.

**`unknown use case: ...`**

The name is not registered in `USECASES`, see [Configuration](configuration.md#use-case).

**The tables were not updated:**

A table is open in Excel. The decision is saved. Close the file and press **Update tables**.

**`UniProt was not reachable` or `MONDO was not reachable` in a `to_check` file:**

```bash
uv run curagent export
```

For all options of a command, run `uv run curagent fill --help`.
