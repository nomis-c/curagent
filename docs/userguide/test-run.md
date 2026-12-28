# Test Run

We tested `curagent` on the tracer project: a table of 132 radiotracers from the [Tracer-Indication-Knowledge-Base](https://github.com/Duk34/Tracer-Indication-Knowledge-Base). 72 of them had no protein target, no disease, or neither. Both modes searched for the missing values, and a person reviewed the findings.

| | |
|---|---|
| Date | 25 to 28 December 2026 |
| Model of the agent and the pipeline | `deepseek-v4.1-flash` |
| Judge | `claude-haiku-5-5` |
| Sources | Europe PMC, PubMed Central, UniProt, MONDO |

## Result

Counted are only values that the person accepted.

| Missing before | Tracers | Filled | Still open |
|----------------|---------|--------|------------|
| Protein target | 41 | 26 (63%) | 15 |
| Disease | 43 | 26 (60%) | 17 |

Of the 26 tracers with a new target entry, 15 received a UniProt ID. For the other 11, papers state that the tracer has no protein target.

## Can the Proposals Be Trusted?

**The judge sorts well, but it does not replace the review.** These are the 138 proposed values for the gaps, by the best verdict of the judge:

| Verdict | Values | Accepted by the person |
|---------|--------|------------------------|
| `supported` | 91 | 83 (91%) |
| `partial` | 26 | 6 (23%) |
| `unsupported` | 21 | 0 |

**Known targets were mostly confirmed when something was found.** Both modes also ran on 38 tracers whose target was already in the table. The software does not see these values, so they can be compared:

| | Agent | Pipeline |
|---|-------|----------|
| Tracers with a supported target | 25 of 38 | 25 of 38 |
| Found targets that are in the table | 24 of 25 | 24 of 27 |
| Targets of the table that were found | 24 of 52 | 24 of 52 |

What `curagent` finds is usually right, but it misses about half of the known targets. A found target that is not in the table is not always wrong, because the table can be incomplete.

**A model without sources cannot show its evidence.** We asked a plain model (`deepseek-flash`) for targets, diseases, and papers of 8 tracers. It named 7 of the 9 known targets, as many as the pipeline and more than the agent (5), so for well-known tracers it knows the answer. But 42 of the 48 existing papers it cited do not name the tracer in the title or abstract. The advantage of `curagent` is the evidence, not the knowledge.

## Agent or Pipeline?

| | Agent | Pipeline |
|---|-------|----------|
| Missing targets filled | 25 | 16 |
| Missing diseases filled | 21 | 22 |
| Tokens per tracer | about 356,000 | about 15,000 |
| Time per tracer | about 2 minutes | about 1 minute |

A tracer counts for both modes if both proposed an accepted value. The agent is better at targets and needs about 24 times the tokens. For diseases the pipeline is as good. Together they fill more diseases than either one alone.

The review took about 80 minutes for 155 decisions. The person had notes on the values from a [pre-review](output.md#pre-review-advice).

## Limits of This Test

- One person reviewed the findings and saw the verdict of the judge, so the two are not independent.
- After the first run, the recognition of protein names was improved with cases from this table, and part of the tracers ran again. A new table can give a lower result.
- 16 of the 90 accepted findings come from animal studies.
- 59 of the 79 agent runs ended at the limit of tool calls, which was 40, or 80 for tracers that ran again with a higher limit. Their findings count.
- The tokens do not include the judge. The time of the pipeline is the mean of only 10 runs, because the others used stored replies.
- There is no comparison with a person who curates the same tracers by hand.
- The test covers one topic. The numbers do not carry over to another one.

## Testing Your Own Table

If your table already contains some targets, you can measure `curagent` against them:

```bash
uv run curagent eval-set -n 25                 # or --ids "a,b,c", or --all
uv run curagent fill --mode agent --eval
uv run curagent fill --mode pipeline --eval
uv run curagent l0 --eval                      # plain model without sources
uv run curagent eval
```

The report is `data/{usecase}/eval/metrics.md`, and the tab Compare of the web interface shows it.
