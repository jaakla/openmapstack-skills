# Skill-bundle security scan

`.github/workflows/security-skills.yml` scans what a user installs for unsafe
instructions and scripts ([#288](https://github.com/jaakla/openmapstack-skills/issues/288)).
The code is `scripts/security/skills.py`; its tests are `tests/test_security_skills.py`.

## What runs

- **What is installed.** Before it runs any repository code, the check reads
  from git every file under `skills/` in the checked-out commit, with
  `collection.json` and the exceptions file. That snapshot is what the `skills`
  CLI and the Claude Code plugin install. Uncommitted changes there end the run as
  `not_run`.
- **Bundles.** `scripts/build-claude-skill-package.sh` builds each skill of
  `collection.json` as the uploadable zip. The check extracts it and fails if it
  differs from the snapshot of `skills/<name>/` (`plugin.yml` proves that the CLI
  copies that folder byte for byte). A file the packager skips (`__pycache__`,
  `*.pyc`, `.DS_Store`, `.env*`), or one the packager removes, fails the check,
  because it would ship unscanned. The packager runs with `PYTHONSAFEPATH=1`, so
  a module a change adds beside it cannot shadow the standard library.
- **Everything else an installer may pick up fails the check:** a skill folder
  that `collection.json` does not list (it is also scanned, from the snapshot, so
  its findings are reported), a folder under `skills/` without `SKILL.md`, a file
  directly in `skills/`, a symbolic link or submodule under `skills/` (the check
  does not follow it), and a `SKILL.md` anywhere outside `skills/`. A run that
  scans no bundle is `not_run`.
- **Scanner.** Cisco AI Defense `skill-scanner`, pinned with every dependency by
  sha256 in `security/skills/requirements.txt` and installed by
  `scripts/ci/install-skill-scanner.sh`. Only its offline analyzers run: static
  (YAML and YARA rules), bytecode, pipeline taint, correlation and behavioral
  (Python AST). No LLM, meta-analyzer, VirusTotal, AI Defense or OSV lookup; the
  environment carries no API key, and in CI the scanner runs in Bubblewrap with
  no network and a read-only view of the bundle.
- **Scope.** A pull request scans the bundles it touches; a change to a shared
  source (`templates/`, `examples/`, the schemas, a shared reference) maps to every
  skill that ships a copy. A change to the packaging or to this check, or a change
  that touches no bundle, scans all of them. `main`, a `v*` tag and a manual run
  scan every bundle.
- **Fixtures.** Every run first scans `tests/fixtures/security/skills/`: the clean
  fixture must have no finding, and the flagged one must be reported with every
  path and rule in its `expected.json`. A scanner that stops detecting fails here.

## Result

`security-result.json` (artifact `security-skills-result`) follows
`openmapstack-security-result/v1`. `scanned.bundles` gives each skill's file count
and digest: sha256 over the sorted `<skill>/<path><TAB><sha256>` lines of the
bundle's files, so it does not depend on zip timestamps. Each finding gives skill,
path, rule, severity, line and disposition; never the scanner's snippet. The raw
scanner report never leaves the runner.

`python scripts/security/skills.py verify --result security-result.json --bundle <skill>.zip`
recomputes a bundle's digest and refuses a result that scanned other bytes, or
that did not pass.

A finding in a generated copy is recorded once at its source with its
disposition; each shipped copy is marked `copy-of:<source>`. Only new findings at
HIGH or CRITICAL fail the check; new lower ones are listed and named in the reason.

## Exceptions

`security/skills/exceptions.yaml` holds the reviewed exceptions. Each entry names
one literal rule, a source path (a glob only with a literal first folder, never
`**`), how many findings it covers, the reason and an expiry at most 186 days
after its review. An expired entry fails the check. More findings than `count`
make all of that group new again.

On a pull request a finding counts as covered only when both the base commit's
file and the changed file cover it. An exception added in the same change takes
effect only after it is merged, so a flagged file and its exception cannot pass
together; merge a reviewed exception on its own first. Removing or narrowing an
exception fails the change that does it. Expiry is judged on the changed file, the
one in force after the merge, so a reviewed renewal of an expired entry can pass.
The result reports `exceptions.changed_in_this_change`.

The class that the Snyk audit calls W011 (third-party content exposure) appears
here as `TOOL_ABUSE_UNDECLARED_NETWORK` on the two `SKILL.md` files that download
public data. It is excepted per file with a pointer to
[decision 0009](decisions/0009-source-text-is-untrusted-data.md), never by rule alone.

## Limits

- A `pull_request` workflow runs the pull request's own copy of every file the
  job runs or reads to decide: the workflow, `scripts/security/skills.py`,
  `scripts/__init__.py` (if one is added), `scripts/sync_skill_assets.py`,
  `scripts/build-claude-skill-package.sh`, `scripts/ci/install-skill-scanner.sh`,
  `scripts/ci/enable-bwrap.sh`, `collection.json`, `security/skills/` and
  `tests/fixtures/security/skills/` (`CHECK_PATHS` in the script). A change that
  edits one of them can switch the check off for itself; the result marks it as
  `scope.check_changed_in_this_change: true` and every bundle is scanned. The
  script runs with `python -I` and appends the repository root to the end of
  `sys.path`, so no other file a change adds is imported. Only a required external
  gate or branch protection closes that hole.
- The exceptions expiry is gated by this workflow, not by the unit suite: the
  unit test of the committed file uses a fixed date, so an expiry does not break
  unrelated pull requests. Step 6 of [release.md](release.md) runs the workflow.
- The scanner's rules are patterns. Text under a heading that contains a word such
  as "example", "fixture" or "testing" is treated as inert by its hidden-HTML rule
  (the YARA rules still apply); the flagged fixture uses a neutral heading for that
  reason.
- It reads text and code; it does not run a bundle, so behaviour that appears only
  at run time is not seen.

## Updating the scanner

Review the new release, regenerate the requirements as the header of
`security/skills/requirements.txt` says, update `TOOL_VERSION` and `TOOL_SHA256`
in the script and the version in the install script, then re-triage the baseline
in the same pull request.
