/* "Build this for my area": a call to action and a prompt dialog for OpenMapStack demos.
 *
 * On a demo:  <script src="https://jaakla.github.io/openmapstack-skills/build/banner.js" data-demo="<id>" defer></script>
 *             Options: data-delay and data-fallback-delay (seconds), data-top (px), data-analytics="off".
 *
 * The prompts come from prompts.json next to this file. An unknown or missing id draws nothing.
 * Everything drawn lives in a shadow root. The script defines no globals, sets no cookies and
 * writes nothing the visitor types into markup. See docs/build-for-my-area.md. */
(() => {
  'use strict';
  const NO_CLIPBOARD = 'Clipboard unavailable. The prompt is selected; copy it with Ctrl+C or ⌘C.';
  const HINT = 'Click a marked part to change it.';
  const LIMIT = 300;
  const PASTE = 'Paste it into Claude Code, Codex, Cursor or another agent.';
  const TITLE = 'Build this for my area';
  const PROMPT = 'Prompt for your area';
  // Names as the vendors write them; each is an agent the pinned `skills` installer supports.
  const NAMES = 'Claude Code · Codex · Cursor · + more';
  // The icons: our own drawings, as path data. A path that starts with a space is a stroke.
  const SPARK = ['0 0 24 24', 'M10 3c.5 4.3 2.2 6 6.5 6.5C12.2 10 10.5 11.7 10 16c-.5-4.3-2.2-6-6.5-6.5C7.8 9 9.5 7.3 10 3z',
    'M18 13.5c.25 2.1 1.15 3 3.25 3.25-2.1.25-3 1.15-3.25 3.25-.25-2.1-1.15-3-3.25-3.25 2.1-.25 3-1.15 3.25-3.25z',
    'M18.5 2.5c.15 1.3.7 1.85 2 2-1.3.15-1.85.7-2 2-.15-1.3-.7-1.85-2-2 1.3-.15 1.85-.7 2-2z'];
  const PIN = ['0 0 20 20', ' M10 18s6-5.4 6-10A6 6 0 0 0 4 8c0 4.6 6 10 6 10z', 'M10 5.8a2.2 2.2 0 1 0 0 4.4 2.2 2.2 0 0 0 0-4.4z'];
  const NO_CARD = ['0 0 22 20', ' M4 4.5h14a2 2 0 0 1 2 2v7a2 2 0 0 1-2 2H4a2 2 0 0 1-2-2v-7a2 2 0 0 1 2-2zM2 8.5h18M4 18L18 2'];
  const ARROW = ['0 0 16 16', ' M3 8h9M8.5 4.5L12 8l-3.5 3.5'];
  const CROSS = ['0 0 16 16', ' M4 4l8 8M12 4l-8 8'];
  const COPY = ['0 0 20 20', ' M8.8 7h6.4A1.8 1.8 0 0 1 17 8.8v6.9a1.8 1.8 0 0 1-1.8 1.8H8.8A1.8 1.8 0 0 1 7 15.7V8.8A1.8 1.8 0 0 1 8.8 7z'
    + 'M13 4.5V4a1.5 1.5 0 0 0-1.5-1.5h-7A1.5 1.5 0 0 0 3 4v8a1.5 1.5 0 0 0 1.5 1.5H5'];

  // -- pure functions: tests/site_build_banner.test.mjs runs this part on its own, so the script
  // needs no test hook. Nothing here touches the page.
  const TOKEN = 'phc_xD88zcSqjcjF2znkMUib6vjghN4CmLpn7CJz3kScQKNz';
  const CAPTURE = 'https://eu.i.posthog.com/i/v0/e/';
  const SCHEMA = 'openmapstack-build-prompts/v1';

  // An entry the form can draw: a bad deployment must not throw on a demo's page.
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
  // becomes the parameter's "empty" text, or its <placeholder> if it has none. A unit the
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
  function render(demo, values = {}) {
    const parameters = new Map(demo.parameters.map((parameter) => [parameter.name, parameter]));
    return demo.prompt.join('\n').replace(/\{([a-z]+)\}/g, (token, name) => {
      const parameter = parameters.get(name);
      if (!parameter) return token;
      const value = unitless(parameter, String(values[name] ?? parameter.default ?? '').trim());
      if (value) return fill(parameter, value);
      if ('empty' in parameter) return parameter.empty;
      return fill(parameter, `<${parameter.placeholder}>`);
    });
  }

  // A parameter with an "empty" text is optional; the visitor must fill in the others. The
  // dialog shows the prompt's paragraphs up to the last one that holds a required parameter, so
  // that every part to fill in is visible; the paragraphs after it are folded.
  const isOptional = (parameter) => 'empty' in parameter;
  function shown(demo) {
    const required = demo.parameters.filter((parameter) => !isOptional(parameter)).map((parameter) => `{${parameter.name}}`);
    return 1 + demo.prompt.reduce((last, line, index) => (required.some((token) => line.includes(token)) ? index : last), 0);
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
  // data-top, the card's and the tab's distance from the top: whole pixels from 0 to 240.
  // Anything else gives null, their default places.
  const pixels = (value) => (/^\s*\d+\s*$/.test(value) && +value <= 240 ? +value : null);
  // -- end of the pure functions

  const script = document.currentScript;
  if (!script?.src) return;
  const here = new URL('.', script.src);
  const home = new URL('../', here);
  const offset = pixels(script.dataset.top);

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

  // The host element resets everything it would inherit from the page.
  const HOST = ':host { all: initial !important; display: contents !important; }';
  const STYLE = `
.root { font: 15px/1.45 system-ui, -apple-system, "Segoe UI", Roboto, sans-serif; color: #16211f; }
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
:focus-visible { outline: 3px solid #f2a900; outline-offset: 2px; }
.dismiss { display: inline-flex; cursor: pointer; border: 0; background: none; color: inherit; opacity: 0.6; border-radius: 50%;
  font-size: 14px; padding: 5px; flex: none; }
.dismiss:hover { opacity: 1; background: rgba(127, 127, 127, 0.18); }
.card, .tab { position: fixed; z-index: 2147483000; left: 0; right: 0; margin: 0 auto; width: fit-content; }
.card { top: ${offset ?? 12}px; display: flex; max-width: calc(100vw - 24px); background: #fff; border-radius: 12px;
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
.tab { top: ${offset ?? 0}px; display: inline-flex; align-items: center; gap: 6px; cursor: pointer; border: 0; border-radius: 0 0 10px 10px;
  background: #0b5d63; color: #fff; font-weight: 600; font-size: 12.5px; line-height: 1; padding: 5px 13px 6px 10px;
  box-shadow: 0 3px 10px rgba(22, 33, 31, 0.25); white-space: nowrap; }
.tab:hover { background: #073b40; }
.tab svg { font-size: 15px; color: #f2b84b; }
@media (prefers-reduced-motion: reduce) { .card.enter { animation: none; } }
@media (max-width: 639px) { .card, .tab { display: none; } }
dialog { width: min(600px, calc(100vw - 16px)); max-height: calc(100dvh - 16px); padding: 0; border: 0; border-radius: 14px;
  color: #16211f; background: #fff; box-shadow: 0 14px 40px rgba(10, 30, 30, 0.3); overflow: auto; }
dialog::backdrop { background: rgba(7, 30, 33, 0.55); }
.top { display: flex; align-items: center; gap: 10px; padding: 14px 16px 0; }
.top .pin { width: 30px; height: 30px; font-size: 17px; border-radius: 8px; }
.top h2 { margin: 0; font-size: 16px; line-height: 1.2; flex: 1; }
.lead { padding: 14px 16px 0; font-size: 19px; font-weight: 500; line-height: 1.5; overflow-wrap: anywhere; }
.lead p, .rest p { margin: 0 0 9px; }
.chip { border-radius: 6px; padding: 1px 6px; background: #e7f3f1; color: #073b40; font-weight: 600; border-bottom: 2px solid #0b5d63;
  cursor: text; -webkit-box-decoration-break: clone; box-decoration-break: clone; }
.chip:empty::before { content: attr(data-ph); }
.chip.need:empty::before { font-weight: 500; }
.chip.need { background: #fff4e0; color: #b45309; border-bottom: 2px dashed #b45309; }
.hint { min-height: 20px; margin: 0; padding: 0 16px 8px; color: #5b6b67; font-size: 13px; }
.pills { display: flex; flex-wrap: wrap; gap: 8px; padding: 2px 16px 6px; }
.pill { cursor: pointer; border: 1px solid #8fb9b5; border-radius: 999px; background: #fff; color: #073b40; font-size: 13px;
  font-weight: 500; padding: 4px 11px; }
.pill[aria-pressed="true"] { background: #0b5d63; border-color: #0b5d63; color: #fff; }
.optrow { display: flex; flex-direction: column; gap: 3px; padding: 0 16px 6px; }
.optrow small, .foot, .meta { color: #5b6b67; font-size: 13px; }
input, textarea { width: 100%; border: 1px solid #9db9bd; border-radius: 8px; padding: 7px 9px; background: #fff; color: #16211f; }
details { margin: 2px 16px 10px; border: 1px solid #d5dedb; border-radius: 10px; }
summary { cursor: pointer; padding: 7px 11px; color: #5b6b67; font-size: 13.5px; font-weight: 600; }
.rest { padding: 0 11px; color: #2c3a45; font-size: 14px; }
.foot { flex-basis: 100%; margin: -4px 0 0; font-size: 12px; }
.whole { display: block; width: calc(100% - 32px); margin: 0 16px 10px; font: 13px/1.5 ui-monospace, SFMono-Regular, Menlo, Consolas, monospace; }
.end { display: flex; flex-wrap: wrap; align-items: center; gap: 12px; padding: 10px 16px 14px; border-top: 1px solid #d5dedb; }
.status { color: #0b5d63; font-size: 13px; font-weight: 600; }
.status.todo { color: #b45309; }
.meta { flex: 1; min-width: 150px; }
@media (prefers-reduced-motion: no-preference) { .chip, .pill { transition: background 0.15s, color 0.15s; } }
`;

  // The dialog's content: the prompt as text. Its first paragraphs are large, with each required
  // parameter as a part edited in place; optional ones are switches; the rest is folded.
  // Nothing typed becomes markup: a part holds text only, and a paste arrives as plain text.
  function builder(demo, onCopy) {
    const values = Object.fromEntries(demo.parameters.map((parameter) => [parameter.name, parameter.default ?? '']));
    const count = shown(demo);
    const text = () => render(demo, values);
    const live = [];
    const hint = element('p', { id: 'oms-hint', class: 'hint' }, HINT);
    const status = element('span', { class: 'status', role: 'status' });
    const rest = element('div', { class: 'rest' });
    const whole = element('textarea', { class: 'whole', readonly: true, hidden: true, rows: 6, 'aria-label': 'The prompt' });
    const copy = element('button', { type: 'button', class: 'cta copy' }, icon(COPY), 'Copy prompt');
    const fields = [];
    const update = () => {
      live.forEach((refresh) => refresh());
      rest.replaceChildren(...text().split('\n').slice(count).map((line) => element('p', {}, line)));
      const missing = demo.parameters.filter((parameter) => !isOptional(parameter) && !values[parameter.name].trim()).length;
      status.textContent = missing ? `${missing} to fill` : 'Ready';
      status.classList.toggle('todo', missing > 0);
      whole.hidden = true;
    };
    // Enter in a part or an input goes to the next one, and from the last to the copy button.
    const onward = (node) => (event) => {
      if (event.key !== 'Enter' || event.isComposing || event.keyCode === 229) return;
      event.preventDefault();
      const open = fields.filter((field) => field.getClientRects().length);
      (open[open.indexOf(node) + 1] ?? copy).focus();
    };

    const part = (parameter) => {
      const { name } = parameter;
      const node = element('span', { id: `oms-${name}`, class: 'chip', role: 'textbox', 'aria-label': parameter.label,
        'aria-describedby': 'oms-hint', 'aria-required': 'true', 'data-ph': parameter.default ?? parameter.placeholder,
        'aria-placeholder': parameter.default ?? parameter.placeholder, spellcheck: 'false',
        enterkeyhint: 'next', inputmode: parameter.type === 'number' ? 'decimal' : null });
      // Where the browser has no plaintext-only, the handlers below keep the part plain.
      try { node.contentEditable = 'plaintext-only'; } catch { /* an older browser */ }
      if (node.contentEditable !== 'plaintext-only') node.contentEditable = 'true';
      // An emptied part with a default takes the default at once: the placeholder while focused,
      // its text afterwards. A value is one line of at most LIMIT characters, white space runs as
      // one space. Text that would not fit is refused (beforeinput, below); what gets past is cut
      // here, but never during a composition: its text is cut when it ends.
      const selection = () => node.getRootNode().getSelection?.() ?? getSelection();
      const read = (event) => {
        const typed = node.textContent.replace(/\s+/g, ' ');
        const value = typed.slice(0, LIMIT);
        if (!event?.isComposing && (node.firstElementChild || !value.trim() || value !== typed)) {
          node.textContent = value.trim() ? value : '';
          if (value !== typed) {
            selection().selectAllChildren(node);
            selection().collapseToEnd();
          }
        }
        values[name] = value.trim() ? value : parameter.default ?? '';
        node.classList.toggle('need', !values[name]);
        update();
      };
      node.textContent = values[name];
      node.addEventListener('input', read);
      node.addEventListener('compositionend', () => read());
      node.addEventListener('focus', () => { hint.textContent = `${parameter.label}: ${parameter.hint}`; });
      node.addEventListener('blur', () => { node.textContent = values[name].trim(); hint.textContent = HINT; });
      node.addEventListener('keydown', onward(node));
      node.addEventListener('paste', (event) => {
        event.preventDefault();
        const pasted = (event.clipboardData?.getData('text/plain') ?? '').replace(/\s+/g, ' ');
        if (!document.execCommand('insertText', false, pasted)) node.textContent += pasted;
        read();
      });
      node.addEventListener('drop', (event) => event.preventDefault());
      node.addEventListener('beforeinput', (event) => {
        const { data } = event;
        if (/^format|^insert(Paragraph|LineBreak)/.test(event.inputType)) event.preventDefault();
        if (event.isComposing || !data) return;
        // At the limit the text and the caret stay as they were; a longer text is inserted as
        // far as it fits. The selected text is replaced, so it leaves room.
        const room = LIMIT - node.textContent.length + selection().toString().length;
        if (data.length <= room) return;
        event.preventDefault();
        if (room > 0) document.execCommand('insertText', false, data.slice(0, room));
      });
      node.classList.toggle('need', !values[name]);
      fields.push(node);
      return node;
    };
    const lead = element('div', { class: 'lead' }, ...demo.prompt.slice(0, count).map((line) => {
      const paragraph = element('p');
      for (const bit of line.split(/(\{[a-z]+\})/)) {
        const parameter = demo.parameters.find((item) => `{${item.name}}` === bit);
        if (!parameter) paragraph.append(bit);
        else if (!isOptional(parameter)) paragraph.append(part(parameter));
        else {
          const span = element('span');
          live.push(() => { span.textContent = render({ parameters: [parameter], prompt: [bit] }, values); });
          paragraph.append(span);
        }
      }
      return paragraph;
    }));

    const pills = element('div', { class: 'pills' });
    const rows = element('div');
    for (const parameter of demo.parameters.filter(isOptional)) {
      const { name } = parameter;
      const id = `oms-${name}`;
      const url = parameter.type === 'url';
      const input = element('input', { id, type: url ? 'url' : 'text', 'aria-label': parameter.label, 'aria-describedby': `${id}-hint`,
        placeholder: parameter.placeholder, spellcheck: 'false', autocomplete: 'off', maxlength: url ? 2048 : LIMIT });
      const row = element('div', { class: 'optrow', hidden: true }, input, element('small', { id: `${id}-hint` }, parameter.hint));
      // The mark is decoration: the switch's name is the label, and its state is aria-pressed.
      const mark = element('span', { 'aria-hidden': 'true' }, '+ ');
      const pill = element('button', { type: 'button', class: 'pill', 'aria-pressed': 'false' }, mark, parameter.label);
      pill.addEventListener('click', () => {
        const on = row.hidden;
        row.hidden = !on;
        pill.setAttribute('aria-pressed', String(on));
        mark.textContent = on ? '✓ ' : '+ ';
        input.value = '';
        values[name] = '';
        update();
        if (on) input.focus();
      });
      input.addEventListener('input', () => { values[name] = input.value; update(); });
      input.addEventListener('focus', () => { hint.textContent = HINT; });
      input.addEventListener('keydown', onward(input));
      fields.push(input);
      pills.append(pill);
      rows.append(row);
    }

    copy.addEventListener('click', async () => {
      try {
        await navigator.clipboard.writeText(text());
        status.textContent = 'Copied';
        status.classList.remove('todo');
        onCopy();
      } catch {
        whole.value = text();
        whole.hidden = false;
        whole.focus();
        whole.select();
        status.textContent = NO_CLIPBOARD;
      }
    });
    const more = demo.prompt.length - count;
    const folded = element('details', {},
      element('summary', {}, `The rest of the prompt, ${more} more paragraph${more === 1 ? '' : 's'}`), rest);
    const needs = element('p', { class: 'foot' }, 'Needs the ', element('code', {}, demo.skill), ' skill. ',
      element('a', { href: new URL('#install', home).href, target: '_blank', rel: 'noopener noreferrer' },
        'Install it from the OpenMapStack homepage'), '.');
    update();
    return { nodes: [lead, hint, pills, rows, folded, whole,
      element('div', { class: 'end' }, copy, status, element('span', { class: 'meta' }, PASTE), needs)], first: fields[0] };
  }

  // A constructed style sheet applies under a Content-Security-Policy that blocks inline styles;
  // a <style> element is the fallback. mount() checks that the styles applied.
  function shadow(host) {
    const root = host.attachShadow({ mode: 'open' });
    const css = HOST + STYLE;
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
    const wrapper = element('div', { class: 'root' });
    root.append(wrapper);
    return { root, wrapper };
  }

  // On a demo: nothing to do, and nothing fetched, without an id, on a phone, when the script
  // already drew a banner, or without a <dialog>.
  const id = script.dataset.demo;
  const drawn = () => document.querySelector('openmapstack-build') !== null;
  const phone = () => { try { return matchMedia('(max-width: 639px)').matches; } catch { return false; } };
  if (!id || phone() || drawn() || typeof HTMLDialogElement !== 'function') return;
  const started = performance.now();
  const delay = milliseconds(script.dataset.delay, 6);
  const fallback = milliseconds(script.dataset.fallbackDelay, 30);
  // A minimised card: one localStorage entry per demo. The earlier banner's entry counts too.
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
  // Its listeners are passive, read nothing from the event, send nothing, and go at first use.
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
    const { wrapper } = shadow(host);
    // The dialog has a host of its own, in <body>: Firefox cannot delete or replace text in an
    // editable part whose shadow host lies outside <body>. An open modal dialog is in the top
    // layer, so a transform or margin on the body does not move it.
    const frame = document.createElement('openmapstack-build-dialog');
    const { root, wrapper: inner } = shadow(frame);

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
    const { nodes, first } = builder(demo, () => send('build_prompt_copied'));
    const dialog = element('dialog', { 'aria-labelledby': 'oms-title' },
      element('div', { class: 'top' }, element('span', { class: 'pin' }, icon(PIN)), element('h2', { id: 'oms-title' }, PROMPT), close),
      ...nodes);

    open.addEventListener('click', () => {
      // The dialog's host goes into <body> when the dialog opens, and again if the page has
      // replaced its body since. A dialog the page removed while open is closed first.
      try {
        if (!frame.isConnected) (document.body ?? document.documentElement).append(frame);
        if (dialog.open) dialog.close();
        dialog.showModal();
      } catch { return; }
      first?.focus();
      send('build_dialog_opened');
    });
    close.addEventListener('click', () => dialog.close());
    dialog.addEventListener('close', () => open.focus());
    // A click on the backdrop closes the dialog only if the press started there too: a text
    // selection dragged out of a field onto the backdrop keeps it open.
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
    for (const type of ['keydown', 'keyup', 'keypress']) {
      for (const node of [wrapper, inner]) node.addEventListener(type, (event) => event.stopPropagation());
    }
    dialog.addEventListener('keydown', (event) => {
      if (event.key !== 'Tab') return;
      // Tab from the last stop comes round to the first, and Shift+Tab from the first to the
      // last. Between them the browser moves the focus.
      const focusable = Array.from(dialog.querySelectorAll('button, input, textarea, a[href], summary, .chip'))
        .filter((item) => item.getClientRects().length);
      const index = focusable.indexOf(root.activeElement);
      const next = event.shiftKey ? (index === 0 ? focusable.length - 1 : -1) : (index === focusable.length - 1 ? 0 : -1);
      if (next >= 0) { event.preventDefault(); focusable[next].focus(); }
    });
    // The card, or the small tab the cross leaves in its place.
    const show = (small, animate) => {
      card.hidden = small;
      tab.hidden = !small;
      card.classList.toggle('enter', animate);
    };
    hide.addEventListener('click', () => { remember(true); show(true, false); tab.focus(); });
    tab.addEventListener('click', () => { remember(false); show(false, false); open.focus(); });
    wrapper.append(card, tab);
    inner.append(dialog);
    const unmount = () => { host.remove(); frame.remove(); };
    const mount = (small, animate) => {
      if (drawn()) return;
      show(small, animate);
      // On <html>, not <body>: a transform or margin on the page's body would move a fixed card.
      document.documentElement.append(host);
      // Styles the page blocked or changed: draw nothing rather than a button out of place.
      // Half a pixel: Firefox rounds top under a zoom. A top that is no number (auto) fails.
      const { position, top } = getComputedStyle(small ? tab : card);
      if (position !== 'fixed' || !(Math.abs(parseFloat(top) - (offset ?? (small ? 0 : 12))) <= .5)) unmount();
    };
    interest.then(() => {
      const small = minimised();
      mount(small, waited && !small);
    }).catch(unmount);
  };
  load().then(draw).catch(stop);
})();
