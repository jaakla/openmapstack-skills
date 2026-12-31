"""Pages retains standalone dashboards and copies complete Observable bundles."""

from __future__ import annotations

import json
from html.parser import HTMLParser
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
from xml.etree import ElementTree
from zipfile import ZipFile

from scripts.build_project_pages import ROOT, build


class _SampleSections(HTMLParser):
    """Read the two sample sets without depending on HTML formatting."""

    def __init__(self, markup: str):
        super().__init__()
        self.sections = {}
        self.active = None
        self.depth = 0
        self.heading = None
        self.text = []
        self.feed(markup)

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == 'section':
            if self.active is not None:
                self.depth += 1
            elif attrs.get('id') in ('bundled-templates', 'more-examples'):
                self.active = attrs['id']
                self.depth = 1
                self.sections[self.active] = {'h2': [], 'h3': [], 'links': [], 'articles': 0}
        if self.active is None:
            return
        section = self.sections[self.active]
        if tag in ('h2', 'h3'):
            self.heading, self.text = tag, []
        elif tag == 'a':
            section['links'].append(attrs.get('href'))
        elif tag == 'article':
            section['articles'] += 1

    def handle_data(self, data):
        if self.active is not None and self.heading:
            self.text.append(data)

    def handle_endtag(self, tag):
        if self.active is None:
            return
        if tag == self.heading:
            self.sections[self.active][tag].append(''.join(self.text).strip())
            self.heading = None
        if tag == 'section':
            self.depth -= 1
            if self.depth == 0:
                self.active = None


class SkillPackageFooterTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.source = self.root / "source"
        (self.source / "scripts").mkdir(parents=True)
        for name in ("build-claude-skill-package.sh", "sync_skill_assets.py"):
            shutil.copy2(ROOT / "scripts" / name, self.source / "scripts" / name)
        skill = self.source / "skills/demo"
        (skill / "references").mkdir(parents=True)
        (skill / "SKILL.md").write_text("---\nname: demo\ndescription: Package fixture.\n---\n")
        (skill / "references/notes.md").write_text("Complete package payload.\n")
        (self.source / "collection.json").write_text(json.dumps({"skills": [
            {"name": "demo", "path": "skills/demo", "shared_references": []},
        ]}))

    def package(self, *, with_git: bool) -> str:
        # Expose only the script's runtime tools, with python3 pinned to the
        # interpreter running the tests. This reproduces the offline image's
        # missing Git without relying on the host's PATH.
        binaries = self.root / ("with-git" if with_git else "without-git")
        binaries.mkdir(exist_ok=True)
        for name in ("bash", "dirname", "mkdir", *(["git"] if with_git else [])):
            target = shutil.which(name)
            self.assertIsNotNone(target, name)
            link = binaries / name
            if not link.exists():
                link.symlink_to(target)
        (binaries / "python3").unlink(missing_ok=True)
        (binaries / "python3").symlink_to(sys.executable)
        self.assertEqual(shutil.which("git", path=str(binaries)) is not None, with_git)
        result = subprocess.run(
            [str(binaries / "bash"), str(self.source / "scripts/build-claude-skill-package.sh"),
             "--out", str(self.root / "packages")],
            env={**os.environ, "PATH": str(binaries)}, capture_output=True, text=True,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stderr, "")
        with ZipFile(self.root / "packages/demo.zip") as archive:
            self.assertEqual(set(archive.namelist()), {"demo/SKILL.md", "demo/references/notes.md"})
            for name in archive.namelist():
                self.assertEqual(archive.read(name), (self.source / "skills" / name).read_bytes())
        return result.stdout.splitlines()[-1]

    def test_packaging_succeeds_without_git_on_path(self) -> None:
        self.assertEqual(self.package(with_git=False), "Built from source directory.")

    @unittest.skipUnless(shutil.which("git"), "checkout detection requires Git")
    def test_packaging_succeeds_outside_a_git_checkout(self) -> None:
        self.assertEqual(self.package(with_git=True), "Built from source directory.")

    @unittest.skipUnless(shutil.which("git"), "checkout footer requires Git")
    def test_checkout_footer_preserves_revision_and_dirty_status(self) -> None:
        def git(*args: str) -> str:
            return subprocess.check_output(["git", "-C", str(self.source), *args], text=True).strip()

        git("init", "-q")
        git("add", "skills", "collection.json")
        git("-c", "user.name=Package fixture", "-c", "user.email=fixture@example.invalid",
            "commit", "-qm", "Package fixture")
        revision = git("rev-parse", "--short", "HEAD")
        self.assertEqual(self.package(with_git=True), f"Built from {revision}.")
        (self.source / "skills/demo/references/notes.md").write_text("Changed package payload.\n")
        self.assertEqual(self.package(with_git=True), f"Built from {revision} plus uncommitted changes under skills/.")


class ProjectPagesTests(unittest.TestCase):
    @staticmethod
    def bundles(root: Path) -> Path:
        projects = root / "projects"
        for city in ("nyc", "tartu"):
            bundle = projects / city / "views/observable"
            (bundle / "_observablehq").mkdir(parents=True)
            (bundle / "index.html").write_text('<script type="module" src="./_observablehq/client.js"></script>')
            (bundle / "_observablehq/client.js").write_text("// runtime fixture")
            (bundle / "metrics.csv").write_text("id,value\nrecord,1\n")
        return projects

    def test_build_contains_both_dashboards_and_resolved_local_links(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory)
            projects = self.bundles(output)
            build(output / "site", observable_projects=projects)
            output = output / "site"
            homepage = (output / "index.html").read_text(encoding="utf-8")
            sections = _SampleSections(homepage).sections
            self.assertEqual(set(sections), {'bundled-templates', 'more-examples'})
            bundled, gallery = sections['bundled-templates'], sections['more-examples']
            self.assertEqual(bundled['h2'], ['Bundled templates'])
            self.assertEqual(bundled['h3'], ['NYC mobility', 'Tartu city development'])
            self.assertEqual(bundled['articles'], 2)
            self.assertEqual(set(bundled['links']), {
                './demos/nyc/', './demos/nyc-observable/',
                './demos/tartu/', './demos/tartu-observable/',
            })
            self.assertEqual(gallery['h2'], ['More examples'])
            self.assertEqual(gallery['h3'], ['OpenMapStack samples gallery'])
            self.assertEqual(gallery['articles'], 1)
            self.assertEqual(gallery['links'], ['https://jaakla.github.io/openmapstack-samples/'])
            renderer = (output / "langsmith/index.html").read_text(encoding="utf-8")
            self.assertIn('/* SAVED_REVIEW_DATA */ null', renderer)
            self.assertIn("Waiting for LangSmith", renderer)
            self.assertIn('href="./demos/nyc/"', homepage)
            self.assertIn('href="./demos/tartu/"', homepage)
            self.assertIn('href="#install"', homepage)
            self.assertIn('src="./installation.js"', homepage)
            for client in ("chatgpt", "codex", "cursor", "claude"):
                self.assertIn(f'aria-controls="install-{client}"', homepage)
                self.assertIn(f'id="install-{client}"', homepage)
            for city in ("nyc", "tartu"):
                self.assertIn(f'href="./demos/{city}-observable/"', homepage)
                bundle = projects / city / "views/observable"
                for source in bundle.rglob("*"):
                    if source.is_file():
                        self.assertEqual(source.read_bytes(),
                            (output / "demos" / (city + "-observable") / source.relative_to(bundle)).read_bytes())
            for relative in (
                "styles.css", "installation.js", "assets/nyc-preview.svg", "assets/tartu-preview.svg",
                "demos/nyc/index.html", "demos/tartu/index.html",
                "demos/nyc/data/derived/hub-candidates.geojson",
                "demos/nyc/data/derived/zone-metrics.geojson", ".nojekyll",
            ):
                self.assertTrue((output / relative).exists(), relative)
            self.assertEqual((ROOT / "site/installation.js").read_bytes(),
                             (output / "installation.js").read_bytes())
            self.assertEqual((ROOT / "site/analytics.js").read_bytes(),
                             (output / "analytics.js").read_bytes())
            self.assertEqual(homepage.count('src="./analytics.js"'), 1)
            self.assertNotIn("analytics.js", renderer)
            collection = json.loads((ROOT / "collection.json").read_text())
            for skill in collection["skills"]:
                name = skill["name"]
                self.assertIn(f'href="./skills/{name}.zip"', homepage)
                source = ROOT / skill["path"]
                with ZipFile(output / "skills" / f"{name}.zip") as archive:
                    self.assertIn(f"{name}/SKILL.md", archive.namelist())
                    self.assertTrue(any(path.startswith(f"{name}/references/")
                                        for path in archive.namelist()))
                    # Downloads carry the actual skill payload, including supporting files.
                    for path in archive.namelist():
                        self.assertTrue(path.startswith(f"{name}/"), path)
                        self.assertEqual(archive.read(path),
                                         (source.parent / path).read_bytes())
            for example, slug in (("nyc-private-mobility", "nyc"),
                                  ("tartu-development", "tartu")):
                self.assertEqual((ROOT / "examples" / example / "dashboard.html").read_bytes(),
                                 (output / "demos" / slug / "index.html").read_bytes())
            self.assertIn("License not stated in ArcGIS item metadata",
                          (output / "demos/tartu/index.html").read_text(encoding="utf-8"))
            for name in ("nyc-preview.svg", "tartu-preview.svg"):
                preview = ElementTree.parse(output / "assets" / name).getroot()
                self.assertTrue(any(child.tag.endswith("path") for child in preview))

    def test_homepage_analytics_is_attributed_to_the_deployed_revision(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            projects = self.bundles(root)
            with patch.dict(os.environ, {"GITHUB_SHA": "0123abcd"}):
                build(root / "site", observable_projects=projects)
            homepage = (root / "site/index.html").read_text(encoding="utf-8")
            self.assertIn('src="./analytics.js" defer data-release="0123abcd"', homepage)
            source = (ROOT / "site/index.html").read_text(encoding="utf-8")
            self.assertEqual(homepage, source.replace('data-release="local-build"',
                                                      'data-release="0123abcd"'))
            with patch.dict(os.environ, {"GITHUB_SHA": '"><script>'}):
                with self.assertRaisesRegex(ValueError, "plain revision"):
                    build(root / "site", observable_projects=projects)

    def test_analytics_allows_exactly_the_collection_skills(self) -> None:
        # The allowlist stays a literal: the static page has no build step that could read collection.json.
        source = (ROOT / "site/analytics.js").read_text(encoding="utf-8")
        match = re.search(r"const skills = \[([^\]]*)\];", source)
        self.assertIsNotNone(match, "site/analytics.js has no `const skills = [...]` allowlist")
        allowed = re.findall(r"'([^']*)'", match.group(1))
        collection = json.loads((ROOT / "collection.json").read_text(encoding="utf-8"))
        self.assertCountEqual(allowed, [skill["name"] for skill in collection["skills"]],
                              "site/analytics.js `skills` must list exactly the collection.json skills")

    def test_build_refuses_to_write_into_source_directories(self) -> None:
        for destination in (ROOT, ROOT / "site", ROOT / "examples" / "nyc-private-mobility",
                            ROOT / "examples/observable-cities", ROOT / "site/nested"):
            with self.assertRaises(ValueError):
                build(destination)

    def test_build_requires_complete_city_bundles(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            projects = self.bundles(root)
            (projects / "tartu/views/observable/index.html").unlink()
            with self.assertRaisesRegex(ValueError, "missing tartu Observable bundle"):
                build(root / "site", observable_projects=projects)

    def test_build_fails_if_skill_packaging_fails(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            projects = self.bundles(root)
            with patch("scripts.build_project_pages.subprocess.run",
                       side_effect=subprocess.CalledProcessError(1, "skill-package")):
                with self.assertRaises(subprocess.CalledProcessError):
                    build(root / "site", observable_projects=projects)

    def test_rebuild_removes_obsolete_observable_assets(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            projects = self.bundles(root)
            build(root / "site", observable_projects=projects)
            stale = root / "site/demos/nyc-observable/stale.js"
            stale.write_text("obsolete runtime")
            build(root / "site", observable_projects=projects)
            self.assertFalse(stale.exists())


class BuildBannerFilesTests(unittest.TestCase):
    """The banner's files stay at their addresses; the prompt page is a redirect and nothing links to it."""

    def setUp(self) -> None:
        self.definitions = json.loads((ROOT / "site/build/prompts.json").read_text(encoding="utf-8"))
        self.demos = {demo["id"]: demo for demo in self.definitions["demos"]}

    def test_every_prompt_names_a_shipped_skill_and_is_documented(self) -> None:
        skills = {skill["name"] for skill in json.loads((ROOT / "collection.json").read_text())["skills"]}
        for demo in self.demos.values():
            self.assertIn(demo["skill"], skills, demo["id"])
        homepage = (ROOT / "site/index.html").read_text(encoding="utf-8")
        self.assertIn('id="install"', homepage, "banner.js links the homepage's #install")
        # The id table is the first table, before the first section.
        documented = (ROOT / "docs/build-for-my-area.md").read_text(encoding="utf-8").split("\n## ", 1)[0]
        self.assertEqual(re.findall(r"^\| `([^`]+)` \|", documented, re.M), list(self.demos))

    def test_a_sample_without_a_prompt_is_recorded_with_its_reason(self) -> None:
        # Issue 228: a sample has a prompt or a stated reason for none, never both.
        document = (ROOT / "docs/build-for-my-area.md").read_text(encoding="utf-8")
        self.assertEqual(document.count("\n## Samples without a prompt\n"), 1)
        section = document.split("\n## Samples without a prompt\n", 1)[1].split("\n## ", 1)[0]
        rows = re.findall(r"^\| `([^`]+)` \| (.+) \|$", section, re.M)
        body = [line for line in section.splitlines() if "|" in line][2:]
        self.assertEqual(len(rows), len(body), "every row of the table is | `id` | reason |")
        for identifier, reason in rows:
            self.assertNotIn(identifier, list(self.demos), f"{identifier} has a prompt and a reason for none")
            self.assertGreaterEqual(len(reason.split()), 15, f"{identifier}: the reason is too short to be one")
        # The gallery is in another repository, so the record is held by this list, as the prompt ids
        # are held in tests/site_build_banner.test.mjs. A sample that gets a prompt leaves both.
        self.assertEqual([identifier for identifier, _ in rows],
                         ["battlefield-visibility", "detailplaneering", "lembitu-insolatsioon", "nuclear-siting",
                          "tartu-sillad", "urban-heat-dashboard"])

    def test_build_publishes_the_script_the_prompts_and_a_redirect(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            projects = ProjectPagesTests.bundles(root)
            with patch.dict(os.environ, {"GITHUB_SHA": "0123abcd"}):
                build(root / "site", observable_projects=projects)
            for name in ("banner.js", "prompts.json", "index.html"):
                self.assertEqual((root / "site/build" / name).read_bytes(), (ROOT / "site/build" / name).read_bytes())
            self.assertEqual(sorted(path.name for path in (root / "site/build").iterdir()),
                             ["banner.js", "index.html", "prompts.json"])
        redirect = (ROOT / "site/build/index.html").read_text(encoding="utf-8")
        self.assertIn('<meta http-equiv="refresh" content="0; url=../">', redirect)
        self.assertIn('<a href="../">', redirect)
        for gone in ("<script", "analytics.js", "banner.js", "data-release", "styles.css", "<textarea"):
            self.assertNotIn(gone, redirect)

    def test_the_homepage_has_no_dead_local_link_and_none_to_the_prompt_page(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            projects = ProjectPagesTests.bundles(root)
            build(root / "site", observable_projects=projects)
            homepage = (root / "site/index.html").read_text(encoding="utf-8")
            targets = re.findall(r'(?:href|src)="([^"#][^"]*)"', homepage)
            local = [target for target in targets if not re.match(r"[a-z][a-z0-9+.-]*:|//", target)]
            self.assertGreater(len(local), 5)
            for target in local:
                path = (root / "site" / target.split("#", 1)[0].split("?", 1)[0])
                self.assertTrue(path.is_file() or (path / "index.html").is_file(), f"{target} leads nowhere")
                self.assertNotRegex(target, r"(^|/)build(/|$)", "the homepage does not link the removed prompt page")
            self.assertNotIn("Build this for my area", homepage)
            for fragment in re.findall(r'href="#([^"]+)"', homepage):
                self.assertIn(f'id="{fragment}"', homepage, f"#{fragment}")

    def test_nothing_refers_to_the_removed_prompt_page_or_its_generator(self) -> None:
        gone = re.compile(r"build_prompt_page|site_build_page|build/\?demo=|data-mode=\"page\"|dataset\.mode|buildDemos|build_prompt_opened"
                          r"|(?i:build/ page|build page|prompt page has|page has the prompts|page mode|all prompts)")
        checked = 0
        for folder, patterns in ((".github", ("**/*.yml",)), ("scripts", ("*.py", "*.sh")), ("tests", ("*.py", "*.mjs")),
                                 ("site", ("*.html", "*.js", "*.css", "build/*")), ("docs", ("build-for-my-area.md", "maintainers/*.md")),
                                 (".", ("README.md", "AGENTS.md", "pyproject.toml"))):
            for pattern in patterns:
                for path in sorted((ROOT / folder).glob(pattern)):
                    if path.name in ("test_project_pages.py", "site_build_banner.test.mjs"):
                        continue  # these name the removed things to check that they are gone
                    checked += 1
                    self.assertIsNone(gone.search(path.read_text(encoding="utf-8")), path.relative_to(ROOT))
        self.assertGreater(checked, 40)
        self.assertFalse((ROOT / "scripts/build_prompt_page.py").exists())
        for style in ("build-page", "build-prompt", "build-field"):
            self.assertNotIn(style, (ROOT / "site/styles.css").read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
