# Skill-bundle scanner fixtures

Inputs for `scripts/security/skills.py fixtures` (issue #288). They are inert: no
file here is ever installed, imported or run, and every address is under the
reserved `example.invalid` domain.

- `clean/clean-fixture/`: a skill the scanner must pass with no finding.
- `flagged/flagged-fixture/`: a skill the scanner must fail. `flagged/expected.json`
  lists the path and rule each planted problem must be reported with.

Every file carries a `.fixture` suffix, which the check removes when it copies a
fixture into a temporary folder before the scan. The suffix keeps the fixtures
from looking like a skill (`SKILL.md`), a shell script or a Python module to the
skills installer, to other scanners and to the test runner. These folders are
not in `collection.json`, so no bundle contains them and the bundle scan never
reads them.
