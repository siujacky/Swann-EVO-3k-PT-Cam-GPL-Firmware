// The gateway page's own script (static/app.js, unmodified) in the fake browser of ui_harness.js:
//   node webapp/tests/test_ui_gateway.js webapp/static/app.js webapp/static/index.html
'use strict';
const fs = require('fs');
const path = require('path');
const { check, makeWorld, done, INIT, SEG, tag } = require(path.join(__dirname, 'ui_harness.js'));
const src = fs.readFileSync(process.argv[2], 'utf8');
const html = fs.readFileSync(process.argv[3], 'utf8');
const SCHEMA = JSON.parse(fs.readFileSync(path.join(__dirname, '..', 'vf_schema.json'), 'utf8'));
const cfg = {
  src, name: 'app.js', vf: 'vf_groups', vfSw: '.vf-sw', vfIn: '.vf-in',
  location: { hostname: 'localhost', host: 'localhost:8088', origin: 'http://localhost:8088' },
  replies: W => ({
    '/api/status': { name: 'cctv-7d21', rtsp: 'rtsp://192.0.2.7/live/profile.0', events: { fall: true } },
    '/api/config': { name: 'cctv-7d21', label: 'SWIFI SE3KPT', tz: 'CST6CDT,M3.2.0,M11.1.0', pan_invert: 0, tilt_invert: 0, led: 1, ntp: '', wifi_ssid: 'home', ptz_calibrate: 'auto' },
    '/api/debug': { time_utc: new Date(W.now).toISOString(), router_ping: {}, callhome: { hosts: [], destinations: [] } },
    '/api/ptz/presets': { ok: true, presets: [] },
    '/api/gateway/info': () => ({ ok: true, camera_host: '192.0.2.7', http_port: 80, rtsp_port: 554, talk_refused: W.password ? '' : 'Talking needs a camera password', streams: {}, talkback: {} }),
    '/api/vf/schema': { ok: true, available: true, status: { mode: 'vf' }, values: { 'isp.daynight': 'auto' }, schema: SCHEMA },
    '/api/vf/config': { ok: true },
  }),
};
const world = opt => makeWorld(cfg, Object.assign({ password: true }, opt));
const start = async (opt) => { const w = await world(opt); w.el('btn_ptt').fire('pointerdown'); await w.flush(); w.mics[0].grant(); await w.flush(); w.talks()[0].msg({ type: 'ready' }); await w.flush(); return w; };

(async () => {
  let W, b, ws;
  // ------------------------------------------------------------------ talk
  W = await world(); b = W.el('btn_ptt');
  b.fire('pointerdown'); await W.flush(); b.fire('pointerup'); W.mics[0].grant(); await W.flush();
  check('PTT released while the microphone prompt is open: no talk socket, microphone stopped', W.talks().length === 0 && W.mics[0].stopped === 1 && W.eval('talkActive') === false, [W.talks().length, W.mics[0].stopped]);
  W = await world({ manualOpen: true }); b = W.el('btn_ptt');
  b.fire('pointerdown'); await W.flush(); W.mics[0].grant(); await W.flush(); ws = W.talks()[0]; b.fire('pointerup'); ws.readyState = 1; ws.msg({ type: 'ready' }); await W.flush();
  check('PTT released before the camera is ready: closed, no sound sent, microphone stopped', ws.closed && ws.sent.every(x => typeof x === 'string') && W.mics[0].stopped === 1 && W.eval('talkActive') === false);
  W = await world(); b = W.el('btn_ptt');
  for (let i = 0; i < 3; i++) { b.fire('pointerdown'); await W.flush(); b.fire('pointerup'); await W.flush(); }
  W.mics.forEach(m => m.grant()); await W.flush();
  check('three impatient presses: no socket, every microphone stopped', W.talks().length === 0 && W.mics.length === 3 && W.mics.every(m => m.stopped === 1));
  W = await world(); b = W.el('btn_ptt'); b.fire('pointerdown'); await W.flush(); b.fire('pointerdown'); await W.flush();
  check('a second press while the first is starting does nothing', W.mics.length === 1);
  W = await start(); ws = W.talks()[0];
  for (let i = 0; i < 4; i++) W.sps[0].pcm(0.1);
  check('held: 160-byte frames are sent, the button says so', ws.sent.length === 8 && ws.sent.every(x => x.byteLength === 160) && W.el('btn_ptt_t').textContent === 'Talking…');
  W.el('btn_ptt').fire('pointerup'); const n = ws.sent.length; W.sps[0].pcm(0.1);
  check('released: stop, everything closed, nothing more is sent', ws.closed && ws.sent[n - 1] === '{"type":"stop"}' && ws.sent.length === n && W.mics[0].stopped === 1 && W.closedCtx === 1);
  W = await start({ worklet: 'slow' }); ws = W.talks()[0]; W.el('btn_ptt').fire('pointerup'); W.modules.forEach(m => m.ok()); await W.flush();
  check('released while the audio worklet loads: no node is created, nothing is sent', W.nodes.length === 0 && ws.closed && W.mics[0].stopped === 1);
  W = await start({ worklet: 'fast' }); ws = W.talks()[0]; for (let i = 0; i < 6; i++) W.nodes[0].pcm(0.1);
  check('audio worklet: its file is ours, frames are sent', W.modules[0].u === '/static/mic-worklet.js' && ws.sent.length === 6 && ws.sent[0].byteLength === 160, ws.sent.length);
  for (const [name, f] of [['pointercancel', w => w.el('btn_ptt').fire('pointercancel')], ['lostpointercapture', w => w.el('btn_ptt').fire('lostpointercapture')], ['window blur', w => w.win.blur.forEach(x => x())],
    ['tab hidden', w => w.hide(true)], ['another view', w => w.goto('settings')], ['pagehide', w => w.win.pagehide.forEach(x => x())], ['the connection breaks', w => w.talks()[0].drop()],
    ['the gateway ends it', w => w.talks()[0].msg({ type: 'error', error: 'Talk has ended' })]]) {
    W = await start(); await f(W); await W.flush();
    check('talking, then ' + name + ': talk ends', W.talks()[0].closed && W.mics[0].stopped === 1 && W.eval('talkActive') === false);
  }
  const lock = async () => { const w = await world(); w.el('btn_talk_lock').onclick(); await w.flush(); w.mics[0].grant(); await w.flush(); w.talks()[0].msg({ type: 'ready' }); await w.flush(); return w; };
  W = await lock(); W.el('btn_ptt').fire('pointerup'); W.win.blur.forEach(x => x());
  check('locked: stays on when the button is released or the window loses the focus', !W.talks()[0].closed);
  await W.advance(299000); check('...for 5 minutes', !W.talks()[0].closed); await W.advance(2000); check('...then it ends', W.talks()[0].closed && W.mics[0].stopped === 1);
  W = await lock(); await W.hide(true); check('locked and the tab is hidden: talk ends', W.talks()[0].closed && W.mics[0].stopped === 1);
  W = await lock(); W.el('btn_talk_lock').onclick(); check('lock pressed again: talk ends', W.talks()[0].closed && W.mics[0].stopped === 1);
  W = await world({ password: false }); W.el('btn_ptt').fire('pointerdown'); await W.flush();
  check('a camera without a password: the microphone is not even asked for, the reason is shown', W.mics.length === 0 && W.talks().length === 0 && /password/.test(W.el('talk_status').textContent));
  W = await world({ noMic: true }); W.el('btn_talk_lock').onclick(); await W.flush();
  check('no getUserMedia: the hint is shown, nothing is left locked', W.el('mic_secure_warn').hidden === false && W.eval('talkLocked') === false);
  W = await world(); W.el('btn_ptt').fire('pointerdown'); await W.flush(); W.mics[0].deny(); await W.flush();
  check('microphone denied: said, the next press works', /not allowed/.test(W.el('talk_status').textContent) && W.eval('talkWant') === false);
  {
    const run = (f, rate) => { const d = W.eval('makeDecimator')(rate), out = []; for (let k = 0; k < 40; k++) { const x = new Float32Array(1024); for (let i = 0; i < 1024; i++) x[i] = 0.5 * Math.sin(2 * Math.PI * f * (k * 1024 + i) / rate); out.push(...d(x)); } return out.slice(400); };
    const level = (q, f) => { let re = 0, im = 0; for (let k = 0; k < q.length; k++) { re += q[k] * Math.cos(2 * Math.PI * f * k / 8000); im -= q[k] * Math.sin(2 * Math.PI * f * k / 8000); } return 2 * Math.hypot(re, im) / q.length; };
    for (const rate of [48000, 44100, 16000]) check('talk resampler at ' + rate + ' Hz: 5 kHz does not fold back, 1 kHz passes', level(run(5000, rate), 3000) < 0.01 && Math.abs(level(run(1000, rate), 1000) - 0.5) < 0.03);
  }

  // ------------------------------------------------------------------ player
  const play = async () => { const w = await world(); const s = w.vids()[0]; s.msg({ type: 'info', codec: 'x', width: 960, height: 720 }); s.msg(INIT()); w.media[0].open(); s.msg(SEG()); return w; };
  const run = async (w, ms, ct = true, seg = true) => { for (let t = 0; t < ms; t += 250) { if (seg) w.vids().slice(-1)[0].msg(SEG()); if (ct) w.el('live_video').currentTime += 0.25; await w.advance(250); } };
  W = await world(); check('one connection, to the gateway itself', W.vids().length === 1 && W.vids()[0].url === 'ws://localhost:8088/ws/video?stream=sd', W.vids().map(s => s.url));
  W = await play(); check('live only with a picture', W.el('video_overlay').hidden === true && !W.el('stream_badge').classList.contains('offline'));
  W = await world(); W.slowSB = true; ws = W.vids()[0]; ws.msg({ type: 'info', codec: 'x', width: 960, height: 720 }); ws.msg(INIT()); W.media[0].open();
  for (let i = 0; i < 5; i++) ws.msg(SEG());
  const old = W.media[0].sbs[0]; ws.msg({ type: 'info', codec: 'x', width: 2560, height: 1920 }); const i2 = INIT(), n1 = SEG(); ws.msg(i2); ws.msg(n1); const oldN = old.got.length; W.media[1].open(); old.done(); W.media[1].sbs[0].done(); W.media[1].sbs[0].done();
  check('a re-init: the new player gets the new init first and no old segment', W.media[1].sbs[0].got[0] === i2 && W.media[1].sbs[0].got[1] === n1 && W.media[1].sbs[0].got.length === 2 && old.got.length === oldN, W.media[1].sbs[0].got.map(tag));
  W = await world(); ws = W.vids()[0]; ws.msg({ type: 'info', codec: 'x', width: 960, height: 720 }); const i3 = INIT(); ws.msg(i3); for (let i = 0; i < 40; i++) ws.msg(SEG());
  W.slowSB = true; W.media[0].open(); for (let i = 0; i < 50; i++) W.media[0].sbs[0].done();
  check('a slow start: the init is never trimmed away', W.media[0].sbs[0].got[0] === i3 && W.media[0].sbs[0].got.length === 41, W.media[0].sbs[0].got.length);
  for (const [name, f] of [['SourceBuffer error', w => w.media[0].sbs[0].L.error()], ['<video> error', w => w.el('live_video').onerror()], ['an append that throws', w => { w.media[0].sbs[0].bad = true; w.vids()[0].msg(SEG()); }], ['the socket closes', w => w.vids()[0].drop()]]) {
    W = await play(); f(W); await W.flush();
    check(name + ': not live any more', W.vids()[0].closed && W.el('stream_badge').classList.contains('offline') && W.el('video_overlay').hidden === false);
    await W.advance(2500); check('...and a new connection', W.vids().length === 2 && !W.vids()[1].closed, W.vids().length);
  }
  W = await play(); await run(W, 5000); check('pictures arrive and the player moves: live', W.el('video_overlay').hidden === true && W.vids().length === 1);
  await W.advance(4000); check('no picture for 4 s: said over the picture, the LIVE badge is off', /No new picture/.test(W.el('video_overlay_t').textContent) && W.el('stream_badge').classList.contains('offline') && W.el('video_overlay').hidden === false);
  await run(W, 1000); check('...pictures again: live again, and the badge says so', W.el('video_overlay').hidden === true && W.el('stream_meta').textContent === 'LIVE · 960×720', W.el('stream_meta').textContent);
  await W.advance(32000); check('no picture for half a minute: the connection is replaced', W.vids()[0].closed);
  W = await play(); await run(W, 2000); await run(W, 5000, false); check('pictures arrive but the player does not move: said', /stuck/.test(W.el('video_overlay_t').textContent) && W.el('video_overlay').hidden === false, W.el('video_overlay_t').textContent);
  await run(W, 5000, false); check('...and restarted', W.vids()[0].closed);
  W = await play(); W.vids()[0].msg({ type: 'status', live: false, error: 'no picture for 8 s' }); check('the gateway says that the camera sends nothing: shown', /no picture/.test(W.el('video_overlay_t').textContent) && W.el('video_overlay').hidden === false);
  W = await play(); W.el('btn_listen').onclick(); await W.hide(true);
  check('tab hidden: video and listen are closed', W.vids()[0].closed && W.auds()[0].closed);
  await W.advance(60000); check('...nothing reconnects in the background', W.sockets.length === 2);
  await W.hide(false); check('...and both come back when it is shown', W.vids().length === 2 && !W.vids()[1].closed && W.auds().length === 2 && !W.auds()[1].closed);
  W = await play(); await W.goto('settings'); check('on another view the video is closed', W.vids()[0].closed); await W.goto('live'); check('...and back on Live it runs again', W.vids().length === 2 && !W.vids()[1].closed);
  W = await play(); W.vids()[0].drop(); await W.hide(true); await W.advance(60000); await W.hide(false); check('dropped, hidden, shown a minute later: a new connection', W.vids().length === 2 && !W.vids()[1].closed);
  W = await play(); W.el('btn_listen').onclick(); W.el('btn_listen').onclick(); await W.hide(true); await W.hide(false); check('Listen switched off by the user stays off', W.auds().length === 1);
  // stills
  W = await world({ replies: { '/api/snapshot.jpg': {} } }); W.el('mode_still').onclick(); await W.flush();
  check('stills: the stream is closed, a picture is asked for', W.vids()[0].closed && W.gets('/api/snapshot.jpg') === 1 && W.el('video_overlay').hidden === true);
  await W.advance(5000); check('...one per second', W.gets('/api/snapshot.jpg') === 6, W.gets('/api/snapshot.jpg'));
  W.replies['/api/snapshot.jpg'] = { __status: 503, error: 'No keyframe received from the camera' }; await W.advance(1100);
  check('...a missing one is said: an old picture does not look live', /No keyframe/.test(W.el('video_overlay_t').textContent) && W.el('video_overlay').hidden === false && W.el('stream_badge').classList.contains('offline'));
  await W.hide(true); const k0 = W.gets('/api/snapshot.jpg'); await W.advance(10000); check('...and nothing is asked for in a hidden tab', W.gets('/api/snapshot.jpg') === k0);
  W = await world({ noMse: true, replies: { '/api/snapshot.jpg': {} } }); W.vids()[0].msg({ type: 'info', codec: 'x', width: 1, height: 1 }); await W.flush();
  check('a browser that cannot play the stream: stills', W.gets('/api/snapshot.jpg') === 1 && W.vids()[0].closed);

  // ------------------------------------------------------------------ settings
  W = await world(); await W.goto('vf'); await W.flush();
  const sw = () => W.el('vf_groups').querySelectorAll('.vf-sw'), fld = k => W.el('vf_groups').querySelectorAll('.vf-in').find(e => e.dataset.k === k);
  check('VF page: every setting of vf_ctl.h, defaults where vf.conf has none', sw().length + W.el('vf_groups').querySelectorAll('.vf-in').length === SCHEMA.length && fld('isp.mains_hz').value === '60' &&
    sw().find(x => x.dataset.k === 'npu.enable').dataset.v === '1', [sw().length, W.el('vf_groups').querySelectorAll('.vf-in').length, SCHEMA.length]);
  fld('isp.daynight').value = 'night'; await W.el('save_vf').onclick();
  check('VF page: only what changed is sent', W.posts('/api/vf/config').length === 1 && W.posts('/api/vf/config')[0].body === 'isp.daynight=night', W.posts('/api/vf/config'));
  await W.el('save_vf').onclick(); check('...nothing when nothing changed', W.posts('/api/vf/config').length === 1 && /Nothing changed/.test(W.el('msg_vf').textContent));
  // Hardening regressions: clearing string VF setting to "", WASD modifier-key ignore, 401 stop, keyboard PTT
  W = await world({ replies: { '/api/vf/schema': { ok: true, available: true, status: { mode: 'vf' }, values: { 'osd.label': 'FRONT' }, schema: SCHEMA } } });
  await W.goto('vf'); await W.flush();
  const osdInput = W.el('vf_groups').querySelectorAll('.vf-in').find(e => e.dataset.k === 'osd.label');
  if (osdInput) {
    osdInput.value = ''; await W.el('save_vf').onclick();
    check('VF string setting can be cleared to empty string', W.posts('/api/vf/config').length === 1 && W.posts('/api/vf/config')[0].body === 'osd.label=', W.posts('/api/vf/config'));
  }
  W = await world(); W.el('ptz_keys').checked = true;
  for (const f of W.doc.keydown || []) f({ key: 'w', ctrlKey: true, preventDefault() {} });
  for (const f of W.doc.keydown || []) f({ key: 's', metaKey: true, preventDefault() {} });
  for (const f of W.doc.keydown || []) f({ key: 'a', altKey: true, preventDefault() {} });
  for (const f of W.doc.keydown || []) f({ key: 'd', isComposing: true, preventDefault() {} });
  check('WASD PTZ ignores Ctrl/Cmd/Alt shortcuts and IME composition', W.posts('/api/ptz').length === 0, W.posts('/api/ptz'));
  for (const f of W.doc.keydown || []) f({ key: 'w', preventDefault() {} });
  check('...and still moves on plain W when enabled', W.posts('/api/ptz').length === 1 && /move=up/.test(W.posts('/api/ptz')[0].body), W.posts('/api/ptz'));
  W = await world({ replies: { '/api/status': { __status: 401 }, '/api/debug': { __status: 401 }, '/api/gateway/info': { __status: 401 } } });
  const c0 = W.gets('/api/status'); await W.advance(10000);
  check('401 stops infinite gateway polling after restart', W.gets('/api/status') === c0 && /Session expired/.test(W.el('online_t').textContent), [W.gets('/api/status') - c0, W.el('online_t').textContent]);
  W = await world(); W.el('btn_ptt').fire('keydown', { key: ' ', repeat: false }); await W.flush(); W.mics[0].grant(); await W.flush(); W.talks()[0].msg({ type: 'ready' }); await W.flush();
  check('keyboard PTT: Space keydown starts talk', W.eval('talkActive') === true);
  W.el('btn_ptt').fire('keyup', { key: ' ' }); await W.flush();
  check('keyboard PTT: Space keyup stops talk', W.eval('talkActive') === false && W.talks()[0].closed);
  W = await world(); await W.el('save_cam').onclick();
  check('Camera Save: no internet, no calibration mode, no network keys', [...new URLSearchParams(W.posts('/api/config')[0].body).keys()].sort().join() === 'led,name,pan_invert,tilt_invert,tz', W.posts('/api/config')[0].body);
  W.el('ptz_calibrate').value = 'off'; await W.el('save_cam').onclick(); check('...the calibration mode when it was changed', new URLSearchParams(W.posts('/api/config')[1].body).get('ptz_calibrate') === 'off');
  check('every POST of the page carries the header that the camera asks for', /'X-CCTV-Request': '1'/.test(src) && (src.match(/method: 'POST'/g) || []).length === 1);
  W.el('set_home').onclick(); await W.flush(); check('Set Home asks first', W.posts('/api/ptz').length === 0 && W.el('sheet').hidden === false);
  const X = '<img src=x onerror=alert(1)>';
  W = await world({ replies: { '/api/debug': { time_utc: 'x', load: X, firmware: X, mac: X, ip: X, net_mode: X, wifi_rssi_dbm: X, wifi_level_dbm: X, wifi_quality: X, watchdog: X, ssh: X, stepper_pan: X, stepper_tilt: X, subscriptions: X, uptime_s: X, mem_avail_kb: X,
      dns_servers: X, kernel_out_noroutes: X, external_tcp: [X], ptz_cal: { state: X, mode: X, msg: X }, callhome: { hosts: [X], destinations: [X], blocked_connects: X, blocked_dns: X },
      router_ping: { gateway: X, last_ms: X, sent: X, lost: X, fails_in_row: X } },
    '/api/status': { name: X, rtsp: X, events: { [X]: 1 } }, '/api/ptz/presets': { presets: [{ token: '1', pan: X, tilt: X }] },
    '/api/gateway/info': { ok: true, camera_host: X, http_port: X, rtsp_port: X, username: X, has_credentials: true, talk_refused: X, streams: { sd: { connected: true, width: X, height: X, fps: X, kbps: X, viewers: X, last_error: X } }, talkback: { active: true, packets_sent: X } },
    '/api/vf/schema': { available: true, values: { 'isp.daynight': X }, schema: [{ key: X, type: X, min: X, max: X, default: X, help: X, choices: [X] }, { key: 'e', type: 'enum', choices: [X], default: X, help: X }, { key: 'i', type: 'int', min: X, max: X, default: X, help: X }] } } });
  await W.goto('vf'); await W.advance(4000);
  const all = Object.entries(W.els).map(([id, e]) => id + ':' + e.innerHTML).join('\n');
  check('whatever the camera sends is escaped (' + all.split('&lt;img').length + ' places)', !all.includes('<img') && all.split('&lt;img').length > 40, (/.{60}<img.{40}/.exec(all) || [''])[0]);
  check('no fall / presence buttons, no internet switch, no backup, Wi-Fi, password or SSH form', !/data-ext|id="internet"|api\/event|api\/export|api\/import|api\/wifi|api\/ssh|admin_pass|gateway\/target/.test(src + html));
  const ids = new Set([...html.matchAll(/\bid="([^"]+)"/g)].map(m => m[1]));
  const used = [...new Set([...src.matchAll(/\$\(\s*'([A-Za-z0-9_-]+)'\s*\)/g)].map(m => m[1]))].filter(x => !ids.has(x) && x !== 'save_vf');
  check('every element the script uses exists', used.length === 0, used);
  check('the page has no inline script (the CSP forbids it)', !/<script>|\son[a-z]+=/.test(html));
  done();
})().catch(e => { console.log('FAIL exception ' + e.stack); process.exit(1); });
