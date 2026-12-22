# Build this for my area

"Build this for my area" gives a visitor of a demo a prompt that repeats the demo for a place
they choose. The visitor fills in a short form, checks the prompt and copies it into their AI
coding agent. It comes in two forms, built from the same definitions:

- **On the demo:** a call to action that opens a dialog with the form. A demo adds one script
  line.
- **On the homepage:** the [Build this for my area](https://jaakla.github.io/openmapstack-skills/build/)
  page lists every prompt with the same form. `?demo=<id>` shows one. Without JavaScript the
  page shows each prompt as text with its parts in angle brackets, such as
  `<your city or area>`, for the visitor to edit by hand. It is also the fallback when a demo
  cannot load the script.

A prompt shows how the demo was made and is a starting point, not a recipe. The visitor
follows it up with their own questions and changes, their agent builds a somewhat different
project each time, and the result depends on the data their area has. The skills make that
project auditable; they do not make it a copy of the demo. See [decision 0010](maintainers/decisions/0010-auditable-variation-not-templates.md).

| id | Demo |
|---|---|
| `tallinn-transit` | [Tallinn transit](https://jaakla.github.io/tallinn-transit/) |
| `tartu-school-walk` | [Tartu school walk](https://jaakla.github.io/openmapstack-samples/tartu-school-walk/) |
| `pv-location` | [PV location](https://jaakla.github.io/openmapstack-samples/pv-location/) |
| `tallinn-tram-options` | [Tallinn tram options](https://jaakla.github.io/openmapstack-samples/tallinn-tram-options/) |

## The script line in a demo

A demo is changed in its own repository, not here. It adds one line, with its id:

```html
<script src="https://jaakla.github.io/openmapstack-skills/build/banner.js" data-demo="tallinn-transit" defer></script>
```

By default the script draws a thin bar across the top of the page, with the button "Build this
for my area" and the hint "Create a prompt for your own agent". The bar is about 50 px high,
or about 76 px on a screen narrower than 480 px, where the hint takes a line of its own. It
lies over the top of the page; it does not move the page's content, so it covers whatever is
there, such as the zoom buttons of a map in the first screenshot below.

A demo with a Content-Security-Policy must allow the homepage's origin in `script-src` and
`connect-src`. The script's styles are a constructed style sheet, which a `style-src` policy
does not block in Chromium, the only browser tested. Where a policy blocks them, as it does in a
browser too old for constructed style sheets, the script draws nothing rather than an unstyled
bar.

| Attribute | Value | Effect |
|---|---|---|
| `data-demo` | an id from the table above | Required. A missing or unknown id draws nothing. |
| `data-position` | `corner` | A small floating button at the bottom left, instead of the bar. Use it on a full-screen map, where a bar would cover the map or its controls. |
| `data-analytics` | `off` | The script sends no events. |

The visitor can hide the bar or the button. It then stays hidden for that visitor on that demo:
the script keeps one `localStorage` entry, `omsBuildDismissed:<id>`, on the demo's site.

A demo can also link to its prompt on the homepage, for example in its credits:

```html
<a href="https://jaakla.github.io/openmapstack-skills/build/?demo=tallinn-transit">Build this for my area</a>
```

![The bar at the top of a full-screen map](images/build-banner-bar.png)

![The corner button on a full-screen map](images/build-banner-corner.png)

![The dialog on a desktop screen](images/build-banner-dialog.png)

![The dialog on a 360 px wide phone screen](images/build-banner-dialog-mobile.png)

## What the script does on the demo's page

- It loads [`site/build/prompts.json`](../site/build/prompts.json) from the homepage, then
  draws. It is deferred and does not delay the page.
- Everything it draws is inside one `<openmapstack-build>` element with its own shadow root and
  styles. The page's styles do not reach it, and its styles do not reach the page. The element
  is added to `<html>`, after the page's body, so a transform or margin on the body does not
  move the bar.
- It defines no global variables, has no test hook a page could set, sets no cookie and needs
  no other script. Loaded twice, it draws one banner. It does not load `prompts.json` when the visitor
  has hidden the banner, and draws nothing if that file is not one it can read.
- Keys pressed in the banner do not reach the page, so the page's keyboard shortcuts do not
  fire while the visitor types a place name.
- What the visitor types is never written into the page as markup and never sent anywhere.
- The dialog keeps the keyboard focus inside it, closes with Escape and returns the focus to
  the button. A click on the backdrop closes it, but a text selection dragged out of a field
  and released there does not. It works at a width of 360 px.

## What the visitor exposes

Loading the script makes the visitor's browser request `banner.js` and `prompts.json` from
GitHub Pages, which serves the homepage. GitHub sees the visitor's IP address and browser, as
for any page on GitHub Pages. The request for `prompts.json` sends no referrer and no cookie.
On a demo served from another site than `jaakla.github.io`, it still carries the demo's origin
(such as `https://example.org`, without a path) in its `Origin` header, as every cross-site
request does. The request for `banner.js` itself carries whatever referrer the demo's page
allows.

With analytics allowed, the script records two events on demos served from
`https://jaakla.github.io`:

- `build_dialog_opened`, when the visitor opens the dialog;
- `build_prompt_copied`, when the copy button succeeds.

Each event is one request to PostHog in the EU, in the same project as the homepage. It carries
the event name, the demo id and a random number that lives only as long as the page and is not
stored. It carries no page address, referrer, query string, place, field value or prompt text,
and no cookie. It asks PostHog not to look up a location from the IP address and not to create a
person profile. PostHog still receives the IP address and browser of the request.

The script sends nothing when the demo sets `data-analytics="off"`, when the page is not served
over HTTPS from `jaakla.github.io`, when the browser sends Do Not Track or Global Privacy
Control, when it is offline, or when it is automated or a known crawler. These are the
homepage's opt-outs. It does not load the PostHog SDK, so it does not touch a demo's own
analytics.

On the homepage page, the homepage's analytics records `build_prompt_opened`, when a link names a
prompt, and `build_prompt_copied`, each with only the demo's id. See the README.

## Adding a demo

1. Add an entry to [`site/build/prompts.json`](../site/build/prompts.json):
   - `id`: lowercase words joined by hyphens;
   - `label`, `title`, `summary`, `url` (the demo) and `skill` (the skill the prompt needs);
   - `parameters`: `place` first, then the demo's own. Each has a `label`, a one-line `hint` and
     a `placeholder`. It can have a `default`, a `type` (`number` or `url`), a `text` with
     `{value}` that wraps a value, and an `empty` text for when the visitor leaves it blank.
     Without `empty`, a blank field shows its `<placeholder>`. A `number` lists its `units`,
     which are dropped when the visitor types one after the number, so that "20 kWp" does not
     become "20 kWp kWp" in a prompt that already says kWp;
   - `prompt`: the lines of the prompt, with each parameter as `{name}`, used once.
2. Keep two lines in every prompt. One starts with "Replace the demo's sample data:" and says
   which of the demo's data the visitor's sources replace. The last asks the agent to list each
   source with its publisher, licence and date before building.
3. Say in the pull request which of the demo's sources exist worldwide and which the visitor
   must supply. A demo that cannot honestly be repeated elsewhere gets no prompt.
4. Run `python scripts/build_prompt_page.py`. It writes the prompts into
   [`site/build/index.html`](../site/build/index.html).
5. Add the id to `buildDemos` in [`site/analytics.js`](../site/analytics.js) and to the table
   above.
6. Run `node --test tests/site_build_page.test.mjs`,
   `python -m unittest tests.test_project_pages` and
   `python -m unittest tests.test_build_banner_browser`. They fail if the page, the analytics
   allowlist, this table and `prompts.json` differ.

A merge to `main` publishes the change on the homepage, and every demo that loads the script
shows it.
