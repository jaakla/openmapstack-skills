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
files, `.kmz`, `.epub`, tar, `.gz`, `.bz2`, `.xz`, `.lzma`, and any zip, gzip,
bzip2, xz or tar file known by its first bytes) are unpacked up to three
levels; an unsafe member path, a corrupt archive named as one, a
password-protected member (named in the reason) or an oversized payload stops
the scan as `not_run`. A file that is an archive only by its first bytes (a
harmless file that happens to start with `\x1f\x8b` or `PK`) and cannot be
unpacked is read as a file instead, and listed in `scanned.not_read`. The
scanned files are read, never executed.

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
`*.dist-info/`, images, fonts, PDF and office files by name; this scan does
not skip them by name. A test checks that the file is the upstream file byte
for byte apart from that change. Two rules keep upstream allowlists by path
(an octokit README for GitHub tokens; BitBake files for the generic rule).

gitleaks also skips a file whose first bytes it takes for a binary type (a
GeoPackage or other SQLite file, wasm, a font, a PDF, an executable, a
compressed file), and a file whose name it takes for an archive's: any name
that contains `.7z`, `.br`, `.gz`, `.rar`, `.sz`, `.tar`, `.zst`, `.zz` and
the like anywhere, so `notes.brief.md` too. It logs the second kind only at
trace level. The scan reads each of these files again as its printable
strings, as `strings(1)` gives them: runs of at least 8 ASCII characters, and
the same in UTF-16 (either byte order), one run per line, through one more
gitleaks run with the same rules. For a SQLite file it adds the text and blob
values of each row long enough to continue on another page, read through
SQLite (read-only and immutable; only tables, not views or virtual tables): a
value that continues there is split in the file by a 4-byte page number, which
the strings would not join (long metadata XML in a GeoPackage, for one). Only
stored values are read, so the reader evaluates no expression of the file's
schema: a virtual generated column is skipped, and a literal in its expression
is found anyway in the schema text, which is among the file's strings. A finding
there is reported at the file's path, and the log gives the string's number
instead of a line (`string N`); `secrets.py fingerprints` prints the same
fingerprint for it, so an exception binds it as it binds a line. A file gitleaks
reads that holds null bytes (UTF-16 text, for one) is read for its UTF-16
strings as well.

Every file read as its strings is listed in `scanned.read_as_strings`, with the
type gitleaks gave it (`archive (by its name)` for the second kind), and in
`scanned.not_read`, with why, in the reason and in the log (`not read: PATH
(TYPE): WHY`). None of them is read in full: a type that stores its text as it
is (SQLite, wasm, TTF/OTF, executables, ...; `STORED_TYPES` in the script) can
still hold compressed or encoded data (an image tile, a compressed blob or
section), and any other type may be compressed as a whole (WOFF2, PDF streams,
7z, zstd, brotli). A listed file does not fail the scan.

For payloads and trees gitleaks names every file it reads; the scan checks
that every staged file with content was read, and `scanned.paths` counts those
files (empty files are listed in the description). A skip for any other
reason makes the scan `not_run`. In the commit scan, git shows no text for
binary files, so each binary file version the commits add is taken from its
blob and read as a file, archives unpacked, also when a later commit removes
it. So is each text file version they add that holds a null byte: git calls a
file binary only for a null byte in its first 8000 bytes, and gitleaks' commit
scan does not read UTF-16 text. Such a version is read whole, its earlier
lines too. A finding in one is reported at its path (inside an archive:
`COMMIT:PATH!/MEMBER`, with the commit shortened to 12 characters). Which
files are binary is git's own answer with attributes read from the empty tree
(`GIT_ATTR_SOURCE`, and no `core.attributesFile`), for the scanner's git
commands and for the `git log -p` gitleaks runs: a `.gitattributes` line in the
change (`*.zip diff`) cannot make a zip text and so hide it. A git that ignores
`GIT_ATTR_SOURCE` (before 2.41) makes the commit scan `not_run`.
`$GIT_DIR/info/attributes` is still read; a change cannot write it.

## Verdicts

- `passed`: no new finding, no expired exception. The result names what was
  scanned (count and digest) and lists each file not read in full
  (`scanned.not_read`, see above). It may carry `warnings`: an exception that
  expires within 30 days is listed in `exceptions.expiring_soon`, in the log
  and, in GitHub Actions, as a warning annotation.
- `failed`: a new finding, an expired exception, or an invalid exceptions file.
  An expired exception is not caused by the change being scanned, and the
  reason and the log say so, with what fixes it (see "Policy and exceptions").
  An exceptions file that the change itself edits and that is invalid on the
  day of the scan (a date already past or more than six months ahead) is the
  change's own error, listed in `exceptions.invalid_in_this_change`.
- `not_run`: gitleaks is missing, of another version or not the pinned binary,
  crashed, wrote no readable report, skipped a file for any reason other than
  its empty or binary content or its archive-like name, scanned nothing, an
  archive named as one cannot be unpacked, an archive member is
  password-protected, git ignores `GIT_ATTR_SOURCE`, or the base commit is not
  in the clone. The job fails and the reason says which. It is never a pass.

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
maintainer renews it (reviews it again, moves its date and updates its reason)
or removes it, in a pull request of its own, or fixes the excepted finding;
for the 30 days before that, every scan warns. A finding on the reviewed line of an expired entry is
reported as `expired`, not as new. The unit tests run on a fixed date, and
check each committed entry on its own expiry day, so an expiry or a renewal
never fails them. A documented placeholder that trips a rule is excepted
there, never allowlisted in the scanner config. Never except a real
credential: revoke it.

The renewal pull request passes its own scan. On a pull request the base's
entries apply as the change's copy keeps them: an entry applies only when both
copies list its id, with the base's path and rule, for the fingerprints both
list, and with the change's date. So a renewal (the same entry, a later date
and a new reason) applies at once, also after the base's date has passed,
while a new entry, an added fingerprint or a wider path does not; removing or
narrowing an entry applies at once too. The static checks (#290) treat their
exceptions the same way. When the change's copy itself is invalid, the base's
entries apply as they are. After the renewal is merged the scan of `main`
passes. Every other open pull request keeps failing until it is updated from
`main` (merge or rebase): a re-run reuses the event's old base commit, so it
fails again.

On a pull request both files are read from the base commit, so a change cannot
loosen the scan of itself (beyond renewing an entry, as above); when it edits
them, the result says `changed_in_this_change: true`. A new exception
therefore lands in its own pull request before the change that needs it (also
when a gitleaks bump changes an excepted line of `scanner.toml`). The change's own `exceptions.yaml` is still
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
custom secrets, and secrets inside compressed or encoded data: image streams
(PNG, JPEG, also GeoPackage tiles), PDF streams, WOFF and WOFF2 fonts,
compressed files that are not unpacked (7z, rar, zstd, brotli, lz4), blobs
compressed inside a SQLite file or another binary, encrypted content. Every
file gitleaks skips is listed in `scanned.not_read`; a file it reads as text
(an image, a file compressed in a format with no name or signature it knows,
such as lz4 under another name) is read as it is and is not listed. In a file
read as strings, a string shorter than 8 characters, or split by bytes that
are not printable ASCII, is not read. SQLite joins the values of rows that
still exist; a deleted row that remains in a free page is read only as
strings. UTF-16 is read only for characters in the ASCII range. It does not
read commit messages or file names. History before the pull request is not
rescanned in CI.

GitHub's own secret scanning and push protection are repository settings that
this workflow cannot read. Whether they are on, and what they cover, is for
the maintainer to confirm in the repository's security settings; this
document does not assume either.
