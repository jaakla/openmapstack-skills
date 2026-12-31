"""The install smoke check catches every wrong result, and passes the real installer.

The fake installer below stands in for the `skills` CLI, so the failure paths run
without Node or network access. The real installer runs only when
OPENMAPSTACK_INSTALL_SMOKE=1 is set and `npx` is available, as in CI.
"""

from __future__ import annotations

import os
from pathlib import Path
import shutil
import sys
import tempfile
import textwrap
import unittest

from scripts.smoke_skill_install import (AGENTS, ONE_SKILL, ROOT, SmokeFailure, collection_names,
                                         smoke)


FAKE_INSTALLER = textwrap.dedent('''
    import json, shutil, sys
    from pathlib import Path

    mode, _add, checkout, _skill, selection, _agent, agent = sys.argv[1:8]
    checkout = Path(checkout)
    names = [s["name"] for s in json.loads((checkout / "collection.json").read_text())["skills"]]
    if selection != "*":
        names = [selection]
    if mode == "missing":
        names = names[:-1]
    project = Path.cwd()
    target = project / ".agents" / "skills"
    for name in names:
        shutil.copytree(checkout / "skills" / name, target / name, dirs_exist_ok=True)
    if mode == "partial":
        next(path for path in sorted((target / names[0]).rglob("*.md")) if path.name != "SKILL.md").unlink()
    if mode == "extra":
        (target / "stray-skill").mkdir(exist_ok=True)
        (target / "stray-skill" / "SKILL.md").write_text("---\\nname: stray-skill\\n---\\n")
    if mode == "overwrite":
        with open(target / "existing-unrelated-skill" / "SKILL.md", "a") as handle:
            handle.write("replaced\\n")
    if mode == "outside":
        (project / "notes.txt").write_text("not a skill\\n")
    if mode == "evict":
        for other in target.iterdir():
            if other.name not in names and other.name != "existing-unrelated-skill":
                shutil.rmtree(other)
    lock = project / "skills-lock.json"
    old = json.loads(lock.read_text()) if lock.exists() else {}
    runs = old.get("runs", 0)
    record = {"version": 1, "skills": {**old.get("skills", {}),
                                       **{name: {"sourceType": "local"} for name in names}}}
    if mode == "evict":
        record["skills"] = {name: {"sourceType": "local"} for name in names}
    if mode == "lock":
        record["skills"] = {}
    if mode == "drift":
        record["runs"] = runs + 1
    # A refreshed time alone is not a different result.
    record["updatedAt"] = str(runs)
    lock.write_text(json.dumps(record, indent=2))
''')


class SmokeCheckTests(unittest.TestCase):
    """Each wrong install fails the check, with a message naming the problem."""

    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.fake = Path(temporary.name) / "fake_skills.py"
        self.fake.write_text(FAKE_INSTALLER, encoding="utf-8")

    def run_fake(self, mode: str, selection: str = "*") -> dict:
        return smoke("codex", selection, installer=[sys.executable, str(self.fake), mode])

    def test_a_correct_install_of_either_choice_passes(self):
        result = self.run_fake("good")
        self.assertEqual([path.rsplit("/", 1)[1] for path in result["installed"]],
                         sorted(collection_names()))
        result = self.run_fake("good", ONE_SKILL)
        self.assertEqual(result["installed"], [f"project/.agents/skills/{ONE_SKILL}"])
        self.assertIn("--skill '*'", self.run_fake("good")["command"])

    def test_every_wrong_result_fails(self):
        for mode, message in (
            ("missing", "installed skills"),
            ("extra", "installed skills"),
            ("partial", "differs from skills/open-map-stack: missing"),
            ("overwrite", "pre-existing paths changed"),
            ("outside", "unexpected paths added"),
            ("lock", r"records \[\]"),
            ("drift", "repeat install changed"),
        ):
            with self.subTest(mode=mode), self.assertRaisesRegex(SmokeFailure, message):
                self.run_fake(mode)

    def test_an_install_next_to_another_skill(self):
        specialist = next(name for name in collection_names() if name != ONE_SKILL)
        result = smoke("codex", specialist, installer=[sys.executable, str(self.fake), "good"],
                       preinstalled=(ONE_SKILL,))
        self.assertEqual(result["installed"], [f"project/.agents/skills/{specialist}"])
        with self.assertRaisesRegex(SmokeFailure, f"pre-existing paths changed or removed: .*{ONE_SKILL}"):
            smoke("codex", specialist, installer=[sys.executable, str(self.fake), "evict"],
                  preinstalled=(ONE_SKILL,))

    def test_a_changed_copy_fails(self):
        installer = Path(self.fake.parent / "changed.py")
        installer.write_text(FAKE_INSTALLER + textwrap.dedent('''
            for name in names:
                (target / name / "SKILL.md").write_text("changed\\n")
        '''), encoding="utf-8")
        with self.assertRaisesRegex(SmokeFailure, "differs from skills/"):
            smoke("codex", ONE_SKILL, installer=[sys.executable, str(installer), "good"])

    def test_a_failing_installer_fails(self):
        with self.assertRaisesRegex(SmokeFailure, "exited 2"):
            smoke("codex", "*", installer=[sys.executable, "-c", "import sys; sys.exit(2)"])


@unittest.skipUnless(os.environ.get("OPENMAPSTACK_INSTALL_SMOKE") == "1" and shutil.which("npx"),
                     "set OPENMAPSTACK_INSTALL_SMOKE=1 with npx available to run the skills CLI")
class SkillsCliInstallTests(unittest.TestCase):
    """The documented commands, run with the pinned `skills` CLI against this checkout."""

    def test_all_skills_and_one_skill_for_every_agent(self):
        for agent in AGENTS:
            for selection in ("*", ONE_SKILL):
                with self.subTest(agent=agent, selection=selection):
                    result = smoke(agent, selection, checkout=ROOT)
                    expected = collection_names() if selection == "*" else [ONE_SKILL]
                    self.assertEqual(sorted(path.rsplit("/", 1)[1] for path in result["installed"]),
                                     sorted(expected))

    def test_each_other_skill_alone_and_next_to_the_generalist(self):
        for name in collection_names():
            if name == ONE_SKILL:
                continue
            for preinstalled in ((), (ONE_SKILL,)):
                with self.subTest(skill=name, preinstalled=preinstalled):
                    result = smoke("codex", name, checkout=ROOT, preinstalled=preinstalled)
                    self.assertEqual(result["installed"], [f"project/.agents/skills/{name}"])


if __name__ == "__main__":
    unittest.main()
