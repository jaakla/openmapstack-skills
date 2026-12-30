# Secret scan

`scripts/security/secrets.py` runs a pinned gitleaks
(`scripts/ci/install-gitleaks.sh`) with redaction, and writes
`security-result.json` (`openmapstack-security-result/v1`): what was scanned
with its digest, the tool and version, the verdict, and each finding as path,
rule and disposition. No value, snippet or line of text reaches the result or
the log. `tests/test_security_secrets.py` holds the behaviour below.

## Where it runs

| Workflow | What it scans | What a failure stops |
|---|---|---|
| `security-secrets.yml`, job `secrets` (pull request, push to `main`) | the change's commits (`BASE..HEAD`, merge commits against each parent), and the wheel and sdist that job `build-dist` built as `publish.yml` builds them | the merge, once the check is required |
| `security-secrets.yml`, job `selftest` | the two fixtures (`selftest`) and the tests | the merge, once required |
| `publish.yml` | the wheel and sdist in `dist/`, unpacked | the upload: the publish job refuses unless the result exists, passed, is for this commit and carries the digest of the exact files it is about to upload |
| `plugin.yml`, job `secret-scan` | every tracked file: the plugin (`source: "./"`) and the skills CLI install from the tree | the merge, once required. Nothing stands between `main` and an install: the plugin is live when `main` moves, and on a push to `main` this job reports after the fact |
| `pages.yml` | the assembled `_site/`, with the skill zips unpacked | the Pages upload and deploy |

Archives (`.zip`, `.whl`, `.qgz`, `.jar`, `.egg`, office and OpenDocument
files, `.kmz`, `.epub`, tar, `.gz`) are unpacked up to three levels; an unsafe
member path, a corrupt archive or an oversized payload stops the scan as
`not_run`. The scanned files are read, never executed.

In job `secrets` no code of the change runs: the payload is built in another
job and handed over as files, and on a pull request the scanner, its installer
and its requirements are taken from the base commit. Before each run the
scanner copies the gitleaks binary into a private directory, checks its sha256
against the pinned one and runs that copy; the result records the measured
`tool.binary_sha256`.

## What is read

`security/secrets/scanner.toml` is gitleaks' default rule set for the pinned
version, vendored by `secrets.py vendor-config`, with one change: the global
allowlist's `paths` are commented out. gitleaks' default skips lock files
(`package-lock.json`, `yarn.lock`, `poetry.lock`, `go.sum`), `node_modules/`,
`*.dist-info/`, images, fonts, PDF and office files by name; this scan reads
them. A test checks that the file is the upstream file byte for byte apart
from that change. Two rules keep upstream allowlists by path (an octokit
README for GitHub tokens; BitBake files for the generic rule).

For payloads and trees gitleaks names every file it reads; the scan checks
that every staged file with content was read, and `scanned.paths` counts those
files (empty files are listed in the description). In the commit scan, git
shows no text for binary files, so each binary file version the commits add is
taken from its blob and read as a file, archives unpacked, also when a later
commit removes it. A finding in one is reported at its path (inside an archive:
`COMMIT:PATH!/MEMBER`, with the commit shortened to 12 characters).

## Verdicts

- `passed`: no new finding, no expired exception. The result names what was
  scanned (count and digest). It may carry `warnings`: an exception that
  expires within 30 days is listed in `exceptions.expiring_soon`, in the log
  and, in GitHub Actions, as a warning annotation.
- `failed`: a new finding, an expired exception, or an invalid exceptions file.
  An expired exception is not caused by the change being scanned, and the
  reason and the log say so, with what fixes it (see "Policy and exceptions").
  An exceptions file that the change itself edits and that is invalid on the
  day of the scan (a date already past or more than six months ahead) is the
  change's own error, listed in `exceptions.invalid_in_this_change`.
- `not_run`: gitleaks is missing, of another version or not the pinned binary,
  crashed, wrote no readable report, skipped a file, scanned nothing, or the
  base commit is not in the clone. The job fails and the reason says which. It
  is never a pass.

## Copies

A finding in bytes that also exist elsewhere (a synced reference, an installed
example, the same file inside the sdist or a skill zip) is reported once, at
its repository source, and every other place is `copy-of:<source>`. A value
seen in a commit and again in the payload built from it, or in a merge and in
the commit it merges, is one finding too. The copy rule mirrors
`scripts/sync_skill_assets.py`; a test keeps them in step.

## Policy and exceptions

`security/secrets/exceptions.yaml` holds reviewed exceptions: id, path glob,
rule, the fingerprints of the reviewed lines, reason and an expiry at most six
months ahead. A fingerprint is a sha256 of the rule and the whole line,
printed by `python scripts/security/secrets.py fingerprints <file>`; it is not
the value and the scan never prints it. A new value in an excepted file, or a
changed value on an excepted line, has another fingerprint and is new. An
expired entry fails every scan, releases included, on the real date, until a
maintainer renews it (reviews it again and moves its date) or removes it, in a
pull request of its own, or fixes the excepted finding; for the 30 days before
that, every scan warns. A finding on the reviewed line of an expired entry is
reported as `expired`, not as new. The unit tests run on a fixed date, and
check each committed entry on its own expiry day, so an expiry or a renewal
never fails them. A documented placeholder that trips a rule is excepted
there, never allowlisted in the scanner config. Never except a real
credential: revoke it.

The renewal pull request's own scan still fails, because it reads the base,
where the entry has expired; a maintainer merges it on review. After that
merge the scan of `main` passes. Every other open pull request keeps failing
until it is updated from `main` (merge or rebase): a re-run reuses the event's
old base commit, so it fails again.

On a pull request both files are read from the base commit, so a change cannot
loosen the scan of itself; when it edits them, the result says
`changed_in_this_change: true`. An exception therefore lands in its own pull
request before the change that needs it (also when a gitleaks bump changes an
excepted line of `scanner.toml`). The change's own `exceptions.yaml` is still
checked on the real date: an entry it adds or edits with a date already past,
or more than six months ahead, fails the change as its own error. On a push
the same check compares the pushed commits' file with the one before them, so
an expired entry is said to be "not caused by the change" only when the change
left its date as it was. gitleaks' own switches are closed too: the
config is explicit, no `.gitleaksignore` is read, `gitleaks:allow` comments are
ignored, and a `.gitleaksignore` or a `gitleaks.toml` is itself a finding.

The limit: a `pull_request` workflow runs the pull request's own copy of the
workflow file. A change that edits `.github/workflows/security-secrets.yml`
can still disable the check for itself. The other workflows that scan
(`plugin.yml`, `pages.yml`) run the change's own scanner, and in `pages.yml`
the scan follows the site build and tests, which are code of the change; they
guard what is deployed, not the merge. Only a required check from a trusted
gate, or review of every change to `.github/workflows/`, closes that.

## The log

For each finding the log prints disposition, rule, path, the line and, for a
commit, the commit; for a new finding it adds the next step (revoke first,
then remove: [SECURITY.md](../../SECURITY.md)), and after it, for an expired
exception, the step above. Paths and reasons come from
the change, so every control character in them, line breaks included, is
printed as an escape (`\x0a`): a file name cannot start a log line or a
workflow command of its own.

## Triage

A real credential is revoked first ([SECURITY.md](../../SECURITY.md)), then
removed. It is never discussed in a public issue; record it in a private
security advisory. A false positive gets a narrow exception with a reason, in
a pull request a maintainer reviews.

## What it does not cover

gitleaks finds credentials by pattern and entropy. It misses low-entropy or
custom secrets, and secrets inside binary formats it cannot read as text
(compressed image or PDF streams). It does not read commit messages or file
names, and it does not find a value in UTF-16 text (two bytes per character).
History before the pull request is not rescanned in CI.

GitHub's own secret scanning and push protection are repository settings that
this workflow cannot read. Whether they are on, and what they cover, is for
the maintainer to confirm in the repository's security settings; this
document does not assume either.
