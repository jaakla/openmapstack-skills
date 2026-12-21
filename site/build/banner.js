/* "Build this for my area": a call to action and a prompt form for OpenMapStack demos.
 *
 * On a demo:  <script src="https://jaakla.github.io/openmapstack-skills/build/banner.js" data-demo="<id>" defer></script>
 *             Options: data-position="corner" (a small floating button), data-analytics="off".
 * On build/:  <script src="./banner.js" data-mode="page" defer></script> turns each prompt into the same form.
 *
 * The prompts come from prompts.json next to this file. An unknown or missing id draws nothing.
 * Everything drawn lives in a shadow root. The script defines no globals, sets no cookies and
 * writes nothing the visitor types into markup. See docs/build-for-my-area.md. */
(() => {
  'use strict';
  const COPIED = 'Prompt copied. Paste it into your agent.';
  const NO_CLIPBOARD = 'Clipboard unavailable. The prompt is selected; copy it with Ctrl+C or ⌘C.';

  // -- pure functions: tests/site_build_page.test.mjs runs this part on its own, so the script
  // needs no test hook. Nothing here touches the page.
  const TOKEN = 'phc_xD88zcSqjcjF2znkMUib6vjghN4CmLpn7CJz3kScQKNz';
  const CAPTURE = 'https://eu.i.posthog.com/i/v0/e/';
  const SCHEMA = 'openmapstack-build-prompts/v1';

  // An entry the form can draw. prompts.json is checked by the tests; this keeps a bad
  // deployment from throwing on a demo's page.
  const text = (value) => typeof value === 'string';
  const optional = (object, keys) => keys.every((key) => !(key in object) || text(object[key]));
  function usable(demo) {
    return text(demo?.id) && text(demo.label) && text(demo.skill)
      && Array.isArray(demo.prompt) && demo.prompt.length > 0 && demo.prompt.every(text)
      && Array.isArray(demo.parameters) && demo.parameters.length > 0
      && demo.parameters.every((parameter) => parameter && typeof parameter === 'object'
        && ['name', 'label', 'hint', 'placeholder'].every((key) => text(parameter[key]))
        && optional(parameter, ['default', 'text', 'empty', 'type'])
        && (!('units' in parameter) || (Array.isArray(parameter.units) && parameter.units.every(text))));
  }
  function demosOf(data) {
    const demos = data?.schema === SCHEMA && Array.isArray(data.demos) ? data.demos : [];
    return new Map(demos.filter(usable).map((demo) => [demo.id, demo]));
  }

  // The prompt: each {name} in the template becomes that parameter's value. An empty value
  // becomes the parameter's "empty" text, or its <placeholder> if it has none. The page
  // without JavaScript shows every parameter as its default or its <placeholder>. A unit the
  // visitor types after a number is dropped, as the template already says it.
  function fill(parameter, value) {
    return (parameter.text ?? '{value}').split('{value}').join(value);
  }
  function unitless(parameter, value) {
    for (const unit of parameter.units ?? []) {
      const rest = value.slice(0, value.length - unit.length);
      if (value.length > unit.length && value.toLowerCase().endsWith(unit.toLowerCase()) && /[0-9\s]$/.test(rest)) {
        return rest.trim();
      }
    }
    return value;
  }
  function render(demo, values = {}, placeholders = false) {
    const parameters = new Map(demo.parameters.map((parameter) => [parameter.name, parameter]));
    return demo.prompt.join('\n').replace(/\{([a-z]+)\}/g, (token, name) => {
      const parameter = parameters.get(name);
      if (!parameter) return token;
      const value = unitless(parameter, String(values[name] ?? parameter.default ?? '').trim());
      if (value) return fill(parameter, value);
      if (!placeholders && 'empty' in parameter) return parameter.empty;
      return fill(parameter, `<${parameter.placeholder}>`);
    });
  }

  // Analytics: the same opt-outs as the homepage, production demos only, and nothing but the
  // event name and the demo id. No SDK, no cookie, no stored identifier, no page address.
  function permitted(env) {
    try {
      const { location, navigator } = env;
      return env.analytics !== 'off' && location.protocol === 'https:' && location.hostname === 'jaakla.github.io'
        && navigator.onLine !== false && !navigator.webdriver
        && !/bot|crawler|spider|headless|playwright|lighthouse/i.test(navigator.userAgent)
        && navigator.doNotTrack !== '1' && !navigator.globalPrivacyControl;
    } catch { return false; }
  }
  function payload(event, demo, visit) {
    return { api_key: TOKEN, event, distinct_id: visit, properties: {
      demo, site: 'build-banner', $lib: 'openmapstack-build-banner',
      $process_person_profile: false, $geoip_disable: true } };
  }
  // -- end of the pure functions

  const script = document.currentScript;
  if (!script?.src) return;
  const here = new URL('.', script.src);
  const home = new URL('../', here);
  const pageMode = script.dataset.mode === 'page';

  function load() {
    return fetch(new URL('prompts.json', here), { credentials: 'omit', referrerPolicy: 'no-referrer' })
      .then((response) => (response.ok ? response.json() : null))
      .then(demosOf)
      .catch(() => new Map());
  }

  function element(tag, attributes = {}, ...children) {
    const node = document.createElement(tag);
    for (const [name, value] of Object.entries(attributes)) {
      if (value === true) node.setAttribute(name, '');
      else if (value !== false && value != null) node.setAttribute(name, String(value));
    }
    node.append(...children);
    return node;
  }

  // On a demo the host element resets everything it would inherit from the page; on build/ it
  // inherits the page's own type.
  const HOST = {
    banner: ':host { all: initial !important; display: contents !important; }',
    page: ':host { display: block; }',
  };
  const STYLE = `
.root { font: 15px/1.45 system-ui, -apple-system, "Segoe UI", Roboto, sans-serif; color: #101c2d; }
.root.page { font: inherit; color: inherit; }
* { box-sizing: border-box; }
[hidden] { display: none !important; }
button, input, textarea { font: inherit; color: inherit; margin: 0; }
a { color: #075c65; }
code { font: 0.92em ui-monospace, SFMono-Regular, Menlo, Consolas, monospace; }
.cta { cursor: pointer; border: 0; border-radius: 6px; background: #075c65; color: #fff; font-weight: 600; padding: 7px 14px; }
.cta:hover { background: #054a52; }
button:focus-visible, a:focus-visible, input:focus-visible, textarea:focus-visible { outline: 3px solid #f2a900; outline-offset: 2px; }
.dismiss { cursor: pointer; border: 0; background: transparent; color: inherit; width: 32px; height: 32px; border-radius: 6px; font-size: 20px; line-height: 1; padding: 0; flex: none; }
.dismiss:hover { background: rgba(0, 0, 0, 0.08); }
.bar { position: fixed; z-index: 2147483000; top: 0; left: 0; right: 0; display: flex; align-items: center; gap: 8px 12px;
  flex-wrap: wrap; padding: 6px 8px 6px 12px; background: #f7fafa; border-bottom: 1px solid #cbd9dc; box-shadow: 0 1px 4px rgba(0, 0, 0, 0.12); }
.bar .hint { flex: 1 1 12em; min-width: 0; color: #44576a; }
.bar .dismiss { margin-left: auto; }
.corner { position: fixed; z-index: 2147483000; left: 12px; bottom: 32px; display: flex; align-items: center; gap: 2px;
  padding: 3px; background: #fff; border-radius: 9px; box-shadow: 0 2px 10px rgba(0, 0, 0, 0.25); max-width: calc(100vw - 24px); }
.corner .dismiss { width: 28px; height: 28px; font-size: 18px; }
dialog { width: min(640px, calc(100vw - 16px)); max-height: calc(100dvh - 16px); padding: 0; border: 0; border-radius: 10px;
  color: #101c2d; background: #fff; box-shadow: 0 12px 40px rgba(0, 0, 0, 0.35); overflow: auto; }
dialog::backdrop { background: rgba(10, 20, 30, 0.55); }
.panel { padding: 18px 20px 20px; display: grid; gap: 12px; }
.head { display: flex; align-items: flex-start; gap: 12px; }
.head h2 { margin: 0; font-size: 20px; line-height: 1.25; flex: 1; }
.intro, .foot, .hint-text, .note, .status { margin: 0; }
.foot, .hint-text, .note { color: #44576a; font-size: 0.9em; }
.form { display: grid; gap: 12px; }
.field { display: grid; gap: 3px; }
.field label { font-weight: 600; }
input, textarea { width: 100%; border: 1px solid #9db9bd; border-radius: 6px; padding: 7px 9px; background: #fff; color: #101c2d; }
textarea { min-height: 11em; resize: vertical; font: 13px/1.5 ui-monospace, SFMono-Regular, Menlo, Consolas, monospace; }
.actions { display: flex; flex-wrap: wrap; align-items: center; gap: 8px 12px; }
.note button, .link-button { cursor: pointer; border: 0; background: none; padding: 0; color: #075c65; text-decoration: underline; }
.status { font-weight: 600; color: #1d6b37; min-height: 1.45em; }
@media (max-width: 480px) { .panel { padding: 14px; } .bar .hint { flex-basis: 100%; order: 3; font-size: 0.9em; } }
`;

  // The form shared by the dialog and the page: one field per parameter, the live prompt, copy.
  function form(demo, onCopy) {
    const fields = demo.parameters.map((parameter) => {
      const id = `oms-${parameter.name}`;
      const number = parameter.type === 'number';
      const input = element('input', {
        id, name: parameter.name, type: number ? 'text' : parameter.type === 'url' ? 'url' : 'text',
        inputmode: number ? 'decimal' : null, autocomplete: parameter.name === 'place' ? 'address-level2' : 'off',
        spellcheck: 'false', maxlength: parameter.type === 'url' ? 2048 : 300, 'aria-describedby': `${id}-hint`,
      });
      input.value = parameter.default ?? '';
      return { parameter, input, node: element('div', { class: 'field' },
        element('label', { for: id }, parameter.label),
        input,
        element('p', { id: `${id}-hint`, class: 'hint-text' }, parameter.hint)) };
    });
    const values = () => Object.fromEntries(fields.map(({ parameter, input }) => [parameter.name, input.value]));
    const preview = element('textarea', { id: 'oms-prompt', rows: 10, spellcheck: 'false', 'aria-describedby': 'oms-prompt-hint' });
    const regenerate = element('button', { type: 'button' }, 'Write it again from the fields');
    const note = element('p', { class: 'note', hidden: true },
      'You edited the prompt, so the fields above no longer change it. ', regenerate);
    const copy = element('button', { type: 'button', class: 'cta' }, 'Copy prompt');
    const status = element('p', { class: 'status', role: 'status', 'aria-live': 'polite' });
    let edited = false;
    const update = () => { if (!edited) preview.value = render(demo, values()); };
    preview.value = render(demo, values());
    fields.forEach(({ input }) => input.addEventListener('input', () => { status.textContent = ''; update(); }));
    preview.addEventListener('input', () => {
      edited = preview.value !== render(demo, values());
      note.hidden = !edited;
      status.textContent = '';
    });
    regenerate.addEventListener('click', () => { edited = false; note.hidden = true; update(); preview.focus(); });
    copy.addEventListener('click', async () => {
      try {
        await navigator.clipboard.writeText(preview.value);
        status.textContent = COPIED;
        onCopy();
      } catch {
        preview.focus();
        preview.select();
        status.textContent = NO_CLIPBOARD;
      }
    });
    const node = element('div', { class: 'form' },
      ...fields.map(({ node: field }) => field),
      element('div', { class: 'field' },
        element('label', { for: 'oms-prompt' }, 'Prompt'),
        preview,
        element('p', { id: 'oms-prompt-hint', class: 'hint-text' }, 'It changes as you fill in the fields. You can also edit it here.'),
        note),
      element('div', { class: 'actions' }, copy, status));
    return { node, first: fields[0]?.input };
  }

  // A constructed style sheet applies on a page whose Content-Security-Policy blocks inline
  // styles; a <style> element is the fallback for browsers without one. The banner checks that
  // its styles applied before it stays on the page.
  function shadow(host, kind) {
    const root = host.attachShadow({ mode: 'open' });
    const css = HOST[kind] + STYLE;
    let adopted = false;
    try {
      if ('adoptedStyleSheets' in root && typeof CSSStyleSheet === 'function') {
        const sheet = new CSSStyleSheet();
        sheet.replaceSync(css);
        root.adoptedStyleSheets = [sheet];
        adopted = true;
      }
    } catch { /* use the <style> element */ }
    if (!adopted) root.append(element('style', {}, css));
    const wrapper = element('div', { class: kind === 'page' ? 'root page' : 'root' });
    root.append(wrapper);
    return { root, wrapper };
  }

  if (pageMode) {
    // build/index.html: ?demo=<id> shows only that prompt. The value is only compared with the
    // page's own ids and is never written into the page.
    const articles = Array.from(document.querySelectorAll('.build-prompt[data-demo]'));
    let requested = null;
    try { requested = new URLSearchParams(location.search).get('demo'); } catch { /* show the list */ }
    const selected = articles.map((article) => article.dataset.demo).find((id) => id === requested) || null;
    const track = (name, demo) => window.omsAnalytics?.track(name, { demo });
    if (selected) {
      articles.forEach((article) => { article.hidden = article.dataset.demo !== selected; });
      const all = document.querySelector('.build-all');
      if (all) all.hidden = false;
      track('build_prompt_opened', selected);
    } else if (requested !== null) {
      const notice = document.querySelector('.build-notice');
      if (notice) notice.hidden = false;
    }
    load().then((demos) => {
      for (const article of articles) {
        const demo = demos.get(article.dataset.demo);
        const holder = article.querySelector('.build-form');
        if (!demo || !holder || holder.shadowRoot) continue;
        try {
          // Build the form before the shadow root hides the text fallback.
          const { node } = form(demo, () => track('build_prompt_copied', demo.id));
          shadow(holder, 'page').wrapper.append(node);
        } catch { /* this prompt keeps its text form */ }
      }
    }).catch(() => {});
    return;
  }

  // On a demo: nothing to do, and nothing fetched, without an id, when the visitor hid the
  // banner, when the script already drew one, or without a <dialog>.
  const id = script.dataset.demo;
  const key = `omsBuildDismissed:${id}`;
  const dismissed = () => { try { return localStorage.getItem(key) === '1'; } catch { return false; } };
  const drawn = () => document.querySelector('openmapstack-build') !== null;
  if (!id || dismissed() || drawn() || typeof HTMLDialogElement !== 'function') return;
  const corner = script.dataset.position === 'corner';
  const env = { location, navigator, analytics: script.dataset.analytics };
  const visit = globalThis.crypto?.randomUUID?.() ?? Math.random().toString(36).slice(2);
  function send(event) {
    if (!permitted(env)) return;
    try {
      fetch(CAPTURE, { method: 'POST', keepalive: true, credentials: 'omit', referrerPolicy: 'no-referrer',
        headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(payload(event, id, visit)) }).catch(() => {});
    } catch { /* Analytics never interrupts the demo. */ }
  }

  const draw = (demos) => {
    const demo = demos.get(id);
    // A second copy of the script, loaded before this one drew, stops here.
    if (!demo || dismissed() || drawn()) return;
    const host = document.createElement('openmapstack-build');
    const { root, wrapper } = shadow(host, 'banner');

    const open = element('button', { type: 'button', class: 'cta', 'aria-haspopup': 'dialog' }, 'Build this for my area');
    const hide = element('button', { type: 'button', class: 'dismiss', 'aria-label': 'Hide “Build this for my area”',
      title: 'Hide' }, '×');
    const cta = corner
      ? element('div', { class: 'corner' }, open, hide)
      : element('div', { class: 'bar', role: 'region', 'aria-label': 'Build this for my area' },
        open, element('span', { class: 'hint' }, 'Create a prompt for your own agent'), hide);

    const close = element('button', { type: 'button', class: 'dismiss', 'aria-label': 'Close' }, '×');
    const { node, first } = form(demo, () => send('build_prompt_copied'));
    const install = new URL('#install', home).href;
    const all = new URL('./', here).href;
    const dialog = element('dialog', { 'aria-labelledby': 'oms-title', 'aria-describedby': 'oms-intro' },
      element('div', { class: 'panel' },
        element('div', { class: 'head' }, element('h2', { id: 'oms-title' }, 'Build this for my area'), close),
        element('p', { id: 'oms-intro', class: 'intro' },
          `Make a prompt that asks your AI coding agent to repeat the ${demo.label} demo for a place you choose. `
          + 'Fill in the fields, check the prompt, then copy it into your agent.'),
        node,
        element('p', { class: 'foot' }, 'Needs the ', element('code', {}, demo.skill), ' skill. ',
          element('a', { href: install, target: '_blank', rel: 'noopener noreferrer' }, 'Install it from the OpenMapStack homepage'),
          '. ', element('a', { href: all, target: '_blank', rel: 'noopener noreferrer' }, 'All prompts'), '.')));

    open.addEventListener('click', () => {
      dialog.showModal();
      first?.focus();
      send('build_dialog_opened');
    });
    close.addEventListener('click', () => dialog.close());
    dialog.addEventListener('close', () => open.focus());
    // A click on the backdrop closes the dialog, but only when the press started there too: a
    // text selection dragged out of a field and released on the backdrop keeps it open.
    const onBackdrop = (event) => {
      const box = dialog.getBoundingClientRect();
      return event.target === dialog && (event.clientX < box.left || event.clientX >= box.right
        || event.clientY < box.top || event.clientY >= box.bottom);
    };
    let pressedOnBackdrop = false;
    dialog.addEventListener('pointerdown', (event) => { pressedOnBackdrop = onBackdrop(event); });
    dialog.addEventListener('click', (event) => {
      if (pressedOnBackdrop && onBackdrop(event)) dialog.close();
      pressedOnBackdrop = false;
    });
    // Keys pressed in the banner do not reach the page: its shortcuts would see the banner, not an
    // input, as the target. This includes the keyup of the Escape that closed the dialog.
    for (const type of ['keydown', 'keyup', 'keypress']) wrapper.addEventListener(type, (event) => event.stopPropagation());
    dialog.addEventListener('keydown', (event) => {
      if (event.key !== 'Tab') return;
      const focusable = Array.from(dialog.querySelectorAll('button, input, textarea, a[href]'))
        .filter((item) => !item.closest('[hidden]') && !item.disabled);
      const index = focusable.indexOf(root.activeElement);
      const next = event.shiftKey ? (index <= 0 ? focusable.length - 1 : -1) : (index === focusable.length - 1 ? 0 : -1);
      if (next >= 0) { event.preventDefault(); focusable[next].focus(); }
    });
    hide.addEventListener('click', () => {
      try { localStorage.setItem(key, '1'); } catch { /* hidden for this visit only */ }
      host.remove();
    });

    wrapper.append(cta, dialog);
    // On <html>, not <body>: a transform or margin on the page's body would move a fixed bar.
    document.documentElement.append(host);
    // Styles the page blocked: draw nothing rather than an unstyled button in the page.
    if (getComputedStyle(cta).position !== 'fixed') host.remove();
  };
  load().then(draw).catch(() => {});
})();
