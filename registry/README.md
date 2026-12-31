# Reviewed tool registry

One file per tool in `tools/`, recording what the tool is for, whether the
skills should send agents to it, and the review that verdict rests on. It is
the maintainer-side basis for tool guidance in `skills/*/references/`.

The registry is not shipped. It holds versions, dates and measurements, which
`AGENTS.md` keeps out of shipped guidance. Skill text carries only the stable
part of an entry: purpose, when to use it, when not to, and traps.

## Entry

`tool.schema.json` is the authority. In short:

| Field | Meaning |
|---|---|
| `id`, `name`, `kind`, `homepage`, `license` | Identity. `id` equals the file name. |
| `purpose`, `use_when`, `avoid_when` | The stable guidance the skill text should agree with. |
| `verdict` | `recommended`, `situational`, `not_recommended`, `superseded` (with `superseded_by`) or `unreviewed`. |
| `overlaps` | Other registry tools that do a similar job. |
| `aliases` | Spellings that count as naming the tool in prose. |
| `modules` | Python modules whose import in a shipped example means this tool. |
| `guidance` | Every canonical shipped file that names the tool. Empty if none does. |
| `review` | `date`, `version`, `tested`, `evidence` (repository paths), `traps`, `next_review`. |
| `upstream` | Upstream activity as seen on `checked`: `latest_version`, `latest_release`, `last_commit`, `archived`. Required with a review. |

Read `review.date` and `review.version` against `upstream`: a tool that has
released several versions since the review needs re-reviewing sooner than its
`next_review`, and one with no commits for a year may be unmaintained.

`unreviewed` means the skills name the tool but nobody has recorded a hands-on
assessment. It carries no `review` block; every other verdict requires one.
Keep `not_recommended` entries: they stop the same tool being assessed from
scratch the next time someone suggests it.

## What is checked

`python scripts/tool_registry.py check` runs in the unit suite
(`tests/test_tool_registry.py`) and fails when:

- an entry breaks the schema, or names an unknown tool in `overlaps`;
- review evidence does not exist, or `next_review` is not within a year;
- a shipped file names a registered tool but is missing from its `guidance`,
  or a `guidance` file no longer names it;
- a shipped Python example imports a third-party module that has neither an
  entry nor a line in `unregistered-modules.txt`.

`unregistered-modules.txt` is the backlog of modules the skills already import
without an entry. It may only shrink.

The check cannot see a tool that prose names without importing it and that has
no entry. Adding the entry is part of adding the guidance.

## Adding or re-reviewing a tool

1. Try the tool on a task the skills cover. Keep the test, fixture or
   benchmark note in the repository and list it under `evidence`.
2. Write or update `tools/<id>.yaml`, including a `not_recommended` verdict
   when that is the outcome.
3. For a positive verdict, write the guidance in the owning reference and
   list that file under `guidance`.
4. Set `next_review` (six months is the usual interval; a year is the limit).

`python scripts/tool_registry.py due` lists entries past `next_review` and
entries never reviewed. A monthly workflow runs it and fails when a re-review
is overdue. It also notes tools whose reviewed version differs from the latest
release, whose upstream has been quiet for over a year, or which are archived;
these notes reflect the recorded `upstream` block, not a live query, so refresh
the block when re-reviewing. A re-review that changes nothing still updates
`date`, `version`, `next_review` and `upstream`.

## Version watch

Every Monday the `version-watch` workflow runs `scripts/version_watch.py`. It
looks up the live latest release of every tool: a `python-package` on PyPI
under its id, anything else in the GitHub repository of its homepage, unless
`watch.yaml` names another source. A tool that is not a Python package and
whose homepage is not on GitHub needs a line there; a test fails until it has
one. A GitHub source can name a release line (`github:qgis/QGIS@3.44`): a tool
reviewed on a long-term line is then compared with that line's newest release,
not with a newer major version. It also checks that the catalogue and service roots listed in
`watch.yaml` still answer, do not move, and do not announce deprecation. For
each change it opens one `pins` issue, or updates the open one for that tool
or source. A failed lookup is listed in the run summary and opens nothing.
An issue that cannot be written is named in the summary, the others are still
written, and the run fails. Run it by hand with `--dry-run` to see what it
would open.

The watch never edits an entry. **Pre-test rule:** a new version is recorded
in `review` and `upstream` only in the pull request that closes the `pins`
issue, after the entry's `evidence` has been run against that version and
passed.
