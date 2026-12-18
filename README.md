# curagent

curagent builds an evidence-grounded record of radiotracers. For each tracer it keeps the protein target, the diseases the tracer was studied in, and the sentences in the open-access literature that state those facts.

## The problem

A radiotracer is a labelled molecule used in PET or SPECT. The image means something only when two facts are known: which protein the tracer binds, is carried by, or is trapped by, and in which diseases it was actually used.

Those facts are scattered through papers. The tables that already list them usually cite a whole article, a label, or nothing a reader can check. A protein in that citation may be the tracer's own target, a biomarker measured in the patients, the target of a different tracer in a comparison, or background in the introduction. The table can also be wrong. curagent treats it as a **reference** to score against, and keeps the sentence so a person can decide.

## How it is implemented

curagent is a Python 3.11 package. It reads a tracer CSV, merges rows that share a `Tracer_ID`, and searches Europe PMC for open-access full text in PubMed Central. Each hit is downloaded as PMC BioC JSON, then as Europe PMC JATS XML. On this branch, an open-access article that still has no full text can be scraped from the public PMC page through Olostep. The kept prose is split into sentences with stable ids (`PMC13057127:s0096`), abbreviations are detected, and both a shared paper file and a reading copy are stored on disk. Successful HTTP responses are cached, so a run can be stopped and continued.

On `main`, a stored paper can be sent through two model calls: one proposes a few claims, the next judges each claim against the same text. A review screen accepts or rejects findings, an export writes the accepted cells with the quote and the article URL, and an evaluation report compares approaches with the reference table.

```mermaid
flowchart TD
  table["Tracer table"] --> entity["One entity per Tracer_ID"]
  entity --> search["Europe PMC search<br/>open access, in PMC"]
  search --> bioc["Full text: PMC BioC"]
  bioc --> jats["If needed: Europe PMC JATS"]
  jats --> scrape["If still needed, and open access: Olostep"]
  bioc --> sentences["Sentences with stable ids"]
  jats --> sentences
  scrape --> sentences
  sentences --> files["data/papers and data/queries"]
  files --> judge["Propose claims, then judge them"]
  judge --> review["Curator accepts or rejects"]
  review --> out["Accepted CSV"]
  files --> score["Score against the reference table"]
```

## Manual

Usage, the research background, and the pipeline in detail are in the manual:

**[curagent manual](https://nomis-c.github.io/curagent/)**

The manual is the MkDocs site built from `docs/`. From a checkout, `uv sync --group docs` and `uv run --group docs mkdocs serve` open the same pages locally.
