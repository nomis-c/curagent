# curagent manual

This is the manual for [curagent](https://github.com/nomis-c/curagent), an evidence-grounded curation tool for radiotracers. It covers the research problem, the pipeline that is implemented, and the commands that run it.

`main` is the integrated line. The checkout that adds the Olostep full-text fallback is `dev/olostep`. Commands that exist only on `main` are marked as such.

## Research background

### What a radiotracer record has to contain

A radiotracer is a molecule carrying a radionuclide, used in positron emission tomography (PET) or single-photon emission computed tomography (SPECT). The picture is useful when the tracer's biology is known.

Two facts carry that meaning:

- **The protein mechanism.** The tracer may bind a receptor, antigen, or enzyme. It may enter cells through a transporter. It may be retained after an enzyme step such as phosphorylation. A few tracers, such as labelled fluoride taken up into bone mineral, have no protein target at all.
- **The disease context.** A paper may image patients who have a disease, compare them with another group, or mention a disease only as background.

A ligand aimed at prostate-specific membrane antigen, a peptide aimed at a somatostatin receptor, and fluorodeoxyglucose moving through glucose transporters are different kinds of fact. A curation record that collapses them into "target" loses the mechanism. curagent keeps the relation: `binds`, `transported_by`, `trapped_by`, or `no_protein_target`.

### Why published tables are hard to trust

Indication tables already list tracers, protein accessions, and diseases. They are the best starting map we have, and they are also incomplete as evidence.

A typical cell cites a paper, a regulatory label, or a database identifier. The reader still has to recover which sentence supports the cell. Inside one paper the same protein name can play four roles:

- the target of **this** tracer
- a biomarker measured in the patients, such as PSA beside a PSMA tracer
- the target of the **other** tracer in a comparison
- a protein named only in the introduction or the discussion

Disease names have the same problem. "Bone metastases of prostate cancer" is a finding about prostate cancer. A disease named only in the introduction is background. A disease used as a comparison group is not the study population.

curagent therefore does not treat the table as proof. The accessions and disease names copied from it are the **reference**. Agreement with the reference is agreement with that table. The table can be wrong. When a method predicts something else, the right next step is to read the sentence, not to force the table to win.

### What counts as evidence

The standard this project uses is narrow on purpose.

A finding cites one to three consecutive sentences from one paragraph of one paper that was read in the same run. The sentences have to name the tracer, and they have to name the protein or the disease. Background knowledge may decide where to look. It may not fill the cell.

That rule is why the software stores sentences instead of a single blob of text. Each sentence receives a stable id, a section, and a paragraph number. `PMC13057127:s0096` is a place another person, or a later check, can open. The bulk full text remains available for reading.

Identifiers are held to the same standard. A UniProt accession or a MONDO id in the finished record is meant to be copied from a lookup in that run, not typed from memory. The lookup modules are part of the design and are not in the tree yet. The verifier that does run on `main` leaves those identifiers empty and says so in the prompt.

### Where the text comes from

The corpus is open-access full text in PubMed Central, reached through [Europe PMC](https://europepmc.org/). The search is restricted to `OPEN_ACCESS:y` and `IN_PMC:y`, so the pipeline asks only for articles whose full text Europe PMC can point at.

Two publisher-neutral formats cover most of those articles:

- **PMC BioC JSON**, from the NCBI BioNLP service. Passages already carry a section type.
- **JATS XML**, from Europe PMC's `fullTextXML` endpoint. Sections are recovered from headings.

A third source exists on `dev/olostep`. When both formats fail, and Europe PMC still lists the article as open access, the public PMC HTML page can be scraped to markdown through [Olostep](https://olostep.com/). Closed articles are left unread. The point of the fallback is a missing open file, not a way around the licence.

Abbreviations are recovered with the Schwartz and Hearst pattern: a long form immediately followed by its short form in parentheses, as in "prostate-specific membrane antigen (PSMA)". The first definition in the paper wins. Later name checks can then treat the short form as a name of the tracer or of the protein, which matters because biomedical papers switch to the abbreviation after the first mention.

### What the score is for

Several ways of filling the table are worth comparing: a tool-using agent, a fixed pipeline, a plain language model asked for an answer, and a person curating by hand. They do not produce the same kind of mistake. A plain model may name the right protein and cite a paper that never mentions the tracer. An agent may refuse to answer. A person is slow and still has to be checked.

The evaluation on `main` scores those approaches against one hidden reference set and writes a single report. Coverage, hit rate, and precision sit next to the share of cited papers that never name the tracer, the judge's verdicts, review time, tokens, and cost. An approach that was never run is reported as `not run`, so a missing file is not mistaken for a wrong answer. A `conflict` means the approach and the reference table disagree, which is a row to read.

The tool-using agent, the UniProt and MONDO lookups, and the fixed extraction pipeline are the shapes the schema and the scorer already accept. Those modules are not in the repository yet. The literature pipeline, the verifier, the review screen, and the score are.

## How it works

### The path of one tracer

```mermaid
flowchart TD
  table["Tracer CSV"] --> entity["Merge rows that share a Tracer_ID"]
  entity --> names["Tracer id, then up to five synonyms"]
  names --> search["Europe PMC search"]
  search --> bioc["PMC BioC JSON"]
  bioc --> jats["Europe PMC JATS, if BioC has no text"]
  jats --> scrape["Olostep scrape of the PMC page, if the article is open access"]
  bioc --> assemble["Drop tables and references, split sentences, find abbreviations"]
  jats --> assemble
  scrape --> assemble
  assemble --> papers["data/papers/PMCID.json"]
  assemble --> queries["data/queries/tracer/PMCID.json"]
  queries --> verify["On main: propose claims, then judge each claim"]
  verify --> findings["findings.jsonl, once a run writes it"]
  findings --> review["Review screen"]
  review --> csv["accepted.csv"]
  findings --> score["eval/metrics.md"]
```

Later stages read the files the first stages wrote. They call the network again only for a paper that is not on disk, or for a model prompt that is not yet cached.

### From the table to one entity

`load_entities` reads the CSV. Rows with the same `Tracer_ID` become one entity. Empty id cells are skipped. The working table, `data/input/10_diseases_expanded.csv`, has 238 indication rows and 132 tracers after that merge. `data/` is gitignored, so a fresh clone does not contain the file.

| Column | Stored as | Role |
| --- | --- | --- |
| `Tracer_ID` | `entity_id` | First search query |
| `Synonyms` | list, split on `;` | Further queries, after filtering |
| `Type` | `type` | Kept, not searched |
| `Modality`, `Radionuclide_ID` | attributes | Kept, not searched |
| `Target protein_ID` | `known_uniprot` | Reference. Never a search term |
| `Disease name` | `known_diseases` | Reference. One nonempty cell is one disease, semicolon included |

The first nonempty type, modality, and radionuclide are kept. Synonyms, accessions, and diseases accumulate, and duplicates are dropped. Other columns in the file, such as CID, evidence level, mechanism, and source URL, are not read by this loader.

A synonym is searched when it is 3 to 60 characters long and is not a registry code (CAS, ChEBI, ChEMBL, UNII, SCHEMBL, DTXSID, DTXCID, RefChem, DrugBank, NSC). The tracer id is always searched first. At most five synonym queries follow it, and only while the paper limit is still open. Each name is sent in quotes.

### Search

Every Europe PMC query is sent as:

```text
({query}) AND OPEN_ACCESS:y AND IN_PMC:y
```

Europe PMC's own synonym expansion is turned off, so the names above are the names that are searched. The page size is the requested limit, at least 1 and at most 20. Hits without a PMCID are dropped. Titles lose HTML. The publication type prefers `review-article`, then `research-article`, because a later check treats a review differently from a primary study. A blank query raises before any request.

The default is 10 papers kept per tracer. The collector stops that tracer once the limit is full.

### Full text, in order

`get_paper` normalises the id first. `123`, `PMC123`, and `pmc 123` all become `PMC123`. A valid file already at `data/papers/{pmcid}.json` is returned as it is.

Otherwise three loaders run in order. The first one that returns sentences is stored.

1. **BioC** (`source: bioc`). Passages become sections. Title, abstract, introduction, methods, results, case reports, discussion, conclusion, and figure captions are kept. Tables, references, footnotes, keywords, and author front matter are dropped. A heading inside a section is dropped so it is not stored as a sentence.
2. **JATS** (`source: europepmc`). The article title, abstract paragraphs, body paragraphs, and figure captions are kept. Section names come from the heading words. Citation markers are removed with their text, so a sentence does not contain the reference number.
3. **Olostep** (`source: olostep`), on `dev/olostep` only. This runs after the other two have failed, and only when `OLOSTEP_API_KEY` is set. curagent asks Europe PMC whether this PMCID is open access. A failed lookup does not scrape. A closed article is not scraped. An open article is fetched as markdown from the public PMC page. References, bibliography, and acknowledgements are dropped. An empty scrape is not cached.

HTTP GET uses a 30-second timeout and three attempts. HTTP 429 and server errors are retried with backoff. Other client errors are not retried and are not cached. A successful body is stored under `data/cache/http/` with a key that ignores parameter order. Writes go to a temporary file and are renamed into place.

### Sentences

The kept paragraphs are turned into one paper:

- Abbreviations are collected over the whole text.
- Each paragraph is split into English sentences with `pysbd`, without rewriting the words.
- Sentence ids run over the whole paper: `{PMCID}:s0001`, `{PMCID}:s0002`, four digits.
- `paragraph` numbers the paragraph. A citation of one to three sentences is meant to stay inside one paragraph.
- `section` is one of `title`, `abstract`, `intro`, `methods`, `results`, `discussion`, `conclusion`, `other`.

Two files are written.

| File | Contents |
| --- | --- |
| `data/papers/{pmcid}.json` | The paper: metadata, abbreviations, sentences. Shared by every use case |
| `data/queries/{slug}/{pmcid}.json` | The same sentences, plus `abstract`, `full_text`, and the publication type |

`abstract` is the abstract sentences joined. `full_text` rebuilds paragraphs, with a blank line between them. The slug is the tracer id or the query, punctuation turned into hyphens, cut at 80 characters. A paper already in the query folder is not fetched again, which is why a long run can be stopped and started again. A paper that yields no sentences is skipped and listed with the error.

The command prints one line after each tracer finishes, then a total. The line appears when that tracer is done, so a quiet log at the start of a tracer means the searches for it are still running.

### Verification

On `main`, `curagent verify` does not search, and it does not call UniProt or MONDO. It reads the query files already stored for one entity. The default is the first file in sorted order. `--limit` reads more. `--table` only adds the tracer's synonyms to the prompt.

Two calls go to an OpenAI-compatible endpoint. The default base URL is `https://api.x.ai/v1`. Temperature is 0.

1. **Propose.** The model sees the full text, or the abstract when the full text is empty, and returns at most four claims. A target claim names the protein the tracer binds, is transported by, or is trapped by. A disease claim names the patients who were studied. Invented accessions are forbidden.
2. **Judge.** A second call sees the same text and one claim. It returns `supported`, `partial`, or `unsupported`, whether the relation matches the text, whether the role matches the text, and a one-sentence reason. A disease claim is scored as the study population. A protein that is only a biomarker, or the target of another tracer, is not support.

The propose call uses `LLM_*`. The judge uses `JUDGE_*` when those variables are set, and otherwise the same `LLM_*` values. A successful reply is cached under `data/cache/llm/`. A cached reply does not need an API key. A new call does.

Records are appended to `data/tracers/verification.jsonl`. A claim already stored for the same entity, paper, kind, name, and wording is not written again. The write holds a file lock and replaces the file by rename.

### Review, export, and the score

A full agent run is expected to append findings to `data/tracers/findings.jsonl` and a trace to `data/tracers/runs/`. Nothing in the tree writes those files today. The store, the screen, and the scorer on `main` know how to read them.

A finding **fills a cell** when it is a target with role `target_of_entity`, a target with relation `no_protein_target`, or a disease with role `study_population`. Other roles stay in the file so a review can see traps the run avoided. They are not exported.

The Streamlit screen lists findings for the use case chosen in the sidebar. Accept and Reject write the decision and the time since the previous decision in that browser session. A gap longer than 10 minutes is stored as 600 seconds, so a break does not look like a slow decision.

`curagent export` writes the accepted cells that fill a column. Each row carries the entity, the relation, the identifiers, the sentence ids, the quote, and a Europe PMC URL.

`curagent eval` compares four approaches with the reference file `data/tracers/eval/eval_set.csv`.

| Approach | A prediction is |
| --- | --- |
| A agent | A target from a run with mode `agent` that fills a cell, has a UniProt id, and was judged `supported` |
| L1 pipeline | The same rule, for mode `pipeline` |
| L0 plain LLM | Every target named in `baselines/l0.jsonl`. The last line per entity is kept |
| M manual | Every row in `eval/manual.csv` that has a UniProt id |

`--partial` also counts a verdict of `partial` for A and L1. A corroboration run may add a second paper to a cell. It does not add a prediction.

| Status | Meaning |
| --- | --- |
| `correct` | Every predicted accession is in the reference. Others may still be missing |
| `partly` | At least one predicted accession is in the reference, and at least one is not |
| `conflict` | Something was predicted, and none of it is in the reference |
| `none` | The approach ran and predicted no accession |
| `new` | The reference target cell is empty, and the approach found a protein |
| `not run` | This approach has no trace, baseline, or manual row for the entity |

`curagent eval-set` builds the reference file. The default sample is 25 entities, ordered by the SHA1 of the id so the choice is stable. For a sample of at least 5, about a fifth of the slots are reserved for tracers whose reference target cell is empty, which is how a later protein can show up as `new`. The long walkthrough of the report, including the current 25 entities, is [`docs/evaluation.md` on main](https://github.com/nomis-c/curagent/blob/main/docs/evaluation.md).

## Usage

### Requirements

- Python 3.11, pinned in `.python-version`
- [uv](https://docs.astral.sh/uv/)
- a network connection for a new paper or a new model call

Run the commands from the repository root. `uv run` uses the project environment.

### Install

```bash
uv sync
uv run pytest -q
```

That installs `httpx`, `pydantic`, and `pysbd`, and `pytest` for development. The review screen is an optional extra on `main`:

```bash
uv sync --extra ui
```

To build this manual locally:

```bash
uv sync --group docs
uv run --group docs mkdocs serve
```

The served site is the same manual as the [published pages](https://nomis-c.github.io/curagent/).

### Collect papers

```bash
uv run curagent 10_diseases_expanded.csv
uv run curagent 10_diseases_expanded.csv --limit 2
uv run python -u -m curagent data/input/10_diseases_expanded.csv
```

`table` is a path to a CSV, or a bare name. A bare name is opened from `data/input/`, with or without `.csv`. `--limit` is how many papers to keep per tracer. The default is 10. The maximum is 20.

`-u` flushes each line as the tracer finishes. The first pass of the full table talks to Europe PMC and NCBI for every new paper. A second pass skips files already under `data/papers/` and `data/queries/`.

One query, without a table:

```bash
uv run python -c 'from curagent.literature import collect; print(collect("\"PSMA-11\" AND affinity", limit=5))'
```

The open-access filter is added inside the search. The call returns `{"saved": [...], "skipped": [...]}` and writes the query folder plus the shared paper files.

A missing table prints `No table named …` to stderr and exits 1.

### Settings

Secrets belong in `.env` at the repository root. The file is gitignored. A variable already set in the environment wins. `.env` fills a name that is unset.

| Variable | Where | Meaning |
| --- | --- | --- |
| `OLOSTEP_API_KEY` | this branch | Enables the PMC HTML fallback. Without it, BioC and JATS are the only sources |
| `LLM_BASE_URL` | `main` | OpenAI-compatible endpoint. Default `https://api.x.ai/v1` |
| `LLM_API_KEY`, `LLM_MODEL` | `main` | Required for a new model call. A cached reply does not need the key |
| `JUDGE_BASE_URL`, `JUDGE_API_KEY`, `JUDGE_MODEL` | `main` | Optional. An empty value falls back to the matching `LLM_*` value |
| `CURAGENT_USECASE` | `main` | Folder under `data/`. Default `tracers` |
| `CURAGENT_DATA` | `main` | Replaces the `data/` directory |
| `CURAGENT_PRICE_IN`, `CURAGENT_PRICE_OUT` | `main` | Euros per million tokens. Both are required before the score prints a cost |
| `CURAGENT_DOTENV` | `main` | Path to a different env file for the model settings |

### Verify, score, review, and export

These commands are on `main`. `--usecase tracers` selects `data/tracers/`. `--root PATH` replaces that directory for one invocation.

```bash
uv run curagent eval-set --table data/input/10_diseases_expanded.csv
uv run curagent eval-set --table data/input/10_diseases_expanded.csv --all
uv run curagent eval-set --table data/input/10_diseases_expanded.csv --ids "[68Ga]Ga-PSMA-11,[18F]FDG"

uv run curagent eval
uv run curagent eval --partial

uv run curagent verify --entity "[68Ga]Ga-PSMA-11" --table data/input/10_diseases_expanded.csv
uv run curagent verify --entity "[68Ga]Ga-PSMA-11" --limit 3

uv run curagent export

uv sync --extra ui
uv run --extra ui streamlit run app.py
```

`verify --table` attaches synonyms to the prompt. The papers still come from `data/queries/{slug}/`, and the slug is built from `--entity`, so collection for that tracer has to have run first. No stored papers exits 1.

`eval` writes `data/tracers/eval/metrics.md` and prints the same markdown. It still exits 0 when every approach is `not run`. `export` writes `data/tracers/accepted.csv`. An empty findings file produces a header and zero rows.

### Library calls

| Call | Result |
| --- | --- |
| `load_entities(path)` | one entity per tracer id |
| `search_names(entity)` | tracer id, then searchable synonyms |
| `search_papers(query, limit=10)` | hit list, open-access filter already applied |
| `get_paper(pmcid)` | one paper, from disk or the network |
| `collect(query, limit=10)` | saved and skipped PMCIDs, plus the query folder |
| `collect_table(table, limit=10)` | the same, once per tracer |
| `verify_paper(...)` | judged claims, on `main`, identifiers empty |
| `write_metrics(root)` | the score, on `main` |
| `export_accepted(path, dest)` | accepted cell rows, on `main` |

### Files on disk

```text
data/
  input/10_diseases_expanded.csv       source table
  papers/PMC123.json                   shared paper: sentences and abbreviations
  queries/68Ga-Ga-PSMA-11/PMC123.json  reading copy: abstract, full text, sentences
  cache/http/{sha1}.txt                successful HTTP bodies
  cache/llm/{sha1}.json                successful model replies, on main
  tracers/                             use-case folder, on main
    eval/eval_set.csv                  reference set
    eval/manual.csv                    hand curation
    eval/metrics.md                    written by curagent eval
    findings.jsonl                     one finding per line
    runs/{run_id}.json                 one trace per run
    baselines/l0.jsonl                 plain-model baseline; last line per entity wins
    verification.jsonl                 propose-and-judge records
    accepted.csv                       written by curagent export
```

A paper file has `pmcid`, `pmid`, `title`, `year`, `source` (`bioc`, `europepmc`, or `olostep`), `abbreviations`, and `sentences`. Each sentence has `id`, `section`, `paragraph`, and `text`. The query file adds `pub_type`, `abstract`, and `full_text`.

### Tests

Tests are offline. HTTP is stubbed. The Olostep tests clear `OLOSTEP_API_KEY`.

```bash
uv run pytest -q
bash .github/scripts/run-tests.sh product
bash .github/scripts/run-tests.sh agentsync
```

In CI, the paper-collection jobs point the proxy at a closed local port, so a test that forgot its stub fails immediately.

GitHub also runs an agentsync check for merge conflicts between live agent branches. How several people and their coding agents share this repository is the [collaboration](agentsync.md) page.

### Where the code lives

```text
curagent/cli.py            paper collection; on main, also eval, export, verify
curagent/literature.py     Europe PMC search and full-text fetch
curagent/olostep.py        this branch: PMC HTML via Olostep
curagent/parse_bioc.py     PMC BioC JSON
curagent/parse_jats.py     Europe PMC JATS XML
curagent/assemble.py       paragraphs, sentences, full text
curagent/abbreviations.py  long form (short form)
curagent/entities.py       tracer table and search names
curagent/http.py           GET, retries, disk cache
curagent/schema.py         entity, paper, and on main the finding shapes
curagent/llm.py            on main: one JSON completion, cached
curagent/verify.py         on main: propose, then judge
curagent/evaluate.py       on main: reference set and the report
curagent/store.py          on main: findings, traces, export
app.py                     on main: review screen
tools/agentsync/           collaboration CLI
```

The console script `curagent` and `python -m curagent` both call `curagent.cli:main`.
