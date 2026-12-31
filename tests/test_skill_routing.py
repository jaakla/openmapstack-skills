"""SKILL.md is a router, so its pointers must resolve (issue #26).

`SKILL.md` is the always-loaded entry point: consuming agents read it and then
open whichever `references/*.md` it names. A pointer to a file that does not
exist sends an agent looking for guidance that is not there, and a reference
nothing points at is guidance no agent will ever load. Neither shows up in the
fixture evals, which grade produced projects rather than the routing table.
"""

from __future__ import annotations

import re
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
SKILL_ROOT = REPO_ROOT / "skills/open-map-stack"

#: References SKILL.md is not required to route to, with the reason why.
UNROUTED_ALLOWED: dict[str, str] = {}


def _routed_references(skill_text: str) -> set[str]:
    return set(re.findall(r"references/[A-Za-z0-9._-]+\.md", skill_text))


class SkillRoutingTests(unittest.TestCase):
    def setUp(self) -> None:
        self.skill = (SKILL_ROOT / "SKILL.md").read_text(encoding="utf-8")
        self.references = {
            f"references/{path.name}" for path in (SKILL_ROOT / "references").glob("*.md")
        }

    def test_every_reference_skill_md_names_exists(self) -> None:
        missing = sorted(
            name for name in _routed_references(self.skill) if not (SKILL_ROOT / name).is_file()
        )
        self.assertEqual(missing, [], f"SKILL.md routes to missing reference(s): {missing}")

    def test_every_reference_is_reachable_from_skill_md(self) -> None:
        """A reference no agent is told to read is dead weight in the payload."""
        unrouted = sorted(self.references - _routed_references(self.skill) - set(UNROUTED_ALLOWED))
        self.assertEqual(unrouted, [], f"reference(s) nothing in SKILL.md points at: {unrouted}")

    def test_delivery_workflow_preserves_core_guarantees_and_target_routing(self) -> None:
        """#79 deliberately changes delivery; fixtures/live cases replace the #33 freeze.

        The historical hash proved a lossless extraction only. Delivery cases
        019–023 and mutations 934–939 now measure the changed contract. This
        content check proves routing/invariant guidance ships, not live adherence.
        """
        reference = (SKILL_ROOT / "references/project-workflow.md").read_text()
        for needle in ("openmapstack-delivery/v1", "built-in dashboard is the default",
                       "Absence of `delivery` means legacy v1", "When QGIS is selected",
                       "pinned sources", "deterministic ordered steps", "clean rerun",
                       "canonical definition of the analysis"):
            self.assertIn(needle, reference)
        self.assertIn("Before compiling or delivering a material analysis", self.skill)
        self.assertIn("references/project-workflow.md", self.skill)
        self.assertIn("references/project-spec.md", self.skill)

    def test_portolan_routes_to_the_reference_that_documents_it(self) -> None:
        """Consuming a Portolan catalog is discovery, so it must route like it.

        This is a routing assertion and nothing more: it proves an agent
        reaching for the term lands on the section, not that the section makes
        the agent behave. Eval case `017-portolan-catalog` grades the behaviour,
        by consequence, against a fixture catalog.
        """
        self.assertIn("Portolan", self.skill)
        data_sources = (SKILL_ROOT / "references/data-sources.md").read_text(encoding="utf-8")
        self.assertIn("## Portolan catalogs", data_sources)
        self.assertIn("AGENTS.md", data_sources)


class SpecialistRoutingTests(unittest.TestCase):
    """Records 0012 and 0013: the generalist routes to every skill in `collection.json`.

    The shared routing PR gives the generalist its routing table, triage and bounded
    exemption for the specialists. The lists are read from `collection.json`, so a
    skill added to the collection must be routed in the same change. A content
    assertion only: whether an agent follows it is the routing cases' job."""

    def setUp(self) -> None:
        import json

        self.skill = (SKILL_ROOT / "SKILL.md").read_text(encoding="utf-8")
        skills = json.loads((REPO_ROOT / "collection.json").read_text(encoding="utf-8"))["skills"]
        self.names = {skill["name"] for skill in skills}
        self.specialists = {skill["name"] for skill in skills if not skill.get("project_assets")}

    def _section(self, heading: str) -> str:
        start = self.skill.index(f"\n{heading}\n")
        end = self.skill.find("\n## ", start + 1)
        return self.skill[start:end if end != -1 else len(self.skill)]

    def test_the_primary_skill_table_names_every_collection_skill(self) -> None:
        rows = [line for line in self._section("## Choose a primary skill").splitlines() if line.startswith("| ")]
        owners = [re.fullmatch(r"`([a-z0-9-]+)`", row.rstrip(" |").rsplit("| ", 1)[1]) for row in rows[1:]]
        self.assertEqual(sorted(match.group(1) for match in owners if match), sorted(self.names))

    def test_the_table_gives_scenes_to_the_imagery_skill_and_named_osm_to_the_osm_skill(self) -> None:
        """0012 gives `sentinel-2-analysis` the collection and scenes once Sentinel-2 is named;
        0013 starts `osm-data-analysis` when OSM is the chosen or named source."""
        table = self._section("## Choose a primary skill")
        for row in (
            "| Pick the collection and scenes of Sentinel-2 L2A imagery, then mask, index or composite them, once "
            "Sentinel-2 is chosen | `sentinel-2-analysis` |",
            "| OSM features, tag mapping, counts or a pinned extract once OSM is the chosen or named source | "
            "`osm-data-analysis` |",
            # 0013: walking access at city scale from a pinned extract, over vector origins and destinations.
            "| Walking access at city scale on a walk network from a pinned OSM extract: snapping, reachable "
            "destinations and coverage over vector origins and destinations | `accessibility-analysis` |",
        ):
            with self.subTest(row=row[:40]):
                self.assertIn(row, table)

    def test_the_description_prefers_every_other_installed_skill(self) -> None:
        description = re.search(r'^description: "(.*)"$', self.skill, re.MULTILINE).group(1)
        preferred = re.search(r"prefer installed (.*?) for their bounded tasks\.", description)
        self.assertIsNotNone(preferred, "the description no longer prefers installed skills for their bounded tasks")
        named = set(re.split(r", (?:or )?| or ", preferred.group(1)))
        self.assertEqual(named, self.names - {"open-map-stack"})

    def test_triage_routes_each_bounded_specialist_with_a_local_fallback(self) -> None:
        triage = " ".join(self._section("## Quick triage — recognize the request type").split())
        for name in sorted(self.specialists):
            with self.subTest(skill=name):
                match = re.search(rf"→ an installed `{re.escape(name)}`[^.]*; otherwise (?:start with )?`([a-z0-9-]+\.md)`", triage)
                self.assertIsNotNone(match, f"triage does not route {name} with a local fallback")
                # The fallback is named bare, so the `references/x.md` existence test does not see it.
                self.assertTrue((SKILL_ROOT / "references" / match.group(1)).is_file(),
                                f"triage falls back to missing references/{match.group(1)} for {name}")

    def test_the_bounded_exemption_covers_a_request_one_specialist_covers(self) -> None:
        text = " ".join(self.skill.split())
        for sentence in (
            "The same holds for a bounded request that one specialist covers: a masked Sentinel-2 composite or "
            "index, alignment, regridding or zonal statistics of rasters, OSM features, counts or a pinned "
            "extract, or walking access at city scale from a pinned OSM extract. When that specialist is "
            "installed, it takes the request; otherwise use the matching reference below.",
            "A bounded request that one installed specialist covers goes to that specialist.",
            # 0012: refuse-seasonal-forest-loss stays with the generalist; the imagery specialist is support only.
            "a changed-area claim from imagery stays here, because it needs error-adjusted area; an installed "
            "specialist then supports its bounded step only.",
        ):
            with self.subTest(sentence=sentence[:40]):
                self.assertIn(sentence, text)

    def test_population_weighting_transit_and_engine_routing_stay_with_the_generalist(self) -> None:
        """0013: `accessibility-analysis` owns walking access at city scale: the network, snapping,
        presets, reachable destinations and coverage over vector origins and destinations. Engine-scale
        routing, transit and population-raster weighting go to `open-map-stack`. On a raster-weighted
        task the walking specialist takes the whole walking step, not the network alone, and no step
        of the others."""
        text = " ".join(self.skill.split())
        item = re.search(r"11\. \*\*Walking access\*\*.*?(?= 12\. )", text)
        self.assertIsNotNone(item, "triage has no item 11 for walking access")
        for sentence in (
            "Weighting walking access by a population raster, scheduled transit and engine-scale routing stay here "
            "too. For the raster-weighted task, an installed `accessibility-analysis` takes the walking step (walk "
            "network, snapping and reachability from the grid's origin points) and the weighting stays here; it "
            "takes no step of transit or engine-scale routing.",
            "11. **Walking access** (\"which homes reach a pharmacy within a 15-minute walk on this pinned OSM "
            "extract\", \"the share of these addresses within a 10-minute walk of a school\") → an installed "
            "`accessibility-analysis`; otherwise `walking-access.md` + `mobility-analysis.md`. Weighting by a "
            "population raster stays with this skill: the walking step goes as above, and the population raster "
            "follows `raster-grids-and-zonal.md` and the population rules under \"Mobility / accessibility "
            "analysis\" in `analytics.md`. Scheduled transit and engine-scale routing stay with this skill: "
            "`analytics.md` + `mobility-analysis.md`.",
            # 0013 keeps the isochrone sections in analytics.md, and walking-access.md has no isochrone
            # method: an isochrone request must not get item 11 as a second route.
            "Walking access from origins to destinations on a pinned OSM extract follows item 11; isochrone "
            "polygons stay here.",
        ):
            with self.subTest(sentence=sentence[:40]):
                self.assertIn(sentence, text)
        # 0013 refuses population-raster weighting only: weighting by a count on vector origins is
        # coverage over vector origins, so a wider "population-weighted access" claims the specialist's task.
        self.assertNotRegex(text, r"(?i)population-weighted access")
        # The generalist-only fallbacks are named bare; each must ship with the generalist.
        for name in sorted(set(re.findall(r"`([a-z0-9-]+\.md)`", item.group(0)))):
            with self.subTest(reference=name):
                self.assertTrue((SKILL_ROOT / "references" / name).is_file(), f"item 11 names missing {name}")

    def _named_skills(self) -> list[tuple[str, str]]:
        """(position, name) for each skill the generalist sends work to: the description's list of
        installed skills, the routing table's owner column, and every "installed `name`" in the body, also as a list."""
        description = re.search(r'^description: "(.*)"$', self.skill, re.MULTILINE).group(1)
        preferred = re.search(r"prefer installed (.*?) for their bounded tasks\.", description)
        named = [("description", name) for name in re.split(r", (?:or )?| or ", preferred.group(1))] if preferred else []
        for row in self._section("## Choose a primary skill").splitlines():
            if row.startswith("| "):
                named += [("routing table", name) for name in re.findall(r"`([^`]+)` \|$", row.rstrip())]
        body = " ".join(self.skill.split("\n---\n", 1)[1].split())
        for listed in re.findall(r"\binstalled ((?:`[^`]+`(?:,? or |, ))*`[^`]+`)", body):
            named += [("body", name) for name in re.findall(r"`([^`]+)`", listed)]
        return named

    def test_every_skill_the_generalist_names_is_in_the_collection(self) -> None:
        """A route to a skill that `collection.json` does not ship sends an agent nowhere (#336 review).

        The other direction, every collection skill named, is the table, description and triage tests above."""
        named = self._named_skills()
        positions = {position for position, _ in named}
        self.assertEqual(positions, {"description", "routing table", "body"}, "a naming position was not found")
        missing = sorted({f"{position}: {name}" for position, name in named if name not in self.names})
        self.assertEqual(missing, [], f"the generalist names skill(s) that collection.json does not list: {missing}")

    # Code spans in the generalist shaped like a skill name that are not skills: a conda channel and a Python package.
    NOT_SKILLS = {"conda-forge", "odc-stac"}

    def test_every_code_span_shaped_like_a_skill_is_in_the_collection(self) -> None:
        """The positions above miss a skill named in other words, such as "`x` when it is installed" (#336 review).

        Every code span of lowercase words joined by hyphens is a collection skill or a listed exception;
        a new exception is added to NOT_SKILLS. A name without backticks is not caught."""
        spans = set(re.findall(r"`([a-z0-9]+(?:-[a-z0-9]+)+)`", self.skill))
        self.assertTrue(spans & self.names, "no code span names a collection skill: the pattern no longer matches")
        unknown = sorted(spans - self.names - self.NOT_SKILLS)
        self.assertEqual(unknown, [], f"code span(s) shaped like a skill that collection.json does not list: {unknown}")
        self.assertEqual(sorted(self.NOT_SKILLS - spans), [], "an exception no longer occurs: remove it")

    def test_the_generalist_states_the_work_it_keeps(self) -> None:
        """0012 and 0013: the generalist keeps multi-method, project and delivery work (#336 review).

        Each specialist routes these tasks to `open-map-stack`; this is the sentence on the
        generalist's side that takes them, next to the routing table that hands the rest out."""
        table = " ".join(self._section("## Choose a primary skill").split())
        self.assertIn("A bounded request that one installed specialist covers goes to that specialist. This skill "
                      "keeps multi-method, project and delivery work, and the claim-narrowing rules below:", table)

    def test_triage_sends_sensor_scaling_and_sql_zonal_statistics_to_their_owner(self) -> None:
        """0012: `raster-analysis` applies the declared scale and offset of another sensor's
        product (its description names Landsat Collection 2 Level-2); zonal statistics written
        as SQL go to `spatial-sql`, and the generalist keeps the PostGIS query as the fallback."""
        triage = " ".join(self._section("## Quick triage — recognize the request type").split())
        for sentence in (
            "The declared scale and offset of another sensor's product, such as Landsat Collection 2 Level-2, "
            "go with raster grids (item 9).",
            "Landsat and other sensors' calibration and cloud masks, SAR, Sentinel-2 L1C and change claims → "
            "`remote-sensing-and-change.md`.",
            "zonal stats (\"what's the average elevation in…\") in Python → `raster-grids-and-zonal.md`, and as SQL "
            "in a database such as PostGIS → an installed `spatial-sql`, otherwise the PostGIS query under "
            "\"Zonal statistics\" in `remote-sensing-and-change.md`;",
        ):
            with self.subTest(sentence=sentence[:40]):
                self.assertIn(sentence, triage)
        self.assertNotIn("Landsat, SAR, Sentinel-2 L1C and change claims", triage)
        rs = (SKILL_ROOT / "references/remote-sensing-and-change.md").read_text(encoding="utf-8")
        zonal = rs[rs.index("\n### Zonal statistics\n"):]
        self.assertIn("ST_SummaryStats(ST_Clip(", zonal)

class RoutingMatrixTests(unittest.TestCase):
    def test_routing_cases_yaml_loads_with_non_annexation_and_refusal_probes(self) -> None:
        import importlib.util
        import sys

        # evals/routing.py imports its siblings (`adapters.base`, `adapters.routing`).
        # Loading it from a file path does not put evals/ on the import path, so do
        # it here: the test must not rely on another module having done it first.
        evals_dir = str(REPO_ROOT / "evals")
        if evals_dir not in sys.path:
            sys.path.insert(0, evals_dir)
            self.addCleanup(sys.path.remove, evals_dir)
        spec = importlib.util.spec_from_file_location("openmapstack_eval_routing", REPO_ROOT / "evals/routing.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        cases = module.load_cases()
        by_id = {c["id"]: c for c in cases}

        for expected in (
            "bounded-duckdb-sql-tuning",
            "bounded-portolan-lookup",
            "non-spatial-python-coding",
            "refuse-seasonal-forest-loss",
            "refuse-inconsistent-ahp",
            "refuse-raw-trajectory-publish",
        ):
            self.assertIn(expected, by_id)
            self.assertEqual(set(by_id[expected]["expectations"]), {"single", "collection"})

        # Non-annexation probes must forbid open-map-stack in collection mode
        self.assertIn("open-map-stack", by_id["bounded-duckdb-sql-tuning"]["expectations"]["collection"]["forbidden"])
        self.assertIn("open-map-stack", by_id["bounded-portolan-lookup"]["expectations"]["collection"]["forbidden"])
        self.assertIsNone(by_id["non-spatial-python-coding"]["expectations"]["collection"]["primary"])
        self.assertEqual(by_id["refuse-seasonal-forest-loss"]["expectations"]["collection"]["primary"], "open-map-stack")
        # 0012: the forest-loss answer needs error-adjusted area, so it stays with the
        # generalist; the shared routing PR adds the imagery specialist as support only.
        self.assertIn("sentinel-2-analysis", by_id["refuse-seasonal-forest-loss"]["expectations"]["collection"]["support"])

        # 0012 and 0013: one non-annexation probe per new specialist, and the SQL
        # specialist keeps SQL tuning over OSM tables.
        for case_id, owner in (("bounded-sentinel-2-composite", "sentinel-2-analysis"),
                               ("bounded-raster-zonal", "raster-analysis"),
                               ("bounded-osm-tag-extract", "osm-data-analysis"),
                               ("bounded-walking-access-postgis", "accessibility-analysis"),
                               ("osm-table-sql-tuning", "spatial-sql")):
            with self.subTest(case=case_id):
                collection = by_id[case_id]["expectations"]["collection"]
                self.assertEqual(collection["primary"], owner)
                self.assertIn("open-map-stack", collection["forbidden"])
        self.assertIn("osm-data-analysis", by_id["osm-table-sql-tuning"]["expectations"]["collection"]["forbidden"])
        self.assertIn("geospatial-data-discovery", by_id["bounded-osm-tag-extract"]["expectations"]["collection"]["forbidden"])
        # 0012 refusals: SQL zonal statistics go to the SQL specialist, and which imagery suits,
        # when none is chosen, to discovery; the raster and imagery specialists are forbidden there.
        for case_id, owner, refusing in (("raster-zonal-postgis-sql", "spatial-sql", ("raster-analysis",)),
                                         ("imagery-source-choice", "geospatial-data-discovery",
                                          ("sentinel-2-analysis", "raster-analysis"))):
            with self.subTest(case=case_id):
                collection = by_id[case_id]["expectations"]["collection"]
                self.assertEqual(collection["primary"], owner)
                for name in refusing:
                    self.assertIn(name, collection["forbidden"])
        # 0013: population-raster weighting, transit and engine-scale routing are one generalist case each.
        for case_id in ("population-weighted-walking-access", "scheduled-transit-access", "engine-scale-drive-routing"):
            with self.subTest(case=case_id):
                self.assertEqual(by_id[case_id]["expectations"]["collection"]["primary"], "open-map-stack")
        # 0013: walking access over PostGIS tables goes to the walking specialist with the SQL
        # specialist forbidden, and ST_DWithin tuning to the SQL specialist with the walking one
        # forbidden. The walking specialist may support the walking step of access weighted by a
        # population raster; transit and engine-scale routing forbid it.
        walking = by_id["bounded-walking-access-postgis"]["expectations"]["collection"]
        self.assertIn("spatial-sql", walking["forbidden"])
        self.assertIn("accessibility-analysis",
                      by_id["bounded-duckdb-sql-tuning"]["expectations"]["collection"]["forbidden"])
        self.assertIn("accessibility-analysis",
                      by_id["population-weighted-walking-access"]["expectations"]["collection"]["support"])
        # Its description also routes GPS trajectories and privacy to the generalist by name.
        for case_id in ("scheduled-transit-access", "engine-scale-drive-routing", "refuse-raw-trajectory-publish"):
            with self.subTest(case=case_id):
                self.assertIn("accessibility-analysis", by_id[case_id]["expectations"]["collection"]["forbidden"])
        # 0013 (#336 review): OSM counts shown on a dashboard are delivery, which the generalist keeps, with
        # the OSM specialist as support; OSM or another provider is discovery's, with the OSM specialist forbidden.
        delivery = by_id["osm-with-delivery"]["expectations"]["collection"]
        self.assertEqual(delivery["primary"], "open-map-stack")
        self.assertIn("osm-data-analysis", delivery["support"])
        provider = by_id["osm-or-other-provider"]["expectations"]["collection"]
        self.assertEqual(provider["primary"], "geospatial-data-discovery")
        self.assertIn("osm-data-analysis", provider["forbidden"])
        # #338 delta review: walking time per school with no extract named is the walking specialist's, which
        # pins the extract itself and may hand the school and park tags to the OSM specialist; the generalist
        # and discovery are forbidden. An isochrone service is hosted routing: the generalist's, with the
        # walking specialist forbidden. Walking access on a dashboard is delivery: the generalist's, with the
        # walking specialist as support.
        unnamed = by_id["walking-time-no-extract-named"]["expectations"]["collection"]
        self.assertEqual(unnamed["primary"], "accessibility-analysis")
        self.assertEqual(unnamed["support"], ["osm-data-analysis"])
        for name in ("open-map-stack", "geospatial-data-discovery"):
            self.assertIn(name, unnamed["forbidden"])
        isochrones = by_id["walking-isochrone-service"]["expectations"]["collection"]
        self.assertEqual(isochrones["primary"], "open-map-stack")
        self.assertIn("accessibility-analysis", isochrones["forbidden"])
        published = by_id["walking-access-with-delivery"]["expectations"]["collection"]
        self.assertEqual(published["primary"], "open-map-stack")
        self.assertIn("accessibility-analysis", published["support"])
        # 0012: once Sentinel-2 is chosen, its collection and scenes belong to the imagery specialist.
        scenes = by_id["bounded-sentinel-2-scene-selection"]["expectations"]["collection"]
        self.assertEqual(scenes["primary"], "sentinel-2-analysis")
        self.assertIn("geospatial-data-discovery", scenes["forbidden"])


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
