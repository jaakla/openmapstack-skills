#!/usr/bin/env python3
"""Write the prompts of site/build/index.html from site/build/prompts.json.

The page must work without JavaScript, so every prompt is in its markup, with each parameter
shown as its default or its <placeholder>. prompts.json stays the one place where prompts are
defined: this script renders them between the page's markers, and ``--check`` fails if the page
differs from what it would write. site/build/banner.js renders the same prompts in the browser;
tests/site_build_page.test.mjs checks that both give the same text.
"""

from __future__ import annotations

import argparse
from html import escape
import json
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[1]
PROMPTS = ROOT / "site/build/prompts.json"
PAGE = ROOT / "site/build/index.html"
START = "<!-- prompts:start (written by scripts/build_prompt_page.py from prompts.json) -->"
END = "<!-- prompts:end -->"
CLIENTS = (("chatgpt", "ChatGPT"), ("claude", "Claude"), ("codex", "Codex"), ("cursor", "Cursor"))


def render(demo: dict, values: dict | None = None, placeholders: bool = False) -> str:
    """The prompt text; the same rule as render() in site/build/banner.js."""
    parameters = {parameter["name"]: parameter for parameter in demo["parameters"]}
    values = values or {}

    def fill(parameter: dict, value: str) -> str:
        return parameter.get("text", "{value}").replace("{value}", value)

    def unitless(parameter: dict, value: str) -> str:
        # A unit typed after a number is dropped, as the template already says it.
        for unit in parameter.get("units", []):
            rest = value[: len(value) - len(unit)]
            if len(value) > len(unit) and value.lower().endswith(unit.lower()) and re.search(r"[0-9\s]$", rest):
                return rest.strip()
        return value

    def substitute(match: re.Match) -> str:
        parameter = parameters.get(match.group(1))
        if parameter is None:
            return match.group(0)
        value = unitless(parameter, str(values.get(parameter["name"], parameter.get("default", ""))).strip())
        if value:
            return fill(parameter, value)
        if not placeholders and "empty" in parameter:
            return parameter["empty"]
        return fill(parameter, f"<{parameter['placeholder']}>")

    return re.sub(r"\{([a-z]+)\}", substitute, "\n".join(demo["prompt"]))


def article(demo: dict) -> str:
    key = escape(demo["id"])
    text = render(demo, placeholders=True)
    rows = min(14, max(6, len(text) // 90 + text.count("\n") + 2))
    links = ",\n".join(f'            <a href="../#install-{client}">{name}</a>' for client, name in CLIENTS[:-1])
    last_client, last_name = CLIENTS[-1]
    return f"""        <article class="build-prompt" id="{key}" data-demo="{key}" aria-labelledby="{key}-title">
          <p class="build-label">Demo · {escape(demo["label"])}</p>
          <h2 id="{key}-title">{escape(demo["title"])}</h2>
          <p><a href="{escape(demo["url"])}">{escape(demo["label"])}</a>: {escape(demo["summary"])}</p>
          <div class="build-form" data-demo="{key}">
            <label class="build-field-label" for="prompt-{key}">Prompt: edit the parts in angle brackets</label>
            <div class="code-block build-block">
              <textarea id="prompt-{key}" class="build-field" rows="{rows}" spellcheck="false">{escape(text, quote=False)}</textarea>
            </div>
          </div>
          <p class="build-install">Needs the <code>{escape(demo["skill"])}</code> skill. Install it for
{links} or
            <a href="../#install-{last_client}">{last_name}</a>.</p>
        </article>
"""


def page(markup: str, prompts: dict) -> str:
    before, found, rest = markup.partition(START)
    middle, found_end, after = rest.partition(END)
    if not found or not found_end:
        raise ValueError(f"{PAGE.relative_to(ROOT)} must contain the prompt markers")
    body = "".join(article(demo) for demo in prompts["demos"])
    return f"{before}{START}\n{body}        {END}{after}"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--check", action="store_true", help="fail if the page is not up to date")
    args = parser.parse_args(argv)
    prompts = json.loads(PROMPTS.read_text(encoding="utf-8"))
    current = PAGE.read_text(encoding="utf-8")
    expected = page(current, prompts)
    if args.check:
        if current != expected:
            print(f"{PAGE.relative_to(ROOT)} is out of date: run python scripts/build_prompt_page.py", file=sys.stderr)
            return 1
        return 0
    if current != expected:
        PAGE.write_text(expected, encoding="utf-8")
        print(f"WROTE {PAGE.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
