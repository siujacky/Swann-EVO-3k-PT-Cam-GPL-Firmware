(function () {
  "use strict";
  const $ = (id) => document.getElementById(id);

  async function postJson(url, data) {
    try {
      const r = await fetch(url, {
        method: "POST",
        headers: { "Content-Type": "application/json", "X-CCTV-Request": "1" },
        body: JSON.stringify(data),
      });
      const j = await r.json().catch(() => ({ ok: false, error: `HTTP ${r.status}` }));
      if (!r.ok || j.ok === false) $("src-err").textContent = j.error || `HTTP ${r.status}`;
      return j;
    } catch (e) {
      $("src-err").textContent = "Server not reachable";
      return { ok: false, error: String(e) };
    }
  }

  // Coalesce rapid slider POSTs (trailing 70 ms batch per endpoint) to avoid 60 req/s floods
  const pendingPatches = new Map();
  function queuePost(url, patch) {
    let entry = pendingPatches.get(url);
    if (!entry) {
      entry = { data: {}, timer: 0 };
      pendingPatches.set(url, entry);
    }
    Object.assign(entry.data, patch);
    if (!entry.timer) {
      entry.timer = setTimeout(() => {
        const batch = entry.data;
        entry.data = {};
        entry.timer = 0;
        postJson(url, batch);
      }, 70);
    }
  }

  // Track active pointer/keyboard editing on telemetry-synced sliders so keyboard moves never snap back
  const editingUntil = new Map();
  const isEditing = (id) => {
    const el = $(id);
    if (!el) return false;
    return document.activeElement === el || (editingUntil.get(id) || 0) > Date.now();
  };
  const markEdited = (id, ms = 700) => editingUntil.set(id, Date.now() + ms);
  for (const id of ["s-exp", "s-gain"]) {
    const el = $(id);
    if (!el) continue;
    el.addEventListener("pointerdown", () => markEdited(id, 3000));
    el.addEventListener("pointerup", () => markEdited(id, 700));
    el.addEventListener("input", () => markEdited(id, 700));
  }

  function drawHist(hist) {
    const cv = $("hist-canvas");
    if (!cv || !hist) return;
    const ctx = cv.getContext("2d");
    const w = cv.width, h = cv.height;
    ctx.clearRect(0, 0, w, h);
    const drawCh = (arr, color) => {
      if (!arr || !arr.length) return;
      ctx.beginPath();
      ctx.moveTo(0, h);
      const step = w / (arr.length - 1);
      for (let i = 0; i < arr.length; i++) {
        const y = h - (Math.min(100, arr[i]) / 100) * (h - 6);
        ctx.lineTo(i * step, y);
      }
      ctx.lineTo(w, h);
      ctx.closePath();
      ctx.fillStyle = color;
      ctx.fill();
    };
    ctx.globalCompositeOperation = "lighter";
    drawCh(hist.r, "rgba(239,68,68,0.45)");
    drawCh(hist.g, "rgba(34,197,94,0.45)");
    drawCh(hist.b, "rgba(59,130,246,0.45)");
    ctx.globalCompositeOperation = "source-over";
  }

  let syncedOnce = false;
  function applyStatus(st) {
    if (!st || !st.ok) return;
    $("conn-dot").className = "dot" + (st.connected ? " ok" : "");
    $("src-err").textContent = st.error || "";

    const f = st.frame;
    if (f) {
      $("m-res").textContent = `${f.width}×${f.height}`;
      $("m-mode").textContent = f.mode;
      $("m-fps").textContent = `${st.rx_fps.toFixed(1)} fps`;
      $("m-mbps").textContent = `${st.rx_mbps.toFixed(1)} Mbps`;
      $("m-comp").textContent = `${f.comp_ratio.toFixed(1)}×`;
      $("hud-overlay").textContent =
        `#${f.seq} · ${f.mode} · ${(f.payload_bytes / 1024).toFixed(0)} KB · exp=${f.exp_lines}L · gain=${f.gain_x}× (code ${f.gain_code}) · ${f.sensor_fps} fps`;
      if (!isEditing("s-exp")) {
        $("s-exp").value = f.exp_lines;
        $("v-exp").textContent = String(f.exp_lines);
      }
      if (!isEditing("s-gain")) {
        $("s-gain").value = f.gain_code;
        $("v-gain").textContent = `${f.gain_code} (${f.gain_x}×)`;
      }
      $("v-vts").textContent = `${f.vts} (${f.sensor_fps} fps)`;
    }

    const t = st.telemetry;
    if (t && t.raw_means) {
      $("m-isp").textContent = `${t.isp_ms} ms ISP`;
      $("hist-stats").textContent =
        `R:${t.raw_means.r.toFixed(3)} G:${t.raw_means.g.toFixed(3)} B:${t.raw_means.b.toFixed(3)} Clip:${t.clip_pct}%`;
      $("wb-readout").textContent =
        `WB R:${t.wb_gains.r} G:${t.wb_gains.g} B:${t.wb_gains.b}`;
      drawHist(t.hist);
    }

    if (st.packing_probe) {
      const pp = st.packing_probe;
      $("probe-badge").textContent = `RAW10: ${pp.recommended.toUpperCase()} (Δm=${pp.grad_mipi} vs Δle=${pp.grad_le})`;
    } else {
      $("probe-badge").textContent = "";
    }

    if (!syncedOnce) {
      syncedOnce = true;
      $("src-mode").value = st.source_mode;
      $("src-host").value = st.source_mode === "file" ? st.raw_file : st.tcp_host;
      $("src-port").value = st.tcp_port;
      $("s-mode").value = st.sensor.mode;
      $("s-ae").checked = !!st.sensor.ae_enabled;
      $("s-ir").checked = !!st.sensor.ir_night;
      const ip = st.isp;
      $("i-stage").value = ip.view_stage;
      $("i-pat").value = ip.bayer_pattern;
      $("i-unpack").value = ip.unpack_mode;
      $("i-dem").value = ip.demosaic;
      $("i-ccm").value = ip.ccm_preset;
      $("i-awb").value = ip.awb_mode;
      $("i-tm").value = ip.tonemap;
      $("i-bl").value = ip.black_level; $("v-bl").textContent = ip.black_level;
      $("i-ev").value = ip.exposure_ev; $("v-ev").textContent = ip.exposure_ev.toFixed(1);
      $("i-gam").value = ip.gamma; $("v-gam").textContent = ip.gamma.toFixed(2);
      $("i-dn").value = ip.denoise_strength; $("v-dn").textContent = ip.denoise_strength.toFixed(2);
      $("i-tdn").value = ip.temporal_alpha; $("v-tdn").textContent = ip.temporal_alpha.toFixed(2);
      $("i-sh").value = ip.sharpen; $("v-sh").textContent = ip.sharpen.toFixed(2);
      $("i-hp").checked = !!ip.hot_pixel_fix;
      $("manual-wb").hidden = ip.awb_mode !== "manual";
    }
  }

  let ws = null, wsTimer = 0, wsTries = 0, closingWs = false;
  function stopWs() {
    clearTimeout(wsTimer); wsTimer = 0;
    if (ws) {
      closingWs = true;
      const w = ws; ws = null;
      w.onclose = null;
      try { w.close(); } catch (_) {}
      closingWs = false;
    }
  }
  function connectWs() {
    if (document.hidden || ws) return;
    clearTimeout(wsTimer); wsTimer = 0;
    const proto = location.protocol === "https:" ? "wss:" : "ws:";
    const sock = ws = new WebSocket(`${proto}//${location.host}/ws/telemetry`);
    sock.onopen = () => {
      if (sock !== ws) return;
      wsTries = 0;
    };
    sock.onmessage = (ev) => {
      if (sock !== ws) return;
      try { applyStatus(JSON.parse(ev.data)); } catch (_) {}
    };
    sock.onclose = () => {
      if (sock !== ws) return;
      ws = null;
      if (closingWs || document.hidden) return;
      $("conn-dot").className = "dot";
      const delay = Math.min(15000, Math.round(1000 * Math.pow(1.5, wsTries++)));
      $("hud-overlay").textContent = `Telemetry disconnected — retrying in ${(delay / 1000).toFixed(1)} s…`;
      $("src-err").textContent = "Telemetry WebSocket offline — reconnecting…";
      wsTimer = setTimeout(connectWs, delay);
    };
  }
  document.addEventListener("visibilitychange", () => {
    if (document.hidden) stopWs();
    else { wsTries = 0; connectWs(); }
  });
  addEventListener("pagehide", stopWs);
  connectWs();

  // Source switch
  $("btn-connect").addEventListener("click", async () => {
    const mode = $("src-mode").value;
    const payload = { source_mode: mode };
    if (mode === "tcp") {
      payload.tcp_host = $("src-host").value.trim();
      payload.tcp_port = parseInt($("src-port").value, 10) || 9000;
    } else if (mode === "file") {
      payload.raw_file = $("src-host").value.trim();
    }
    const res = await postJson("/api/source", payload);
    if (res && res.ok) $("live-img").src = `/api/stream.mjpeg?t=${Date.now()}`;
  });

  // Sensor controls
  $("s-mode").addEventListener("change", () => postJson("/api/sensor", { mode: $("s-mode").value }));
  $("s-ae").addEventListener("change", () => postJson("/api/sensor", { ae_enabled: $("s-ae").checked }));
  $("s-ir").addEventListener("change", () => postJson("/api/sensor", { ir_night: $("s-ir").checked ? 1 : 0 }));
  $("s-vts").addEventListener("change", () => postJson("/api/sensor", { vts: parseInt($("s-vts").value, 10) }));
  $("s-aet").addEventListener("input", () => {
    $("v-aet").textContent = Number($("s-aet").value).toFixed(2);
    queuePost("/api/sensor", { ae_target: parseFloat($("s-aet").value) });
  });
  $("s-exp").addEventListener("input", () => {
    $("s-ae").checked = false;
    const v = parseInt($("s-exp").value, 10);
    $("v-exp").textContent = String(v);
    queuePost("/api/sensor", { ae_enabled: false, exp_lines: v });
  });
  $("s-gain").addEventListener("input", () => {
    $("s-ae").checked = false;
    const v = parseInt($("s-gain").value, 10);
    $("v-gain").textContent = String(v);
    queuePost("/api/sensor", { ae_enabled: false, gain_code: v });
  });
  $("s-lux").addEventListener("input", () => {
    const v = parseInt($("s-lux").value, 10);
    $("v-lux").textContent = `${v}%`;
    queuePost("/api/sensor", { mock_lux_pct: v });
  });

  // ISP controls
  const bindSelect = (id, key) => {
    $(id).addEventListener("change", () => {
      const v = $(id).value;
      if (id === "i-awb") $("manual-wb").hidden = v !== "manual";
      postJson("/api/isp", { [key]: v });
    });
  };
  bindSelect("i-stage", "view_stage");
  bindSelect("i-pat", "bayer_pattern");
  bindSelect("i-unpack", "unpack_mode");
  bindSelect("i-dem", "demosaic");
  bindSelect("i-ccm", "ccm_preset");
  bindSelect("i-awb", "awb_mode");
  bindSelect("i-tm", "tonemap");

  const bindRange = (id, vid, key, digits) => {
    $(id).addEventListener("input", () => {
      const v = parseFloat($(id).value);
      $(vid).textContent = digits > 0 ? v.toFixed(digits) : String(Math.round(v));
      queuePost("/api/isp", { [key]: v });
    });
  };
  bindRange("i-bl", "v-bl", "black_level", 0);
  bindRange("i-ev", "v-ev", "exposure_ev", 1);
  bindRange("i-gam", "v-gam", "gamma", 2);
  bindRange("i-dn", "v-dn", "denoise_strength", 2);
  bindRange("i-tdn", "v-tdn", "temporal_alpha", 2);
  bindRange("i-sh", "v-sh", "sharpen", 2);
  bindRange("i-wbr", "v-wbr", "wb_r", 2);
  bindRange("i-wbb", "v-wbb", "wb_b", 2);
  $("i-hp").addEventListener("change", () => postJson("/api/isp", { hot_pixel_fix: $("i-hp").checked }));
})();
