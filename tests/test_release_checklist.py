"""docs/maintainers/release.md names only workflows, scripts and tests that exist."""

from __future__ import annotations

from fnmatch import fnmatch
from pathlib import Path
import re
import shlex
import subprocess
import unittest


ROOT = Path(__file__).resolve().parents[1]
CHECKLIST = ROOT / "docs/maintainers/release.md"


def named_paths(text):
    """Workflow files, repository scripts and test modules the checklist names."""
    workflows = {f".github/workflows/{name}" for name in re.findall(r"`([\w-]+\.yml)`", text)}
    files = set(re.findall(r"\b((?:scripts|evals|openmapstack)/[\w./-]+\.(?:py|sh))\b", text))
    modules = {name.replace(".", "/") + ".py" for name in re.findall(r"\b(tests\.test_\w+)\b", text)}
    return workflows | files | modules


def bump_step(text):
    return text.split("2. **Version bump.**", 1)[1].split("\n3. ", 1)[0]


def bump_sites(text):
    """File patterns that step 2 tells the release to edit."""
    return re.findall(r"`([\w.*/-]+\.(?:toml|py|json|md|html))`", bump_step(text).split("Then:", 1)[0])


def old_version_command(text, version):
    """Step 2's old-version `git grep`, with `P` replaced by `version`."""
    command = re.search(r"`(git grep -nE '[^`]+)`", bump_step(text)).group(1)
    pattern = re.escape(version)
    return [arg.replace("P", pattern) if arg.startswith("\\b") else arg for arg in shlex.split(command)]


def unlisted(paths, sites):
    return sorted(path for path in paths if not any(fnmatch(path, site) for site in sites))


def in_git_work_tree():
    """False where the suite runs from a copy without git, as in the offline eval image."""
    try:
        return subprocess.run(["git", "rev-parse", "--is-inside-work-tree"], cwd=ROOT,
                              capture_output=True).returncode == 0
    except FileNotFoundError:
        return False


def current_version():
    text = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    return re.search(r'^version = "([^"]+)"', text, re.M).group(1)


def excluded_requirement_patterns(text):
    """The requirements-file pathspecs that step 2's old-version grep excludes."""
    command = shlex.split(re.search(r"`(git grep -nE '[^`]+)`", bump_step(text)).group(1))
    return [arg[2:] for arg in command if arg.startswith(":!") and "requirements" in arg]


def project_name():
    text = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    return re.search(r'^name = "([^"]+)"', text, re.M).group(1)


def names_the_project(text, name):
    """Requirement lines (comments dropped) that install the project or name it."""
    found = []
    for line in text.splitlines():
        line = line.split("#", 1)[0].strip()
        if not line:
            continue
        spec = re.split(r"[\s;\[<>=!~@]", line, maxsplit=1)[0].lower().replace("_", "-")
        if spec == name.lower() or line.startswith(("-e", "--editable", ".", "file:")) or name.lower() in line.lower():
            found.append(line)
    return found


SHORT_BODY_SECTIONS = ["Highlights", "Corrected guidance", "Security", "Tool registry", "Upgrade notes"]
SHORT_BODY_LIMIT = 7000  # step 7 asks for about 6000 characters


def short_body_problems(text, version):
    """Ways a GitHub release body departs from the short form of step 7."""
    problems = []
    if len(text) > SHORT_BODY_LIMIT:
        problems.append(f"{len(text)} characters, over {SHORT_BODY_LIMIT}")
    intro = text.split("\n#", 1)[0].strip()
    if not intro or intro.startswith(("#", "Status:")):
        problems.append("no intro paragraph before the first section")
    if re.search(r"^Status:", text, re.M):
        problems.append("a status paragraph")
    headings = re.findall(r"^#+ +(.+?)\s*$", text, re.M)
    extra = [heading for heading in headings if heading not in SHORT_BODY_SECTIONS]
    if extra:
        problems.append(f"sections outside the short form: {extra}")
    order = [SHORT_BODY_SECTIONS.index(heading) for heading in headings if heading in SHORT_BODY_SECTIONS]
    if order != sorted(set(order)):
        problems.append(f"sections out of order or repeated: {headings}")
    full_notes = f"https://github.com/jaakla/openmapstack-skills/blob/v{version}/docs/release-{version}.md"
    if full_notes not in text.rstrip().rsplit("\n", 1)[-1]:
        problems.append(f"the last line does not link {full_notes}")
    return problems


class ReleaseChecklistTests(unittest.TestCase):
    def test_every_named_workflow_script_and_test_exists(self):
        paths = named_paths(CHECKLIST.read_text(encoding="utf-8"))
        self.assertGreaterEqual(len(paths), 8)
        for path in sorted(paths):
            with self.subTest(path=path):
                self.assertTrue((ROOT / path).is_file(), f"release.md names {path}, which does not exist")

    def test_every_non_blocking_red_check_links_its_issue(self):
        text = CHECKLIST.read_text(encoding="utf-8")
        section = text.split("## What does not block a release", 1)[1].split("\n## ", 1)[0]
        rows = [line for line in section.splitlines() if line.startswith("| `")]
        self.assertTrue(rows)
        for row in rows:
            with self.subTest(row=row[:40]):
                self.assertRegex(row, r"\[#\d+\]\(https://github\.com/jaakla/openmapstack-skills/issues/\d+\) \|$")

    def test_excluded_requirement_files_hold_only_third_party_pins(self):
        # The old-version grep skips these files because a third-party pin can equal our version by
        # chance; that is safe only while none of them installs or names the project itself.
        if not in_git_work_tree():
            self.skipTest("needs git and a git work tree")
        patterns = excluded_requirement_patterns(CHECKLIST.read_text(encoding="utf-8"))
        self.assertEqual(patterns, ["evals/requirements*.txt", "security/*/requirements.txt"])
        name = project_name()
        for pattern in patterns:
            files = subprocess.run(["git", "ls-files", "--", pattern], cwd=ROOT, capture_output=True,
                                   text=True, check=True).stdout.split()
            with self.subTest(pattern=pattern):
                self.assertTrue(files, "the exclusion matches no tracked file")
            for path in files:
                with self.subTest(path=path):
                    self.assertEqual(names_the_project((ROOT / path).read_text(encoding="utf-8"), name), [])

    def test_names_the_project_reads_requirement_lines_only(self):
        self.assertEqual(names_the_project("# set OPENMAPSTACK_X=1\nnumpy==2.0  # not openmapstack\n", "openmapstack"), [])
        for line in ("openmapstack==9.9.9", "OpenMapStack[eo]>=9.9", "openmapstack @ file:///x",
                     "-e .", "--editable ./", "./dist/openmapstack-9.9.9-py3-none-any.whl", "file:../x"):
            with self.subTest(line=line):
                self.assertEqual(len(names_the_project(line + "\n", "openmapstack")), 1)

    def test_old_version_grep_matches_only_the_listed_bump_sites(self):
        if not in_git_work_tree():
            self.skipTest("needs git and a git work tree")
        text = CHECKLIST.read_text(encoding="utf-8")
        sites = bump_sites(text)
        self.assertGreaterEqual(len(sites), 8, sites)
        result = subprocess.run(old_version_command(text, current_version()),
                                cwd=ROOT, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        files = {line.split(":", 1)[0] for line in result.stdout.splitlines()}
        self.assertEqual(unlisted(files, sites), [], "these files hold the current version but step 2 does not name them")
        for site in sites:
            with self.subTest(site=site):
                self.assertTrue(any(fnmatch(path, site) for path in files), f"step 2 names {site}, which does not hold the version")

    def test_the_command_is_read_as_written(self):
        text = CHECKLIST.read_text(encoding="utf-8")
        command = old_version_command(text, "1.2.3")
        self.assertEqual(command[:3], ["git", "grep", "-nE"])
        self.assertEqual(command[3], r"\bv?1\.2\.3\b")
        self.assertIn(":!docs/maintainers/", command)
        self.assertIn("skills/*/SKILL.md", bump_sites(text))
        self.assertNotIn("metadata.version", bump_sites(text))
        self.assertEqual(unlisted(["README.md", "skills/spatial-sql/SKILL.md", "docs/x.md"], bump_sites(text)), ["docs/x.md"])

    def test_the_release_publishes_the_short_body(self):
        text = CHECKLIST.read_text(encoding="utf-8")
        self.assertIn("--notes-file docs/release-X.Y.Z-github.md", text)
        self.assertNotIn("--notes-file docs/release-X.Y.Z.md", text)

    def test_the_current_release_has_a_short_body(self):
        version = current_version()
        body = ROOT / f"docs/release-{version}-github.md"
        self.assertTrue(body.is_file(), f"step 7 writes {body.relative_to(ROOT)}")
        self.assertEqual(short_body_problems(body.read_text(encoding="utf-8"), version), [])

    def test_the_full_notes_are_not_a_short_body(self):
        version = current_version()
        notes = (ROOT / f"docs/release-{version}.md").read_text(encoding="utf-8")
        problems = " | ".join(short_body_problems(notes, version))
        for expected in ("characters, over", "a status paragraph", "Release verification", "the last line does not link"):
            self.assertIn(expected, problems)

    def test_a_short_body_out_of_order_is_caught(self):
        link = "[full notes](https://github.com/jaakla/openmapstack-skills/blob/v1.2.3/docs/release-1.2.3.md)"
        healthy = f"Intro.\n\n## Highlights\n- a\n\n## Upgrade notes\n1. b\n\n{link}\n"
        self.assertEqual(short_body_problems(healthy, "1.2.3"), [])
        swapped = f"Intro.\n\n## Upgrade notes\n1. b\n\n## Highlights\n- a\n\n{link}\n"
        self.assertEqual(len(short_body_problems(swapped, "1.2.3")), 1)
        self.assertEqual(len(short_body_problems(healthy.replace("Intro.\n\n", ""), "1.2.3")), 1)

    def test_a_missing_name_is_caught(self):
        self.assertIn(".github/workflows/no-such.yml", named_paths("run `no-such.yml` then `tests.test_release`"))
        self.assertIn("scripts/no_such.py", named_paths("python scripts/no_such.py --check"))


if __name__ == "__main__":
    unittest.main()
