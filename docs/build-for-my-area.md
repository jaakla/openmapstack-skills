# Build this for my area

The homepage's "Build this for my area" page gives a visitor a prompt that repeats a demo
for a place they choose. A demo links to it with one URL:

```text
https://jaakla.github.io/openmapstack-skills/build/?demo=<id>
```

`<id>` must be one of the ids listed below. A missing or unknown id shows every prompt; the
page never shows the value it was given.

| id | Demo |
|---|---|
| `tallinn-transit` | [Tallinn transit](https://jaakla.github.io/tallinn-transit/) |

## The link in a demo

A demo adds one line to its details or credits area. It is changed in the demo's own
repository, not here:

```html
<a href="https://jaakla.github.io/openmapstack-skills/build/?demo=tallinn-transit">Build this for my area</a>
```

## Adding a prompt

1. Add an `<article class="build-prompt">` to [`site/build/index.html`](../site/build/index.html).
   Its `id` and `data-demo` are both the new id, written in lowercase words joined by hyphens.
   Copy the structure of the existing entry:
   - an editable prompt field;
   - a copy button, which starts `hidden`;
   - the install links to the homepage tabs, and the skill the prompt needs.
2. Write the prompt with the place in angle brackets, such as `<your city or area>`. Put
   one line in it that says which of the demo's sample data to replace and what the
   visitor supplies.
3. Add the same id to `buildDemos` in [`site/analytics.js`](../site/analytics.js), and to
   the table above.
4. Run `node --test tests/site_build_page.test.mjs` and
   `python -m unittest tests.test_project_pages`. They fail if the page and the analytics
   allowlist differ.

## What the page records

With analytics allowed (see the README), the page records only two events:

- `build_prompt_opened`, when a link names a prompt on the page;
- `build_prompt_copied`, when the copy button succeeds.

Each event carries only the demo's id. The prompt text, the place and anything else the
visitor types are never sent, and the recorded page address has no query string. With
analytics blocked or off, the page works the same.
