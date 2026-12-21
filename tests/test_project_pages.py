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

from scripts import build_prompt_page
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


class _BuildPage(HTMLParser):
    """Read the "Build this for my area" page as a browser without JavaScript sees it."""

    def __init__(self, markup: str):
        super().__init__()
        self.prompts = {}
        self.scripts = []
        self.inline_scripts = 0
        self.article = None
        self.field = None
        self.install = False
        self.code = False
        self.feed(markup)

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == 'script':
            if attrs.get('src'):
                self.scripts.append(attrs)
            else:
                self.inline_scripts += 1
        if tag == 'article' and 'data-demo' in attrs:
            self.article = {'id': attrs.get('id'), 'hidden': 'hidden' in attrs, 'fields': {}, 'forms': [],
                            'buttons': [], 'install_links': [], 'install_skills': []}
            self.prompts[attrs['data-demo']] = self.article
        if self.article is None:
            return
        if tag == 'div' and 'build-form' in attrs.get('class', '').split():
            self.article['forms'].append(attrs.get('data-demo'))
        elif tag == 'textarea':
            self.field = attrs['id']
            self.article['fields'][self.field] = ''
        elif tag == 'button':
            self.article['buttons'].append(attrs)
        elif tag == 'p' and 'build-install' in attrs.get('class', ''):
            self.install = True
        elif tag == 'a' and self.install:
            self.article['install_links'].append(attrs['href'])
        elif tag == 'code' and self.install:
            self.code = True

    def handle_data(self, data):
        if self.field:
            self.article['fields'][self.field] += data
        elif self.code:
            self.article['install_skills'].append(data)

    def handle_endtag(self, tag):
        if tag == 'textarea':
            self.field = None
        elif tag == 'code':
            self.code = False
        elif tag == 'p':
            self.install = False
        elif tag == 'article':
            self.article = None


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
            self.assertEqual(gallery['h3'], ['OpenMapStack samples gallery', 'Build this for my area'])
            self.assertEqual(gallery['articles'], 2)
            self.assertEqual(gallery['links'], ['https://jaakla.github.io/openmapstack-samples/', './build/'])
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


class BuildForMyAreaPageTests(unittest.TestCase):
    """The page works without JavaScript and is written from the prompt definitions."""

    CLIENTS = ("chatgpt", "claude", "codex", "cursor")

    def setUp(self) -> None:
        self.markup = (ROOT / "site/build/index.html").read_text(encoding="utf-8")
        self.page = _BuildPage(self.markup)
        self.definitions = json.loads((ROOT / "site/build/prompts.json").read_text(encoding="utf-8"))
        self.demos = {demo["id"]: demo for demo in self.definitions["demos"]}

    def test_every_prompt_is_readable_and_editable_without_javascript(self) -> None:
        self.assertEqual(list(self.page.prompts), list(self.demos))
        for demo, prompt in self.page.prompts.items():
            with self.subTest(demo=demo):
                self.assertRegex(demo, r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
                self.assertEqual(prompt["id"], demo)
                self.assertFalse(prompt["hidden"], "no-JS visitors must see every prompt")
                # banner.js replaces this block with the form; without it, the text stays.
                self.assertEqual(prompt["forms"], [demo])
                (field, text), = prompt["fields"].items()
                self.assertEqual(field, f"prompt-{demo}")
                self.assertEqual(text, build_prompt_page.render(self.demos[demo], placeholders=True))
                self.assertIn(f"<{self.demos[demo]['parameters'][0]['placeholder']}>", text)
                self.assertGreater(len(text.strip()), 200)
                self.assertEqual(prompt["buttons"], [], "a button without JavaScript would do nothing")

    def test_the_page_is_written_from_prompts_json(self) -> None:
        self.assertEqual(build_prompt_page.main(["--check"]), 0)
        changed = json.loads(json.dumps(self.definitions))
        changed["demos"][0]["prompt"][0] += " Changed."
        self.assertNotEqual(build_prompt_page.page(self.markup, changed), self.markup)
        with self.assertRaises(ValueError):
            build_prompt_page.page(self.markup.replace(build_prompt_page.END, ""), self.definitions)

    def test_every_prompt_keeps_its_source_rules(self) -> None:
        for demo in self.definitions["demos"]:
            with self.subTest(demo=demo["id"]):
                text = build_prompt_page.render(demo)
                self.assertIn("\nReplace the demo's sample data: ", text)
                self.assertIn("list each source with its publisher, licence and date", text)
                self.assertIn(demo["url"], text)

    def test_a_typed_unit_is_dropped_as_banner_js_drops_it(self) -> None:
        # The same cases as tests/site_build_page.test.mjs, for render() in banner.js.
        pv, walk, tram = (self.demos[name] for name in ("pv-location", "tartu-school-walk", "tallinn-tram-options"))
        cases = [(pv, "capacity", typed, ", starting at 20 kWp, ") for typed in ("20", "20 kWp", "20kWp", "20 KWP", "20 kW")]
        cases += [(walk, "minutes", typed, "more than a 12-minute walk") for typed in ("12 minutes", "12 min", "12mins")]
        cases += [(tram, "distance", typed, "within 400 m of its stops") for typed in ("400 m", "400m", "400 metres")]
        cases += [(tram, "distance", "1 km", "within 1 km m of"), (tram, "distance", "m", "within m m of"),
                  (pv, "capacity", "about 20", "starting at about 20 kWp")]
        for demo, name, typed, expected in cases:
            with self.subTest(typed=typed):
                self.assertIn(expected, build_prompt_page.render(demo, {"place": "Gent", name: typed}))

    def test_install_links_reach_the_homepage_tabs_and_a_shipped_skill(self) -> None:
        homepage = (ROOT / "site/index.html").read_text(encoding="utf-8")
        skills = {skill["name"] for skill in json.loads((ROOT / "collection.json").read_text())["skills"]}
        for demo, prompt in self.page.prompts.items():
            with self.subTest(demo=demo):
                self.assertEqual(prompt["install_links"], [f"../#install-{client}" for client in self.CLIENTS])
                self.assertEqual(prompt["install_skills"], [self.demos[demo]["skill"]])
                self.assertIn(self.demos[demo]["skill"], skills)
        for client in self.CLIENTS:
            # installation.js opens the tab whose panel id the fragment names.
            self.assertIn(f'<article class="install-panel" id="install-{client}"', homepage)
            self.assertIn(f'aria-controls="install-{client}"', homepage)
        self.assertIn('id="install"', homepage, "banner.js links the homepage's #install")

    def test_page_runs_only_its_own_scripts_and_analytics_knows_every_prompt(self) -> None:
        self.assertEqual(self.page.inline_scripts, 0)
        self.assertEqual([script["src"] for script in self.page.scripts], ["../analytics.js", "./banner.js"])
        self.assertEqual(self.page.scripts[0].get("data-release"), "local-build")
        self.assertEqual(self.page.scripts[1].get("data-mode"), "page")
        self.assertIn("defer", self.page.scripts[1])
        analytics = (ROOT / "site/analytics.js").read_text(encoding="utf-8")
        declared = re.search(r"const buildDemos = \[([^\]]*)\];", analytics)
        self.assertIsNotNone(declared)
        self.assertEqual(re.findall(r"'([^']+)'", declared.group(1)), list(self.demos))
        # The id table is the first table, before the first section.
        documented = (ROOT / "docs/build-for-my-area.md").read_text(encoding="utf-8").split("\n## ", 1)[0]
        self.assertEqual(re.findall(r"^\| `([^`]+)` \|", documented, re.M), list(self.demos))

    def test_build_publishes_the_page_script_and_prompts(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            projects = ProjectPagesTests.bundles(root)
            with patch.dict(os.environ, {"GITHUB_SHA": "0123abcd"}):
                build(root / "site", observable_projects=projects)
            published = (root / "site/build/index.html").read_text(encoding="utf-8")
            self.assertEqual(published, self.markup.replace('data-release="local-build"',
                                                            'data-release="0123abcd"'))
            for name in ("banner.js", "prompts.json"):
                self.assertEqual((root / "site/build" / name).read_bytes(), (ROOT / "site/build" / name).read_bytes())
            self.assertFalse((root / "site/build/build.js").exists())


if __name__ == "__main__":
    unittest.main()
