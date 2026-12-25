# Evaluation

`curagent eval` compares four ways of filling the table on the same tracers and writes `data/tracers/eval/metrics.md`.

| Name in the report | How it works | A prediction is |
| --- | --- | --- |
| A agent | `fill --mode agent` | A target that fills a cell, has a UniProt ID, and was judged `supported` |
| L1 pipeline | `fill --mode pipeline` | The same rule |
| L0 plain LLM | `l0`: the model answers from memory and names papers, which are then fetched and checked | Every target it names, whatever the check says |
| M manual | A person, in `eval/manual.csv` | Every row with a UniProt ID |

## Run it

```bash
uv run curagent eval-set -n 25                 # or --ids "a,b,c", or --all
uv run curagent fill --mode agent --eval
uv run curagent fill --mode pipeline --eval
uv run curagent l0 --eval
uv run curagent eval
```

`eval-set` copies the known targets and diseases of the chosen tracers into `eval/eval_set.csv`. No model sees this file. The default sample takes about a fifth of its tracers from those without a target in the table, so a new target can show up. The choice depends only on the tracer IDs and is the same every time.

An approach that has not run is shown as `—` and `not run`. `eval --partial` also counts the verdict `partial` as a prediction for A and L1.

`eval/manual.csv` has the columns `entity_id,uniprot,relation,pmcid,sentence,minutes`. Put the time on the first row of a tracer and `0` on the others. An empty `uniprot` means the person searched and found nothing.

## Which runs count

Per tracer and mode only the newest completed run counts. Findings of replaced or failed runs are left out. A tracer without a completed run is listed under Notes.

## The top table

Coverage, hit rate, and precision use only tracers that the approach ran on and that have a target in the reference.

| Column | Meaning |
| --- | --- |
| Coverage | Tracers with at least one prediction |
| Hit rate | Reference targets that were found, of all reference targets |
| Precision | Predicted targets that are in the reference, of all predicted targets |
| Papers not naming entity | A and L1: findings check 1 rejected because the sentences do not name the tracer or the protein. L0: cited papers whose title and abstract do not name the tracer |
| Claims supported | Verdict `supported`, of all judged target claims |
| Traps | Findings recorded with a role that fills no cell: biomarker, target of another tracer, comparison, background |
| Person min / correct cell, Person min / entity | Review time for A and L1, working time for M |
| Run min / entity | Mean run time. Runs that used stored model replies are left out |
| Tokens / entity, EUR / entity | Tokens of the counting runs, without the judge. EUR needs `CURAGENT_PRICE_IN` and `CURAGENT_PRICE_OUT` |

Every ratio is printed with its counts, for example `78% (7/9)`. With a handful of tracers one finding moves a rate by several points, so read the counts.

Two things to keep in mind when comparing:

- The reference can be wrong or incomplete. A prediction that is not in it lowers the precision even if a paper supports it.
- The judge sees full-text sentences for A and L1 but only titles and abstracts for L0. That favours A and L1 in the column Claims supported.

## Status of one tracer

| Status | Meaning |
| --- | --- |
| `correct` | Every predicted target is in the reference. Others may still be missing |
| `partly` | Some predicted targets are in the reference, some are not |
| `conflict` | None of the predicted targets is in the reference |
| `none` | The approach ran and predicted nothing |
| `new` | The reference has no target and the approach found one. Not part of the rates |
| `not run` | No completed run, baseline, or manual row |

## The other sections of the report

- **L0 verdicts**: how many claims of the plain model are supported, and how many cite no paper (`no_citation`) or one that does not exist (`invalid_id`).
- **Agent and pipeline details**: accepted and rejected findings, verdicts, agreement between judge and person, and how many found diseases are in the reference.
- **Second paper**: targets supported by two or more papers.
- **In our table, not confirmed**: reference targets that were not found on a tracer where something else was.
- **Per entity**: status and predicted targets for each tracer.

Review time is the time since the previous decision in the same browser session. The first decision counts 0 seconds, a pause of more than 10 minutes counts 10 minutes.
