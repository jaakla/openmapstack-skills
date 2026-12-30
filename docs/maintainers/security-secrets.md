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
| `plugin.yml`, job `secret-scan` | every tracked file: the plugin (`source: "./"`) and the skills CLI install from the tree | the merge, once required |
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
shows no text for binary files: they are named in the description and read by
the tree and payload scans.

## Verdicts

- `passed`: no new finding, no expired exception. The result names what was
  scanned (count and digest).
- `failed`: a new finding, an expired exception, or an invalid exceptions file.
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
expired entry fails every scan until it is reviewed again. A documented
placeholder that trips a rule is excepted there, never allowlisted in the
scanner config. Never except a real credential: revoke it.

On a pull request both files are read from the base commit, so a change cannot
loosen the scan of itself; when it edits them, the result says
`changed_in_this_change: true`. An exception therefore lands in its own pull
request before the change that needs it (also when a gitleaks bump changes an
excepted line of `scanner.toml`). gitleaks' own switches are closed too: the
config is explicit, no `.gitleaksignore` is read, `gitleaks:allow` comments are
ignored, and a `.gitleaksignore` or a `gitleaks.toml` is itself a finding.

The limit: a `pull_request` workflow runs the pull request's own copy of the
workflow file. A change that edits `.github/workflows/security-secrets.yml`
can still disable the check for itself. The other workflows that scan
(`plugin.yml`, `pages.yml`) run the change's own scanner, and in `pages.yml`
the scan follows the site build and tests, which are code of the change; they
guard what is deployed, not the merge. Only a required check from a trusted
gate, or review of every change to `.github/workflows/`, closes that.

## Triage

A real credential is revoked first ([SECURITY.md](../../SECURITY.md)), then
removed. It is never discussed in a public issue; record it in a private
security advisory. A false positive gets a narrow exception with a reason, in
a pull request a maintainer reviews.

## What it does not cover

gitleaks finds credentials by pattern and entropy. It misses low-entropy or
custom secrets, and secrets inside binary formats it cannot read as text
(compressed image or PDF streams). History before the pull request is not
rescanned in CI. GitHub's own secret scanning and push protection are
repository settings the workflow cannot read; the maintainer keeps them on.
