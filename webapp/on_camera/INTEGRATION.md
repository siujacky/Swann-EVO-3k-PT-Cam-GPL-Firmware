# On-Camera Web UI v0.9 + `cctv-mediad` Integration Guide

This package (`webapp/on_camera/`) adds live video, sound, talk, PTZ presets, snapshots and the vf settings to the
camera's own web page: a patch for `onvifd`, a new page (`index_v09.html`), a companion daemon (`cctv-mediad`) and its
init script (`S99mediad`), for the Swann SWIFI-SE3KPT on **cctv-sd v0.8+** (and for `sdimage/vf`).

It is staged outside `sdimage/` and changes nothing there. **Revision 2 (2026-11-29)**: reworked after a review; what
changed and why is in [section 8](#8-what-changed-after-the-review-and-why). Nothing of it has run on the camera yet.

The camera watches over a person at home: its microphone and speaker are the most sensitive part of this package.
Section 3 says who can reach them.

---

## 1. Architecture: why two daemons

```
Browser (LAN)
  |-- HTTP :80   --> /usr/sbin/onvifd (single-threaded, feeds /dev/watchdog0)
  |                  |-- page (index_v09.html, embedded)
  |                  |-- every v0.8 REST API, ONVIF service and the setup page, unchanged
  |                  `-- new: GET/POST /api/ptz/presets, POST /api/ptz (set_home, abs, rel), GET /api/media/token,
  |                           GET /api/snapshot.jpg (VFR1 ring), GET /api/vf/status, GET/POST /api/vf/config,
  |                           setting "mediad" (POST /api/config mediad=0|1), ONVIF GetSnapshotUri (vf boots only)
  |
  `-- WS :8081   --> /usr/sbin/cctv-mediad (single-threaded poll(), static ARMv7, user nobody)
                     |-- WS /ws/video?stream=sd|hd   fMP4 for MSE  <-- RTSP 127.0.0.1:554 (one session per quality)
                     |-- WS /ws/audio                PCMU 8 kHz    <-- RTSP, the audio track only
                     |-- WS /ws/talk                 PCMU 8 kHz    --> RTSP audioback (one talker at a time)
                     `-- GET /health                 {"ok":true}; details only for 127.x
```

- **Watchdog**: `onvifd` feeds the hardware watchdog from its main loop. Long-lived streams are therefore in a process
  of their own; `onvifd` only hands out tokens. Its new replies are bounded (snapshot: at most 256 KB, 5 per second,
  1.5 s of sending).
- **Kernel**: Linux 5.10.130 without `eventfd`, `timerfd`, IPv6, seccomp. Only `poll()` and `CLOCK_MONOTONIC` are used.
- **Vendor TCP 8686 (`SWSW`)** stays on loopback (`bindlocal.so`); talk uses the standard RTSP `audioback`.
- **Upstream login**: open RTSP (v0.8) and Digest (`vf-rtspd`), with the password of `camera.conf`.

Messages from `cctv-mediad` to the page (JSON text frames): `info {codec,width,height}` (before every init segment),
`status {live,retry_s}` (the upstream does not answer / answers again), `level {dbfs}`, `ready`, `stats`,
`error {code,error}` (then the socket is closed: `busy` with close code 4009, `idle`, `limit`, `talk`, `no_audio`, `no_video`).

---

## 2. Files, sizes, flash and RAM

| File | Size | Notes |
|---|---|---|
| `out/cctv-mediad` | `128,088 B` | ARMv7 static, Zig 0.17.1 `-Os -Wall -Wextra -Werror`, 0 warnings |
| `out/onvifd-v09` | `351,168 B` | with `index_v09.html` (`97,745 B`) embedded; v0.8: `307,184 B` |
| `S99mediad` | `2,492 B` | supervisor; `stop` really stops; not in the setup hotspot, not with `mediad=0` |
| `onvifd-nonvendor-api.diff` | `41,246 B` | 0 fuzz, 0 offset on v0.8 `onvifd.c` (md5 `00c1cfb80cce259418f34ca03be6bfea`); adds `vf_rules.h`; combines with `sdimage/vf/onvifd/onvifd-vf-health.diff` in both orders (same result) |
| `out/rootfs-webtest.sq` | `1,417,216 B` | RAM test only; differs from `sdimage/release/v0.8/rootfs.sq` in exactly four files (checked by the build); reproducible |

**Flash** (2 MiB = 2,097,152 B for the rootfs): v0.8 `1,351,680 B`, with this package `1,417,216 B` (**+65,536 B**,
`679,936 B` free).

**RAM** (bounds from the code; the real figures are a RAM-test item, nothing has been measured on the camera):

- All access units alive (being assembled, held back, queued for slow viewers): **4 MiB** (`AU_POOL_MAX`), briefly one
  access unit (at most 1.06 MiB) more. Over the limit the viewer with the most queued data skips to the next keyframe.
- 3 upstream receive buffers of 128 KiB, 12 connections with 8 KiB each, at most 600 small queue headers per viewer
  (below 2 MiB for ten stalled viewers). **Worst case about 8 MiB of heap**; a normal viewer needs a few hundred KiB.
- Kernel: `SO_SNDBUF` 128 KiB per connection (the kernel doubles it): at most 3 MiB for 12 stalled connections.
- No connection to the RTSP server while nobody watches (3 s grace).
- Logs: `svlogd` `s32768 n1` = **64 KiB** in `/var/log/mediad` (current + one rotated file).

### Checksums (`out/MD5SUMS`, `out/SHA256SUMS`)

| File | MD5 | SHA-256 |
|---|---|---|
| `cctv-mediad` | `61d8278685062580d761ebe529b82837` | `3bea12eb742cd45fbd234688acb78736c7558f40dda400068eafe1fb736c0543` |
| `onvifd-v09` | `689be13ed9f0f51e3c8a85011910c281` | `bf11e6ca6e5227711a1968a38839c52f5b84f2f8f95ae68d4cb729a6a79a4f4d` |
| `rootfs-webtest.sq` | `31244604ecbd03357f334d703394144a` | `8ea5ba176bfab848caa690366c07e354c26d9ddd71142299040f0647b4432fc9` |

---

## 3. Security model

**What this package cannot protect**: the camera's own RTSP server on port 554. On v0.8 (vendor app) it has no login,
whatever the camera password is: anyone on this network can watch, listen and play sound there (SECURITY.md D2).
Browsers cannot speak RTSP, so web pages could not reach it; `cctv-mediad` is the first thing a web page can talk to.
Everything below is about not letting it become that bridge.

### 3.1 Who can open a WebSocket on :8081

All of these must hold, also when no camera password is set:

1. **Host** is the camera itself: an IPv4 address, `localhost`, a name without dots, `<name>.local`, or the host of
   `web_origin` (DNS rebinding needs a name with dots that is not one of these).
2. **Origin** is present and is the page of that same host, or exactly `web_origin`. Pages of other sites, `null` and
   requests without Origin are refused (403).
3. A **token** from `GET /api/media/token` (which asks for the camera login when there is a password): HMAC-SHA1 with
   the 32-byte secret in `/run/cctv-media.secret` (0600), for **one purpose** (video, audio or talk), at most **60 s**
   old on the monotonic clock, **usable once**. It travels in `Sec-WebSocket-Protocol: cctv1, <token>`, so it is in no
   URL, history or log. Wrong, old or used: 401.
4. `camera.conf` and the secret can be read. Unreadable or missing: 503 (fail closed, as `vf-rtspd`).
5. **`/ws/talk` only if the owner has set a camera password**; without one there is no talk token and the answer is
   403. Listening and video without a password work only from the camera's own page (rules 1 to 3).

`/health` says only `{"ok":true}` to the LAN and sends no CORS header.

### 3.2 Requests to onvifd (with the patch)

- **GET**: the Host must be one of the camera's own names (same list as above), or there is none. So a rebound name
  gets no page, no token, no snapshot and no settings export.
- **POST with an Origin header** (every browser sends it): Host must be own and Origin must be that host's page (or
  `web_origin`); otherwise 403. This includes **ONVIF SOAP**, which the X-CCTV-Request rule does not cover: without a
  password a web page could reboot or turn the camera with a `text/plain` POST (that was so in v0.8).
- **POST without Origin** (programs: NVR, Home Assistant, the fall sensor) is not affected by Host or Origin, whatever
  name they use: fall events must never be lost to this rule. `/api/*` still needs `X-CCTV-Request: 1`.
- `POST /api/config` with a key it does not know answers **400** and changes nothing (it used to answer `ok`).
- `web_origin` (for an HTTPS proxy, e.g. `web_origin=https://cam.example.org`) can only be written by hand into
  `camera.conf`, never over the API or by a restore.
- Setup mode (hotspot) is unchanged.

### 3.3 The privacy switch

- Page: Settings > Camera > *Live media in the browser*. API: `POST /api/config mediad=0` (or `1`).
- `mediad=0` is stored in `camera.conf`; the daemon ends itself within a second (every session with it), `S99mediad`
  keeps it stopped, `/api/media/token` says `"enabled":false` and the page shows that live media is off.
- The key is `mediad`, not `media`: `media=` selects the media stack at boot (`sdimage/vf/init/vf-media-mode`).
- A settings restore never turns live media on, and `media=` and `web_origin` of this camera stay as they are whatever the
  backup says (both are set by hand only).
- `/etc/init.d/S99mediad stop` ends the daemon and its supervisor until `start`.

### 3.4 Sessions

- A changed, set or removed password ends every session at once (about 1 s). The secret survives a restart of `onvifd`,
  so that an onvifd restart interrupts nobody.
- One talker at a time. Talk ends after **10 s without sound** and after **5 minutes** in any case, with RTSP
  `TEARDOWN`. The page ends it when the button is released (also during the microphone prompt), on blur, when the tab
  is hidden, on another view and when the page is left.
- At most 12 connections, 10 WebSockets, 6 per address, 6 viewers per stream. A connection that has not sent its request
  after 5 s is closed; so is a WebSocket that answers no ping for 30 s or takes no data for 20 s.

### 3.5 The process

`cctv-mediad -u 65534` (nobody): after `bind()` it gives up root, all capabilities but `CAP_DAC_READ_SEARCH` (to keep
reading `camera.conf`, which is 0600), and the right to start programs (`RLIMIT_NPROC 0`) or write files
(`RLIMIT_FSIZE 0`, `NO_NEW_PRIVS`). If any of this fails it does not run.

### 3.6 Talking from the browser needs a secure page

Browsers give the microphone only to `https://` and `http://localhost` pages. Video, listening, PTZ and settings work on
`http://<camera>/`. For talking:

1. the PC companion on the same computer (`webapp/README.md`), or
2. an HTTPS reverse proxy with a certificate the browser trusts (`/` to `:80`, `/ws/` to `:8081`; set `web_origin`).

(The camera's SSH server is built without forwarding, so an SSH tunnel is not an option.)

Do not tell the browser to treat the camera's plain-http address as secure: whoever answers at that address later (the
address comes from DHCP) would inherit the microphone permission.

---

## 4. Compatibility with `sdimage/vf`

`build_and_test.sh` checks on every run that `onvifd-nonvendor-api.diff` applies with 0 fuzz and 0 offset, that it
combines with `sdimage/vf/onvifd/onvifd-vf-health.diff` in both orders with the same result, and that the combination
builds without warnings.

- `vf_rules.h` (in the diff) and `webapp/vf_schema.json` are generated from `sdimage/vf/include/vf_ctl.h` (`gen_vf_rules.sh`,
  all 48 settings). `vf_ctl.h` is still changing: the build says so when they are older than it.
- `GET /api/vf/config` returns `values` (what `vf.conf` sets) and `defaults`. `POST` writes only the settings it was sent,
  keeps every other line of `vf.conf`, validates type, range and choice, and writes `vf.conf` and `/run/vf/capture.conf`.
  The page shows defaults as such and sends only what the user changed.
- `/api/snapshot.jpg` and ONVIF `GetSnapshotUri` / the `SnapshotUri` capability exist only while
  `/run/vf/ring/snap.jpg` does, and a picture is sent only if it is at most 5 s old and the writer's heartbeat at most 3 s: a
  capture that died or hangs leaves the ring behind, and an old picture of the room must not pass for the present. Audio
  outputs are not advertised (no profile has them).
- If the stream has no audio track (vf today), *Listen* says so instead of pulling video. An **audio-only RTSP session on
  the vendor server has not been tried on the camera**; if it brings no sound, the daemon falls back to both tracks
  (RAM-test item).

---

## 5. Build and verification

In WSL (`Ubuntu-24.04`; gcc, Zig in `~/cctv-zig`, `qemu-user-static`, squashfs-tools, python3; node or Windows' node.exe):

```bash
bash /mnt/c/cctv-1/webapp/on_camera/build_and_test.sh          # about 20 minutes; QUICK=1: without the onvifd suites
bash /mnt/c/cctv-1/webapp/on_camera/build_ramtest_rootfs.sh    # refuses binaries that build_and_test.sh did not test
wsl -d Ubuntu-24.04 -u root -e bash /mnt/c/cctv-1/webapp/on_camera/test_drop_root.sh /mnt/c/cctv-1/webapp/on_camera/out/cctv-mediad
```

Everything runs in private namespaces or on loopback; nothing contacts the camera. Each run has its own work directory.

| Test | Result of 2026-11-29 |
|---|---|
| builds (native ASan/UBSan, ARMv7 static) | 0 warnings, no `eventfd`/`timerfd` |
| `test_onvifd_patch.c` (ASan/UBSan), alone and together with the vf diff; `test_vf_health.c` on the combination; `ssh_keys` on the patched source | 130 checks, 0 failures, both times; 32 checks, 0 failed; all passed |
| `test_cctv_mediad.py`: native ASan/UBSan and ARM under qemu | 428/428 (214 per build) |
| `test_s99mediad.sh` with the camera's own BusyBox | 17/17 |
| `test_together.sh`: onvifd-v09 and cctv-mediad (both ARM) | 29/29 |
| `test_ui_v09.js`: the page's script | 95/95 |
| v0.8 page suites `web_check.js`, `web_signal_check.js` on `index_v09.html` | 5/5, 10/10 |
| `test_drop_root.sh` (root, native and ARM) | 26/26 (13 per build) |
| existing onvifd suites on `onvifd-v09`: integration, http_stall, ptz, gpio_min, wpactl_min | 265/265, 5/5, 96/96, 43/43, 14/14 |
| real Chrome (headless) with the real ARM daemons | 17/17 (live view, listen, talk refused / allowed, stall and recovery, the switch, password, other web sites), and 3 minutes: 3606 pictures in real time, 4 dropped, no reconnect |

Recordings in `sdimage/tests` are streamed with fragmented NALs (1392 and 1400 B) and every picture is compared byte by
byte. All recordings are 960x720: **HD key-frame sizes on the camera are unknown** (the daemon takes up to 1 MiB per
picture).

---

## 6. Merging into `sdimage/` (when ready)

Only when no `sdimage/vf` work or capture is running. Dry run first: a failed hunk must not leave a half-patched
daemon that feeds the watchdog.

1. ```bash
   cp -r /mnt/c/cctv-1/sdimage/onvif /tmp/onvif-before                       # a way back
   patch -p1 --fuzz=0 --dry-run -d /mnt/c/cctv-1 < /mnt/c/cctv-1/webapp/on_camera/onvifd-nonvendor-api.diff
   # only if every hunk succeeds, without fuzz:
   patch -p1 --fuzz=0 -d /mnt/c/cctv-1 < /mnt/c/cctv-1/webapp/on_camera/onvifd-nonvendor-api.diff
   ```
   (and `sdimage/vf/onvifd/onvifd-vf-health.diff` the same way, before or after, if vf is merged too). If `vf_ctl.h` has
   changed since: `gen_vf_rules.sh h > sdimage/onvif/vf_rules.h`.
2. Copy `index_v09.html` to `sdimage/onvif/web/index.html`, run `embed.py` and the onvifd build.
3. Copy `cctv_mediad.c` next to `onvifd.c` (it needs `cctv_crypto.c`) and `S99mediad` to
   `sdimage/overlay/etc/init.d/` (0755); install `/usr/sbin/cctv-mediad` in `sdimage/build.sh`.
4. **Before any RAM test**: `run_onvifd_suites.sh <the merged onvifd>` (integration, http_stall, ptz, gpio_min, wpactl_min)
   and the other suites of `sdimage/onvif/tests`, then `sdimage/audit.sh`.

---

## 7. RAM test (before ever flashing)

> Never flash `rootfs-webtest.sq`. Read all of this section before starting, and `sdimage/V08_RAMTEST.md` for the
> procedure it builds on.

**Rules for the whole test** (from `sdimage/V08_RAMTEST.md`):

- The watchdog is **not armed** in a testboot: a reboot or crash that hangs stays hung. If the camera is not back within
  2 minutes, type `reset` on COM52 (U-Boot) or power-cycle it (2026-11-28: about 8 minutes stuck until `reset`).
- `/mnt/persist` is the **real settings partition**: never hold the reset button 10 s, never submit the setup page.
  A RAM test does write there: Home, presets, name, password, `mediad` and the vf settings **survive it**.
- Never run `enable_sensor` by hand while the video app runs: it stops the sensor clock under the live ISP.
- Never write `5 ...` to `/dev/stepper0|1` (it replaces the calibrated limits).
- The camera is the **live fall monitor**. Keep another way of watching while the test runs (plan about 3 hours with
  the soak), and tell the family. Talk tests play into the room: somebody must be with her.
- No other session may use the camera or COM52, and no capture (`sdimage/xmtrace`, `sdimage/vf`) may be running.

**Before**: write down (from the page and `GET /api/ptz/presets` / `camera.conf`) Home, the eight presets, whether a
password is set, tracking/highlight and the calibration state; download a settings backup.

1. **Stage** `rootfs-webtest.sq` from a maintenance boot (V08_RAMTEST section 0; serve a folder that holds only this file):
   ```powershell
   python -E -P tools\sd_boot.py stage --url http://<PC_IP>:8765/rootfs-webtest.sq --md5 31244604ecbd03357f334d703394144a --name webtest.sq
   ```
2. **RAM boot** (the rootfs runs from RAM; the settings partition is the real one):
   ```powershell
   python -E -P tools\sd_boot.py reboot-catch
   python -E -P tools\sd_boot.py testboot --from-sd --name webtest.sq
   ```
3. **Console**: `cctv-sd v0.8+web09-RAMTEST`, `[sd] cctv-mediad started`, `[sd] onvifd started`. Then
   - `ps` shows `cctv-mediad` as user 65534; `grep Cap /proc/$(pidof cctv-mediad)/status` -> `CapEff 0000000000000004`.
   - `MemAvailable` before, with 1 SD viewer, with 1 HD viewer, with 6 viewers; RSS of `cctv-mediad` each time.
   - CPU of `cctv-mediad` with 1 SD and 1 HD viewer (`top -b -n 3`).
   - `wget -qO- http://127.0.0.1:8081/health` (on the camera: the details; from the PC only `{"ok":true}`).
4. **Page** `http://192.168.1.114/`:
   - SD and HD play without artefacts **while somebody moves in the picture** (big P-frames); note the HD key-frame size
     (`/health` on the camera) and the delay.
   - *Listen* plays sound (is it an audio-only RTSP session, or the fallback? `/var/log/mediad/current`).
   - Without a password, *Hold to Talk* must be refused. To try it with one, the page must be a secure one: for this test
     only, relay `127.0.0.1:8080` and `127.0.0.1:8081` of the PC to the camera's 80 and 8081 (for example with `netsh
     interface portproxy`; remove it afterwards) and open `http://localhost:8080/`. Set a password, talk: clear sound,
     speaker quiet after release (`TEARDOWN` in the log). Remove the password afterwards if there was none before.
   - Set the password while a viewer is open: the picture ends at once and comes back after the login.
   - Settings > Camera > *Live media in the browser* off: the page says so, `pidof cctv-mediad` is empty, port 8081 is
     closed; on again.
   - Unplug the router's Wi-Fi for a minute: the page must never show a frozen picture as LIVE.
   - Restart the video (toggle detection boxes): the page recovers by itself.
   - Another web site must not reach it: in a page of another origin, `new WebSocket('ws://192.168.1.114:8081/ws/audio')` fails.
   - Pan/tilt, presets and absolute moves (do **not** save Home or presets unless you restore them, see below).
   - `python -I sdimage\v08_check.py --host 192.168.1.114`: no v0.8 regression.
   - Soak: one viewer for two hours; RSS constant, no restart in the log, `onvifd` and the watchdog feed unaffected.
5. **Restore** what was written down: Home, presets, password, tracking/highlight, `mediad`; check them on the page.
6. **End**: `reboot` (or a power cycle) returns to the flashed v0.8 rootfs. If it is not back within 2 minutes: `reset` on
   COM52 or a power cycle. Check the live view, the fall sensor's event and the NVR.

---

## 8. What changed after the review, and why

The first delivery was reviewed on 2026-11-29 by four independent reviews (security, robustness, correctness,
gateway/UI). Every confirmed finding was re-verified in the code and fixed, unless it says otherwise.

| Area | Before | Now | Why |
|---|---|---|---|
| WebSocket access | any Origin, any Host; without a password no token | Host + Origin + single-use 60 s purpose token, always; `/ws/talk` only with a camera password | any web page opened at home could listen to the room and speak into it |
| Settings unreadable | treated as "no password" | refused (503) | a read error must not open the microphone |
| Token | reusable for 120 s, in the URL, wall clock, same for all | see 3.1 | it ended up in histories and logs; a clock step revived it |
| `/health` | public, readable by every site | `{"ok":true}`, no CORS | told any site when the family is watching or talking |
| Connections | 10 silent ones locked everybody out for ever | deadlines, pings, limits per address, reserved slots | also for phones that leave the Wi-Fi |
| Privilege | root | nobody, one read capability, cannot fork or write | it is the one daemon web pages can reach |
| Fragmented pictures | every P-frame over one RTP packet was lost | assembled per access unit; a lost packet drops to the next keyframe | the frames with movement were exactly the ones lost |
| Large pictures, slow viewers | key frames over 255 KiB never arrived; slow viewers got P-frames without their key frame | shared access units up to 1 MiB, per-viewer queue, skip to the next key frame | black HD view; smeared or frozen picture |
| Frozen upstream | shown as LIVE for ever | deadlines (8 s handshake, 5 s media), back-off 2 to 60 s, `status` to the page; the page itself says "No new picture for N s" after 3 s | a frozen picture that looks live is a safety problem |
| Player | old segments before the new init; dead after a media error | new player per `info`, init first, errors and stalls restart it | the view stayed dead with a LIVE badge |
| Timing | duration of the previous gap; init not renewed after a new SPS | exact durations (one picture held back), new `info` + init on SPS/PPS change | jitter; garbled picture after a size change |
| Sound | pulled the whole video stream; RTP padding played as noise; silent in vf | audio-only session (fallback: both tracks), padding removed, "no sound in this stream" | |
| Push to talk | stayed on when released early; second press opened a second microphone | held flag checked after every await and on `ready`; ends on blur, hidden, another view; 5 min limit | the caregiver's microphone kept playing in the room |
| Talk quality | decimated without a filter | low-pass at 3.4 kHz | sibilants folded into the voice |
| Hidden tab, other view | stream kept running; never came back after a drop | stopped; restarted when shown | held slots; a dead view that said "retrying" |
| Build scripts | fixed work directories (two runs deleted each other's); page and onvifd suites claimed, not run | `mktemp`; every suite is run; the image is reproducible and compared with v0.8 | other workflows build here too |
| `media=0` | answered `ok`, did nothing; collided with the boot selector, which a restore could change | `mediad=0/1` (3.3), page switch, unknown keys refused | the owner believed the room was private |
| `S99mediad stop` | daemon came back after 2 s | loops are stopped too | |
| onvifd Host/Origin | no check outside setup mode; SOAP without CSRF guard | 3.2 | DNS rebinding; any page could reboot or turn the camera |
| onvifd restart | dropped every live view | secret kept | |
| Snapshot | could hold `onvifd` 8 s; sent the last picture for ever after the capture had died | bounded (section 1); never older than 5 s | one loop serves PTZ, SSH button, watchdog; an old picture must not look current |
| PTZ rel/abs | `inf`, `nan`, `1e308` accepted | finite and clamped, 64-bit | wrong end stop (undefined behaviour) |
| VF settings | saving one wrote 0 to every unset switch and deleted unknown lines | only what changed, other lines kept, all settings of `vf_ctl.h` | silently switched off detection and the microphone |
| ONVIF | `GetSnapshotUri` answered without a snapshot; audio outputs without profile | fault; not advertised | |
| SPS parser | signed overflow | range-checked | |
| Camera panel | every Save restarted the Wi-Fi (`internet=`); switch to open the internet | not sent, switch removed (LAN only) | recording gaps; owner's policy |
| Fall / presence buttons | one tap cleared a real alarm | removed | |
| Page | 11 time zones, SSH messages, keyboard PTZ, debug details and import checks dropped | v0.8's restored | |
| Docs | Chrome "insecure origin" flag recommended; RAM test "writes nothing"; wrong token, idle, log and RAM figures | corrected | |
| Tests | never read more than one picture; a live test contacted the camera by default | see section 5; the live test is gone | |

Choices made on the safe side: talk needs a camera password; listening and video without one only from the camera's own
page; unreadable settings refuse everybody; a restore never opens live media; the daemon does not run if it cannot give up
root.

**Not fixed here** (outside `webapp/`): the note in `sdimage/vf/spec/run3` that the night step of capture *run3-lit* is
contaminated (2026-11-29 14:18:21 to 14:18:39 UTC, see `PROJECT_REVIEW.md`), and RTSP on port 554 without login (D2).
