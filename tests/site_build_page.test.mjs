// Run with: node --test tests/site_build_page.test.mjs
// The prompt definitions in site/build/prompts.json, the prompt renderer and analytics rules of
// site/build/banner.js, its page mode on site/build/index.html, and site/analytics.js.
// tests/test_build_banner_browser.py drives the same script in a real browser.
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import vm from 'node:vm';

const read = path => readFileSync(new URL(path, import.meta.url), 'utf8');
const page = read('../site/build/index.html');
const script = read('../site/build/banner.js');
const analytics = read('../site/analytics.js');
const definitions = JSON.parse(read('../site/build/prompts.json'));
const demos = definitions.demos;
const BUILD = 'https://jaakla.github.io/openmapstack-skills/build/';

// Objects made inside a vm context have their own prototypes; compare plain copies.
const plain = value => JSON.parse(JSON.stringify(value));

// The script's pure functions, run on their own: the shipped script has no test hook a host
// page could set.
function api() {
  const part = /\n {2}\/\/ -- pure functions[^\n]*\n([\s\S]*?)\n {2}\/\/ -- end of the pure functions\n/.exec(script);
  assert.ok(part, 'banner.js marks its pure functions');
  return vm.runInNewContext(`'use strict';\n${part[1]}\n({ render, permitted, payload, demosOf, milliseconds });`);
}
const { render, permitted, payload, demosOf, milliseconds } = api();

const decode = text => text.replace(/&lt;/g, '<').replace(/&gt;/g, '>').replace(/&quot;/g, '"').replace(/&amp;/g, '&');
const fallback = Object.fromEntries([...page.matchAll(
  /<article class="build-prompt" id="([^"]+)" data-demo="([^"]+)"[\s\S]*?<textarea id="([^"]+)"[^>]*>([\s\S]*?)<\/textarea>/g)]
  .map(([, id, demo, , text]) => { assert.equal(id, demo); return [demo, decode(text)]; }));

test('each definition is complete, and its template uses exactly its parameters', () => {
  assert.equal(definitions.schema, 'openmapstack-build-prompts/v1');
  const ids = demos.map(demo => demo.id);
  assert.deepEqual(ids, [...new Set(ids)]);
  assert.deepEqual(ids, ['tallinn-transit', 'tartu-school-walk', 'pv-location', 'tallinn-tram-options']);
  for (const demo of demos) {
    assert.match(demo.id, /^[a-z0-9]+(?:-[a-z0-9]+)*$/);
    for (const key of ['label', 'title', 'summary', 'skill']) assert.ok(demo[key]?.trim(), `${demo.id}.${key}`);
    assert.match(demo.url, /^https:\/\/jaakla\.github\.io\//);
    assert.equal(demo.parameters[0].name, 'place', `${demo.id}: the place comes first`);
    const names = demo.parameters.map(parameter => parameter.name);
    assert.deepEqual(names, [...new Set(names)]);
    const template = demo.prompt.join('\n');
    const tokens = [...template.matchAll(/\{([^}]*)\}/g)].map(match => match[1]);
    assert.deepEqual([...tokens].sort(), [...names].sort(), `${demo.id}: each parameter appears once, nothing else`);
    for (const parameter of demo.parameters) {
      assert.match(parameter.name, /^[a-z]+$/);
      for (const key of ['label', 'hint', 'placeholder']) assert.ok(parameter[key]?.trim(), `${demo.id}.${parameter.name}.${key}`);
      if (parameter.text !== undefined) assert.equal(parameter.text.split('{value}').length, 2, parameter.name);
      // Only the keys the form reads: no limits it would not enforce.
      assert.deepEqual(Object.keys(parameter).filter(key => !['name', 'label', 'hint', 'placeholder', 'type', 'default',
        'text', 'empty', 'units'].includes(key)), [], `${demo.id}.${parameter.name}`);
      if (parameter.type === 'number') {
        const value = Number(parameter.default);
        assert.ok(Number.isFinite(value) && value > 0, `${demo.id}.${parameter.name}`);
        assert.ok(parameter.units?.length, `${demo.id}.${parameter.name} lists the units a visitor may type`);
      }
    }
    // The two sentences every prompt keeps (#224): what the visitor's sources replace, and
    // the source list before any building.
    assert.match(template, /\nReplace the demo's sample data: /);
    assert.match(demo.prompt.at(-1), /^Before building anything, list each source with its publisher, licence and date, and pin the exact files\./);
    assert.match(demo.prompt[0], new RegExp(`^Use the ${demo.skill} skill to `));
    assert.ok(template.includes(demo.url), `${demo.id}: the prompt names its demo`);
  }
});

test('the page without JavaScript shows the prompt the script renders with placeholders', () => {
  assert.deepEqual(Object.keys(fallback), demos.map(demo => demo.id));
  for (const demo of demos) {
    assert.equal(fallback[demo.id], render(demo, {}, true), demo.id);
    assert.ok(fallback[demo.id].includes(`<${demo.parameters[0].placeholder}>`), demo.id);
    assert.doesNotMatch(fallback[demo.id], /\{[a-z]+\}/);
  }
});

test('the form starts from the defaults and fills in what the visitor types', () => {
  for (const demo of demos) {
    const initial = render(demo, Object.fromEntries(demo.parameters.map(p => [p.name, p.default ?? ''])));
    assert.equal(initial, render(demo), demo.id);
    assert.ok(initial.includes(`<${demo.parameters[0].placeholder}>`), `${demo.id}: an empty place stays visible`);
    const values = Object.fromEntries(demo.parameters.map(p => [p.name, p.type === 'number' ? '42' : `  value of ${p.name}  `]));
    const filled = render(demo, values);
    for (const parameter of demo.parameters) {
      const shown = parameter.type === 'number' ? '42' : `value of ${parameter.name}`;
      assert.ok(filled.includes(shown), `${demo.id}.${parameter.name}`);
    }
    assert.doesNotMatch(filled, /<[^>\n]*>/, `${demo.id}: nothing left in angle brackets`);
  }
  const transit = demos.find(demo => demo.id === 'tallinn-transit');
  assert.equal(render(transit, { place: 'Gent, Belgium', feed: '' }).split('\n')[1],
    "Replace the demo's sample data: its Tallinn and Elron GTFS feeds with the official GTFS feeds for my area, and its dated OSM extract of Tallinn with a dated OSM extract of my area.");
  assert.match(render(transit, { place: 'Gent', feed: 'https://example.org/gtfs.zip' }),
    /official GTFS feeds for my area \(start from this feed: https:\/\/example\.org\/gtfs\.zip\), and/);
  const pv = demos.find(demo => demo.id === 'pv-location');
  assert.match(render(pv, { place: 'Gent' }), /covers the world\. Leave out the value of the energy\.\n/);
  assert.match(render(pv, { place: 'Gent', prices: 'BE' }), /day-ahead spot prices of the BE price area\.\n/);
});

test('what the visitor types is inserted as text, once, and never interpreted', () => {
  const demo = demos.find(item => item.id === 'tallinn-transit');
  for (const value of ['$&', "$'", '$1', '{place}', '{feed}', '<img src=x onerror=alert(1)>', '</textarea><script>x()</script>', 'a‮b']) {
    const text = render(demo, { place: value, feed: value });
    assert.equal(text.split(value).length - 1, 2, JSON.stringify(value));
    assert.ok(!text.includes('<your city or area>'), JSON.stringify(value));
  }
});

test('a unit typed after a number is dropped, as the prompt already says it', () => {
  const pick = id => demos.find(demo => demo.id === id);
  const pv = pick('pv-location');
  for (const typed of ['20', '20 kWp', '20kWp', '20 KWP', '20 kW', ' 20  kWp ']) {
    assert.match(render(pv, { place: 'Gent', capacity: typed }), /, starting at 20 kWp, /, JSON.stringify(typed));
  }
  const walk = pick('tartu-school-walk');
  for (const typed of ['12', '12 minutes', '12 min', '12mins', '12 minute']) {
    assert.match(render(walk, { place: 'Gent', minutes: typed }), /more than a 12-minute walk/, JSON.stringify(typed));
  }
  const tram = pick('tallinn-tram-options');
  for (const typed of ['400', '400 m', '400m', '400 metres', '400 meters']) {
    assert.match(render(tram, { place: 'Gent', distance: typed }), /within 400 m of its stops/, JSON.stringify(typed));
  }
  // Only a unit after a number or a space: other text stays as typed.
  assert.match(render(tram, { place: 'Gent', distance: '1 km' }), /within 1 km m of/);
  assert.match(render(tram, { place: 'Gent', distance: 'm' }), /within m m of/);
  assert.match(render(pv, { place: 'Gent', capacity: 'about 20' }), /starting at about 20 kWp/);
});

test('a malformed prompts file draws nothing instead of throwing', () => {
  assert.deepEqual([...demosOf(definitions).keys()], demos.map(demo => demo.id), 'every real entry is usable');
  const good = demos[0];
  for (const data of [null, 'text', [], {}, { demos }, { schema: 'openmapstack-build-prompts/v2', demos },
    { schema: definitions.schema, demos: 'none' }]) {
    assert.equal(demosOf(data).size, 0, JSON.stringify(data)?.slice(0, 60));
  }
  const broken = [
    { ...good, parameters: [null] }, { ...good, parameters: [] }, { ...good, parameters: null },
    { ...good, prompt: 'one line' }, { ...good, prompt: [1] }, { ...good, id: 7 }, { ...good, label: undefined },
    { ...good, parameters: [{ ...good.parameters[0], text: 3 }] },
    { ...good, parameters: [{ ...good.parameters[0], units: 'km' }] },
    { ...good, parameters: [{ ...good.parameters[0], hint: undefined }] },
  ];
  for (const entry of broken) {
    assert.equal(demosOf({ schema: definitions.schema, demos: [entry] }).size, 0, JSON.stringify(entry).slice(0, 120));
  }
  // One bad entry does not take the others with it.
  assert.deepEqual([...demosOf({ schema: definitions.schema, demos: [broken[0], demos[1]] }).keys()], [demos[1].id]);
});

test('a delay attribute is seconds from 0 up, and anything else is the default', () => {
  assert.equal(milliseconds(undefined, 6), 6000);
  assert.equal(milliseconds('10', 6), 10000);
  assert.equal(milliseconds(' 0.5 ', 6), 500);
  assert.equal(milliseconds('0', 30), 0);
  for (const value of ['', ' ', '-1', 'soon', 'NaN', 'Infinity', '1e999', '6s', null, 3]) {
    assert.equal(milliseconds(value, 30), 30000, JSON.stringify(value));
  }
  // The defaults the documentation states, and no other way to set them.
  assert.match(script, /milliseconds\(script\.dataset\.delay, 6\)/);
  assert.match(script, /milliseconds\(script\.dataset\.fallbackDelay, 30\)/);
});

test('the banner names agents in text; its icons are its own inline paths, with no image, logo or font loaded', () => {
  assert.match(script, /const NAMES = 'Claude Code · Codex · Cursor · \+ more';/);
  assert.match(script, /const AGENTS = 'Works in your own agent: Claude Code, Codex, Antigravity, GitHub Copilot, Cursor\.';/);
  assert.match(script, /const TERMS = 'Free: it runs in your own agent, with no account, and nothing you type is sent to us\.';/);
  // No markup strings, no image or font reference, no emoji: icons are path data set with setAttribute.
  assert.doesNotMatch(script, /<svg|<img|<path|url\(|\.png|\.svg|\.woff|@font-face|@import|fonts\.|xlink|<use/);
  assert.doesNotMatch(script, /element\('(img|svg|picture|canvas|object|embed|iframe)'/);
  assert.doesNotMatch(script, /\p{Extended_Pictographic}/u);
  assert.equal(script.match(/createElementNS/g).length, 2, 'only icon() makes SVG nodes');
  // The only addresses in the script: the event endpoint and the SVG namespace.
  assert.deepEqual([...new Set(script.match(/https?:\/\/[^'"`\s)]+/g))].sort(),
    ['http://www.w3.org/2000/svg', 'https://eu.i.posthog.com/i/v0/e/', 'https://jaakla.github.io/openmapstack-skills/build/banner.js']);
});

test('the shipped script has no test hook and reads no host global by a private name', () => {
  assert.doesNotMatch(script, /__oms|globalThis\.__|window\.__/);
});

test('analytics: only on the production host, and every homepage opt-out applies', () => {
  const env = (overrides = {}) => ({ analytics: undefined, location: new URL('https://jaakla.github.io/tallinn-transit/?q=1'),
    ...overrides, navigator: { onLine: true, webdriver: false, userAgent: 'Mozilla/5.0 Chrome/145', doNotTrack: null,
      globalPrivacyControl: false, ...overrides.navigator } });
  assert.equal(permitted(env()), true);
  assert.equal(permitted(env({ location: new URL('https://jaakla.github.io/openmapstack-samples/pv-location/') })), true);
  const refused = [
    env({ analytics: 'off' }),
    env({ location: new URL('http://jaakla.github.io/tallinn-transit/') }),
    env({ location: new URL('https://example.org/demo/') }),
    env({ location: new URL('http://127.0.0.1:8000/') }),
    env({ navigator: { doNotTrack: '1' } }),
    env({ navigator: { globalPrivacyControl: true } }),
    env({ navigator: { webdriver: true } }),
    env({ navigator: { onLine: false } }),
    env({ navigator: { userAgent: 'Mozilla/5.0 HeadlessChrome/145' } }),
    env({ navigator: { userAgent: 'Googlebot/2.1' } }),
    {},
  ];
  refused.forEach((value, index) => assert.equal(permitted(value), false, `case ${index}`));
});

test('an event carries the event name and the demo id, and nothing about the page or the visitor', () => {
  for (const event of ['build_dialog_opened', 'build_prompt_copied']) {
    const sent = plain(payload(event, 'pv-location', 'visit-1'));
    assert.deepEqual(Object.keys(sent).sort(), ['api_key', 'distinct_id', 'event', 'properties']);
    assert.equal(sent.event, event);
    assert.equal(sent.distinct_id, 'visit-1');
    assert.deepEqual(sent.properties, { demo: 'pv-location', site: 'build-banner', $lib: 'openmapstack-build-banner',
      $process_person_profile: false, $geoip_disable: true });
    assert.equal(sent.api_key, /const token = '([^']+)'/.exec(analytics)[1], 'the homepage project');
  }
  // The script sends events only through payload(): no other event names, no page address.
  assert.deepEqual([...new Set(script.match(/send\('[a-z_]+'\)/g))].sort(),
    ["send('build_dialog_opened')", "send('build_prompt_copied')"]);
  // location.search is read only by page mode, to compare ?demo= with the page's own ids.
  for (const pattern of [/location\.(href|pathname|hash)/, /document\.(cookie|referrer|title)/,
    /innerHTML|outerHTML|insertAdjacentHTML|document\.write|eval\(|new Function/]) {
    assert.ok(!pattern.test(script), `banner.js uses ${pattern.exec(script)?.[0]}`);
  }
  assert.equal(script.match(/location\.search/g).length, 1);
});

test('the script stays small and defines nothing on the host page', () => {
  assert.ok(Buffer.byteLength(script) < 28000, `banner.js is ${Buffer.byteLength(script)} bytes`);
  const context = vm.createContext({ document: { currentScript: null } });
  const before = Object.getOwnPropertyNames(context).sort();
  vm.runInContext(script, context);
  assert.deepEqual(Object.getOwnPropertyNames(context).sort(), before);
});

// Page mode on build/index.html: ?demo=<id> selection. The prompts file is unreachable here, so
// only the selection runs. Every property write is logged, so a test can show the parameter
// never reaches the page.
function logged(target, writes) {
  return new Proxy(target, { set(object, key, value) { writes.push([key, value]); object[key] = value; return true; } });
}
function loadPage(search, options = {}) {
  const writes = [];
  const articles = demos.map(demo => logged({ dataset: { demo: demo.id }, hidden: false, querySelector: () => null }, writes));
  const notice = logged({ hidden: true, textContent: 'That link does not match a prompt on this page. Choose one below.' }, writes);
  const all = logged({ hidden: true }, writes);
  const document = logged({
    title: 'Build this for my area · OpenMapStack skills',
    currentScript: { src: BUILD + 'banner.js', dataset: { mode: 'page' } },
    querySelectorAll: selector => ({ '.build-prompt[data-demo]': articles })[selector] || [],
    querySelector: selector => ({ '.build-notice': notice, '.build-all': all })[selector] || null,
  }, writes);
  const captured = [];
  const window = options.analytics === false ? {}
    : { omsAnalytics: { track: (name, properties) => captured.push([name, properties]) } };
  vm.runInContext(script, vm.createContext({
    window, document, location: new URL(BUILD + search), URL, URLSearchParams,
    fetch: () => Promise.reject(new Error('offline')),
  }));
  return { articles, notice, all, document, writes, captured };
}
const visible = state => state.articles.filter(article => !article.hidden).map(article => article.dataset.demo);

test('page: an allowlisted id shows only its prompt and records it once', () => {
  for (const { id } of demos) {
    const state = loadPage('?demo=' + encodeURIComponent(id));
    assert.deepEqual(visible(state), [id]);
    assert.equal(state.all.hidden, false);
    assert.equal(state.notice.hidden, true);
    assert.deepEqual(plain(state.captured), [['build_prompt_opened', { demo: id }]]);
  }
});

test('page: an unknown id is never rendered: the list is shown with fixed text and no event', () => {
  const unknown = ['<img src=x onerror=alert(1)>', '__proto__', 'constructor', 'toString', 'TALLINN-TRANSIT',
    demos[0].id + ' ', ' ' + demos[0].id, demos[0].id + '/', 'tallinn', ''];
  for (const value of unknown) {
    const state = loadPage('?demo=' + encodeURIComponent(value));
    assert.deepEqual(visible(state), demos.map(demo => demo.id), JSON.stringify(value));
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
  assert.deepEqual(plain(loadPage('?demo=nope&demo=' + demos[0].id).captured), []);
});

test('page: a missing id shows the full list without a notice or an event, with or without analytics', () => {
  for (const search of ['', '?other=tallinn-transit']) {
    const state = loadPage(search);
    assert.deepEqual(visible(state), demos.map(demo => demo.id));
    assert.equal(state.notice.hidden, true);
    assert.deepEqual(plain(state.captured), []);
  }
  assert.deepEqual(visible(loadPage('?demo=' + demos[1].id, { analytics: false })), [demos[1].id]);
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

test('analytics.js allows exactly the ids in prompts.json', () => {
  const declared = /const buildDemos = \[([^\]]*)\];/.exec(analytics);
  assert.ok(declared);
  assert.deepEqual([...declared[1].matchAll(/'([^']+)'/g)].map(match => match[1]), demos.map(demo => demo.id));
});

test('build page events carry only their name and an allowlisted demo id', () => {
  const { window, config, captures } = bootAnalytics(BUILD + '?demo=' + demos[0].id + '#x');
  for (const { id: demo } of demos) {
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
    assert.equal(field in config.before_send({ event: 'build_prompt_copied', properties: { [field]: demos[0].id } }).properties, false, field);
  }
});

test('analytics stays off outside production, and the page does not need it', () => {
  const { window, captures } = bootAnalytics('http://localhost:8000/build/?demo=' + demos[0].id);
  window.omsAnalytics.track('build_prompt_opened', { demo: demos[0].id });
  assert.equal(window.posthog, undefined);
  assert.deepEqual(plain(captures()), []);
});
