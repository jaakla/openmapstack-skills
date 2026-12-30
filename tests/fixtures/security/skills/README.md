# Skill-bundle scanner fixtures

Inputs for `scripts/security/skills.py fixtures` (issue #288). They are inert: no
file here is ever installed, imported or run, and every address is under the
reserved `.invalid` domain.

- `clean/clean-fixture/`: a skill the scanner must pass with no finding.
- `flagged/flagged-fixture/`: a skill the scanner must fail. `flagged/expected.json`
  lists the path and rule each planted problem must be reported with.

Every file carries a `.fixture` suffix, which the check removes when it copies a
fixture into a temporary folder before the scan. The suffix keeps the fixtures
from looking like a skill (`SKILL.md`), a shell script or a Python module to the
skills installer, to other scanners and to the test runner. These folders are
not in `collection.json`, so no bundle contains them and the bundle scan never
reads them.

Two things are built at copy time, so that no binary and no invisible character
is committed:

- A folder named `<name>.zip.fixture` becomes the deflated archive `<name>.zip`
  holding its files (`references/notes.zip.fixture/` holds an injection note and a
  fetch-and-run script).
- A placeholder `{U+XXXX}` (hexadecimal) becomes that character
  (`references/planted.md.fixture` plants a zero-width space, a bidirectional
  override and a Cyrillic letter in a host name; `references/emoji.md.fixture`
  hides bytes as variation selectors after one visible character).

`references/encoded.md.fixture` holds base64 wrapped at 76 columns in a fenced
block, so that no single line reaches the 80 characters of the one-line rule.
`references/archive.b64.txt.fixture` holds the same base64 in a text file that is
not Markdown. The clean fixture writes a joined emoji (a zero-width joiner between
two emoji), which must pass.
