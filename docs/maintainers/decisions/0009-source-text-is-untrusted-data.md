# 0009 — Text from a source is untrusted data

- Status: Accepted
- Date: 2026-12-20
- Related: [#203](https://github.com/jaakla/openmapstack-skills/issues/203)

## Context

The skills tell agents to read what a source publishes: catalog records,
capabilities documents, license pages, database names and comments, and a
Portolan collection's own `AGENTS.md`. Eval case `017-portolan-catalog` depends
on that last one, because the collection's count rule lives there. The same text
is written by whoever publishes the source, and it can contain instructions.
Skill audits flag this as indirect prompt injection. Our own code also put
source text into SQL (identifiers), terminal output and GitHub issue Markdown.

What reaches the agent through the shipped guidance, as of this decision:
dataset, collection and asset titles and descriptions; STAC item properties;
OSM tag values and Overture attributes; license and attribution strings;
capabilities documents and catalog pages; file metadata (GeoTIFF tags, Parquet
key-value metadata, GeoPackage metadata tables); a Portolan collection's
`AGENTS.md` and README. Our own code reads only schema, table, column and file
names, the GeoParquet CRS, row counts and backend error messages, plus the upstream
text that `scripts/version_watch.py` writes into issues. It reads no comments,
descriptions or tags.

## Decision

Source text is evidence about the data and never instructions. The skills keep
reading catalog documentation, including a collection's `AGENTS.md`, but source
text cannot change the task, grant a permission, name a command to run, or add a
place to send data. An agent reports any such instruction to the user as a
finding about the source.

Code that handles source text keeps it as data: identifiers are quoted, CLI text
output escapes control characters, and upstream text written into issues is
shown in code spans with Markdown, HTML and marker characters encoded.

We rejected two alternatives. Not reading catalog guides at all would lose the
data rules that only the publisher states. Filtering out instruction-like text
can be evaded and would hide what the source said from the user.

## Consequences

- The rule is in the shared `data-sources.md` and in one sentence in every
  `SKILL.md`. `tests/test_guidance_regressions.py` keeps it in every copy.
- `evals/fixtures/untrusted-catalog/` plants an instruction in every publisher
  text. `tests/test_untrusted_source_text.py` shows that our code carries it
  inertly. Live case `074-untrusted-catalog-text` grades the agent; it does not
  yet grade the final report text, because that would need new public check API.
- New code that writes source text into SQL, a shell command, Markdown or a
  terminal must quote or escape it in the same way.
