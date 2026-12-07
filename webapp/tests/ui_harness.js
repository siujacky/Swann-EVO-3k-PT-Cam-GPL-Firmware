// The page tests' fake browser: a page's own script runs in a vm against a fake DOM, a manual clock and fake
// fetch / WebSocket / MediaSource / getUserMedia / WebAudio. No packages, no network.
'use strict';
const vm = require('vm');
let pass = 0, fail = 0;
function check(name, ok, info) {
  if (ok) pass++; else fail++;
  console.log((ok ? 'PASS ' : 'FAIL ') + name + (ok ? '' : '   -> ' + (typeof info === 'string' ? info : JSON.stringify(info))));
}
function any() {
  const f = function () { return any(); };
  return new Proxy(f, { get: (t, p) => (p === Symbol.toPrimitive ? () => '' : p === 'then' ? undefined : any()), set: () => true, apply: () => any(), construct: () => any() });
}

// cfg: src (the page's script), name, vf (id of the element with the vf controls), vfSw / vfIn (their selectors),
//      replies(W) -> the default answers of fetch, location
async function makeWorld(cfg, opt = {}) {
  const W = { now: 1e12, timers: [], tid: 0, reqs: [], sockets: [], mics: [], media: [], sps: [], modules: [], nodes: [], closedCtx: 0, win: {}, doc: {}, els: {}, replies: {}, opened: [] };
  const mk = (id, extra) => {
    const cls = new Set(), L = {}, attrs = {};
    const base = Object.assign({
      id, textContent: '', innerHTML: '', hidden: false, value: '', disabled: false, checked: false, className: '', dataset: {}, style: {}, options: [], files: [],
      type: 'text', paused: false, currentTime: 0, buffered: { length: 0 }, src: '',
      classList: { toggle(c, on) { if (on === undefined) on = !cls.has(c); if (on) cls.add(c); else cls.delete(c); return on; }, add(c) { cls.add(c); }, remove(c) { cls.delete(c); }, contains(c) { return cls.has(c); } },
      add(o) { this.options.push(o); }, addEventListener(t, f) { (L[t] = L[t] || []).push(f); }, removeEventListener() {},
      replaceChildren() { this.innerHTML = ''; this.textContent = ''; this.options = []; },
      setAttribute(k, v) { attrs[k] = String(v); }, getAttribute(k) { return attrs[k]; }, removeAttribute(k) { delete attrs[k]; },
      fire(t, e) { for (const f of L[t] || []) f(Object.assign({ preventDefault() {}, pointerId: 1 }, e || {})); }, listens: t => (L[t] || []).length,
      querySelectorAll: () => [], querySelector: () => mk('_q'), focus() {}, scrollIntoView() {}, setPointerCapture() {}, play() { this.paused = false; return Promise.resolve(); }, select() {}, remove() {}, click() {},
    }, extra || {});
    return new Proxy(base, { get: (t, p) => (p in t ? t[p] : any()), set: (t, p, v) => { t[p] = v; return true; } });
  };
  // the controls that the page writes into #vf_body / #vf_groups
  const parseVf = html => {
    const at = (t, k) => (new RegExp(k + '="([^"]*)"').exec(t) || [])[1];
    return {
      sw: [...html.matchAll(/<button class="sw [^>]*data-k=[^>]*>/g)].map(m => mk('_sw', { dataset: { k: at(m[0], 'data-k'), v: at(m[0], 'data-v') } })),
      inp: [...html.matchAll(/<select class="field [^>]*>([\s\S]*?)<\/select>/g)].map(m => mk('_sel', { type: 'select-one', dataset: { k: at(m[0], 'data-k') }, value: (/<option value="([^"]*)" selected>/.exec(m[1]) || /<option value="([^"]*)"/.exec(m[1]) || [])[1] || '' }))
        .concat([...html.matchAll(/<input [^>]*data-k=[^>]*>/g)].map(m => mk('_inp', { type: at(m[0], 'type') || 'text', dataset: { k: at(m[0], 'data-k') }, value: at(m[0], ' value') }))),
    };
  };
  const el = id => W.els[id] || (W.els[id] = id === cfg.vf ? mk(id, {
    _p: null, _h: '',
    querySelectorAll(sel) { if (this._h !== this.innerHTML) { this._h = this.innerHTML; this._p = parseVf(this.innerHTML); } return sel === cfg.vfSw ? this._p.sw : sel === cfg.vfIn ? this._p.inp : []; },
  }) : mk(id));
  W.el = el;
  W.ptz = ['up', 'left', 'right', 'down'].map(m => mk('ptz_' + m, { dataset: { m } }));
  const setT = (f, ms, rep) => { const id = ++W.tid; W.timers.push({ id, f, at: W.now + (ms || 0), rep: rep ? (ms || 1) : 0 }); return id; };
  const clr = id => { const i = W.timers.findIndex(t => t.id === id); if (i >= 0) W.timers.splice(i, 1); };
  W.flush = async () => { for (let i = 0; i < 25; i++) await new Promise(r => setImmediate(r)); };
  W.advance = async ms => {
    const end = W.now + ms;
    for (;;) {
      W.timers.sort((a, b) => a.at - b.at);
      const t = W.timers[0];
      if (!t || t.at > end) break;
      W.now = t.at;
      if (t.rep) t.at += t.rep; else W.timers.shift();
      t.f();
      await W.flush();
    }
    W.now = end;
  };
  const fetchMock = async (u, o) => {
    const url = String(u), body = o && o.body ? String(o.body) : '', method = (o && o.method) || 'GET', headers = (o && o.headers) || {};
    W.reqs.push({ t: W.now, url, method, body, headers });
    const key = Object.keys(W.replies).filter(k => url.startsWith(k)).sort((a, b) => b.length - a.length)[0];
    if (key === undefined || W.replies[key] === null) return { ok: false, status: 404, json: async () => ({ ok: false, error: 'not found' }) };
    let r = W.replies[key];
    if (typeof r === 'function') r = await r(url, body, method);
    return { ok: !(r && r.__status), status: (r && r.__status) || 200, json: async () => r, blob: async () => ({ size: 1 }) };
  };
  class FakeWS {
    constructor(url, protos) { Object.assign(this, { url, protos, readyState: opt.manualOpen ? 0 : 1, sent: [], closed: false, bufferedAmount: 0 }); W.sockets.push(this); }
    send(d) { this.sent.push(d); } close() { this.closed = true; this.readyState = 3; }
    msg(m) { if (this.onmessage && !this.closed) this.onmessage({ data: typeof m === 'object' && !(m instanceof ArrayBuffer) ? JSON.stringify(m) : m }); }
    drop() { this.closed = true; this.readyState = 3; if (this.onclose) this.onclose({}); }
  }
  class FakeMS {
    constructor() { this.readyState = 'closed'; this.L = {}; W.media.push(this); this.sbs = []; }
    addEventListener(t, f) { this.L[t] = f; }
    open() { this.readyState = 'open'; if (this.L.sourceopen) this.L.sourceopen(); }
    addSourceBuffer() { const sb = { updating: false, got: [], L: {}, addEventListener(t, f) { this.L[t] = f; }, appendBuffer(b) { if (this.bad) throw new Error('InvalidState'); this.got.push(b); this.updating = !!W.slowSB; }, remove() {}, done() { this.updating = false; this.L.updateend && this.L.updateend(); } }; this.sbs.push(sb); return sb; }
    endOfStream() { this.readyState = 'ended'; }
    static isTypeSupported() { return !opt.noMse; }
  }
  class FakeAC {
    constructor() { this.sampleRate = opt.rate || 48000; this.state = 'running'; this.currentTime = 0; this.destination = {}; }
    get audioWorklet() { return opt.worklet ? { addModule: u => new Promise(ok => { W.modules.push({ u, ok }); if (opt.worklet === 'fast') ok(); }) } : undefined; }
    createGain() { return { gain: { value: 1 }, connect() {} }; }
    createMediaStreamSource() { return { connect() {} }; }
    createScriptProcessor() { const sp = { connect() {}, disconnect() {}, onaudioprocess: null, pcm(v, n) { if (this.onaudioprocess) this.onaudioprocess({ inputBuffer: { getChannelData: () => new Float32Array(n || 2048).fill(v) } }); } }; W.sps.push(sp); return sp; }
    createBuffer(c, n) { return { duration: n / 8000, getChannelData: () => new Float32Array(n) }; }
    createBufferSource() { return { connect() {}, start() {} }; }
    resume() {} close() { this.closed = true; W.closedCtx++; }
  }
  const ctx = {
    console, Intl, Math, JSON, Promise, URLSearchParams, Object, Array, String, Number, Set, Map, RegExp, Error, Uint8Array, Float32Array, ArrayBuffer,
    Date: Object.assign(function (...a) { return a.length ? new Date(...a) : new Date(W.now); }, { now: () => W.now, parse: Date.parse }),
    setTimeout: (f, ms) => setT(f, ms, false), clearTimeout: clr, setInterval: (f, ms) => setT(f, ms, true), clearInterval: clr,
    Option: function (t, v) { this.text = t; this.value = v; },
    document: { getElementById: el, querySelectorAll: s => (s === '[data-m]' ? W.ptz : []), querySelector: () => el('_q'), addEventListener(t, f) { (W.doc[t] = W.doc[t] || []).push(f); }, removeEventListener() {},
      createElement: () => mk('_new'), hidden: false, title: '', body: el('_body'), fullscreenElement: null, activeElement: { tagName: 'BODY' }, execCommand: () => true },
    location: Object.assign({ hash: '', href: '', pathname: '/', search: '', protocol: 'http:', hostname: '192.0.2.7', host: '192.0.2.7', origin: 'http://192.0.2.7', reload() {} }, cfg.location, opt.location),
    history: any(), localStorage: any(), addEventListener(t, f) { (W.win[t] = W.win[t] || []).push(f); },
    navigator: { mediaDevices: opt.noMic ? undefined : { getUserMedia: () => new Promise((ok, no) => { const m = { stopped: 0, grant() { ok({ getTracks: () => [{ stop: () => { m.stopped++; } }] }); }, deny() { no(new Error('denied')); } }; W.mics.push(m); }) } },
    matchMedia: () => ({ matches: false, addEventListener() {} }), requestAnimationFrame: () => 0, scrollTo() {}, open(u) { W.opened.push(u); },
    fetch: fetchMock, WebSocket: FakeWS, AudioContext: FakeAC, MediaSource: FakeMS, Blob: function () {},
    AudioWorkletNode: function () { const n = { port: { onmessage: null }, connect() {}, disconnect() { n.gone = true; }, pcm(v, k) { if (n.port.onmessage) n.port.onmessage({ data: new Float32Array(k || 1024).fill(v) }); } }; W.nodes.push(n); return n; }, URL: { createObjectURL: () => 'blob:x', revokeObjectURL() {} }, isSecureContext: true,
  };
  ctx.Date.prototype = Date.prototype;
  ctx.window = ctx;
  if (opt.noMsApi) delete ctx.MediaSource;
  W.ctx = ctx;
  W.password = !!opt.password;
  W.mediadOn = opt.mediad !== false;
  W.replies = Object.assign(cfg.replies(W), opt.replies || {});
  W.hide = async h => { ctx.document.hidden = h; for (const f of W.doc.visibilitychange || []) f(); await W.flush(); };
  W.goto = async h => { ctx.location.hash = '#' + h; for (const f of W.win.hashchange || []) f(); await W.flush(); };
  W.vids = () => W.sockets.filter(s => s.url.includes('/ws/video')); W.talks = () => W.sockets.filter(s => s.url.includes('/ws/talk')); W.auds = () => W.sockets.filter(s => s.url.includes('/ws/audio'));
  W.gets = u => W.reqs.filter(r => r.url.startsWith(u) && r.method === 'GET').length;
  W.posts = u => W.reqs.filter(r => r.url.startsWith(u) && r.method === 'POST');
  vm.createContext(ctx);
  vm.runInContext(cfg.src, ctx, { filename: cfg.name });
  W.eval = e => vm.runInContext(e, ctx);
  await W.flush();
  return W;
}
const enc = s => { const b = new Uint8Array(12); for (let i = 0; i < 4; i++) b[4 + i] = s.charCodeAt(i); b[8] = enc.n = (enc.n || 0) + 1; return b.buffer; };
const INIT = () => enc('ftyp'), SEG = () => enc('moof');
const tag = b => String.fromCharCode(...new Uint8Array(b, 4, 4)) + new Uint8Array(b)[8];

function done() {
  console.log(`\nResult: ${pass}/${pass + fail} passed`);
  process.exit(fail ? 1 : 0);
}
module.exports = { check, makeWorld, done, INIT, SEG, tag };
