// SPDX-License-Identifier: MIT
// qr_mini.js - Zero-dependency ISO/IEC 18004 Byte-mode QR SVG generator (V1-V10, ECC-M, <=213 B)
// + standard WIFI:T:WPA;S:<SSID>;P:<PASS>;; formatter & parser.
(function (root) {
  'use strict';
  // ISO/IEC 18004 Table 9 (ECC Level M): [ecPerBlk, g1Blks, g1Data, g2Blks, g2Data]
  const VER = [
    null,
    [10, 1, 16, 0, 0], [16, 1, 28, 0, 0], [26, 1, 44, 0, 0], [18, 2, 32, 0, 0], [24, 2, 43, 0, 0],
    [16, 4, 27, 0, 0], [18, 4, 31, 0, 0], [22, 2, 38, 2, 39], [22, 3, 36, 2, 37], [26, 4, 43, 1, 44],
  ];
  const ALIGN = [
    [], [], [6, 18], [6, 22], [6, 26], [6, 30], [6, 34],
    [6, 22, 38], [6, 24, 42], [6, 26, 46], [6, 28, 50],
  ];
  const GF_EXP = new Uint8Array(512), GF_LOG = new Uint8Array(256);
  for (let i = 0, x = 1; i < 255; i++) { GF_EXP[i] = x; GF_LOG[x] = i; x <<= 1; if (x & 256) x ^= 0x11d; }
  for (let i = 255; i < 512; i++) GF_EXP[i] = GF_EXP[i - 255];
  const gmul = (a, b) => (a && b) ? GF_EXP[GF_LOG[a] + GF_LOG[b]] : 0;

  function rsGen(n) {
    let g = [1];
    for (let i = 0; i < n; i++) {
      const next = new Array(g.length + 1).fill(0);
      const r = GF_EXP[i];
      for (let j = 0; j < g.length; j++) { next[j] ^= g[j]; next[j + 1] ^= gmul(g[j], r); }
      g = next;
    }
    return g;
  }
  function rsRem(data, ecLen) {
    const gen = rsGen(ecLen), rem = new Uint8Array(ecLen);
    for (let i = 0; i < data.length; i++) {
      const f = data[i] ^ rem[0];
      for (let j = 0; j < ecLen - 1; j++) rem[j] = rem[j + 1] ^ gmul(gen[j + 1], f);
      rem[ecLen - 1] = gmul(gen[ecLen], f);
    }
    return rem;
  }
  function bchFormat(mask) {
    const d = mask & 7; // ECC-M = 0b00 -> (0 << 3) | mask
    let r = d << 10;
    for (let i = 4; i >= 0; i--) if (r & (1 << (i + 10))) r ^= 0x537 << i;
    return ((d << 10) | r) ^ 0x5412;
  }
  function bchVersion(v) {
    let r = v << 12;
    for (let i = 5; i >= 0; i--) if (r & (1 << (i + 12))) r ^= 0x1f25 << i;
    return (v << 12) | r;
  }
  const utf8 = s => {
    if (typeof TextEncoder !== 'undefined') return new TextEncoder().encode(s);
    const out = [];
    for (let i = 0; i < s.length; i++) {
      let c = s.charCodeAt(i);
      if (c >= 0xd800 && c <= 0xdbff && i + 1 < s.length) {
        const lo = s.charCodeAt(i + 1);
        if (lo >= 0xdc00 && lo <= 0xdfff) { c = 0x10000 + ((c - 0xd800) << 10) + (lo - 0xdc00); i++; }
      }
      if (c < 128) out.push(c);
      else if (c < 2048) out.push(192 | (c >> 6), 128 | (c & 63));
      else if (c < 65536) out.push(224 | (c >> 12), 128 | ((c >> 6) & 63), 128 | (c & 63));
      else out.push(240 | (c >> 18), 128 | ((c >> 12) & 63), 128 | ((c >> 6) & 63), 128 | (c & 63));
    }
    return Uint8Array.from(out);
  };

  function encodeMatrix(text) {
    const bytes = utf8(String(text));
    let v = 0;
    for (let i = 1; i <= 10; i++) {
      const [, b1, d1, b2, d2] = VER[i];
      const capBits = (b1 * d1 + b2 * d2) * 8;
      const needBits = 4 + (i >= 10 ? 16 : 8) + bytes.length * 8;
      if (needBits <= capBits) { v = i; break; }
    }
    if (!v) throw new Error('QR payload exceeds V10 ECC-M capacity (213 B)');
    const [ecLen, b1, d1, b2, d2] = VER[v];
    const totalData = b1 * d1 + b2 * d2;

    // Bit buffer -> data codewords
    const bits = [];
    const push = (val, n) => { for (let i = n - 1; i >= 0; i--) bits.push((val >> i) & 1); };
    push(0x4, 4);
    push(bytes.length, v >= 10 ? 16 : 8);
    for (let i = 0; i < bytes.length; i++) push(bytes[i], 8);
    const term = Math.min(4, totalData * 8 - bits.length);
    push(0, term);
    while (bits.length & 7) bits.push(0);
    const dcw = new Uint8Array(totalData);
    for (let i = 0; i < bits.length / 8; i++) {
      let b = 0;
      for (let j = 0; j < 8; j++) b = (b << 1) | bits[i * 8 + j];
      dcw[i] = b;
    }
    for (let i = bits.length / 8, p = 0; i < totalData; i++, p ^= 1) dcw[i] = p ? 0x11 : 0xec;

    // Split into blocks, compute RS ECC, interleave
    const dBlks = [], eBlks = [];
    let off = 0;
    for (let i = 0; i < b1; i++, off += d1) { const s = dcw.subarray(off, off + d1); dBlks.push(s); eBlks.push(rsRem(s, ecLen)); }
    for (let i = 0; i < b2; i++, off += d2) { const s = dcw.subarray(off, off + d2); dBlks.push(s); eBlks.push(rsRem(s, ecLen)); }
    const cw = [];
    const maxD = Math.max(d1, d2);
    for (let i = 0; i < maxD; i++) for (const b of dBlks) if (i < b.length) cw.push(b[i]);
    for (let i = 0; i < ecLen; i++) for (const b of eBlks) cw.push(b[i]);

    const sz = 17 + 4 * v;
    const mod = Array.from({ length: sz }, () => new Uint8Array(sz));
    const fun = Array.from({ length: sz }, () => new Uint8Array(sz));
    const setF = (r, c, val) => { if (r >= 0 && r < sz && c >= 0 && c < sz) { mod[r][c] = val ? 1 : 0; fun[r][c] = 1; } };

    // Finder + separators
    for (const [fr, fc] of [[0, 0], [0, sz - 7], [sz - 7, 0]]) {
      for (let dr = -1; dr <= 7; dr++) for (let dc = -1; dc <= 7; dc++) {
        const d = Math.max(Math.abs(dr - 3), Math.abs(dc - 3));
        setF(fr + dr, fc + dc, d !== 2 && d !== 4);
      }
    }
    // Timing
    for (let i = 8; i < sz - 8; i++) { setF(6, i, !(i & 1)); setF(i, 6, !(i & 1)); }
    // Alignment
    const ap = ALIGN[v];
    for (const r of ap) for (const c of ap) {
      if ((r < 9 && c < 9) || (r < 9 && c > sz - 9) || (r > sz - 9 && c < 9)) continue;
      for (let dr = -2; dr <= 2; dr++) for (let dc = -2; dc <= 2; dc++)
        setF(r + dr, c + dc, Math.max(Math.abs(dr), Math.abs(dc)) !== 1);
    }
    // Reserve format + dark module + version info
    for (let i = 0; i < 9; i++) { if (i !== 6) { setF(8, i, 0); setF(i, 8, 0); } }
    for (let i = 0; i < 8; i++) { setF(8, sz - 1 - i, 0); setF(sz - 1 - i, 8, 0); }
    setF(sz - 8, 8, 1);
    if (v >= 7) {
      const vb = bchVersion(v);
      for (let i = 0; i < 18; i++) {
        const bit = (vb >> i) & 1, a = Math.floor(i / 3), b = sz - 11 + (i % 3);
        setF(a, b, bit); setF(b, a, bit);
      }
    }

    // Place data bits in zig-zag columns
    let bi = 0;
    const totalBits = cw.length * 8;
    for (let col = sz - 1; col >= 1; col -= 2) {
      if (col === 6) col = 5;
      const up = (((sz - 1 - col) >> 1) & 1) === 0;
      for (let step = 0; step < sz; step++) {
        const r = up ? sz - 1 - step : step;
        for (let k = 0; k < 2; k++) {
          const c = col - k;
          if (!fun[r][c]) {
            mod[r][c] = bi < totalBits ? ((cw[bi >> 3] >> (7 - (bi & 7))) & 1) : 0;
            bi++;
          }
        }
      }
    }

    const maskFn = [
      (r, c) => ((r + c) & 1) === 0,
      (r) => (r & 1) === 0,
      (_, c) => c % 3 === 0,
      (r, c) => (r + c) % 3 === 0,
      (r, c) => (((r >> 1) + Math.floor(c / 3)) & 1) === 0,
      (r, c) => ((r * c) & 1) + ((r * c) % 3) === 0,
      (r, c) => ((((r * c) & 1) + ((r * c) % 3)) & 1) === 0,
      (r, c) => ((((r + c) & 1) + ((r * c) % 3)) & 1) === 0,
    ];
    const applyMask = (m) => {
      const g = mod.map(row => row.slice());
      const fn = maskFn[m];
      for (let r = 0; r < sz; r++) for (let c = 0; c < sz; c++) if (!fun[r][c] && fn(r, c)) g[r][c] ^= 1;
      const fb = bchFormat(m);
      for (let i = 0; i < 6; i++) g[8][i] = (fb >> (14 - i)) & 1;
      g[8][7] = (fb >> 8) & 1; g[8][8] = (fb >> 7) & 1; g[7][8] = (fb >> 6) & 1;
      for (let i = 0; i < 6; i++) g[5 - i][8] = (fb >> (5 - i)) & 1;
      for (let i = 0; i < 8; i++) g[8][sz - 1 - i] = (fb >> i) & 1;
      for (let i = 0; i < 7; i++) g[sz - 1 - i][8] = (fb >> (14 - i)) & 1;
      return g;
    };
    const penalty = (g) => {
      let pen = 0, dark = 0;
      for (let r = 0; r < sz; r++) {
        let runR = 1, runC = 1;
        for (let c = 0; c < sz; c++) {
          dark += g[r][c];
          if (c > 0) {
            if (g[r][c] === g[r][c - 1]) { if (++runR === 5) pen += 3; else if (runR > 5) pen += 1; } else runR = 1;
            if (g[c][r] === g[c - 1][r]) { if (++runC === 5) pen += 3; else if (runC > 5) pen += 1; } else runC = 1;
          }
          if (r < sz - 1 && c < sz - 1 && g[r][c] === g[r][c + 1] && g[r][c] === g[r + 1][c] && g[r][c] === g[r + 1][c + 1]) pen += 3;
        }
      }
      pen += Math.floor(Math.abs(dark * 20 - sz * sz * 10) / (sz * sz)) * 10;
      return pen;
    };
    let best = null, bestP = 1e9;
    for (let m = 0; m < 8; m++) {
      const g = applyMask(m), p = penalty(g);
      if (p < bestP) { bestP = p; best = g; }
    }
    return best;
  }

  function qrSvg(text, quiet) {
    const q = quiet == null ? 4 : quiet;
    const g = encodeMatrix(text), sz = g.length, full = sz + q * 2;
    let d = '';
    for (let r = 0; r < sz; r++) for (let c = 0; c < sz; c++) if (g[r][c]) d += `M${c + q},${r + q}h1v1h-1z`;
    return `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 ${full} ${full}" shape-rendering="crispEdges" role="img" aria-label="Wi-Fi QR code"><rect width="${full}" height="${full}" fill="#fff"/><path d="${d}" fill="#000"/></svg>`;
  }

  const qrEsc = s => String(s || '').replace(/([\\;,:"])/g, '\\$1');
  function wifiQrStr(ssid, pass, type) {
    const t = type || (pass ? 'WPA' : 'nopass');
    return t === 'nopass'
      ? `WIFI:T:nopass;S:${qrEsc(ssid)};;`
      : `WIFI:T:${t};S:${qrEsc(ssid)};P:${qrEsc(pass)};;`;
  }
  function parseWifiQr(s) {
    const t = String(s || '').trim();
    if (!/^WIFI:/i.test(t)) return null;
    const out = { type: '', ssid: '', pass: '', hidden: false };
    let i = 5;
    while (i < t.length) {
      if (t[i] === ';') { i++; continue; }
      const colon = t.indexOf(':', i);
      if (colon < 0) return null;
      const k = t.slice(i, colon).toUpperCase();
      i = colon + 1;
      let v = '';
      while (i < t.length) {
        if (t[i] === ';') { i++; break; }
        if (t[i] === '\\' && i + 1 < t.length) v += t[++i];
        else v += t[i];
        i++;
      }
      if (k === 'S') out.ssid = v;
      else if (k === 'P') out.pass = v;
      else if (k === 'T') out.type = v;
      else if (k === 'H') out.hidden = /^true|1$/i.test(v);
    }
    return out.ssid ? out : null;
  }

  const api = { encodeMatrix, qrSvg, wifiQrStr, parseWifiQr };
  if (typeof module !== 'undefined' && module.exports) module.exports = api;
  else root.QR = api;
})(typeof globalThis !== 'undefined' ? globalThis : this);
