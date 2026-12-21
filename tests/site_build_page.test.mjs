// Run with: node --test tests/site_build_page.test.mjs
// Drives site/build/build.js and site/analytics.js against the prompts in site/build/index.html.
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import vm from 'node:vm';

const page = readFileSync(new URL('../site/build/index.html', import.meta.url), 'utf8');
const script = readFileSync(new URL('../site/build/build.js', import.meta.url), 'utf8');
const analytics = readFileSync(new URL('../site/analytics.js', import.meta.url), 'utf8');
const BUILD = 'https://jaakla.github.io/openmapstack-skills/build/';

// The allowlist and prompt text come from the page itself, as the browser reads them.
const decode = text => text.replace(/&lt;/g, '<').replace(/&gt;/g, '>').replace(/&quot;/g, '"').replace(/&amp;/g, '&');
const entries = [...page.matchAll(/<article class="build-prompt" id="([^"]+)" data-demo="([^"]+)"[\s\S]*?<textarea id="([^"]+)"[^>]*>([\s\S]*?)<\/textarea>/g)]
  .map(([, id, demo, field, text]) => ({ id, demo, field, text: decode(text) }));
assert.ok(entries.length >= 1, 'page lists at least one prompt');

// Every property write is logged, so a test can show the parameter never reaches the page.
function logged(target, writes) {
  return new Proxy(target, { set(object, key, value) { writes.push([key, value]); object[key] = value; return true; } });
}

function load(search, options = {}) {
  const writes = [], handlers = new Map(), selections = [];
  const articles = entries.map(entry => logged({ dataset: { demo: entry.demo }, hidden: false, id: entry.id }, writes));
  const fields = entries.map(entry => logged({ id: entry.field, value: entry.text,
    focus() {}, select() { selections.push(this.id); } }, writes));
  const buttons = entries.map((entry, index) => logged({ dataset: { copyPrompt: entry.field }, hidden: true,
    closest: selector => (selector === '.build-prompt' ? articles[index] : null),
    addEventListener(name, handler) { handlers.set(entry.demo, handler); } }, writes));
  const notice = logged({ hidden: true, textContent: 'That link does not match a prompt on this page. Choose one below.' }, writes);
  const all = logged({ hidden: true }, writes);
  const status = logged({ textContent: '' }, writes);
  const document = logged({
    title: 'Build this for my area · OpenMapStack skills',
    querySelectorAll: selector => ({ '.build-prompt[data-demo]': articles, '[data-copy-prompt]': buttons })[selector],
    querySelector: selector => ({ '.build-notice': notice, '.build-all': all, '.copy-status': status })[selector],
    getElementById: id => fields.find(field => field.id === id),
  }, writes);
  const captured = [];
  const window = options.analytics === false ? {}
    : { omsAnalytics: { track: (name, properties) => captured.push([name, properties]) } };
  const clipboard = { text: null, async writeText(text) { if (options.clipboardFails) throw new Error('denied'); this.text = text; } };
  vm.runInContext(script, vm.createContext({
    window, document, location: new URL(BUILD + search), URLSearchParams, navigator: { clipboard },
  }));
  return { articles, fields, buttons, notice, all, status, document, writes, captured, clipboard, handlers, selections };
}

// Objects made inside the vm context have their own prototypes; compare plain copies.
const plain = value => JSON.parse(JSON.stringify(value));
const visible = state => state.articles.filter(article => !article.hidden).map(article => article.dataset.demo);

test('an allowlisted id shows only its prompt and records it once', () => {
  for (const { demo } of entries) {
    const state = load('?demo=' + encodeURIComponent(demo));
    assert.deepEqual(visible(state), [demo]);
    assert.equal(state.all.hidden, false);
    assert.equal(state.notice.hidden, true);
    assert.deepEqual(plain(state.captured), [['build_prompt_opened', { demo }]]);
  }
});

test('an unknown id is never rendered: the list is shown with fixed text and no event', () => {
  const unknown = ['<img src=x onerror=alert(1)>', '__proto__', 'constructor', 'toString', 'TALLINN-TRANSIT',
    entries[0].demo + ' ', ' ' + entries[0].demo, entries[0].demo + '/', 'tallinn', ''];
  for (const value of unknown) {
    const state = load('?demo=' + encodeURIComponent(value));
    assert.deepEqual(visible(state), entries.map(entry => entry.demo), JSON.stringify(value));
    assert.equal(state.notice.hidden, false);
    assert.equal(state.all.hidden, true);
    assert.deepEqual(plain(state.captured), []);
    for (const [key, written] of state.writes) {
      assert.ok(typeof written !== 'string' || value === '' || !written.includes(value), `${key} echoes ${value}`);
      assert.notEqual(key, 'innerHTML');
    }
    assert.equal(state.document.title, 'Build this for my area · OpenMapStack skills');
  }
  // Repeated parameters: only the first is compared, and it must match exactly.
  assert.deepEqual(plain(load('?demo=nope&demo=' + entries[0].demo).captured), []);
});

test('a missing id shows the full list without a notice or an event', () => {
  for (const search of ['', '?other=tallinn-transit']) {
    const state = load(search);
    assert.deepEqual(visible(state), entries.map(entry => entry.demo));
    assert.equal(state.notice.hidden, true);
    assert.deepEqual(plain(state.captured), []);
  }
});

test('copy sends exactly the visible, edited prompt and records only the demo id', async () => {
  const { demo, text } = entries[0];
  const state = load('?demo=' + demo);
  assert.ok(state.buttons.every(button => button.hidden === false), 'copy buttons appear with JavaScript');
  state.fields[0].value = text.replace('<your city or area>', 'Gent, Belgium');
  await state.handlers.get(demo)();
  assert.equal(state.clipboard.text, state.fields[0].value);
  assert.match(state.clipboard.text, /Gent, Belgium/);
  assert.deepEqual(plain(state.captured.at(-1)), ['build_prompt_copied', { demo }]);
  assert.doesNotMatch(JSON.stringify(state.captured), /Gent|GTFS|open-map-stack skill/);
  assert.equal(state.status.textContent, 'Prompt copied. Paste it into your agent.');
});

test('a refused clipboard selects the prompt for manual copying and records nothing', async () => {
  const { demo, field } = entries[0];
  const state = load('?demo=' + demo, { clipboardFails: true });
  await state.handlers.get(demo)();
  assert.deepEqual(plain(state.selections), [field]);
  assert.match(state.status.textContent, /Clipboard unavailable/);
  assert.deepEqual(plain(state.captured), [['build_prompt_opened', { demo }]]);
});

test('without analytics the page still filters and copies', async () => {
  const { demo } = entries[0];
  const state = load('?demo=' + demo, { analytics: false });
  assert.deepEqual(visible(state), [demo]);
  await state.handlers.get(demo)();
  assert.equal(state.clipboard.text, state.fields[0].value);
});

// The analytics side: the real analytics.js, as tests/site_analytics.test.mjs boots it.
function bootAnalytics(href = BUILD) {
  const document = { currentScript: { dataset: { release: 'abc123' } }, referrer: '',
    head: { append() {} }, createElement: () => ({}), addEventListener() {} };
  const window = {};
  vm.runInContext(analytics, vm.createContext({ window, document, location: new URL(href), URL,
    navigator: { onLine: true, webdriver: false, userAgent: 'Mozilla/5.0 Chrome/145' } }));
  return { window, config: window.posthog?._i[0][1],
    captures: () => (window.posthog || []).filter(row => row[0] === 'capture' && row[1] !== '$pageview') };
}

test('build events carry only their name and an allowlisted demo id', () => {
  const { window, config, captures } = bootAnalytics(BUILD + '?demo=' + entries[0].demo + '#x');
  for (const { demo } of entries) {
    for (const name of ['build_prompt_opened', 'build_prompt_copied']) {
      window.omsAnalytics.track(name, { demo, prompt: 'SECRET', place: 'SECRET', text: 'SECRET' });
      assert.deepEqual(JSON.parse(JSON.stringify(captures().at(-1).slice(1, 3))), [name, { demo }]);
      const sent = config.before_send({ event: name, properties: { demo, prompt: 'SECRET',
        $current_url: BUILD + '?demo=' + demo + '&place=SECRET' } });
      assert.equal(sent.properties.demo, demo);
      assert.equal(sent.properties.$current_url, BUILD);
      assert.doesNotMatch(JSON.stringify(sent), /SECRET|\?demo/);
    }
  }
  // Unknown ids, and ids from other fields' lists, are dropped.
  for (const demo of ['unknown', 'codex', 'tartu', 'open-map-stack', '__proto__']) {
    assert.equal('demo' in config.before_send({ event: 'build_prompt_opened', properties: { demo } }).properties, false, demo);
  }
  for (const field of ['client', 'skill', 'feature', 'target_site']) {
    assert.equal(field in config.before_send({ event: 'build_prompt_copied', properties: { [field]: entries[0].demo } }).properties, false, field);
  }
});

test('analytics stays off outside production, and the page does not need it', () => {
  const { window, captures } = bootAnalytics('http://localhost:8000/build/?demo=' + entries[0].demo);
  window.omsAnalytics.track('build_prompt_opened', { demo: entries[0].demo });
  assert.equal(window.posthog, undefined);
  assert.deepEqual(plain(captures()), []);
});
