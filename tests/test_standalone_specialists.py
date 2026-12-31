"""`spatial-sql` and `geospatial-data-discovery` must read as standalone skills (#209).

Both are installed alone into repositories that have no OpenMapStack CLI, Python
package or `project.yaml`. Every file installed with them therefore states each
rule as a fact about the engine, format or source. Where OpenMapStack automates
a rule, that sits in a marked optional block that can be removed whole:

* a blockquote that starts with exactly ``> **If OpenMapStack is installed:**``,
  at any indentation (the block runs over the following ``>`` lines), or
* a heading whose text starts with ``If OpenMapStack is installed:`` (the block
  runs to the next heading of the same or a higher level).

Outside those blocks, a file may point only to reference files that are
installed with the same skill: a pointer to another OpenMapStack reference, such
as `project-spec.md`, sends a standalone reader to a file it does not have.

The only other place a product name may appear is routing: the frontmatter
`description` and a ``## When the task expands`` section may name the two skills
that a larger task is handed to, and nothing else from the list below.

This is a lexical guard, not a reading of the text. It finds the names a project
rule has to use: the product's names, `project.yaml` and its top-level keys
(`project.sources`, …), the ids of the checks the CLI runs, the project layout's
`data/source/`, `data/derived/` and `data/overrides/`, and "the manifest" or "the
project file". A rule that assumes a project without any of these names, such as
"record it in the pipeline", passes; review still has to catch those.

One exception: in a SKILL.md ``## Caller layout`` section, a list item that
starts with "Never" may name `project.yaml` and the `data/` folders, because a
rule that forbids creating a project layout has to name it.

Run as a script to check another tree, for example an older release:
``python tests/test_standalone_specialists.py --skills-root <dir>/skills``.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import re
import sys
import unittest

REPO_ROOT = Path(__file__).resolve().parents[1]
SKILLS_ROOT = REPO_ROOT / "skills"
SPECIALISTS = ("spatial-sql", "geospatial-data-discovery", "osm-data-analysis")
SHORT_MARK = "> **If OpenMapStack is installed:**"
LONG_MARK = "If OpenMapStack is installed:"
ROUTING_HEADING = "## When the task expands"
HANDOFF_SKILLS = re.compile(r"open-map-stack|reproducible-gis-project")
PRODUCT_NAMES = r"(?i)open[ -]?map[ -]?stack|\bOMS\b|(?<![\w.-])project\.yaml\b|\bthe (?:project )?manifest\b|\bmanifest assumptions?\b|\bthe project file\b|(?<![\w./:-])data/(?:source|derived|overrides)/"
HEADING = re.compile(r"^(#{1,6}) (.*)$")
# A SKILL.md rule that forbids creating a project layout has to name it. Only in a
# list item that starts with "Never" in this section, and only these layout names,
# are allowed; product names stay flagged.
CALLER_LAYOUT_HEADING = "## Caller layout"
LAYOUT_NAMES = re.compile(r"(?<![\w.-])project\.yaml\b|(?<![\w./:-])data/(?:source|derived|overrides)/")
FORBIDDING_ITEM = re.compile(r"^[-*] Never\b")


def _product() -> re.Pattern[str]:
    """Product names, plus `project.<key>` for each top-level key of the project schema.

    Only the schema's own keys: `my-project.dataset.table` (BigQuery) or `project.qgz`
    are ordinary text.
    """
    schema = json.loads((REPO_ROOT / "openmapstack/schemas/project-v1.schema.json").read_text(encoding="utf-8"))
    keys = "|".join(sorted(map(re.escape, schema["properties"]), key=len, reverse=True))
    return re.compile(PRODUCT_NAMES + r"|(?<![\w.-])project\.(?:" + keys + r")\b")


def _check_ids() -> re.Pattern[str]:
    sys.path.insert(0, str(REPO_ROOT))
    from openmapstack.api import list_checks

    names = sorted((check.name for check in list_checks()), key=len, reverse=True)
    return re.compile(r"(?<![\w.])(?:" + "|".join(re.escape(name) for name in names) + r")(?![\w])")


def kept_lines(text: str) -> list[tuple[int, str, bool]]:
    """(line number, line, is routing) for every line outside a marked optional block."""
    lines = text.splitlines()
    kept: list[tuple[int, str, bool]] = []
    in_fence = in_quote = False
    skip_level = routing_level = None
    frontmatter = bool(lines) and lines[0] == "---"
    for number, line in enumerate(lines, start=1):
        if frontmatter:
            if number > 1 and line == "---":
                frontmatter = False
            kept.append((number, line, line.startswith("description:")))
            continue
        heading = None if in_fence else HEADING.match(line)
        if heading:
            level = len(heading.group(1))
            if skip_level is not None and level <= skip_level:
                skip_level = None
            if routing_level is not None and level <= routing_level:
                routing_level = None
            if skip_level is None and heading.group(2).startswith(LONG_MARK):
                skip_level = level
            if line == ROUTING_HEADING:
                routing_level = level
        if line.lstrip().startswith("```"):
            in_fence = not in_fence
        if in_quote and not line.lstrip().startswith(">"):
            in_quote = False
        if not in_quote and line.lstrip().startswith(SHORT_MARK):
            in_quote = True
        if skip_level is None and not in_quote:
            kept.append((number, line, routing_level is not None))
    return kept


def _forbidding_lines(text: str, heading: str) -> set[int]:
    """Line numbers of the list items that start with "Never" in the section at `heading`.

    An item is a top-level `- ` or `* ` line and its indented continuation lines,
    outside code fences.
    """
    level = len(heading) - len(heading.lstrip("#"))
    found: set[int] = set()
    in_fence = in_section = in_item = False
    for number, line in enumerate(text.splitlines(), start=1):
        if line.lstrip().startswith("```"):
            in_fence = not in_fence
            in_item = False
            continue
        if in_fence:
            continue
        match = HEADING.match(line)
        if match and len(match.group(1)) <= level:
            in_section = line == heading
            in_item = False
            continue
        if not in_section:
            continue
        if re.match(r"^[-*] ", line):
            in_item = bool(FORBIDDING_ITEM.match(line))
        elif not (line[:1].isspace() and line.strip()):
            in_item = False
        if in_item:
            found.add(number)
    return found


def _missing_reference(line: str, skills_root: Path, skill: str) -> str | None:
    """The first product reference file the line names that `skill` does not install."""
    product = {path.name for path in (skills_root / "open-map-stack/references").glob("*.md")}
    installed = {path.name for path in (skills_root / skill / "references").glob("*.md")}
    for name in re.findall(r"[\w-]+\.md\b", line):
        if name in product and name not in installed:
            return name
    return None


def installed_files(skills_root: Path, skill: str) -> list[Path]:
    return sorted(path for path in (skills_root / skill).rglob("*") if path.is_file() and path.suffix in {".md", ".yaml", ".yml"})


def violations(skills_root: Path = SKILLS_ROOT) -> list[str]:
    """`path:line: text` for every unmarked mention in a file installed with a specialist."""
    check_ids = _check_ids()
    product = _product()
    found = []
    for skill in SPECIALISTS:
        for path in installed_files(skills_root, skill):
            text = path.read_text(encoding="utf-8")
            caller_layout = (_forbidding_lines(text, CALLER_LAYOUT_HEADING)
                             if path == skills_root / skill / "SKILL.md" else set())
            for number, line, routing in kept_lines(text):
                rest = HANDOFF_SKILLS.sub("", line) if routing else line
                if number in caller_layout:
                    rest = LAYOUT_NAMES.sub("", rest)
                if (product.search(rest) or check_ids.search(rest) or HANDOFF_SKILLS.search(rest)
                        or _missing_reference(line, skills_root, skill)):
                    found.append(f"{path.relative_to(skills_root.parent)}:{number}: {line.strip()[:160]}")
    return found


def reduced_text(path: Path) -> str:
    """The file as a standalone reader sees it: marked optional blocks removed."""
    return "\n".join(line for _, line, _ in kept_lines(path.read_text(encoding="utf-8")))


class StandaloneSpecialistTests(unittest.TestCase):
    def test_no_unmarked_openmapstack_instruction_in_a_specialist_install(self) -> None:
        found = violations()
        self.assertEqual(found, [], "unmarked OpenMapStack mentions:\n" + "\n".join(found))

    def test_marked_blocks_are_recognised(self) -> None:
        text = "\n".join([
            "# Title", "Rule one.", "", "> **If OpenMapStack is installed:** run `openmapstack verify`.",
            "> It checks project.yaml.", "", "Rule two.", "1. A listed rule.", "",
            "   > **If OpenMapStack is installed:** `openmapstack source snapshot`", "   > writes project.yaml.", "",
            "2. The next listed rule.", "## If OpenMapStack is installed: the CLI path",
            "Run `openmapstack source discover project.yaml`.", "### Step", "openmapstack again", "## Next rule",
            "Rule three.", "```", "## not a heading inside a fence", "```", ROUTING_HEADING,
            "Hand off to `open-map-stack`.", "## After", "after"])
        kept = kept_lines(text)
        self.assertEqual([line for _, line, _ in kept if "openmapstack" in line or "project.yaml" in line], [])
        self.assertIn("Rule two.", [line for _, line, _ in kept])
        self.assertIn("2. The next listed rule.", [line for _, line, _ in kept])
        self.assertIn("Rule three.", [line for _, line, _ in kept])
        routing = [line for _, line, is_routing in kept if is_routing]
        self.assertEqual(routing, [ROUTING_HEADING, "Hand off to `open-map-stack`."])

    def test_a_new_unmarked_mention_fails_with_file_and_line(self) -> None:
        import shutil
        import tempfile

        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "skills"
            for skill in SPECIALISTS:
                shutil.copytree(SKILLS_ROOT / skill, root / skill)
            target = root / "spatial-sql/references/spatial-sql.md"
            lines = target.read_text(encoding="utf-8").splitlines()
            lines.insert(2, "Then run `openmapstack verify project.yaml`.")
            target.write_text("\n".join(lines) + "\n", encoding="utf-8")
            self.assertEqual(violations(root),
                             ["skills/spatial-sql/references/spatial-sql.md:3: Then run `openmapstack verify project.yaml`."])

    def test_a_caller_layout_section_may_name_the_layout_it_forbids(self) -> None:
        import tempfile

        def found(*body: str, file: str = "SKILL.md") -> list[str]:
            with tempfile.TemporaryDirectory() as temp:
                root = Path(temp) / "skills"
                (root / SPECIALISTS[0] / "references").mkdir(parents=True)
                (root / SPECIALISTS[0] / file).write_text(
                    "\n".join(["---", f"name: {SPECIALISTS[0]}", "description: \"A skill.\"", "---", "",
                               "# Skill", "", *body, "", "## Next", "Done."]) + "\n", encoding="utf-8")
                return violations(root)

        skill_md = f"skills/{SPECIALISTS[0]}/SKILL.md"
        rule = "- Never create project.yaml or data/source/."
        self.assertEqual(found(CALLER_LAYOUT_HEADING, rule), [])
        # A forbidding item may wrap; its continuation lines are part of it.
        self.assertEqual(found(CALLER_LAYOUT_HEADING, "- Never create a project layout: `project.yaml`,",
                               "  `data/source/` or `data/derived/`."), [])
        self.assertEqual(found(CALLER_LAYOUT_HEADING, "Then run openmapstack verify."),
                         [f"{skill_md}:9: Then run openmapstack verify."])
        self.assertEqual(found(CALLER_LAYOUT_HEADING, "- Never run openmapstack verify."),
                         [f"{skill_md}:9: - Never run openmapstack verify."])
        self.assertEqual(found("## Workflow", rule), [f"{skill_md}:9: {rule}"])
        self.assertEqual(found(CALLER_LAYOUT_HEADING, rule, "## Workflow", rule),
                         [f"{skill_md}:11: {rule}"])
        # An instruction to write the layout stays flagged inside the section.
        create = "Save the pinned extract in `data/source/` and record it in `project.yaml`."
        self.assertEqual(found(CALLER_LAYOUT_HEADING, rule, create), [f"{skill_md}:10: {create}"])
        self.assertEqual(found(CALLER_LAYOUT_HEADING, "- Create `project.yaml` for the run."),
                         [f"{skill_md}:9: - Create `project.yaml` for the run."])
        self.assertEqual(found(CALLER_LAYOUT_HEADING, rule, "", "Never mind; write `data/source/`."),
                         [f"{skill_md}:11: Never mind; write `data/source/`."])
        self.assertEqual(found(CALLER_LAYOUT_HEADING, rule, "- Write the pin to `data/source/`."),
                         [f"{skill_md}:10: - Write the pin to `data/source/`."])
        # Only a SKILL.md carries the rule; a reference keeps the full guard.
        self.assertEqual(found(CALLER_LAYOUT_HEADING, rule, file="references/notes.md"),
                         [f"skills/{SPECIALISTS[0]}/references/notes.md:9: {rule}"])

    def test_the_standalone_text_keeps_the_rules_that_were_lost_downstream(self) -> None:
        sql = " ".join(reduced_text(SKILLS_ROOT / "spatial-sql/references/spatial-sql.md").split())
        self.assertIn("From DuckDB 1.5.3, `geometry_always_xy` and `ST_SymDifference` are both available", sql)
        self.assertIn("set `geometry_always_xy = true` on **each connection**", sql)
        crs = " ".join(reduced_text(SKILLS_ROOT / "spatial-sql/references/formats-and-crs.md").split())
        self.assertIn("prefer **Cartesian GIS order `x,y`**", crs)

    def test_the_guard_matches_project_names_and_not_ordinary_text(self) -> None:
        product, check_ids = _product(), _check_ids()
        flagged = ["Record it in project.yaml.", "Set project.sources first.", "Write it to data/derived/.",
                   "Copy it under data/source/.", "Add it to the manifest.", "Declare the AOI in the project file.",
                   "Keep manifest assumptions.", "Run openmapstack verify.", "Ask OpenMapStack.", "`data/overrides/x.geojson`"]
        for line in flagged:
            with self.subTest(line=line):
                self.assertIsNotNone(product.search(line))
        ordinary = ["FROM `my-project.dataset.table`", "Open project.qgz in QGIS.", "dbt reads dbt_project.yml.", "project.yml",
                    "Sentinel-2 SAFE manifest.safe", "a STAC manifest", "the project's own data/source folder",
                    "s3://bucket/data/source/x.parquet", "my-project.sources.table"]
        for line in ordinary:
            with self.subTest(line=line):
                self.assertIsNone(product.search(line))
        self.assertIsNotNone(check_ids.search("the geodata.dataset_crs_is check"))
        self.assertIsNone(check_ids.search("the source.pin check"), "not a check id; see the module docstring")

    def test_a_pointer_to_a_reference_the_skill_does_not_install_fails(self) -> None:
        self.assertEqual(_missing_reference("See `project-spec.md` section 2.2.", SKILLS_ROOT, "spatial-sql"),
                         "project-spec.md")
        self.assertIsNone(_missing_reference("Read `references/spatial-sql.md`.", SKILLS_ROOT, "spatial-sql"))
        self.assertIsNone(_missing_reference("A catalog's own `AGENTS.md`.", SKILLS_ROOT, "spatial-sql"))

    def test_specialists_do_not_ship_the_project_integration_reference(self) -> None:
        for skill in SPECIALISTS:
            with self.subTest(skill=skill):
                self.assertFalse((SKILLS_ROOT / skill / "references/established-stack.md").exists())
                self.assertNotIn("established-stack.md", (SKILLS_ROOT / skill / "SKILL.md").read_text(encoding="utf-8"))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="List unmarked OpenMapStack mentions in the two specialist skills.")
    parser.add_argument("--skills-root", type=Path, default=SKILLS_ROOT)
    args = parser.parse_args(argv)
    found = violations(args.skills_root)
    for item in found:
        print(item)
    print(f"{len(found)} unmarked mention(s)")
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())
