"""The documented install choices match the collection, each other and the tested CLI."""

from __future__ import annotations

from html.parser import HTMLParser
import re
import unittest

from scripts.smoke_skill_install import ONE_SKILL, ROOT, SKILLS_CLI_VERSION, collection_names


REPOSITORY = "jaakla/openmapstack-skills"
SCOPES = {"collection", "skill"}


def command(selection: str, agent: str) -> str:
    return f"npx skills@{SKILLS_CLI_VERSION} add {REPOSITORY} --skill {selection} -a {agent} -y"


def readme_install() -> str:
    text = (ROOT / "README.md").read_text(encoding="utf-8")
    start = text.index("\n## Install\n")
    return text[start:text.index("\n## ", start + 1)]


def fenced_blocks(markdown: str) -> list[str]:
    return re.findall(r"```[a-z]*\n(.*?)```", markdown, flags=re.S)


class _Homepage(HTMLParser):
    """Collect the static homepage that readers see without JavaScript."""

    def __init__(self, markup: str):
        super().__init__()
        self.codes, self.buttons, self.listed, self.hidden_panels = {}, [], [], []
        self._code = self._item = None
        self._in_list = False
        self.feed(markup)

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "code" and attrs.get("id"):
            self._code = attrs["id"]
            self.codes[self._code] = ""
        elif tag == "button" and "data-copy" in attrs:
            self.buttons.append(attrs)
        elif tag == "ul" and attrs.get("id") == "collection-skills":
            self._in_list = True
        elif tag == "code" and self._in_list and self._item is None:
            self._item = ""
        elif tag == "article" and "install-panel" in attrs.get("class", "") and "hidden" in attrs:
            self.hidden_panels.append(attrs.get("id"))

    def handle_data(self, data):
        if self._code is not None:
            self.codes[self._code] += data
        if self._item is not None:
            self._item += data

    def handle_endtag(self, tag):
        if tag == "code" and self._code is not None:
            self._code = None
        elif tag == "code" and self._item is not None:
            self.listed.append(self._item)
            self._item = None
        elif tag == "ul" and self._in_list:
            self._in_list = False


class InstallDocumentationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.readme = readme_install()
        self.homepage = _Homepage((ROOT / "site/index.html").read_text(encoding="utf-8"))
        self.collection = collection_names()

    def test_readme_lists_exactly_the_collection(self):
        listed = re.findall(r"^\| `([a-z0-9-]+)` \|", self.readme, flags=re.M)
        self.assertEqual(listed, self.collection)
        self.assertNotIn("open-gis", listed)

    def test_readme_skill_table_lists_exactly_the_collection(self):
        """The "What's in this repo" table links each skill once, in collection order (records 0012, 0013)."""
        text = (ROOT / "README.md").read_text(encoding="utf-8")
        start = text.index("\n## What's in this repo\n")
        section = text[start:text.index("\n## ", start + 1)]
        listed = re.findall(r"^\| \[([a-z0-9-]+)\]\(skills/\1/SKILL\.md\) \|", section, flags=re.M)
        self.assertEqual(listed, self.collection)

    def test_homepage_lists_exactly_the_collection(self):
        self.assertEqual(self.homepage.listed, self.collection)

    def test_readme_shows_both_choices_in_copyable_blocks(self):
        blocks = [block.strip() for block in fenced_blocks(self.readme)]
        self.assertIn(command("'*'", "codex"), blocks)
        self.assertIn(command(ONE_SKILL, "codex"), blocks)
        self.assertLess(self.readme.index("**All skills**"), self.readme.index("**One skill**"))

    def test_homepage_tabs_show_the_same_commands_without_javascript(self):
        self.assertEqual(self.homepage.hidden_panels, [], "every guide stays visible without JavaScript")
        for agent in ("codex", "cursor"):
            with self.subTest(agent=agent):
                self.assertEqual(self.homepage.codes[f"command-{agent}-all"], command("'*'", agent))
                self.assertEqual(self.homepage.codes[f"command-{agent}"], command(ONE_SKILL, agent))

    def test_every_copy_button_names_a_command_and_its_scope(self):
        self.assertTrue(self.homepage.buttons)
        for button in self.homepage.buttons:
            with self.subTest(button=button["data-copy"]):
                text = self.homepage.codes[button["data-copy"]]
                self.assertIn(button.get("data-scope"), SCOPES)
                everything = "--skill '*'" in text or "/plugin install" in text
                self.assertEqual(button["data-scope"], "collection" if everything else "skill")
                self.assertRegex(button["data-copy"], r"^command-(chatgpt|claude|codex|cursor)(-all)?$")

    def test_every_skills_command_uses_the_tested_cli_version(self):
        for name in ("README.md", "site/index.html"):
            text = (ROOT / name).read_text(encoding="utf-8")
            versions = set(re.findall(r"npx (?:-y )?skills(@[0-9][0-9.]*)?\b", text))
            with self.subTest(file=name):
                self.assertEqual(versions, {"@" + SKILLS_CLI_VERSION})

    def test_bare_pip_install_only_inside_an_activated_environment(self):
        for block in fenced_blocks(self.readme):
            lines = block.splitlines()
            for index, line in enumerate(lines):
                if "pip install" not in line or line.lstrip().startswith(("pipx ", "uv pip install --python")):
                    continue
                with self.subTest(line=line):
                    self.assertTrue(any("activate" in earlier for earlier in lines[:index]),
                                    "a bare pip install fails on externally managed Pythons")
        homepage = (ROOT / "site/index.html").read_text(encoding="utf-8")
        self.assertNotRegex(homepage, r"(?<!uv )pip install")

    def test_a_stated_skill_count_is_the_collection_count(self):
        """A count such as "four skills" goes stale when the collection grows: the
        public text states none, or the current one. Release history is exempt."""
        import json

        skills = json.loads((ROOT / "collection.json").read_text(encoding="utf-8"))["skills"]
        expected = {"skills": len(skills),
                    "specialists": sum(not skill.get("project_assets") for skill in skills)}
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        readme = re.sub(r"\n## What changed in .*?(?=\n## )", "\n", readme, flags=re.S)
        homepage = (ROOT / "site/index.html").read_text(encoding="utf-8")
        for name, text in (("README.md", readme), ("site/index.html", homepage)):
            for number, noun in re.findall(
                    r"\b(two|three|four|five|six|seven|eight|nine|ten|\d+)\s+"
                    r"(?:(?:independently installable|bounded)\s+)?(skills|specialists)\b", text, flags=re.I):
                stated = int(number) if number.isdigit() else COUNT_WORDS[number.lower()]
                with self.subTest(file=name, stated=f"{number} {noun}"):
                    self.assertEqual(stated, expected[noun.lower()],
                                     f"{name} says {number} {noun}; collection.json has {expected[noun.lower()]}")


COUNT_WORDS = {word: value for value, word in enumerate(
    ["zero", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten"])}


if __name__ == "__main__":
    unittest.main()
