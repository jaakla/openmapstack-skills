"""The accessibility-analysis skill (#325, record 0013).

It installs alone and next to open-map-stack with only its own payload: SKILL.md,
the agent card and the references that collection.json shares with it, copied
unchanged from the canonical files. Its SKILL.md stays thin: sibling skill
names appear only in the description and in `## When the task expands`, both
of which send engine-scale routing and transit to open-map-stack, the
workflow states the limits of a walking-access result, and no shipped text of
its own names an engine-scale router or a transit router. Those tools have no
registry entries and stay with the generalist. The worked example in
evals/fixtures/walking-access/example.yaml installs with the tested CLI, has an
unhinted prompt, matches the executed snippets and quotes the shipped limits.

This module needs no DuckDB. Only the executed example needs osmnx; it skips
without it, and CI runs it in .github/workflows/osm-network-tools.yml.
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
from tests.caller_layout import RULE_PHRASES
from tests.test_install_docs import command

try:
    import osmnx
except ImportError:  # the core test environment has no osmnx
    osmnx = None

ROOT = Path(__file__).resolve().parents[1]
NAME = "accessibility-analysis"
SKILL = ROOT / "skills" / NAME
REFERENCES = ("walking-access.md", "mobility-analysis.md", "data-sources.md", "formats-and-crs.md",
              "companion-skills.md")
ROUTING_HEADING = "## When the task expands"
RESPONSE_HEADING = "## Response format (bounded walking access)"
EUCLIDEAN_SENTENCE = "A Euclidean buffer is never reported as walking access."
# The always-loaded description carries the same rule (#338 delta review, item 4).
DESCRIPTION_EUCLIDEAN_SENTENCE = "A Euclidean buffer is never walking access."
TRANSIT_SENTENCE = ("The transit profiles, service calendars and GTFS rules in `references/mobility-analysis.md` "
                    "are outside this skill.")
# data-sources.md, shared whole, recommends OSM MCP servers for discovery, and they also offer routing
# (planner ruling on #338): the skill's own text keeps their routing out of scope.
SERVICE_ROUTING_SENTENCE = ("Routing offered by an MCP server or a hosted service is engine-scale routing and is "
                            "outside this skill, as any engine is.")
HANDOFF_SENTENCE = ("Destinations handed over from an OSM extraction keep their provenance record and tag filter: "
                    "do not decide the tags again.")
RESULT_LIMIT_SENTENCE = "A walking-access result holds only for its pinned extract, preset, speed and time limit."
# The walk filter keeps a cycleway only for the foot values in FOOT_ALLOWED, so it drops one with no foot tag
# (way 4008 of the fixture) or with foot=destination (tests/test_walking_access.py, PinnedNetworkTests): a limit
# of every result, stated with the others (#338 delta review, item 2; review of that delta, N3).
CYCLEWAY_SENTENCE = ("The walk filter keeps a cycleway only when its `foot` tag is yes, designated or permissive, "
                     "which understates access where walkers may use cycleways unless a sign forbids it.")
# Record 0013 files `ox.graph_from_place`, which downloads a live network from Overpass, as a method
# fault: data-sources.md, shared whole, still offers Overpass for ad-hoc queries, so the skill's own
# workflow rules it out for the network and the destinations of a reported result. Its "Overpass via
# Python" snippet saves the response and records a SHA-256; a saved response is still a query result,
# not a dated extract, so the sentence covers it too.
OVERPASS_SENTENCE = ("An Overpass response, live or saved, is not a pinned extract: never build the network or the "
                     "destinations of a reported result from one.")
# The same licence and credit links as osm-data-analysis's response format (#338 review, item 7).
SHIPPED_ATTRIBUTION = ("ODbL-1.0, https://opendatacommons.org/licenses/odbl/1-0/; "
                       "© OpenStreetMap contributors, https://www.openstreetmap.org/copyright")
# pandana's silent errors and the check the pandana block runs (#338 review, blocker 2), worded as what the
# check covers: a seeded sample of destinations, not every one (#338 delta review, item 1), and a difference
# up to TOLERANCE_S, not any difference (review of that delta, N1); only snapped points are routed (N2).
PANDANA_SENTENCES = ("Use pandana only through the pandana block in `references/walking-access.md`.",
                     "Its no-path length, its fill value and its snapping give wrong results without an error, so "
                     "the block checks pandana against networkx before the result is used: networkx recomputes "
                     "every snapped origin's walk to a sample of snapped destinations fixed by a seed, and the block "
                     "stops when the two disagree by more than its tolerance.",
                     "A fault confined to a destination outside the sample is not caught, so report the share of "
                     "snapped destinations checked with the result.")
# The promise the check does not keep (#338 delta review, item 1).
REFUTED_PANDANA_PROMISE = "never report a pandana result that was not checked against networkx"
# The block accepts a difference up to TOLERANCE_S, so "any disagreement" promises more than it checks (N1).
REFUTED_ANY_DISAGREEMENT = "stops on any disagreement"
# The response format reports the checked share beside the result; the pandana block records it under `router`.
ROUTER_CHECK_LINE = ("- Router check: <pandana only: networkx on k of n snapped destinations, every snapped origin; "
                     "tolerance and seed; from the provenance record's router>")
# Each task the skill refuses and hands to the generalist (record 0013, Refusals).
REFUSED = ("Engine-scale routing", "transit", "population-raster weighting", "GPS trajectories and privacy",
           "hosted routing", "spatial ML", "any full project, delivery or multi-method task")
# The one sentence in the description and the one in the routing section that name engine-scale
# routing or transit: both send them, with the other refused tasks, to the generalist.
GENERALIST_ROUTE = {
    "description": ("Route engine-scale routing, transit, population-raster weighting, GPS trajectories and "
                    "privacy, hosted routing, spatial ML, or a full project, delivery or multi-method task to "
                    "open-map-stack."),
    ROUTING_HEADING: ("Engine-scale routing, transit, population-raster weighting, GPS trajectories and privacy, "
                      "hosted routing, spatial ML, and any full project, delivery or multi-method task belong "
                      "with `open-map-stack`."),
}
ENGINE_OR_TRANSIT = re.compile(r"(?i)engine-scale|transit")
# Engine-scale and transit routers, DuckDB plain-graph routing (record 0013), and hosted distance-matrix,
# isochrone and routing APIs (#338 review, item 8): no registry entries, so the skill's own text names none
# of them. A distance matrix or an isochrone as such is a result, not a service: only the API, service or
# endpoint is matched, so an origin-destination matrix built with networkx stays nameable.
ENGINES = re.compile(r"(?i)valhalla|osrm|graphhopper|openrouteservice|\bors\b|pgrouting|\bpgr_|r5py|\br5\b|conveyal"
                     r"|plain[- ]graph|open[- ]?trip[- ]?planner|\botp\d*\b|brouter|traveltime"
                     r"|isochrones?[- ](?:api|service|endpoint)|isoline"
                     r"|distance[- ]?matrix[- ](?:api|service|endpoint)|routes?[- ]?matrix|mapbox[- ]matrix"
                     r"|matrix[- ](?:api|service|routing)|routes?[- ]api")
# The shipped files this skill owns or shares only with walking access. data-sources.md and
# formats-and-crs.md are shared whole with other skills and are not checked here.
ENGINE_FREE = ("SKILL.md", "agents/openai.yaml", "references/walking-access.md", "references/mobility-analysis.md")
EXAMPLE = ROOT / "evals/fixtures/walking-access/example.yaml"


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


def sentences(text: str) -> list[str]:
    """The sentences of ``text``, whitespace normalized, split after each full stop."""
    return re.split(r"(?<=\.)\s+", " ".join(text.split()))


def engine_names(texts: dict[str, str]) -> list[str]:
    """`file:line: match` for each engine-scale or transit router named in ``texts``."""
    return [f"{where}:{number}: {match.group(0)}"
            for where, text in texts.items()
            for number, line in enumerate(text.splitlines(), start=1)
            for match in ENGINES.finditer(line)]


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
        self.assertEqual(sorted(skill["name"] for skill in manifest["skills"]), [NAME, "open-map-stack"])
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
        self.description = yaml.safe_load(self.text.split("---", 2)[1])["description"]

    def test_version_equals_the_collection(self) -> None:
        front = yaml.safe_load(self.text.split("---", 2)[1])
        self.assertEqual(front["name"], NAME)
        self.assertEqual(front["metadata"]["version"], collection()["version"])

    def test_sibling_names_appear_only_in_the_description_and_the_routing_section(self) -> None:
        siblings = {skill["name"] for skill in collection()["skills"]} - {NAME}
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
        for name in ("geospatial-data-discovery", "spatial-sql", "osm-data-analysis", "open-map-stack"):
            with self.subTest(skill=name):
                self.assertIn(f"`{name}`", routing)
        self.assertIn("never installed automatically", routing)
        self.assertIn("For optional product expertise, read `references/companion-skills.md`.", routing)

    def test_the_osm_handoff_names_a_fallback(self) -> None:
        # The description is always loaded: it must not send an agent to a skill that may be absent.
        self.assertIn("osm-data-analysis when it is installed or else to open-map-stack", self.description)
        self.assertIn("`osm-data-analysis` when it is installed, or else with `open-map-stack`",
                      flat(self.sections[ROUTING_HEADING]))

    def test_the_routing_section_lists_every_refused_task(self) -> None:
        routing = flat(self.sections[ROUTING_HEADING])
        missing = [item for item in REFUSED if item not in routing]
        self.assertEqual(missing, [], "a refused task is not handed to open-map-stack")
        self.assertIn("multi-method task belong with `open-map-stack`", routing)

    def test_engine_scale_routing_and_transit_go_only_to_the_generalist(self) -> None:
        # The description is always loaded and the routing section is read on a hand-off: in both, the only
        # sentence that names engine-scale routing or transit sends them to open-map-stack.
        for where, text in (("description", self.description), (ROUTING_HEADING, flat(self.sections[ROUTING_HEADING]))):
            with self.subTest(where=where):
                naming = [sentence for sentence in sentences(text) if ENGINE_OR_TRANSIT.search(sentence)]
                self.assertEqual(naming, [GENERALIST_ROUTE[where]])

    def test_the_workflow_states_the_method_and_its_limits(self) -> None:
        workflow = flat(self.sections["## Workflow"])
        for sentence in (EUCLIDEAN_SENTENCE, TRANSIT_SENTENCE, SERVICE_ROUTING_SENTENCE, HANDOFF_SENTENCE,
                         RESULT_LIMIT_SENTENCE, CYCLEWAY_SENTENCE, OVERPASS_SENTENCE, *PANDANA_SENTENCES):
            with self.subTest(sentence=sentence):
                self.assertIn(sentence, workflow)

    def test_the_description_states_the_euclidean_rule(self) -> None:
        self.assertIn(DESCRIPTION_EUCLIDEAN_SENTENCE, sentences(self.description))

    def test_the_response_format_states_the_auditable_values(self) -> None:
        # Record 0013: an accessibility result states the preset, speeds, time limit,
        # reachable fraction and unsnapped count.
        response = flat(self.sections[RESPONSE_HEADING])
        for needle in ("Preset, speed & time limit", "walking speed", "time limit",
                       "reachable fraction = covered/snapped", "unsnapped count", "maximum distance",
                       "unreachable and beyond-limit destinations",
                       "router: networkx or pandana",
                       "snapping is a straight line that can cross a river, railway or fence",
                       "a cycleway is kept only when its foot tag is yes, designated or permissive "
                       "(walk filter in the provenance record)"):
            with self.subTest(needle=needle):
                self.assertIn(needle, response)

    def test_the_response_format_reports_the_checked_share(self) -> None:
        lines = [line for _, line in self.sections[RESPONSE_HEADING]]
        self.assertIn(ROUTER_CHECK_LINE, lines)
        self.assertFalse(REFUTED_PANDANA_PROMISE in " ".join(self.text.split()).casefold(),
                         "SKILL.md promises more than the pandana check covers")
        self.assertFalse(REFUTED_ANY_DISAGREEMENT in " ".join(self.text.split()).casefold(),
                         "SKILL.md says the pandana check stops on any disagreement; it allows TOLERANCE_S")

    def test_the_response_format_carries_the_licence_and_credit_urls(self) -> None:
        self.assertIn(f"- Provenance & attribution: <provenance record path; {SHIPPED_ATTRIBUTION}>",
                      flat(self.sections[RESPONSE_HEADING]))

    def test_the_caller_layout_rule_ships(self) -> None:
        rule = flat(self.sections["## Caller layout"])
        for needle in ("into one new directory that you name in the answer",
                       "Keep the provenance record there, with every input you download.",
                       "Read an input that already exists where it is, and record its path and SHA-256.",
                       # Record 0013 routes walking access over PostGIS tables here: a table has no path
                       # and no SHA-256 of its own, so the rows read are kept and hashed instead.
                       "Read a database table with a plain query of its rows, and keep the rows read with the "
                       "provenance record, as an input you download. Record the database, the table, the query, "
                       "the row count and the SHA-256 of the kept copy; never record a password.",
                       "Run snippets with that directory as the working directory.",
                       "Keep tool caches inside it or outside the user's repository",
                       "Never change, move or delete an existing file.",
                       "`project.yaml`, `data/source/`, `data/derived/`, `data/overrides/`, `runs/`, `validation/`, "
                       "a dashboard or a QGIS project",
                       "Never edit dependency files, lockfiles, `.gitignore` or CI configuration.",
                       "For a bounded request, this rule wins over any project workflow."):
            with self.subTest(needle=needle):
                self.assertIn(needle, rule)
        normalized = rule.casefold()
        missing = [phrase for phrase in RULE_PHRASES if " ".join(phrase.split()).casefold() not in normalized]
        self.assertEqual(missing, [], "the caller-layout section misses a rule phrase of tests/caller_layout.py")

    def test_no_engine_scale_or_transit_router_is_named(self) -> None:
        texts = {name: (SKILL / name).read_text(encoding="utf-8") for name in ENGINE_FREE}
        self.assertEqual(engine_names(texts), [], "the skill names a router that has no registry entry")


def normalized(text: str) -> str:
    return " ".join(text.split())


class ExampleTests(unittest.TestCase):
    """The worked example: install command, unhinted prompt, executed result and shipped limits."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.example = yaml.safe_load(EXAMPLE.read_text(encoding="utf-8"))

    def test_the_example_names_this_skill_and_its_fixtures(self) -> None:
        self.assertEqual(self.example["skill"], NAME)
        for name in (self.example["fixture"], *self.example["inputs"]):
            with self.subTest(file=name):
                self.assertTrue((EXAMPLE.parent / name).is_file(), name)

    def test_no_output_takes_an_input_name(self) -> None:
        # An input kept in the output directory would be written over and its recorded SHA-256 go stale.
        self.assertEqual(sorted(set(self.example["outputs"]) & set(self.example["inputs"])), [])
        self.assertIn("destinations-access.geojson", flat(sections((SKILL / "SKILL.md").read_text(
            encoding="utf-8"))[RESPONSE_HEADING]))

    def test_install_uses_the_tested_cli(self) -> None:
        self.assertEqual(self.example["install"], command(NAME, "codex"))

    def test_the_prompt_is_unhinted(self) -> None:
        prompt = self.example["prompt"].casefold()
        hints = [skill["name"] for skill in collection()["skills"]]
        hints += [NAME, "SKILL.md", ".agents/skills"]
        found = [hint for hint in hints if hint.casefold() in prompt]
        self.assertEqual(found, [], "the prompt names a skill or its install path")

    @unittest.skipUnless(osmnx, "osmnx is not installed: run in the OSM network venv (osm-network-tools.yml)")
    def test_the_executed_snippets_give_the_expected_result(self) -> None:
        from tests.test_walking_access import FIXTURE, run_shipped_snippets

        self.assertEqual(self.example["fixture"], FIXTURE.name)
        text = (SKILL / "references/walking-access.md").read_text(encoding="utf-8")
        with tempfile.TemporaryDirectory() as temp:
            # The caller repository holds the inputs; the snippets run in a new directory inside it.
            repository = Path(temp)
            for name in self.example["inputs"]:
                shutil.copyfile(EXAMPLE.parent / name, repository / name)
            out = repository / self.example["output_directory"]
            namespace = run_shipped_snippets(out, text=text, substitutions=self.example["substitutions"])
            self.assertEqual(sorted(path.name for path in out.iterdir()), sorted([*self.example["outputs"], "cache"]))
            # The overwrite guard checks the names the block writes, and they are the example's outputs.
            self.assertEqual(sorted(namespace["outputs"].values()), sorted(self.example["outputs"]))
            provenance = json.loads((out / "provenance.json").read_text(encoding="utf-8"))
            destinations = json.loads((out / "destinations-access.geojson").read_text(encoding="utf-8"))["features"]

        def with_status(status: str) -> list[str]:
            return sorted(feature["properties"]["id"] for feature in destinations
                          if feature["properties"]["status"] == status)

        executed = {key: provenance[key] for key in (
            "origins", "snapped", "unsnapped", "covered", "reachable_fraction", "preset", "walking_speed_kmh",
            "time_limit_min", "extract_date", "license", "attribution")}
        executed["unreachable_destinations"] = with_status("unreachable")
        executed["beyond_limit_destinations"] = with_status("beyond_limit")
        executed["unsnapped_destinations"] = with_status("unsnapped")
        self.assertEqual(set(executed), set(self.example["expected"]))
        for key, expected in self.example["expected"].items():
            with self.subTest(expected=key):
                message = f"executed {key} is {executed[key]!r}"
                if isinstance(expected, float):
                    self.assertAlmostEqual(executed[key], expected, places=4, msg=message)
                else:
                    self.assertEqual(executed[key], expected, message)

    def test_the_readme_shows_the_example(self) -> None:
        # The user-facing copy: a bullet under "Try these prompts" with the same prompt, route and limit.
        text = (ROOT / "README.md").read_text(encoding="utf-8")
        section = text.split("## Try these prompts", 1)[1].split("\n## ", 1)[0]
        bullets = [line for line in section.splitlines() if f"`{NAME}`" in line]
        self.assertEqual(len(bullets), 1, bullets)
        bullet = normalized(bullets[0])
        self.assertIn(f'*"{normalized(self.example["prompt"])}"*', bullet)
        for needle in (f"routes to `{NAME}`", "builds the walk network from the pinned extract",
                       "as unreachable although it is close in a straight line", "counts the home it cannot place",
                       "preset, walking speed, time limit, reachable fraction and unsnapped count",
                       "one new folder", "without project files", "The result holds only for that extract."):
            with self.subTest(needle=needle):
                self.assertIn(needle, bullet)

    def test_every_limitation_is_shipped_text(self) -> None:
        shipped = normalized((SKILL / "SKILL.md").read_text(encoding="utf-8") + "\n"
                             + (SKILL / "references/walking-access.md").read_text(encoding="utf-8"))
        self.assertTrue(self.example["limitations"])
        for limitation in self.example["limitations"]:
            with self.subTest(limitation=limitation):
                self.assertIn(normalized(limitation), shipped,
                              f"not in the shipped SKILL.md or walking-access.md: {limitation}")


class EngineCheckTests(unittest.TestCase):
    def test_the_engine_check_reports_file_line_and_name(self) -> None:
        self.assertEqual(engine_names({"SKILL.md": "a\nUse Valhalla or r5py.\n"}),
                         ["SKILL.md:2: Valhalla", "SKILL.md:2: r5py"])

    def test_the_engine_check_names_plain_graph_routing(self) -> None:
        self.assertEqual(engine_names({"SKILL.md": "Use DuckDB plain-graph routing or a plain graph.\n"}),
                         ["SKILL.md:1: plain-graph", "SKILL.md:1: plain graph"])

    def test_the_engine_check_names_trip_planners_and_matrix_apis(self) -> None:
        text = ("Use OpenTripPlanner, an OTP server or BRouter.\n"
                "Call a distance-matrix API, the Google Distance Matrix API or the Mapbox Matrix API.\n"
                "A routing matrix service, a hosted matrix API or computeRouteMatrix.\n")
        self.assertEqual(engine_names({"SKILL.md": text}),
                         ["SKILL.md:1: OpenTripPlanner", "SKILL.md:1: OTP", "SKILL.md:1: BRouter",
                          "SKILL.md:2: distance-matrix API", "SKILL.md:2: Distance Matrix API",
                          "SKILL.md:2: Mapbox Matrix",
                          "SKILL.md:3: matrix service", "SKILL.md:3: matrix API", "SKILL.md:3: RouteMatrix"])

    def test_the_engine_check_names_hosted_isochrone_and_routing_apis(self) -> None:
        # The phrases the round-2 review passed through the check unflagged (#338 review, round 2).
        phrases = {"Open-Trip-Planner": "Open-Trip-Planner", "OTP2": "OTP2",
                   "the Mapbox Isochrone API": "Isochrone API", "the TravelTime API": "TravelTime",
                   "the ORS isochrones endpoint": "ORS", "Geoapify isoline API": "isoline",
                   "the Google Routes API": "Routes API", "the HERE Matrix Routing API": "Matrix Routing",
                   "R5": "R5", "Conveyal": "Conveyal", "pgr_dijkstra": "pgr_"}
        for phrase, first in phrases.items():
            with self.subTest(phrase=phrase):
                found = engine_names({"SKILL.md": f"Use {phrase}.\n"})
                self.assertTrue(found, f"{phrase!r} passes the engine check")
                self.assertEqual(found[0], f"SKILL.md:1: {first}")

    def test_the_engine_check_leaves_words_that_contain_otp_alone(self) -> None:
        self.assertEqual(engine_names({"SKILL.md": "A footpath, hotpot or OTPx is not a router.\n"}), [])

    def test_the_engine_check_leaves_in_scope_results_alone(self) -> None:
        # A matrix or an isochrone the skill computes itself is not a hosted service.
        text = ("Build an origin-destination distance matrix with networkx.\n"
                "Use it for probabilistic isochrones.\n"
                "Doors, colours and R50 are not routers.\n")
        self.assertEqual(engine_names({"SKILL.md": text}), [])


if __name__ == "__main__":
    unittest.main()
