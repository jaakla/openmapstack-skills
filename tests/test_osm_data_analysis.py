"""The osm-data-analysis skill (#325, record 0013).

It installs alone and next to open-map-stack with only its own payload: SKILL.md,
the agent card and the references that collection.json shares with it, copied
unchanged from the canonical files. Its SKILL.md stays thin: sibling skill
names appear only in the description and in `## When the task expands`, and the
workflow states the limits of an OSM result.
"""
from __future__ import annotations

import json
from pathlib import Path
import re
import shutil
import tempfile
import unittest

import yaml

from openmapstack.collection import create_collection_snapshot
from openmapstack.snapshot import inspect_skill_snapshot

ROOT = Path(__file__).resolve().parents[1]
NAME = "osm-data-analysis"
SKILL = ROOT / "skills" / NAME
REFERENCES = ("osm-features.md", "data-sources.md", "formats-and-crs.md", "companion-skills.md")
ROUTING_HEADING = "## When the task expands"


def collection() -> dict:
    return json.loads((ROOT / "collection.json").read_text(encoding="utf-8"))


def entry() -> dict:
    return next(skill for skill in collection()["skills"] if skill["name"] == NAME)


def sections(text: str) -> dict[str, list[tuple[int, str]]]:
    """(line number, line) per `## ` heading, outside code fences; '' holds the lines before the first."""
    found: dict[str, list[tuple[int, str]]] = {"": []}
    current, in_fence = "", False
    for number, line in enumerate(text.splitlines(), start=1):
        if line.lstrip().startswith("```"):
            in_fence = not in_fence
        if not in_fence and line.startswith("## "):
            current = line
            found[current] = []
            continue
        found[current].append((number, line))
    return found


def flat(lines: list[tuple[int, str]]) -> str:
    return " ".join(" ".join(line for _, line in lines).split())


class InstallTests(unittest.TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)

    def test_the_collection_shares_exactly_the_installed_references(self) -> None:
        # No skill-local fork: every shipped reference is a listed, synced copy.
        self.assertEqual(entry()["shared_references"], list(REFERENCES))
        self.assertNotIn("project_assets", entry())
        self.assertEqual(sorted(path.name for path in (SKILL / "references").iterdir()), sorted(REFERENCES))

    def test_installs_alone_with_only_its_payload(self) -> None:
        output = self.root / "alone"
        manifest = create_collection_snapshot(ROOT, output, selected=[NAME])
        self.assertEqual([skill["name"] for skill in manifest["skills"]], [NAME])
        payload = {item["path"] for item in manifest["files"]}
        expected = {f"skills/{NAME}/{path}" for path in
                    ("SKILL.md", "agents/openai.yaml", *(f"references/{name}" for name in REFERENCES))}
        self.assertEqual(payload, expected | {"collection.json"})
        inspection = inspect_skill_snapshot(output)
        self.assertTrue(inspection["intact"], inspection["problems"])

    def test_installs_next_to_the_generalist_with_the_same_method_text(self) -> None:
        output = self.root / "both"
        manifest = create_collection_snapshot(ROOT, output, selected=["open-map-stack", NAME])
        self.assertEqual(sorted(skill["name"] for skill in manifest["skills"]), ["open-map-stack", NAME])
        inspection = inspect_skill_snapshot(output)
        self.assertTrue(inspection["intact"], inspection["problems"])
        for name in REFERENCES:
            with self.subTest(reference=name):
                self.assertEqual((output / f"skills/{NAME}/references/{name}").read_bytes(),
                                 (output / f"skills/open-map-stack/references/{name}").read_bytes())

    def test_a_copied_install_needs_no_repository_or_project_assets(self) -> None:
        copied = self.root / NAME
        shutil.copytree(SKILL, copied)
        for absent in ("templates", "examples", "schemas"):
            self.assertFalse((copied / absent).exists(), absent)
        manifest = create_collection_snapshot(copied, self.root / "snapshot")
        self.assertEqual([skill["name"] for skill in manifest["skills"]], [NAME])
        self.assertTrue(inspect_skill_snapshot(self.root / "snapshot")["intact"])


class SkillTextTests(unittest.TestCase):
    def setUp(self) -> None:
        self.text = (SKILL / "SKILL.md").read_text(encoding="utf-8")
        self.sections = sections(self.text)

    def test_version_equals_the_collection(self) -> None:
        front = yaml.safe_load(self.text.split("---", 2)[1])
        self.assertEqual(front["name"], NAME)
        self.assertEqual(front["metadata"]["version"], collection()["version"])

    def test_sibling_names_appear_only_in_the_description_and_the_routing_section(self) -> None:
        siblings = {skill["name"] for skill in collection()["skills"]} | {"accessibility-analysis"}
        siblings.discard(NAME)
        routing = {number for number, _ in self.sections.get(ROUTING_HEADING, [])}
        found = []
        for number, line in enumerate(self.text.splitlines(), start=1):
            if number in routing or line.startswith("description:"):
                continue
            found += [f"SKILL.md:{number}: {name}" for name in sorted(siblings)
                      if re.search(rf"(?<![\w-]){re.escape(name)}(?![\w-])", line)]
        self.assertEqual(found, [], "sibling skill named outside the description and routing section")

    def test_the_routing_section_names_every_handoff(self) -> None:
        routing = flat(self.sections[ROUTING_HEADING])
        for name in ("geospatial-data-discovery", "spatial-sql", "accessibility-analysis", "open-map-stack"):
            with self.subTest(skill=name):
                self.assertIn(f"`{name}`", routing)
        self.assertIn("never installed automatically", routing)
        self.assertIn("`references/companion-skills.md`", routing)

    def test_the_workflow_states_the_limits_of_an_osm_result(self) -> None:
        workflow = flat(self.sections["## Workflow"])
        self.assertIn("OSM's fit against other providers was not assessed", workflow)
        self.assertIn("An OSM result holds only for its pinned extract.", workflow)

    def test_the_caller_layout_rule_ships(self) -> None:
        rule = flat(self.sections["## Caller layout"])
        for needle in ("into one new directory that you name in the answer",
                       "Keep tool caches inside it or outside the user's repository",
                       "Never change, move or delete an existing file.",
                       "`project.yaml`, `data/source/`, `data/derived/`, `data/overrides/`, `runs/`, `validation/`, "
                       "a dashboard or a QGIS project",
                       "Never edit dependency files, lockfiles, `.gitignore` or CI configuration.",
                       "this rule wins over any project workflow"):
            with self.subTest(needle=needle):
                self.assertIn(needle, rule)


if __name__ == "__main__":
    unittest.main()
