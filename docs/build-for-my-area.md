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

The script draws a small card at the top centre of the page, over the page's content. It is
about 400 px wide and 80 px high, 12 px below the top edge, so at a width of 1280 px it leaves
more than 420 px free at each end of a header. It does not move the page's content; it covers
what lies under it.

The card has a teal panel with a map pin at its left edge, and says only:

- the button "Prompt for your area", with a sparkle and an arrow, which opens the dialog;
- "Free", beside a struck-out payment card;
- "Claude Code · Codex · Cursor · + more".

The dialog keeps the title "Build this for my area" and adds one sentence: "Free: it runs in
your own agent, with no account, and nothing you type is sent to us." Under the copy button it
names the agents in full: "Works in your own agent: Claude Code, Codex, Antigravity, GitHub
Copilot, Cursor." Each name is an agent the `skills` installer pinned in the README installs
for. Check the names against that installer's list and the vendors' pages when the pin changes.

Every icon is an inline SVG path the script draws itself. It loads no image, no vendor logo and
no font: the text uses the visitor's system font. The region, the cross and the tab keep
descriptive accessible names ("Build this for my area", "Minimise …", "Your area: show …")
although the visible text is short.

**When the card appears.** Nothing is drawn when the page loads. The card appears when the
visitor has used the page (a press of the pointer, the wheel, a scroll, a key or a touch) and 6
seconds have passed since the script ran. A visitor who only reads gets it once the page has been
visible for 30 seconds; time in a background tab does not count. The card drops in over less
than half a second, or appears without movement when the visitor's system asks for reduced
motion. The listeners for use are passive, read nothing from the event, send nothing, and are
removed at the first use.

**Minimising.** The cross on the card collapses it to a small teal tab at the top edge, about
110 px wide and 26 px high, with a sparkle and the text "Your area". A click on the tab brings
the card back. The script keeps the choice for that visitor on that demo in one `localStorage`
entry, `omsBuildMinimised:<id>`, on the demo's site, and removes it when the card is restored. A
visitor who minimised the card gets the tab at once on the next visit, without the wait and
without the slide. A visitor who hid the earlier banner for good (`omsBuildDismissed:<id>`) gets
the tab too.

**Phones.** On a screen narrower than 640 px the script draws nothing and does not load
`prompts.json`. The [Build this for my area](https://jaakla.github.io/openmapstack-skills/build/)
page is the way to the prompts there. A window made narrower than 640 px later hides the card
and the tab.

A demo with a Content-Security-Policy must allow the homepage's origin in `script-src` and
`connect-src`. The script's styles are a constructed style sheet, which a `style-src` policy
does not block in Chromium, the only browser tested. Where a policy blocks them, as it does in a
browser too old for constructed style sheets, the script draws nothing rather than an unstyled
card.

| Attribute | Value | Effect |
|---|---|---|
| `data-demo` | an id from the table above | Required. A missing or unknown id draws nothing. |
| `data-delay` | seconds, default `6` | The shortest time after the script ran before use of the page brings the card. |
| `data-fallback-delay` | seconds, default `30` | The time the page must be visible before the card appears without any use. |
| `data-analytics` | `off` | The script sends no events. |

A delay that is not a number from 0 up gives the default. `data-position` is no longer read: the
full-width bar and the corner button are gone, and a demo that still sends
`data-position="corner"` gets the same top-centre card. The attribute can be removed from the
demo's script line.

A demo can also link to its prompt on the homepage, for example in its credits:

```html
<a href="https://jaakla.github.io/openmapstack-skills/build/?demo=tallinn-transit">Build this for my area</a>
```

![The card at the top centre of a full-screen map](images/build-banner-card.png)

![The tab the cross leaves at the top edge](images/build-banner-tab.png)

![The dialog on a desktop screen](images/build-banner-dialog.png)

## What the script does on the demo's page

- It loads [`site/build/prompts.json`](../site/build/prompts.json) from the homepage, then
  waits for the visitor's interest before it draws. It is deferred and does not delay the page.
- Everything it draws is inside one `<openmapstack-build>` element with its own shadow root and
  styles. The page's styles do not reach it, and its styles do not reach the page. The element
  is added to `<html>`, after the page's body, so a transform or margin on the body does not
  move the card.
- It defines no global variables, has no test hook a page could set, sets no cookie and needs
  no other script. Loaded twice, it draws one banner. It does not load `prompts.json` on a phone, and draws nothing if that file is not one it can read.
- Keys pressed in the banner do not reach the page, so the page's keyboard shortcuts do not
  fire while the visitor types a place name.
- What the visitor types is never written into the page as markup and never sent anywhere.
- The dialog keeps the keyboard focus inside it, closes with Escape and returns the focus to
  the button. A click on the backdrop closes it, but a text selection dragged out of a field
  and released there does not. It fits a width of 360 px, for a window made narrow while it is
  open.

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
