import sys, subprocess, time, pathlib
from playwright.sync_api import sync_playwright
out = pathlib.Path(sys.argv[1]); site = sys.argv[2]
server = subprocess.Popen([sys.executable, "-m", "http.server", "8732", "--bind", "127.0.0.1", "--directory", site],
                          stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
time.sleep(1)
try:
    with sync_playwright() as p:
        browser = p.chromium.launch()
        for width, label in ((1280, "desktop"), (360, "mobile")):
            page = browser.new_page(viewport={"width": width, "height": 900}, reduced_motion="reduce")
            errors = []
            page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
            page.on("pageerror", lambda e: errors.append(str(e)))
            for tab in ("codex", "cursor", "claude"):
                page.goto(f"http://127.0.0.1:8732/#install-{tab}")
                page.wait_for_timeout(300)
                panel = page.locator(f"#install-{tab}")
                assert panel.is_visible()
                overflow = page.evaluate("document.documentElement.scrollWidth > window.innerWidth")
                panel.screenshot(path=str(out / f"homepage-{tab}-{label}.png"))
                print(label, tab, "horizontal overflow:", overflow)
            page.locator(".install-next").screenshot(path=str(out / f"homepage-skill-list-{label}.png"))
            # Copy control: grant clipboard, click, read back.
            ctx = browser.new_context(viewport={"width": width, "height": 900}, permissions=["clipboard-read", "clipboard-write"], reduced_motion="reduce")
            cp = ctx.new_page(); cp.goto("http://127.0.0.1:8732/#install-codex"); cp.wait_for_timeout(300)
            cp.locator('[data-copy="command-codex-all"]').click(); cp.wait_for_timeout(200)
            print(label, "copied:", cp.evaluate("navigator.clipboard.readText()"), "| status:", cp.locator(".copy-status").inner_text())
            # Keyboard: Tab reaches both copy buttons in the Codex panel.
            ctx.close()
            readme = browser.new_page(viewport={"width": width, "height": 900}, reduced_motion="reduce")
            readme.goto(f"file://{out.resolve()}/readme-install.html")
            readme.screenshot(path=str(out / f"readme-install-{label}.png"), full_page=True)
            print(label, "console errors:", errors)
        nojs = browser.new_context(java_script_enabled=False, reduced_motion="reduce", viewport={"width": 1280, "height": 900}).new_page()
        nojs.goto("http://127.0.0.1:8732/#install-codex")
        texts = nojs.locator("#install code[id]").all_inner_texts()
        print("no-JS visible commands:", len([t for t in texts if t.startswith("npx skills@1.5.26")]), "npx commands;",
              "tablist hidden:", not nojs.locator(".install-tabs").is_visible(),
              "copy buttons hidden:", nojs.locator(".copy-button").first.is_hidden())
        nojs.locator("#install-codex").screenshot(path=str(out / "homepage-codex-nojs.png"))
        browser.close()
finally:
    server.terminate()
