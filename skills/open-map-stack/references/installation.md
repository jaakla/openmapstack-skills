# CLI and local project resources

This skill includes `templates/`, `schemas/project-v1.schema.json` and
`examples/tartu-development/`. Paths are relative to the installed skill root;
no other skill or repository checkout is required to read them. Copy templates
or the example into the user's project before modifying or executing them.

Use the OpenMapStack CLI matching this skill's `metadata.version` (0.7.0).
After 0.7.0 is published, install it in the project's virtual environment. If
the project has none, create one first: Debian and Ubuntu system Pythons refuse
`pip install` outside a virtual environment (`externally-managed-environment`).
Do not get past that refusal with `--break-system-packages`.

```bash
python3 -m venv .venv
. .venv/bin/activate
python -m pip install 'openmapstack[geo]==0.7.0'
openmapstack --version
```

With uv, `uv venv .venv` and then
`uv pip install --python .venv/bin/python 'openmapstack[geo]==0.7.0'`.
`pipx install 'openmapstack[geo]==0.7.0'` suits a user who wants the command
outside the project.

Until publication, and for unreleased checkouts, install a wheel built from
the same repository revision, or install from a pinned Git commit supplied by
the maintainer:

```bash
python -m pip install 'openmapstack[geo] @ git+https://github.com/jaakla/openmapstack-skills.git@<full-commit-sha>'
```

Do not substitute a floating branch or silently use a mismatched CLI. For
offline environments, prepare the pinned wheel and its dependency wheels
beforehand. The `geo` extra enables DuckDB checks; GDAL/QGIS/browser dependencies
remain environment-specific. Missing runtime checks are `not_testable`.

The trimmed Tartu example includes its canonical pipeline, manifest and scenario
geometry. Generated maps, source downloads and run outputs are omitted. Its
pipeline downloads real authoritative data and needs the GIS environment
documented in the example README; it is not an offline fixture. Existing
methodological and license warnings remain limitations, not successful checks.
Inspect `PACKAGE-NOTES.md` in the example before running it.
