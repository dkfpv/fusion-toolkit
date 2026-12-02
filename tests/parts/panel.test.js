// Runs the Parts Library panel script against a tiny fake DOM: node tests/parts/panel.test.js
const fs = require('fs'), vm = require('vm'), assert = require('assert'), path = require('path');
const html = fs.readFileSync(path.join(__dirname, '../../addins/FusionPartsLibrary/panel.html'), 'utf8');
const script = [...html.matchAll(/<script>([\s\S]*?)<\/script>/g)].map(m => m[1]).join('\n');

function setup(withHost = true, injectAfterTicks = null, search = '?theme=darkblue', systemDark = false) {
  const nodes = {}, sent = [];
  const node = (tag = 'div') => ({tag, textContent: '', value: '', checked: false, disabled: false, className: '',
    style: {}, dataset: {}, children: [], append(...c) { this.children.push(...c) }, replaceChildren(...c) { this.children = c }});
  const listeners = {};
  const on = (type, fn) => { (listeners[type] ??= []).push(fn); };
  const document = {getElementById: id => nodes[id] ??= node(), createElement: node, activeElement: null,
    documentElement: node('html'), addEventListener: on};
  nodes.insert = Object.assign(node('input'), {checked: true});
  nodes.hint = Object.assign(node(), {textContent: html.match(/<div id="hint"[^>]*>([^<]*)/)[1] + 'latest'});
  const fusionTheme = {value: 'dark'};
  const adsk = {fusionSendData(action, data) {
    sent.push({action, data: JSON.parse(data)});
    if (action === 'theme') return Promise.resolve(fusionTheme.value);
    return Promise.resolve(JSON.stringify(action === 'state' ? {ok: true, parts: []} : {ok: true, queued: true}));
  }};
  const window = Object.assign(withHost ? {adsk} : {}, {addEventListener: on});
  // Fake timers: run an interval's ticks immediately; Fusion may inject window.adsk after a few ticks.
  let ticks = 0, cleared = false;
  const setInterval = fn => { cleared = false; while (!cleared && ticks < 100) { ticks++; if (ticks === injectAfterTicks) window.adsk = adsk; fn(); } return 1; };
  const clearInterval = () => { cleared = true; };
  const ctx = {document, window, JSON, Promise, Array, Object, URL, URLSearchParams, String, Date, console, setInterval,
    clearInterval, location: {search}, matchMedia: () => ({matches: systemDark})};
  vm.createContext(ctx); vm.runInContext(script, ctx);
  const render = s => window.fusionJavaScriptHandler.handle('state', JSON.stringify(s));
  const fire = type => (listeners[type] || []).forEach(fn => fn());
  const push = (action, data) => window.fusionJavaScriptHandler.handle(action, data);
  return {$: id => document.getElementById(id), sent, render, ticks: () => ticks, fire, fusionTheme, push,
    theme: () => document.documentElement.dataset.theme};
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
  // Source tags: supplier, else Link for web sources, else Local.
  const tags = row => row.children[0].children.map(t => t.textContent);
  ui.render({library: '/lib', categories: [], settings: {}, portals: [], job: null, parts: [
    {id: 'A', name: 'A', supplier: 'TraceParts', source: 'https://www.traceparts.com/x'},
    {id: 'B', name: 'B', supplier: 'LCSC', source: 'https://www.lcsc.com/product-detail/C1.html'},
    {id: 'C', name: 'C', supplier: '', source: '/Users/me/Downloads/bracket.step'},
    {id: 'D', name: 'D', supplier: '', source: 'https://example.com/d.step'}]});
  assert.deepEqual(ui.$('list').children.map(tags), [['TraceParts'], ['LCSC'], ['Local'], ['Link']]);
  ui.$('search').value = 'local'; ui.$('search').oninput();
  assert.deepEqual(ui.$('list').children.map(r => r.children[0].textContent), ['C'], 'the source is searchable');
  ui.$('search').value = '';
  ui.render({library: '/lib', parts, categories: ['fasteners', 'semiconductors', 'uncategorized'],
             settings: {cloud_project: 'Parts Library', browser_mode: 'auto'}, portals: ['grabcad', 'traceparts'], job: null});
  assert.match(list[0].children[1].textContent, /7 × 7 × 0.9 mm/);
  assert.equal(list[1].children[2].children.some(b => b.textContent === 'Save to cloud'), false, 'cloud parts hide Save to cloud');
  assert.equal(ui.$('count').textContent, '2 parts');
  // Thumbnails sit at the end of each row: an image when there is a preview, else a placeholder.
  ui.render({library: '/lib', categories: [], settings: {}, portals: [], job: null, parts: [
    {id: 'C1', name: 'Cap', preview_path: '/lib/caps/Cap #1/preview.png', model_sha256: 'abcdef0123456789'},
    {id: 'C2', name: 'Res'}]});
  const [withPic, without] = ui.$('list').children;
  assert.equal(withPic.children.at(-1).tag, 'img');
  assert.equal(withPic.children.at(-1).src, 'file:///lib/caps/Cap%20%231/preview.png?v=abcdef012345');
  assert.equal(without.children.at(-1).textContent, 'No preview');
  ui.$('exportBom').onclick();
  assert.deepEqual(ui.sent.at(-1), {action: 'bom', data: {}});
  ui.$('makePreviews').onclick();
  assert.deepEqual(ui.sent.at(-1), {action: 'make_previews', data: {}});
  ui.render({library: '/lib', parts, categories: ['fasteners', 'semiconductors', 'uncategorized'],
             settings: {cloud_project: 'Parts Library', browser_mode: 'auto'}, portals: ['grabcad', 'traceparts'], job: null});

  ui.$('search').value = 'spacer'; ui.$('search').oninput();
  assert.equal(ui.$('list').children.length, 1);
  ui.$('search').value = '';
  // Category filter: "All categories" plus each category with its count; combines with the search.
  assert.deepEqual(ui.$('catFilter').children.map(o => o.textContent), ['All categories', 'fasteners (1)', 'semiconductors (1)']);
  ui.$('catFilter').value = 'semiconductors'; ui.$('catFilter').onchange();
  assert.deepEqual(ui.$('list').children.map(r => r.children[0].textContent), ['<b>RP2040</b>']);
  ui.$('catFilter').value = ''; ui.$('search').value = 'spacer'; ui.$('search').oninput();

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

  // Projects: a project without a library shows the setup card; its buttons link a library.
  const proj = setup();
  const base = {categories: [], settings: {}, portals: [], job: null};
  proj.render({...base, project: {id: 'urn:p1', name: 'Robot Arm'}, project_setup: true,
               library: '/shared', shared_library: '/shared', library_name: 'Fusion Parts Library',
               parts: [{id: 'NUT', name: 'Nut', library: '/shared', shared: false}]});
  assert.equal(proj.$('setup').hidden, false);
  assert.match(proj.$('setupTitle').textContent, /Robot Arm has no parts library yet/);
  assert.equal(proj.$('libChange').hidden, true);
  for (const [button, mode] of [['useShared', 'shared'], ['chooseFolder', 'choose'], ['newLibrary', 'new']]) {
    proj.$(button).onclick();
    assert.deepEqual(proj.sent.at(-1), {action: 'project_library', data: {mode}});
  }
  // A project library: name and path in the bar, shared parts tagged and copyable, actions name their library.
  proj.render({...base, project: {id: 'urn:p1', name: 'Robot Arm'}, project_setup: false,
               library: '/robot/parts', shared_library: '/shared', library_name: 'Robot Arm',
               parts: [{id: 'SERVO', name: 'Servo', library: '/robot/parts', shared: false},
                       {id: 'NUT', name: 'Nut', library: '/shared', shared: true}]});
  assert.equal(proj.$('setup').hidden, true);
  assert.equal(proj.$('libname').textContent, 'Robot Arm');
  assert.equal(proj.$('libproject').textContent + proj.$('libopen').textContent, 'Project Robot Arm · /robot/parts');
  // Both library paths are links that show the folder in Finder.
  proj.$('libopen').onclick({preventDefault() {}});
  assert.deepEqual(proj.sent.at(-1), {action: 'reveal_library', data: {library: '/robot/parts'}});
  proj.$('libpath').onclick({preventDefault() {}});
  assert.deepEqual(proj.sent.at(-1), {action: 'reveal_library', data: {library: '/shared'}});
  assert.equal(proj.$('libpath').textContent, '/shared');
  const [servo, nut] = proj.$('list').children;
  assert.equal(servo.children[0].children.some(t => t.textContent === 'shared'), false, 'project parts carry no shared tag');
  assert.equal(nut.children[0].children[0].textContent, 'shared');
  const nutButtons = nut.children[2].children.map(b => b.textContent);
  assert.deepEqual(nutButtons.slice(0, 2), ['Insert', 'Copy to project']);
  assert.equal(servo.children[2].children.some(b => b.textContent === 'Copy to project'), false);
  nut.children[2].children[1].onclick();
  assert.deepEqual(proj.sent.at(-1), {action: 'copy_to_project', data: {id: 'NUT', library: '/shared'}});
  nut.children[2].children[0].onclick();
  assert.deepEqual(proj.sent.at(-1), {action: 'insert', data: {id: 'NUT', library: '/shared'}});
  // Change… reopens the choices for this project; Cancel closes them.
  proj.$('libChange').onclick();
  assert.equal(proj.$('setup').hidden, false);
  assert.match(proj.$('setupTitle').textContent, /Change the parts library of Robot Arm/);
  proj.$('setupCancel').onclick();
  assert.equal(proj.$('setup').hidden, true);
  // An unsaved design: shared library, no setup.
  proj.render({...base, project: null, project_setup: false, library: '/shared', shared_library: '/shared', parts: []});
  assert.equal(proj.$('libname').textContent, 'Shared library');
  assert.match(proj.$('libproject').textContent, /^Unsaved design/);
  assert.equal(proj.$('setup').hidden, true);

  // Fusion injects window.adsk after the page script starts: the panel waits and then loads its state.
  const late = setup(false, 3);
  await Promise.resolve();
  assert.equal(late.sent[0] && late.sent[0].action, 'state', 'panel connects once Fusion injects its bridge');
  assert.equal(late.$('preview').hidden, undefined, 'no browser-preview warning inside Fusion');

  const preview = setup(false);
  assert.equal(preview.$('preview').hidden, false);
  assert.equal(preview.sent.length, 0);
  assert.equal(preview.theme(), 'darkblue', 'outside Fusion the URL theme still applies');
  assert.equal(setup(false, null, '', true).theme(), 'dark', 'a browser preview follows the system setting');
  assert.equal(setup(false, null, '', false).theme(), 'light');
  assert.equal(setup(false, null, '?theme=bogus').theme(), 'light', 'unknown themes are ignored');

  // Fusion's theme: from the page URL first, then with each state, then whenever the panel is focused.
  const themed = setup();
  assert.equal(themed.theme(), 'darkblue');
  themed.render({theme: 'light', parts: [], categories: [], settings: {}, portals: []});
  assert.equal(themed.theme(), 'light');
  themed.fusionTheme.value = 'dark';
  themed.fire('focus');
  await new Promise(r => setImmediate(r));
  assert.equal(themed.theme(), 'dark', 'the panel asks Fusion again when focused');
  assert.equal(themed.sent.filter(m => m.action === 'theme').length, 1);
  // A 'theme' message pushed by the add-in when Fusion's theme changes.
  assert.equal(themed.push('theme', 'darkblue'), 'OK');
  assert.equal(themed.theme(), 'darkblue', 'the add-in can push a new theme at any time');
  themed.fire('mouseenter');
  assert.equal(themed.sent.filter(m => m.action === 'theme').length, 1, 'asks at most once a second');
  console.log('Parts panel: rendering, escaping, search, actions, two-click remove, job state, source hints, source tags, category filter, project libraries, thumbnails, BOM export, late Fusion bridge, browser preview, theme OK');
})().catch(e => { console.error(e); process.exit(1); });
