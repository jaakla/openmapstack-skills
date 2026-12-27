# 0010 — Results vary between runs; the skills make them auditable, not identical

- Status: Accepted
- Date: 2026-12-22
- Related: [#200](https://github.com/jaakla/openmapstack-skills/issues/200),
  [#201](https://github.com/jaakla/openmapstack-skills/issues/201),
  [Build this for my area](../../build-for-my-area.md),
  [0001](0001-separate-evidence-tiers.md)

## Context

The "Build this for my area" page gives a prompt for each demo. Issue #200 proposed to back
each prompt with recorded runs in a second area: the same workflow run again elsewhere, with
an independent numerical check, as evidence that the prompt works for other places.

That evidence does not show what it seems to show:

- A real analysis is not one prompt. Its author asks follow-up questions, changes the method
  and adjusts the result to their own needs and taste.
- A demo's prompt shows how simple it was to make that analysis for one area, such as Tartu
  in Estonia. Whether it carries to another area depends on what data that area has, on local
  specifics, and on the user's own intent and skill in pointing the agent to suitable
  replacement data.
- Model output is not deterministic. The same prompt for the same area, run twice in the same
  agent or in two agents, gives somewhat different projects and results. Other users in other
  areas get results that differ more.

Two people who do the same non-trivial analysis also do it differently. That is acceptable
when both do the task correctly.

## Decision

OpenMapStack is not a template engine. A new analysis is not expected to look, work or
conclude exactly like the demo it started from.

What the skills assure is that each run is auditable and correct within its stated tolerance:
the sources, licences and dates are listed and pinned; assumptions and CRS choices are
explicit; the pipeline is deterministic and can be rerun; validation and checks show what
holds and what could not be checked. Variation between runs is therefore visible and can be
judged. It is not removed.

A "Build this for my area" prompt is a starting point that shows how the demo was made. It is
not a tested recipe, and the banner does not promise the demo's result for another area.

## Consequences

- Reproducibility means that rerunning one project gives the same outputs
  (`openmapstack verify --rerun`). It does not mean that rerunning a prompt gives the same
  project.
- Checks and evals grade what must hold in every correct run: provenance, validity,
  correctness within tolerance and honest disclosure of what was not checked. They do not
  grade resemblance to a demo or to a reference output's look.
- No recorded "same prompt, another area" runs are kept as evidence for a prompt. New sample
  topics, with their data and runs, belong in
  [openmapstack-samples](https://github.com/jaakla/openmapstack-samples), and their prompts are
  added to the banner dialog as described in [Build this for my area](../../build-for-my-area.md).
- A prompt stays short. It says which of the demo's data to replace and asks the agent to list
  its sources before it builds and to say what it could not check.

## Alternatives considered

### Recorded second-area runs for every prompt (#200)

Rejected. Running our own reference pipeline in a second area tests that pipeline, not the
prompt a visitor gives to their agent. One agent run per area is a single sample of a process
that varies by design, and it costs model spend on every prompt change.

### Strict templates that reproduce the demo

Rejected. A template fits only areas that have the same data, and it overrides the user's own
intent, which is the reason to use an agent instead of a fixed tool.
