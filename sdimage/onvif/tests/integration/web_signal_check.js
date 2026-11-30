// Runs the control page's script (extracted from web/index.html) against a fake DOM in node and checks
// the Wi-Fi signal text that debug() writes from /api/debug (v0.8): wpa_supplicant's RSSI as
// "Signal -NN dBm"; without it the vendor driver's 0-100 level (wifi_level_dbm, an old name: it is not
// dBm) as a percentage, never labelled dBm. Also the inline SVG favicon of both pages.
//   node sdimage/onvif/tests/integration/web_signal_check.js sdimage/onvif/web/index.html sdimage/onvif/web/setup.html
// (Windows node; no packages.) The fake DOM follows tests/ptz/web_check.js.
'use strict';
const fs = require('fs');
const vm = require('vm');
const html = fs.readFileSync(process.argv[2], 'utf8');
const setup = process.argv[3] ? fs.readFileSync(process.argv[3], 'utf8') : '';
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
let debugReply = {};
const ctx = {
  console, Intl, Date, Math, JSON, Promise, URLSearchParams, Object, Array, String, Number, Set, Map, RegExp, Error,
  setTimeout: () => 0, clearTimeout: () => {}, setInterval: () => 0, clearInterval: () => {},
  Option: function (t, v) { this.text = t; this.value = v; },
  document: { getElementById: el, querySelectorAll: () => [], querySelector: () => el('_q'), addEventListener() {},
              createElement: () => el('_new'), hidden: false, title: '', body: el('_body') },
  location: { hash: '', href: '', pathname: '/', search: '' }, history: any(), navigator: any(), localStorage: any(),
  addEventListener() {}, matchMedia: () => ({ matches: false, addEventListener() {} }), requestAnimationFrame: () => 0,
  scrollTo() {},
  fetch: async (u) => ({ ok: true, status: 200, json: async () => (String(u).startsWith('/api/debug') ? debugReply : {}) }),
};
ctx.window = ctx;
vm.createContext(ctx);
vm.runInContext(src, ctx, { filename: 'index.html <script>' });

const base = { time_utc: new Date().toISOString(), uptime_s: 100, load: '0.1', mem_avail_kb: 50000, ip: '192.168.1.114',
               mac: '02:00:00:00:7d:21', net_mode: 'station', wifi_quality: 55, wifi_level_dbm: 55,
               router_ping: { gateway: '192.168.1.1', last_ms: 2.5, sent: 30, lost: 0, fails_in_row: 0 },
               processes: { vendor_app: true, wpa_supplicant: true, udhcpc: true }, callhome: { hosts: [], destinations: [] },
               watchdog: 'armed, 60 s timeout, fed every 5 s', firmware: 'cctv-sd v0.8', ptz_cal: { state: 'ok', mode: 'auto' } };
let fails = 0;
function check(name, ok, info) { console.log((ok ? 'PASS ' : 'FAIL ') + name + (ok ? '' : '   -> ' + info)); if (!ok) fails++; }
const wifiRow = () => (el('dbg_health').innerHTML.match(/<p class="k">Wi-Fi<\/p><p class="v">(.*?)<\/p>/) || [])[1] || '';
(async () => {
  debugReply = Object.assign({}, base, { wifi_rssi_dbm: -57, wifi_linkspeed_mbps: 65 });
  await ctx.debug();
  check('RSSI from wpa_supplicant: the Wi-Fi tile says "Signal -57 dBm"', el('g_wifi2').textContent === 'Signal -57 dBm',
        JSON.stringify(el('g_wifi2').textContent));
  check('...and the Live / Wi-Fi card: "Signal -57 dBm · router 2.5 ms, 0 of 30 lost"',
        el('cur_sig').textContent === 'Signal -57 dBm · router 2.5 ms, 0 of 30 lost', JSON.stringify(el('cur_sig').textContent));
  check('debug row: RSSI in dBm + link speed, the driver values without "dBm"',
        wifiRow() === 'station · RSSI -57 dBm, 65 Mbit/s · driver: level 55 %, quality 55', JSON.stringify(wifiRow()));
  debugReply = Object.assign({}, base, { wifi_rssi_dbm: null, wifi_linkspeed_mbps: null });
  await ctx.debug();
  check('no RSSI: the driver level as a percentage, "Signal 55 %" - never "55 dBm"', el('g_wifi2').textContent === 'Signal 55 %'
        && el('cur_sig').textContent === 'Signal 55 % · router 2.5 ms, 0 of 30 lost' && !/55 dBm/.test(el('cur_sig').textContent),
        JSON.stringify([el('g_wifi2').textContent, el('cur_sig').textContent]));
  check('debug row without RSSI', wifiRow() === 'station · RSSI n/a · driver: level 55 %, quality 55', JSON.stringify(wifiRow()));
  debugReply = Object.assign({}, base, { wifi_level_dbm: 55 });                   // a v0.7 onvifd (no wifi_rssi_dbm)
  await ctx.debug();
  check('an older onvifd without wifi_rssi_dbm: "Signal 55 %", not dBm', el('g_wifi2').textContent === 'Signal 55 %',
        JSON.stringify(el('g_wifi2').textContent));
  debugReply = Object.assign({}, base, { wifi_rssi_dbm: null, wifi_level_dbm: 0, wifi_quality: 0 });
  await ctx.debug();
  check('neither (e.g. the setup hotspot): no signal text', el('g_wifi2').textContent === ''
        && el('cur_sig').textContent === 'router 2.5 ms, 0 of 30 lost', JSON.stringify([el('g_wifi2').textContent, el('cur_sig').textContent]));
  debugReply = Object.assign({}, base, { wifi_rssi_dbm: -81, wifi_linkspeed_mbps: null });
  await ctx.debug();
  check('RSSI without link speed', el('g_wifi2').textContent === 'Signal -81 dBm' && wifiRow().startsWith('station · RSSI -81 dBm · driver'),
        JSON.stringify([el('g_wifi2').textContent, wifiRow()]));
  // the favicon: one inline SVG link per page, the same icon on both
  const icon = h => [...h.matchAll(/<link rel="icon" href="data:image\/svg\+xml,([^"]+)">/g)].map(m => decodeURIComponent(m[1]));
  const a = icon(html), b = icon(setup);
  check('index.html: one inline SVG favicon (an <svg> with a viewBox, the camera glyph)', a.length === 1
        && /^<svg xmlns='http:\/\/www\.w3\.org\/2000\/svg' viewBox='[-0-9 ]+'>.*<\/svg>$/.test(a[0]) && /<path d='M15\.5 10\.5l5-3v9l-5-3z'\/>/.test(a[0]),
        JSON.stringify(a));
  if (setup) check('setup.html: the same favicon', b.length === 1 && b[0] === a[0], JSON.stringify(b));
  console.log(fails ? `${fails} FAILED` : 'ALL PASSED');
  process.exit(fails ? 1 : 0);
})();
