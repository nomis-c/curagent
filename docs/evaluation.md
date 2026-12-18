# Evaluation: how this part works

This page is a picture of the evaluation slice (person C): the answer key, the score report, the review screen, and the export. It describes what `curagent eval-set`, `curagent eval`, and `curagent export` do in this repo. The shared field names stay in `schema.md` and `AGENTS.md`. The behaviour below is what `curagent/evaluate.py`, `curagent/store.py`, `curagent/cli.py`, and `app.py` do today.

## Where this part sits

Three people share one pipeline. A runs the agent, the fixed pipeline, and the plain-LLM baseline. B reads papers and looks up UniProt and MONDO. C hides the known answers, scores everyone against them, and gives a person a screen to accept or reject findings.

```mermaid
flowchart LR
  table["Tracer table<br/>data/input/10_diseases_expanded.csv"]
  agent["A and B<br/>agent, pipeline, corroboration, L0"]
  key["C builds the answer key<br/>eval/eval_set.csv"]
  score["C scores four approaches<br/>eval/metrics.md"]
  review["C review screen<br/>Accept or Reject"]
  export["C export<br/>accepted.csv"]

  table --> key
  table --> agent
  agent --> findings["findings.jsonl<br/>runs/*.json<br/>baselines/l0.jsonl"]
  key --> score
  findings --> score
  findings --> review
  review --> findings
  findings --> export
```

The agent is never shown `known_uniprot` or `known_diseases`. Those two columns are the answer key.

## What has to exist before a command is useful

| Command | Reads | Writes | Ready today? |
| --- | --- | --- | --- |
| `curagent eval-set` | The tracer table only | `data/tracers/eval/eval_set.csv` | Yes. The 25-entity key is already written. |
| `curagent eval` | The key, plus whatever of the files below exist | `data/tracers/eval/metrics.md` | The command runs. Every approach is `not run` until the other files arrive. |
| `curagent export` | `findings.jsonl` | `data/tracers/accepted.csv` | Waiting on findings. |
| `streamlit run app.py` | Findings, runs, L0 | Review fields back into `findings.jsonl` | Waiting on findings. Needs `streamlit`. |

`curagent eval` does not need every file. A missing file means that approach did not run. The report is then a row of `—` and a per-entity status of `not run`.

Files the score reads, all under `data/tracers/` unless `--root` or `CURAGENT_DATA` says otherwise:

```
data/tracers/
  findings.jsonl            one FindingRecord per line          from the agent, pipeline, judge, corroboration
  runs/*.json               one trace per run                   mode is agent, pipeline, or corroborate
  baselines/l0.jsonl        one L0Result per line               plain LLM; the last line per entity is kept
  eval/eval_set.csv         the hidden answer key               this part, already written
  eval/manual.csv           hand curation                      optional; approach M
  eval/metrics.md           the report                          this part writes it
  accepted.csv              accepted cells                      this part writes it
```

A run, a finding, an L0 line, or a manual row whose entity is outside the eval set is ignored. Tokens from those runs are ignored too.

## The four approaches

| Name in the report | Where the predictions come from | A prediction is |
| --- | --- | --- |
| A agent | A run file with `"mode": "agent"` | A stored target finding that fills a cell, has a UniProt id, and was judged `supported` |
| L1 pipeline | A run file with `"mode": "pipeline"` | The same rule as A |
| L0 plain LLM | `baselines/l0.jsonl` | Every target the model names, whatever the verdict |
| M manual | `eval/manual.csv` | Every row that has a UniProt id |

A corroborate run (`"mode": "corroborate"`) adds extra papers to cells the agent already found. It does not add a prediction, a token total, or a Check 1 count.

`curagent eval --partial` also treats a judge verdict of `partial` as a prediction for A and L1, including for disease precision and for `no_protein_target` cells. The claims-supported ratio stays `supported` over `supported + partial + unsupported` either way.

```mermaid
flowchart TD
  rec["One stored finding whose run mode is agent or pipeline"]
  rec --> kind{"kind is target?"}
  kind -->|no| disease["Disease path: study_population findings can count for disease precision"]
  kind -->|yes| cell{"Fills a cell?"}
  cell -->|no| trap["Left out of the prediction set. A trap role on this finding is still counted"]
  cell -->|yes| uid{"Has a UniProt id?"}
  uid -->|no| notarget["no_protein_target. Counted in its own sentence when the judgement is in the prediction set. Left out of the UniProt rates"]
  uid -->|yes| judge{"Judgement is supported, or partial when --partial is set?"}
  judge -->|yes| pred["This UniProt id is a prediction for A or L1. A supported judgement also counts in Claims supported"]
  judge -->|no| claim["partial and unsupported still sit in the Claims supported denominator. supported is the numerator"]
```

"Fills a cell" means:

- a target whose `protein_role` is `target_of_entity`, or whose `relation` is `no_protein_target`
- a disease whose `disease_role` is `study_population`

Other roles document traps. They stay in `findings.jsonl` and stay out of the prediction set.

## Building the answer key

The source table is `data/input/10_diseases_expanded.csv`: 238 rows, one row per tracer and indication. Rows that share a `Tracer_ID` become one entity. That merge produces 132 tracers.

| From the table | How it is read |
| --- | --- |
| Id | The first nonempty value among `Tracer_ID`, `Drug_ID`, `entity_id`, `tracer_id` |
| Type | `Type`, else `type`. The first nonempty value is kept. |
| Targets | `Target protein_ID`, else `known_uniprot`. Split on `;`. First-seen order. Duplicates dropped. |
| Diseases | A nonempty `Disease name` cell is one disease, semicolon included. Several rows for the same tracer become several diseases. |
| Diseases, eval-set file | `known_diseases` is split on `;`. This is how `eval_set.csv` is read back. |

Empty id cells are skipped. Empty target cells stay empty: the answer key has no UniProt id, and a later prediction on that tracer gets status `new`.

The table as merged:

- 91 tracers have at least one gold UniProt id (125 target cells)
- 41 tracers have an empty target cell
- 85 tracers have at least one disease (187 disease names)
- `Disease_ID` is empty on all 238 rows, so disease scoring matches names

One disease name itself contains a semicolon: `[99mTc]Sodium pertechnetate` has `Bone Diseases; Bone Neoplasms` as a single indication, plus `Thyroid carcinoma`. That tracer is not in the current 25. The eval-set file joins diseases with `;` and `curagent eval` splits that column on `;`, so a name that contains `;` would be read back as two diseases. The current 25 has no such name.

Two ids are the same tracer written twice, both with an empty target and the same two diseases: `2-[18F]Fluoro-2-Deoxy-D-Glucose` and `[18F]FDG`. Both are in the 25. They are scored as two entities.

### How the 25 are chosen

`curagent eval-set -n 25` (25 is the default):

1. Split the 132 tracers into "has a gold target" and "target cell empty".
2. When `-n` is at least 5 and the empty-target group is not empty, reserve `max(1, round(n × 0.2))` slots for it, and never more slots than that group has. For 25 that is 5. The other slots come from the group that has a target. If that group runs out, the leftover slots are filled from the empty-target group. Below 5, every slot comes from the group that has a target.
3. Inside each group, order by SHA1 of the entity id. The sample does not depend on Python's hash randomisation. This table has enough tracers in both groups, so the default sample is 20 with a target and 5 without.
4. Write the chosen entities in the original table order. `-n` larger than the merged table writes every entity, same as `--all`.

`--all` writes every entity. `--ids a,b,c` writes those ids in that order and stops with an error if any id is missing; nothing is written in that case. When `--ids` is set, `-n` and `--all` are not used.

The written header is `entity_id,type,known_uniprot,known_diseases`. An older file whose first column is `tracer_id` still loads.

### The 25 that are on disk

`data/tracers/eval/eval_set.csv` has 25 entities, 20 with a gold target (28 target cells), and 20 with at least one disease. Blank target cells are the five rows with an empty UniProt column. They exist so a real protein found later can show up as `new` and stay out of hit rate. Spaces after `;` below are only there to make the table readable. The CSV has none, and the loader strips each piece.

| Entity | Type | Gold UniProt | Gold diseases |
| --- | --- | --- | --- |
| 2-[18F]Fluoro-2-Deoxy-D-Glucose | small molecule | | Temporal lobe epilepsy; Diseases of coronary artery |
| [68Ga]Ga-DOTA-TOC | peptide | P30874 | Neuroendocrine tumour, NOS; Meningioma |
| [68Ga]Ga-PSMA-11 | peptide | Q04609 | Prostate cancer |
| [18F]FDG | small molecule | | Temporal lobe epilepsy; Diseases of coronary artery |
| [111In]In-DTPA-Octreotide | peptide | | Neuroendocrine tumour, NOS; Hypercortisolism (Cushing syndrome); Refractory cancer |
| [67Ga]Gallium citrate | small molecule | | Bronchogenic carcinoma; Lymphoma; Hodgkin lymphoma; Fever of unknown origin; Lung cancer |
| [123I]FP-CIT | small molecule | Q01959 | Parkinson disease; Lewy body disease; Essential Tremor; Progressive supranuclear palsy; Multiple system atrophy |
| [201Tl]Thallium chloride | small molecule | | Infarcted myocardium; Myocardial ischemia |
| [18F]AlF-FAPI-74 | small molecule | Q12884 | |
| [18F]-rhPSMA-7.3 | small molecule | Q04609 | |
| [68Ga]Ga-JR11 | peptide | P30874 | Tumor-Induced Osteomalacia |
| [18F]αvβ6-BP | peptide | P06756; P05106 | Primary or metastatic cancer; SARS CoV2 Infection; Other specified malignant neoplasms of bronchus or lung |
| [68Ga]Ga-Trivehexin | peptide | P06756; P05106; P18564 | Pancreatic cancer |
| [68Ga]Ga-AE105 | peptide | Q03405; P00749 | Breast cancer; Neuroendocrine tumour, NOS; Aggressive Cancer |
| [111In]In-3BP-227 | small molecule | P30989 | |
| [68Ga]Ga-N188 | peptide | Q96NY8 | Bladder cancer |
| [89Zr]Zr-DFO-Atezolizumab | antibody | Q9NZQ7 | Cancer |
| α-[11C]-methyl-L-tryptophan | small molecule | P14902; P08908 | Neuroendocrine tumour, NOS |
| [11C]BF-227 | small molecule | P05067 | |
| [11C]AZD2184 | small molecule | P05067 | Alzheimer's disease |
| [18F]DPA-714 | small molecule | P30536 | Triple negative breast cancer; Amyotrophic lateral sclerosis; Alzheimer's disease |
| [18F]ISO-1 | small molecule | Q99720; Q5BJF2 | Cellular Proliferation in Tumors |
| [11C]MePPEP | small molecule | P21554; P34972 | neurological and psychiatric disorders |
| [11C]NE40 | small molecule | P21554; P34972 | |
| [11C]MK-3168 | small molecule | O00519 | Schizophrenia or other primary psychotic disorders |

Repeated UniProt ids on one row are several target cells. `[68Ga]Ga-Trivehexin` contributes three cells to the 28.

## Status of one entity

Each approach gets its own status. "Ran" means: an agent or pipeline trace exists for A or L1, an L0 line exists for L0, or a manual row exists for M. A trace with no finding still counts as ran, and the status is `none`.

```mermaid
flowchart TD
  start["One entity under one approach"]
  start --> ran{"Did this approach run?"}
  ran -->|no| nr["not run"]
  ran -->|yes| any{"Any predicted UniProt id?"}
  any -->|no| none["none"]
  any -->|yes| gold{"Does the answer key list a target?"}
  gold -->|no| new["new"]
  gold -->|yes| hit{"Is any predicted id in the key?"}
  hit -->|no| conflict["conflict"]
  hit -->|yes| allin{"Is every predicted id in the key?"}
  allin -->|yes| correct["correct"]
  allin -->|no| partly["partly"]
```

| Status | Meaning |
| --- | --- |
| `correct` | Every predicted id is in the key. The approach may still have missed other gold ids. |
| `partly` | At least one predicted id is in the key, and at least one is not. |
| `conflict` | The approach predicted something, and none of it is in the key. Worth a look: the table may be wrong. |
| `none` | The approach ran and predicted no UniProt id. |
| `new` | The key has no target, and the approach found one. Kept out of coverage, hit rate, and precision. |
| `not run` | This approach has no trace, L0 line, or manual row for this entity. |

Same gold list `Q04609; P30874`, four different outcomes:

| Predicted | Status | Why |
| --- | --- | --- |
| `Q04609` | correct | The one prediction is in the key. `P30874` was missed, and the status is still correct. |
| `Q04609; P99999` | partly | One hit and one extra id. |
| `P99999` | conflict | A prediction, and it is not in the key. |
| nothing, but the approach ran | none | |
| anything, and the key target cell is empty | new | |

An L0 target claim with an empty UniProt field is scored as the token `name:` plus the claim name, for example `name:PSMA`. The file itself still has an empty `uniprot`. That token cannot equal a gold accession, so it pulls precision down and can make the status `conflict` or `partly`.

A manual row with an empty UniProt field means the person searched and found nothing. The entity counts as ran (`none`, when no other row has an id). Its minutes still count.

## The numbers in the top table

The three main rates use only entities that this approach ran on and that have at least one gold UniProt id. Status `new` is outside all three. An entity the approach did not run on is outside all three.

They are micro rates. An entity with three gold ids weighs three times an entity with one id in hit rate. Coverage is the one rate that counts entities.

A ratio with a zero denominator is printed as `—`. Otherwise it is the nearest whole percent plus the raw fraction, for example `50% (1/2)`.

```mermaid
flowchart LR
  subgraph pool ["Entities that count"]
    ran["The approach ran"]
    has["The key lists a UniProt id"]
  end
  ran --> use["Scored pool"]
  has --> use
  use --> cov["Coverage: how many of them got any prediction"]
  use --> hit["Hit rate: gold ids recovered, over gold ids"]
  use --> prec["Precision: predicted ids that are in the key, over predicted ids"]
```

| Column | Formula | Who it applies to |
| --- | --- | --- |
| Coverage | Entities with at least one prediction, divided by entities in the scored pool | A, L1, L0, M |
| Hit rate | Gold ids that were predicted, divided by gold ids in the scored pool | A, L1, L0, M |
| Precision | Predicted ids that are in the key, divided by predicted ids | A, L1, L0, M |
| Papers not naming entity | See the two definitions under this table | A, L1, L0. `—` for M, and `—` when there is nothing to divide by |
| Claims supported | `supported` divided by `supported + partial + unsupported` | A, L1, L0. `invalid_id` and `no_citation` stay out of this fraction |
| Traps | Count of stored findings with a trap role | A and L1, and only once that approach has run. `0` is a real zero. `—` means it did not run |
| Min / correct cell | Minutes divided by gold ids recovered | M from `manual.csv`. A from review time, once any review has a time. `—` when no gold id was recovered |
| Min / entity | Minutes divided by entities the approach ran on | Same two approaches |
| Tokens / entity | Prompt plus completion tokens, divided by entities the approach ran on | A and L1. Shown as a whole number |
| EUR / entity | Cost of those tokens, divided by the same entity count | A and L1, once both prices are set. Four decimal places |

Papers not naming the entity is a call count, not a count of unique papers:

- A and L1: `record_finding` calls whose rejection error contains the text `do not name`, divided by `record_finding` calls whose tool result is `accepted` or `rejected`.
- L0: citations with `exists` true and `mentions_entity` false, divided by citations with `exists` true. Disease claims are included. A citation that appears on two claims is counted twice.

Claims supported counts target findings that fill a cell and have a UniProt id. The entity does not need a gold target, so a good finding on an empty-target tracer raises this number and leaves hit rate unchanged. `--partial` does not change this column.

Trap roles, counted on every stored finding of that run mode, with no judgement filter:

- target: `biomarker`, `target_of_other`, `background`
- disease: `comparison`, `background`

### A small made-up score

Three entities. A ran on all three. This is an illustration of the arithmetic, not the report on disk.

| Entity | Gold | A predicted | Status | In the scored pool? |
| --- | --- | --- | --- | --- |
| E1 | Q04609, P30874 | Q04609 | correct | yes |
| E2 | Q01959 | nothing | none | yes |
| E3 | empty | Q12884 | new | no |

- Coverage is 1/2 = `50% (1/2)`. E1 predicted something. E2 did not. E3 is out.
- Hit rate is 1/3 = `33% (1/3)`. E1 recovered one gold id out of two. E2 recovered none out of one. E2's miss is in the hit rate.
- Precision is 1/1 = `100% (1/1)`. E2 predicted nothing, so it adds nothing here.
- "In our table, not confirmed" lists E1's missed `P30874`, because E1 did predict something else. E2's total miss stays out of that list and stays inside the hit rate.

### Minutes, tokens, euros

Manual minutes are the sum of the `minutes` column on rows inside the eval set. The file convention is to put the time on the first row of a tracer and `0` on the later rows. The scorer adds whatever numbers are there.

Review minutes for A are the sum of `review_seconds` on findings this approach stored that a person has accepted or rejected, divided by 60. The denominator of "per entity" is every entity the agent ran, including ones nobody reviewed. The denominator of "per correct cell" is gold ids recovered (`pred_hits`). L0 and L1 print `—` in both minute columns.

On the review screen, the first Accept or Reject of a browser session is stored as 0 seconds. Each later decision stores the seconds since the previous one. A pause longer than 10 minutes is stored as 600 seconds.

Tokens are summed across every agent run for A, and every pipeline run for L1, for entities in the eval set. Two runs of one entity add their tokens, and the entity still counts once in the denominator. Corroborate runs stay out of both totals.

EUR uses euros per million tokens:

`(prompt tokens / 1_000_000 × PRICE_IN) + (completion tokens / 1_000_000 × PRICE_OUT)`

then divided by the number of entities that ran. Both `CURAGENT_PRICE_IN` and `CURAGENT_PRICE_OUT` must be set, or the cell is `—`. The names `AICER_PRICE_IN` and `AICER_PRICE_OUT` are accepted. The values are read when the command runs.

## The rest of the report

After the top table, `eval/metrics.md` has these sections.

**L0 verdicts.** When any L0 claim was scored, five rows: `supported`, `partial`, `unsupported`, `invalid_id`, `no_citation`. When none were, the section says that no L0 baseline has been written for this eval set. The last JSON line for an entity replaces earlier lines for that entity.

**Agent and pipeline details**, once for A and once for L1.

- Check 1 accepted: stored findings whose run mode is agent or pipeline. A rejected tool call never becomes a stored finding.
- Check 1 rejected: `record_finding` steps in those traces whose result status is `rejected`.
- Judge verdicts: stored findings with a judgement, counted as supported, partial, unsupported.
- Judge vs curator: among reviewed findings, the pairs supported+accepted, supported+rejected, unsupported+accepted, unsupported+rejected, and the two partial pairs. Agreement is the first and the fourth of those, divided by the four supported/unsupported pairs. Partial is printed and left out of that ratio. With no reviewed finding, the line says no reviewed findings yet.
- Disease precision: study-population disease findings whose judgement is in the prediction set (`supported`, plus `partial` when `--partial` is on). A finding is a hit when its name matches a gold disease name. The name used is `disease_label` when the lookup filled one, otherwise `finding.disease_name`, plus every entry in `disease_synonyms`. Matching ignores case and repeated spaces. Two findings of the same disease count twice. The answer key has names only, because `Disease_ID` is empty.
- A closing sentence appears when any `no_protein_target` cell was judged in the prediction set. Those cells have no UniProt id, so they stay out of coverage, hit rate, and precision.

**Second paper.** The cells are agent target findings that are judged `supported`, fill a cell, have a UniProt id, and are not `study_type = review`. One cell is one pair `(entity, UniProt)`. The report gives the share of those cells that have at least two distinct PMCIDs. "Before" uses agent papers. "After" uses the same cells and adds PMCIDs from corroborate findings. Corroboration can raise the numerator. It does not add cells.

**In our table, not confirmed.** Gold ids the approach missed on an entity where it also predicted at least one id. A `correct` entity can appear here when it found one gold id and missed another. A `none` entity does not appear here. A `new` entity does not appear here.

**Per entity.** One row per eval-set entity, in eval-set order. Gold ids, then for each approach a status and the predicted ids in alphabetical order.

**Notes.** A finding whose `run_id` matches no run file is left out of A and L1, and its record id is listed here.

## Review screen and export

`streamlit run app.py` opens the review screen. The sidebar lists use-case folders under `data/` other than `input`, and shows how many findings, runs, L0 entities, and pending reviews that folder has. The filter is pending, accepted, rejected, or all. Each finding shows the cited sentences, the judgement, warnings, and a Europe PMC link of the form `https://europepmc.org/article/PMC/{pmcid}`. Accept and Reject write `review`, `reviewed_at`, and `review_seconds` back to `findings.jsonl`. The first decision of the session contributes 0 seconds. A gap over 600 seconds is stored as 600.

`curagent export` writes `accepted.csv`. A row is included when `review` is `accepted` and the finding fills a cell. An accepted biomarker stays in `findings.jsonl` and stays out of the CSV.

| Column | Taken from |
| --- | --- |
| Entity_ID | `entity_id` |
| Kind | `finding.kind` |
| Relation | `finding.relation` |
| Target protein_ID | `finding.uniprot` |
| Target gene_ID | `gene_id` |
| Target_species | `finding.species` |
| Disease_ID | `finding.mondo` |
| Disease name | `disease_label`, or `finding.disease_name` when the label is empty |
| Evidence | sentence ids, joined with `;` |
| Quote | the cited sentence texts, joined with a space |
| Source (URL) | `https://europepmc.org/article/PMC/{pmcid}` |

Writes to `findings.jsonl` take an exclusive lock on a sibling `.lock` file. A full rewrite is written to a temp file and renamed into place. The review screen and a parallel agent can both write the file.

## What is on disk right now

| File | State |
| --- | --- |
| `data/tracers/eval/eval_set.csv` | Written. The 25 entities in the table above. |
| `data/tracers/eval/metrics.md` | Written. All four approaches are `—`, and every entity is `not run`. |
| `data/tracers/findings.jsonl` | Not created yet. Comes from A after agent or pipeline runs and the judge. |
| `data/tracers/runs/*.json` | Not created yet. The `mode` field is what separates A, L1, and corroboration. |
| `data/tracers/baselines/l0.jsonl` | Not created yet. Comes from A's L0 baseline. |
| `data/tracers/eval/manual.csv` | Not created yet. Optional hand curation for approach M. |
| `data/tracers/accepted.csv` | Not created yet. `curagent export` writes it after someone accepts findings. |

`data/` is gitignored. The answer key is on this machine and is not part of a commit.

## Commands

From the repo, with the package installed:

```bash
curagent eval-set --table data/input/10_diseases_expanded.csv
curagent eval
curagent eval --partial
curagent export
streamlit run app.py
```

Useful flags:

| Flag | Effect |
| --- | --- |
| `--usecase NAME` | Folder under `data/`. Default `tracers`, or `CURAGENT_USECASE`, or `AICER_USECASE`. |
| `--root PATH` | Use this directory instead of `data/{usecase}`. |
| `eval-set --table PATH` | Required. The source CSV. |
| `eval-set -n 25` | Sample size. Default 25. |
| `eval-set --all` | Every entity after the merge. |
| `eval-set --ids a,b` | Exactly these ids, in this order. |
| `eval-set -o PATH` | Where to write the key. Default `eval/eval_set.csv` under the use-case directory. |
| `eval --partial` | Count judge verdict `partial` as a prediction for A and L1. |
| `export -o PATH` | Where to write the CSV. Default `accepted.csv` under the use-case directory. |
| `CURAGENT_DATA` | Data root. `AICER_DATA` is the fallback. Default is the repo's `data/` directory. |
| `CURAGENT_PRICE_IN`, `CURAGENT_PRICE_OUT` | Euros per million tokens. Both are required for the EUR column. |

Paths and prices are read when the command runs.

After A has written findings and runs, run `curagent eval` again. The same command fills in L0 when `baselines/l0.jsonl` exists, and M when `eval/manual.csv` exists. Each missing piece leaves its own row as `not run`.
