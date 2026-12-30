# Security policy

## Report privately

Report a vulnerability, or a credential you found in this repository, in a
release or on the homepage, privately: on the repository's **Security** tab,
choose **Report a vulnerability**
(<https://github.com/jaakla/openmapstack-skills/security/advisories/new>).
Only the maintainers see the report.

Never report it in a public issue, pull request, discussion or commit message.
Say where it is (path, commit, release or URL) and what kind of credential or
weakness it is. Do not paste a credential's value.

If the **Report a vulnerability** button is missing, open an issue that only
asks for a private contact, with no detail of the finding.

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

Every pull request, and every release payload (the wheel and sdist, the plugin
tree and the homepage with its skill zips), is scanned for secrets before it is
published. [docs/maintainers/security-secrets.md](docs/maintainers/security-secrets.md)
describes the check and how an exception is reviewed.
