# Security policy

## Report privately

Report a vulnerability, or a credential you found in this repository, in a
release or on the homepage, privately. If private vulnerability reporting is
turned on for the repository, its **Security** tab has a **Report a
vulnerability** button
(<https://github.com/jaakla/openmapstack-skills/security/advisories/new>); a
report made there is not public.

Never report it in a public issue, pull request, discussion or commit message.
Say where it is (path, commit, release or URL) and what kind of credential or
weakness it is. Do not paste a credential's value.

If the **Report a vulnerability** button is missing, private reporting is off:
open an issue that only asks for a private contact, with no detail of the
finding.

Only the latest release is supported.

## When a credential has leaked

1. **Revoke it at its provider, at once.** Deleting it from the repository does
   not help: clones, forks, caches and published packages keep it.
2. **Issue a replacement** and keep it only where it is used, such as a GitHub
   Actions secret or a git-ignored `.env` file; never in a tracked file.
3. **Check the provider's logs** for use between the leak and the revocation.
4. **Then remove it** from the tree in a pull request. Rewriting git history is
   optional and comes after revocation; it does not undo the exposure. A
   published package or site that contains it is withdrawn or replaced.
5. **Record it privately**, in the security advisory, not in a public issue.

## What CI checks

The workflows scan for secrets as follows.
[docs/maintainers/security-secrets.md](docs/maintainers/security-secrets.md)
describes the check, its limits and how an exception is reviewed.

- **Pull requests and pushes to `main`:** the commits of the change, and the
  wheel and sdist built from it. A failing scan stops a merge only if the
  maintainer has made the check a required status check.
- **The Python package:** `publish.yml` scans the wheel and sdist it built.
  The upload to PyPI goes ahead only if that scan passed for the same commit
  and the same files.
- **The homepage:** `pages.yml` scans the assembled site, with its skill zips
  unpacked, and deploys it only if the scan passed.
- **The plugin and the skills installed from this repository:** they are
  installed from the files on `main`, so a change is live as soon as it is
  merged. The tracked files are scanned on each pull request and each push to
  `main`, but no step stands between a merge and an install: on a pull request
  the scan stops the merge only if it is a required check, and on a push to
  `main` it reports after the fact.

The scan finds credentials by pattern. A passing scan does not prove that
nothing has leaked.
