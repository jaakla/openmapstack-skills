"""End-to-end check of the "Build this for my area" page in Chromium, plus screenshots.

Usage: python e2e201.py <worktree> <output-dir>
Builds the site with fixture Observable bundles, serves it locally, and walks the flow:
demo link -> build page -> edit -> copy -> install link. Every request to PostHog is aborted.
"""
from __future__ import annotations

import functools
import http.server
import json
import mimetypes
import sys
import tempfile
import threading
from pathlib import Path

from playwright.sync_api import sync_playwright

worktree, out = Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve()
out.mkdir(parents=True, exist_ok=True)
sys.path.insert(0, str(worktree))
from scripts.build_project_pages import build  # noqa: E402

site = Path(tempfile.mkdtemp(prefix="e2e201-")) / "site"
projects = site.parent / "projects"
for city in ("nyc", "tartu"):
    bundle = projects / city / "views/observable"
    bundle.mkdir(parents=True)
    (bundle / "index.html").write_text("<p>fixture</p>")
build(site, observable_projects=projects)
# The demo side: one line in a demo's credits, as docs/build-for-my-area.md gives it.
demo = site / "fake-demo/index.html"
demo.parent.mkdir()
demo.write_text('<!doctype html><title>Demo</title><footer>Data: GTFS, OSM. '
                '<a href="/build/?demo=tallinn-transit">Build this for my area</a></footer>')

class Quiet(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *args):
        pass


handler = functools.partial(Quiet, directory=str(site))
server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
threading.Thread(target=server.serve_forever, daemon=True).start()
base = f"http://127.0.0.1:{server.server_port}"
results: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    results.append((name, bool(ok), detail))
    print(("PASS " if ok else "FAIL ") + name + (f"  [{detail}]" if detail else ""))


def block_posthog(context, stub_sdk: bool = False) -> list[str]:
    # Nothing reaches PostHog. With stub_sdk the SDK request gets an empty script, so the
    # page keeps its event queue (a failed SDK load empties it by design) for inspection.
    hits: list[str] = []
    def intercept(route):
        hits.append(route.request.url)
        if stub_sdk and route.request.url.endswith("/static/array.js"):
            route.fulfill(body="", content_type="text/javascript")
        else:
            route.abort()
    context.route("**/*posthog.com/**", intercept)
    return hits


with sync_playwright() as p:
    browser = p.chromium.launch()

    # 1. Desktop, keyboard: demo link -> page -> edit -> copy -> install link.
    context = browser.new_context(viewport={"width": 1280, "height": 900})
    context.grant_permissions(["clipboard-read", "clipboard-write"], origin=base)
    posthog = block_posthog(context)
    page = context.new_page()
    errors: list[str] = []
    page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.goto(base + "/fake-demo/")
    page.get_by_role("link", name="Build this for my area").click()
    page.wait_for_load_state("load")
    check("demo link opens the page for its prompt", page.url == base + "/build/?demo=tallinn-transit", page.url)
    check("only the named prompt is shown", page.locator(".build-prompt:visible").count() == 1)
    check("'Show all prompts' link is shown", page.locator(".build-all").is_visible())
    check("notice stays hidden for a known id", not page.locator(".build-notice").is_visible())
    page.screenshot(path=str(out / "build-desktop.png"), full_page=True)

    # Keyboard order from the top: tab until the prompt field has focus.
    page.locator("body").focus()
    order = []
    for _ in range(12):
        page.keyboard.press("Tab")
        order.append(page.evaluate("document.activeElement.id || document.activeElement.textContent.trim().slice(0, 30)"))
        if order[-1] == "prompt-tallinn-transit":
            break
    check("prompt field is reachable by Tab", order[-1] == "prompt-tallinn-transit", " > ".join(order))
    outline = page.evaluate("getComputedStyle(document.activeElement).outlineStyle + ' ' + getComputedStyle(document.activeElement).outlineWidth")
    check("prompt field shows visible focus", outline.startswith("solid") and not outline.endswith(" 0px"), outline)
    # Edit the placeholder with the keyboard: select it and type over it.
    page.evaluate("""() => { const f = document.getElementById('prompt-tallinn-transit');
        const i = f.value.indexOf('<your city or area>'); f.setSelectionRange(i, i + '<your city or area>'.length); }""")
    page.keyboard.type("Gent, Belgium")
    page.keyboard.press("Tab")
    focused = page.evaluate("document.activeElement.textContent.trim()")
    outline = page.evaluate("getComputedStyle(document.activeElement).outlineStyle")
    check("copy button follows the field and shows focus", focused == "Copy prompt" and outline == "solid", f"{focused}; {outline}")
    page.keyboard.press("Enter")
    page.wait_for_function("document.querySelector('.copy-status').textContent.length > 0")
    copied = page.evaluate("navigator.clipboard.readText()")
    visible = page.locator("#prompt-tallinn-transit").input_value()
    check("clipboard equals the visible, edited prompt", copied == visible and "Gent, Belgium" in copied,
          f"{len(copied)} characters")
    check("status message is announced", page.locator(".copy-status").text_content() == "Prompt copied. Paste it into your agent.")
    page.screenshot(path=str(out / "build-desktop-copied.png"), full_page=False)
    page.keyboard.press("Tab")
    first_link = page.evaluate("document.activeElement.getAttribute('href')")
    outline = page.evaluate("getComputedStyle(document.activeElement).outlineStyle")
    check("install links follow by keyboard with visible focus", first_link == "../#install-chatgpt" and outline == "solid",
          f"{first_link}; {outline}")
    for _ in range(2):
        page.keyboard.press("Tab")
    check("Codex install link reached by keyboard", page.evaluate("document.activeElement.getAttribute('href')") == "../#install-codex")
    page.keyboard.press("Enter")
    page.wait_for_load_state("load")
    page.wait_for_function("document.getElementById('tab-codex')?.getAttribute('aria-selected') === 'true'")
    check("install link opens the homepage on the Codex tab",
          page.url.endswith("/#install-codex") and page.locator("#install-codex").is_visible()
          and not page.locator("#install-claude").is_visible(), page.url)
    page.screenshot(path=str(out / "install-codex-tab.png"), full_page=False)
    check("no console errors", not errors, "; ".join(errors))
    check("no request reached PostHog on localhost", not posthog, ", ".join(posthog))
    context.close()

    # 2. Unknown and hostile ids show the list and never echo the value.
    context = browser.new_context(viewport={"width": 1280, "height": 900})
    page = context.new_page()
    for value in ("%3Cimg%20src%3Dx%20onerror%3Dalert(1)%3E", "__proto__", "TALLINN-TRANSIT", ""):
        page.goto(base + "/build/?demo=" + value)
        text = page.content()
        decoded = value.replace("%3C", "<").replace("%20", " ").replace("%3D", "=").replace("%3E", ">")
        check(f"unknown id {decoded!r}: list and notice, no echo",
              page.locator(".build-prompt:visible").count() == page.locator(".build-prompt").count()
              and page.locator(".build-notice").is_visible() and (not decoded or decoded not in text.replace(page.url, "")))
    page.goto(base + "/build/")
    check("no id: list without notice", not page.locator(".build-notice").is_visible())
    context.close()

    # 3. Mobile width 360 px: no horizontal scrolling, copy works.
    context = browser.new_context(viewport={"width": 360, "height": 780}, is_mobile=True, has_touch=True,
                                  device_scale_factor=2)
    context.grant_permissions(["clipboard-read", "clipboard-write"], origin=base)
    page = context.new_page()
    page.goto(base + "/build/?demo=tallinn-transit")
    width = page.evaluate("[document.documentElement.scrollWidth, document.documentElement.clientWidth]")
    check("360 px: no horizontal scrolling", width[0] <= width[1], f"scrollWidth {width[0]}, clientWidth {width[1]}")
    page.screenshot(path=str(out / "build-mobile.png"), full_page=True)
    page.get_by_role("button", name="Copy prompt").tap()
    page.wait_for_function("document.querySelector('.copy-status').textContent.length > 0")
    check("360 px: copy works", page.evaluate("navigator.clipboard.readText()") == page.locator("#prompt-tallinn-transit").input_value())
    context.close()

    # 4. Without JavaScript: every prompt and its install links are usable.
    context = browser.new_context(viewport={"width": 1280, "height": 900}, java_script_enabled=False)
    page = context.new_page()
    page.goto(base + "/build/?demo=tallinn-transit")
    check("no JS: every prompt visible", page.locator(".build-prompt:visible").count() == page.locator(".build-prompt").count())
    check("no JS: copy button hidden, field editable and selectable",
          not page.locator(".copy-button").is_visible() and page.locator("#prompt-tallinn-transit").is_editable())
    page.screenshot(path=str(out / "build-nojs.png"), full_page=True)
    page.locator("#prompt-tallinn-transit").fill("edited without JavaScript")
    check("no JS: field accepts edits", page.locator("#prompt-tallinn-transit").input_value() == "edited without JavaScript")
    page.get_by_role("link", name="Codex").click()
    page.wait_for_load_state("load")
    check("no JS: install link reaches the Codex instructions",
          page.url.endswith("/#install-codex") and page.locator("#command-codex").is_visible(), page.url)
    context.close()

    # 5. Production address with PostHog blocked: events carry only the demo id.
    # The site is served from disk at its real address and every PostHog request is aborted,
    # so nothing leaves the machine. The guard skips automated browsers, so this context
    # reports navigator.webdriver = false and a desktop browser name to exercise it.
    production = "https://jaakla.github.io/openmapstack-skills/"
    context = browser.new_context(viewport={"width": 1280, "height": 900},
                                  user_agent="Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/145 Safari/537.36")
    context.add_init_script("Object.defineProperty(navigator, 'webdriver', { get: () => false })")
    context.grant_permissions(["clipboard-read", "clipboard-write"], origin="https://jaakla.github.io")
    posthog = block_posthog(context, stub_sdk=True)

    def serve(route):
        path = route.request.url.split("?")[0].split("#")[0][len(production):] or "index.html"
        if path.endswith("/"):
            path += "index.html"
        file = site / path
        if file.is_file():
            route.fulfill(body=file.read_bytes(), content_type=mimetypes.guess_type(file.name)[0] or "text/html")
        else:
            route.fulfill(status=404, body="")
    context.route(production + "**", serve)
    page = context.new_page()
    page.goto(production + "build/?demo=tallinn-transit")
    page.locator("#prompt-tallinn-transit").fill("PRIVATE PLACE TEXT")
    page.get_by_role("button", name="Copy prompt").click()
    page.wait_for_function("document.querySelector('.copy-status').textContent.length > 0")
    queue = page.evaluate("JSON.stringify(Array.from(window.posthog || []).filter(r => r[0] === 'capture'))")
    captures = [[row[1], row[2]] for row in json.loads(queue)]
    custom = [c for c in captures if c[0] != "$pageview"]
    check("production: two events with the demo id only",
          custom == [["build_prompt_opened", {"demo": "tallinn-transit"}], ["build_prompt_copied", {"demo": "tallinn-transit"}]],
          json.dumps(custom))
    check("production: no prompt text or query in any queued event",
          "PRIVATE PLACE" not in queue and "?demo" not in queue)
    check("production: only the SDK script was requested, and it was answered locally",
          posthog == ["https://eu-assets.i.posthog.com/static/array.js"], ", ".join(posthog))
    context.close()
    browser.close()

server.shutdown()
failed = [name for name, ok, _ in results if not ok]
print(f"\n{len(results) - len(failed)} passed, {len(failed)} failed")
sys.exit(1 if failed else 0)
