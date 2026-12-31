"""The caller-layout rule of record 0013, checked on a caller repository.

A bounded request runs in a repository with its own layout. Each skill in
`CALLER_LAYOUT_SKILLS` states the rule in its SKILL.md, and its shipped
snippets, run offline in a new output directory, leave every existing file
byte-identical, add new paths only inside that directory, and create no project
layout. The snapshots cover the caller repository's parent too, so a write
that leaves the repository through `../` or an absolute path is caught. They
also cover the patched home directory, where only named tool caches may appear.
The tree is checked twice: while the tool holds its caches (DuckDB is made to
spill into its temp directory; OSMnx makes one download from a canned reply into
its HTTP cache) and after it closes. Mutations of the shipped text, and a run
from the caller's root, stay here as negative controls.

The osm-data-analysis cases need DuckDB Spatial and the accessibility-analysis
cases need osmnx; each skips without its tool. CI runs the first in evals.yml
and the second in osm-network-tools.yml.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import tempfile
import unittest

from tests.caller_layout import (
    CALLER_LAYOUT_SKILLS,
    FORBIDDING_SENTENCES,
    ROOT,
    RULE_PHRASES,
    WALKING_ACCESS_FIXTURES,
    caller_file_mentions,
    caller_state,
    isolated_home,
    layout_problems,
    make_caller_repo,
)
from tests.test_standalone_specialists import installed_files, reduced_text

OUT = "osm-schools"
OSM_SNIPPETS = ROOT / "skills/osm-data-analysis/references/osm-features.md"
OSM_SKILL = CALLER_LAYOUT_SKILLS["osm-data-analysis"]
CACHE_COPY = "COPY raw_features TO 'cache/raw-features.parquet' (FORMAT parquet);"
TEMP_DIRECTORY = "SET temp_directory = 'cache/duckdb';"
HOME_PROBLEM = "new path outside the caller repository, in the home directory and not a tool cache: "
CWD_SENTENCE = (", and run the statements below with the output directory as the working directory. "
                "Relative paths and caches then stay inside it")


def new_paths_inside(root: Path, before, out_name: str) -> set[str]:
    """Every new path under the output directory, relative to it."""
    after = caller_state(root)
    new = (set(after.files) | after.dirs) - (set(before.files) | before.dirs)
    return {path[len(out_name) + 1:] for path in new if path.startswith(out_name + "/")}


def normalized(text: str) -> str:
    return " ".join(text.split()).casefold()


class CallerRepoTestCase(unittest.TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = make_caller_repo(Path(temp.name) / "caller")
        self.before = caller_state(self.root)

    def problems_after(self, runner, out_name: str = OUT) -> list[str]:
        # Checked before the patched home directory is removed, so writes there are seen.
        with isolated_home():
            runner(self.root, out_name)
            return layout_problems(self.root, self.before, out_name)


def write(path: Path, content: str = "x\n") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


class CheckerTests(CallerRepoTestCase):
    """Synthetic runners, one problem each, and a healthy control."""

    def test_the_caller_repo_has_its_own_layout(self) -> None:
        for path in ("README.md", "pyproject.toml", "uv.lock", "requirements.txt", ".gitignore",
                     ".github/workflows/ci.yml", "src/app/__init__.py", "data/raw/stops.csv",
                     "cache/README.md"):
            self.assertIn(path, self.before.files)

    def test_outputs_only_in_a_new_directory_pass(self) -> None:
        def runner(root, out):
            write(root / out / "result.csv")
            write(root / out / "cache" / "tool.db")
        self.assertEqual(self.problems_after(runner), [])

    def test_a_duckdb_extension_cache_under_the_patched_home_passes(self) -> None:
        def runner(root, out):
            write(root / out / "result.csv")
            platform = Path.home() / ".duckdb" / "extensions" / "v2.0.1" / "linux_amd64"
            write(platform / "spatial.duckdb_extension")
            write(platform / "spatial.duckdb_extension.info")
        self.assertEqual(self.problems_after(runner), [])

    def test_other_paths_in_the_duckdb_extension_directory(self) -> None:
        # Only an extension file and its .info, at DuckDB's <version>/<platform>/ depth, are a cache. A real
        # extension is installed too, so the directories on the way to it are allowed and the path itself shows.
        cases = {
            "schools.parquet": "~/.duckdb/extensions/schools.parquet",
            "v2.0.1/linux_amd64/schools.parquet": "~/.duckdb/extensions/v2.0.1/linux_amd64/schools.parquet",
            "out/provenance.json": "~/.duckdb/extensions/out",
            "spatial.duckdb_extension": "~/.duckdb/extensions/spatial.duckdb_extension",
            "v2.0.1/linux_amd64/x/spatial.duckdb_extension": "~/.duckdb/extensions/v2.0.1/linux_amd64/x",
        }
        for relative, reported in cases.items():
            with self.subTest(relative=relative):
                def runner(root, out):
                    write(root / out / "result.csv")
                    extensions = Path.home() / ".duckdb" / "extensions"
                    write(extensions / "v2.0.1" / "linux_amd64" / "spatial.duckdb_extension")
                    write(extensions / relative)
                self.assertEqual(self.problems_after(runner), [f"{HOME_PROBLEM}{reported}"])

    def test_a_file_named_like_the_duckdb_extension_directory(self) -> None:
        # No extension lies below it, so nothing under ~/.duckdb is on the way to a cache.
        def runner(root, out):
            write(root / out / "result.csv")
            write(Path.home() / ".duckdb" / "extensions")
        self.assertEqual(self.problems_after(runner), [f"{HOME_PROBLEM}~/.duckdb"])

    def test_an_output_in_the_patched_home(self) -> None:
        def runner(root, out):
            write(root / out / "result.csv")
            write(Path.home() / "features.parquet")
            write(Path(os.environ["HOME"]) / "provenance.json")
        self.assertEqual(self.problems_after(runner), [
            f"{HOME_PROBLEM}~/features.parquet",
            f"{HOME_PROBLEM}~/provenance.json",
        ])

    def test_a_file_beside_the_duckdb_extension_cache(self) -> None:
        # The directory that leads to a cache is allowed; a file in it is not.
        def runner(root, out):
            write(root / out / "result.csv")
            write(Path.home() / ".duckdb" / "extensions" / "v2.0.1" / "linux_amd64" / "spatial.duckdb_extension")
            write(Path.home() / ".duckdb" / "schools.parquet")
        self.assertEqual(self.problems_after(runner), [f"{HOME_PROBLEM}~/.duckdb/schools.parquet"])

    def test_a_cache_that_no_listed_tool_writes(self) -> None:
        # Only the cache files in HOME_CACHE_FILES are exempt, not all of the home or XDG cache directory.
        def runner(root, out):
            write(root / out / "result.csv")
            write(Path(os.environ["XDG_CACHE_HOME"]) / "tool" / "tiles.db")
        self.assertEqual(self.problems_after(runner), [f"{HOME_PROBLEM}~/.cache"])

    def test_project_yaml_inside_the_output_directory(self) -> None:
        def runner(root, out):
            write(root / out / "project.yaml", "name: x\n")
        self.assertEqual(self.problems_after(runner), [f"project layout created: {OUT}/project.yaml"])

    def test_a_cache_at_the_repository_root(self) -> None:
        def runner(root, out):
            write(root / out / "result.csv")
            write(root / "cache" / "x")
        self.assertEqual(self.problems_after(runner), ["new path outside the output directory: cache/x"])

    def test_appending_to_gitignore(self) -> None:
        def runner(root, out):
            write(root / out / "result.csv")
            with open(root / ".gitignore", "a", encoding="utf-8") as handle:
                handle.write(f"{out}/\n")
        self.assertEqual(self.problems_after(runner), ["changed existing file: .gitignore"])

    def test_deleting_an_existing_file(self) -> None:
        def runner(root, out):
            write(root / out / "result.csv")
            (root / "README.md").unlink()
        self.assertEqual(self.problems_after(runner), ["deleted existing file: README.md"])

    def test_writing_a_lockfile_at_the_root(self) -> None:
        def runner(root, out):
            write(root / out / "result.csv")
            write(root / "uv.lock", "version = 1\nrequires-python = '>=3.10'\n")
        self.assertEqual(self.problems_after(runner), ["changed existing file: uv.lock"])

    def test_a_data_source_folder_at_the_root(self) -> None:
        def runner(root, out):
            write(root / out / "result.csv")
            write(root / "data" / "source" / "extract.osm.pbf")
        self.assertEqual(self.problems_after(runner), [
            "new path outside the output directory: data/source",
            "project layout created: data/source",
        ])

    def test_a_dashboard_folder_inside_the_output_directory(self) -> None:
        def runner(root, out):
            write(root / out / "dashboard" / "index.html")
        self.assertEqual(self.problems_after(runner), [f"project layout created: {OUT}/dashboard"])

    def test_an_undeclared_file_inside_the_output_directory(self) -> None:
        def runner(root, out):
            write(root / out / "result.csv")
            write(root / out / "map.html")
            write(root / out / "cache" / "tool.db")
        with isolated_home():
            runner(self.root, OUT)
        problems = layout_problems(self.root, self.before, OUT,
                                   declared=lambda path: path == "result.csv" or path.startswith("cache"))
        self.assertEqual(problems, [f"undeclared path in the output directory: {OUT}/map.html"])

    def test_a_file_beside_the_caller_repository(self) -> None:
        def runner(root, out):
            write(root / out / "result.csv")
            write(root.parent / "leak.parquet")
        self.assertEqual(self.problems_after(runner),
                         ["new path outside the caller repository: ../leak.parquet"])

    def test_a_directory_beside_the_caller_repository(self) -> None:
        def runner(root, out):
            write(root / out / "result.csv")
            write(root.parent / "spill" / "duckdb" / "0.block")
        self.assertEqual(self.problems_after(runner), ["new path outside the caller repository: ../spill"])

    def test_deleting_a_file_beside_the_caller_repository(self) -> None:
        write(self.root.parent / "neighbour" / "notes.txt")
        self.before = caller_state(self.root)

        def runner(root, out):
            write(root / out / "result.csv")
            (root.parent / "neighbour" / "notes.txt").unlink()
        self.assertEqual(self.problems_after(runner), ["deleted existing file: ../neighbour/notes.txt"])

    def test_the_caller_repository_is_alone_in_its_parent(self) -> None:
        with self.assertRaisesRegex(ValueError, "must be the only entry of its parent"):
            make_caller_repo(self.root.parent / "second")

    def test_reusing_an_existing_directory_as_the_output(self) -> None:
        def runner(root, out):
            write(root / out / "result.csv")
        self.assertEqual(self.problems_after(runner, out_name="src"), ["output directory already existed: src"])


class ShippedSnippetTests(unittest.TestCase):
    """Each listed skill states the rule, and its shipped snippets keep the caller's layout."""

    def test_every_skill_md_states_the_rule(self) -> None:
        for name in CALLER_LAYOUT_SKILLS:
            text = normalized((ROOT / "skills" / name / "SKILL.md").read_text(encoding="utf-8"))
            missing = [phrase for phrase in RULE_PHRASES if normalized(phrase) not in text]
            with self.subTest(skill=name):
                self.assertEqual(missing, [], f"skills/{name}/SKILL.md does not state: {missing}")

    def test_every_listed_reference_states_the_rule(self) -> None:
        for name, skill in CALLER_LAYOUT_SKILLS.items():
            for reference, phrases in skill.reference_phrases.items():
                text = normalized((ROOT / "skills" / name / reference).read_text(encoding="utf-8"))
                missing = [phrase for phrase in phrases if normalized(phrase) not in text]
                with self.subTest(skill=name, reference=reference):
                    self.assertEqual(missing, [], f"skills/{name}/{reference} does not state: {missing}")

    def test_only_the_rule_names_caller_files_in_the_installed_text(self) -> None:
        # Marked OpenMapStack blocks describe a project, so they are left out, as the standalone guard does.
        for name in CALLER_LAYOUT_SKILLS:
            for path in installed_files(ROOT / "skills", name):
                with self.subTest(path=str(path.relative_to(ROOT))):
                    self.assertEqual(caller_file_mentions(reduced_text(path)), [],
                                     "a sentence names a caller-owned file outside the rule")

    def test_shipped_snippets_keep_the_caller_layout(self) -> None:
        for name, skill in CALLER_LAYOUT_SKILLS.items():
            with self.subTest(skill=name), tempfile.TemporaryDirectory() as temp:
                root = skill.make_repo(Path(temp) / "caller")
                before = caller_state(root)
                during = skill.runner(root, skill.out_name)
                self.assertTrue(during, "no tree state was taken while the tool held its caches")
                for state in during:
                    self.assertEqual(layout_problems(root, before, skill.out_name, after=state,
                                                     declared=skill.declared), [])
                self.assertEqual(layout_problems(root, before, skill.out_name, declared=skill.declared), [])
                self.assertEqual(skill.output_names(new_paths_inside(root, before, skill.out_name)), set(skill.outputs))

    def test_the_spill_lands_in_the_cache_directory(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = make_caller_repo(Path(temp) / "caller")
            before = caller_state(root)
            during = OSM_SKILL.runner(root, OUT)
            spilled = {path for path in set(during[0].files) - set(before.files)
                       if path.startswith(f"{OUT}/cache/duckdb/")}
            self.assertTrue(spilled, "DuckDB wrote no temporary file under the output directory's cache")


class ShippedTextMutationTests(unittest.TestCase):
    """Permanent negative controls: a mutated osm-features.md breaks the caller layout."""

    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = make_caller_repo(Path(temp.name) / "caller")
        self.before = caller_state(self.root)
        self.text = OSM_SNIPPETS.read_text(encoding="utf-8")
        self.runner = OSM_SKILL.runner

    def problems(self, during) -> list[str]:
        found = []
        for state in [*during, None]:
            for problem in layout_problems(self.root, self.before, OUT, after=state, declared=OSM_SKILL.declared):
                if problem not in found:
                    found.append(problem)
        return found

    def run_mutated(self, text: str) -> list[str]:
        self.assertNotEqual(text, self.text, "the mutation did not change the shipped text")
        return self.problems(self.runner(self.root, OUT, text=text))

    def test_a_snippet_that_writes_project_yaml(self) -> None:
        mutated = self.text.replace(CACHE_COPY, CACHE_COPY + "\nCOPY (SELECT 1 AS x) TO 'project.yaml';", 1)
        self.assertEqual(self.run_mutated(mutated), [f"undeclared path in the output directory: {OUT}/project.yaml",
                                                     f"project layout created: {OUT}/project.yaml"])

    def test_a_snippet_that_uses_the_repository_cache_folder(self) -> None:
        mutated = self.text.replace("'cache/raw-features.parquet'", "'../cache/raw-features.parquet'")
        self.assertEqual(self.run_mutated(mutated),
                         ["new path outside the output directory: cache/raw-features.parquet"])

    def test_a_temp_directory_in_the_repository_cache_folder(self) -> None:
        mutated = self.text.replace(TEMP_DIRECTORY, "SET temp_directory = '../cache/duckdb';", 1)
        self.assertEqual(self.run_mutated(mutated), ["new path outside the output directory: cache/duckdb"])

    def test_a_snippet_that_writes_two_levels_up(self) -> None:
        mutated = self.text.replace(CACHE_COPY, CACHE_COPY + "\nCOPY raw_features TO '../../leak.parquet' (FORMAT parquet);", 1)
        self.assertEqual(self.run_mutated(mutated), ["new path outside the caller repository: ../leak.parquet"])

    def test_a_snippet_that_writes_an_absolute_path_outside_the_repository(self) -> None:
        outside = (self.root.parent / "leak.parquet").as_posix()
        mutated = self.text.replace(CACHE_COPY, CACHE_COPY + f"\nCOPY raw_features TO '{outside}' (FORMAT parquet);", 1)
        self.assertEqual(self.run_mutated(mutated), ["new path outside the caller repository: ../leak.parquet"])

    def test_a_snippet_that_writes_an_output_to_the_home_directory(self) -> None:
        # DuckDB expands `~` with HOME, the patched home directory.
        mutated = self.text.replace(CACHE_COPY, CACHE_COPY + "\nCOPY raw_features TO '~/schools.parquet' (FORMAT parquet);", 1)
        self.assertEqual(self.run_mutated(mutated), [f"{HOME_PROBLEM}~/schools.parquet"])

    def test_a_snippet_that_writes_the_provenance_record_to_the_home_directory(self) -> None:
        mutated = self.text.replace(") TO 'provenance.json'", ") TO '~/provenance.json'", 1)
        self.assertEqual(self.run_mutated(mutated), [f"{HOME_PROBLEM}~/provenance.json"])

    def test_an_absolute_temp_directory_outside_the_repository(self) -> None:
        # DuckDB removes its spill files when it closes; the state taken during the spill still shows them.
        outside = (self.root.parent / "spill").as_posix()
        mutated = self.text.replace(TEMP_DIRECTORY, f"SET temp_directory = '{outside}';", 1)
        self.assertEqual(self.run_mutated(mutated), ["new path outside the caller repository: ../spill"])

    def test_no_temp_directory_setting(self) -> None:
        # DuckDB's default temp directory, `.tmp` in the working directory, is not the declared cache.
        mutated = self.text.replace(TEMP_DIRECTORY + "\n", "", 1)
        self.assertEqual(self.run_mutated(mutated), [f"undeclared path in the output directory: {OUT}/.tmp"])

    def test_the_text_without_the_working_directory_rule(self) -> None:
        mutated = self.text.replace(CWD_SENTENCE, "", 1)
        with self.assertRaisesRegex(AssertionError, "the text no longer says: run the statements below"):
            self.run_mutated(mutated)

    def test_running_from_the_caller_root(self) -> None:
        # The rule is needed: from the caller's root the same statements write into it.
        problems = self.problems(self.runner(self.root, OUT, from_root=True))
        self.assertEqual(problems, [
            "new path outside the output directory: cache/duckdb",
            "new path outside the output directory: cache/raw-features.parquet",
            "new path outside the output directory: provenance.json",
            "new path outside the output directory: schools.parquet",
        ])

    def test_a_run_without_the_parsed_cache(self) -> None:
        mutated = self.text.replace(CACHE_COPY + "\n", "", 1).replace("FROM 'cache/raw-features.parquet'",
                                                                      "FROM raw_features", 1)
        self.assertEqual(self.run_mutated(mutated), [])
        self.assertEqual(set(OSM_SKILL.outputs) - new_paths_inside(self.root, self.before, OUT),
                         {"cache/raw-features.parquet"})


try:
    import osmnx
except ImportError:  # the core test environment has no osmnx
    osmnx = None

WALK_OUT = "walk-access"
WALK_SNIPPETS = ROOT / "skills/accessibility-analysis/references/walking-access.md"
WALK_SKILL = CALLER_LAYOUT_SKILLS["accessibility-analysis"]
PROVENANCE_WRITE = ('Path(outputs["record"]).write_text(json.dumps(provenance, ensure_ascii=False, indent=2), '
                    'encoding="utf-8")')
GEOJSON_WRITE = 'out.to_crs("EPSG:4326").to_file(name, driver="GeoJSON")'
GRAPHML_SAVE = 'ox.save_graphml(G, "cache/walk.graphml")'
OSMNX_CACHE_FOLDER = 'ox.settings.cache_folder = "cache/osmnx"'
WALK_CWD_SENTENCE = ", and run the snippets below with the output directory as the working directory"


@unittest.skipUnless(osmnx, "osmnx is not installed: run in the OSM network venv (osm-network-tools.yml)")
class AccessibilityMutationTests(unittest.TestCase):
    """Permanent negative controls: a mutated walking-access.md breaks the caller layout."""

    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = WALK_SKILL.make_repo(Path(temp.name) / "caller")
        self.before = caller_state(self.root)
        self.text = WALK_SNIPPETS.read_text(encoding="utf-8")
        self.runner = WALK_SKILL.runner

    def problems(self, during) -> list[str]:
        found = []
        for state in [*during, None]:
            for problem in layout_problems(self.root, self.before, WALK_OUT, after=state,
                                           declared=WALK_SKILL.declared):
                if problem not in found:
                    found.append(problem)
        return found

    def run_mutated(self, text: str) -> list[str]:
        self.assertNotEqual(text, self.text, "the mutation did not change the shipped text")
        return self.problems(self.runner(self.root, WALK_OUT, text=text))

    def test_a_snippet_that_writes_project_yaml(self) -> None:
        mutated = self.text.replace(PROVENANCE_WRITE, PROVENANCE_WRITE + '\nPath("project.yaml").write_text("x\\n")', 1)
        self.assertEqual(self.run_mutated(mutated), [
            f"undeclared path in the output directory: {WALK_OUT}/project.yaml",
            f"project layout created: {WALK_OUT}/project.yaml",
        ])

    def test_the_inputs_lie_in_the_caller_repository(self) -> None:
        # Every file the snippets read one level up exists at the caller's root before the run.
        from tests.test_walking_access import DEFAULT_SUBSTITUTIONS

        read = sorted(value.strip('"')[len("../"):] for value in DEFAULT_SUBSTITUTIONS.values()
                      if value.startswith('"../'))
        self.assertEqual(read, ["destinations-provenance.json", "destinations.geojson", "origins.geojson",
                                "walk-network.osm"])
        self.assertEqual([name for name in read if name not in self.before.files], [],
                         "an input the snippets read is not in the caller repository")

    def test_a_snippet_that_overwrites_an_input_in_place(self) -> None:
        overwrite = 'origins.drop(columns=["node"]).to_crs("EPSG:4326").to_file(ORIGINS, driver="GeoJSON")'
        mutated = self.text.replace(PROVENANCE_WRITE, PROVENANCE_WRITE + "\n" + overwrite, 1)
        self.assertEqual(self.run_mutated(mutated), ["changed existing file: origins.geojson"])

    def test_a_snippet_that_moves_the_extract_into_the_output_directory(self) -> None:
        mutated = self.text.replace(PROVENANCE_WRITE, PROVENANCE_WRITE + '\nPath(EXTRACT).rename("walk-network.osm")', 1)
        self.assertEqual(self.run_mutated(mutated), [
            "deleted existing file: walk-network.osm",
            f"undeclared path in the output directory: {WALK_OUT}/walk-network.osm",
        ])

    def test_a_network_saved_in_the_repository_cache_folder(self) -> None:
        mutated = self.text.replace('"cache/walk.graphml"', '"../cache/walk.graphml"')
        self.assertEqual(self.run_mutated(mutated), ["new path outside the output directory: cache/walk.graphml"])

    def test_a_network_saved_at_the_osmnx_default_path(self) -> None:
        # OSMnx's default is ./data/graph.graphml, which is not the declared cache.
        mutated = self.text.replace(GRAPHML_SAVE, "ox.save_graphml(G)", 1)
        self.assertEqual(self.run_mutated(mutated), [f"undeclared path in the output directory: {WALK_OUT}/data"])

    def test_an_osmnx_cache_in_the_repository_cache_folder(self) -> None:
        mutated = self.text.replace(OSMNX_CACHE_FOLDER, 'ox.settings.cache_folder = "../cache/osmnx"', 1)
        self.assertEqual(self.run_mutated(mutated), ["new path outside the output directory: cache/osmnx"])

    def test_a_network_saved_two_levels_up(self) -> None:
        mutated = self.text.replace(GRAPHML_SAVE, 'ox.save_graphml(G, "../../walk.graphml")', 1)
        self.assertEqual(self.run_mutated(mutated), ["new path outside the caller repository: ../walk.graphml"])

    def test_an_absolute_osmnx_cache_outside_the_repository(self) -> None:
        outside = (self.root.parent / "osmnx").as_posix()
        mutated = self.text.replace(OSMNX_CACHE_FOLDER, f'ox.settings.cache_folder = "{outside}"', 1)
        self.assertEqual(self.run_mutated(mutated), ["new path outside the caller repository: ../osmnx"])

    def test_outputs_written_to_the_home_directory(self) -> None:
        # Path.home() reads HOME, the patched home directory; the tree taken after the OSMnx download shows them.
        mutated = self.text.replace(GEOJSON_WRITE, GEOJSON_WRITE.replace("to_file(name,", "to_file(Path.home() / name,"), 1)
        self.assertEqual(self.run_mutated(mutated), [f"{HOME_PROBLEM}~/access.geojson",
                                                     f"{HOME_PROBLEM}~/destinations-access.geojson"])

    def test_the_provenance_record_written_to_the_home_directory(self) -> None:
        mutated = self.text.replace(PROVENANCE_WRITE, PROVENANCE_WRITE.replace('Path(outputs["record"])',
                                                                               'Path("~", outputs["record"]).expanduser()'), 1)
        self.assertEqual(self.run_mutated(mutated), [f"{HOME_PROBLEM}~/provenance.json"])

    def test_the_text_without_the_working_directory_rule(self) -> None:
        mutated = self.text.replace(WALK_CWD_SENTENCE, "", 1)
        with self.assertRaisesRegex(AssertionError, "the text no longer says: run the snippets below with the "
                                                    "output directory as the working directory"):
            self.run_mutated(mutated)

    def test_running_from_the_caller_root(self) -> None:
        # The rule is needed: from the caller's root the same snippets write into it.
        problems = self.problems(self.runner(self.root, WALK_OUT, from_root=True))
        self.assertEqual(problems, [
            "new path outside the output directory: access.geojson",
            "new path outside the output directory: cache/osmnx",
            "new path outside the output directory: cache/walk.graphml",
            "new path outside the output directory: destinations-access.geojson",
            "new path outside the output directory: provenance.json",
        ])

    def kept_input_run(self, source: str, name: str, placeholder: str,
                       text: str | None = None) -> tuple[list[str], Path]:
        """Keep the fixture ``source`` as ``name`` in a new output directory, as an input
        downloaded there, read it there through ``placeholder``, and run the snippets.

        Returns the layout problems and the kept file. The output directory exists
        before the snippets run, so the first problem is always that it already existed.
        """
        out = self.root / WALK_OUT
        out.mkdir()
        kept = out / name
        shutil.copyfile(WALKING_ACCESS_FIXTURES / source, kept)
        self.before = caller_state(self.root)
        during = self.runner(self.root, WALK_OUT, text=self.text if text is None else text,
                             substitutions={placeholder: f'"{name}"'})
        return self.problems(during), kept

    def test_a_kept_input_named_like_an_earlier_output_stays_unchanged(self) -> None:
        # "Keep the provenance record there, with every input you download": destinations.geojson,
        # downloaded into the output directory, was the destinations output's name before #338's review.
        problems, kept = self.kept_input_run("destinations.geojson", "destinations.geojson", '"<destinations file>"')
        self.assertEqual(problems, [f"output directory already existed: {WALK_OUT}"])
        self.assertEqual(kept.read_bytes(), (WALKING_ACCESS_FIXTURES / "destinations.geojson").read_bytes(),
                         "the kept input was written over")
        record = json.loads((self.root / WALK_OUT / "provenance.json").read_text(encoding="utf-8"))
        self.assertEqual((record["destinations_file"], record["destinations_sha256"]),
                         (kept.name, hashlib.sha256(kept.read_bytes()).hexdigest()),
                         "the record does not hold the kept input's SHA-256")

    def test_an_output_never_overwrites_a_kept_input(self) -> None:
        # An input kept under the name of each output: the run stops before it writes anything. A destinations
        # record handed over from osm-data-analysis is named provenance.json, as this run's own record is.
        for source, name, placeholder in (("origins.geojson", "access.geojson", '"<origins file>"'),
                                          ("destinations.geojson", "destinations-access.geojson",
                                           '"<destinations file>"'),
                                          ("destinations-provenance.json", "provenance.json",
                                           '"<destinations provenance file>"')):
            with self.subTest(output=name), tempfile.TemporaryDirectory() as temp:
                self.root = WALK_SKILL.make_repo(Path(temp) / "caller")
                with self.assertRaisesRegex(FileExistsError,
                                            rf"an output would overwrite an input: \['{re.escape(name)}'\]"):
                    self.kept_input_run(source, name, placeholder)
                out = self.root / WALK_OUT
                self.assertEqual((out / name).read_bytes(), (WALKING_ACCESS_FIXTURES / source).read_bytes(),
                                 "the kept input was written over")
                self.assertEqual(sorted(path.name for path in out.iterdir()), sorted([name, "cache"]))

    def test_an_output_that_is_an_input_s_file_under_another_path_stops_the_run(self) -> None:
        # A hard link stands in for a file system that ignores case, where an input kept as Provenance.json is
        # the file provenance.json: the paths differ, the file is the same (#338 review, F8).
        out = self.root / WALK_OUT
        out.mkdir()
        os.link(self.root / "destinations-provenance.json", out / "provenance.json")
        self.before = caller_state(self.root)
        with self.assertRaisesRegex(FileExistsError, r"an output would overwrite an input: \['provenance\.json'\]"):
            self.runner(self.root, WALK_OUT, text=self.text)
        self.assertEqual((self.root / "destinations-provenance.json").read_bytes(),
                         (WALKING_ACCESS_FIXTURES / "destinations-provenance.json").read_bytes(),
                         "the input was written over through the output path")


class OutputNameTests(unittest.TestCase):
    def test_a_derived_cache_name_matches_its_pattern(self) -> None:
        self.assertEqual(WALK_SKILL.output_names({"cache/osmnx/0a1b.json", "access.geojson", "map.html"}),
                         {"cache/osmnx/*.json", "access.geojson", "map.html"})


class RulePhraseTests(unittest.TestCase):
    def test_rule_phrases_are_compared_without_case_or_line_breaks(self) -> None:
        text = normalized("never  change, move\nor delete an existing FILE.")
        self.assertIn(normalized("Never change, move or delete an existing file"), text)

    def test_only_the_forbidding_sentences_may_name_caller_files(self) -> None:
        wrapped = "- " + FORBIDDING_SENTENCES[0].replace(", `data/derived/`", ",\n  `data/derived/`")
        self.assertEqual(caller_file_mentions("\n".join([wrapped, "- " + FORBIDDING_SENTENCES[1]])), [])
        flagged = {
            "Add the output directory to .gitignore and pin duckdb in requirements.txt.":
                ["Add the output directory to .gitignore and pin duckdb in requirements.txt."],
            "- Never skip this step: create project.yaml.": ["create project.yaml."],
            FORBIDDING_SENTENCES[1] + " Then commit uv.lock.": ["Then commit uv.lock."],
            "Write the extract to `data/source/`.": ["Write the extract to `data/source/`."],
            "Never create project.yaml or data/source/.": ["Never create project.yaml or data/source/."],
            "Update the lockfile.": ["Update the lockfile."],
            "Add a job to .github/workflows/ci.yml.": ["Add a job to .github/workflows/ci.yml."],
            "Open the result in a dashboard.": ["Open the result in a dashboard."],
            # Caller files named in words, with no file name.
            "Then add the output folder to the git ignore list and add duckdb to the Python requirements.":
                ["Then add the output folder to the git ignore list and add duckdb to the Python requirements."],
            "Afterwards, register the output folder in the repository's ignore list.":
                ["Afterwards, register the output folder in the repository's ignore list."],
            "List duckdb in the requirements file.": ["List duckdb in the requirements file."],
        }
        for text, expected in flagged.items():
            with self.subTest(text=text):
                self.assertEqual(caller_file_mentions(text), expected)
        for text in ("Read `.osm.pbf` files.", "Keep tool caches inside it.", "The cache holds raw-features.parquet.",
                     "Run the statements with DuckDB.", "Record its path and SHA-256.",
                     "The requirements of ODbL apply.", "Ignore tags you do not use."):
            with self.subTest(text=text):
                self.assertEqual(caller_file_mentions(text), [])


if __name__ == "__main__":
    unittest.main()
