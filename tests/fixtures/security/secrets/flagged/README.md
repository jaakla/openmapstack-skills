# Flagged secret-scan fixture

The flagged fixture is generated, not committed: a value in a real provider's
token format would trip GitHub push protection and other scanners.
`scripts/security/secrets.py selftest` and `tests/test_security_secrets.py`
copy `../clean/`, render each `*.in` file here with a fresh random value in
GitHub's token format in place of `@SYNTHETIC_GITHUB_TOKEN@`, and expect the
scan to fail at `config/settings.yaml` with rule `github-pat`. The value is
never written outside a temporary directory, and the tests check that it
appears in no log, report or result.
