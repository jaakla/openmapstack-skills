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

Everything below the gate is counted in the result under `below_gate`, by rule.

A finding fails unless an entry in `security/static/exceptions.yaml` covers it. Each entry has an
id, a path (a glob is allowed), a rule, a count (how many such findings it covers), a kind
(`baseline` for the triage done when the check was added, `exception` later), a reason and an
expiry date at most 186 days ahead. An expired entry fails the check, also on the weekly run.

The check also fails as `not_run` (exit 2) when a tool is missing or of another version,
crashes, writes output that cannot be read, cannot parse a file, or has zero files to read.

Before the repository, `scan` analyses the fixtures in `tests/fixtures/security/static/`: the
clean one must pass and the flagged one must fail with every path and rule in its
`expected.yaml`. The outcome is recorded in the result as `self_test`; when it does not hold
(the tools stopped detecting something, or flag the clean fixture), the verdict is `not_run`
whatever the repository scan found, so a gate that reads only the result does not take it as a
pass. `static.py self-test` runs the fixtures alone.

## Adding, fixing or excepting

- **New workflow or helper:** nothing to do if it lies under a scoped path. The test
  `tests/test_security_static.py` fails when a file in `.github/workflows/` is not analysed.
- **New finding:** fix it. If it must stay, add an entry with a real reason and an expiry; the
  reviewer sees it under "exceptions added or changed" in the job summary and the result.
- **Fixed finding:** lower the entry's count or remove it; entries that match nothing are listed
  as `unused`.
- **Tool update:** change the pin and its sha256 (and those of new dependencies) in
  `security/static/requirements.txt`, rerun the scan and triage what changes.

Inline suppressions are ignored: Bandit runs with `--ignore-nosec`, zizmor with `--no-ignores` and
`--no-config`, and Bandit gets explicit files, so a `.bandit` or `zizmor.yml` in the tree has no
effect.

## Limits

- A pull request runs its own copy of the workflow, the script, the fixtures and the exceptions.
  The base branch's scope is kept (a pull request can add paths, not remove them) and exceptions
  changed in the pull request are reported, but a pull request that rewrites the workflow or the
  script can still switch the check off for itself. Only a required status check, or the external
  gate planned separately, closes that.
- zizmor runs offline, so its online audits (`impostor-commit`, `ref-version-mismatch`,
  `known-vulnerable-actions`) do not run. The check does not verify that a pinned SHA exists in
  the named repository or matches its version comment; that needs those audits with a token, or
  the external gate. The SHAs of this workflow were checked by hand with `git ls-remote`, and a
  test holds them to that list.
- Bandit and zizmor are pattern and structure analysers. Neither follows data across functions
  or files the way CodeQL does.
