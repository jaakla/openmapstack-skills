/* "Build this for my area": a call to action and a prompt form for OpenMapStack demos.
 *
 * On a demo:  <script src="https://jaakla.github.io/openmapstack-skills/build/banner.js" data-demo="<id>" defer></script>
 *             It draws a small card at the top centre once the visitor has used the page, and nothing
 *             on a phone. Options: data-delay and data-fallback-delay (seconds), data-analytics="off".
 * On build/:  <script src="./banner.js" data-mode="page" defer></script> turns each prompt into the same form.
 *
 * The prompts come from prompts.json next to this file. An unknown or missing id draws nothing.
 * Everything drawn lives in a shadow root. The script defines no globals, sets no cookies and
 * writes nothing the visitor types into markup. See docs/build-for-my-area.md. */
(() => {
  'use strict';
  const COPIED = 'Prompt copied. Paste it into your agent.';
  const NO_CLIPBOARD = 'Clipboard unavailable. The prompt is selected; copy it with Ctrl+C or ⌘C.';
  const TITLE = 'Build this for my area';
  const PROMPT = 'Prompt for your area';
  // Names as the vendors write them; each is an agent the pinned `skills` installer supports.
  const NAMES = 'Claude Code · Codex · Cursor · + more';
  const AGENTS = 'Works in your own agent: Claude Code, Codex, Antigravity, GitHub Copilot, Cursor.';
  const TERMS = 'Free: it runs in your own agent, with no account, and nothing you type is sent to us.';
  // The icons: our own drawings, as path data. A path that starts with a space is a stroke.
  const SPARK = ['0 0 24 24', 'M10 3c.5 4.3 2.2 6 6.5 6.5C12.2 10 10.5 11.7 10 16c-.5-4.3-2.2-6-6.5-6.5C7.8 9 9.5 7.3 10 3z',
    'M18 13.5c.25 2.1 1.150 3 3.250 3.250-2.1.25-3 1.150-3.250 3.250-.25-2.1-1.150-3-3.250-3.250 2.1-.25 3-1.150 3.250-3.250z',
    'M18.5 2.5c.15 1.3.7 1.850 2 2-1.3.15-1.850.7-2 2-.15-1.3-.7-1.850-2-2 1.3-.15 1.850-.7 2-2z'];
  const PIN = ['0 0 20 20', ' M10 18s6-5.4 6-10A6 6 0 0 0 4 8c0 4.6 6 10 6 10z', 'M10 5.8a2.2 2.2 0 1 0 0 4.4 2.2 2.2 0 0 0 0-4.4z'];
  const NO_CARD = ['0 0 22 20', ' M4 4.5h14a2 2 0 0 1 2 2v7a2 2 0 0 1-2 2H4a2 2 0 0 1-2-2v-7a2 2 0 0 1 2-2zM2 8.5h18M4 18L18 2'];
  const ARROW = ['0 0 16 16', ' M3 8h9M8.5 4.5L12 8l-3.5 3.5'];
  const CROSS = ['0 0 16 16', ' M4 4l8 8M12 4l-8 8'];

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
  // A delay attribute in seconds; anything but a number from 0 up gives the default.
  function milliseconds(value, standard) {
    const number = typeof value === 'string' && value.trim() ? Number(value) : NaN;
    return (Number.isFinite(number) && number >= 0 ? number : standard) * 1000;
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
  function icon([box, ...paths]) {
    const NS = 'http://www.w3.org/2000/svg';
    const svg = document.createElementNS(NS, 'svg');
    svg.setAttribute('viewBox', box);
    svg.setAttribute('aria-hidden', 'true');
    for (const d of paths) {
      const path = document.createElementNS(NS, 'path');
      path.setAttribute('d', d.trim());
      if (d.startsWith(' ')) path.setAttribute('class', 's');
      svg.append(path);
    }
    return svg;
  }

  // On a demo the host element resets everything it would inherit from the page; on build/ it
  // inherits the page's own type.
  const HOST = {
    banner: ':host { all: initial !important; display: contents !important; }',
    page: ':host { display: block; }',
  };
  const STYLE = `
.root { font: 15px/1.45 system-ui, -apple-system, "Segoe UI", Roboto, sans-serif; color: #16211f; }
.root.page { font: inherit; color: inherit; }
* { box-sizing: border-box; }
[hidden] { display: none !important; }
button, input, textarea { font: inherit; color: inherit; margin: 0; }
a { color: #0b5d63; }
code { font: 0.92em ui-monospace, SFMono-Regular, Menlo, Consolas, monospace; }
svg { width: 1em; height: 1em; flex: none; fill: currentColor; }
.s { fill: none; stroke: currentColor; stroke-width: 1.7; stroke-linecap: round; stroke-linejoin: round; }
.cta { display: inline-flex; align-items: center; gap: 7px; white-space: nowrap; cursor: pointer; border: 0; border-radius: 8px;
  background: #0b5d63; color: #fff; font-weight: 600; font-size: 14px; line-height: 1; padding: 9px 13px; }
.cta:hover { background: #073b40; }
.cta svg:first-child { font-size: 17px; color: #f2b84b; }
button:focus-visible, a:focus-visible, input:focus-visible, textarea:focus-visible { outline: 3px solid #f2a900; outline-offset: 2px; }
.dismiss { display: inline-flex; cursor: pointer; border: 0; background: none; color: inherit; opacity: 0.6; border-radius: 50%;
  font-size: 14px; padding: 5px; flex: none; }
.dismiss:hover { opacity: 1; background: rgba(127, 127, 127, 0.18); }
.card, .tab { position: fixed; z-index: 2147483000; left: 0; right: 0; margin: 0 auto; width: fit-content; }
.card { top: 12px; display: flex; max-width: calc(100vw - 24px); background: #fff; border-radius: 12px;
  box-shadow: 0 8px 26px rgba(22, 33, 31, 0.22), 0 0 0 1px rgba(22, 33, 31, 0.08); }
.card.enter { animation: oms-in 420ms cubic-bezier(0.2, 0.9, 0.25, 1.15); }
@keyframes oms-in { from { opacity: 0; transform: translateY(-28px); } }
.pin { display: flex; align-items: center; justify-content: center; width: 54px; flex: none; color: #fff; font-size: 26px;
  border-radius: 12px 0 0 12px; background: radial-gradient(circle at 50% 120%, rgba(242, 184, 75, 0.55), transparent 60%),
  repeating-linear-gradient(0deg, transparent 0 9px, rgba(255, 255, 255, 0.09) 9px 10px),
  repeating-linear-gradient(90deg, transparent 0 9px, rgba(255, 255, 255, 0.09) 9px 10px), #0b5d63; }
.col { display: flex; flex-direction: column; gap: 9px; padding: 10px 8px 11px 12px; min-width: 0; }
.row { display: flex; align-items: center; gap: 14px; }
.row .dismiss { margin-left: auto; }
.free { display: inline-flex; align-items: center; gap: 5px; color: #0b5d63; font-weight: 600; font-size: 13px; line-height: 1; }
.free svg { font-size: 17px; }
.agents { margin: 0; color: #5b6b67; font-weight: 500; font-size: 12.5px; line-height: 1.2; letter-spacing: 0.01em; }
.tab { top: 0; display: inline-flex; align-items: center; gap: 6px; cursor: pointer; border: 0; border-radius: 0 0 10px 10px;
  background: #0b5d63; color: #fff; font-weight: 600; font-size: 12.5px; line-height: 1; padding: 5px 13px 6px 10px;
  box-shadow: 0 3px 10px rgba(22, 33, 31, 0.25); white-space: nowrap; }
.tab:hover { background: #073b40; }
.tab svg { font-size: 15px; color: #f2b84b; }
@media (prefers-reduced-motion: reduce) { .card.enter { animation: none; } }
@media (max-width: 639px) { .card, .tab { display: none; } }
dialog { width: min(640px, calc(100vw - 16px)); max-height: calc(100dvh - 16px); padding: 0; border: 0; border-radius: 12px;
  color: #16211f; background: #fff; box-shadow: 0 12px 40px rgba(0, 0, 0, 0.35); overflow: auto; }
dialog::backdrop { background: rgba(7, 30, 33, 0.55); }
.panel { padding: 18px 20px 20px; display: grid; gap: 12px; }
.head { display: flex; align-items: center; gap: 12px; }
.head .pin { width: 36px; height: 36px; font-size: 20px; border-radius: 9px; }
.head h2 { margin: 0; font-size: 20px; line-height: 1.25; flex: 1; }
.intro, .terms, .foot, .hint-text, .note, .status { margin: 0; }
.terms { display: flex; align-items: center; gap: 8px; padding: 8px 10px; border-left: 3px solid #f2b84b; border-radius: 0 6px 6px 0;
  background: #eef5f4; color: #0b5d63; font-weight: 600; }
.terms svg { font-size: 18px; }
.foot, .hint-text, .note { color: #5b6b67; font-size: 0.9em; }
.form { display: grid; gap: 12px; }
.field { display: grid; gap: 3px; }
.field label { font-weight: 600; }
input, textarea { width: 100%; border: 1px solid #9db9bd; border-radius: 6px; padding: 7px 9px; background: #fff; color: #16211f; }
textarea { min-height: 11em; resize: vertical; font: 13px/1.5 ui-monospace, SFMono-Regular, Menlo, Consolas, monospace; }
.actions { display: flex; flex-wrap: wrap; align-items: center; gap: 8px 12px; }
.note button, .link-button { cursor: pointer; border: 0; background: none; padding: 0; color: #0b5d63; text-decoration: underline; }
.status { font-weight: 600; color: #1d6b37; min-height: 1.45em; }
@media (max-width: 480px) { .panel { padding: 14px; } }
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
    const copy = element('button', { type: 'button', class: 'cta' }, icon(SPARK), 'Copy prompt');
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

  // On a demo: nothing to do, and nothing fetched, without an id, on a phone, when the script
  // already drew a banner, or without a <dialog>. On a phone the build/ page has the prompts.
  const id = script.dataset.demo;
  const drawn = () => document.querySelector('openmapstack-build') !== null;
  const phone = () => { try { return matchMedia('(max-width: 639px)').matches; } catch { return false; } };
  if (!id || phone() || drawn() || typeof HTMLDialogElement !== 'function') return;
  const started = performance.now();
  const delay = milliseconds(script.dataset.delay, 6);
  const fallback = milliseconds(script.dataset.fallbackDelay, 30);
  // The visitor minimised the card: one localStorage entry per demo. The entry of the earlier
  // banner, which hid it for good, counts as minimised too.
  const keys = [`omsBuildMinimised:${id}`, `omsBuildDismissed:${id}`];
  const minimised = () => { try { return keys.some((key) => localStorage.getItem(key) === '1'); } catch { return false; } };
  const remember = (small) => {
    try {
      keys.forEach((key) => localStorage.removeItem(key));
      if (small) localStorage.setItem(keys[0], '1');
    } catch { /* for this visit only */ }
  };
  const env = { location, navigator, analytics: script.dataset.analytics };
  const visit = globalThis.crypto?.randomUUID?.() ?? Math.random().toString(36).slice(2);
  function send(event) {
    if (!permitted(env)) return;
    try {
      fetch(CAPTURE, { method: 'POST', keepalive: true, credentials: 'omit', referrerPolicy: 'no-referrer',
        headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(payload(event, id, visit)) }).catch(() => {});
    } catch { /* Analytics never interrupts the demo. */ }
  }

  // The card waits for interest: the visitor used the page and `delay` has passed since the
  // script ran, or the page was visible for `fallback`. A minimised banner shows its tab at once.
  // The listeners are passive, read nothing from the event, send nothing and are removed at the
  // first use.
  const waited = !minimised();
  let stop = () => {};
  const interest = !waited ? Promise.resolve() : new Promise((resolve) => {
    const USES = ['pointerdown', 'wheel', 'scroll', 'keydown', 'touchstart'];
    const passive = { capture: true, passive: true };
    let timer = 0;
    let idle = 0;
    let visibleFor = 0;
    let visibleSince = null;
    const unlisten = () => USES.forEach((type) => removeEventListener(type, used, passive));
    stop = () => {
      clearTimeout(timer);
      clearTimeout(idle);
      unlisten();
      document.removeEventListener('visibilitychange', watch);
    };
    const reveal = () => { stop(); resolve(); };
    function used() {
      unlisten();
      timer = setTimeout(reveal, Math.max(0, delay - (performance.now() - started)));
    }
    function watch() {
      clearTimeout(idle);
      if (document.visibilityState === 'visible') {
        visibleSince = performance.now();
        idle = setTimeout(reveal, Math.max(0, fallback - visibleFor));
      } else if (visibleSince !== null) {
        visibleFor += performance.now() - visibleSince;
        visibleSince = null;
      }
    }
    USES.forEach((type) => addEventListener(type, used, passive));
    document.addEventListener('visibilitychange', watch);
    watch();
  });

  const draw = (demos) => {
    const demo = demos.get(id);
    // A second copy of the script, loaded before this one drew, stops here.
    if (!demo || drawn()) { stop(); return; }
    const host = document.createElement('openmapstack-build');
    const { root, wrapper } = shadow(host, 'banner');

    const open = element('button', { type: 'button', class: 'cta', 'aria-haspopup': 'dialog' }, icon(SPARK), PROMPT, icon(ARROW));
    const hide = element('button', { type: 'button', class: 'dismiss', 'aria-label': `Minimise “${TITLE}”`, title: 'Minimise' }, icon(CROSS));
    const card = element('div', { class: 'card', role: 'region', 'aria-label': TITLE },
      element('span', { class: 'pin' }, icon(PIN)),
      element('div', { class: 'col' },
        element('div', { class: 'row' }, open, element('span', { class: 'free' }, icon(NO_CARD), 'Free'), hide),
        element('p', { class: 'agents' }, NAMES)));
    const tab = element('button', { type: 'button', class: 'tab', 'aria-expanded': 'false', 'aria-label': `Your area: show “${TITLE}”`,
      title: 'Show' }, icon(SPARK), 'Your area');

    const close = element('button', { type: 'button', class: 'dismiss', 'aria-label': 'Close' }, icon(CROSS));
    const { node, first } = form(demo, () => send('build_prompt_copied'));
    const install = new URL('#install', home).href;
    const all = new URL('./', here).href;
    const dialog = element('dialog', { 'aria-labelledby': 'oms-title', 'aria-describedby': 'oms-intro' },
      element('div', { class: 'panel' },
        element('div', { class: 'head' }, element('span', { class: 'pin' }, icon(PIN)), element('h2', { id: 'oms-title' }, TITLE), close),
        element('p', { id: 'oms-intro', class: 'intro' },
          `Make a prompt that asks your AI coding agent to repeat the ${demo.label} demo for a place you choose. `
          + 'Fill in the fields, check the prompt, then copy it into your agent.'),
        element('p', { class: 'terms' }, icon(NO_CARD), TERMS),
        node,
        element('p', { class: 'foot' }, AGENTS),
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
    // The card, or the small tab at the top edge that the cross leaves in its place.
    const show = (small, animate) => {
      card.hidden = small;
      tab.hidden = !small;
      card.classList.toggle('enter', animate);
    };
    hide.addEventListener('click', () => { remember(true); show(true, false); tab.focus(); });
    tab.addEventListener('click', () => { remember(false); show(false, false); open.focus(); });
    wrapper.append(card, tab, dialog);
    const mount = (small, animate) => {
      if (drawn()) return;
      show(small, animate);
      // On <html>, not <body>: a transform or margin on the page's body would move a fixed card.
      document.documentElement.append(host);
      // Styles the page blocked: draw nothing rather than an unstyled button in the page.
      if (getComputedStyle(small ? tab : card).position !== 'fixed') host.remove();
    };
    interest.then(() => {
      const small = minimised();
      mount(small, waited && !small);
    }).catch(() => host.remove());
  };
  load().then(draw).catch(stop);
})();
