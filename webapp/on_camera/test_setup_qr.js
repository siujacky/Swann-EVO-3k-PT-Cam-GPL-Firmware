// SPDX-License-Identifier: MIT
// Tests setup_v09.html and index_v09.html Wi-Fi QR generator / parser UI offline in Node.
//   node test_setup_qr.js webapp/on_camera/setup_v09.html webapp/on_camera/index_v09.html
'use strict';
const fs = require('fs');
const vm = require('vm');
const setupHtml = fs.readFileSync(process.argv[2], 'utf8');
const indexHtml = fs.readFileSync(process.argv[3], 'utf8');
let fails = 0;
function check(name, ok, info) {
  console.log((ok ? 'PASS ' : 'FAIL ') + name + (ok ? '' : '   -> ' + JSON.stringify(info)));
  if (!ok) fails++;
}
const getScript = h => {
  const s = [...h.matchAll(/<script>([\s\S]*?)<\/script>/g)].map(m => m[1]);
  return s[s.length - 1];
};
function makeDom(fetchImpl) {
  const els = {};
  function any() {
    const f = function () { return any(); };
    return new Proxy(f, { get: (t, p) => (p === Symbol.toPrimitive ? () => '' : p === 'then' ? undefined : any()), set: () => true, apply: () => any() });
  }
  function el(id) {
    if (els[id]) return els[id];
    const attrs = {}, cls = new Set();
    const base = {
      id, textContent: '', innerHTML: '', hidden: false, value: '', type: 'password', disabled: false, className: '',
      dataset: {}, style: {}, options: [], files: [],
      setAttribute(k, v) { attrs[k] = String(v); }, getAttribute(k) { return attrs[k] || null; },
      focus() {}, querySelectorAll: () => [], querySelector: () => el('_q'),
      classList: { toggle(c, on) { if (on === undefined) on = !cls.has(c); if (on) cls.add(c); else cls.delete(c); return on; },
                   add(c) { cls.add(c); }, remove(c) { cls.delete(c); }, contains(c) { return cls.has(c); } },
      add(o) { this.options.push(o); },
      replaceChildren() { Object.assign(this, { innerHTML: '', textContent: '', options: [] }); },
    };
    return (els[id] = new Proxy(base, { get: (t, p) => (p in t ? t[p] : any()), set: (t, p, v) => { t[p] = v; return true; } }));
  }
  const ctx = {
    console, Intl, Date, Math, JSON, Promise, URLSearchParams, Object, Array, String, Number, Set, Map, RegExp, Error, Uint8Array, Float32Array,
    setTimeout: () => 0, clearTimeout: () => {}, setInterval: () => 0, clearInterval: () => {},
    Option: function (t, v) { this.text = t; this.value = v; },
    document: { getElementById: el, querySelectorAll: () => [], querySelector: () => el('_q'), addEventListener() {},
                createElement: () => el('_new'), hidden: false, title: '', body: el('_body') },
    location: { hash: '', href: '', pathname: '/', search: '' }, history: any(), navigator: any(), localStorage: any(),
    addEventListener() {}, matchMedia: () => ({ matches: false, addEventListener() {} }), requestAnimationFrame: () => 0,
    scrollTo() {}, fetch: fetchImpl,
  };
  ctx.window = ctx;
  vm.createContext(ctx);
  return { ctx, el };
}

(async () => {
  // 1. Structural ID check on setup_v09.html
  const setupSrc = getScript(setupHtml);
  const setupIds = new Set([...setupHtml.matchAll(/\bid="([^"]+)"/g)].map(m => m[1]));
  const setupUsed = [...setupSrc.matchAll(/\$\(\s*'([A-Za-z0-9_-]+)'\s*\)/g)].map(m => m[1]);
  const missing = [...new Set(setupUsed)].filter(x => !setupIds.has(x));
  check('setup_v09.html: every $("id") used by script exists in DOM', missing.length === 0, missing);

  // 2. Run setup_v09.html end-to-end
  const posts = [];
  const S = makeDom(async (u, opts) => {
    if (opts && opts.method === 'POST') {
      posts.push({ u, body: String(opts.body) });
      return { ok: true, status: 200, json: async () => ({ ok: true, name: 'cctv-7d21' }) };
    }
    if (u === '/api/setup/info') {
      return { ok: true, status: 200, json: async () => ({ name: 'cctv-7d21', mac: '02:00:00:00:7d:21', firmware: 'cctv-sd v0.9', setup_ssid: 'CCTV-Setup-7d21', aps: [{ ssid: 'CCTV-CamNet', signal: -52, security: 1 }] }) };
    }
    return { ok: true, status: 200, json: async () => ({}) };
  });
  S.el('ap_qr_sec').hidden = true; S.el('ap_qr_box').hidden = true; S.el('qr_imp_box').hidden = true; S.el('done_view').hidden = true;
  vm.runInContext(setupSrc, S.ctx, { filename: 'setup_v09.html <script>' });
  await new Promise(r => setImmediate(r));
  check('setup_v09.html: setup_ssid renders open-AP QR SVG', !S.el('ap_qr_sec').hidden && S.el('ap_qr_svg').innerHTML.startsWith('<svg') && S.el('ap_qr_ssid').textContent === 'WIFI:T:nopass;S:CCTV-Setup-7d21;;', S.el('ap_qr_ssid').textContent);

  S.el('qr_paste').value = 'WIFI:T:WPA;S:Cam\\;Net;P:Pass\\:12345678;;';
  S.el('qr_fill').onclick();
  check('setup_v09.html: WIFI: QR import parses escaped SSID & password and clears input',
        S.el('ssid').value === 'Cam;Net' && S.el('pass').value === 'Pass:12345678' && S.el('qr_paste').value === '',
        [S.el('ssid').value, S.el('pass').value]);

  S.el('qr_paste').value = 'WIFI:T:WEP;S:OldNet;P:12345;;';
  S.el('qr_fill').onclick();
  check('setup_v09.html: WEP QR rejected without overwriting SSID', S.el('ssid').value === 'Cam;Net' && /WEP/.test(S.el('qr_imp_msg').textContent), S.el('qr_imp_msg').textContent);

  S.el('ssid').value = 'CCTV-CamNet'; S.el('pass').value = 'CamNetSecret2026!';
  await S.el('save').onclick();
  check('setup_v09.html: Connect renders WIFI: QR SVG on done screen & clears password input',
        S.el('form_view').hidden === true && S.el('done_view').hidden === false && S.el('pass').value === ''
        && S.el('d_qr_svg').innerHTML.startsWith('<svg') && !S.el('d_qr_sub').textContent.includes('CamNetSecret2026!'),
        [S.el('d_qr_sub').textContent, S.el('d_qr_svg').innerHTML.slice(0, 40)]);

  S.el('d_qr_toggle').onclick();
  check('setup_v09.html: Hide QR clears SVG', S.el('d_qr_svg').hidden === true && S.el('d_qr_svg').innerHTML === '' && S.el('d_qr_toggle').textContent === 'Show QR');
  S.el('d_qr_toggle').onclick();
  check('setup_v09.html: Show QR restores SVG', S.el('d_qr_svg').hidden === false && S.el('d_qr_svg').innerHTML.startsWith('<svg'));

  // 3. Run index_v09.html Settings -> Wi-Fi QR panel
  const idxPosts = [];
  const I = makeDom(async (u, opts) => {
    if (opts && opts.method === 'POST') { idxPosts.push(u); return { ok: true, status: 200, json: async () => ({ ok: true }) }; }
    if (u === '/api/config') return { ok: true, status: 200, json: async () => ({ name: 'cctv-7d21', wifi_ssid: 'CCTV-CamNet', tz: 'UTC0', admin_user: 'admin', auth_enabled: 0 }) };
    if (u === '/api/debug') return { ok: true, status: 200, json: async () => ({ time_utc: new Date().toISOString(), router_ping: {}, callhome: { hosts: [], destinations: [] } }) };
    return { ok: true, status: 200, json: async () => ({ ok: true, presets: [] }) };
  });
  I.el('wifi_qr_box').hidden = true; I.el('q_out').hidden = true;
  vm.runInContext(getScript(indexHtml), I.ctx, { filename: 'index_v09.html <script>' });
  await new Promise(r => setImmediate(r));
  I.el('qr_open').onclick();
  check('index_v09.html: Show Wi-Fi QR panel opens and pre-fills current SSID', I.el('wifi_qr_box').hidden === false && I.el('q_ssid').value === 'CCTV-CamNet', I.el('q_ssid').value);

  I.el('q_pass').value = 'short';
  I.el('q_make').onclick();
  check('index_v09.html: rejects <8 char WPA passphrase', I.el('q_out').hidden === true && /8 to 63/.test(I.el('q_msg').textContent), I.el('q_msg').textContent);

  const postsBefore = idxPosts.length;
  I.el('q_pass').value = 'CamNetSecret2026!';
  I.el('q_make').onclick();
  check('index_v09.html: generates client-side QR SVG with 0 network posts & masked caption',
        I.el('q_out').hidden === false && I.el('q_svg').innerHTML.startsWith('<svg')
        && idxPosts.length === postsBefore && !I.el('q_sub').textContent.includes('CamNetSecret2026!'),
        [idxPosts.length - postsBefore, I.el('q_sub').textContent]);

  I.el('q_clear').onclick();
  check('index_v09.html: Clear wipes password and SVG', I.el('q_pass').value === '' && I.el('q_svg').innerHTML === '' && I.el('q_out').hidden === true);

  I.el('w_qr').value = 'WIFI:T:WPA;S:OtherNet;P:OtherPass999;;';
  I.el('w_qr_fill').onclick();
  check('index_v09.html: Join-network WIFI: QR fill populates SSID & password',
        I.el('w_ssid').value === 'OtherNet' && I.el('w_pass').value === 'OtherPass999' && I.el('w_qr').value === '');

  console.log(fails ? `${fails} FAILED` : 'ALL PASSED');
  process.exit(fails ? 1 : 0);
})();
