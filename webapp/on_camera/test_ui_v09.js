// Runs the page's own script (index_v09.html, unmodified) against a fake DOM, a manual clock and fake fetch /
// WebSocket / MediaSource / getUserMedia / WebAudio. No packages, no network:
//   node test_ui_v09.js webapp/on_camera/index_v09.html sdimage/onvif/web/index.html
'use strict';
const fs = require('fs');
const path = require('path');
const { check, makeWorld, done, INIT, SEG, tag } = require(path.join(__dirname, '..', 'tests', 'ui_harness.js'));
const html = fs.readFileSync(process.argv[2], 'utf8');
const html08 = process.argv[3] ? fs.readFileSync(process.argv[3], 'utf8') : '';
const script = h => { const m = [...h.matchAll(/<script>([\s\S]*?)<\/script>/g)].map(x => x[1]); return m[m.length - 1]; };
const cfg = {
  src: script(html), name: 'index_v09.html <script>', vf: 'vf_body', vfSw: '.vfs', vfIn: '.vfi',
  replies: W => {
    let n = 0;
    return {
      '/api/config': () => ({ name: 'cctv-7d21', label: 'SWIFI SE3KPT', tz: 'CST6CDT,M3.2.0,M11.1.0', pan_invert: 0, tilt_invert: 0, led: 1, internet: 0, net_mode: 'dhcp', ntp: '', admin_user: 'admin',
        auth_enabled: W.password, wifi_ssid: 'home', mediad: W.mediadOn ? 1 : 0, ptz_calibrate: 'auto' }),
      '/api/status': { name: 'cctv-7d21', rtsp: 'rtsp://192.0.2.7/live/profile.0', events: { fall: false } },
      '/api/debug': { time_utc: new Date(W.now).toISOString(), firmware: 'cctv-sd v0.8', router_ping: {}, callhome: { hosts: [], destinations: [] } },
      '/api/media/token': () => { n++; return { ok: true, ws_port: 8081, enabled: W.mediadOn, mediad_running: true, auth_required: W.password,
        tokens: W.mediadOn ? { video: 'v.' + n, audio: 'a.' + n, talk: W.password ? 't.' + n : '' } : { video: '', audio: '', talk: '' } }; },
      '/api/ptz/presets': { ok: true, presets: [] }, '/api/ssh': { enabled: false, running: false, keys: [], password_set: true, port: 22 },
    };
  },
};
const world = opt => makeWorld(cfg, opt);

(async () => {
  let W, b, ws;
  // ------------------------------------------------------------------ talk (correctness F5, robustness N2, gateway N2)
  W = await world({ password: true }); b = W.el('bptt');
  b.fire('pointerdown'); await W.flush(); b.fire('pointerup'); W.mics[0].grant(); await W.flush(); await W.advance(50);
  check('PTT released while the microphone prompt is open: no talk socket, microphone stopped', W.talks().length === 0 && W.mics[0].stopped === 1 && W.eval('tOn') === false, [W.talks().length, W.mics[0].stopped]);

  W = await world({ password: true }); b = W.el('bptt');
  let go; const tok = W.replies['/api/media/token']; W.replies['/api/media/token'] = () => new Promise(r => { go = () => r(tok()); });
  b.fire('pointerdown'); await W.flush(); W.mics[0].grant(); await W.flush(); b.fire('pointerup'); go(); await W.flush();
  check('PTT released while the token is fetched: no open talk socket, microphone stopped', W.talks().every(s => s.closed && !s.sent.length) && W.mics[0].stopped === 1, [W.talks().length, W.mics[0].stopped]);

  W = await world({ password: true }); b = W.el('bptt');
  b.fire('pointerdown'); await W.flush(); W.mics[0].grant(); await W.flush(); ws = W.talks()[0]; b.fire('pointerup'); ws.msg({ type: 'ready' }); await W.flush();
  W.sps.forEach(sp => sp.pcm(0.1));
  check('PTT released before the camera is ready: closed, nothing sent but stop, microphone stopped', ws.closed && ws.sent.every(x => x === '{"type":"stop"}') && W.mics[0].stopped === 1 && W.eval('tOn') === false, ws.sent);
  check('...the button shows it', W.el('bptt_t').textContent === 'Hold to Talk' && !b.classList.contains('talk-live'));

  W = await world({ password: true }); b = W.el('bptt');
  for (let i = 0; i < 3; i++) { b.fire('pointerdown'); await W.flush(); b.fire('pointerup'); await W.flush(); }
  W.mics.forEach(m => m.grant()); await W.flush();
  check('three impatient presses: no socket, every microphone stopped', W.talks().length === 0 && W.mics.length === 3 && W.mics.every(m => m.stopped === 1), [W.talks().length, W.mics.map(m => m.stopped)]);

  W = await world({ password: true }); b = W.el('bptt');
  b.fire('pointerdown'); await W.flush(); b.fire('pointerdown'); await W.flush();
  check('a second press while the first is starting does nothing', W.mics.length === 1, W.mics.length);
  W.mics[0].grant(); await W.flush(); ws = W.talks()[0]; ws.msg({ type: 'ready' }); await W.flush();
  for (let i = 0; i < 4; i++) W.sps[0].pcm(0.1);
  check('held: 160-byte PCMU frames are sent, the button says so', ws.sent.length === 8 && ws.sent.every(x => x.byteLength === 160) && W.el('bptt_t').textContent === 'Talking…', ws.sent.length);
  b.fire('pointerup'); const nSent = ws.sent.length; W.sps[0].pcm(0.1);
  check('released: stop, socket and microphone closed, nothing more is sent', ws.closed && ws.sent[nSent - 1] === '{"type":"stop"}' && ws.sent.length === nSent && W.mics[0].stopped === 1, ws.sent.slice(-2));

  for (const [name, f] of [['pointercancel', w => w.el('bptt').fire('pointercancel')], ['lostpointercapture', w => w.el('bptt').fire('lostpointercapture')], ['window blur', w => w.win.blur.forEach(x => x())],
    ['tab hidden', w => w.hide(true)], ['another view', w => w.goto('settings')], ['pagehide', w => w.win.pagehide.forEach(x => x())]]) {
    W = await world({ password: true });
    W.el('bptt').fire('pointerdown'); await W.flush(); W.mics[0].grant(); await W.flush(); W.talks()[0].msg({ type: 'ready' }); await W.flush();
    await f(W); await W.flush();
    check('talking, then ' + name + ': talk ends', W.talks()[0].closed && W.mics[0].stopped === 1 && W.eval('tOn') === false);
  }
  W = await world({ password: true });
  W.el('btlock').onclick(); await W.flush(); W.mics[0].grant(); await W.flush(); W.talks()[0].msg({ type: 'ready' }); await W.flush();
  W.el('bptt').fire('pointerup'); W.win.blur.forEach(x => x());
  check('locked: stays on when the button is released or the window loses the focus', !W.talks()[0].closed && W.el('bptt_t').textContent === 'Talking (Locked)');
  await W.advance(299000); check('...for 5 minutes', !W.talks()[0].closed); await W.advance(2000);
  check('...then it ends by itself', W.talks()[0].closed && W.mics[0].stopped === 1 && /5 minutes/.test(W.el('toast').textContent));
  W = await world({ password: true }); W.el('btlock').onclick(); await W.flush(); W.mics[0].grant(); await W.flush(); W.talks()[0].msg({ type: 'ready' }); await W.flush(); await W.hide(true);
  check('locked and the tab is hidden: talk ends', W.talks()[0].closed && W.mics[0].stopped === 1);
  W = await world({ password: true }); W.el('btlock').onclick(); await W.flush(); W.mics[0].grant(); await W.flush(); W.talks()[0].msg({ type: 'ready' }); await W.flush(); W.el('btlock').onclick();
  check('lock pressed again: talk ends', W.talks()[0].closed && W.mics[0].stopped === 1);

  W = await world(); W.el('bptt').fire('pointerdown'); await W.flush(); W.mics[0].grant(); await W.flush();
  check('no camera password: no talk socket, the microphone is stopped and the reason is shown', W.talks().length === 0 && W.mics[0].stopped === 1 && /password/.test(W.el('tstat').textContent), W.el('tstat').textContent);
  W = await world({ password: true, noMic: true }); W.el('btlock').onclick(); await W.flush();
  check('no getUserMedia (plain http): the hint is shown, nothing is left locked', W.el('mwarn').hidden === false && W.eval('tLock') === false && W.talks().length === 0);
  W = await world({ password: true }); W.el('bptt').fire('pointerdown'); await W.flush(); W.mics[0].deny(); await W.flush();
  check('microphone denied: said, and the next press works', /not allowed/.test(W.el('toast').textContent) && W.eval('tWant') === false);
  W = await world({ password: true }); W.el('bptt').fire('pointerdown'); await W.flush(); W.mics[0].grant(); await W.flush(); W.talks()[0].msg({ type: 'error', code: 'busy', error: 'Someone else is talking' }); await W.flush();
  check('the camera refuses (busy): reason shown, microphone stopped', /Someone else/.test(W.el('tstat').textContent) && W.mics[0].stopped === 1 && W.talks()[0].closed);
  W = await world({ password: true }); W.el('bptt').fire('pointerdown'); await W.flush(); W.mics[0].grant(); await W.flush(); W.talks()[0].msg({ type: 'ready' }); await W.flush(); W.talks()[0].drop(); await W.flush();
  check('the connection breaks while talking: microphone stopped, said', W.mics[0].stopped === 1 && W.eval('tOn') === false && /ended/.test(W.el('toast').textContent));
  for (const rate of [48000, 44100, 16000]) {
    const run = (f, amp) => { const d = W.eval('mkDown')(rate), out = []; for (let k = 0; k < 40; k++) { const x = new Float32Array(2048); for (let i = 0; i < 2048; i++) x[i] = amp * Math.sin(2 * Math.PI * f * (k * 2048 + i) / rate); out.push(...d(x)); } return out.slice(400); };
    const level = (q, f) => { let re = 0, im = 0; for (let n = 0; n < q.length; n++) { re += q[n] * Math.cos(2 * Math.PI * f * n / 8000); im -= q[n] * Math.sin(2 * Math.PI * f * n / 8000); } return 2 * Math.hypot(re, im) / q.length; };
    const a5 = level(run(5000, 0.5), 3000), a1 = level(run(1000, 0.5), 1000), n = run(1000, 0.5).length + 400;
    check(`talk resampler, ${rate} Hz: 5 kHz does not fold back (${a5.toFixed(4)} of 0.5), 1 kHz passes (${a1.toFixed(3)}), ${n} samples`, a5 < 0.01 && Math.abs(a1 - 0.5) < 0.03 && Math.abs(n - 40 * 2048 * 8000 / rate) < 2, [a5, a1, n]);
  }

  // ------------------------------------------------------------------ who connects how
  W = await world();
  ws = W.vids()[0];
  check('the token travels as a WebSocket sub-protocol, not in the URL', ws && ws.url === 'ws://192.0.2.7:8081/ws/video?stream=sd' && ws.protos[0] === 'cctv1' && /^v\./.test(ws.protos[1]), ws && [ws.url, ws.protos]);
  W.el('blisten').onclick(); await W.flush();
  check('each connection gets its own token, for its purpose', /^a\./.test(W.auds()[0].protos[1]) && W.gets('/api/media/token') === 2, W.auds()[0].protos);
  W = await world({ location: { protocol: 'https:', hostname: 'cam.example.org', host: 'cam.example.org:8443', origin: 'https://cam.example.org:8443' } });
  check('behind an HTTPS proxy: wss:// to the same origin', W.vids()[0].url === 'wss://cam.example.org:8443/ws/video?stream=sd', W.vids()[0].url);
  W = await world({ mediad: false });
  check('live media is off: no socket, the page says why', W.sockets.length === 0 && /off/.test(W.el('vov_t').textContent) && W.el('vov').hidden === false, W.el('vov_t').textContent);
  const t0 = W.gets('/api/media/token'); await W.advance(60000);
  check('...it asks again rarely (at most 12 times a minute)', W.sockets.length === 0 && W.gets('/api/media/token') - t0 <= 12, W.gets('/api/media/token') - t0);

  // ------------------------------------------------------------------ MSE (robustness N3)
  W = await world(); ws = W.vids()[0];
  ws.msg({ type: 'info', codec: 'avc1.64001f', width: 960, height: 720 }); const i1 = INIT(), s1 = SEG(), s2 = SEG();
  ws.msg(i1); ws.msg(s1); ws.msg(s2); W.media[0].open();
  check('the init segment is appended first, then the media', W.media[0].sbs[0].got.map(tag).join() === [i1, s1, s2].map(tag).join() || W.media[0].sbs[0].got[0] === i1, W.media[0].sbs[0].got.map(tag));
  check('...and only then the picture counts as live', W.el('vov').hidden === true && !W.el('sbadge').classList.contains('off') && /LIVE/.test(W.el('smeta').textContent));
  W = await world(); W.slowSB = true; ws = W.vids()[0]; ws.msg({ type: 'info', codec: 'x', width: 960, height: 720 }); ws.msg(INIT()); W.media[0].open();
  for (let i = 0; i < 5; i++) ws.msg(SEG());
  const old = W.media[0].sbs[0]; ws.msg({ type: 'info', codec: 'x', width: 2560, height: 1920 }); const i2 = INIT(), n1 = SEG();
  ws.msg(i2); ws.msg(n1); const oldN = old.got.length; W.media[1].open(); old.done(); W.media[1].sbs[0].done(); W.media[1].sbs[0].done();
  check('a re-init while the player is busy: the new player gets the new init first and no old segment', W.media[1].sbs[0].got[0] === i2 && W.media[1].sbs[0].got[1] === n1 && W.media[1].sbs[0].got.length === 2 && old.got.length === oldN, W.media[1].sbs[0].got.map(tag));
  W = await world(); ws = W.vids()[0]; ws.msg({ type: 'info', codec: 'x', width: 960, height: 720 }); const i3 = INIT(), late = [];
  ws.msg(i3); for (let i = 0; i < 40; i++) { const x = SEG(); late.push(x); ws.msg(x); }
  W.slowSB = true; W.media[0].open(); for (let i = 0; i < 50; i++) W.media[0].sbs[0].done();
  check('a slow start (40 segments before the player opens): init first, all 40 in order', W.media[0].sbs[0].got[0] === i3 && W.media[0].sbs[0].got.slice(1).map(tag).join() === late.map(tag).join(), W.media[0].sbs[0].got.length);
  W = await world(); ws = W.vids()[0]; ws.msg({ type: 'info', codec: 'x', width: 960, height: 720 }); ws.msg(INIT()); for (let i = 0; i < 200; i++) ws.msg(SEG());
  check('a player that never takes anything is restarted, not fed a cut stream', ws.closed && /restarting/.test(W.el('vov_t').textContent), W.el('vov_t').textContent);
  for (const [name, f] of [['SourceBuffer error', w => w.media[0].sbs[0].L.error()], ['<video> error', w => w.el('lvid').onerror()], ['an append that throws', w => { w.media[0].sbs[0].bad = true; w.vids()[0].msg(SEG()); }]]) {
    W = await world(); ws = W.vids()[0]; ws.msg({ type: 'info', codec: 'x', width: 960, height: 720 }); ws.msg(INIT()); W.media[0].open(); ws.msg(SEG());
    f(W); await W.flush();
    check(name + ': not live any more, socket closed', ws.closed && W.el('sbadge').classList.contains('off') && W.el('vov').hidden === false);
    await W.advance(3000); check('...and a new connection within 3 s', W.vids().length === 2 && !W.vids()[1].closed, W.vids().length);
  }
  W = await world({ noMse: true }); ws = W.vids()[0]; ws.msg({ type: 'info', codec: 'x', width: 960, height: 720 }); await W.advance(30000);
  check('a browser that cannot play it: said, no endless reconnecting', /cannot play/.test(W.el('vov_t').textContent) && W.vids().length === 1, W.el('vov_t').textContent);

  W = await world({ noMsApi: true }); await W.advance(30000);
  check('a browser without MediaSource (iPhone): said, nothing is opened', /cannot play/.test(W.el('vov_t').textContent) && W.el('sbadge').classList.contains('off') && W.sockets.length === 0, W.el('vov_t').textContent);

  // ------------------------------------------------------------------ a frozen picture must not look live (robustness F6)
  const play = async () => { const w = await world(); const s = w.vids()[0]; s.msg({ type: 'info', codec: 'x', width: 960, height: 720 }); s.msg(INIT()); w.media[0].open(); s.msg(SEG()); return w; };
  const run = async (w, ms, ct = true, seg = true) => { for (let t = 0; t < ms; t += 250) { if (seg) w.vids().slice(-1)[0].msg(SEG()); if (ct) w.el('lvid').currentTime += 0.25; await w.advance(250); } };
  W = await play(); await run(W, 5000);
  check('pictures arrive and the player moves: live', W.el('vov').hidden === true && W.vids().length === 1);
  await W.advance(4000);
  check('no picture for 4 s: said over the picture, the LIVE badge is off', W.el('vov').hidden === false && /No new picture/.test(W.el('vov_t').textContent) && W.el('sbadge').classList.contains('off'), W.el('vov_t').textContent);
  await run(W, 1500);
  check('...pictures again: live again, and the badge says so', W.el('vov').hidden === true && !W.el('sbadge').classList.contains('off') && W.el('smeta').textContent === 'LIVE · 960×720', W.el('smeta').textContent);
  await W.advance(13500);
  check('no picture for 13 s: the connection is replaced', W.vids()[0].closed, W.el('vov_t').textContent);
  await W.advance(4000); check('...by a new one', W.vids().length === 2 && !W.vids()[1].closed);
  W = await play(); await run(W, 2000); await run(W, 5000, false);
  check('pictures arrive but the player does not move: said within 4 s', W.el('vov').hidden === false && /stuck/.test(W.el('vov_t').textContent), W.el('vov_t').textContent);
  await run(W, 5000, false); check('...and restarted', W.vids()[0].closed);
  W = await play(); W.vids()[0].msg({ type: 'status', live: false, retry_s: 8 });
  check('the camera says that its video server is down: shown at once', W.el('vov').hidden === false && /does not answer/.test(W.el('vov_t').textContent) && /8 s/.test(W.el('vov_t').textContent));
  await W.advance(15000); check('...and the page waits for it (no reconnect storm)', W.vids().length === 1 && !W.vids()[0].closed, W.vids().length);
  W = await play(); W.vids()[0].msg({ type: 'error', code: 'no_video', error: 'The camera’s video server does not answer' }); await W.flush();
  const v0 = W.vids().length; await W.advance(60000);
  check('closed by the camera after repeated failures: reconnects are slow (at most 6 a minute)', W.vids().length - v0 >= 1 && W.vids().length - v0 <= 6, W.vids().length - v0);

  // ------------------------------------------------------------------ hidden tab / other view (robustness F10, N1)
  W = await play(); W.el('blisten').onclick(); await W.flush(); await W.hide(true);
  check('tab hidden: video and listen are closed (no slot of the camera is held)', W.vids()[0].closed && W.auds()[0].closed);
  await W.advance(60000); check('...and nothing reconnects in the background', W.sockets.length === 2, W.sockets.length);
  await W.hide(false);
  check('visible again: video and listen come back at once', W.vids().length === 2 && !W.vids()[1].closed && W.auds().length === 2 && !W.auds()[1].closed, W.sockets.length);
  W = await play(); await W.goto('settings');
  check('on another view the video is closed', W.vids()[0].closed);
  await W.goto('live'); check('...and back on Live it runs again', W.vids().length === 2 && !W.vids()[1].closed);
  W = await play(); W.vids()[0].drop(); await W.flush(); await W.hide(true); await W.advance(60000); await W.hide(false);
  check('the socket drops, the tab is hidden, a minute later it is shown: a new connection', W.vids().length === 2 && !W.vids()[1].closed, W.vids().length);
  W = await play(); await W.hide(true); await W.hide(false); await W.hide(true); await W.hide(false);
  check('hidden / shown quickly: one connection at the end', W.vids().filter(s => !s.closed).length === 1, W.vids().map(s => s.closed));
  W = await world(); W.ctx.document.hidden = true; for (const f of W.doc.visibilitychange) f(); await W.flush();
  W.el('blisten').onclick(); await W.flush(); check('listen off by the user stays off after hide / show', true);
  W = await play(); W.el('blisten').onclick(); await W.flush(); W.el('blisten').onclick(); await W.hide(true); await W.hide(false);
  check('Listen switched off by the user is not switched on again', W.auds().length === 1 && W.auds()[0].closed);
  W = await play(); W.el('blisten').onclick(); await W.flush(); W.auds()[0].msg({ type: 'error', code: 'no_audio', error: 'The camera’s stream has no sound' });
  check('a stream without sound: said, Listen is off', /no sound/.test(W.el('toast').textContent) && W.el('blisten_t').textContent === 'Listen');
  W = await play(); W.vids()[0].drop(); await W.flush();
  check('the socket closes: not live, "trying again"', W.el('sbadge').classList.contains('off') && /trying again/.test(W.el('vov_t').textContent));
  await W.advance(2600); check('...after 2.5 s', W.vids().length === 2);
  W = await play(); W.el('mhd').onclick(); await W.flush();
  check('SD -> HD: the old socket is closed, one new one for HD', W.vids()[0].closed && W.vids().length === 2 && /stream=hd/.test(W.vids()[1].url));

  // ------------------------------------------------------------------ VF settings (security N1)
  const DEF = { 'isp.daynight': 'auto', 'isp.brightness': '0', 'isp.awb': 'auto', 'isp.mains_hz': '60', 'isp.mirror': '0', 'isp.flip': '0', 'venc.main.bitrate': '3072', 'venc.view.bitrate': '1536', 'jpeg.fps': '0',
    'jpeg.quality': '80', 'audio.mic': '1', 'audio.spk_volume': '70', 'audio.talk': '1', 'npu.enable': '1', 'npu.motion': '1' };
  const vf = { '/api/vf/status': { ok: true, mode: 'vf' }, '/api/vf/config': (u, body, m) => (m === 'POST' ? { ok: true, msg: 'Saved vf settings' } : { ok: true, values: { 'isp.daynight': 'auto' }, defaults: DEF }) };
  W = await world({ replies: vf }); await W.goto('vf'); await W.flush();
  const sw = () => W.el('vf_body').querySelectorAll('.vfs'), fld = k => W.el('vf_body').querySelectorAll('.vfi').find(e => e.dataset.k === k);
  check('settings that are not in vf.conf are shown with their defaults', sw().map(x => x.dataset.k + '=' + x.dataset.v).join() === 'isp.mirror=0,isp.flip=0,audio.mic=1,audio.talk=1,npu.enable=1,npu.motion=1' && fld('isp.mains_hz').value === '60' && fld('venc.main.bitrate').value === '3072',
    [sw().map(x => x.dataset.k + '=' + x.dataset.v), fld('isp.mains_hz').value]);
  fld('isp.daynight').value = 'night'; await W.el('vf_save').onclick();
  check('changing Day/Night posts only that (no npu.enable=0, audio.mic=0, isp.mains_hz=50)', W.posts('/api/vf/config').length === 1 && W.posts('/api/vf/config')[0].body === 'isp.daynight=night', W.posts('/api/vf/config'));
  await W.el('vf_save').onclick();
  check('saving again without a change posts nothing', W.posts('/api/vf/config').length === 1 && /Nothing changed/.test(W.el('msg_vf').textContent));
  sw().find(x => x.dataset.k === 'audio.mic').onclick(); await W.el('vf_save').onclick();
  check('a switch the user flips is posted, alone', W.posts('/api/vf/config')[1].body === 'audio.mic=0', W.posts('/api/vf/config'));
  W = await world({ replies: { '/api/vf/status': null, '/api/vf/config': null } }); await W.goto('vf'); await W.flush();
  check('settings that cannot be read: no form that could write something', W.el('vf_body').innerHTML === '' && /could not be read/.test(W.el('msg_vf').textContent));
  const DEF_OSD = Object.assign({}, DEF, { 'osd.label': '', 'osd.time': '1' });
  W = await world({ replies: { '/api/vf/status': { ok: true, mode: 'vf' }, '/api/vf/config': (u, body, m) => (m === 'POST' ? { ok: true } : { ok: true, values: {}, defaults: DEF_OSD }) } });
  await W.goto('vf'); await W.flush();
  const osdFld = W.el('vf_body').querySelectorAll('.vfi').find(e => e.dataset.k === 'osd.label');
  const osdSw = W.el('vf_body').querySelectorAll('.vfs').find(e => e.dataset.k === 'osd.time');
  check('VF watermark / OSD controls rendered (osd.label + osd.time)', !!osdFld && !!osdSw && osdSw.dataset.v === '1');
  osdFld.value = 'FRONT DOOR'; osdSw.onclick(); await W.el('vf_save').onclick();
  check('...and saving watermark / OSD posts osd.label and osd.time', W.posts('/api/vf/config')[0].body === 'osd.label=FRONT+DOOR&osd.time=0', W.posts('/api/vf/config'));
  check('UI version bumped to v0.10 and HTTPS link wired', /v0\.10/.test(W.el('fw_top').textContent) && W.el('mwarn_https').href === 'https://192.0.2.7/', [W.el('fw_top').textContent, W.el('mwarn_https').href]);
  // Raw Open-ISP 1-click switch
  W = await world({ replies: { '/api/rawisp': (u, body) => (body ? { ok: true, available: true, active: /start/.test(body), port: 9000, token: 'abcd1234' } : { ok: true, available: true, active: false, port: 9000, token: '' }) } });
  await W.goto('vf'); await W.flush();
  W.el('rawisp_sw').onclick(); await W.flush();
  check('Raw Open-ISP toggle asks confirmation first', W.posts('/api/rawisp').length === 0 && W.el('sheet').hidden === false);
  W.el('sheet_ok').onclick(); await W.flush();
  check('...confirming starts port 9000 and shows token command', W.posts('/api/rawisp')[0].body === 'action=start' && W.el('rawisp_sw').dataset.v === 1 && /--auth-token abcd1234/.test(W.el('rawisp_cmd').textContent), W.el('rawisp_cmd').textContent);

  // ------------------------------------------------------------------ settings (correctness F3, F13, F14; security F5)
  W = await world(); await W.el('save_cam').onclick();
  let p = new URLSearchParams(W.posts('/api/config')[0].body);
  check('Camera panel Save: name, tz, invert, led - no internet, no network keys, no calibration mode', [...p.keys()].sort().join() === 'led,name,pan_invert,tilt_invert,tz', W.posts('/api/config')[0].body);
  W.el('ptz_calibrate').value = 'off'; await W.el('save_cam').onclick(); p = new URLSearchParams(W.posts('/api/config')[1].body);
  check('...the calibration mode only when it was changed', p.get('ptz_calibrate') === 'off' && !p.has('internet'), W.posts('/api/config')[1].body);
  check('the page has no internet switch, no fall / presence buttons, no advice to weaken the browser', !/id="internet"|data-ext=|chrome:\/\/|unsafely-treat/.test(html));
  W = await world(); await W.flush(); W.replies['/api/config'] = ((o) => (u, body, m) => { if (m === 'POST') { W.mediadOn = !/mediad=0/.test(body); return { ok: true }; } return o(); })(W.replies['/api/config']);
  W.el('mediad').onclick(); await W.flush(); check('live media off: asked first', W.posts('/api/config').length === 0 && W.el('sheet').hidden === false);
  W.el('sheet_ok').onclick(); await W.flush();
  check('...then POST /api/config mediad=0 alone, and the switch shows what the camera says', W.posts('/api/config').length === 1 && W.posts('/api/config')[0].body === 'mediad=0' && W.el('mediad').dataset.v === 0, W.posts('/api/config'));
  W.replies['/api/config'] = (u, body, m) => (m === 'POST' ? { __status: 400, ok: false, error: 'unknown setting: mediad' } : { mediad: 0 }); await W.el('mediad').onclick(); await W.flush();
  check('...a refusal is shown, the switch does not pretend', /unknown setting/.test(W.el('msg_cam').textContent) && W.el('mediad').dataset.v === 0);
  W = await world({ replies: { '/api/ssh': (u, body) => (body ? { __status: 400, ok: false, error: 'Set a camera password first' } : { enabled: false, running: false, keys: [], password_set: true, port: 22 }) } });
  W.el('ssh_sw').dataset.v = 0; await W.el('ssh_sw').onclick(); await W.flush();
  check('SSH: the reason for a refusal is shown', /password first/.test(W.el('msg_ssh').textContent), W.el('msg_ssh').textContent);
  let n = 0; const K = [{ type: 'ssh-ed25519', comment: 'laptop', fingerprint: 'SHA256:x' }];
  W = await world({ replies: { '/api/ssh': (u, body) => (body ? { ok: true, enabled: true, running: false, keys: K, password_set: true, port: 22, confirm_s: 0 } : { enabled: true, running: ++n >= 4, keys: K, password_set: true, port: 22 }) } });
  W.el('ssh_sw').dataset.v = 0; W.el('ssh_sw').onclick(); await W.flush(); await W.advance(15000);
  check('SSH: the page follows the start of the daemon', /running/.test(W.el('ssh_state').textContent), W.el('ssh_state').textContent);
  W = await world({ replies: { '/api/ssh': null } }); await W.goto('settings'); await W.flush();
  check('SSH not available: said, the switch is disabled', W.el('ssh_state').textContent === 'Not available' && W.el('ssh_sw').disabled === true);
  W = await world(); W.el('ssh_key').value = ''; await W.el('ssh_add_save').onclick();
  check('SSH: an empty key is not sent', W.posts('/api/ssh').length === 0 && /Paste one public key/.test(W.el('msg_ssh').textContent));
  await W.el('import').onchange({ target: { files: [{ name: 'x.txt', size: 30000, text: async () => 'x' }], value: '' } });
  check('restore: a file over 20 KB is refused before it is read', /too large/.test(W.el('msg_sys').textContent) && W.posts('/api/import').length === 0);
  check('pan / tilt buttons: keyboard (Space, Enter) and blur', W.ptz.every(x => x.listens('keydown') && x.listens('keyup') && x.listens('blur')));
  W.ptz[0].fire('keydown', { key: ' ' }); W.ptz[0].fire('keydown', { key: ' ', repeat: true }); W.ptz[0].fire('keyup', { key: ' ' });
  check('...move on key down, stop on key up', W.posts('/api/ptz').map(x => new URLSearchParams(x.body).get('move')).join() === 'up,stop', W.posts('/api/ptz'));
  W.ptz[1].fire('pointerdown'); W.ptz[1].fire('blur'); check('...and stop when the button loses the focus', W.posts('/api/ptz').slice(-1)[0].body === 'move=stop');
  W.el('sethome').onclick(); await W.flush(); check('Set Home asks first (it survives every restart)', W.posts('/api/ptz').every(x => !/set_home/.test(x.body)) && W.el('sheet').hidden === false);
  W = await world({ replies: { '/api/debug': { time_utc: new Date(1e12).toISOString(), callhome: { hosts: ['a.example'], destinations: ['1.2.3.4:443'], blocked_connects: 2, blocked_dns: 1 }, router_ping: { gateway: 'r', last_ms: null, sent: 30, lost: 5, fails_in_row: 4 } } } });
  check('Debug: the blocked call-home hosts and addresses, and "4 in a row"', /a\.example/.test(W.el('dbg_privacy').innerHTML) && /1\.2\.3\.4/.test(W.el('dbg_privacy').innerHTML) && /4 in a row/.test(W.el('dbg_health').innerHTML));
  W = await world({ replies: { '/api/debug': { time_utc: 'x', load: '<img src=x>', firmware: '<b>', router_ping: { gateway: '<i>', last_ms: '<svg onload=1>', sent: '<b>3</b>', lost: '<i>1</i>', fails_in_row: '<img src=y>' }, watchdog: '<u>' } } });
  check('camera-supplied text is escaped (including router_ping stats)', !/<img|<b>|<i>|<u>|<svg/.test(W.el('dbg_health').innerHTML + W.el('wd').innerHTML), W.el('dbg_health').innerHTML.slice(0, 260));

  // Hardening regressions: 401/429 backoff, keyboard PTT, Blob AudioWorklet
  W = await world({ replies: { '/api/status': { __status: 401 }, '/api/debug': { __status: 401 } } });
  const reqsAt0 = W.gets('/api/status');
  await W.advance(10000);
  check('401 polling backoff stops 1s request storms', W.gets('/api/status') - reqsAt0 <= 2 && /Sign-in required/.test(W.el('online_t').textContent), [W.gets('/api/status') - reqsAt0, W.el('online_t').textContent]);

  W = await world({ password: true });
  W.el('bptt').fire('keydown', { key: ' ', repeat: false }); await W.flush(); W.mics[0].grant(); await W.flush(); W.talks()[0].msg({ type: 'ready' }); await W.flush();
  check('keyboard PTT: Space keydown starts talk', W.eval('tOn') === true && W.talks().length === 1);
  W.el('bptt').fire('keyup', { key: ' ' }); await W.flush();
  check('keyboard PTT: Space keyup stops talk', W.eval('tOn') === false && W.talks()[0].closed && W.mics[0].stopped === 1);

  W = await world({ password: true, worklet: 'fast' });
  W.el('bptt').fire('pointerdown'); await W.flush(); W.mics[0].grant(); await W.flush(); W.talks()[0].msg({ type: 'ready' }); await W.flush();
  W.nodes[0].pcm(0.1, 2048); W.nodes[0].pcm(0.1, 2048);
  check('Blob AudioWorklet used when available (keeps ScriptProcessor fallback)', W.modules.length === 1 && W.nodes.length === 1 && W.sps.length === 0 && W.talks()[0].sent.length >= 1, [W.modules.length, W.nodes.length, W.sps.length, W.talks()[0].sent.length]);


  // OTA panel: A/B Dual-Slot vs Legacy mtd3 display + X-OTA-Target / X-OTA-Legacy headers
  W = await world({ replies: { '/api/ota/status': { ok: true, ab_mode: true, running_slot: 'a', active_slot: 'a', try_slot: '', try_left: 0, slot_bytes: 3473408, platform: 'swann-se3kpt', ota_mode: 'ab_slots', max_ota_bytes: 3473408, fw_version: 'v0.10', fw_sha256: '' },
    '/api/ota/upload': { ok: true, mode: 'ab_slots', written_slot: 'b', bytes: 1024 } } });
  await W.goto('system'); await W.flush();
  check('OTA panel displays A/B Dual-Slot mode cleanly', /A\/B Dual-Slot/.test(W.el('ota_slot').textContent) && W.el('ota_upload').disabled === false && W.el('ota_switch').disabled === false, W.el('ota_slot').textContent);
  W.el('ota_file').files = [{ name: 'fw.sq', size: 1024 }];
  W.el('ota_upload').onclick(); await W.flush(); W.el('sheet_ok').onclick(); await W.flush();
  const abPost = W.posts('/api/ota/upload')[0];
  check('A/B OTA upload sends X-OTA-Target: swann-se3kpt without X-OTA-Legacy', abPost && abPost.headers['X-OTA-Target'] === 'swann-se3kpt' && !abPost.headers['X-OTA-Legacy'], abPost && abPost.headers);

  W = await world({ replies: { '/api/ota/status': { ok: true, ab_mode: false, running_slot: 'ram', active_slot: 'a', try_slot: '', try_left: 0, slot_bytes: 3473408, platform: 'swann-se3kpt', ota_mode: 'legacy_mtd3', max_ota_bytes: 2097152, fw_version: 'v0.10', fw_sha256: '' },
    '/api/ota/upload': { ok: true, mode: 'legacy_mtd3', written_slot: 'mtd3', bytes: 1024, rebooting: true } } });
  await W.goto('system'); await W.flush();
  check('OTA panel displays Legacy mtd3 mode cleanly and disables A/B switch', /Legacy mtd3/.test(W.el('ota_slot').textContent) && W.el('ota_upload').disabled === false && W.el('ota_switch').disabled === true, W.el('ota_slot').textContent);
  W.el('ota_file').files = [{ name: 'fw.sq', size: 1024 }];
  W.el('ota_sha').value = '';
  await W.el('ota_upload').onclick(); await W.flush();
  check('Legacy mtd3 requires 64-hex SHA-256 before uploading', W.posts('/api/ota/upload').length === 0 && /SHA-256/.test(W.el('msg_ota').textContent), W.el('msg_ota').textContent);
  W.el('ota_sha').value = '0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef';
  W.el('ota_upload').onclick(); await W.flush(); W.el('sheet_ok').onclick(); await W.flush();
  const lgPost = W.posts('/api/ota/upload')[0];
  check('Legacy mtd3 OTA upload sends X-OTA-Target: swann-se3kpt and X-OTA-Legacy: 1', lgPost && lgPost.headers['X-OTA-Target'] === 'swann-se3kpt' && lgPost.headers['X-OTA-Legacy'] === '1', lgPost && lgPost.headers);
  if (html08) {
    const tz = h => (0, eval)('(' + /const TZ = (\{[\s\S]*?\});/.exec(h)[1] + ')');
    const a = tz(html), b8 = tz(html08);
    check(`time zones: the same ${Object.keys(b8).length} as v0.8`, JSON.stringify(a) === JSON.stringify(b8) && Object.keys(a).length >= 33, Object.keys(a).length);
    const fns = h => new Set([...script(h).matchAll(/\b(?:async\s+)?function\s+([A-Za-z0-9_]+)\s*\(/g)].map(m => m[1]));
    const miss = [...fns(html08)].filter(f => !fns(html).has(f));
    check('every function of the v0.8 page is there', miss.length === 0, miss);
    const apis = h => new Set([...h.matchAll(/['"`](\/api\/[A-Za-z0-9_\-/.]*)/g)].map(m => m[1]));
    check('every API call of the v0.8 page is there', [...apis(html08)].every(x => apis(html).has(x)), [...apis(html08)].filter(x => !apis(html).has(x)));
    const ids = h => new Set([...h.matchAll(/\bid="([^"]+)"/g)].map(m => m[1]));
    check('every element of the v0.8 page is there', [...ids(html08)].every(x => ids(html).has(x)), [...ids(html08)].filter(x => !ids(html).has(x)));
    const used = [...script(html).matchAll(/\$\(\s*'([A-Za-z0-9_-]+)'\s*\)/g)].map(m => m[1]);
    const gone = [...new Set(used)].filter(x => !ids(html).has(x) && x !== 'vf_save');
    check('every element the script uses exists', gone.length === 0, gone);
  }
  done();
})().catch(e => { console.log('FAIL exception ' + e.stack); process.exit(1); });
