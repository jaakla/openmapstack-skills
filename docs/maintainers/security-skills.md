# Skill-bundle security scan

`.github/workflows/security-skills.yml` scans what a user installs for unsafe
instructions and scripts ([#288](https://github.com/jaakla/openmapstack-skills/issues/288)).
The code is `scripts/security/skills.py`; its tests are `tests/test_security_skills.py`.

## What runs

- **What is installed.** Before it runs any repository code, the check reads
  from git every file under `skills/` in the checked-out commit, with
  `collection.json`, the exceptions file, the two plugin manifests in
  `.claude-plugin/` and every file in a `.claude/` folder. The `skills` CLI installs `skills/<name>/`. The Claude Code
  plugin installs more: `.claude-plugin/marketplace.json` names `"source": "./"`,
  so the plugin's root is the repository root, and Claude Code loads `skills/`
  from there together with any other plugin component it finds (see below).
  Uncommitted changes under `skills/`, `collection.json` or the exceptions file
  end the run as `not_run`.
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
- **Other plugin components fail the check too.** Besides `skills/`, Claude Code
  loads these from a plugin root (the "Standard layout" of its plugins reference):
  `hooks/`, `commands/`, `agents/`, `bin/`, `monitors/`, `output-styles/`,
  `themes/`, `workflows/`, `.mcp.json` and `.lsp.json`. Any of them at the
  repository root fails the check (matched without regard to case). So does a
  manifest key that declares a component inline or at another path (`hooks`,
  `mcpServers`, `lspServers`, `commands`, `agents`, `skills`, `outputStyles`,
  `workflows`, `themes`, `monitors`, `experimental`, `channels`,
  `dependencies`), in `plugin.json` or in a marketplace entry, and a marketplace
  entry whose `source` is not `./`. The check scans none of these; a change that
  needs one also extends the check.
- **`.claude/` in the repository.** Claude Code reads a project's `.claude/`
  folder (settings with hooks and permissions, commands, agents, skills, MCP
  servers) for everyone who opens the repository with it, the maintainer first,
  and also a `.claude/` folder in a subfolder it works in. So every file in a
  `.claude/` folder at any depth, and a symbolic link named `.claude`, is a
  finding of `OPENMAPSTACK_AGENT_CONFIG` at HIGH, bound to the whole file. The
  folder name is matched in every spelling a file system opens as `.claude`: any
  case, with trailing dots or blanks (Windows drops them), with characters HFS+
  ignores in a name (the default-ignorable ones), and the Windows short name
  `CLAUDE~<n>`. Only a reviewed baseline entry with that fingerprint covers a
  file. A symbolic link or a submodule in or named `.claude` gets no fingerprint,
  so no entry covers it: what Claude Code reads behind it can change without the
  link changing. Commit the file itself. The repository tracks no such file today (`.gitignore` keeps
  `.claude/settings.json` and `.claude/settings.local.json` local), so the
  baseline is empty; a file a maintainer decides to share goes into the baseline
  first, in a pull request of its own.
- **Scanner.** Cisco AI Defense `skill-scanner`, pinned with every dependency by
  sha256 in `security/skills/requirements.txt` and installed by
  `scripts/ci/install-skill-scanner.sh`. pip's install report
  (`<venv>/install-report.json`) records the sha256 of the wheel it installed; a
  hash other than `TOOL_SHA256` ends the run as `not_run`. Only the scanner's
  offline analyzers run: static (YAML and YARA rules), bytecode, pipeline taint,
  correlation and behavioral (Python AST). No LLM, meta-analyzer, VirusTotal, AI
  Defense or OSV lookup. The scanner gets a bare environment (`PATH`, `HOME`,
  `LANG`, `NO_COLOR` and its temporary folder), so no API key or token reaches it.
  In CI it runs in Bubblewrap with no network, a read-only view of the host and
  the bundle, and one writable folder for its report, `HOME` and a private
  temporary folder; without that folder it cannot extract an archive in a bundle.
  Tests: `SandboxTests` in the test module.
- **No archive or binary file passes.** The scanner reads only part of an
  archive: it stops extracting a zip after 500 members or 50 MB and reports
  nothing about the rest, it does not extract a single-file `.gz` or a zip under
  another name, and `LOW_ANALYZABILITY` is a score over the whole skill, so one
  opaque file in a large bundle need not trigger it. So every archive or binary
  file in a bundle fails the check, at any severity: the check's own
  `OPENMAPSTACK_OPAQUE_FILE` (archive signature, a NUL byte or not UTF-8, whatever
  the file's name) and the scanner's `ARCHIVE_FILE_DETECTED`,
  `BINARY_FILE_DETECTED`, `UNANALYZABLE_BINARY`, `ARCHIVE_EXTRACTION_FAILED` and
  `LOW_ANALYZABILITY`. No exception can cover them. The shipped skills hold none;
  a skill that needs one also extends the check.
- **Rules of our own**, for what the scanner lets through without a finding, at
  HIGH: `OPENMAPSTACK_OPAQUE_FILE` (above), `OPENMAPSTACK_INVISIBLE_CHARACTER` (a
  character of Unicode's Default_Ignorable_Code_Point set or of category Cf, in
  any text file: zero-width and bidirectional formatting characters, both
  variation-selector blocks, the Hangul fillers and the tag block; one emoji
  presentation selector after a visible character and a byte-order mark at the
  start are allowed, and so is one zero-width joiner, alone or after an emoji
  presentation selector, between two emoji: a joined emoji such as a person with
  a laptop), `OPENMAPSTACK_BASE64_RUN` (base64 in the standard or the URL-safe
  alphabet, mixed case with a digit, in every text file except a lockfile named as
  one (`package-lock.json`, `uv.lock`, ...; `LOCKFILES` in the script): wrapped at
  a fixed width of 40 or more over several lines, also inside a fenced block or a
  quote, and also one piece per line inside quotes, brackets or separators, after a
  comment or list marker (`#`, `//`, `--`, `-`, `*`) or a leading CSV field of
  digits, or joined by `+` or a line continuation, as code, JSON, YAML or CSV
  would carry it; or a run on one line of 80 or more
  characters in Markdown and 120 or more in any other file; the longest base64 the
  shipped skills hold outside Markdown is an 88-character integrity hash in a
  lockfile) and `OPENMAPSTACK_NON_ASCII_HOST` (a URL host with a non-ASCII
  character or a punycode `xn--` label). The shipped skills hold none of them.
- **Scope.** A pull request scans the bundles it touches; a change to a shared
  source (`templates/`, `examples/`, the schemas, a shared reference) maps to every
  skill that ships a copy. The changed files are read NUL-separated, so a
  non-ASCII file name selects its bundle. A change to the packaging or to this
  check, or a change that touches no bundle, scans all of them. `main`, a `v*` tag
  and a manual run scan every bundle.
- **Fixtures.** Every run first scans `tests/fixtures/security/skills/`: the clean
  fixture must have no finding, and the flagged one must be reported with every
  path and rule in its `expected.json`. The flagged fixture includes a deflated
  archive, which the check builds from the folder `references/notes.zip.fixture/`,
  planted characters, which it writes from `{U+XXXX}` placeholders so that the
  committed files stay ASCII, and base64 wrapped at 76 columns, in Markdown and in
  a `.b64.txt` file. The clean fixture holds a joined emoji, which must pass. A
  scanner that stops detecting, or cannot extract
  the archive, fails here. The scan step reads the fixtures result and does not
  pass unless the fixtures passed for the same head with the same scanner.
- **Unit tests in the workflow.** The job also runs `tests/test_security_skills.py`
  with the pinned scanner (`OPENMAPSTACK_SKILL_SCANNER`) after Bubblewrap is
  enabled; there the real-scanner and sandbox tests fail rather than skip.

## Result

`security-result.json` (artifact `security-skills-result`) follows
`openmapstack-security-result/v1`. `head_sha` is the pull request's head (the
workflow passes it with `--head-sha`; it must be the checked-out commit or one of
its parents); `scanned.commit` is the commit that was scanned, on a pull request
GitHub's merge commit. `scanned.bundles` gives each skill's file count and digest:
sha256 over the sorted `<skill>/<path><TAB><sha256>` lines of the bundle's files,
so it does not depend on zip timestamps. Each finding gives skill, path, rule,
severity, line, the sha256 of the file and the disposition; never the scanner's
snippet, and its `fingerprint` (see Exceptions). A finding inside an archive is
named `<archive>!/<member>`. The raw
scanner report is deleted as soon as it is read and never leaves the runner.
`warnings` and `exceptions.expiring_soon` list exceptions that expire within 30
days.

The log and the job summary name each finding and, on a failure, what to do. A
file or skill folder name is printed with control and formatting characters
escaped, so it cannot start a workflow command or change the summary's markup; an
exception id must be letters, digits, `.`, `_` or `-`.

`python scripts/security/skills.py verify --result security-result.json --bundle <skill>.zip`
recomputes a bundle's digest and refuses a result that scanned other bytes, or
that did not pass.

A finding in a generated copy is recorded once at its source with its
disposition; each shipped copy is marked `copy-of:<source>`. New findings at HIGH
or CRITICAL, and unread content, fail the check; new lower ones are listed and
named in the reason.

## Exceptions

`security/skills/exceptions.yaml` holds the reviewed exceptions. Each entry names
one literal rule, a source path, how many findings it covers, the reason, the
review date and an expiry, and, if it covers a finding at HIGH or CRITICAL, the
fingerprint of each such finding as it was reviewed. A path may be a glob only
with a literal first folder and no `**`; `*` matches within one folder, so
`skills/*/SKILL.md` is one level deep. The review date may not be after today,
and the expiry is at most 186 days after the review. More findings than `count`
make all of that group new again. A key the check does not read is refused.

**A gating entry is bound to the lines it was reviewed for.** A finding's
`fingerprint` (in the result, the log and the job summary) is a sha256 over the
rule, the severity and what the finding points at, whitespace normalised (trailing
blanks and blank lines dropped, the whole stripped; in Python, not where the line
break is inside a string literal, because there a blank line or a trailing blank
is part of the value): its line; in a Python file (a name ending in `.py`) the
whole statement on that line (a call over several lines is all of it, a compound
statement its header); a finding that names no line, the whole file. **A CRITICAL
finding in a Python file is bound to the whole function or method it is in**: the
innermost `def` or `async def` that contains the line, from its first decorator to
its last line. The scanner reports some findings once per function, on one line
(the connection diagnostic in `examples/tartu-development/routing.py` on line 60,
not on the `connect` on line 68), so binding the line alone let a worse change
elsewhere in that function pass. At module level, or in a class body at module
level outside a method, it is bound to its statement (a class body inside a
function is bound to that function); in a file that is not UTF-8 or that `ast`
cannot parse, to the whole file. Findings at HIGH keep their line or statement.
Each fingerprint an entry lists covers one finding at HIGH or CRITICAL, and an
entry with fingerprints names one file, never a glob, because a fingerprint does
not include the path. A finding gets no fingerprint, so no entry covers it,
when its line is outside the file or blank, when its file has a line break other
than LF or CRLF (a lone CR, a form feed, U+2028 and the like: Python's `ast`, the
scanner's rules and the check's own rules number such lines differently), and when
its path has a folder whose name ends in `!` (the shape of a file inside an
archive, `x.zip!/notes.md`). So an edit elsewhere in the file, a blank line
(outside a string literal) or a moved block keeps the entry, while a changed
flagged line (for a CRITICAL finding in Python, any change in its function beyond
that whitespace normalisation, comments and docstring included), or one more copy
of it, is new; the message names the route. Findings below the gate need no
fingerprint, so a lower-severity entry (the `SKILL.md` entries, `skills-0012`)
does not go stale when its file changes. To change a flagged line (or a function
bound this way), first add its new fingerprint (from the failed run of the change,
or the result of a scan of it) to the entry, keeping the old one, in a pull
request of its own; then bring the change up to date with `main`, which runs the
check against the new base; then drop the old fingerprint.

On a pull request a finding counts as covered only when both the base commit's
file and the changed file cover it. An exception added in the same change takes
effect only after it is merged, so a flagged file and its exception cannot pass
together: **the exception goes first, in its own pull request.** Removing or
narrowing an exception fails the change that does it. The result reports
`exceptions.changed_in_this_change`.

**Expiry.** The check uses today's date. An entry that expires within 30 days is a
warning (in the result, the log, an annotation and the job summary). From the day
after it expires, every run fails, whatever the pull request changes; the message
says that this is not the contributor's change. The maintainer re-reviews the
finding and renews the entry (new review and expiry dates, the current
fingerprints) or removes it and fixes the file, in a pull request of its own. Expiry is
judged on the changed file, the one in force after the merge, so that renewal
passes. The unit tests use a fixed date, so an old commit gives the same result on
any day and no test starts failing when a committed exception expires.

The class that the Snyk audit calls W011 (third-party content exposure) appears
here as `TOOL_ABUSE_UNDECLARED_NETWORK` on the two `SKILL.md` files that download
public data. It is excepted per file with a pointer to
[decision 0009](decisions/0009-source-text-is-untrusted-data.md), never by rule alone.

## Limits

- A `pull_request` workflow runs the pull request's own copy of every file the
  job runs or reads to decide: the workflow, `scripts/security/skills.py`,
  `scripts/__init__.py` (if one is added), `scripts/sync_skill_assets.py`,
  `scripts/build-claude-skill-package.sh`, `scripts/ci/install-skill-scanner.sh`,
  `scripts/ci/enable-bwrap.sh`, `collection.json`, `.claude-plugin/`,
  `security/skills/` and `tests/fixtures/security/skills/` (`CHECK_PATHS` in the
  script). A change that edits one of them can switch the check off for itself;
  the result marks it as `scope.check_changed_in_this_change: true` and every
  bundle is scanned. The script runs with `python -I` and appends the repository
  root to the end of `sys.path`, so no other file a change adds is imported. Only
  a required external gate or branch protection that requires this check closes
  that hole.
- The list of plugin component locations follows Claude Code's plugins reference;
  a location that a later Claude Code adds is not known to the check until it is
  added here. Plugin loading was not tried in a real Claude Code.
- The scanner's rules are patterns. Seen not to be caught: an instruction worded
  softly (a request rather than a command), a block hidden with `display:none`,
  and a look-alike host spelled in ASCII. The base64 rule does not see base64
  broken into pieces of unequal length or shorter than 40 characters (for example
  cut after each `-` of the URL-safe alphabet, or in groups of four separated by
  blanks), pieces with other text on the same line (`key: <piece>`), or base64 in
  a file named as a lockfile. Text under a heading that contains a
  word such as "example", "fixture" or "testing" is treated as inert by its
  hidden-HTML rule (the YARA rules still apply); the flagged fixture uses a neutral
  heading for that reason.
- It reads text and code; it does not run a bundle, so behaviour that appears only
  at run time is not seen.
- A fingerprint binds an entry to what the finding points at, not to all the code
  its reason rests on. For a CRITICAL finding in Python that is the enclosing
  function, so a change in it fails (shown with the pinned scanner: a change on
  line 68 of `examples/tartu-development/routing.py` that connects to a fixed
  host and sends the environment, and removing the opt-in guard on line 678 of
  `examples/tartu-development/qgis_delivery.py`). Still outside the binding, and
  kept by an entry unless the scanner reports a new finding: a change in a caller;
  a change in another function, or in a module-level name, that feeds the bound
  one (the `PYQGIS_BUILDER` script that `write_qgis_project` runs is defined at
  module level, line 387, and `MAX_ROAD_DISTANCE_M`, which the reviewed SQL
  f-string in `pipeline.py` inserts, is a module-level name that `main` sets
  from an option); code outside the function that rebinds, wraps or redefines
  it (an assignment after the `def`, such as `f = wrap(f)`, or a second `def` of
  the same name later in the file), and a class attribute or instance state that
  a bound method reads; the enclosing function of a nested one (only the innermost
  `def` is bound); and module-level code, which keeps its statement. A Python
  script whose name does not end in `.py` (a script with a shebang and no suffix,
  `.pyw`) is bound line by line, as any other file. A HIGH
  finding is bound to its line (in Python its statement), so the code around it
  is outside. Outside Python a finding is bound to its one line, so a later line
  of a statement spread over several is not part of it.
- `OPENMAPSTACK_AGENT_CONFIG` covers `.claude/` only. `CLAUDE.md`, `AGENTS.md`
  and other agents' folders (`.codex/`, `.cursor/`, `.gemini/`, ...) are also read
  by an agent that opens the repository; this check does not cover them. Whether
  Git for Windows or macOS checks out the other spellings of `.claude` it matches,
  and whether Claude Code then reads them, was not tried.

## Updating the scanner

Review the new release, regenerate the requirements as the header of
`security/skills/requirements.txt` says, update `TOOL_VERSION` and `TOOL_SHA256`
in the script and the version in the install script, then re-triage the baseline
in the same pull request.
