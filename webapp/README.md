# `cctv-sd` Web UI & Media Suite (`v0.10`)

> **Latest (`v0.10`, 2026-11-29):** See **[`../handover/V010_HANDOVER_AND_FIRMWARE_MOD_GUIDE.md`](../handover/V010_HANDOVER_AND_FIRMWARE_MOD_GUIDE.md)** for the full AI handover, lessons learned, and firmware modding guide.
> New in `webapp/`:
> - **`webapp/on_camera/`**: Web UI `v0.10` + `cctv-mediad` + `onvifd-nonvendor-api.diff` + offline Swagger/OpenAPI 3.0.3 (`openapi.json`, `docs_v010.html`, `gen_openapi.py`) + reproducible `build_v010_rootfs.sh`
> - **`webapp/tlsd/`**: Self-generated ECDSA P-256 Root CA + IP/mDNS SAN leaf HTTPS+WSS multiplexer (`:443`, `/ca.crt`, enables browser Hold-to-Talk)
> - **`webapp/qr_setup/`**: AP-mode camera sensor QR scanner (`vf-qrsetup`) + OpenWrt LuCI Direction B Wi-Fi QR drop-in (`luci_camnet_qr.js`)
> - **`webapp/raw_isp/`**: 1-click Raw Open-ISP Mode (port `9000` `rawisp-ctl` + `cam-rawcap` + PC Open-ISP decode server `:8090`)
> - **`webapp/ab_ota/`**: Brick-proof `7,552 KiB` A/B Read-Only SquashFS (`stage1-ab.sq` + `cctv-ota` + Wi-Fi OTA)

Live view, sound, 2-way talk, PTZ + presets, snapshots, ONVIF and the vendor-free (`sdimage/vf`) settings in the browser,
for the Swann SWIFI-SE3KPT running **cctv-sd v0.8+**.

Two independent forms:

1. **PC companion** (`webapp/server.py`): runs on a computer, needs no change to the camera.
2. **On-camera package** (`webapp/on_camera/`): patched `onvifd` + page + `cctv-mediad`. Staged only; nothing of it has run
   on the camera. See [`on_camera/INTEGRATION.md`](on_camera/INTEGRATION.md) (security model, sizes, merge, RAM test).

Both were reworked on 2026-11-29 after a review (`on_camera/INTEGRATION.md` section 8 and the end of this file).

> The camera's own RTSP server (port 554) has **no login on v0.8**: anyone on the network can watch, listen and play sound
> there. A camera password, this gateway and `cctv-mediad` do not change that; they only make sure that **web pages**
> cannot use it.

---

## PC companion (`webapp/server.py`)

Install (exact versions with hashes; OpenCV only for stills of a camera without its own JPEG):

```powershell
cd C:\cctv-1\webapp
python -m venv .venv
.venv\Scripts\pip install --require-hashes -r requirements.txt
.venv\Scripts\pip install --require-hashes -r requirements-snapshot.txt      # optional
```

Run, then open the address it prints (it contains the key of this launch):

```powershell
.venv\Scripts\python server.py --camera 192.168.1.114
.venv\Scripts\python server.py --camera 192.168.1.114 --ask-password         # or set CCTV_PASSWORD; never on the command line
```

Who can use it:

- **This computer only** (`127.0.0.1`), unless `--bind` says otherwise. Beyond this computer it runs **only with `--https`**
  (`--bind 0.0.0.0 --port 8443 --https`, further host names with `--name`); the certificate is self-signed, its key lies in
  a directory only you can read (`%LOCALAPPDATA%\cctv-sd-gateway`, `~/.local/share/cctv-sd-gateway`).
- Only a browser that has the **key of this launch** (the printed address, or the login form; `CCTV_GATEWAY_KEY` sets one of
  your own, 16 characters or more). It is kept as an `HttpOnly`, `SameSite=Strict` cookie. (Browsers show a host's cookies to
  every port of that host: do not open web servers of people you do not trust on the same `localhost` while it runs.)
- Only on **its own page**: Host, Origin and `Sec-Fetch-Site` are checked on every request and WebSocket, the page cannot be
  framed and runs under a strict CSP. Other web sites, also through DNS rebinding, reach nothing.
- The camera's CSRF guard stays in force: `X-CCTV-Request` is passed on when the page sent it and never added.
- It passes on only a short list of requests (status, settings of the picture and name, clock, calibration, restart, PTZ).
  Network, Wi-Fi, password, SSH, backup, restore, events and the internet switch are only on the camera's own page (or on
  none). Only JSON and JPEG come back from the camera to the browser.
- The camera is chosen on the command line, its address is looked up once and must be on the local network; the login goes
  there and nowhere else (no redirects, no change from the page).
- **Talking needs a camera password** (and the gateway needs the same one). It ends on release, blur, hidden tab, another
  view, after 10 s without sound and after 5 minutes.
- Programs (no browser) use `Authorization: Bearer <key>`.
- MJPEG: at most 2 pictures per second and 4 viewers; whoever asks within 0.4 s gets the same picture (one producer).

The live view says so when the picture stops moving; *Stills* asks for one picture per second.

## On-camera package (`webapp/on_camera/out/`)

- `cctv-mediad` (`128,088 B`), `onvifd-v09` (`351,168 B`), `rootfs-webtest.sq` (`1,417,216 B`, +65,536 B over v0.8)
- `MD5SUMS`, `SHA256SUMS`

```bash
bash /mnt/c/cctv-1/webapp/on_camera/build_and_test.sh
bash /mnt/c/cctv-1/webapp/on_camera/build_ramtest_rootfs.sh
```

What the scripts run, with the results of the last run, is in `on_camera/INTEGRATION.md` section 5. It includes the v0.8 page
suites (`sdimage/onvif/tests/ptz/web_check.js`, `integration/web_signal_check.js`) and the existing onvifd suites.

## Tests of the PC companion (loopback only)

```powershell
.venv\Scripts\python -B -m unittest discover -s tests      # 49 tests, OK
node tests\test_ui_gateway.js static\app.js static\index.html      # 69/69
```

`tests/gwtest.py` installs an audit hook that refuses every connection that is not to loopback. **No test contacts a
camera.** The live test of the first delivery (`tests/test_live_camera.py`), which a plain `pytest` ran against
192.168.1.114, has been removed; live checks are done by hand, following `on_camera/INTEGRATION.md` section 7. (It did run
against the camera on 2026-11-29, 14:18:21 to 14:18:39 UTC, in the middle of the capture run3-lit: the first delivery's "no
traffic to the camera during active capture" was wrong, see `PROJECT_REVIEW.md`.)

## Project review

[`PROJECT_REVIEW.md`](PROJECT_REVIEW.md): audit of `C:\cctv-1`, endpoint inventory, recommendations (corrected).

## What changed in the PC companion after the review, and why

| Before | Now |
|---|---|
| any web page in a browser on this PC could use it: it added the camera's CSRF header and its password to every request, WebSockets were open to every site, DNS rebinding worked | key, Host, Origin, CSRF header (class `Guard`) |
| every `/api/...` of the camera was passed on (export with the Wi-Fi key, import, SSH, Wi-Fi, password) | allowlist of requests and fields |
| upstream content types were passed on, so a page could run script in the gateway's origin | JSON and JPEG only, `nosniff`, CSP |
| `POST /api/gateway/target` could point it (and the login) at another host | removed; address fixed, no redirects |
| `--bind 0.0.0.0` without login, printed as "localhost" | refused without `--https`; real address printed |
| push to talk could stay on after release; no limits | held flag, limits, camera password required |
| every P-frame over one RTP packet could be lost; slow viewers got P-frames without key frame; RTP padding played | fixed in `rtsp_bridge.py`, `fmp4.py` |
| a frozen picture stayed LIVE; a still could be hours old when the camera had stopped | stall detection in gateway and page; a still is at most 2.5 s old or refused |
| MJPEG: one request to the camera per frame and viewer | shared, capped |
| camera-supplied text in `innerHTML` unescaped | escaped |
| `internet=` sent on every save (Wi-Fi restart), internet switch, fall/presence buttons | removed |
| VF page posted every field; 33 of 47 settings | only what changed; schema generated from `vf_ctl.h` |
| TLS key in the project folder; password on the command line; unpinned dependencies | per-user directory; `CCTV_PASSWORD`/`--ask-password`; `requirements.txt` with hashes (aiohttp 3.13.5 and cryptography 45, which this PC has, have known vulnerabilities) |
