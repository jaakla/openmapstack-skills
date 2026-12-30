# Static security check

`.github/workflows/security-static.yml` (#290) runs `scripts/security/static.py` on every pull
request, on pushes to `main`, weekly and on demand. It is separate from the secret, skill-bundle
and dependency checks and writes its own result.

## What it reads and with which tool

- **Bandit** (pinned in `security/static/requirements.txt`) reads the Python that
  `security/static/scope.yaml` selects: `openmapstack/`, `scripts/`, `templates/`, `examples/`
  and the copies under `skills/`. It parses the code; it never imports or runs it.
- **zizmor** (same file) reads every workflow and composite action, offline and without a token.
- Not in scope: `tests/`, `evals/`, `presentations/`, shell scripts, HTML/JS templates.
- Bandit reads only `.py` files. A Python helper must have a `.py` suffix and lie under a scoped
  path; `tests/test_security_static.py` fails when a tracked `.py` file, or a tracked file with a
  python shebang, lies outside both the scope and the three excluded directories above.

A shipped copy under `skills/` that is byte-identical to its source in `templates/` or
`examples/` (see `scripts/sync_skill_assets.py`) is reported once as `copy-of:<source>`; a copy
that has drifted is analysed as itself.

## What fails the check

Only findings at or above the gate:

- Bandit: high confidence and medium or high severity.
- zizmor: any finding of `template-injection`, `dangerous-triggers`, `excessive-permissions`,
  `unpinned-uses` or `artipacked`, whatever its persona or confidence; any other audit when the
  regular persona reports it with high confidence and medium or high severity.

Everything below the gate is counted in the result under `below_gate`, by rule, and does not
fail the check. On the tree this check was introduced on (`main` at c537578), 17 rules were
there; why each one does not gate:

| rule | count | rated (severity, confidence, zizmor persona) | why it does not gate |
| --- | --- | --- | --- |
| `bandit:B608` SQL built as a string | 137 | medium, medium (113) or low (24) | Bandit flags every formatted string that looks like SQL. Here the SQL runs in DuckDB or PostGIS on the project's own data, from the checks and connectors (`openmapstack/checks`, `openmapstack/connectors`, `metamorphic.py`) and the example pipelines. A sample of eight sites read for this note interpolated file paths, constants, `?` placeholder lists, identifiers passed through `quote_identifier()`/`_quote()`/`_quoted()`, and, in the connectors, the source query that the project's own manifest declares, which is SQL by design. The 137 sites were not reviewed one by one. Bandit rates none of them at high confidence, which is why they do not gate; a rise in this count is the signal to read the new site. |
| `bandit:B603` subprocess without a shell | 41 | low, high | The safe form (an argument list, no shell); Bandit reports every call so that untrusted input is considered. A call with `shell=True` is B602 and gates. |
| `bandit:B404` imports `subprocess` | 22 | low, high | The import alone; the calls are B602/B603/B607. |
| `bandit:B110` `try`/`except`/`pass` | 13 | low, high | Best-effort steps in the connectors, checks, `doctor` and one example (an optional feature of an older library, a cleanup) that ignore a failure; robustness, not a security boundary. |
| `bandit:B607` executable by name | 13 | low, high | Starts `git`, `node`, `bash` and similar by name from `PATH`; the `PATH` is the user's or the runner's own. |
| `bandit:B101` `assert` | 8 | low, high | `is not None` narrowing after a check elsewhere, and a template check in an example; no access decision rests on an `assert`. |
| `bandit:B405`, `bandit:B408` imports an XML parser | 7, 1 | low, high | The import alone; the parse calls are B314/B318 and gate (baselined). |
| `bandit:B112` `try`/`except`/`continue` | 3 | low, high | As B110. |
| `bandit:B311` `random` | 1 | low, high | Shuffles rows for a metamorphic test in `openmapstack/metamorphic.py`; never a secret. |
| `zizmor:anonymous-definition` | 27 | informational, high, pedantic | A job without `name:`; presentation only. |
| `zizmor:secrets-outside-env` | 21 | medium, high, auditor | Secrets used by jobs that do not name a GitHub environment, so no environment protection rule can stand between a run and the secret. Whether the repository uses environments with protection rules is a setting this check cannot read; the maintainer decides. Auditor persona only, and moving the cloud and eval workflows into environments is a change of its own. |
| `zizmor:concurrency-limits` | 20 | low, high, pedantic | No `concurrency:` group: duplicate runs cost minutes, they gain no privilege. |
| `zizmor:undocumented-permissions` | 7 | low, high, pedantic | A `permissions:` grant without a comment saying why. |
| `zizmor:unpinned-images` | 3 | high, high, pedantic | `qgis/qgis:3.44-trixie` (`eval-visual.yml`, a container job) and `postgis/postgis:16-3.4` (`eval-warehouse.yml`, two service containers) are pulled by tag, not by `sha256` digest, so a moved tag changes what runs inside those jobs; in `eval-visual.yml` every step runs inside the image, after a checkout that keeps the job token (its `artipacked` entry). That is the same supply-chain risk as `unpinned-uses`, but #290 names actions, not images, and zizmor rates it pedantic; it stays visible here, and pinning by digest is a follow-up. |
| `zizmor:adhoc-packages` | 3 | low, high, regular | `pip install` outside a lock file in `plugin.yml` and `eval-benchmark.yml`; Python dependency pinning belongs to the dependency check (#289). |
| `zizmor:self-repository` | 3 | low, high, regular | A local action written `./...`; a style note. |

A new rule in `below_gate`, or a count that rises, is not a failure: read it in the result.

A finding fails unless an entry in `security/static/exceptions.yaml` covers it. Each entry has an
id, a path (a glob is allowed), a rule, the fingerprints of the reviewed findings, a kind
(`baseline` for the triage done when the check was added, `exception` later), a reason and an
expiry date at most 186 days ahead.

A fingerprint is a sha256 over what was reviewed: the rule, the flagged text (the `uses:`
value, the trigger name, the expression, the Python lines) and the tool's rating of it (severity
and confidence, and for zizmor the persona), and for zizmor also the YAML keys down to the
finding (the job, without list positions) and zizmor's note on it. One fingerprint covers one
finding. So a changed value under the same rule in the same file is new (an action swapped for
another, `issue_comment` for `pull_request_target`, `${{ matrix.x }}` in `run:` for
`${{ github.event.pull_request.title }}`), and so is one more copy of a reviewed value, or the
same value in another job. The rating covers an edit on another line that changes what the
flagged text does: when a matrix value is set to the pull request title, the reviewed
`${{ matrix.x }}` in `run:` reads as before, but zizmor rates it higher, and it is new. zizmor points `excessive-permissions` at a whole job or workflow; a span longer
than six lines is fingerprinted by its first line, so an edit inside the job keeps its entry.
The result and the job summary print the fingerprint of every new finding; it is a one-way hash,
not the text.

On a pull request the exceptions are read from the base commit, as the secret scan (#287) reads
its policy, so a change cannot except its own finding. The change's own copy can only narrow
them: an entry applies when both copies list its id, with the base's path and rule, and covers
the fingerprints that both list. An entry or fingerprint the change adds is listed under
"exceptions added or changed" and applies once merged; an exception for a finding that a change
introduces therefore lands first, in its own pull request. An entry or fingerprint the change
removes stops applying in the change itself, so removing an entry whose finding is still there
fails on the pull request, not after the merge. Only when the base has no exceptions file (the
change that introduced this check) is the change's own copy used, and the result says
`read_from: working tree (the base has none)`.

The problems reported are those of the change's copy, the file `main` will hold after the merge:
a malformed, too-distant or expired entry in it fails the pull request (`in this change's copy:
...`). An expired entry covers nothing and fails the check, also on the weekly run. An entry
that expires within 30 days is a warning (`warnings` and `exceptions.expiring_soon` in the
result, a workflow warning, a line in the job summary), not a failure: renew or remove it before
then. After the date has passed, two pull requests can still pass: one that fixes the findings
and removes the entry (an entry the change removes no longer fails or warns), and a renewal. A
renewal applies in its own pull request: the expiry date (and reason and kind) of an entry are
taken from the change's copy, because a new date covers no finding that was not reviewed
before; it cannot add a fingerprint or widen the path. The reviewer of that pull request is the
re-review the date asks for. The baseline's dates follow the order in which its follow-ups are
to be fixed, listed at the top of the exceptions file, so they do not all come due on one day.
The tests do not hold that spread, only the six-month window: a pull request that fixes findings
and removes their entries changes it.

An expired entry is the change's own only when the change wrote its past date: the base lists no
entry with that id, or another date (`exceptions.expired_dated_by_this_change`). Any other expired
entry expired because the date passed, also when the change edits it otherwise, for example drops
the fingerprint of a finding it fixed. For those the result reason (and so the job log and summary)
says that the expiry of that entry is not caused by the change, and that a maintainer renews or
removes it in its own pull request, or fixes the finding. A finding that only an expired entry
covered has the disposition `expired:<id>` and is counted apart from the change's new findings.
The reason says that updating the branch from `main` then passes only when nothing else fails;
otherwise it says that the other failures are the change's own.

The check reads the real date (UTC) unless `--today` is given. The unit tests always give it a
fixed one, so a commit's tests give the same result on any day and none starts failing when a
committed entry expires: a test that reaches the real date fails at once. Tests that read the
committed exceptions use their earliest expiry date, on which the file is valid, so a renewal or
a removal does not need a test change.

The check also fails as `not_run` (exit 2) when a tool is missing or of another version,
crashes, writes output that cannot be read, cannot parse a file, or has zero files to read. The
reason starts with the tool and what is wrong with it.

Before the repository, `scan` analyses the fixtures in `tests/fixtures/security/static/`: the
clean one must pass and the flagged one must fail with every path and rule in its
`expected.yaml`. The outcome is recorded in the result as `self_test`; when it does not hold
(the tools stopped detecting something, or flag the clean fixture), the verdict is `not_run`
whatever the repository scan found, so a gate that reads only the result does not take it as a
pass. `static.py self-test` runs the fixtures alone.

## Adding, fixing or excepting

- **New workflow or helper:** nothing to do if it lies under a scoped path. The test
  `tests/test_security_static.py` fails when a file in `.github/workflows/` is not analysed.
- **New finding:** fix it. If it must stay, add an entry (or a fingerprint to an entry) with a
  real reason and an expiry, in a pull request of its own that lands first; the reviewer sees it
  under "exceptions added or changed" in the job summary and the result.
- **Fixed finding:** remove its fingerprint, or the entry, in the same pull request; entries that
  match nothing are listed as `unused`, fingerprints that match nothing under
  `unused_fingerprints`.
- **Expiring entry:** fix and remove it, or move its date after a new review, in a pull request of
  its own; both work before and after the date.
- **Tool update:** change the pin and its sha256 (and those of new dependencies) in
  `security/static/requirements.txt`, rerun the scan and triage what changes. A new Bandit or zizmor
  may rate a finding, word its notes or place its spans differently, which changes fingerprints: the update's pull
  request then shows those findings as new against the base's exceptions. Refresh the
  fingerprints in it and merge it after reviewing that list.

Inline suppressions are ignored: Bandit runs with `--ignore-nosec`, zizmor with `--no-ignores` and
`--no-config`, and Bandit gets explicit files, so a `.bandit` or `zizmor.yml` in the tree has no
effect.

## Limits

- A pull request runs its own copy of the workflow, the script and the fixtures. The base
  branch's scope and exceptions are used (a pull request can add paths, not remove them, and
  cannot except its own findings), but a pull request that rewrites the workflow or the script
  can still switch the check off for itself. Only a required status check, or the external gate
  planned separately, closes that.
- zizmor runs offline, so its online audits (`impostor-commit`, `ref-version-mismatch`,
  `known-vulnerable-actions`) do not run. The check does not verify that a pinned SHA exists in
  the named repository or matches its version comment; that needs those audits with a token, or
  the external gate. The SHAs of this workflow were checked by hand with `git ls-remote`, and a
  test holds them to that list.
- A fingerprint binds what the tool reports. zizmor does not follow a step output back to the step
  that writes it, so an edit to that step leaves an expansion of the output in `run:` as it was
  reviewed (the two `cloud-canary.yml` `template-injection` entries, which expire first, F1).
- A Python fingerprint holds the flagged lines and Bandit's rating, not the function they are in.
  An accepted `urlopen` line still passes after it moves, unchanged, into a new function that
  opens any request it is given: Bandit rates it as before, so the fingerprint is the same. Only
  the reviewer of that change sees that what reaches the line changed.
- An entry is not bound to a guard that its reason rests on elsewhere in the file. The
  `claude-dangerous-triggers` entry is accepted because the job runs only when the text mentions
  @claude; that is the job's `if:`, which no fingerprint covers, so a change that removes the
  `if:` still passes. The entry's reason says that the guard is part of what was reviewed, so a
  change to it needs the same review as a new finding. Its other condition, the job's read-only
  `permissions:`, is not bound either. Removing the block is a new `excessive-permissions`
  finding, but turning a read grant into write passes.
- Bandit and zizmor are pattern and structure analysers. Neither follows data across functions
  or files the way CodeQL does.
