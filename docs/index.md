# curagent

`curagent` curates tables on scientific topics. It fills their empty cells with information from public scientific databases and open-access papers, and it keeps the sentence that states each value. A person accepts or rejects every value found in a paper.

The idea does not depend on a topic. One row of the table is an **entity**, for example a molecule, and its empty cells are questions about it. Papers answer the question, a public database gives the answer an ID, and the cited sentence is the evidence. What an entity is, which relations it can have, and which traps its papers contain is described in a **use case**, one Python module per topic.

## The Test Case: Radiotracers

We test `curagent` on the tracer project. The table comes from the [Tracer-Indication-Knowledge-Base](https://github.com/Duk34/Tracer-Indication-Knowledge-Base), one row is a radiotracer and a disease, and `curagent` fetches the protein target of each tracer and the diseases it was studied in. This is the use case `tracers`, and most examples in this documentation are taken from it. A second, small use case, `drugs`, runs the same code on a table of drugs.

## What Is Built In

| Part | Now | For another topic |
|------|-----|-------------------|
| Entity, relations, search words, notes for the prompts | `tracers`, `drugs` | A new [use case](userguide/configuration.md#use-case), one module |
| Facts that are curated | Protein target and disease | Another kind of fact needs [changes in the core](userguide/configuration.md#what-a-use-case-cannot-change) |
| Databases for the IDs | [UniProt](https://www.uniprot.org/) for proteins, [MONDO](https://mondo.monarchinitiative.org/) for diseases | A new lookup |
| Papers | [Europe PMC](https://europepmc.org/) for the search, [PubMed Central](https://pmc.ncbi.nlm.nih.gov/) for the full text | The same |

## Workflow

```mermaid
flowchart TD
  table["Table: entities with an empty cell"] --> mode{"--mode"}
  mode -->|agent| agent["Model picks queries, papers and sentences<br/>and corrects a rejected finding"]
  mode -->|pipeline| fixed["Two fixed queries, 5 papers,<br/>one extraction per paper"]
  agent --> ids["IDs only from UniProt and MONDO lookups"]
  fixed --> ids
  ids --> check1["Check 1, code: the cited sentences name<br/>the entity and the protein or disease"]
  check1 --> check2["Check 2, the judge: a second model call sees only<br/>the finding, the paper title and the cited sentences"]
  check2 --> unreviewed["agent_unreviewed or pipeline_unreviewed"]
  unreviewed --> decision["Accept or Reject"]
  decision -->|Update tables| reviewed["reviewed"]
```

For each entity, `curagent`

1. searches open-access papers and reads their full text,
2. picks the sentences that name the entity together with a protein or a disease,
3. looks up the ID of the protein or disease in a public database, so that no ID comes from the memory of a model,
4. checks in code that the cited sentences really name both,
5. asks a second model, the judge, whether the sentences support the value,
6. shows the value with its sentences to a person, who accepts or rejects it.

A cell that already has a value is never changed, and the existing targets and diseases are not shown to the model. A value from a paper that a person has not accepted never reaches the reviewed table.

In the [test run](userguide/test-run.md), 26 of 41 missing targets and 26 of 43 missing diseases were filled this way.

## Requirements

`curagent` works on Linux, and on Windows through [WSL](https://learn.microsoft.com/en-us/windows/wsl/), with the following dependencies:

  - python>=3.11
  - httpx>=0.27
  - pydantic>=2
  - pysbd
  - streamlit and pandas, for the review web interface only

The tested versions are in `uv.lock`. In addition, users need access to a language model behind an OpenAI-compatible endpoint with tool calling.

## Installation

Users can first install [uv](https://docs.astral.sh/uv/getting-started/installation/), and then install `curagent` using the following commands:

```bash
git clone https://github.com/nomis-c/curagent
cd curagent
uv sync --extra ui
cp .env.example .env
```

Without `--extra ui` everything works except the review web interface. The model and its key go into `.env`, see [Configuration](userguide/configuration.md#env).

To check the installation, run the tests. They need neither a key nor a network connection:

```bash
uv run pytest -q
```

## Help

For detailed usage and configuration instructions, see the documentation:

| Page | Content |
|------|---------|
| [Usage](userguide/usage.md) | Run `curagent` on an example and on your own table, review the findings |
| [Configuration](userguide/configuration.md) | Model settings, input table, and how to write a use case |
| [Output](userguide/output.md) | Curated tables, evidence, and stored files |
| [Test Run](userguide/test-run.md) | How well it worked on 132 radiotracers |

If you need further help, such as reporting a bug or suggesting a feature, please open an [issue](https://github.com/nomis-c/curagent/issues).
