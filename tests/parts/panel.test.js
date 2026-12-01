// Runs the Parts Library panel script against a tiny fake DOM: node tests/parts/panel.test.js
const fs = require('fs'), vm = require('vm'), assert = require('assert'), path = require('path');
const html = fs.readFileSync(path.join(__dirname, '../../addins/FusionPartsLibrary/panel.html'), 'utf8');
const script = html.match(/<script>([\s\S]*?)<\/script>/)[1];

function setup(withHost = true, injectAfterTicks = null) {
  const nodes = {}, sent = [];
  const node = (tag = 'div') => ({tag, textContent: '', value: '', checked: false, disabled: false, className: '',
    style: {}, dataset: {}, children: [], append(...c) { this.children.push(...c) }, replaceChildren(...c) { this.children = c }});
  const document = {getElementById: id => nodes[id] ??= node(), createElement: node, activeElement: null};
  nodes.insert = Object.assign(node('input'), {checked: true});
  nodes.hint = Object.assign(node(), {textContent: html.match(/<div id="hint"[^>]*>([^<]*)/)[1] + 'latest'});
  const adsk = {fusionSendData(action, data) {
    sent.push({action, data: JSON.parse(data)});
    return Promise.resolve(JSON.stringify(action === 'state' ? {ok: true, parts: []} : {ok: true, queued: true}));
  }};
  const window = withHost ? {adsk} : {};
  // Fake timers: run an interval's ticks immediately; Fusion may inject window.adsk after a few ticks.
  let ticks = 0, cleared = false;
  const setInterval = fn => { cleared = false; while (!cleared && ticks < 100) { ticks++; if (ticks === injectAfterTicks) window.adsk = adsk; fn(); } return 1; };
  const clearInterval = () => { cleared = true; };
  const ctx = {document, window, JSON, Promise, Array, Object, URL, console, setInterval, clearInterval};
  vm.createContext(ctx); vm.runInContext(script, ctx);
  const render = s => window.fusionJavaScriptHandler.handle('state', JSON.stringify(s));
  return {$: id => document.getElementById(id), sent, render, ticks: () => ticks};
}

(async () => {
  const ui = setup();
  assert.equal(ui.sent[0].action, 'state');
  const parts = [
    {id: 'C2040', name: '<b>RP2040</b>', category: 'semiconductors', mpn: 'RP2040', size_mm: [7, 7, 0.9]},
    {id: 'M3', name: 'M3 spacer', category: 'fasteners', fusion_cloud: {data_file_id: 'urn:1'}},
  ];
  ui.render({library: '/lib', parts, categories: ['fasteners', 'semiconductors', 'uncategorized'],
             settings: {cloud_project: 'Parts Library', browser_mode: 'auto'}, portals: ['grabcad', 'traceparts'], job: null});
  const list = ui.$('list').children;
  assert.equal(list.length, 2);
  assert.equal(list[0].children[0].textContent, '<b>RP2040</b>', 'names are rendered as text, never HTML');
  assert.match(list[0].children[1].textContent, /7 × 7 × 0.9 mm/);
  assert.equal(list[1].children[2].children.some(b => b.textContent === 'Save to cloud'), false, 'cloud parts hide Save to cloud');
  assert.equal(ui.$('count').textContent, '2 parts');

  ui.$('search').value = 'spacer'; ui.$('search').oninput();
  assert.equal(ui.$('list').children.length, 1);

  // Insert button sends the part id.
  ui.$('list').children[0].children[2].children[0].onclick();
  assert.deepEqual(ui.sent.at(-1), {action: 'insert', data: {id: 'M3'}});

  // Remove needs two clicks.
  const rm = ui.$('list').children[0].children[2].children.at(-1);
  rm.onclick(); assert.notEqual(ui.sent.at(-1).action, 'remove'); rm.onclick();
  assert.equal(ui.sent.at(-1).action, 'remove');

  // Empty source is refused locally; a real one sends the form.
  ui.$('source').value = '  '; await ui.$('add').onclick();
  assert.equal(ui.$('status').className, 'failed');
  ui.$('source').value = 'C2040'; ui.$('category').value = 'semiconductors'; ui.$('cloud').checked = true;
  await ui.$('add').onclick();
  assert.deepEqual(ui.sent.at(-1), {action: 'add', data: {name: '', category: 'semiconductors', insert: true, cloud: true, source: 'C2040'}});

  // A running job disables the add buttons and shows its message.
  ui.render({parts, categories: [], settings: {}, portals: [], job: {state: 'running', message: 'Downloading…'}});
  assert.equal(ui.$('add').disabled, true); assert.equal(ui.$('status').textContent, 'Downloading…');
  ui.render({parts, categories: [], settings: {}, portals: [], job: {state: 'failed', message: 'No model'}});
  assert.equal(ui.$('add').disabled, false); assert.equal(ui.$('status').className, 'failed');

  // The hint says what a pasted source will do.
  const hint = v => { ui.$('source').value = v; ui.$('source').oninput(); return ui.$('hint').textContent; };
  assert.match(hint('c2040'), /LCSC part C2040/);
  assert.match(hint('https://www.lcsc.com/product-detail/Caps_X-C0402_C1525.html'), /LCSC part C1525/);
  assert.match(hint('https://grabcad.com/library/m3-nut-1'), /GrabCAD link.*sign in to GrabCAD/);
  assert.match(hint('https://www.traceparts.com/en/product/x'), /TraceParts link.*captcha.*few downloads a day.*PRO only/);
  assert.match(hint('https://example.com/a.step'), /File link/);
  assert.match(hint('latest'), /newest CAD/);
  assert.match(hint(''), /LCSC\/JLC numbers/);

  // Fusion injects window.adsk after the page script starts: the panel waits and then loads its state.
  const late = setup(false, 3);
  await Promise.resolve();
  assert.equal(late.sent[0] && late.sent[0].action, 'state', 'panel connects once Fusion injects its bridge');
  assert.equal(late.$('preview').hidden, undefined, 'no browser-preview warning inside Fusion');

  const preview = setup(false);
  assert.equal(preview.$('preview').hidden, false);
  assert.equal(preview.sent.length, 0);
  console.log('Parts panel: rendering, escaping, search, actions, two-click remove, job state, source hints, late Fusion bridge, browser preview OK');
})().catch(e => { console.error(e); process.exit(1); });
