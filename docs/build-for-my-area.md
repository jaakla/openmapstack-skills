# Build this for my area

"Build this for my area" gives a visitor of a demo a prompt that repeats the demo for a place
they choose. A demo adds one script line. The script draws a small card on the demo; the card
opens a dialog that shows the prompt as text, with the parts to fill in marked. The visitor
types in those parts and copies the prompt into their AI coding agent.

There is no separate page of prompts. The old address
`https://jaakla.github.io/openmapstack-skills/build/`, with or without `?demo=<id>`, redirects to
the homepage, so that published links do not end in an error. The homepage does not link the
prompts, and a phone gets none: the banner is the only way in.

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
| `toompea-3d` | [Toompea 3D atlas](https://jaakla.github.io/openmapstack-samples/toompea-3d/) |
| `estonia-embeddings-browser` | [Estonia embeddings](https://jaakla.github.io/openmapstack-samples/estonia-embeddings-browser/) |
| `urban-network-audit` | [Urban network audit](https://jaakla.github.io/openmapstack-samples/urban-network-audit/) |

The other samples of the gallery have no prompt; [Samples without a prompt](#samples-without-a-prompt) says why.

## The script line in a demo

A demo is changed in its own repository, not here. It adds one line, with its id:

```html
<script src="https://jaakla.github.io/openmapstack-skills/build/banner.js" data-demo="tallinn-transit" defer></script>
```

The script draws a small card at the top centre of the page, over the page's content. It is
about 400 px wide and 80 px high, 12 px below the top edge, so at a width of 1280 px it leaves
more than 420 px free at each end of a header. It does not move the page's content; it covers
what lies under it. A demo whose header holds its own controls can put the card below the header
with `data-top` (see the table below).

The card has a teal panel with a map pin at its left edge, and says only:

- the button "Prompt for your area", with a sparkle and an arrow, which opens the dialog;
- "Free", beside a struck-out payment card;
- "Claude Code · Codex · Cursor · + more".

Each name is an agent the `skills` installer pinned in the README installs for. Check the names
against that installer's list and the vendors' pages when the pin changes.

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

**Minimising.** The cross on the card collapses it to a small teal tab at the top edge (or at
the `data-top` distance), about 110 px wide and 26 px high, with a sparkle and the text "Your
area". A click on the tab brings the card back. The script keeps the choice for that visitor on
that demo in one `localStorage` entry, `omsBuildMinimised:<id>`, on the demo's site, and removes it when the card is restored. A
visitor who minimised the card gets the tab at once on the next visit, without the wait and
without the slide. A visitor who hid the earlier banner for good (`omsBuildDismissed:<id>`) gets
the tab too.

**Phones.** On a screen narrower than 640 px the script draws nothing and does not load
`prompts.json`, so a phone has no way to the prompts. A window made narrower than 640 px later
hides the card and the tab.

A demo with a Content-Security-Policy must allow the homepage's origin in `script-src` and
`connect-src`. The script's styles are a constructed style sheet, which a `style-src` policy
does not block in Chromium, the only browser tested. Where a policy blocks them, as it does in a
browser too old for constructed style sheets, the script draws nothing rather than an unstyled
card. The same check removes the card, or the tab, when the banner's own style sheet does not
give it `position: fixed` and a `top` within half a pixel of its distance from the top. It reads
that style, not where the card is drawn: a page that moves the card through `<html>`, with a
`transform` or `will-change` there, keeps the banner where the page puts it.

| Attribute | Value | Effect |
|---|---|---|
| `data-demo` | an id from the table above | Required. A missing or unknown id draws nothing. |
| `data-delay` | seconds, default `6` | The shortest time after the script ran before use of the page brings the card. |
| `data-fallback-delay` | seconds, default `30` | The time the page must be visible before the card appears without any use. |
| `data-top` | whole pixels from `0` to `240` | The distance of the card and of the minimised tab below the top edge of the window; they do not scroll with the page. Without it the card is 12 px below the top edge and the tab is at the top edge. |
| `data-analytics` | `off` | The script sends no events. |

A delay that is not a number from 0 up gives the default.

A demo whose header holds its main controls sets `data-top` to a distance just below the header,
for example `data-top="96"`: the card and the tab then sit 96 px below the top edge, still
centred, and the header's controls stay free. The tab keeps its shape, flat at the top, so it
hangs from the lower edge of the header. Keep the value near the header's height: the card is
about 80 px high, and a larger distance can put it below the bottom of a short window. A value
that is not a whole number from 0 to 240, such as `96px`, `9.5`, `-1` or `500`, gives the
places above, without an error. There are no named positions.

`data-position` is no longer read: the full-width bar and the corner button are gone, and a demo
that still sends `data-position="corner"` gets the same top-centre card. The attribute can be
removed from the demo's script line.

![The card at the top centre of a full-screen map](images/build-banner-card.png)

![The tab the cross leaves at the top edge](images/build-banner-tab.png)

## The dialog

![The dialog, with the place filled in and the optional part switched on](images/build-banner-dialog.png)

The dialog is titled "Prompt for your area" and is at most 600 px wide. It holds:

- **The headline.** The first paragraph of the prompt, in larger type. Each parameter the
  visitor must give is a marked part in the sentence, edited in place: click it and type. Enter
  goes to the next part, and from the last one to the copy button; Tab does the same and also
  stops at the switches. A part that is not filled in shows its placeholder in an orange, dashed
  "to fill" style. A part with a default shows the default. When the visitor empties it, the
  default takes its place at once and is the part's text again when the focus leaves.
- **One hint line** under the headline, with the label and hint of the part in focus.
- **Optional parameters** as switches. Switching one on shows one input with its hint; switching
  it off clears it. An optional part that is on but empty leaves the prompt as it is without it.
- **The rest of the prompt**, folded under "The rest of the prompt, N more paragraphs". It is
  always part of what is copied, and it changes as the values change.
- **The footer:** the copy button, the state ("1 to fill", "Ready", or "Copied" after a copy)
  and "Paste it into Claude Code, Codex, Cursor or another agent." Under them, in small type and
  in view without unfolding: "Needs the open-map-stack skill. Install it from the OpenMapStack
  homepage."

Only the marked parts and the optional inputs can be edited; there is no free text box. The
dialog does not say "Free": copying a prompt costs nothing, and the agent it is pasted into may
not be free. The card keeps its "Free" label.

Every required parameter is visible without unfolding. The headline is the prompt's paragraphs
up to the last one that holds a required parameter: one paragraph for every demo but
`tallinn-tram-options`, which shows two because its line options are named in its second paragraph. The prompt
texts were not reordered for this. `tests/site_build_banner.test.mjs` checks the rule on every
entry, and allows at most two headline paragraphs.

The copied text is what `render()` in `banner.js` returns, the same as before this dialog.
[`tests/fixtures/build_prompt_texts.json`](../tests/fixtures/build_prompt_texts.json) holds the
texts the earlier renderer gave for sets of values on every entry; a node test compares
`render()` with them, and a browser test types the same values into the dialog and compares
what it copies.

A value is one line of at most 300 characters. In a marked part, a run of white space (spaces,
a tab, a no-break space, a line end) becomes one space. At 300 characters a typed character is
refused: the text and the caret stay as they were. A longer paste goes in as far as it fits. A
word that an input method is still composing is never cut part-way; the text is cut when the
composition ends. The earlier form kept inner double spaces, so for such values the copied text
differs from what it gave; for all others it is the same.

A marked part is a `contenteditable="plaintext-only"` element with the role `textbox`, the
parameter's label as its name, the hint line as its description and its placeholder as
`aria-placeholder`. A switch is named by its label; the "+" or "✓" before it is hidden from that
name, and `aria-pressed` carries the state. A browser without
`plaintext-only` gets an ordinary editable element; in both, a paste is inserted as plain text
on one line, formatting commands and line breaks are refused, and a drop is ignored. Where the
clipboard cannot be written, the whole prompt appears in a read-only box, selected, to copy by
hand. Under `prefers-reduced-motion` nothing in the dialog fades or moves. With every optional
part on, the dialog fits a 1280 × 800 window without scrolling for every demo; the tallest,
`tallinn-tram-options`, is about 690 px high.

The dialog is in an element of its own, `<openmapstack-build-dialog>`, which goes into `<body>`
when the dialog first opens; the card's `<openmapstack-build>` stays on `<html>`. Firefox cannot
delete or replace text in an editable part whose shadow host lies outside `<body>`. An open
modal dialog is in the browser's top layer, so a transform, margin or scroll position of the
body does not move it. A page that replaces its body, or its body's content, drops that element;
the next click on the card puts it back, with what the visitor had typed.
`OPENMAPSTACK_BANNER_BROWSER=firefox python -m unittest tests.test_build_banner_browser` runs
the tests in Firefox, and `pages.yml` runs them in both browsers. Every test runs in both unless
`CHROMIUM_ONLY` in the test file names it with a reason; two do, because they need the test map.

## What the script does on the demo's page

- It loads [`site/build/prompts.json`](../site/build/prompts.json) from the homepage, then
  waits for the visitor's interest before it draws. It is deferred and does not delay the page.
- Everything it draws is inside two elements, `<openmapstack-build>` for the card and
  `<openmapstack-build-dialog>` for the dialog, each with its own shadow root and
  styles. The page's styles do not reach them, and their styles do not reach the page. The
  card's element is added to `<html>`, after the page's body, so a transform or margin on the
  body does not move the card.
- It defines no global variables, has no test hook a page could set, sets no cookie and needs
  no other script. Loaded twice, it draws one banner. It does not load `prompts.json` on a phone, and draws nothing if that file is not one it can read.
- Keys pressed in the banner do not reach the page, so the page's keyboard shortcuts do not
  fire while the visitor types a place name.
- What the visitor types is never written into the page as markup and never sent anywhere.
- The dialog keeps the keyboard focus inside it, closes with Escape and returns the focus to
  the button. A click on the backdrop closes it, but a text selection dragged out of a part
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

## Adding a demo

1. Add an entry to [`site/build/prompts.json`](../site/build/prompts.json):
   - `id`: lowercase words joined by hyphens;
   - `label`, `title`, `summary`, `url` (the demo) and `skill` (the skill the prompt needs);
   - `parameters`: `place` first, then the demo's own. Each has a `label`, a one-line `hint` and
     a `placeholder`. A parameter with an `empty` text is optional: it is a switch in the
     dialog, `empty` is what the prompt says without it, and its `text` wraps the value with
     `{value}`. Every other parameter is required and is a marked part of the headline; it can
     have a `default`, and without a value the copied prompt shows its `<placeholder>`. A
     `type` is `number` or `url`. A `number` lists its `units`, which are dropped when the
     visitor types one after the number, so that "20 kWp" does not become "20 kWp kWp" in a
     prompt that already says kWp;
   - `prompt`: the paragraphs of the prompt, with each parameter as `{name}`, used once. Put
     the required parameters in the first paragraph, or at most in the first two: the dialog
     shows every paragraph up to the last one with a required parameter, and folds the rest.
2. Keep two lines in every prompt. One starts with "Replace the demo's sample data:" and says
   which of the demo's data the visitor's sources replace. The last asks the agent to list each
   source with its publisher, licence and date before building.
3. Say in the pull request which of the demo's sources exist worldwide and which the visitor
   must supply. A demo that cannot honestly be repeated elsewhere gets no prompt: add it to
   [Samples without a prompt](#samples-without-a-prompt) with the reason.
4. Add the id to the table above, and remove its row from
   [Samples without a prompt](#samples-without-a-prompt) if it has one.
5. Add cases for the entry to
   [`tests/fixtures/build_prompt_texts.json`](../tests/fixtures/build_prompt_texts.json): sets of
   values, with `"text": ""`. Run
   `OPENMAPSTACK_UPDATE_PROMPT_TEXTS=1 node --test tests/site_build_banner.test.mjs` to write the
   texts, and read them before you commit. The same command rewrites the texts when a prompt is
   reworded on purpose.
6. Run `node --test tests/site_build_banner.test.mjs`,
   `python -m unittest tests.test_project_pages` and
   `python -m unittest tests.test_build_banner_browser`. They fail if this table, the recorded
   texts and `prompts.json` differ, or if a required parameter would be folded away.

A merge to `main` publishes the change on the homepage, and every demo that loads the script
shows it.

## Samples without a prompt

A sample gets a prompt only if its analysis can honestly be repeated elsewhere. These samples of
the [gallery](https://jaakla.github.io/openmapstack-samples/) have none. `detailplaneering` and
`nuclear-siting` fail that test on a source. `battlefield-visibility` and `lembitu-insolatsioon`
are left out for another reason: a repeat would pass for something their own pages say they are
not. The two external samples are hosted outside the gallery's repository and were read from
their public pages only, so no prompt was written for them. The reasons are as read in December
2026 (issue 228); a sample that changes can be read again.

| id | Why it has no prompt |
|---|---|
| `battlefield-visibility` | A simulation, not a finding about a place: its drones and their movement are simulated. The page itself says the zones are simulated and not operational, and that a zone with no visibility found does not establish safety. A prompt can ask for those labels but cannot make them stay, and the result would be a safety-coded map of a real place. A source is not the reason: open laser scanning fine enough for a 1 m surface exists in many countries, and the `toompea-3d` prompt stops where there is none. |
| `detailplaneering` | The page is one detailed plan's own drawings in 3D. They were recovered from layered vector files by rules written for those files: named drawing layers, printed coordinate crosses and a table transcribed by hand. A plan published as a scan gives nothing to recover. The sample records the reuse terms of the plan's documents as not verified. |
| `lembitu-insolatsioon` | A screening for one planning procedure against one national sunlight guideline, with a hypothetical building layout. One of its two analyses checks the noise assessment of the neighbouring mill's plan, which no other site has. The page says its result does not replace a sunlight assessment and that the plan needs a separate noise assessment. |
| `nuclear-siting` | A catalogue of one legal procedure: its criteria and thresholds come mostly from the screening table of Estonia's state special plan and from the 2023 nationwide analysis behind it. Several of its applied exclusions rest on registers that are often not open elsewhere, such as defence structures with their zones and underground mining areas, or on legal categories of Estonia and its region, such as limited-conservation areas and woodland key habitats. Elsewhere an agent would have to invent thresholds or reuse Estonia's, unless that country publishes its own. |
| `tartu-sillad` | Hosted outside the gallery's repository. Its repository is not public, so its manifest and findings file were not read; its two public pages were. The landing page says that the code and the source data of its citywide screening model are not in the repository, and that the screening scales daily use from one 2020 count on an existing bridge. No prompt was written from the pages alone. |
| `urban-heat-dashboard` | Hosted outside the gallery's repository. No public repository is linked for it, so only its public page was read. Its analysis rests on dense temperature measurements across one city, which are rare. No prompt was written from the page alone. |
