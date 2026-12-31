# Release checklist

How to take a scheduled release from freeze to publication. Releases go out
every second Monday (2026-12-21, then 2027-01-04, and so on). One agent can
follow this page alone. It names the commands and workflows; the evidence each
step must leave is in the pull request or the release notes, not in private
notes.

The person who prepares a release does not merge its pull request or publish
it. An independent review comes before the merge, and the maintainer creates
the GitHub release.

## Version rule

The issue labels of everything merged since the last tag decide the version.
The highest of these wins:

| In the release | Version |
|---|---|
| Only `pins` (version updates), `hint` (guidance from a learning) and corrections | patch: `X.Y.Z` → `X.Y.(Z+1)` |
| At least one `capability` | minor: `X.Y.Z` → `X.(Y+1).0` |
| A breaking change to a manifest or schema (`openmapstack-project/v1`, `-delivery/v1`, `-integrations/v1`, `-findings/v1`, `-views/0.1`, `-check-api/v1`) | never in a scheduled release; it needs its own record in [decisions/](decisions/) first |

A merged pull request without a linked, labelled issue counts as a
correction. A release with only version updates still goes out.

## Calendar

| Day | What happens |
|---|---|
| Thursday before the release | Freeze: note the `main` commit. Open the release pull request (version bump and draft notes). Its CI runs the full fixture evals. |
| Friday | Acceptance: every issue in the release has its acceptance boxes ticked and its pull request merged after review. After the freeze, only fixes for issues already in the release may merge; rebase the release pull request on them. |
| Monday | The release pull request merges, the maintainer publishes it, and the post-release checks run. |

## Homepage changes

The homepage and the "Build this for my area" banner under `site/build/`
(`banner.js` and `prompts.json`; there is no prompt page, and `site/build/index.html`
only redirects old links to the homepage) do not depend
on a skill release, so they ship continuously. A merge to `main` that touches
them deploys them through `pages.yml`; they do not wait for the next scheduled
release. Every demo loads `site/build/banner.js` from the homepage, so a merge
that changes it changes every demo at once. `pages.yml` therefore runs the
banner's browser test before it deploys, and its pull request leg runs the same
test. The version line in `site/index.html` still changes only with a release
(step 2).

## Checklist

Run the local commands from the repository root in the Python 3.12 environment
of `AGENTS.md`. `X.Y.Z` is the new version, `P` the previous one and `vP` its tag.

1. **Scope.** List what is in the release, then pick the version by the rule above.
   - Commands:
     - `git log --oneline vP..origin/main` lists the commits. Each squash merge ends its subject with `(#n)`, the pull request.
     - For each `n`: `gh pr view n --json number,title,closingIssuesReferences`, then `gh issue view <issue> --json labels` for each issue it closes.
     - Do not select pull requests by merge date: on the day of `vP`, a search by date also returns the pull requests that went into `vP`.
   - Evidence: the list of pull requests and issues in the release notes.
2. **Version bump.** Set `X.Y.Z` in these places:
   - `pyproject.toml` and `openmapstack/__init__.py`;
   - `collection.json` and `.claude-plugin/plugin.json`;
   - `metadata.version` of every `skills/*/SKILL.md`;
   - `skills/*/references/installation.md`: edit the copy in `open-map-stack`, and step 3 copies it to the other skills;
   - every mention in `README.md`: the release sentence, the install pins and the release links;
   - the version line in `site/index.html`.

   Then:
   - Commands:
     - Before the bump, `git grep -nE '\bv?P\b' -- . ':!*package-lock.json' ':!evals/requirements*.txt' ':!security/*/requirements.txt' ':!docs/release-*' ':!docs/acceptance-*' ':!docs/maintainers/'` lists only the places above. Write `P` with its dots escaped (`\.`). The excluded paths keep past versions on purpose: lock files, release notes, acceptance records, and the maintainer notes and decision records. The requirements files under `evals/` and `security/` hold only third-party pins, one of which can equal our version by chance; `tests/test_release_checklist.py` checks that none of them names the project, so no bump site can hide there. This page names no version, only placeholders. After the bump the same command prints nothing.
     - A match outside the list is a missed bump site, or history. Write history elsewhere with the issue or commit ("the snippet shipped before #158"), not the release version.
     - `python -m unittest -v tests.test_release_checklist` runs that command for the current version and fails if it matches a file the list above does not name.
     - `python -m unittest -v tests.test_release` checks that the package, plugin, collection and skill versions agree.
3. **Shared skill assets.**
   - Command: `python scripts/sync_skill_assets.py`, then `python scripts/sync_skill_assets.py --check`.
   - Evidence: the check exits 0.
4. **Tool registry.**
   - Commands: `python scripts/tool_registry.py check` must pass. Then `python scripts/tool_registry.py due`, which reports overdue re-reviews.
   - Evidence: the result of both in the notes. An overdue review does not block the release; name it in the notes.
5. **Full unit suite.**
   - Commands: `python -m coverage run -m unittest discover -v` and `python -m coverage report`. These are the CI gate.
   - On a shared host, never run them next to another heavy job.
   - Evidence: the test count and result.
6. **Fixture evals on both supported DuckDB lines.**
   - Workflows on the release pull request:
     - `evals.yml` runs `fixture-evals` and `duckdb-compatibility` on DuckDB 1.5.3 and 2.0.x, plus `tylertoo-integration` and `manby-parity`;
     - `example.yml` runs `worked-example`, because the bump touches `openmapstack/`;
     - `city2graph-examples.yml` runs `city2graph-integration`, because the bump touches `SKILL.md`;
     - `plugin.yml` runs `validate-manifests` and `skills-cli-install`, which installs all skills and one skill with the pinned `skills` CLI;
     - `raster-examples.yml` runs `raster-integration`, because the bump touches `pyproject.toml`;
     - `pages.yml` runs the homepage `build`, because the bump touches `site/index.html`.
     - `security-skills.yml` runs `Scan skill bundles` (the job `scan`): it builds one bundle per skill in `collection.json` with `scripts/build-claude-skill-package.sh`, scans them with the pinned skill scanner and its fixtures, and names each bundle's digest in its `security-skills-result` artifact. The bump touches every `SKILL.md`, so every bundle is scanned. It must pass; `not_run` blocks like a failure. See [security-skills.md](security-skills.md).
     - `security-dependencies.yml` runs `Dependency advisory scan`, which must pass ([note](security-dependencies.md)). A warning about an exception that expires within 30 days does not block; name it in the notes, with the weekly issue if it is open.
   - Local check: `python evals/run.py --mode fixture`.
   - Evidence: the run links in the notes, and the bundle digest of every skill from the `security-skills.yml` result.
7. **Release notes.** Write two files:
   - `docs/release-X.Y.Z.md`, the full notes, from the [release notes template](#release-notes-template). They stay in the repository as the record of the release.
   - `docs/release-X.Y.Z-github.md`, the body of the GitHub release, from the [short release body template](#short-release-body-template). It is about 6000 characters and lists only the changes that a user of the skills or the CLI notices. It has no status paragraph, no release verification and no test, eval or maintenance detail. It ends with a link to the full notes at the tag.
   - Command: `gh pr create` for the release pull request (version bump and both files). It merges after independent review, so the reviewer reads the short body before it is published.
   - Check: `python -m unittest -v tests.test_release_checklist` checks the sections of the short body and its link to the full notes.
8. **Tag and GitHub release.** The maintainer does this, from the merge commit:

   ```
   gh release create vX.Y.Z --target <merge sha> --title "OpenMapStack X.Y.Z" --notes-file docs/release-X.Y.Z-github.md
   ```

   The release body is the short form; the full notes stay in `docs/`. Nobody else tags or publishes.
9. **`publish.yml`.** Publishing the release starts it. It refuses a tag that differs from `pyproject.toml`, then builds, checks and uploads to PyPI with attestations.
   - Secret scan: the build job scans the wheel and sdist; the publish job refuses unless that scan passed for this commit and these exact files ([security-secrets.md](security-secrets.md)). Fix the cause; never bypass the refusal. A warning that an exception expires within 30 days means: review it before then; from the day after it expires, the publish is refused.
   - Command: `gh run list --workflow publish.yml -L 1`, then `gh run watch <id>`.
   - Evidence: the run link.
   - The tag also starts `security-skills.yml`. Its result must pass and name the same bundle digests as the release pull request's run; a different digest means the tag ships a bundle that was not scanned before the merge. To check a zip built from the tag: `python scripts/security/skills.py verify --result security-result.json --bundle <skill>.zip`.
10. **`pages.yml`.** A push to `main` that touches `skills/**`, `collection.json` or `site/**` deploys the homepage. Otherwise start it with `gh workflow run pages.yml`.
    - Evidence: the run link.
11. **Post-release check.** The published package installs and reports the new version. Use the 3.12 environment's `python`; a system Python without `ensurepip` cannot make the venv.

    ```
    d="$(mktemp -d)" && python -m venv "$d"
    "$d/bin/pip" install --no-cache-dir "openmapstack==X.Y.Z"
    "$d/bin/openmapstack" --version && "$d/bin/openmapstack" api-info --json
    git fetch --tags && git show vX.Y.Z:skills/open-map-stack/SKILL.md | grep 'version:'
    ```

    - Evidence: the output, in a follow-up pull request that turns the notes' status line into "Published" and adds the run links (as #156 did for the previous release).

Gaps found while following this page are fixed on this page, in the same release.

## What does not block a release

Only the checks listed here may be red at release time. Each one links the
issue that tracks it. A red check that is not on this list blocks the release
until it is fixed, or until it is added here with its issue.

| Check | Why it does not block | Tracked in |
|---|---|---|
| `example.yml`, scheduled (worked example against live sources) | the drift is in third-party data; the PR leg of the same job gates the code | [#164](https://github.com/jaakla/openmapstack-skills/issues/164) |
| `security-dependencies.yml`, scheduled (weekly dependency advisory scan) | a new advisory in a manifest the release does not change is news about a third-party package, not a regression; the release pull request's own `Dependency advisory scan` gates the manifests it changes, and the weekly issue lists the rest for a fix or a dated exception | [#314](https://github.com/jaakla/openmapstack-skills/issues/314) |

Remove a row in the same pull request that closes its issue.

No scheduled release runs a live or paid model evaluation. Fixture evals are
the release gate. A live benchmark is a separate, agreed run (see `AGENTS.md`).

## Release notes template

Copy this into `docs/release-X.Y.Z.md`. These full notes are the record of the
release; the GitHub release uses the short body below. Drop any section that
would be empty.

```markdown
# OpenMapStack X.Y.Z release notes

Status: **Prepared for release on YYYY-MM-DD** from `main` at `<sha>`. Changes cover `vP` through that commit. The coordinated CLI, collection, plugin and skill versions are `X.Y.Z`. Version rule: <patch | minor>, because <labels>.

<One paragraph: what this release is about, for a user of the skills.>

## Skills and guidance
- **<Change.>** <What changed and why it matters to an agent using the skill.> ([#n](https://github.com/jaakla/openmapstack-skills/pull/n))

## Tool registry and version updates
- **<tool>** <old> → <new>, re-reviewed with <evidence>. ([#n](...))

## CLI and checks
- ...

## Examples, evals and maintenance
- ...

## Upgrade notes
1. **<No breaking manifest or schema changes.>** <List what a user must do, or say nothing is needed.>
2. Refresh the installed skills and the CLI together at `X.Y.Z`.

## Release verification
- `sync_skill_assets.py --check`: <result>. `tool_registry.py check`: <result>; `due`: <overdue tools or none>.
- Unit suite: <N tests, result>.
- CI on the release pull request #n: `fixture-evals` and `duckdb-compatibility` on DuckDB 1.5.3 and 2.0.x ([run](...)), `worked-example` ([run](...)), `validate-manifests` ([run](...)).
- Skill-bundle scan ([run](...)): <passed>; bundle digests, one per skill in `collection.json`: `open-map-stack` sha256:<...>, `reproducible-gis-project` sha256:<...>, `geospatial-data-discovery` sha256:<...>, `spatial-sql` sha256:<...>, `sentinel-2-analysis` sha256:<...>, `raster-analysis` sha256:<...>, `osm-data-analysis` sha256:<...>, `accessibility-analysis` sha256:<...>; the tag's run names the same.
- Publication: `publish.yml` ([run](...)), `pages.yml` ([run](...)), post-release install reports `X.Y.Z`.
- Known red checks that did not block: <rows of the table above, or none>.
- No live or paid model evaluation was run for this release. <Or: name the agreed run, its models, trial count and spend.>

Prior release: [vP notes](release-P.md).
```

## Short release body template

Copy this into `docs/release-X.Y.Z-github.md`. Keep the sections in this order
and drop any that would be empty. Write for a user of the skills: what changed
for them and what they must do. Leave out what only a maintainer needs.

```markdown
<One paragraph: what this release is about. Name the coordinated version `X.Y.Z` and say whether projects need a migration.>

## Highlights
- **<Change.>** <What a user can now do.> ([#n](https://github.com/jaakla/openmapstack-skills/pull/n))

## Corrected guidance
- **<Topic.>** <What the guidance said before, and what to do now.> ([#n](...))

## Security
- **<Change.>** <Who is affected and what to do.> ([#n](...))

## Tool registry
- **<New reviewed entries, or updates.>** ([#n](...))

## Upgrade notes
1. Refresh the installed skills and the CLI together at `X.Y.Z`.
2. <Results to recalculate, or say nothing is needed.>

Full notes with every change and the release verification: [docs/release-X.Y.Z.md](https://github.com/jaakla/openmapstack-skills/blob/vX.Y.Z/docs/release-X.Y.Z.md). Previous release: [vP](https://github.com/jaakla/openmapstack-skills/releases/tag/vP).
```
