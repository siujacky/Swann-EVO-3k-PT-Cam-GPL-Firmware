# MIS4001 Zero-ISP Raw Sensor Bypass & Local PC Open-ISP Server

Captures raw Bayer sensor data straight from the Swann SWIFI-SE3KPT's `MIS4001` (`2304×1728`, 10-bit linear) via `xm_vi.ko` **OFFLINE mode** (`SYS_INIT` `{0, 1, 0}`, **zero `/dev/isp`**), streams it over TCP to your PC, and runs a full open-source PC ISP + closed-loop I2C Auto-Exposure server on `http://127.0.0.1:8090`.

Cleanly isolated in `webapp/raw_isp/` — leaves `sdimage/` and `rtsp replacement/` untouched.

---

## Quick Start (100% Offline Demo Right Now)

Start the local PC decode & ISP server in built-in synthetic `MIS4001` mode:

```powershell
python C:\cctv-1\webapp\raw_isp\pc\raw_server.py --demo
```

Then open **http://127.0.0.1:8090** in your browser to test:
- Live MJPEG decoded video (`/api/stream.mjpeg`), live 64-bin RGB histogram (`/ws/telemetry`)
- Switching live between **Mode A (Bit-Exact RAW10)** and **Mode B (4-Plane Companded MJPEG, >10×–30× compression)**
- **View Stages**: Final sRGB, Split Compare (`RAW | PC ISP`), Raw Sensor Bayer, Mode B 4-Plane Quadrants (`R|Gr/Gb|B`), Pre-AWB
- Live **PC ISP sliders**: Black level, AWB (Gray-World / Percentile / Manual), Demosaic (EA 16-bit / Bilinear / VNG), CCM matrix, Spatial & Temporal Denoise, ACES Filmic / Reinhard tone-map, Gamma, Sharpen
- **Closed-Loop PC Auto-Exposure** tracking simulated room light swings (`10%–400%`)
- One-click **JPEG**, **lossless 16-bit PNG** (`/api/frame16.png`), and unmodified **RAW1 sensor dump** (`/api/raw.bin`) downloads

---

## Live Camera Usage (1-Click Web UI Switch — Verified on Real Silicon!)

Pre-built static ARMv7 binary: `webapp/raw_isp/cam/out/cam-rawcap` (`68,800 B`, 0 warnings, 0 `eventfd`/`timerfd`, verified on MIS4001 silicon at `2304×1728`, `stride=3456`, `pack12_le`, `26.7 Mbps`).

### Easiest Way (Web UI `v0.10` 1-Click Switch)
1. Open `https://192.168.1.114/` → **VF** tab → toggle **Raw Open-ISP Mode (port 9000)** ON.
   - `rawisp-ctl` automatically stops `S99vf` or `S99camera` + `swann_2505ac`, verifies `/dev/vi` is free, mints a fresh per-session 32-hex token (`/run/cam-rawcap.token`, mode `0600`), and launches `cam-rawcap --bind 0.0.0.0 --listen 9000 --auth-file ...`.
2. Copy the command shown right in the Web UI (both `--source tcp://...` and `--cam ...` are supported):
   ```powershell
   cd C:\cctv-1\webapp\raw_isp\pc
   python raw_server.py --source tcp://192.168.1.114:9000 --auth-token <token-from-UI> --port 8090
   ```
3. Open **http://127.0.0.1:8090** for live Open-ISP decoding, split compare, 16-bit PNG / RAW1 dumps, and closed-loop sensor AE/gain/VTS control.
4. When done, toggle **Raw Open-ISP Mode** OFF in the Web UI to resume normal H.264/RTSP + audio immediately.

### Manual CLI Usage (Maintenance / SSH Boot)

### Step 1: 1-Frame Hardware Probe (Phase 1 Validation)
Copy `cam-rawcap` and `sdimage/vf/capture/data/mis4001_2304x1728_20fps.regs` to `/tmp/` in a maintenance/SSH boot (writes nothing to flash!), temporarily stop `swann_2505ac`, and capture 1 raw frame:

```sh
/tmp/cam-rawcap --regs /tmp/mis4001_2304x1728_20fps.regs --mode raw10 --probe /tmp/frame0.raw
```

Copy `/tmp/frame0.raw` to your PC and inspect it interactively in the local decode server:

```powershell
python C:\cctv-1\webapp\raw_isp\pc\raw_server.py --file frame0.raw
```

The server automatically runs a MIPI CSI-2 vs LE bit-packed smoothness check (`RAW10: MIPI` or `LE`) and lets you toggle Bayer CFA (`RGGB`/`BGGR`/`GRBG`/`GBRG`), black level, AWB, and CCM live on the exact captured frame.

### Step 2: Live Streaming to PC Open-ISP Server

On the camera:

```sh
# Mode A: Bit-exact full-res RAW10 (~0.7-0.8 fps over RTL8188FU Wi-Fi, or add --crop 512,504,1280,720 for ~3.5 fps)
/tmp/cam-rawcap --regs /tmp/mis4001_2304x1728_20fps.regs --mode raw10 --vts 4500 --listen 9000

# Mode B: High-FPS ISP-bypass (10-15+ fps full 2304x1728 via 4-plane companded Bayer over hardware MJPEG or H.264!)
/tmp/cam-rawcap --regs /tmp/mis4001_2304x1728_20fps.regs --mode 4plane_mjpeg --vts 2250 --listen 9000
```

On your PC:

```powershell
python C:\cctv-1\webapp\raw_isp\pc\raw_server.py --source tcp://192.168.1.114:9000
```

Open **http://127.0.0.1:8090** — live exposure, analog gain, VTS/FPS, IR-cut, and Mode A ↔ Mode B switching all work directly over the TCP control backchannel.

---

## Rebuild & Run All Offline Tests

```bash
# WSL Ubuntu-24.04: C unit tests (NEON/scalar), ARMv7 static build, native ASan & QEMU probes
bash /mnt/c/cctv-1/webapp/raw_isp/cam/build_and_test.sh
```

```powershell
# Windows: JS syntax + Python unit, PSNR, AE convergence, local server & WSL TCP E2E
node --check C:\cctv-1\webapp\raw_isp\pc\static\app.js
python C:\cctv-1\webapp\raw_isp\pc\tests\test_raw_pipeline.py
```
