/* cctv-sd v0.8+ Web Console: Live MSE fMP4 + Listen PCMU + 2-Way Talk + PTZ/ONVIF/VF + Settings */
'use strict';

const $ = i => document.getElementById(i);
const esc = s => String(s == null ? '' : s).replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
const dur = s => Math.floor(s / 86400) + 'd ' + Math.floor(s % 86400 / 3600) + 'h ' + Math.floor(s % 3600 / 60) + 'm';
const okv = (v, t, f) => v ? '<span class=ok>' + t + '</span>' : '<span class=bad>' + f + '</span>';

let authStopped = false, refBusy = 0, dbgBusy = 0, gwBusy = 0, lastEv = '';
async function get(u) {
  try {
    const opts = { cache: 'no-store' };
    if (typeof AbortSignal !== 'undefined' && AbortSignal.timeout) opts.signal = AbortSignal.timeout(5000);
    const r = await fetch(u, opts);
    if (r.status === 401) {
      if (!authStopped) {
        authStopped = true;
        setOnline(false, 'Session expired — reopen from terminal');
        toast('Gateway session expired — reopen printed URL');
        stopVideoStream(); stopListen(true); stopTalk();
      }
      return null;
    }
    if (r.ok) { authStopped = false; return await r.json(); }
    return null;
  } catch (e) { return null; }
}
async function post(u, data) {
  try {
    const r = await fetch(u, {
      method: 'POST',
      headers: { 'X-CCTV-Request': '1', 'Content-Type': 'application/x-www-form-urlencoded' },
      body: new URLSearchParams(data || {})
    });
    const j = await r.json().catch(() => ({}));
    if (!r.ok && !j.error) j.error = 'HTTP ' + r.status;
    return j;
  } catch (e) { return { error: 'gateway not reachable' }; }
}
function say(id, j, okText) {
  const m = $(id);
  if (!m) return;
  m.className = 'msg ' + (j && j.ok ? 'ok' : 'err');
  m.textContent = j && j.ok ? (j.msg || okText || 'Saved') : ((j && j.error) || 'failed');
}
let toastT = 0;
function toast(t) {
  const e = $('toast');
  e.textContent = t; e.classList.add('on');
  clearTimeout(toastT);
  toastT = setTimeout(() => { e.classList.remove('on'); }, 1900);
}
function ask(text, okLabel, red) {
  return new Promise(done => {
    const prev = document.activeElement, app = document.querySelector('.app');
    $('sheet_text').textContent = text;
    $('sheet_ok').textContent = okLabel || 'OK';
    $('sheet_ok').className = red === false ? '' : 'red';
    if (app) app.inert = true;
    $('sheet').hidden = false;
    $('sheet_cancel').focus();
    const end = v => {
      $('sheet').hidden = true;
      if (app) app.inert = false;
      $('sheet_ok').onclick = $('sheet_cancel').onclick = $('sheet').onclick = null;
      document.removeEventListener('keydown', key);
      if (prev && prev.focus) prev.focus();
      done(v);
    };
    const key = e => {
      if (e.key === 'Escape') { e.preventDefault(); end(false); }
      else if (e.key === 'Tab') { e.preventDefault(); (document.activeElement === $('sheet_ok') ? $('sheet_cancel') : $('sheet_ok')).focus(); }
    };
    document.addEventListener('keydown', key);
    $('sheet_ok').onclick = () => end(true);
    $('sheet_cancel').onclick = () => end(false);
    $('sheet').onclick = e => { if (e.target === $('sheet')) end(false); };
  });
}
function copyText(t) {
  if (navigator.clipboard && typeof navigator.clipboard.writeText === 'function' && window.isSecureContext) {
    navigator.clipboard.writeText(t).then(() => toast('Copied'), () => fallbackCopy(t));
  } else fallbackCopy(t);
}
function fallbackCopy(t) {
  const prev = document.activeElement;
  const a = document.createElement('textarea');
  a.value = t; a.setAttribute('readonly', ''); a.style.position = 'fixed'; a.style.opacity = '0';
  document.body.appendChild(a); a.select();
  let ok = false; try { ok = document.execCommand('copy'); } catch (e) { ok = false; }
  a.remove();
  if (prev && prev.focus) prev.focus();
  toast(ok ? 'Copied' : 'Copy failed');
}
function setSwitch(id, on) {
  const b = $(id);
  if (!b) return;
  b.classList.toggle('on', !!on);
  b.setAttribute('aria-checked', on ? 'true' : 'false');
  b.dataset.v = on ? 1 : 0;
}
function bars(dbm) {
  const n = dbm >= -60 ? 4 : dbm >= -70 ? 3 : dbm >= -80 ? 2 : 1, o = k => n >= k ? 1 : .25;
  return '<svg class="bars" viewBox="0 0 20 14"><rect x="0" y="10" width="3.5" height="4" rx="1" fill="currentColor"/>' +
    '<rect x="5.5" y="7" width="3.5" height="7" rx="1" fill="currentColor" opacity="' + o(2) + '"/>' +
    '<rect x="11" y="3.5" width="3.5" height="10.5" rx="1" fill="currentColor" opacity="' + o(3) + '"/>' +
    '<rect x="16.5" y="0" width="3.5" height="14" rx="1" fill="currentColor" opacity="' + o(4) + '"/></svg>';
}
function wsUrl(path) {
  return (location.protocol === 'https:' ? 'wss://' : 'ws://') + location.host + path;
}

// ==================================================================== G.711 u-law table
const ULAW_F32 = new Float32Array(256);
for (let i = 0; i < 256; i++) {
  let u = (~i) & 0xff;
  let sign = u & 0x80;
  let exp = (u >> 4) & 0x07;
  let mant = u & 0x0f;
  let s = (((mant << 3) + 0x84) << exp) - 0x84;
  ULAW_F32[i] = (sign ? -s : s) / 32768.0;
}
function encodeUlawSample(s) {
  let pcm = Math.max(-32635, Math.min(32635, Math.round(s * 32768)));
  let sign = 0;
  if (pcm < 0) { sign = 0x80; pcm = -pcm; }
  pcm += 0x84;
  let exp = 7, mask = 0x4000;
  while (exp > 0 && (pcm & mask) === 0) { exp--; mask >>= 1; }
  let mant = (pcm >> (exp + 3)) & 0x0f;
  return (~(sign | (exp << 4) | mant)) & 0xff;
}

// ==================================================================== Live Video (MSE fMP4, or stills)
// vidGen: every start / stop / reconnect makes what an earlier one still awaits void.
let streamMode = 'sd'; // 'sd' | 'hd' | 'still'
let videoWs = null, mediaSource = null, sourceBuffer = null, msQueue = [], msUrl = '';
let vidGen = 0, vidTimer = 0, vidTries = 0, videoInfo = null;
let lastPicture = 0, playPos = -1, playPosAt = 0, playerStuck = false, stillUrl = '';
const wantVideo = () => !document.hidden && currentView === 'live';

function vidNote(msg) {
  $('stream_badge').classList.add('offline');
  $('stream_meta').textContent = msg;
  $('video_overlay').hidden = false;
  $('video_overlay_t').textContent = msg;
}
function vidLive() {
  if ($('stream_badge').classList.contains('offline')) {
    $('stream_badge').classList.remove('offline');
    $('stream_meta').textContent = 'LIVE · ' + (streamMode === 'still' || !videoInfo ? 'stills' : videoInfo.width + '×' + videoInfo.height);
  }
  $('video_overlay').hidden = true;
}
function resetPlayer() {
  msQueue = []; sourceBuffer = null; playPos = -1; playerStuck = false;
  const old = mediaSource; mediaSource = null;
  if (old) { try { if (old.readyState === 'open') old.endOfStream(); } catch (e) {} }
  if (msUrl) { URL.revokeObjectURL(msUrl); msUrl = ''; }
}
function stopVideoStream() {
  vidGen++;
  clearTimeout(vidTimer); vidTimer = 0;
  if (videoWs) { const w = videoWs; videoWs = null; w.onclose = null; try { w.close(); } catch (e) {} }
  resetPlayer();
}

function pumpSourceBuffer() {
  if (!sourceBuffer || sourceBuffer.updating || !msQueue.length) return;
  if (!mediaSource || mediaSource.readyState !== 'open') return;
  const v = $('live_video');
  try {
    if (v.buffered && v.buffered.length) {
      const start = v.buffered.start(0), end = v.buffered.end(v.buffered.length - 1);
      if (end - start > 12) { sourceBuffer.remove(start, end - 4); return; }   // never hit QuotaExceededError
      if (!v.paused && end - v.currentTime > 0.65) v.currentTime = Math.max(0, end - 0.12);  // stay at the live edge
    }
    sourceBuffer.appendBuffer(msQueue.shift());
  } catch (e) { scheduleVideoReconnect('Player reset…'); }
}

// after a failure: again in 2 s, later up to every 15 s, while it is wanted
function scheduleVideoReconnect(reason) {
  stopVideoStream();
  vidNote(reason);
  vidTimer = setTimeout(() => { vidTimer = 0; if (wantVideo()) startVideoStream(); }, Math.min(15000, 2000 * Math.pow(1.5, vidTries++)));
}

// a new stream, or new parameters: a new player, nothing old in it
function onStreamInfo(msg) {
  videoInfo = msg;
  resetPlayer();
  const mime = 'video/mp4; codecs="' + (msg.codec || 'avc1.64001f') + '"';
  if (!MediaSource.isTypeSupported(mime)) {
    toast('This browser cannot play the stream — showing stills');
    streamMode = 'still';
    startVideoStream();
    return;
  }
  const me = mediaSource = new MediaSource();
  msUrl = URL.createObjectURL(me);
  $('live_video').src = msUrl;
  me.addEventListener('sourceopen', () => {
    if (mediaSource !== me || me.readyState !== 'open') return;
    const mine = sourceBuffer = me.addSourceBuffer(mime);
    mine.mode = 'segments';
    mine.addEventListener('updateend', () => { if (sourceBuffer === mine) pumpSourceBuffer(); });
    mine.addEventListener('error', () => { if (sourceBuffer === mine) scheduleVideoReconnect('Player error — restarting…'); });
    pumpSourceBuffer();
  }, { once: true });
  $('live_video').play().catch(() => {});
}

// Stills, one per second: every picture is asked for, so a frozen one cannot look live
async function stillLoop(gen) {
  while (gen === vidGen && wantVideo()) {
    let blob = null, why = 'No picture from the gateway';
    try {
      const r = await fetch('/api/snapshot.jpg?stream=sd', { cache: 'no-store' });
      if (r.ok) blob = await r.blob();
      else why = (await r.json().catch(() => ({}))).error || why;
    } catch (e) {}
    if (gen !== vidGen) return;
    if (blob) {
      const u = URL.createObjectURL(blob);
      $('live_mjpeg').src = u;
      if (stillUrl) URL.revokeObjectURL(stillUrl);
      stillUrl = u;
      vidLive();
    } else vidNote(why);
    await new Promise(ok => setTimeout(ok, 1000));
  }
}

function startVideoStream() {
  stopVideoStream();
  for (const m of ['sd', 'hd', 'still']) $('mode_' + m).setAttribute('aria-pressed', streamMode === m ? 'true' : 'false');
  const still = streamMode === 'still' || typeof MediaSource === 'undefined';
  $('live_video').hidden = still;
  $('live_mjpeg').hidden = !still;
  vidNote('Connecting to ' + (still ? 'stills' : streamMode === 'hd' ? 'HD' : '960×720') + '…');
  if (still) { stillLoop(vidGen); return; }
  const ws = new WebSocket(wsUrl('/ws/video?stream=' + streamMode));
  ws.binaryType = 'arraybuffer';
  videoWs = ws;
  lastPicture = Date.now();
  ws.onmessage = ev => {
    if (ws !== videoWs) return;
    if (typeof ev.data === 'string') {
      let msg; try { msg = JSON.parse(ev.data); } catch (e) { return; }
      if (msg.type === 'info') onStreamInfo(msg);
      else if (msg.type === 'status' && !msg.live) vidNote(msg.error ? 'Camera: ' + msg.error : 'Waiting for the camera…');
      return;
    }
    if (ev.data.byteLength < 8) return;
    const b = new Uint8Array(ev.data, 4, 4);
    if (b[0] === 102 && b[1] === 116) msQueue = [ev.data];   // 'ftyp': the init segment is always first
    else {
      if (!mediaSource) return;
      if (msQueue.length > 160) { scheduleVideoReconnect('Player too slow — restarting…'); return; }
      msQueue.push(ev.data);
      lastPicture = Date.now(); vidTries = 0;
      if (!playerStuck) vidLive();
    }
    pumpSourceBuffer();
  };
  ws.onclose = () => { if (ws === videoWs) scheduleVideoReconnect('Live view interrupted — trying again…'); };
}
$('live_video').onerror = () => { if (mediaSource) scheduleVideoReconnect('Player error — restarting…'); };

// A frozen picture must never look live: no new picture for 3 s is said over the picture, 12 s restart it, and so
// does a player that does not move although pictures arrive.
function watchVideo() {
  if (!wantVideo() || !videoWs) return;
  const v = $('live_video'), now = Date.now(), gap = Math.round((now - lastPicture) / 1000);
  if (gap > 30) { scheduleVideoReconnect('No picture for ' + gap + ' s — reconnecting…'); return; }
  if (gap >= 3) { vidNote('No new picture for ' + gap + ' s'); return; }
  if (!mediaSource) return;
  if (v.currentTime !== playPos) { playPos = v.currentTime; playPosAt = now; playerStuck = false; return; }
  if (now - playPosAt > 3000) {
    playerStuck = true;
    vidNote(v.paused ? 'Paused — press Reconnect' : 'The player is stuck');
    if (v.paused) v.play().catch(() => {});
  }
  if (now - playPosAt > 8000) scheduleVideoReconnect('The player is stuck — restarting…');
}

// shown and wanted: run; hidden tab or another view: stop everything
function syncMedia() {
  if (!wantVideo()) {
    if (recorder && recorder.state === 'recording') { try { recorder.stop(); } catch (e) {} }
    stopVideoStream(); stopListen(true); stopTalk();
    return;
  }
  if (!videoWs && !vidTimer && !authStopped) { vidTries = 0; startVideoStream(); }
  if (listenWant && !listenOn && !authStopped) startListen();
}

$('mode_sd').onclick = () => { streamMode = 'sd'; vidTries = 0; startVideoStream(); if (listenOn) startListen(); };
$('mode_hd').onclick = () => { streamMode = 'hd'; vidTries = 0; startVideoStream(); if (listenOn) startListen(); };
$('mode_still').onclick = () => { streamMode = 'still'; vidTries = 0; startVideoStream(); };
$('btn_reconnect').onclick = () => { vidTries = 0; startVideoStream(); };
$('btn_full').onclick = () => {
  const el = $('video_stage');
  if (document.fullscreenElement) document.exitFullscreen().catch(() => {});
  else if (el.requestFullscreen) el.requestFullscreen().catch(() => {});
};

// Snapshot download
$('btn_snap').onclick = async () => {
  const s = streamMode === 'hd' ? 'hd' : 'sd';
  toast('Capturing snapshot…');
  try {
    const r = await fetch('/api/snapshot.jpg?stream=' + s + '&t=' + Date.now(), { cache: 'no-store' });
    if (!r.ok) { toast('Snapshot failed (HTTP ' + r.status + ')'); return; }
    const blob = await r.blob();
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = (st.name || 'cctv') + '-' + s + '-' + new Date().toISOString().replace(/[:.]/g, '-') + '.jpg';
    a.click();
    setTimeout(() => URL.revokeObjectURL(url), 5000);
    toast('Snapshot saved (' + Math.round(blob.size / 1024) + ' KB)');
  } catch (e) { toast('Snapshot failed'); }
};

// Local browser recording (MediaRecorder on live <video>)
let recorder = null, recChunks = [], recTimer = 0, recStartedAt = 0;
$('btn_rec').onclick = () => {
  if (recorder) {
    recorder.stop();
    return;
  }
  const v = $('live_video');
  if (!v.captureStream || streamMode === 'still') {
    toast('Switch to View or HD video mode to record');
    return;
  }
  try {
    const stream = v.captureStream();
    const mime = MediaRecorder.isTypeSupported('video/webm;codecs=vp8') ? 'video/webm;codecs=vp8' : 'video/webm';
    recorder = new MediaRecorder(stream, { mimeType: mime });
    recChunks = [];
    recorder.ondataavailable = e => { if (e.data && e.data.size) recChunks.push(e.data); };
    recorder.onstop = () => {
      clearInterval(recTimer);
      $('rec_badge').hidden = true;
      $('btn_rec_t').textContent = 'Record';
      $('btn_rec').classList.remove('danger');
      const blob = new Blob(recChunks, { type: mime });
      const url = URL.createObjectURL(blob);
      const a = document.createElement('a');
      a.href = url;
      a.download = (st.name || 'cctv') + '-clip-' + new Date().toISOString().replace(/[:.]/g, '-') + '.webm';
      a.click();
      setTimeout(() => URL.revokeObjectURL(url), 10000);
      recorder = null;
      toast('Clip saved (' + (blob.size / 1048576).toFixed(2) + ' MB)');
    };
    recorder.start(500);
    recStartedAt = Date.now();
    $('rec_badge').hidden = false;
    $('btn_rec_t').textContent = 'Stop';
    $('btn_rec').classList.add('danger');
    recTimer = setInterval(() => {
      const s = Math.floor((Date.now() - recStartedAt) / 1000);
      $('rec_time').textContent = 'REC ' + Math.floor(s / 60) + ':' + String(s % 60).padStart(2, '0');
    }, 500);
  } catch (e) {
    toast('Recording not supported in this browser');
    recorder = null;
  }
};

// ==================================================================== Listen Audio (PCMU 8k -> WebAudio)
let listenOn = false, listenWant = false, audioWs = null, audioCtx = null, listenGain = null, nextPlayTime = 0;

function stopListen(keepWant) {
  listenOn = false;
  if (!keepWant) listenWant = false;
  if (audioWs) { const w = audioWs; audioWs = null; w.onclose = null; try { w.close(); } catch (e) {} }
  $('btn_listen').setAttribute('aria-pressed', 'false');
  $('btn_listen').classList.remove('danger');
  $('btn_listen_t').textContent = 'Listen';
  $('vu_rx').style.width = '0%';
  $('dbfs_rx').textContent = '– dBFS';
}

function startListen() {
  const AC = window.AudioContext || window.webkitAudioContext;
  if (!AC) { toast('Web Audio not supported'); return; }
  if (!audioCtx) {
    audioCtx = new AC();
    listenGain = audioCtx.createGain();
    listenGain.connect(audioCtx.destination);
  }
  if (audioCtx.state === 'suspended') audioCtx.resume();
  stopListen(true);
  updateListenGain();

  listenOn = listenWant = true;
  nextPlayTime = 0;
  $('btn_listen').setAttribute('aria-pressed', 'true');
  $('btn_listen').classList.add('danger');
  $('btn_listen_t').textContent = 'Listening';

  const ws = new WebSocket(wsUrl('/ws/audio?stream=' + (streamMode === 'hd' ? 'hd' : 'sd')));
  ws.binaryType = 'arraybuffer';
  audioWs = ws;

  ws.onmessage = ev => {
    if (ws !== audioWs) return;
    if (typeof ev.data === 'string') {
      let msg; try { msg = JSON.parse(ev.data); } catch (e) { return; }
      if (msg.type === 'level') {
        const db = Number(msg.dbfs);
        $('dbfs_rx').textContent = (db <= -90 ? '–' : db.toFixed(0)) + ' dBFS';
        $('vu_rx').style.width = Math.max(0, Math.min(100, ((db + 60) / 60) * 100)) + '%';
      } else if (msg.type === 'error') { toast(msg.error); stopListen(); }
      return;
    }
    const bytes = new Uint8Array(ev.data);
    if (!bytes.length || !audioCtx) return;
    const buf = audioCtx.createBuffer(1, bytes.length, 8000);
    const ch = buf.getChannelData(0);
    for (let i = 0; i < bytes.length; i++) ch[i] = ULAW_F32[bytes[i]];
    const src = audioCtx.createBufferSource();
    src.buffer = buf;
    src.connect(listenGain);
    const now = audioCtx.currentTime;
    if (nextPlayTime < now + 0.02 || nextPlayTime > now + 0.35) nextPlayTime = now + 0.06;
    src.start(nextPlayTime);
    nextPlayTime += buf.duration;
  };
  ws.onclose = () => { if (ws === audioWs) { toast('Listening ended'); stopListen(); } };
}

function updateListenGain() {
  if (!listenGain) return;
  const mutedForTalk = talkActive && $('half_duplex').checked;
  listenGain.gain.value = mutedForTalk ? 0 : (Number($('vol_listen').value) / 100);
}
$('btn_listen').onclick = () => listenOn ? stopListen() : startListen();
$('vol_listen').oninput = updateListenGain;
$('half_duplex').onchange = updateListenGain;

// ==================================================================== 2-Way Talk (Browser Mic -> PCMU -> /ws/talk)
// talkWant: the button is held (or locked). Every await is followed by a check of it: a button released while the
// microphone prompt or the camera's answer is still pending must leave nothing open.
const TALK_MAX_MS = 300000;
let talkWant = false, talkActive = false, talkLocked = false, talkGen = 0, talkMax = 0;
let talkWs = null, micStream = null, micCtx = null, micNode = null;

// microphone rate -> 8 kHz: windowed-sinc low-pass (3.4 kHz) evaluated only at the output positions, so that
// nothing above 4 kHz folds back into the voice
function makeDecimator(rate) {
  const ratio = rate / 8000, n = Math.round(ratio * 16) | 1, h = new Float32Array(n), fc = 3400 / rate;
  let sum = 0;
  for (let i = 0; i < n; i++) {
    const x = i - (n - 1) / 2;
    h[i] = (x ? Math.sin(2 * Math.PI * fc * x) / (Math.PI * x) : 2 * fc) * (0.54 - 0.46 * Math.cos(2 * Math.PI * i / (n - 1)));
    sum += h[i];
  }
  for (let i = 0; i < n; i++) h[i] /= sum;
  let tail = new Float32Array(n - 1), pos = 0;
  return inp => {
    const buf = new Float32Array(tail.length + inp.length), out = [];
    buf.set(tail); buf.set(inp, tail.length);
    for (; pos < inp.length; pos += ratio) {
      let acc = 0; const at = Math.floor(pos);
      for (let i = 0; i < n; i++) acc += h[i] * buf[at + i];
      out.push(acc);
    }
    pos -= inp.length; tail = buf.slice(buf.length - (n - 1));
    return out;
  };
}

async function startTalk() {
  if (talkWant) return;                               // (a second press while the first is still starting)
  const no = why => { toast(why); stopTalk(); $('talk_status').textContent = why; };
  if (gwInfo && gwInfo.talk_refused) { no(gwInfo.talk_refused); return; }
  if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
    $('mic_secure_warn').hidden = false;
    no('The microphone needs http://localhost or HTTPS');
    return;
  }
  talkWant = true;
  const gen = ++talkGen, held = () => talkWant && gen === talkGen;
  $('talk_status').textContent = 'Starting…';
  let str;
  try {
    str = await navigator.mediaDevices.getUserMedia({
      audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true, channelCount: 1 }, video: false
    });
  } catch (e) { if (held()) no('Microphone not allowed'); return; }
  if (!held()) { str.getTracks().forEach(t => t.stop()); return; }
  micStream = str;

  const ws = talkWs = new WebSocket(wsUrl('/ws/talk'));
  ws.onmessage = ev => {
    if (ws !== talkWs || typeof ev.data !== 'string') return;
    let msg; try { msg = JSON.parse(ev.data); } catch (e) { return; }
    if (msg.type === 'error') no(msg.error);
    else if (msg.type === 'ready' && !talkActive) {
      if (!held()) { stopTalk(); return; }
      talkActive = true;
      updateListenGain();
      $('btn_ptt').classList.add('talk-live');
      $('btn_ptt_t').textContent = talkLocked ? 'Talking (Locked)' : 'Talking…';
      $('talk_status').textContent = 'Live on camera speaker';
      talkMax = setTimeout(() => no('Talk ended after 5 minutes'), TALK_MAX_MS);
      attachMic(ws, held).catch(() => { if (held()) no('The microphone could not be opened'); });
    }
  };
  ws.onclose = () => { if (ws === talkWs) no('Talk ended'); };
}

async function attachMic(ws, held) {
  const AC = window.AudioContext || window.webkitAudioContext;
  const ctx = micCtx = new AC();
  if (ctx.state === 'suspended') await ctx.resume();
  if (!held() || ctx !== micCtx) return;
  const src = ctx.createMediaStreamSource(micStream), down = makeDecimator(ctx.sampleRate);
  let q = [];
  const take = pcm => {
    if (!talkActive || ws !== talkWs || ws.readyState !== 1) return;
    for (const s of down(pcm)) q.push(s);
    while (q.length >= 160) {
      const fr = q.splice(0, 160), out = new Uint8Array(160);
      let acc = 0;
      for (let i = 0; i < 160; i++) { acc += fr[i] * fr[i]; out[i] = encodeUlawSample(fr[i]); }
      if (!(ws.bufferedAmount > 8000)) ws.send(out.buffer);   // a slow network: skip rather than lag
      const rms = Math.sqrt(acc / 160), db = rms > 1e-4 ? 20 * Math.log10(rms) : -90;
      $('vu_tx').style.width = Math.max(0, Math.min(100, ((db + 55) / 55) * 100)) + '%';
    }
  };
  if (ctx.audioWorklet) {
    await ctx.audioWorklet.addModule('/static/mic-worklet.js');
    if (!held() || ctx !== micCtx) return;
    micNode = new AudioWorkletNode(ctx, 'mic');
    micNode.port.onmessage = e => take(e.data);
    src.connect(micNode);
  } else {
    micNode = ctx.createScriptProcessor(2048, 1, 1);
    micNode.onaudioprocess = e => take(e.inputBuffer.getChannelData(0));
    src.connect(micNode);
    micNode.connect(ctx.destination);
  }
}

function stopTalk() {
  talkWant = talkActive = talkLocked = false;
  talkGen++;
  clearTimeout(talkMax);
  $('btn_talk_lock').setAttribute('aria-pressed', 'false');
  $('btn_talk_lock').classList.remove('danger');
  $('btn_ptt').classList.remove('talk-live');
  $('btn_ptt_t').textContent = 'Hold to Talk';
  $('vu_tx').style.width = '0%';
  updateListenGain();
  if (micNode) { try { micNode.disconnect(); } catch (e) {} micNode = null; }
  if (micCtx) { try { micCtx.close(); } catch (e) {} micCtx = null; }
  if (micStream) { micStream.getTracks().forEach(t => t.stop()); micStream = null; }
  if (talkWs) {
    const w = talkWs; talkWs = null; w.onclose = null;
    try { if (w.readyState === 1) w.send(JSON.stringify({ type: 'stop' })); w.close(); } catch (e) {}
  }
  $('talk_status').textContent = 'Speaker quiet';
}

$('btn_ptt').addEventListener('pointerdown', e => {
  e.preventDefault();
  if (talkLocked) { stopTalk(); return; }
  $('btn_ptt').setPointerCapture && $('btn_ptt').setPointerCapture(e.pointerId);
  startTalk();
});
$('btn_ptt').addEventListener('keydown', e => {
  if ((e.key === ' ' || e.key === 'Enter') && !e.repeat) {
    e.preventDefault();
    if (talkLocked) { stopTalk(); return; }
    startTalk();
  }
});
$('btn_ptt').addEventListener('keyup', e => { if (e.key === ' ' || e.key === 'Enter') pttRelease(); });
const pttRelease = () => { if (talkWant && !talkLocked) stopTalk(); };
for (const t of ['pointerup', 'pointercancel', 'lostpointercapture', 'blur']) $('btn_ptt').addEventListener(t, pttRelease);
addEventListener('blur', pttRelease);
addEventListener('pagehide', () => {
  clearInterval(recTimer); recTimer = 0;
  if (recorder && recorder.state === 'recording') { try { recorder.stop(); } catch (e) {} }
  recorder = null;
  if (stillUrl) { URL.revokeObjectURL(stillUrl); stillUrl = ''; }
  stopTalk(); stopListen(true); stopVideoStream();
  if (audioCtx) { try { audioCtx.close(); } catch (e) {} audioCtx = null; listenGain = null; }
});
$('btn_talk_lock').onclick = () => {
  if (talkLocked || talkWant) { stopTalk(); return; }
  talkLocked = true;
  $('btn_talk_lock').setAttribute('aria-pressed', 'true');
  $('btn_talk_lock').classList.add('danger');
  startTalk();
};
$('btn_chime').onclick = async () => {
  $('btn_chime').disabled = true;
  const j = await post('/api/talk/chime', { mode: 'chime' });
  $('btn_chime').disabled = false;
  toast(j.ok ? 'Chime sent to camera speaker' : (j.error || 'Chime failed'));
};

// ==================================================================== Routing
const VIEWS = ['live', 'vf', 'settings', 'system', 'debug'];
const PANELS = { camera: 'Camera', time: 'Time', more: 'More settings' };
const wide = matchMedia('(min-width: 960px)');
let currentView = 'live';

function route() {
  let r = (location.hash || '#live').slice(1);
  if (!VIEWS.includes(r) && !PANELS[r]) r = 'live';
  const panel = PANELS[r] ? r : (r === 'settings' && wide.matches ? 'camera' : '');
  const view = panel || r === 'settings' ? 'settings' : r;
  currentView = view;
  for (const v of VIEWS) $('v_' + v).hidden = v !== view;
  for (const p in PANELS) $('p_' + p).hidden = wide.matches && view === 'settings' && p !== panel;
  $('settings_title').textContent = wide.matches && panel ? PANELS[panel] : 'Settings';
  const cur = wide.matches ? (panel || view) : view;
  document.querySelectorAll('[data-route]').forEach(a => {
    const on = a.dataset.route === cur;
    a.classList.toggle('sel', on);
    if (on) a.setAttribute('aria-current', 'page'); else a.removeAttribute('aria-current');
  });
  if (!wide.matches && panel) $('p_' + panel).scrollIntoView(); else window.scrollTo(0, 0);
  if (view === 'vf') loadVfPanel();
  syncMedia();
}
addEventListener('hashchange', route);
wide.addEventListener ? wide.addEventListener('change', route) : wide.addListener(route);

// ==================================================================== Timezones
const TZ = {
  'UTC': 'UTC0', 'America/New_York': 'EST5EDT,M3.2.0,M11.1.0', 'America/Chicago': 'CST6CDT,M3.2.0,M11.1.0',
  'America/Denver': 'MST7MDT,M3.2.0,M11.1.0', 'America/Phoenix': 'MST7', 'America/Los_Angeles': 'PST8PDT,M3.2.0,M11.1.0',
  'America/Anchorage': 'AKST9AKDT,M3.2.0,M11.1.0', 'Pacific/Honolulu': 'HST10', 'America/Toronto': 'EST5EDT,M3.2.0,M11.1.0',
  'America/Vancouver': 'PST8PDT,M3.2.0,M11.1.0', 'America/Halifax': 'AST4ADT,M3.2.0,M11.1.0',
  'Europe/London': 'GMT0BST,M3.5.0/1,M10.5.0', 'Europe/Dublin': 'IST-1GMT0,M10.5.0,M3.5.0/1',
  'Europe/Paris': 'CET-1CEST,M3.5.0,M10.5.0/3', 'Europe/Berlin': 'CET-1CEST,M3.5.0,M10.5.0/3',
  'Europe/Madrid': 'CET-1CEST,M3.5.0,M10.5.0/3', 'Europe/Rome': 'CET-1CEST,M3.5.0,M10.5.0/3',
  'Europe/Athens': 'EET-2EEST,M3.5.0/3,M10.5.0/4', 'Asia/Dubai': '<+04>-4', 'Asia/Kolkata': 'IST-5:30',
  'Asia/Bangkok': '<+07>-7', 'Asia/Singapore': '<+08>-8', 'Asia/Hong_Kong': 'HKT-8', 'Asia/Shanghai': 'CST-8',
  'Asia/Taipei': 'CST-8', 'Asia/Manila': 'PST-8', 'Asia/Seoul': 'KST-9', 'Asia/Tokyo': 'JST-9',
  'Australia/Perth': 'AWST-8', 'Australia/Brisbane': 'AEST-10', 'Australia/Sydney': 'AEST-10AEDT,M10.1.0,M4.1.0/3',
  'Australia/Melbourne': 'AEST-10AEDT,M10.1.0,M4.1.0/3', 'Pacific/Auckland': 'NZST-12NZDT,M9.5.0,M4.1.0/3'
};
function fixedTz(o) {
  const a = Math.abs(o), h = Math.floor(a / 60), m = a % 60, p = n => String(n).padStart(2, '0');
  return '<' + (o < 0 ? '-' : '+') + p(h) + (m ? p(m) : '') + '>' + (o > 0 ? '-' : '') + h + (m ? ':' + p(m) : '');
}
const iana = Intl.DateTimeFormat().resolvedOptions().timeZone || 'UTC';
const myTz = TZ[iana] || fixedTz(-new Date().getTimezoneOffset());
function fillTz(cur) {
  const s = $('tz'); s.replaceChildren();
  const seen = {};
  for (const [k, v] of Object.entries(TZ)) { if (seen[v + k]) continue; seen[v + k] = 1; s.add(new Option(k, v)); }
  if (cur && ![...s.options].some(o => o.value === cur)) s.add(new Option('Current: ' + cur, cur));
  if (![...s.options].some(o => o.value === myTz)) s.add(new Option(iana, myTz));
  s.value = cur || myTz;
  $('tzmine_t').textContent = 'Use this device’s time zone (' + iana + ')';
  $('tzmine').hidden = (cur || myTz) === myTz;
}
$('tzmine').onclick = () => { $('tz').value = myTz; $('tzmine').hidden = true; };

// ==================================================================== Live Status, PTZ, Presets & Events
let st = {}, cfg = {}, dbg = {}, gwInfo = null;
const EV = { motion: 'Motion', person: 'Person', pet: 'Pet', vehicle: 'Vehicle', sound: 'Sound', fall: 'Fall', presence: 'Presence' };
const pending = {};
let calWatch = false;

function setOnline(on, label) {
  $('online').classList.toggle('off', !on);
  $('online_t').textContent = label || (on ? 'Online' : 'Not answering');
}

async function refresh() {
  if (document.hidden || authStopped) return;
  refBusy++;
  let s;
  try { s = await get('/api/status'); } finally { refBusy--; }
  if (authStopped) return;
  setOnline(!!s);
  if (!s) return;
  st = s;
  const name = s.name || 'cctv-sd';
  $('cam_name').textContent = name;
  $('side_name').textContent = name;
  document.title = name + ' · cctv-sd Console';
  $('rtsp').textContent = s.rtsp || '';
  $('rtsp_hd').textContent = (s.rtsp || '').replace(/live\/profile\.\d+$/, 'live/HD');
  if (gwInfo) $('url_onvif').textContent = 'http://' + gwInfo.camera_host + '/onvif/device_service';

  if (!pending.tracking) setSwitch('tracking', s.tracking == 1);
  if (!pending.highlight) setSwitch('highlight', s.highlight == 1);
  const evHtml = Object.entries(s.events || {}).map(([k, v]) =>
    '<span class="chip' + (v ? ' on' : '') + '">' + esc(EV[k] || k) + '</span>').join('');
  if (evHtml !== lastEv) { lastEv = evHtml; $('ev').innerHTML = evHtml; }

  const c = s.ptz_cal || {}, uncal = c.state !== 'running' && s.ptz_calibrated === false;
  $('pos').classList.toggle('bad', uncal);
  $('calib_abort').hidden = c.state !== 'running';
  if (c.state === 'running') $('pos').textContent = 'Calibrating ' + (c.axis || '') + ' · ' + (c.step || '') + '…';
  else if (typeof s.pan === 'number') {
    $('pos').textContent = 'Pan ' + s.pan.toFixed(2) + ' · Tilt ' + s.tilt.toFixed(2) +
      (uncal ? ' · not calibrated' : '') + (s.moving ? ' · moving' : '');
  }
  if (calWatch && c.state && c.state !== 'running') {
    calWatch = false;
    say('msg_ptz', { ok: c.state === 'ok', msg: 'Pan and tilt calibrated', error: c.msg });
  }
}

// PTZ D-pad + keyboard
$('ptz_speed').oninput = () => { $('ptz_speed_v').textContent = Number($('ptz_speed').value).toFixed(1); };
document.querySelectorAll('[data-m]').forEach(b => {
  let on = false;
  const go = e => {
    e.preventDefault();
    if (on) return;
    on = true;
    b.classList.add('act');
    post('/api/ptz', { move: b.dataset.m, speed: $('ptz_speed').value }).then(j => { if (!j.ok && j.error) toast(j.error); });
  };
  const stop = () => { if (!on) return; on = false; b.classList.remove('act'); post('/api/ptz', { move: 'stop' }); };
  b.addEventListener('pointerdown', e => { b.setPointerCapture && b.setPointerCapture(e.pointerId); go(e); });
  b.addEventListener('pointerup', stop);
  b.addEventListener('pointercancel', stop);
  b.addEventListener('lostpointercapture', stop);
  b.addEventListener('keydown', e => { if ((e.key === ' ' || e.key === 'Enter') && !e.repeat) go(e); });
  b.addEventListener('keyup', e => { if (e.key === ' ' || e.key === 'Enter') stop(); });
  b.addEventListener('blur', stop);
});
let activeKeyDir = null;
const KEY_MAP = { ArrowUp: 'up', ArrowDown: 'down', ArrowLeft: 'left', ArrowRight: 'right', w: 'up', s: 'down', a: 'left', d: 'right' };
document.addEventListener('keydown', e => {
  if (!$('ptz_keys').checked || e.repeat || e.ctrlKey || e.metaKey || e.altKey || e.isComposing) return;
  if (currentView !== 'live' || ['INPUT', 'TEXTAREA', 'SELECT', 'BUTTON'].includes(document.activeElement.tagName)) return;
  const dir = KEY_MAP[e.key];
  if (!dir) return;
  e.preventDefault();
  activeKeyDir = dir;
  post('/api/ptz', { move: dir, speed: $('ptz_speed').value });
});
document.addEventListener('keyup', e => {
  if (!activeKeyDir) return;
  if (KEY_MAP[e.key] === activeKeyDir) { activeKeyDir = null; post('/api/ptz', { move: 'stop' }); }
});

addEventListener('blur', () => { if (activeKeyDir) { activeKeyDir = null; post('/api/ptz', { move: 'stop' }); } });

$('home').onclick = () => post('/api/ptz', { move: 'home' }).then(j => toast(j.ok ? 'Going Home' : (j.error || 'failed')));
$('set_home').onclick = async () => {
  if (!await ask('Save the current position as Home? The camera also turns there after every restart.', 'Set Home', false)) return;
  const j = await post('/api/ptz', { move: 'set_home' });
  say('msg_ptz', j, 'Home position saved');
};
$('calib').onclick = async () => {
  if (!await ask('Calibrate pan and tilt? The camera turns into both end stops and returns (~15 s).', 'Calibrate', false)) return;
  const j = await post('/api/ptz/calibrate', { action: 'start' });
  say('msg_ptz', j, 'Calibrating…');
  calWatch = !!j.ok;
};
$('calib_abort').onclick = async () => {
  const j = await post('/api/ptz/calibrate', { action: 'abort' });
  say('msg_ptz', j, 'Calibration aborted');
};

// Absolute move
$('abs_pan').oninput = () => { $('abs_pan_v').textContent = Number($('abs_pan').value).toFixed(2); };
$('abs_tilt').oninput = () => { $('abs_tilt_v').textContent = Number($('abs_tilt').value).toFixed(2); };
$('btn_abs_sync').onclick = () => {
  if (typeof st.pan === 'number') {
    $('abs_pan').value = st.pan.toFixed(2); $('abs_pan_v').textContent = st.pan.toFixed(2);
    $('abs_tilt').value = st.tilt.toFixed(2); $('abs_tilt_v').textContent = st.tilt.toFixed(2);
  }
};
$('btn_abs_go').onclick = async () => {
  const j = await post('/api/ptz', { move: 'abs', pan: $('abs_pan').value, tilt: $('abs_tilt').value, speed: $('ptz_speed').value });
  say('msg_ptz', j, 'Moving…');
};

// ONVIF Presets (1..8)
async function loadPresets() {
  const r = await get('/api/ptz/presets');
  const map = {};
  if (r && Array.isArray(r.presets)) r.presets.forEach(p => { map[String(p.token)] = p; });
  let html = '';
  for (let i = 1; i <= 8; i++) {
    const p = map[String(i)];
    html += '<div class="preset-slot' + (p ? ' saved' : '') + '">' +
      '<div class="preset-head"><span>Preset ' + i + '</span>' + (p ? '<span class="ok">●</span>' : '') + '</div>' +
      '<div class="preset-coords">' + (p ? ('P ' + Number(p.pan).toFixed(2) + ' · T ' + Number(p.tilt).toFixed(2)) : 'Empty') + '</div>' +
      '<div class="preset-acts">' +
      (p ? '<button type="button" class="go" data-pg="' + i + '" aria-label="Go to Preset ' + i + '">Go</button>' : '') +
      '<button type="button" data-ps="' + i + '" aria-label="Save Preset ' + i + '">Save</button>' +
      (p ? '<button type="button" class="del" data-pd="' + i + '" title="Delete preset" aria-label="Delete Preset ' + i + '">×</button>' : '') +
      '</div></div>';
  }
  $('presets_grid').innerHTML = html;
  $('presets_grid').querySelectorAll('[data-pg]').forEach(b => b.onclick = async () => {
    const j = await post('/api/ptz/presets', { action: 'goto', token: b.dataset.pg, speed: $('ptz_speed').value });
    toast(j.ok ? ('Preset ' + b.dataset.pg) : (j.error || 'failed'));
  });
  $('presets_grid').querySelectorAll('[data-ps]').forEach(b => b.onclick = async () => {
    const j = await post('/api/ptz/presets', { action: 'set', token: b.dataset.ps });
    toast(j.ok ? ('Saved Preset ' + b.dataset.ps) : (j.error || 'failed'));
    if (j.ok) loadPresets();
  });
  $('presets_grid').querySelectorAll('[data-pd]').forEach(b => b.onclick = async () => {
    const j = await post('/api/ptz/presets', { action: 'remove', token: b.dataset.pd });
    toast(j.ok ? ('Removed Preset ' + b.dataset.pd) : (j.error || 'failed'));
    if (j.ok) loadPresets();
  });
}

// Smart toggles & external events
for (const k of ['tracking', 'highlight']) {
  $(k).onclick = async () => {
    const want = $(k).dataset.v != 1;
    pending[k] = 1; setSwitch(k, want); $(k).disabled = true;
    const j = await post('/api/config', { [k]: want ? 1 : 0 });
    if (!j.ok) { toast(j.error || 'failed'); setSwitch(k, !want); }
    else toast('Saved — video app restarts (~50 s)');
    setTimeout(() => { pending[k] = 0; $(k).disabled = false; refresh(); }, 1800);
  };
}
document.querySelectorAll('[data-copy]').forEach(b => { b.onclick = () => copyText($(b.dataset.copy).textContent); });

// ==================================================================== Non-Vendor / VF Panel
const VF_GROUPS = { isp: 'ISP & Night Vision', venc: 'Video Encoder', jpeg: 'Snapshots & RTSP', rtsp: 'Snapshots & RTSP', audio: 'Audio & 2-Way Talk', npu: 'AI & Motion (NPU)', ai: 'AI & Motion (NPU)', osd: 'On-screen text' };
async function loadVfPanel() {
  const data = await get('/api/vf/schema');
  if (!data) return;
  const avail = !!data.available;
  $('vf_banner_t').textContent = avail && data.status && data.status.mode === 'vf'
    ? 'Vendor-free media stack (vf) ACTIVE on camera'
    : avail ? 'Vendor app mode: the settings apply in vf boots' : 'This camera has no vf settings (cctv-sd v0.8)';
  const vals = data.values || {}, shown = {};
  const groupOf = item => VF_GROUPS[item.key.split('.')[0]] || 'Other';
  const byGroup = typeof Object.groupBy === 'function'
    ? Object.groupBy(data.schema || [], groupOf)
    : Object.fromEntries([...(data.schema || []).reduce((m, it) => m.set(groupOf(it), [...(m.get(groupOf(it)) || []), it]), new Map())]);
  let html = '';
  for (const [grp, items] of Object.entries(byGroup)) {
    html += '<section><h2 class="hdr">' + esc(grp) + '</h2><div class="group">';
    for (const it of items) {
      const cur = String(vals[it.key] !== undefined ? vals[it.key] : it.default), dis = avail ? '' : ' disabled';
      shown[it.key] = cur;
      let ctrl = '';
      if (it.type === 'enum') {
        ctrl = '<select class="field vf-in" data-k="' + esc(it.key) + '" aria-label="' + esc(it.key) + '"' + dis + '>' +
          it.choices.map(c => '<option value="' + esc(c) + '"' + (cur === String(c) ? ' selected' : '') + '>' + esc(c) + '</option>').join('') +
          '</select>';
      } else if (it.type === 'bool') {
        ctrl = '<button class="sw vf-sw' + (cur === '1' ? ' on' : '') + '" type="button" role="switch" aria-checked="' + (cur === '1') + '" aria-label="' + esc(it.key) + '" data-k="' + esc(it.key) + '" data-v="' + (cur === '1' ? 1 : 0) + '"' + dis + '></button>';
      } else if (it.type === 'int') {
        ctrl = '<input type="number" class="field vf-in" data-k="' + esc(it.key) + '" aria-label="' + esc(it.key) + '" min="' + esc(it.min) + '" max="' + esc(it.max) + '" value="' + esc(cur) + '"' + dis + '>';
      } else {
        ctrl = '<input type="text" class="field vf-in" data-k="' + esc(it.key) + '" aria-label="' + esc(it.key) + '" maxlength="' + esc(it.max) + '" value="' + esc(cur) + '"' + dis + '>';
      }
      html += '<div class="cell"><div class="grow"><p class="title">' + esc(it.key) +
        (it.live ? '' : ' <span class="subt">(restarts)</span>') + '</p><p class="subt">' + esc(it.help) +
        (vals[it.key] === undefined ? ' · default' : '') + '</p></div>' + ctrl + '</div>';
    }
    html += '</div></section>';
  }
  if (avail) html += '<button type="button" class="btn" id="save_vf">Apply VF Settings</button>';
  $('vf_groups').innerHTML = html;
  $('vf_groups').querySelectorAll('.vf-sw').forEach(b => b.onclick = () => {
    const on = b.dataset.v != 1;
    b.classList.toggle('on', on); b.setAttribute('aria-checked', on ? 'true' : 'false'); b.dataset.v = on ? 1 : 0;
  });
  if (avail) $('save_vf').onclick = async () => {
    // only what the user changed: saving one setting must never write another one
    const d = {};
    $('vf_groups').querySelectorAll('.vf-in').forEach(el => { if ((el.type === 'text' || el.value !== '') && el.value !== shown[el.dataset.k]) d[el.dataset.k] = el.value; });
    $('vf_groups').querySelectorAll('.vf-sw').forEach(el => { if (String(el.dataset.v) !== shown[el.dataset.k]) d[el.dataset.k] = el.dataset.v; });
    if (!Object.keys(d).length) { say('msg_vf', { ok: true, msg: 'Nothing changed' }); return; }
    const j = await post('/api/vf/config', d);
    say('msg_vf', j, 'Saved: ' + Object.keys(d).join(', '));
    if (j.ok) Object.assign(shown, d);
  };
}

// ==================================================================== Settings (network, Wi-Fi, password, SSH, backup: on the camera's own page)
for (const id of ['pan_invert', 'tilt_invert', 'led']) {
  $(id).onclick = () => setSwitch(id, $(id).dataset.v != 1);
}
async function loadConfig() {
  const c = await get('/api/config');
  if (!c) return;
  cfg = c;
  $('name').value = c.name || '';
  $('name_local').textContent = (c.name || 'name') + '.local';
  $('label').value = c.label === 'SWIFI SE3KPT' ? '' : (c.label || '');
  $('eyebrow').textContent = c.label && c.label !== 'SWIFI SE3KPT' ? c.label : '';
  fillTz(c.tz);
  setSwitch('pan_invert', c.pan_invert == 1);
  setSwitch('tilt_invert', c.tilt_invert == 1);
  setSwitch('led', c.led == 1);
  $('ptz_calibrate').value = c.ptz_calibrate || 'auto';
  $('cur_ssid').textContent = c.wifi_ssid || '(none)';
  $('g_wifi').textContent = c.wifi_ssid || '–';
  $('ntp').value = c.ntp || '';
  $('setup_ssid').textContent = c.setup_ssid || 'CCTV-Setup';
}

$('save_cam').onclick = async () => {
  const nm = $('name').value.trim().toLowerCase();
  if (!/^[a-z0-9-]{1,32}$/.test(nm)) { say('msg_cam', { error: 'Name: letters, digits and - only' }); return; }
  const d = {
    name: nm, tz: $('tz').value,
    pan_invert: $('pan_invert').dataset.v, tilt_invert: $('tilt_invert').dataset.v,
    led: $('led').dataset.v
  };
  if ($('ptz_calibrate').value !== (cfg.ptz_calibrate || 'auto')) d.ptz_calibrate = $('ptz_calibrate').value;
  const lb = $('label').value.trim(), cur = cfg.label === 'SWIFI SE3KPT' ? '' : (cfg.label || '');
  if (lb !== cur) d.label = lb;
  say('msg_cam', await post('/api/config', d), 'Saved');
  loadConfig();
};

$('save_ntp').onclick = async () => say('msg_time', await post('/api/config', { ntp: $('ntp').value.trim() }));
$('sync_now').onclick = async () => say('msg_time', await post('/api/time', { epoch: Math.floor(Date.now() / 1000) }), 'Clock synced');
// Gateway
async function loadGatewayInfo() {
  if (authStopped) return;
  gwBusy++;
  let g;
  try { g = await get('/api/gateway/info'); } finally { gwBusy--; }
  if (!g) return;
  gwInfo = g;
  $('own_page').href = 'http://' + g.camera_host + (g.http_port === 80 ? '' : ':' + g.http_port) + '/';
  $('own_page').textContent = $('own_page').href;
  $('mic_secure_warn').hidden = window.isSecureContext;
  if (!talkWant) $('talk_status').textContent = g.talk_refused || 'Speaker quiet';
  const sd = (g.streams || {}).sd || {}, hd = (g.streams || {}).hd || {}, tb = g.talkback || {};
  const feed = f => (f.connected ? '<span class=ok>connected</span>' : 'idle') + ' · ' + esc(f.width + '×' + f.height) + ' · ' + esc(f.fps) + ' fps · ' + esc(f.kbps) + ' kbps · viewers ' + esc(f.viewers) +
    (f.last_error ? ' · <span class=bad>' + esc(f.last_error) + '</span>' : '');
  rows('dbg_gw', [
    ['Camera', esc(g.camera_host + ':' + g.http_port + ' (RTSP :' + g.rtsp_port + ')')],
    ['Camera login', g.has_credentials ? 'password given (' + esc(g.username) + ')' : 'none'],
    ['SD Stream Feed', feed(sd)],
    ['HD Stream Feed', feed(hd)],
    ['2-Way Talk Bridge', tb.active ? '<span class=ok>ACTIVE</span> (' + esc(tb.packets_sent) + ' pkts)' : 'idle' + (g.talk_refused ? ' · ' + esc(g.talk_refused) : '')]
  ]);
  const cur = streamMode === 'hd' ? hd : sd;
  if (videoInfo && videoWs && !$('stream_badge').classList.contains('offline') && cur.connected && cur.fps > 0) {
    $('stream_meta').textContent = 'LIVE · ' + videoInfo.width + '×' + videoInfo.height + ' · ' + cur.fps + ' fps · ' + Math.round(cur.kbps) + ' kbps';
  }
}

// System
$('reboot').onclick = async () => {
  if (await ask('Restart the camera? Video stops for about a minute.', 'Restart')) {
    say('msg_sys', await post('/api/reboot'), 'Restarting…');
  }
};
// ONVIF Inspector
$('btn_onvif_refresh').onclick = async () => {
  $('onvif_json').textContent = 'Querying ONVIF services…';
  const j = await get('/api/onvif/info');
  $('onvif_json').textContent = JSON.stringify(j || { error: 'failed' }, null, 2);
};

// Debug & Status Tiles
function wifiSig(d) {
  if (typeof d.wifi_rssi_dbm === 'number') return 'Signal ' + d.wifi_rssi_dbm + ' dBm';
  return d.wifi_level_dbm > 0 ? 'Signal ' + d.wifi_level_dbm + ' %' : '';
}
function rows(id, list) {
  const el = $(id);
  if (el) el.innerHTML = list.map(x => '<div class="cell"><p class="k">' + x[0] + '</p><p class="v">' + x[1] + '</p></div>').join('');
}
async function debug() {
  if (document.hidden || authStopped) return;
  dbgBusy++;
  let d;
  try { d = await get('/api/debug'); } finally { dbgBusy--; }
  if (!d) return;
  dbg = d;
  const t = new Date(Date.parse(d.time_utc));
  $('cam_time').textContent = isNaN(t) ? '–' : t.toLocaleString([], { month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit' });
  $('time_src').textContent = d.time_source || 'not set yet';
  $('g_clock').textContent = isNaN(t) ? '–' : t.toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' });
  $('g_clock2').textContent = d.time_source ? 'From ' + d.time_source : 'Not synced yet';
  $('fw').textContent = d.firmware || '?'; $('fw_top').textContent = d.firmware || '';
  $('up').textContent = dur(d.uptime_s || 0);
  $('mem').textContent = ((d.mem_avail_kb || 0) / 1024).toFixed(1) + ' MB';
  const armed = /^armed/.test(d.watchdog || '');
  $('wd').innerHTML = okv(armed, esc(d.watchdog || ''), esc(d.watchdog || 'unknown'));
  $('g_wd').textContent = armed ? 'Armed' : 'Off'; $('g_wd').className = 'vv ' + (armed ? 'ok' : '');
  $('g_wd2').textContent = armed ? '60 s hardware WDT' : (d.watchdog || '');
  $('cam_sub').textContent = [d.ip, (st.name || cfg.name || '') + '.local'].filter(Boolean).join(' · ');
  $('side_sub').textContent = [cfg.label && cfg.label !== 'SWIFI SE3KPT' ? cfg.label : '', d.ip].filter(Boolean).join(' · ');
  const rp = d.router_ping || {};
  const ping = rp.sent ? (rp.last_ms !== null ? rp.last_ms + ' ms' : 'no reply') + ', ' + rp.lost + '/' + rp.sent + ' lost' : '';
  $('cur_sig').textContent = [wifiSig(d), ping ? 'router ' + ping : ''].filter(Boolean).join(' · ');
  $('g_wifi2').textContent = wifiSig(d);
  $('g_ping').textContent = rp.sent ? (rp.last_ms !== null ? Math.round(rp.last_ms) + ' ms' : 'No reply') : '–';
  $('g_ping').className = 'vv' + (rp.sent && rp.last_ms === null ? ' bad' : '');
  $('g_ping2').textContent = rp.sent ? rp.lost + ' of ' + rp.sent + ' pings lost' : 'Measuring…';

  const ch = d.callhome || { hosts: [], destinations: [] }, pr = d.processes || {};
  const isVf = !!pr.vf_capture;
  $('stack_pill').hidden = false;
  $('stack_pill').className = 'pill ' + (isVf ? '' : 'warn');
  $('stack_t').textContent = isVf ? 'Vendor-Free (vf)' : 'v0.8 (fenced app)';

  rows('dbg_health', [
    ['Uptime', dur(Number(d.uptime_s) || 0) + ' · load ' + esc(d.load)],
    ['Memory free', ((d.mem_avail_kb || 0) / 1024).toFixed(1) + ' MB'],
    ['IP / MAC', esc((d.ip || '') + ' / ' + (d.mac || ''))],
    ['Wi-Fi', esc(d.net_mode || '?') + (typeof d.wifi_rssi_dbm === 'number' ? ' · RSSI ' + esc(d.wifi_rssi_dbm) + ' dBm' +
      (d.wifi_linkspeed_mbps ? ', ' + esc(d.wifi_linkspeed_mbps) + ' Mbit/s' : '') : ' · RSSI n/a') +
      ' · driver: level ' + esc(d.wifi_level_dbm) + ' %, quality ' + esc(d.wifi_quality)],
    ['Router ping', rp.sent ? esc(rp.gateway) + ': ' + (rp.last_ms !== null ? esc(rp.last_ms) + ' ms' : '<span class=bad>no reply</span>') + ', ' + esc(rp.lost) + '/' + esc(rp.sent) + ' lost' +
      (rp.fails_in_row >= 3 ? ' <span class=bad>(' + esc(rp.fails_in_row) + ' in a row)</span>' : '') : 'n/a'],
    ['Watchdog', okv(armed, esc(d.watchdog || ''), esc(d.watchdog || 'unknown'))],
    ['Media Stack', isVf ? okv(pr.vf_capture, 'vf-capture running', 'vf-capture down') + ' · ' + okv(pr.vf_rtspd, 'vf-rtspd running', 'vf-rtspd down') : okv(pr.vendor_app, 'swann_2505ac (fenced)', 'NOT running')],
    ['Wi-Fi / DHCP', okv(pr.wpa_supplicant, 'wpa_supplicant', 'Wi-Fi down') + ' · ' + okv(pr.udhcpc, 'udhcpc', 'DHCP down')],
    ['SSH', esc(d.ssh || 'off')],
    ['Pan / tilt motor', esc(d.stepper_pan) + ' / ' + esc(d.stepper_tilt)],
    ['PTZ calibration', (pc => (pc.state === 'failed' ? '<span class=bad>failed</span>' : esc(pc.state || '?')) + ' (' + esc(pc.mode || '?') + ')' + (pc.msg ? ' · ' + esc(pc.msg) : ''))(d.ptz_cal || {})],
    ['ONVIF subscriptions', esc(d.subscriptions)]
  ]);
  rows('dbg_privacy', [
    ['Route to internet', okv(!d.default_route, 'none (LAN only)', 'DEFAULT ROUTE PRESENT')],
    ['DNS servers', okv(d.dns_servers == 0, 'none', 'configured: ' + esc(d.dns_servers))],
    ['Call-home blocked', esc(ch.blocked_connects) + ' connects, ' + esc(ch.blocked_dns) + ' DNS' +
      (ch.hosts && ch.hosts.length ? '<br>hosts: ' + esc(ch.hosts.join(', ')) : '') +
      (ch.destinations && ch.destinations.length ? '<br>IPs: ' + esc(ch.destinations.join(', ')) : '')],
    ['Outside connections', okv(!(d.external_tcp || []).length, 'none', esc((d.external_tcp || []).join(', ')))],
    ['Kernel no-route drops', esc(d.kernel_out_noroutes)]
  ]);
  $('hist').textContent = (d.recent_events || []).map(e => e.t + '  ' + e.event).join('\n') || '(none yet)';
  $('conf').textContent = d.settings || '(none)';
  const lines = x => Array.isArray(x) ? x.join('\n') : (x || '');
  $('olog').textContent = lines(d.onvifd_log);
  $('alog').textContent = lines(d.app_log);
  $('slog').textContent = lines(d.ssh_log) || '(no SSH log yet)';
}

document.addEventListener('visibilitychange', () => {
  if (!document.hidden) { refresh(); debug(); loadGatewayInfo(); }
  syncMedia();
});

// Boot
route();
refresh();
loadConfig();
loadPresets();
debug();
loadGatewayInfo();
setInterval(() => { if (!refBusy) refresh(); }, 1500);
setInterval(() => { if (!document.hidden && !authStopped) { if (!dbgBusy) debug(); if (!gwBusy) loadGatewayInfo(); } }, 3000);
setInterval(watchVideo, 1000);
