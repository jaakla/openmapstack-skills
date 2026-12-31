"""The osm-data-analysis skill (#325, record 0013).

It installs alone and next to open-map-stack with only its own payload: SKILL.md,
the agent card and the references that collection.json shares with it, copied
unchanged from the canonical files. Its SKILL.md stays thin: sibling skill
names appear only in the description and in `## When the task expands`, the
description states the scope and every route out, the workflow pins and dates
the extract, deduplicates and states the limits of an OSM result, and the
response format carries both counts with the dedup distance and its limits, the
pin and the ODbL attribution. The worked example in
evals/fixtures/osm-features/example.yaml installs with the tested CLI, has an
unhinted prompt, matches the executed snippets and quotes the shipped limits,
the limits of distance grouping among them.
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
from tests.test_install_docs import command
from tests.test_osm_features import DISTANCE_LIMITS, run_shipped_snippets

ROOT = Path(__file__).resolve().parents[1]
NAME = "osm-data-analysis"
SKILL = ROOT / "skills" / NAME
REFERENCES = ("osm-features.md", "data-sources.md", "formats-and-crs.md", "companion-skills.md")
ROUTING_HEADING = "## When the task expands"
RESPONSE_HEADING = "## Response format (bounded OSM extraction)"
SHIPPED_ATTRIBUTION = ("ODbL-1.0, https://opendatacommons.org/licenses/odbl/1-0/; "
                       "© OpenStreetMap contributors, https://www.openstreetmap.org/copyright")
EXAMPLE = ROOT / "evals/fixtures/osm-features/example.yaml"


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

    def test_a_handoff_to_a_skill_outside_the_collection_names_a_fallback(self) -> None:
        # The description is always loaded: it must not send an agent to a skill that may be absent.
        description = yaml.safe_load(self.text.split("---", 2)[1])["description"]
        listed = {skill["name"] for skill in collection()["skills"]}
        named = set(re.findall(r"`([a-z]+(?:-[a-z]+)+)`", flat(self.sections[ROUTING_HEADING])))
        absent = sorted(name for name in named - listed if name in description)
        self.assertTrue(absent or "accessibility-analysis" in listed, "expected accessibility-analysis to be absent")
        for name in absent:
            with self.subTest(skill=name):
                self.assertIn(f"{name} when it is installed or else to open-map-stack", description)

    def test_the_workflow_states_the_limits_of_an_osm_result(self) -> None:
        workflow = flat(self.sections["## Workflow"])
        self.assertIn("OSM's fit against other providers was not assessed", workflow)
        self.assertIn("An OSM result holds only for its pinned extract.", workflow)

    def test_the_workflow_deduplicates_and_reports_both_counts(self) -> None:
        workflow = flat(self.sections["## Workflow"])
        for needle in ("5. Deduplicate before counting.",
                       "One real feature can be a node, a way and a relation at the same time.",
                       "Report the count before and after deduplication."):
            with self.subTest(needle=needle):
                self.assertIn(needle, workflow)
        self.assertIn("- Result: <count before and after deduplication, deduplication rule and distance, output path>",
                      flat(self.sections[RESPONSE_HEADING]))

    def test_the_response_format_states_the_limits_of_the_dedup_distance(self) -> None:
        # The answer an agent gives carries the three limits that osm-features.md states for distance grouping.
        self.assertIn("- Limits: <holds only for the pinned extract; limits of the dedup distance: distinct places "
                      "within it count once, chains merge, one place spread wider than it counts more than once; "
                      "provider fit assessed, or not assessed>", flat(self.sections[RESPONSE_HEADING]))

    def test_the_workflow_pins_the_extract_and_dates_every_count(self) -> None:
        workflow = flat(self.sections["## Workflow"])
        for needle in ("2. Pin a dated extract.",
                       "Record the source URL, the extract date and the SHA-256 of the file.",
                       "State the extract date with every count."):
            with self.subTest(needle=needle):
                self.assertIn(needle, workflow)
        self.assertIn("- Source & pin: <source URL, extract date, SHA-256 of the pinned file>",
                      flat(self.sections[RESPONSE_HEADING]))

    def test_the_response_format_carries_the_odbl_attribution(self) -> None:
        self.assertIn("6. Write the output, the provenance record and the ODbL attribution",
                      flat(self.sections["## Workflow"]))
        self.assertIn(f"- Provenance & attribution: <provenance record path; {SHIPPED_ATTRIBUTION}>",
                      flat(self.sections[RESPONSE_HEADING]))

    def test_the_description_states_the_scope_and_every_route_out(self) -> None:
        # The description is what an agent sees before it loads the skill: it must state when the skill
        # applies and send every out-of-scope request to its owner.
        description = " ".join(yaml.safe_load(self.text.split("---", 2)[1])["description"].split())
        for needle in ("when OSM is the chosen or named source",
                       "the deliverable is OSM features, counts or a pinned extract",
                       "Route the choice between providers to geospatial-data-discovery",
                       "SQL syntax or performance on a chosen engine to spatial-sql",
                       "walking access to accessibility-analysis when it is installed or else to open-map-stack",
                       # Delivery is named as in the routing section (#336 review): "count them and show them
                       # on a dashboard" is a generalist task.
                       "and engine-scale routing, transit, and any full project, delivery or multi-method task to "
                       "open-map-stack."):
            with self.subTest(needle=needle):
                self.assertIn(needle, description)

    def test_the_caller_layout_rule_ships(self) -> None:
        rule = flat(self.sections["## Caller layout"])
        for needle in ("into one new directory that you name in the answer",
                       "Keep the provenance record there, with every input you download.",
                       "Read an input that already exists where it is, and record its path and SHA-256.",
                       "Run snippets with that directory as the working directory.",
                       "Keep tool caches inside it or outside the user's repository",
                       "Never change, move or delete an existing file.",
                       "`project.yaml`, `data/source/`, `data/derived/`, `data/overrides/`, `runs/`, `validation/`, "
                       "a dashboard or a QGIS project",
                       "Never edit dependency files, lockfiles, `.gitignore` or CI configuration.",
                       "this rule wins over any project workflow"):
            with self.subTest(needle=needle):
                self.assertIn(needle, rule)


def normalized(text: str) -> str:
    return " ".join(text.split())


class ExampleTests(unittest.TestCase):
    """The worked example: install command, unhinted prompt, executed result and shipped limits."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.example = yaml.safe_load(EXAMPLE.read_text(encoding="utf-8"))

    def test_the_example_names_this_skill_and_its_fixture(self) -> None:
        self.assertEqual(self.example["skill"], NAME)
        self.assertTrue((EXAMPLE.parent / self.example["fixture"]).is_file(), self.example["fixture"])

    def test_install_uses_the_tested_cli(self) -> None:
        self.assertEqual(self.example["install"], command(NAME, "codex"))

    def test_the_prompt_is_unhinted(self) -> None:
        prompt = self.example["prompt"].casefold()
        hints = [skill["name"] for skill in collection()["skills"]]
        hints += ["accessibility-analysis", "SKILL.md", ".agents/skills"]
        found = [hint for hint in hints if hint.casefold() in prompt]
        self.assertEqual(found, [], "the prompt names a skill or its install path")

    def test_the_executed_snippets_give_the_expected_result(self) -> None:
        text = (SKILL / "references/osm-features.md").read_text(encoding="utf-8")
        with tempfile.TemporaryDirectory() as temp:
            out = Path(temp) / self.example["output_directory"]
            db = run_shipped_snippets(out, text=text, substitutions=self.example["substitutions"])
            try:
                metadata = {
                    bytes(key).decode(): bytes(value).decode()
                    for key, value in db.execute("SELECT key, value FROM parquet_kv_metadata(?)",
                                                 [str(out / "schools.parquet")]).fetchall()
                }
                provenance = json.loads((out / "provenance.json").read_text(encoding="utf-8"))
                executed = {
                    "raw_features": db.execute("SELECT count(*) FROM raw_features").fetchone()[0],
                    "features": db.execute("SELECT count(*) FROM read_parquet(?)",
                                           [str(out / "schools.parquet")]).fetchone()[0],
                    "multipolygons_with_holes": db.execute("""
                        SELECT count(DISTINCT osm_type || '/' || osm_id) FROM (
                          SELECT osm_type, osm_id, unnest(ST_Dump(geom)) AS part
                          FROM raw_features WHERE ST_GeometryType(geom)::VARCHAR = 'MULTIPOLYGON'
                        ) WHERE ST_NInteriorRings(part.geom) > 0
                    """).fetchone()[0],
                    "rows": [list(row) for row in db.execute(
                        "SELECT osm_id, name, merged_count FROM read_parquet(?) ORDER BY osm_id",
                        [str(out / "schools.parquet")]).fetchall()],
                    "extract_date": metadata.get("osm_extract_date"),
                    "license": metadata.get("license"),
                    "license_url": metadata.get("license_url"),
                    "attribution": metadata.get("attribution"),
                    "attribution_url": metadata.get("attribution_url"),
                }
            finally:
                db.close()
        # The provenance record agrees with the executed tables and the file metadata.
        for key in ("raw_features", "features", "extract_date", "license", "license_url", "attribution",
                    "attribution_url"):
            with self.subTest(provenance=key):
                self.assertEqual(provenance[key], executed[key])
        self.assertEqual(set(executed), set(self.example["expected"]))
        for key, expected in self.example["expected"].items():
            with self.subTest(expected=key):
                self.assertEqual(executed[key], expected, f"executed {key} is {executed[key]!r}")

    def test_the_readme_shows_the_example(self) -> None:
        # The user-facing copy: a bullet under "Try these prompts" with the same prompt, route and limit.
        text = (ROOT / "README.md").read_text(encoding="utf-8")
        section = text.split("## Try these prompts", 1)[1].split("\n## ", 1)[0]
        bullets = [line for line in section.splitlines() if f"`{NAME}`" in line]
        self.assertEqual(len(bullets), 1, bullets)
        bullet = normalized(bullets[0])
        self.assertIn(f'*"{normalized(self.example["prompt"])}"*', bullet)
        for needle in ("routes to `osm-data-analysis`", "extract date", "ODbL attribution", "provenance record",
                       "one new folder", "without project files", "The count holds only for that extract."):
            with self.subTest(needle=needle):
                self.assertIn(needle, bullet)

    def test_every_limitation_is_shipped_text(self) -> None:
        shipped = normalized((SKILL / "SKILL.md").read_text(encoding="utf-8") + "\n"
                             + (SKILL / "references/osm-features.md").read_text(encoding="utf-8"))
        self.assertTrue(self.example["limitations"])
        for limitation in self.example["limitations"]:
            with self.subTest(limitation=limitation):
                # A limitation may end in a full stop where the shipped sentence leads into a table.
                self.assertTrue(normalized(limitation).rstrip(".") in shipped,
                                f"not in the shipped SKILL.md or osm-features.md: {limitation}")

    def test_the_limits_of_distance_grouping_are_listed(self) -> None:
        listed = {normalized(limitation).rstrip(".") for limitation in self.example["limitations"]}
        for sentence in DISTANCE_LIMITS:
            with self.subTest(sentence=sentence):
                self.assertIn(sentence.rstrip(".,"), listed)


if __name__ == "__main__":
    unittest.main()
