# Configuration

`curagent` is controlled by a settings file, an input table, and a use case:

| File | Purpose |
|------|---------|
| `.env` | Model, judge, and optional keys |
| `resources/{table}.csv` | Input table, the one to curate |
| `curagent/usecases/{name}.py` | What an entity is, its relations, and notes for the prompts |

`.env` and the tables in `resources/` are not committed.

## .env

### Example

```bash
# Model of the agent, the pipeline, and the plain model
LLM_BASE_URL=https://api.deepseek.com
LLM_MODEL=deepseek-flash
LLM_API_KEY=${DEEPSEEK_API_KEY}

# Judge (check 2). An empty value falls back to LLM_*
JUDGE_BASE_URL=
JUDGE_MODEL=deepseek-v4-pro
JUDGE_API_KEY=

# Third source of full text (optional)
OLOSTEP_API_KEY=
```

### Parameters

| Parameter | Type | Description | Required |
|-----------|------|-------------|----------|
| LLM_BASE_URL | string | OpenAI-compatible endpoint with tool calling. Default `https://api.x.ai/v1` | N |
| LLM_MODEL | string | Model name | Y |
| LLM_API_KEY | string | Key of the endpoint. Stored replies are used without it | Y |
| JUDGE_BASE_URL | string | Endpoint of the judge. Empty: `LLM_BASE_URL` | N |
| JUDGE_MODEL | string | Model of the judge. Empty: `LLM_MODEL` | N |
| JUDGE_API_KEY | string | Key of the judge. Empty: `LLM_API_KEY` | N |
| OLOSTEP_API_KEY | string | Key for [Olostep](https://olostep.com/), which reads the public PMC page if both other sources fail | N |

The following parameters are read from the environment only, not from `.env`:

| Parameter | Type | Description | Required |
|-----------|------|-------------|----------|
| CURAGENT_USECASE | string | Default use case. Default `tracers` | N |
| CURAGENT_DATA | string | Data folder. Default `data/` | N |
| CURAGENT_PRICE_IN, CURAGENT_PRICE_OUT | float | EUR per million tokens, for the cost column of the evaluation. Both are needed | N |

```bash
CURAGENT_PRICE_IN=0.25 CURAGENT_PRICE_OUT=0.40 uv run curagent eval
```

## Input Table

A table from any source can be curated, as long as its columns carry these names. A column that is missing in the input is never added, so a table without `Disease name` receives targets only. The run still searches for diseases, and their papers can end up in `Year` and `Source (URL)`.

### Example

```
entity_id,Synonyms,Target protein_ID,Target gene_ID,Disease_ID,Disease name,Target_species,Source (URL),Mechanism,Year
[11C]Choline,11C-choline;Choline C-11,,,,Prostate cancer,,,,
```

### Columns

| Column | Description | Read | Filled |
|--------|-------------|------|--------|
| entity_id | Name of the entity, required. `Tracer_ID`, `Drug_ID`, and `tracer_id` work as well | Y | N |
| Synonyms | Other names of the entity, joined with `;` | Y | N |
| Type | What the entity is, for example "small molecule" or "antibody" | Y | N |
| Target protein_ID | UniProt IDs, joined with `;` | Y | Y |
| Target gene_ID | NCBI Gene IDs, joined with `;` | N | Y |
| Target_species | Organism of the target protein | N | Y |
| Mechanism | Relation of entity and target | N | Y |
| Disease name | One disease per row | Y | Y |
| Disease_ID | MONDO ID | Y | Y |
| Year | Year of the earliest cited paper | N | Y |
| Source (URL) | Links, joined with `;` | N | Y |
| Modality, Radionuclide_ID | Properties of the test case, shown to the model when present | Y | N |

Every other column of the input is carried through unchanged. In the test case these are `Evidence Level`, `CID`, `SID`, and `Radiopharm_ID`. How each cell is filled is described in [Output](output.md#how-a-cell-is-filled).

Rows that share an entity ID belong to the same entity, which is how one entity carries several diseases.

## Use Case

A use case is one Python module in `curagent/usecases/`, registered in `USECASES` of `curagent/usecases/__init__.py`. Everything that describes the topic belongs there. It also names the folder under `data/`, so the findings of two use cases never mix.

### Example

This is the included use case `drugs`, slightly shortened:

```python
USECASE = UseCase(
    name="drugs",
    entity="drug",
    entity_short="drug",
    table=lambda: Path(__file__).with_name("drugs.csv"),
    relations={
        "inhibits": "blocks the activity of an enzyme, kinase or receptor",
        "binds": "agonist, antagonist or antibody binds a receptor or antigen",
        "no_protein_target": "the effect is not mediated by a protein target",
    },
    agent_notes=AGENT_NOTES,
    target_search=("inhibitor", "target", "binding", "mechanism"),
    disease_search=("patients", "trial"),
)
```

`agent_notes` is the text that tells the model where the evidence sits and which traps the field has, for example:

```python
AGENT_NOTES = """Look for mechanism-of-action sentences ("X is a selective inhibitor of", "X targets", "X binds").
Typical traps:
- Off-target kinases in a selectivity panel are background unless the paper calls them targets.
- Downstream signalling proteins measured after treatment are background.
- Diseases: the indication studied in patients, not diseases named as background."""
```

### Parameters

| Parameter | Type | Description | Required |
|-----------|------|-------------|----------|
| name | string | Name for `--usecase`, also the folder under `data/` | Y |
| entity | string | What one row is, used in the prompts | Y |
| entity_short | string | Short form for messages | Y |
| table | function | Returns the path of the default input table | Y |
| relations | dict | Allowed relations with their definitions | Y |
| agent_notes | string | Where evidence is found, and typical traps | Y |
| judge_notes | string | Extra notes for the judge | N |
| target_terms, disease_terms | tuple | Words that mark sentences about a target or a disease | N |
| target_search, disease_search | tuple | Words of the two fixed queries of mode `pipeline` | N |
| generic_reference | string | Pattern for how a paper refers to the entity without its name | N |
| protein_aliases | dict | Names that papers use for a protein and UniProt does not list, per gene | N |
| core_name | function | Name without a prefix: `[68Ga]Ga-PSMA-11` becomes `PSMA-11` | N |
| extra_names | function | More spellings of a name | N |

### What a Use Case Cannot Change

The topic is free, but the kinds of facts are fixed for now: the protein target of an entity (UniProt) and the diseases it was studied in (MONDO). A table about another kind of fact, such as a pathway or a tissue, cannot be curated with a use case alone. It needs a new lookup and changes in the prompts, the checks, the tables, and the web interface. If you need this, please open an [issue](https://github.com/nomis-c/curagent/issues).

## Important Notes

1. **Judge Model**: A different model for the judge than for the agent is better.

2. **Keys**: A value may point to an environment variable, so the key itself stays out of the file.

    - Example: `LLM_API_KEY=${DEEPSEEK_API_KEY}`

3. **Precedence**: The environment is read first, then `.env`.

4. **Session Header**: Each run names itself in an `x-opencode-session` header, so a subscription that routes by conversation, such as OpenCode Go, accepts the calls. `.env.example` has the settings for it.

5. **Protein Aliases**: Each alias stands for the genes it is listed under and no others. A name for a whole family, such as `hexokinase`, is not an alias, because it does not say which member the table should store.
