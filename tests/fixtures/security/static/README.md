# Static security check fixtures (#290)

Inert inputs for the fixture self-test that `python scripts/security/static.py scan` runs
before the repository scan (and that `static.py self-test` runs alone). Nothing here is imported,
executed or installed as a workflow: the workflow files live outside `.github/workflows/`, so
GitHub never runs them, and the Python files are not test modules.

- `clean/` must pass: the same tasks written safely.
- `flagged/` must fail with every path and rule listed in `expected.yaml`.
