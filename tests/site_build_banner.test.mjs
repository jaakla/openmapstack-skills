// Run with: node --test tests/site_build_banner.test.mjs
// The prompt definitions in site/build/prompts.json, and the prompt renderer and analytics rules
// of site/build/banner.js.
// tests/test_build_banner_browser.py drives the same script in a real browser.
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync, writeFileSync } from 'node:fs';
import vm from 'node:vm';

const read = path => readFileSync(new URL(path, import.meta.url), 'utf8');
const script = read('../site/build/banner.js');
const analytics = read('../site/analytics.js');
const definitions = JSON.parse(read('../site/build/prompts.json'));
const demos = definitions.demos;

// Objects made inside a vm context have their own prototypes; compare plain copies.
const plain = value => JSON.parse(JSON.stringify(value));

// The script's pure functions, run on their own: the shipped script has no test hook a host
// page could set.
function api() {
  const part = /\n {2}\/\/ -- pure functions[^\n]*\n([\s\S]*?)\n {2}\/\/ -- end of the pure functions\n/.exec(script);
  assert.ok(part, 'banner.js marks its pure functions');
  return vm.runInNewContext(`'use strict';\n${part[1]}\n({ render, permitted, payload, demosOf, milliseconds, pixels, shown, isOptional });`);
}
const { render, permitted, payload, demosOf, milliseconds, pixels, shown, isOptional } = api();

test('each definition is complete, and its template uses exactly its parameters', () => {
  assert.equal(definitions.schema, 'openmapstack-build-prompts/v1');
  const ids = demos.map(demo => demo.id);
  assert.deepEqual(ids, [...new Set(ids)]);
  assert.deepEqual(ids, ['tallinn-transit', 'tartu-school-walk', 'pv-location', 'tallinn-tram-options',
    'toompea-3d', 'estonia-embeddings-browser', 'urban-network-audit']);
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

// The texts in this file were written by render() as it was before the compact dialog (banner.js
// at c76708d). The dialog copies what render() returns, so its wording must not have changed.
const TEXTS = new URL('./fixtures/build_prompt_texts.json', import.meta.url);
test('the prompt for given values is byte for byte what the earlier renderer gave', () => {
  const expected = JSON.parse(readFileSync(TEXTS, 'utf8'));
  if (process.env.OPENMAPSTACK_UPDATE_PROMPT_TEXTS === '1') {
    for (const item of expected.cases) item.text = render(demos.find(demo => demo.id === item.demo), item.values);
    writeFileSync(TEXTS, JSON.stringify(expected, null, 1) + '\n');
  }
  assert.deepEqual([...new Set(expected.cases.map(item => item.demo))], demos.map(demo => demo.id), 'every entry has cases');
  for (const demo of demos) {
    const cases = expected.cases.filter(item => item.demo === demo.id);
    assert.ok(cases.length >= 5, demo.id);
    const names = demo.parameters.map(parameter => parameter.name);
    assert.ok(cases.some(item => names.every(name => item.values[name])), `${demo.id}: a case with every value`);
    assert.ok(cases.some(item => names.every(name => !item.values[name])), `${demo.id}: a case with none`);
    for (const item of cases) {
      assert.deepEqual(Object.keys(item.values), names, demo.id);
      assert.equal(render(demo, item.values), item.text, `${demo.id} ${JSON.stringify(item.values)}`);
    }
  }
});

test('every part the visitor must fill in is in the paragraphs the dialog shows unfolded', () => {
  assert.deepEqual(demos.map(demo => [demo.id, shown(demo)]),
    [['tallinn-transit', 1], ['tartu-school-walk', 1], ['pv-location', 1], ['tallinn-tram-options', 2],
      ['toompea-3d', 1], ['estonia-embeddings-browser', 1], ['urban-network-audit', 1]]);
  for (const demo of demos) {
    const count = shown(demo);
    const visible = demo.prompt.slice(0, count).join('\n');
    const required = demo.parameters.filter(parameter => !isOptional(parameter));
    assert.ok(required.length >= 1, demo.id);
    for (const parameter of required) {
      assert.ok(visible.includes(`{${parameter.name}}`), `${demo.id}.${parameter.name} is visible without unfolding`);
    }
    // The headline stays a headline: at most two paragraphs, and something is left to fold.
    assert.ok(count <= 2, `${demo.id} shows ${count} paragraphs`);
    assert.ok(demo.prompt.length - count >= 1, demo.id);
    // The dialog splits the text into paragraphs at line ends, and an optional part needs both texts.
    for (const line of demo.prompt) assert.doesNotMatch(line, /\n/);
    for (const parameter of demo.parameters.filter(isOptional)) {
      assert.equal(typeof parameter.text, 'string', `${demo.id}.${parameter.name}`);
      assert.equal('default' in parameter, false, `${demo.id}.${parameter.name}: an optional part starts switched off`);
    }
  }
  // The rule itself: the last paragraph with a required parameter decides.
  const made = (prompt) => ({ parameters: [{ name: 'a' }, { name: 'b' }, { name: 'c', empty: '' }], prompt });
  assert.equal(shown(made(['{a} {b}', 'x', '{c}'])), 1);
  assert.equal(shown(made(['{a}', 'x', '{b}', '{c}'])), 3);
  assert.equal(shown(made(['x', '{c}'])), 1);
});

test('the form starts from the defaults and fills in what the visitor types', () => {
  for (const demo of demos) {
    const initial = render(demo, Object.fromEntries(demo.parameters.map(p => [p.name, p.default ?? ''])));
    assert.equal(initial, render(demo), demo.id);
    assert.doesNotMatch(initial, /\{[a-z]+\}/);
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

test('data-top is whole pixels from 0 to 240, and anything else keeps the default places', () => {
  assert.equal(pixels(undefined), null, 'no attribute');
  for (const [value, expected] of [['96', 96], [' 96 ', 96], ['0', 0], ['240', 240], ['007', 7]]) {
    assert.equal(pixels(value), expected, JSON.stringify(value));
  }
  for (const value of ['', ' ', '241', '400', '-1', '-0', '96px', '9.5', '1e2', '0x10', '+96', 'top', 'NaN', '٩٦', '96 96', null]) {
    assert.equal(pixels(value), null, JSON.stringify(value));
  }
  // One value for the card and the tab; without it, the places as before: 12 px and the top edge.
  assert.match(script, /const offset = pixels\(script\.dataset\.top\);/);
  assert.match(script, /\n\.card \{ top: \$\{offset \?\? 12\}px; /);
  assert.match(script, /\n\.tab \{ top: \$\{offset \?\? 0\}px; /);
  // The check that draws nothing when the page's styles moved the card or the tab expects the same place,
  // within half a pixel (Firefox rounds a top under a page zoom), so a shift of 1 px still removes it.
  // Written as !(… <= .5), so a top that is not a number (auto: NaN) removes it too.
  assert.match(script, /!\(Math\.abs\(parseFloat\(top\) - \(offset \?\? \(small \? 0 : 12\)\)\) <= \.5\)\) unmount\(\);/);
});

test('the banner names agents in text; its icons are its own inline paths, with no image, logo or font loaded', () => {
  assert.match(script, /const NAMES = 'Claude Code · Codex · Cursor · \+ more';/);
  assert.match(script, /const PASTE = 'Paste it into Claude Code, Codex, Cursor or another agent\.';/);
  // "Free" is the card's label only: the dialog does not say it.
  assert.deepEqual(script.match(/\bfree\b/gi), ['free', 'free', 'free', 'Free']);
  assert.match(script, /class: 'free' \}, icon\(NO_CARD\), 'Free'\)/);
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
  for (const pattern of [/location\.(href|pathname|hash)/, /document\.(cookie|referrer|title)/,
    /innerHTML|outerHTML|insertAdjacentHTML|document\.write|eval\(|new Function/]) {
    assert.ok(!pattern.test(script), `banner.js uses ${pattern.exec(script)?.[0]}`);
  }
  assert.doesNotMatch(script, /location\.search|dataset\.mode/, 'the page mode is gone');
});

test('the script stays small and defines nothing on the host page', () => {
  assert.ok(Buffer.byteLength(script) < 32000, `banner.js is ${Buffer.byteLength(script)} bytes`);
  const context = vm.createContext({ document: { currentScript: null } });
  const before = Object.getOwnPropertyNames(context).sort();
  vm.runInContext(script, context);
  assert.deepEqual(Object.getOwnPropertyNames(context).sort(), before);
});

// The homepage's analytics no longer knows the prompt page, which is gone.
test('the homepage analytics has no event or id list for the removed prompt page', () => {
  assert.doesNotMatch(analytics, /build_prompt|buildDemos|build\//);
  assert.match(read('../site/build/index.html'), /<meta http-equiv="refresh" content="0; url=\.\.\/">/);
});
