// Runs the control page's script (extracted from web/index.html) against a fake DOM in node and checks
// the pan/tilt position line that refresh() writes from /api/status:
//   node sdimage/onvif/tests/ptz/web_check.js sdimage/onvif/web/index.html   (Windows node; no packages)
'use strict';
const fs = require('fs');
const vm = require('vm');
const html = fs.readFileSync(process.argv[2], 'utf8');
const scripts = [...html.matchAll(/<script>([\s\S]*?)<\/script>/g)].map(m => m[1]);
const src = scripts[scripts.length - 1];

function any() {                      // a callable that answers every property with another one
  const f = function () { return any(); };
  return new Proxy(f, { get: (t, p) => (p === Symbol.toPrimitive ? () => '' : p === 'then' ? undefined : any()),
                        set: () => true, apply: () => any(), construct: () => any() });
}
const els = {};
function el(id) {
  if (els[id]) return els[id];
  const cls = new Set();
  const base = {
    id, textContent: '', innerHTML: '', hidden: false, value: '', disabled: false, checked: false, className: '',
    dataset: {}, style: {}, options: [], files: [],
    classList: { toggle(c, on) { if (on === undefined) on = !cls.has(c); if (on) cls.add(c); else cls.delete(c); return on; },
                 add(c) { cls.add(c); }, remove(c) { cls.delete(c); }, contains(c) { return cls.has(c); } },
    add(o) { this.options.push(o); },
  };
  return (els[id] = new Proxy(base, { get: (t, p) => (p in t ? t[p] : any()), set: (t, p, v) => { t[p] = v; return true; } }));
}
let status = {};
const ctx = {
  console, Intl, Date, Math, JSON, Promise, URLSearchParams, Object, Array, String, Number, Set, Map, RegExp, Error,
  setTimeout: () => 0, clearTimeout: () => {}, setInterval: () => 0, clearInterval: () => {},
  Option: function (t, v) { this.text = t; this.value = v; },
  document: { getElementById: el, querySelectorAll: () => [], querySelector: () => el('_q'), addEventListener() {},
              createElement: () => el('_new'), hidden: false, title: '', body: el('_body') },
  location: { hash: '', href: '', pathname: '/', search: '' }, history: any(), navigator: any(), localStorage: any(),
  addEventListener() {}, matchMedia: () => ({ matches: false, addEventListener() {} }), requestAnimationFrame: () => 0,
  scrollTo() {},
  fetch: async (u) => ({ ok: true, status: 200, json: async () => (String(u).startsWith('/api/status') ? status : {}) }),
};
ctx.window = ctx;
vm.createContext(ctx);
vm.runInContext(src, ctx, { filename: 'index.html <script>' });

const base = { name: 'cam', rtsp: 'rtsp://x/live/profile.0', tracking: 0, highlight: 1, events: {}, pan: 0.25, tilt: -0.5, moving: false };
let fails = 0;
function check(name, ok, info) { console.log((ok ? 'PASS ' : 'FAIL ') + name + (ok ? '' : '   -> ' + info)); if (!ok) fails++; }
(async () => {
  const pos = el('pos');
  status = Object.assign({}, base, { ptz_calibrated: false, ptz_cal: { state: 'aborted' } });
  await ctx.refresh();
  check("not calibrated: position line says so, in red ('bad')", pos.textContent === 'Pan 0.25 · Tilt -0.50 · not calibrated'
        && pos.classList.contains('bad'), JSON.stringify(pos.textContent) + ' bad=' + pos.classList.contains('bad'));
  status = Object.assign({}, base, { ptz_calibrated: false, moving: true, ptz_cal: { state: 'failed' } });
  await ctx.refresh();
  check('not calibrated and moving', pos.textContent === 'Pan 0.25 · Tilt -0.50 · not calibrated · moving', JSON.stringify(pos.textContent));
  status = Object.assign({}, base, { ptz_calibrated: true, ptz_cal: { state: 'ok' } });
  await ctx.refresh();
  check('calibrated: the usual line, not red', pos.textContent === 'Pan 0.25 · Tilt -0.50 · hold an arrow to move'
        && !pos.classList.contains('bad'), JSON.stringify(pos.textContent));
  status = Object.assign({}, base, { ptz_calibrated: false, ptz_cal: { state: 'running', axis: 'tilt', step: 'to the end stop' } });
  await ctx.refresh();
  check('running: progress, not red', pos.textContent === 'Calibrating tilt · to the end stop…' && !pos.classList.contains('bad'),
        JSON.stringify(pos.textContent));
  status = Object.assign({}, base, { ptz_cal: { state: 'none' } });            // an older onvifd: no ptz_calibrated
  await ctx.refresh();
  check('no ptz_calibrated field (older onvifd): the usual line', pos.textContent === 'Pan 0.25 · Tilt -0.50 · hold an arrow to move'
        && !pos.classList.contains('bad'), JSON.stringify(pos.textContent));
  console.log(fails ? fails + ' FAILED' : 'all passed');
  process.exit(fails ? 1 : 0);
})().catch(e => { console.log('FAIL exception ' + e.stack); process.exit(1); });
