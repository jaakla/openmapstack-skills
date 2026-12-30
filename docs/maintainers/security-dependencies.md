# Dependency advisory check

`.github/workflows/security-dependencies.yml` runs `scripts/security/dependencies.py`
(issue [#289](https://github.com/jaakla/openmapstack-skills/issues/289)). The script's
docstring and `tests/test_security_dependencies.py` own the behaviour; this note gives the
reasons and the traps.

## What it reads

- `security/dependencies/inventory.yaml` lists every dependency manifest. A tracked file with a
  manifest name and no row fails the unit suite. So does a row for a file that is not tracked,
  or a `pins` value that differs from what the scan computes. Requirements files are recognised
  by path: any `*requirements*.txt|.in`, `*constraints*.txt`, and any `.txt` or `.in` file in a
  `requirements/` folder. Case is ignored in these patterns and in the other manifest names
  (`Requirements.txt` is a manifest): pip reads such a file as readily, and a case-insensitive
  file system opens it under any spelling. A file that another one includes with `-r` or `-c` needs a row
  whatever its name. Includes are read as pip reads them (`-rextra.txt`, `--requirement=x`,
  `--constr x`, a `-r` after another option on the line); an include that is a URL or lies
  outside the repository fails, because it cannot be scanned.
- Only paths under `evals/`, `scripts/`, `tests/` and `.github/` can be `eval-only`; the
  package, skills, examples and templates are `shipped`.
- A project's `runtime.environment` is a manifest too: `openmapstack run` installs what it pins.
  The scan translates it with `openmapstack.environment.python_requirements`, the function `run`
  uses. Templates with `TODO` versions have nothing to install (`pins: placeholder`).
- osv-scanner reads the files without installing them, and transitive resolution is off. A
  requirements file is scanned without its `-r` lines; each included file has its own row, so a
  package is reported once, at the file that pins it. Without this, osv-scanner lists a base
  requirement under every file that includes it, and which file it picks depends on the order.
- osv-scanner reads an `osv-scanner.toml` next to a manifest, and that file can ignore
  advisories. The scan copies each manifest out of the tree and passes an empty `--config`, so a
  pull request cannot plant such a file. The flagged fixture writes such a file beside every
  file the scanner reads, so the self-test fails if `--config` is ever dropped.
- For a range, osv-scanner checks the lower bound of a single-bound range (`>=1.5.3` is read as
  1.5.3). A range with two bounds is not checked. Only exact pins and lockfiles say what users
  get.
- osv-scanner lists every package it read, with or without a version. The scan checks that each
  file it gave the scanner is in the output with every package the file declares (for an npm
  lockfile, every installed package; an aliased install counts under its real name). A file
  missing, or listed without its packages, ends `not_run`: a scanner that reads nothing is not a
  clean result. So does a manifest that cannot be read (not UTF-8, a lockfile that is not JSON,
  not a regular file).

## Gate and exceptions

- A new finding fails the scan when all of these hold: the manifest is shipped, the severity is
  high, critical or unknown, and a fixed version is published. Unknown counts as high: an
  advisory without a score is not known to be harmless, and a reviewer can add an exception.
  Eval-only tooling and findings without a fix are reported, not gated.
- On a pull request, only findings in the manifests the change touches are gated: the changed
  files, their sources or copies, and the lockfile of an npm manifest or the other way round.
  Advisories published since the last change in another manifest go to the weekly issue and do
  not block unrelated work.
- `security/dependencies/exceptions.yaml` accepts named advisory ids for one package in one
  source manifest, with a reason and an expiry date at most six months ahead. On a pull request
  the file is read from the base commit, so land an exception in its own pull request before the
  change that needs it. `baseline: true` marks the triage of 2026-12-30.
- Dates (the same rule for the four security checks): the scan reads the exceptions against
  today's date, and an expired entry fails it. The unit tests pass a fixed date, so an old commit
  gives the same unit-test result on any day; they check the committed file's form, not its
  dates. An entry that expires within 30 days is a warning in the result (`warnings`), in the job
  summary, as a workflow annotation, and in the weekly issue, so the renewal can land before the
  date.
- An entry that expired on the base commit fails every pull request that keeps it, including
  unrelated ones. The failure says that it is not caused by the change under test, and that a
  maintainer renews the entry in its own pull request (a new date and a reason that is still
  true) or fixes the pin and removes the entry; the contributor re-runs the check after that
  merges. The pull request that renews or removes the entry is not failed for the expiry: its
  renewed entry is proposed, not applied, so the findings are new, and gated only if that pull
  request also touches the manifest. An entry that the change itself adds or edits already
  expired fails with a message that says so.
- A gated finding names its package, advisory and the lowest published fixed version above the
  pinned one (`fixed in`), in the failure and in the table.
- On a pull request the base exceptions are checked against the base inventory: removing a
  manifest with its row and its exception passes, and the old entry is listed as unused.
- A `not_dependencies` entry applies only from the base commit, like an exception. The result
  lists what a change does to the inventory (`inventory.changed_in_this_change`, rows added,
  removed or changed, new eval-only rows, new `not_dependencies` entries) for the reviewer and
  for a later external gate.

## The result artifact

The job (`Dependency advisory scan`) uploads `security-dependencies-result` on every run. The scan
writes `security-result.json` outside the checkout, under the runner's temp folder. When the
scanner install or the fixture self-test fails, the scan step is skipped and the next step
(`ensure-result`, standard library only) writes a `not_run` result that names the failed step; a
missing file fails the upload. `head_sha` is the commit the result is about: on a pull request
the pull request's head commit (`github.event.pull_request.head.sha`), not the merge commit that
`actions/checkout` checks out, which is recorded as `checkout_sha`. The command exits 0 for
`passed`, 1 for `failed` and 2 for `not_run`.

## Weekly run

The schedule (Monday) scans everything. The `track-weekly-scan` job then opens or rewrites one
issue (marker `scheduled-run: dependency-advisories`, helpers from
`scripts/ci/scheduled_run_issue.py`). It also opens the issue for a new eval-only finding, an
expired exception, or a run that left no result. The first clean run closes it. Only that job has
`issues: write`. It installs nothing. A manual `workflow_dispatch` run writes the issue only
when its `track_issue` input is ticked (default off).

## Limits

- A pull request runs its own copy of the workflow and of this script, so it can switch the
  check off for itself. Only a required check outside the repository, or branch protection that
  requires this job from `main`, makes the gate binding. The bot cannot read branch protection;
  the maintainer decides whether to require `Dependency advisory scan`.
- Dependabot alerts: on 2026-12-30 the API answered the bot's token with 403 "Dependabot alerts
  are disabled for this repository". The bot cannot read the repository's security settings, so
  this is an observation, not the setting. The maintainer checks Settings > Code security and
  decides whether to turn them on. If they are on, they cover the pip and npm manifests whose file
  names GitHub's dependency graph recognises (check GitHub's list of supported ecosystems). They
  do not see the `runtime.environment` route or the shipped/eval-only split, and they do not
  report a copy once; this check stays the gate.
- Inline installs in workflows and Dockerfiles (`pip install "x==y"`, `npm install -g`) are
  CI-only and are not in the inventory.
- `-e`/`--editable` lines and direct URL or path requirements carry no version and are not
  checked against advisories. A manifest with a name none of the patterns know is not found.

## Updating the scanner

Change the version and sha256 in `scripts/ci/install-osv-scanner.sh` and in `TOOL_VERSION` and
`TOOL_SHA256` of the script. A unit test checks that the two agree. Take the sha256 from the
release's `osv-scanner_SHA256SUMS` and check it against the downloaded binary.
