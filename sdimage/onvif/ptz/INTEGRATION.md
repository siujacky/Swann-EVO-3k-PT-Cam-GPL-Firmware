# ptz: pan/tilt end-stop calibration in onvifd (roadmap step 2 #5)

onvifd now runs the vendor app's own end-stop calibration, once per boot and on request, as a
non-blocking state machine in its main loop. The vendor app stops calibrating at each of its
starts. Its switch for that is the file `/tmp/booted`, which a small change to `S98tuning`
creates (only when `/usr/sbin/onvifd` is one that calibrates). Every run grinds the + end stops,
so runs are bounded: at most 2 by itself per boot, even when onvifd keeps dying during them, and a
60 s pause between requested runs. Status: built and tested offline (qemu + a fake `motor.ko`).
**Not yet run on the camera.**

| | |
|---|---|
| Files changed (owned) | `sdimage/onvif/onvifd.c`, `sdimage/onvif/web/index.html`, `sdimage/onvif/web_assets.h` (regenerated), `sdimage/onvif/build/onvifd` (rebuilt), `sdimage/onvif/tests/integration/itest.py` |
| New files | `sdimage/onvif/ptz/` (this file, `build_onvifd.sh`, `re/check_vendor.py`, `diffs/*.diff`), `sdimage/onvif/tests/ptz/` (`run.sh`, `ptz_test.py`, `fake_stepper.py`, `mutants.sh`, `s98tuning_check.sh`, `web_check.js`) |
| Integrator must change | `sdimage/overlay/etc/init.d/S98tuning` (required, 1.1 below); `README.md`, `STOCK_AUDIT.md`, `sdimage/audit.sh` (docs / optional, 1.2 to 1.4). `build.sh` and `build_parts.sh`: no change (`build.sh` installs `onvif/build/onvifd` as it is) |

## 0. What the vendor app does, and what switches it off (evidence)

All of this is from the stock binaries (`extract/app/swann_2505ac`, sha256 `56319964…`, and
`extract/data/modules/motor.ko`, sha256 `096b2d82…`). The checker re-derives each fact from the
disassembly and fails if one does not hold. It needs no network and writes nothing:
`wsl -d Ubuntu-24.04 -- python3 -I /mnt/c/cctv-1/sdimage/onvif/ptz/re/check_vendor.py /mnt/c/cctv-1/extract/app/swann_2505ac /mnt/c/cctv-1/extract/data/modules/motor.ko [--dump DIR]`
(result: 24/24 facts hold; `--dump` writes the annotated listings). The app is a stripped ARM-mode
binary that loads its strings PC-relatively; the checker resolves those loads to annotate the code.

**The sequence.** The per-axis function is at 0x17b4c. It takes its values from a table at 0x7aa51c:
1500 µs per step for both axes, T = 896 steps (tilt) and 4096 steps (pan). It writes:

| # | Command | Meaning (motor.ko) |
|---|---|---|
| 1 | `5 0` | no limits |
| 2 | `0 T,1500` | T steps towards +: into the + end stop (the stepper slips there) |
| 3 | wait | `msleep(500)`, then read `pos: N, status: …` (0x178d8: lseek 0, read 128, `strstr "moving"`); repeat while moving (0x17ac4). No timeout |
| 4 | `0 -T/2,1500` | back to the middle (T/2 = `asr #1` of T) |
| 5 | wait | as above |
| 6 | `4` | position := 0 |
| 7 | `5 T` | limits −T/2 … T/2 (tilt ±448, pan ±2048) |

The function 0x17cbc runs it for axis 0 (tilt, `/dev/stepper0`) first and then for axis 1 (pan,
`/dev/stepper1`). Meanwhile the app's busy flag (state+96) makes it refuse its own moves. If
FactoryMode is 0, it then moves to the swann_config `Pan`/`Tilt` degrees (0x21398, PanSpeed). The
stock boot log confirms the order and values: `dev 0 … limits removed`, `dev 0 position reset from 448
to 0`, `dev 0 … [-448, 448]`, then the same for dev 1 with 2048.

**When it runs.** `main` (0x15420) does `access("/tmp/booted", F_OK)`. If the file is missing, the app
waits for a `start_led` process, runs `motor_init`, and calibrates synchronously (0x188bc with r0 = 1
joins the thread). Only after that does the event loop, and with it the video, start. If the file
exists, it goes straight to the event loop; `motor_init` still runs there (0x24b90), so tracking and IR
work. The app's `init_normal_mode` writes the file on its first start: it logs "Device is cold booted."
and calls ops[44]("echo 123 > /tmp/booted"). ops[44] is 0x429a8, which sends the command line to
**cmd_exe on TCP 127.0.0.1:9958**. If the connection fails it returns −1, and it has no local
fallback. cctv-sd removed cmd_exe, so the file was never written. **That is why the app re-calibrated
at every start** (each tz, label or tracking change). On a later start it would log "Device is warm
booted." instead.

The program uses the `/tmp/booted` strings in exactly three places: `main` (access),
`init_normal_mode` (access and the echo), and a factory-reset handler (`rm -rf /tmp/booted`).

**What does not switch it off.** I checked the two candidates the audit named, and neither works:
- `MotorActive` (swann_config key 66, default 0) appears only in the REST `/API10/getPTInfo` reply
  (0x210ec), filled from `motor_read_status(pan).moving`. It is a status field, not a switch.
- The dev.ini motor keys (`motorTest` 23, `motorVertical/HorizontalSpeed` 31/32,
  `motorVertical/HorizontalStep` 33/34) are read only by the motor test threads (0x17db4 and 0x18154;
  `motorTest=1` starts an endless back-and-forth test, so never set it). `motorMin/Max/Step/Speed` are
  never read. The calibration takes its values from the static table only.

Other calibration triggers exist only on unused paths: REST `/API10/resetPTPosition` (0x1fe40; REST 85
does not run), and the cloud command `ptzCalibration` (its handler 0x46c30 is an empty stub).

**motor.ko** (stepper_write and stepper_read, disassembled; the fake used by the tests follows this):
- A read returns `pos: %ld, status: moving|idle, limits: [%ld, %ld]`, where the limits are **min, max**.
  With no limits it shows `[-2147483648, 2147483647]`.
- `0 n[,us]` and `2 n[,us]` are relative moves, clamped to the limits; a given period µs (at least 500)
  is kept. The busy test for `0` compares the command byte with 0 and so never fires: **`0` moves
  exactly like `2`**. onvifd uses `2`, the code its other moves use and the documented "new move,
  overrides".
- `1 p[,us]` returns EBUSY while the motor moves. `3` stops. `4` sets the position to 0. `5 0` removes
  the limits. `5 T` returns EINVAL if the position is outside ±T/2.
- Each read and write sleeps 10 ms first. One kthread steps both motors: a move of one motor runs to its
  end before the other steps (dev 0 first). A step takes `usleep_range(d, d+100)`; the default d is
  1200 µs. The coils are switched off after each move.

The open replacement module `sdimage/kmod/src/motor.c` (another component, decoded independently)
documents the same interface in its header: `limits: [<min>, <max>]`, `0` = `2`, `5 T` EINVAL outside
±T/2, one thread (motor 0's move, then motor 1's), 10 ms per read or write. So the calibration
needs no change if that module replaces the stock one. This comes from reading its source; I did
not run it.

Two corrections to `STOCK_AUDIT.md` follow from this (diff 1.3): it says `limits: [max, min]` (it is
min, max), and it says `0` has a busy error (it never fires).

**A latent bug in the shipped v0.7 onvifd, fixed here.** `axis_range()` computed `max - min` in a
32-bit `long`. With no module limits (before or during any calibration), `INT_MAX - INT_MIN`
overflowed to −1 and passed the sanity check. A continuous move then asked for `2 2147483647,…`,
which only the 10 s PTZ timeout would stop. An AbsoluteMove to an edge asked for the same and has
no timeout. Both were seen with the shipped binary. The span is now 64-bit, and an axis without
limits gets a conservative window around its current zero: half its range for tilt (±448 steps)
and ±1000 steps for pan. A first version of this change used ±1000 for both, which lets tilt run up
to 552 steps past a stop even when its zero is the middle. Pan stays at ±1000 rather than its half
range (±2048): without limits the zero may sit anywhere (the power-on position, or a zero lost in an
aborted run), and a wider window would double the worst case when it sits at a stop. The `nolimits`
scenario shows the bug: it FAILS on the shipped binary (section 2).

In v0.7 the module has no limits during the first ~12 s after each vendor app start, while the app
calibrates. An ONVIF AbsoluteMove or an arrow press in that window would have hit this bug. Because
the app's calibration wait has no timeout and `main` joins that thread, it would probably also have
held back the app's video start until something else stopped the motor (inferred from the code, not
tried). With this change that window is gone (no app calibration) and the bug is fixed.

## 1. Changes to files I do not own (unified diffs against their current content)

### 1.1 `sdimage/overlay/etc/init.d/S98tuning` (required)

Against the current file (sha256 `5a6f657265e7b506a44d64dca940a5e450fbf48797722039543b3271bf82bdd1`,
the version with the `cmp -s` watermark logic). The hunks do not touch the watermark part.
`patch -p1 --dry-run` from `C:\cctv-1` succeeds. After applying, run
`wsl -d Ubuntu-24.04 -- bash /mnt/c/cctv-1/sdimage/onvif/tests/ptz/s98tuning_check.sh`: it runs the
script with the image's own BusyBox under qemu, with the new onvifd, the v0.7 onvifd and none in
`/usr/sbin`, and must report 12/12. Today's file gets 4/12; the first version of this diff (without
the onvifd check) gets 9/12.

```diff
--- a/sdimage/overlay/etc/init.d/S98tuning
+++ b/sdimage/overlay/etc/init.d/S98tuning
@@ -5,6 +5,12 @@
 #    contents (and none of the vendor's debug/factory keys) can reach the app.
 #    stock live view: 960x720 @ 384 kbit/s, QP 49-51  ->  1536 kbit/s, QP 22-40
 #  - tracking / highlight (detection boxes in the video) come from camera.conf.
+#  - pan/tilt end-stop calibration: the vendor app runs it at each of its starts unless
+#    /tmp/booted exists then (its main(): access("/tmp/booted"); it would create the file
+#    itself, through the removed cmd_exe). onvifd calibrates once per boot instead
+#    (camera.conf ptz_calibrate=auto, the default); ptz_calibrate=app gives it back to the app.
+#    Only an onvifd that calibrates gets the job - it names its state file /tmp/cctv_ptz_cal;
+#    with an older one (v0.7) the app keeps calibrating, as before.
 CONF=/mnt/persist/cctv/camera.conf
 APPCFG=/mnt/config/swann_config.dat
 
@@ -40,6 +46,11 @@
       fi
     done
     sed -i 's/"Live Video Quality":[0-9]/"Live Video Quality":2/' $APPCFG 2>/dev/null
+    pc=$(sed -n 's/^ptz_calibrate=\([a-z]*\)$/\1/p' "$CONF" 2>/dev/null | sed -n '$p')
+    if [ "$pc" = app ]; then :
+    elif grep -q cctv_ptz_cal /usr/sbin/onvifd 2>/dev/null; then echo 123 > /tmp/booted
+    else pc="app (this onvifd does not calibrate)"
+    fi
     tr=$(conf_get tracking)
     hl=$(conf_get highlight)
     [ -n "$tr" ] && sed -i "s/\"Motion Tracking\":[0-9]/\"Motion Tracking\":$tr/" $APPCFG
@@ -48,7 +59,7 @@
     # onvifd only stores letters, digits, space and . - _ : # ( ) here, so it is sed/JSON safe.
     lb=$(sed -n 's/^label=\([A-Za-z0-9 ._:#()-]*\)$/\1/p' "$CONF" 2>/dev/null | sed -n '$p')
     [ -n "$lb" ] && sed -i "s/\"Name\":\"[^\"]*\"/\"Name\":\"$lb\"/" $APPCFG
-    echo "[sd] tuning applied (tracking=${tr:-default} highlight=${hl:-default})"
+    echo "[sd] tuning applied (tracking=${tr:-default} highlight=${hl:-default} ptz_calibrate=${pc:-auto})"
     ;;
 esac
 exit 0
```

**The order no longer matters.** The first version of this change created `/tmp/booted` whenever
`ptz_calibrate` was not `app`. With an onvifd that cannot calibrate (v0.7 copied in for debugging,
a downgrade, a mixed build), nobody would then calibrate, the module would have no limits, and v0.7's
`axis_range()` overflow (section 0) would send `2 2147483647,…`. Now `S98tuning` creates the file only
when `/usr/sbin/onvifd` contains the name of the new state file, `cctv_ptz_cal`. The v0.7 binary does
not contain it (checked: `grep -c` gives 0; the new binary gives 1). Otherwise the vendor app calibrates
at each of its starts, as in v0.7, and the boot line says `ptz_calibrate=app (this onvifd does not
calibrate)`. The `grep` applet is in the image's BusyBox, and `s98tuning_check.sh` runs that BusyBox's
`grep` on both real binaries. onvifd.c has a comment on `CAL_STATE`: S98tuning depends on the name.
If the name ever changes without S98tuning, the result is the safe side: the app calibrates and
onvifd stays passive.

`S98tuning` runs before `S99camera`, so the file exists before the app's first start. `/tmp` is
tmpfs (`inittab`: `mount -t tmpfs tmpfs /tmp`), so the file never outlives a boot. The content `123`
mirrors what the app itself would write; the app only checks that the file exists. The new onvifd is
safe without this change: with no `/tmp/booted` it does not calibrate at start and logs
`ptz: not at start: the vendor app calibrates at its start (/tmp/booted is missing)`.

### 1.2 `README.md` (docs; against sha256 `caba571a2b0a19f0d49606d2f6ad67a74681fdef7c6016b6cb7839cdec7114f8`)

```diff
--- a/README.md
+++ b/README.md
@@ -51,8 +51,20 @@
 API cannot start the hotspot or a factory reset either; that needs someone at the camera.
 
 - **Pan/tilt**: ONVIF ContinuousMove (10 s safety timeout), Stop, AbsoluteMove, RelativeMove, GetStatus,
-  Home, 8 presets; range pan ±2048 / tilt ±448 steps (the vendor app calibrates against the end stops
-  each time it starts). Wrong direction? "Invert pan/tilt" on the web page.
+  Home, 8 presets; range pan ±2048 / tilt ±448 steps. Calibrated against the end stops once per boot by
+  onvifd (the vendor app's own sequence: tilt, then pan, each into its + end stop and back to the middle,
+  about 15 s; then to the home position), and with "Calibrate Pan/Tilt" on the web page or
+  `POST /api/ptz/calibrate` (afterwards back to the view from before). Meanwhile arrow, continuous and relative
+  moves are refused; Home, presets and absolute moves wait for the end. Each run grinds the + end stops, so they
+  are bounded: by itself onvifd runs it at most twice per boot (a second time only if the first failed or
+  onvifd died during it; counted in `/tmp/cctv_ptz_cal`, so an onvifd crash loop cannot repeat it), and a
+  requested run waits 60 s after the end of the one before (429). Until an axis is calibrated (after a failed
+  or aborted run) it has no soft limits: the web page says "not calibrated", and onvifd's own moves stay within
+  ±448 (tilt) / ±1000 (pan) steps of the axis' zero (its power-on position, or the zero of an earlier
+  calibration). The vendor app no longer calibrates
+  (it did at each of its starts; `S98tuning` creates `/tmp/booted`, which it checks, but only when
+  `/usr/sbin/onvifd` is one that calibrates); camera.conf
+  `ptz_calibrate=app` gives the calibration back to it. Wrong direction? "Invert pan/tilt" on the web page.
 - **AI detections (side channel)**: ONVIF PullPoint events — `tns1:RuleEngine/CellMotionDetector/Motion`,
   `…/MyRuleDetector/PeopleDetect`, `…/DogCatDetect`, `…/VehicleDetect`, `tns1:AudioAnalytics/Audio/DetectedSound`
   (10 s hold). Source: the vendor app's NPU detections (`EVENT - HumanDetection` etc. in its log).
@@ -93,7 +105,10 @@
 
 `camera.conf` keys: `name`, `tz` (e.g. `CST6CDT,M3.2.0,M11.1.0`), `tracking`, `highlight`, `pan_invert`,
 `tilt_invert`, `led`, `net_mode` (`dhcp`|`static`) with `ip`, `mask`, `gw`, `dns`, `ntp`, `internet` (default 0),
-`admin_user`, `admin_pass`, `home`, `preset1..8`, `ssh` (default 0). `wpa.conf` holds the Wi-Fi network as a PBKDF2
+`admin_user`, `admin_pass`, `home`, `preset1..8`, `ssh` (default 0), `ptz_calibrate` (`auto` = default: onvifd
+calibrates pan/tilt once per boot; `app`: the vendor app does, at each of its starts; `off`: nobody at boot, so
+pan/tilt have no soft limits until a run is requested - for diagnosis only; each takes effect at the next boot).
+`wpa.conf` holds the Wi-Fi network as a PBKDF2
 PSK (never the typed password). `ssh/` holds the SSH keys (see "SSH"). Backup / restore: "Download settings backup" /
 "Restore" on the web page (the backup contains the Wi-Fi key, the camera password and the SSH public keys: keep it
 private; it never contains the camera's SSH host key). The backup holds what a restore accepts: each SSH key once, at
@@ -155,7 +170,7 @@
 
 | Endpoint | Purpose |
 |---|---|
-| `GET /api/status` | live state: pan/tilt, toggles, active events, RTSP URL, firmware, name, network mode |
+| `GET /api/status` | live state: pan/tilt, toggles, active events, RTSP URL, firmware, name, network mode, pan/tilt calibration (`calibrating`, `ptz_calibrated`, `ptz_cal`: `state` none/running/ok/failed/aborted, `msg`, `auto_runs`, `retry_in_s` while a second try waits, ...) |
 | `GET /api/config` | all settings (never the passwords) |
 | `GET /api/debug` | diagnostics: memory, Wi-Fi, call-home counters, routes, logs |
 | `GET /api/wifi/scan` | nearby networks (`scanning:true` = ask again in a few seconds) |
@@ -164,7 +179,8 @@
 | `POST /api/config` | any of: `name`, `tz`, `tracking`, `highlight`, `pan_invert`, `tilt_invert`, `led`, `net_mode` + `ip`/`mask`/`gw`/`dns`, `ntp`, `internet`, `admin_user` + `admin_pass`, `clear_auth=1` |
 | `POST /api/wifi` | `ssid`, `password`: tried first, kept only if the camera joins |
 | `POST /api/time` | `epoch` (Unix seconds) |
-| `POST /api/ptz` | `move=left|right|up|down|stop|home`, optional `speed=0..1` |
+| `POST /api/ptz` | `move=left|right|up|down|stop|home`, optional `speed=0..1` (while calibrating: the arrows get 409, `home` waits for the end) |
+| `POST /api/ptz/calibrate` | `action=start` (default) or `abort` (also cancels a waiting second try): the pan/tilt end-stop calibration, about 15 s; progress in `GET /api/status` `ptz_cal`. A start within 60 s of the end of the last run gets 429 with the time left |
 | `POST /api/event` | `type=fall|presence`, `state=1|0`, optional `hold=<seconds>` (default 60) |
 | `POST /api/reboot` | restart |
 | `POST /api/import` | `data=<backup text>` (max 20 KiB): restores and restarts; never turns SSH on (`ssh=1` is kept only while SSH is on) |
@@ -220,7 +236,8 @@
    its modules (`cctv_crypto`, `cctv_auth`, `dhcpd_min`, `dnscap_min`, `mdns_min`, `wpactl_min`, `gpio_min`),
    or `bindlocal.c`.
 2. Compile (in `sdimage\onvif`): `python -I web\embed.py` (pages → `web_assets.h`), then
-   `python -m ziglang cc -target arm-linux-musleabihf -mcpu=cortex_a7 -Os -static -o build\onvifd onvifd.c cctv_crypto.c cctv_auth.c dhcpd_min.c dnscap_min.c mdns_min.c wpactl_min.c gpio_min.c`
+   `python -m ziglang cc -target arm-linux-musleabihf -mcpu=cortex_a7 -Os -static -Wall -Wextra -o build\onvifd onvifd.c cctv_crypto.c cctv_auth.c dhcpd_min.c dnscap_min.c mdns_min.c wpactl_min.c gpio_min.c`
+   (no warnings; in WSL `sdimage/onvif/ptz/build_onvifd.sh [out]` does the same and refuses warnings or a stale `web_assets.h`)
    (shim: `-target arm-linux-musleabi -shared -fPIC -nostdlib -fno-unwind-tables -o build\bindlocal.so bindlocal.c`).
    Tests: each module has `tests\<module>\run.sh`; the whole daemon: `tests\integration\run.sh` (runs the ARM
    binary under qemu in a private network + pid namespace: API, login, setup mode with DHCP/DNS/captive portal, the
@@ -229,8 +246,13 @@
    every process with `/usr/sbin/dropbear` in its command line, which must never reach another test's dropbear.)
    The web server with a client that never reads its page, one that sends its request a byte at a time and a POST
    cut short (camera-sized 16 KiB TCP buffers): `tests\http_stall\run.sh [onvifd]`.
+   The pan/tilt calibration against a fake `motor.ko` (FUSE files with the module's protocol, timing, one stepping
+   thread and mechanical end stops): `tests\ptz\run.sh [onvifd]`; broken variants it must catch:
+   `tests\ptz\mutants.sh`; the `S98tuning` switch with the image's BusyBox: `tests\ptz\s98tuning_check.sh`;
+   the page's pan/tilt line (node, fake DOM): `node tests\ptz\web_check.js web\index.html`.
    Only tests set `CCTV_SSH_CONFIRM_MS` (1000..120000: a shorter SSH
-   turn-on window; no init script sets it, `audit.sh` checks);
+   turn-on window) and `CCTV_PTZ_CAL_GAP_MS` (1000..60000: a shorter pause between pan/tilt calibration runs);
+   no init script sets them, `audit.sh` checks;
    the SSH key rules: `tests\ssh_keys\run.sh` (onvifd's key parser under ASan/UBSan, differential against
    `ssh-keygen -lf` with a few thousand mutated key lines).
 3. BusyBox (only when changing it): `wsl -d Ubuntu-24.04 -- bash /mnt/c/cctv-1/sdimage/busybox/build_busybox.sh`.
```

### 1.3 `STOCK_AUDIT.md` (docs; against sha256 `34db21469299a304b647d0a83f6928665a0faa8ac692ba6f3cd6a3572ca86529`)

Three lines change: the 2.5 table row "Pan/tilt calibration" (the switch is `/tmp/booted`, not `MotorActive`
or dev.ini), the 2.7 `motor.ko` command line (`limits: [min, max]`; the `0` busy test never fires) and roadmap
step 2 #5 (done). The rows are single long lines.

```diff
--- a/STOCK_AUDIT.md
+++ b/STOCK_AUDIT.md
@@ -381,7 +381,7 @@
 | Audio, echo cancelling, talk-back | Mic at 8 kHz through AI. Closed XM VQE (3A, beamforming, de-reverb, EQ, gain, high-pass, sound-source location, VAD, wind noise) plus WebRTC AEC/AECM and NSx. G.711 u-law for RTSP; FDK-AAC for clips and cloud (unused). Speaker through ADEC and AO, with amplifier and volume control. Plays the RTSP back-channel, the prompts and the siren; feeds the yamnet sound classifier ("SDK_AUDIO_VERSION_V3.0.7.34") | The kernel has no ALSA. Our own audio path would need reverse engineering of the `xm_ai`, `xm_ao`, `xm_aio` and `xm_acomm` interfaces (their symbol tables and the sibling SDK's audio headers help); then G.711 plus speexdsp or WebRTC APM (BSD). The app owns the devices, so its audio would have to be switched off, and the vendor sound events would be lost | hard | Keep (1–3 months otherwise) |
 | AI detections (XMCL runtime) | YOLOv8 person/pet and GNN head detection, motion detection, ByteTracker; yamnet sound classes (baby cry, cat, dog, glass breaking, help calling). It writes "EVENT - HumanDetection", PetDetection, CarDetection, SoundDetection, MotionDetection and PirDetection; onvifd turns them into ONVIF events. It draws boxes when "Highlight Detection" is on | No open NPU compiler or runtime exists (the sibling SDK's NPU, CL and SVP libraries are closed too); the XMCL model format is vendor-specific (inferred from the app's XMCL loader strings; the model files were not analysed). CPU-only detection (ncnn, TFLite) on the Cortex-A7 would run far below 2 fps (inferred), and it would need frames that only the app has. Off the camera: Frigate or Home Assistant on the NVR | impractical | Keep (the models are kept by decision) |
 | On-screen display (OSD) | Region overlays (ARGB1555) on both streams: date and time (YYYY-MM-DD, MM/DD/YYYY or DD/MM/YYYY; local time from TZ), the "Name" label, the watermark from `/mnt/data/logo_3k.argb` (the only logo path in the app; the SD copy is probably scaled by `sd_scale_thread`, inferred), and the boxes. FreeType renders the TTF at start | The content is already ours (font file, logo, name, TZ, date format). The engine would need the `xm_region` interface, and attaching regions to the app's encoder channels from outside (probably possible, because region handles live in the kernel, inferred). A simple open alternative: an overlay on the NVR (ffmpeg drawtext, go2rtc) | hard | Keep the engine. Swap the font (2.7) |
-| Pan/tilt calibration | At every start, for each axis: clear the limits ("5 0"), drive into the end stop, wait, drive back to the middle, zero ("4"), set the limits ("5 T"; pan ±2048, tilt ±448). It also has its own PTZ paths (REST, presets, privacy positions; unused here) and tracking moves | onvifd already does all moves itself through `motor.ko`. Port the six-command calibration into onvifd: about 50 lines. The app's own motor start might be stopped with the `MotorActive` key or the dev.ini motor keys (untested, inferred) | easy | Replace later (optional, 1–3 days with tuning). Today two processes write the same device, and the app re-runs the calibration at every restart |
+| Pan/tilt calibration | At every start, for each axis: clear the limits ("5 0"), drive into the end stop, wait, drive back to the middle, zero ("4"), set the limits ("5 T"; pan ±2048, tilt ±448). It also has its own PTZ paths (REST, presets, privacy positions; unused here) and tracking moves | Done: onvifd runs the same sequence once per boot (`sdimage/onvif/ptz/INTEGRATION.md`). The app calibrates only when `/tmp/booted` is missing at its start (`main` 0x15420); it would write the file itself, through `cmd_exe`, which is removed, so in cctv-sd it calibrated at every start. `S98tuning` now creates the file. `MotorActive` (swann_config key 66) is only a "pan moving" field of the REST getPTInfo reply, and the dev.ini motor keys only drive the motor test threads (checked: `sdimage/onvif/ptz/re/check_vendor.py`) | easy | Done (step 2 #5) |
 | IR-cut and day/night | Decides day or night from ISP statistics (no light sensor), with hysteresis counters. On a switch it reloads the day or night tuning file, puts the ISP into colour or black-and-white, and writes "6 1" or "6 0" to `motor.ko`, which drives the IR-cut and the IR LED. Overrides: `/mnt/config/ir_dbg`, `ir_dbg_onoff`, dev.ini `irMode`. It logs to `/mnt/sdcard/data/ir_onoff.log` | The GPIO side is easy, but the image side needs the ISP inside the app; switching only the filter would fight the app. Forcing day, night or auto through its override files is possible (inferred, untested) | impractical | Keep |
 | Auto-tracking | Steers pan/tilt after the people that the AI finds, with ByteTracker IDs. "Motion Tracking" key (a change restarts the app: about 50 s without video). dev.ini speed keys | The motor side is easy, but the box coordinates exist only inside the app (its log has only event names) | hard | Keep |
 | Settings and control interfaces | Reads `swann_config.dat` (JSON, 59 keys), `status.dat`, the cloud-registration file, the vendor credential file, `ver.dat` (absent, optional), flag files, and `/mnt/sdcard/boot/dev.ini` (our curated video-only copy). Loopback services: TCP 2018, TCP 8686 (the "npcnnt" slot protocol), UDP 9954. REST 85 does not run | Writing the files: easy, partly done (`S98tuning`, onvifd). Changing settings live through the 8686 protocol would need reverse engineering | moderate | Keep the current method. Never let the dev.ini keys `enableGodMode`, `enableConsole` and `enableExternalSwannApiAccess` reach the app (the curated copy prevents it) |
@@ -505,7 +505,7 @@
 **`motor.ko`** (11,072 B). Difficulty: easy. Recommendation: keep; later replace it with our own module, or ask for its GPL source.
 - Evidence: sha256 `096b2d823f1838cf…`, identical to stock. modinfo: "Complete async single-kthread dual stepper and IR driver with numeric commands", licence GPL, an ODM developer as author, parameter `pos_limits`. Its debug path points into the ODM's product tree (`custom/kernel_drivers/motor/motor.c`). Boot log: "Initializing driver for 2 motors... Driver loaded successfully" (no `pos_limits` is given, so there are no limits).
 - Role: `/dev/stepper0` is tilt (GPIO 28, 27, 26, 25) and `/dev/stepper1` is pan (GPIO 32, 31, 30, 29), as onvifd uses them. Decoded behaviour: an 8-phase half-step table (1000, 1100, 0100, 0110, 0010, 0011, 0001, 1001). One step per `usleep_range(d, d+100)`, with d = 1200 µs by default and at least 500 µs. The coils are switched off after each move. One kernel thread serves both motors.
-- Write commands (up to 63 bytes, "code arguments"): `0 steps[,us]` relative move (busy error while moving); `2 steps[,us]` relative move that overrides a running one; `1 pos[,us]` absolute move; `3` stop; `4` set the position to 0; `5 total` limits of plus/minus total/2 (0 = no limits); `6 1` IR on (a 100 ms pulse on GPIO 24 moves the IR-cut filter out, then the IR LED on GPIO 20 goes on); `6 0` IR off (GPIO 20 off, then a 100 ms pulse on GPIO 23). A read returns `pos: N, status: moving|idle, limits: [max, min]`.
+- Write commands (up to 63 bytes, "code arguments"): `0 steps[,us]` relative move (the module's busy test for it compares the command byte with 0, so it never fires: `0` moves like `2`); `2 steps[,us]` relative move that overrides a running one; `1 pos[,us]` absolute move; `3` stop; `4` set the position to 0; `5 total` limits of plus/minus total/2 (0 = no limits); `6 1` IR on (a 100 ms pulse on GPIO 24 moves the IR-cut filter out, then the IR LED on GPIO 20 goes on); `6 0` IR off (GPIO 20 off, then a 100 ms pulse on GPIO 23). A read returns `pos: N, status: moving|idle, limits: [min, max]` (no limits: `[-2147483648, 2147483647]`); `1` returns EBUSY while the motor moves, `5 T` EINVAL when the position is outside ±T/2. Each read and write sleeps 10 ms. One thread steps both motors: a move of one runs to its end before the other motor steps.
 - Users: onvifd (all PTZ moves) and the vendor app (end-stop calibration at start, tracking, day/night IR).
 - Licence: GPL (declared). Source: not published.
 - Replacement: (a) our own GPL module with the identical protocol, about 300 lines. Build it against upstream 5.10.130 configured like this kernel (one core, PREEMPT, Thumb-2, ARM_PATCH_PHYS_VIRT, no module versions), and check that `struct module` is 0x1C0 bytes with init at 0xD0 and exit at 0x194, as in the stock files. Test it with insmod from the SD card: no flashing is needed. (b) A user-space stepper over sysfs GPIO would work for onvifd's own PTZ, but the app's calibration, tracking and IR would break: it needs `/dev/stepper0` and `/dev/stepper1`, and this kernel has no FUSE/CUSE to fake them.
@@ -597,7 +597,7 @@
 | 2 | iwconfig: drop it; `S99network` asks wpa_supplicant for STATUS | under half a day | medium |
 | 3 | fw_printenv: a tiny static read-only reader (or static u-boot-tools) | under half a day | medium |
 | 4 | After 1–3, no vendor program is left in the rootfs, and uClibc serves only the app partition. Optional: move uClibc and libgcc_s to `/mnt/app/lib` (keep the `/lib/ld-uClibc.so.0` link) and free about 250 KB of the rootfs (inferred) | 1 day | medium |
-| 5 | Pan/tilt calibration in onvifd (the six motor commands) | 1–3 days | low to medium: a known PTZ state without the app |
+| 5 | Pan/tilt calibration in onvifd (the six motor commands): done, see `sdimage/onvif/ptz/INTEGRATION.md` | 1–3 days | low to medium: a known PTZ state without the app |
 | 6 | `motor.ko` and `gpio_driver.ko`: our own GPL modules with the same interfaces (or get the source with the GPL request) | 2–3 days each | medium: open source for the two ODM drivers we depend on |
 | 7 | `enable_sensor`: a small static tool, or drop it if the app does the same | 1–3 days | low |
 | 8 | libstdc++: the 6-symbol shim | 1–2 days | low: about 0.5 MB of app space |
```

### 1.4 `sdimage/audit.sh` (optional; against sha256 `5f6c4bcb4dc896237817efd4a9b7ab0e4233c8d8309a8765f91f97584ccb85e0`)

onvifd takes one more test-only environment variable, `CCTV_PTZ_CAL_GAP_MS` (1000..60000 ms: a shorter pause
between calibration runs; outside that range it is ignored and logged). Like `CCTV_SSH_CONFIRM_MS` it can only
shorten a safety pause, and no init script may set it. This adds it to the audit's check:

```diff
--- a/sdimage/audit.sh
+++ b/sdimage/audit.sh
@@ -22,6 +22,9 @@
 # turning SSH on needs a button press within onvifd's 2-minute window; only tests may shorten it
 hits=$(grep -rlI -- CCTV_SSH_CONFIRM_MS "$R" 2>/dev/null | sed "s#$R##" | tr '\n' ' ')
 echo "   text files setting the test-only CCTV_SSH_CONFIRM_MS (should be none): ${hits:-none}"
+# a pause of 60 s between pan/tilt calibration runs (each grinds the end stops); only tests may shorten it
+hits=$(grep -rlI -- CCTV_PTZ_CAL_GAP_MS "$R" 2>/dev/null | sed "s#$R##" | tr '\n' ' ')
+echo "   text files setting the test-only CCTV_PTZ_CAL_GAP_MS (should be none): ${hits:-none}"
 qemu-arm-static "$R/usr/sbin/dropbear" -V 2>&1 | sed 's/^/   /'
 for a in kex sig cipher mac; do echo "   $a: $(qemu-arm-static "$R/usr/sbin/dropbear" -Q $a 2>&1 | tr '\n' ' ')"; done
 echo "== backdoor / cloud markers in any file (text and binaries):"
```

The four diffs are also files: `sdimage/onvif/ptz/diffs/{S98tuning,README.md,STOCK_AUDIT.md,audit.sh}.diff`
(apply from `C:\cctv-1` with `patch -p1 < …`; all four pass `patch --dry-run` against the hashes above).

## 2. onvifd: behaviour, API, settings (what was built and how it was tested)

**State machine** (`cal_service()`, called once per main-loop pass; the poll timeout is shortened to the
next step):
- At the start of a run, onvifd first writes its state file (below), then stops both axes (`3`, pan then
  tilt).
- Then, per axis, tilt first: `5 0`, `2 T,1500`, poll every 250 ms until idle, 300 ms pause,
  `2 -T/2,1500`, poll until idle, then `4` and `5 T` in the same pass.
- Every pass does at most a few reads and writes (10 ms each on the real driver) and never waits.
  Between them the main loop sleeps in `poll()`. Measured in the tests: during a move onvifd reads only
  that motor, 8 times in 2 s, and uses under 1 % of a CPU (under qemu).
- **Checks.** Each move must end at exactly the expected count: start + T, then start + T/2.
  Afterwards `pos 0, limits [-T/2, T/2]` must read back. A mismatch means another writer (the vendor
  app's tracking `2 …`/`3`, or a `4`): onvifd stops that axis, waits 1 s and redoes it, up to 3 tries,
  then fails.
- **Deadlines.** Each move has steps × 1500 µs × 2.2 + 3 s (tilt 6.0 s, pan 16.5 s; nominally 1.4 s and
  6.4 s; the factor covers the other motor's move running first). The whole run is capped at 180 s.
  On a deadline it writes `3` and fails with `… still moving … (motor stuck?)`.
- **After success.** The camera goes, in this order of preference: to the absolute target requested
  during the run, else back to the view from before (only if both axes had limits when the run
  started), else home (camera.conf `home`, default the centre: no move).
- **After failure or abort.** The axis that was running gets `3`. If this run had not yet sent it a move,
  its old limits go back (`keeps its limits`). Otherwise it keeps no limits, its zero is lost, and the
  message says `<axis> has no limits until it is calibrated again`. An axis whose turn had not come
  (pan, when the run stops during tilt or in the pause after it) is not touched: no `3`, and the
  message says `pan was not touched`. On an axis without limits onvifd's own moves stay within a
  window around its current zero: tilt ±448 steps (half its range), pan ±1000.
- **While it runs:**
  - `POST /api/ptz` arrows get 409 `pan/tilt is calibrating (about 15 s) - try again when it is done`.
  - ONVIF ContinuousMove, RelativeMove, SetHomePosition and SetPreset get a SOAP fault `ter:Action`
    (no preset or home is stored).
  - AbsoluteMove, GotoHomePosition, GotoPreset and `move=home` return OK and are queued; the last one
    wins.
  - Stop (API or ONVIF) returns OK, drops a queued target and writes nothing to the motors.
  - GetStatus and `/api/status` `moving` report MOVING the whole time.

**Bounds on runs.** Every run drives both axes into their + end stops, so a run that repeats without
end is mechanical wear. Three rules limit it:
- **At most 2 runs by itself per boot** (`CAL_AUTO_MAX`), and they are counted in `/tmp/cctv_ptz_cal`
  before the first motor command of each. The second run happens only if the first failed or did not
  finish. Without this, an onvifd that crashes during its boot run would re-run the calibration at every
  respawn: S99onvif restarts it 2 s after it exits, and each new onvifd feeds the watchdog, so nothing
  else would end the loop. Measured with the first version of this change (crash after each start):
  every respawn drove tilt into its stop again, 2,090 grinding steps after three runs and rising. Now
  the third onvifd starts no run. It only sends `3` to both axes, to end a move the dead one may have
  left running, and the status says `the calibration begun at … did not finish (onvifd restarted during
  it) - not at start: 2 runs by itself in this boot did not succeed - Calibrate Pan/Tilt (web page) or
  POST /api/ptz/calibrate runs it`. Requested runs still work.
- **A failed run of its own is tried once more**, 60 s after it ended, or at once if onvifd restarts
  before that (the axis may have been left in an end stop and without limits). The status shows
  `… - onvifd tries once more in N s` and
  `retry_in_s`. `action=abort` cancels that try (`The second try is cancelled`), also for a later
  onvifd. Runs that were asked for (API, web page) and runs that were aborted are never repeated by
  themselves.
- **A requested run waits 60 s after the end of the run before** (`CAL_GAP_MS`), whatever that run was
  and however it ended: `POST /api/ptz/calibrate` answers 429 `The last calibration ended 5 s ago - try
  again in 55 s` and sends nothing. `action=abort` is always taken. Without this, any LAN client (with
  no camera password, the state after a reset) could restart the run as soon as it ends: about 4 s of
  grinding every 15 s, for as long as it likes. The pause lives in onvifd's memory; an onvifd restart
  resets it, but a restart is not something a client can request (`/api/reboot` reboots the camera, and
  each boot allows its runs again, as in v0.7).

**State file `/tmp/cctv_ptz_cal`** (tmpfs: one boot), written whole (new file, then `rename`) at the
start and at the end of every run: `<state> <runs by itself> <auto|api> <time>` and the message on a
second line, for example `ok 1 auto 2026-11-28T19:00:14Z`. A respawned onvifd takes the last result
over from it: `ok` gives `calibrated earlier in this boot (…) - not again`; `failed` and `aborted` keep
their state and message (the first version showed `ok` after a restart, from an older run, even when a
later run had failed); `running` means that the onvifd before died during the run (state `failed`,
`did not finish`). An unreadable file means no run by itself (`… is unreadable, so what ran in this boot
is unknown …`). `S98tuning` greps the onvifd binary for this name (section 1.1).

- **When it runs at start** (`cal_boot()`), by camera.conf `ptz_calibrate`:
  - `auto` (default, no line): if `/tmp/booted` exists and the last run of this boot, if there was one,
    neither succeeded, nor was aborted, nor was asked for; and at most 2 runs by itself.
  - `app`: never; the vendor app calibrates.
  - `off`: never, and nobody else does either (S98tuning creates `/tmp/booted`): **pan/tilt have no
    soft limits for the whole boot** until a run is asked for, and onvifd says so
    (`ptz_calibrate=off - pan/tilt have no soft limits until Calibrate Pan/Tilt (web page) or POST
    /api/ptz/calibrate runs it`). It is meant for diagnosis.
  - The setting is accepted by `POST /api/config ptz_calibrate=auto|app|off` (`auto` removes the line),
    and it is in backup and restore. It takes effect at the next boot, through `S98tuning`; a waiting
    second try checks it again and does not run if it is no longer `auto`.
- **API.** `POST /api/ptz/calibrate`, body `action=start` (default) or `action=abort`. It follows the
  usual rules: login if a password is set, and the `X-CCTV-Request: 1` header. A start while one is
  running answers "already running"; a start within 60 s of the end of the last run gets 429 (above).
  `abort` stops a run or cancels a waiting second try, else answers "No calibration running". The
  reply has `ok`, `msg` and `ptz_cal`.
- **Status.** `GET /api/status` gives `calibrating`, `ptz_calibrated` (both axes have limits) and
  `ptz_cal` {`state` none/running/ok/failed/aborted, `mode`, `msg`, while running `axis`/`step`/`try`/
  `elapsed_s`, otherwise `last_s`, `retry_in_s` while a second try waits, `auto_runs`, `queued`, `at`}.
  `GET /api/debug` has the same `ptz_cal`.
- **Log.** `/var/log/onvifd/current` gets `ptz: …` lines: start, each axis, the result, retries, a
  second try, and the start decision.
- **Web page.** Under "Pan and tilt" there is a grouped-list row "Calibrate Pan/Tilt", behind an action
  sheet asking for confirmation. Its result shows below it (`msg_ptz`, also the 429 text). The position
  line reads "Calibrating tilt · to the end stop…" while it runs, and "Pan … · Tilt … · not calibrated"
  in red while an axis has no limits (`ptz_calibrated` false). A refused arrow press shows a toast.
  Debug has a row "Pan / tilt calibration".
- **Test-only environment variable** `CCTV_PTZ_CAL_GAP_MS` (1000..60000): a shorter pause between runs
  (for the 429 and for the second try), so the tests need not wait a minute. Outside that range it is
  ignored and logged. No init script sets it (`audit.sh` diff, 1.4).

**Tests** (all run on the final binary; commands from Windows):

| Suite | Command | Result |
|---|---|---|
| calibration vs fake motor.ko | `wsl -d Ubuntu-24.04 -- bash /mnt/c/cctv-1/sdimage/onvif/tests/ptz/run.sh [onvifd]` | 96/96 (about 2 min 30 s) |
| broken variants | `wsl -d Ubuntu-24.04 -- bash /mnt/c/cctv-1/sdimage/onvif/tests/ptz/mutants.sh` | 27/27 caught (about 7 min): the first 14 (no_wait, pan_first, no_half, no_csrf, no_login, no_refuse, no_onvif_refuse, stop_moves_motor, no_verify, no_deadline, overflow, every_start, ignore_booted, blocking_wait) and 13 new: setpreset_not_refused, spin (a main loop that busy-polls while calibrating: 94 % CPU), poll_every_pass (187 status reads in 2 s), no_zero_readback, tilt_window_1000, unreadable_state_runs, no_run_count, crash_leaves_moving, result_not_saved, no_second_try, abort_keeps_retry, no_pause, untouched_axis_stopped |
| the first version of this change, new scenarios | `… tests/ptz/run.sh <that onvifd> crashloop truth retry cooldown abort missing nolimits modes interfere` | FAILS (28/48), as it should: a third and further runs after each crash (`crashloop`), `ok` after a restart although the last run was aborted or cut short (`truth`), no second try (`retry`, `missing`), no pause (`cooldown`), `pan has no limits` for an untouched pan (`abort`), tilt `2 1000,…` without limits (`nolimits`), no "no soft limits" text (`modes`) |
| shipped v0.7 binary, `nolimits` scenario | `… tests/ptz/run.sh <v0.7 onvifd> nolimits` | FAILS 0/3, as it should: it sends `2 2147483647,1900` (move=right on pan, move=up on tilt) and `2 2147483647,500` on both axes (AbsoluteMove 1,1) |
| S98tuning change (image BusyBox) | `wsl -d Ubuntu-24.04 -- bash /mnt/c/cctv-1/sdimage/onvif/tests/ptz/s98tuning_check.sh [S98tuning] [busybox] [new onvifd] [v0.7 onvifd]` | patched 12/12; today's file 4/12; the first version of the diff 9/12 |
| web page position line (node, fake DOM) | `node sdimage\onvif\tests\ptz\web_check.js sdimage\onvif\web\index.html` | 5/5; the page before this change fails 2/5 ("not calibrated" missing) |
| vendor facts | `… ptz/re/check_vendor.py …` (section 0) | 24/24 |
| integration | `tests/integration/run.sh` | 243/243 (3 new: the page has the "not calibrated" hint; a requested run's result in the state file; 429 with the real 60 s pause, without a motor) |
| gpio_min e2e / wpactl e2e / http_stall / ssh_keys | as in README | 43/43, 14/14, 5/5, ALL PASSED |

The fake (`tests/ptz/fake_stepper.py`) is a FUSE file system in plain Python: standard library, ctypes
only for `mount(2)`, no libfuse. It serves `/dev/stepper0` and `/dev/stepper1` in a private user,
mount, net and pid namespace that has its own tmpfs `/dev`. It emulates the module as decoded above:
- the command parsing, clamping, EBUSY and EINVAL, the read format, and the 10 ms sleeps;
- one stepping thread (one motor at a time, dev 0 first), a period plus 60 µs per step, and IR switching
  that takes 400 ms;
- mechanical end stops: steps beyond a stop are counted as grinding, while the module's counter still
  counts them;
- for the tests: the time of every read, a hook after each write, and a command that is answered OK
  but not done.

The scenarios:
- **boot, at real speed:** exact command sequence and nothing else; no command while that axis moves;
  pause before the way back 0.25–1.5 s; final pos/limits; both axes physically in their middle;
  grinding only on the + stop with the expected step counts; the state file (`running 1 auto` at the
  start, `ok 1 auto` at the end); log lines; all refusal and queue rules, SetPreset included; worst
  `/api/status` latency during the run; 2 quiet seconds while pan runs into its stop: 5–12 reads of pan,
  none of tilt, and under 20 % CPU (a busy-polling main loop takes most of a core and starves the vendor
  app on the single-core SoC);
- **respawn:** state `ok` → no second run; an unreadable state file → no run by itself;
- **crashloop:** onvifd killed (SIGKILL) during its boot run, respawned, killed again during the second
  run: the third and fourth onvifd start no run, only `3` on both axes; tilt got `5 0` exactly twice; the
  status says why; a requested run then works;
- **truth:** after a restart the status says `aborted` (an aborted requested run) or `failed … did not
  finish` (a requested run cut short by a kill), never `ok` from the older boot run, and nothing is
  repeated by itself;
- **retry:** the boot run fails (tracking stops pan 3 times), the second try comes after the pause and
  ends ok; with pan missing, an abort cancels the waiting try, also for a restarted onvifd;
- **cooldown:** with the real 60 s pause a start right after a run gets 429 `try again in 6x s` and
  nothing reaches the motor; abort and arrow moves are still taken; with a 3 s pause the start is taken
  after it;
- the three modes and the missing `/tmp/booted` (`off` says "no soft limits");
- the API: 401 without login, 403 without the header, GET 404, bad action 400, already-running, queued
  target (last one wins), Stop drops the queue, back to the view from before;
- **abort** while pan runs into its stop (stop at once, tilt keeps its limits, pan none, later moves
  bounded), and abort in the pause after tilt (pan not touched, keeps its limits, gets no `3`);
- a stuck motor (deadline at 6 s, `3`, pan untouched);
- interference: a `3` and a foreign `2` move mid-run are detected and that axis is redone; a pan zero
  (`4`) that the driver answers but does not do is caught by the read-back and pan is redone; interrupted
  3 times gives "failed" with the whole message, and (asked for) no second try;
- an IR switch during the run;
- a 10× slower driver;
- a missing `/dev/stepper1`: tilt calibrated, `pan was not touched`, one more run by itself, then none
  (`failed 2 auto` in the state file);
- no limits: tilt `2 448,…` (half its range), pan `2 1000,…` (the overflow regression and the tilt
  window).

Measured in the real-speed boot scenario (fake at motor.ko timing, onvifd under qemu): 13.8 s from start to
`ok` (onvifd says 13.8 s); the worst `/api/status` answer during it was 30 ms over 36 polls, while the test
also sent the refusal and SOAP requests (the first version's run measured 645 ms over 55 polls); in the
quiet 2 s, 8 reads of pan, none of tilt, and under 1 % CPU. The pauses before the two way-backs were
1.13 s and 0.43 s. The stuck-motor scenario failed after 6.1 s. In `crashloop` the two cut-short runs
ground tilt for 1,194 steps in all (a normal boot run: 298).

## 3. On-camera RAM-test checklist (main session; serial console in the maintenance/test boot)

**Before: two references from the current firmware (v0.7, which calibrates through the vendor app).**
R1 only reads a log; R2 restarts the app (no video for about a minute; pick a moment when the monitor
can be spared).
- R1. Real step timing. The vendor calibration is 7,488 steps at 1500 µs plus its 500 ms waits, so
  about 12–15 s if the real driver steps as fast as the model (about 1.6 ms per step). The app logs
  `Waiting for start_led...` just before it calibrates (cold path of `main`, 0x15500), so
  `grep -n -A3 "Waiting for start_led" /var/log/main/current` (svlogd `-tt` timestamps) should show a gap
  of about 1 s plus the calibration before its next lines. Which lines the app logs around its
  calibration was not seen offline; if the gap is unclear, time R2 with a stopwatch instead (first tilt
  movement to the end of pan's way back). This is the only hardware check of the deadlines' timing
  assumption (they hold up to about 4 ms per step). Over 25 s: stop and report before RAM-testing.
- R2. Direction and sound. `killall swann_2505ac`; S99camera restarts it, and its cold path calibrates.
  Watch which stop each axis runs into and how long it grinds. Step 2 must look and sound the same.

Then build the rootfs with this onvifd and the S98tuning diff into a scratch out dir and RAM-test as
usual (`sd_boot.py testboot`). Capture the serial console for the whole boot (as in
`sdimage/logs/boot-*.log`): the stepper lines are kernel messages, and the kernel log also gets the mmc0
SDHCI register dumps (17 lines each, seen 1–2 times per boot in those logs), so `dmesg` may no longer
hold the boot block later; the capture does. The watchdog is not armed in a maintenance boot, so watch
the main loop with `time curl …` (step 9).

1. Boot log: `[sd] tuning applied (… ptz_calibrate=auto)`. (`app (this onvifd does not calibrate)` would
   mean the image's onvifd lacks the new code: stop.) On the console, `cat /tmp/booted` gives `123`.
2. About a second after `[sd] onvifd started`, the camera moves:
   - tilt into one end stop (at most 1.4 s), back 0.7 s;
   - then pan into one end stop (at most 6.4 s), back 3.2 s;
   - about 12–16 s in all.
   Grinding is heard only at the **+** stops, as with the vendor's calibration.
   **Watch the direction.** It must be the same stop as in R2 (same commands).
3. In the serial capture (or `dmesg | grep stepper | tail -6`) exactly one block:
   `dev 0 position limits removed.` / `dev 0 position reset from 448 to 0` /
   `dev 0 position limits updated to [-448, 448].` / `dev 1 position limits removed.` /
   `dev 1 position reset from 2048 to 0` / `dev 1 position limits updated to [-2048, 2048].`
   Also `dmesg | grep -c "position limits removed"` must give **2**: 4 would be a double calibration.
4. `cat /dev/stepper0 /dev/stepper1` gives `pos: 0, status: idle, limits: [-448, 448]` and
   `pos: 0, status: idle, limits: [-2048, 2048]` (pos = home if `home` is set).
5. `grep "ptz:" /var/log/onvifd/current` shows these lines, and no `FAILED`, `try 2 of 3` or `once more`:
   - `ptz: calibrating (at start, the vendor app's calibration is off) …`
   - `ptz: tilt calibrated: limits [-448, 448] steps, zero = the middle`
   - `ptz: pan calibrated: limits [-2048, 2048] …`
   - `ptz: calibrated in 1x.x s … - now to home (0.000, 0.000)`: **at most about 16 s**.
   `cat /tmp/cctv_ptz_cal` starts with `ok 1 auto `.
6. The app's own path: `grep -E "warm booted|cold booted|Waiting for start_led" /var/log/main/current`.
   Both its cold-path lines (`Waiting for start_led...`, then `Device is cold booted.`) are logged at
   the same level as many others; R1 shows whether this build logs them. With the change,
   `Waiting for start_led...` must be gone and `Device is warm booted.` appear instead. Step 3 is the
   deciding check either way.
7. From the PC, `curl -s http://<ip>/api/status` shows `"calibrating":false,"ptz_calibrated":true` and
   `"ptz_cal":{"state":"ok","mode":"auto",…,"auto_runs":1,…}`. `/api/debug` has the same `ptz_cal`. On the
   web page, Debug shows `Pan / tilt calibration: ok (auto) · calibrated in …`, and the Live position line
   does not say "not calibrated".
8. RTSP and the picture work, and come up earlier than before: the app no longer runs about 12 s of
   calibration before its event loop. This is expected, not measured (compare with R1).
9. Responsiveness: during step 2 (or step 12), `time curl -s http://<ip>/api/status`, repeated. Each
   should answer well under 1 s.
10. Night vision (the app now takes its warm path at its first start of every boot, which stock only ran
    on restarts; `motor_init`, which also drives the IR, runs on both paths, going by the disassembly in
    section 0, but check it): darken the room
    or cover the lens until the app switches to night: the IR-cut clicks, the IR LEDs light, the picture
    turns black and white. Uncover: back to colour. No pan/tilt movement meanwhile.
11. App restart: `killall swann_2505ac` (S99camera restarts it after 3 s). Expect no motor movement,
    `dmesg | grep -c "position limits removed"` still **2**, the main log `Device is warm booted.` again,
    and the same view afterwards.
12. Web page Live, "Calibrate Pan/Tilt", confirm (at least 60 s after the boot run ended, else the page
    shows `The last calibration ended … - try again in … s`). Expect the same sequence. During it, an arrow
    press gives a toast "pan/tilt is calibrating …" and no extra move. Afterwards "Pan and tilt
    calibrated", and the camera returns to the view it had before.
13. The failure path: 60 s later start it again and, while pan runs into its stop, abort
    (`curl -X POST -H 'X-CCTV-Request: 1' -d action=abort http://<ip>/api/ptz/calibrate`). Expect pan to
    stop at once, the message `calibration aborted … - pan has no limits until it is calibrated again`, and
    on the Live page `· not calibrated` in red. A new start right away gets `… try again in N s` (429).
    After the pause, "Calibrate Pan/Tilt" again: ok, and "not calibrated" is gone.
14. onvifd restart: `killall onvifd` (respawned within 2 s). Expect no movement and the onvifd log line
    `ptz: calibrated earlier in this boot (…) - not again`. (Optional, grinds once more: `killall -9
    onvifd` during a boot run's tilt move makes the respawned onvifd run it once more by itself, `the
    calibration begun at … did not finish`; the offline `crashloop` test covers the repeated case.)
15. Tracking still works: turn Auto-tracking on (the app restarts, about 50 s) and walk through the view;
    the camera follows. `cat /dev/stepper1` while it tracks shows `pos` within ±2048, and `dmesg` has no
    new `limits removed`.
16. API rules on the device (add `--digest -u admin:<password>` when a camera password is set):
    - `curl -X POST http://<ip>/api/ptz/calibrate` without the header gives 403;
    - with `-H 'X-CCTV-Request: 1'` it gives 200 (or 429 within 60 s of the last run);
    - with a password set and no login it gives 401.
17. Repeat the boot at least 3 times, one of them a power cycle (unplug, wait 10 s, plug in): each boot
    must pass steps 1, 3 and 5. The boot calibration now runs while the app starts (CPU, motor current,
    Wi-Fi), so compare the `calibrated in` times; they should stay within about a second of each other.
18. Optional rollback check: `curl -X POST -H 'X-CCTV-Request: 1' -d ptz_calibrate=app http://<ip>/api/config`
    (with `--digest -u …` if a password is set), then reboot. Expect:
    - `ptz_calibrate=app` in the boot line, and no `/tmp/booted`;
    - the main log has `Device is cold booted.` / `Waiting for start_led...`, and the serial capture has
      the app's stepper block;
    - the onvifd log has `ptz: not at start: the vendor app calibrates at its start (ptz_calibrate=app)`.
    Then set `ptz_calibrate=auto` again and reboot.

After flashing (the watchdog is armed only in flash boots): `/api/debug` `watchdog` must say `armed, 60 s
timeout, fed every 5 s` and `uptime_s` must pass 600 without a reset; `ptz_cal` `state` `ok`.

Recommended: set the home position to the monitoring view (web page or ONVIF SetHomePosition), because
after every boot the camera now goes home (step 5) instead of to the vendor app's saved position.

What to watch: in `/var/log/main/current`, the app's `motor is moving` or `invalid motor direction`
(not expected). In the kernel log, `failed to set limits … out of bounds` (not expected; onvifd would
retry). In `/api/debug`, `ptz_cal`.

## 4. Risks and rollback

- **Motor stall heat, end-stop grinding.** These are the vendor's own commands at its speed
  (1500 µs/step), so each run grinds exactly as much as today: up to 6.4 s on pan and 1.4 s on tilt,
  depending on where the axis stood, and only against the + stops. The coils are off after each move.
  Runs happen less often than today: once per boot instead of at every app start. A manual run grinds
  only the slack (the axis is usually near the centre: pan about 3.2 s, tilt about 0.7 s).
- **Runs that repeat.** Bounded (section 2): at most 2 runs by itself per boot, also when onvifd dies
  during them again and again (tested by killing it twice: about 1,200 grinding steps on tilt in all, then
  nothing more), and 60 s between requested runs. Without the bounds a crash loop would have ground the
  + stops every few seconds with the watchdog fed throughout. What is left: a client that can reach the
  API (anyone on the LAN while no camera password is set) can still start one run a minute, or reboot
  the camera (each boot calibrates, as in v0.7). Setting a camera password closes both.
- **Wrong direction.** The calibration drives + in module terms, exactly like the vendor. A unit
  calibrated wrongly by the vendor would be wrong here too; nothing new. `pan_invert` and `tilt_invert`
  only map user directions, as before. Checklist R2 and step 2.
- **Mechanical range.** The zero is T/2 back from the + stop, the vendor's assumption, unchanged.
- **The vendor app's tracking during a run.** It is detected by the position checks and the axis is
  redone (up to 3 tries; tested against the fake). At boot, the run ends about 15 s after onvifd
  starts. The app's picture (and so its AI) takes about 40 s from its start, going by the README's
  50–60 s restart gap minus the old 12 s calibration. So boot runs should finish first (inferred).
  A manual run while tracking follows a person can fail after 3 tries ("another program moving the
  motor?"). Run it again with nobody in view, or with tracking off.
- **An axis without limits.** After a failed or aborted run (motor.ko missing, a stuck motor,
  interference 3×, an abort), and for the whole boot with `ptz_calibrate=off`, the axis has no module
  limits and its zero may be wrong. onvifd's own moves on it stay within tilt ±448 / pan ±1000 steps of
  that zero. **This is new:** in v0.7 the app calibrated synchronously before its event loop started
  (`main` 0x15420: the cold path runs the calibration thread to its end, then the event loop that starts
  video, AI and tracking), so the app's tracking never ran without limits. Now, if Auto-tracking is on,
  its moves are not bounded by the module then (whether the app bounds them itself is not known). This
  camera runs with tracking off today (boot line `tracking=0`), so the exposure is small. Mitigations: a
  failed boot run is tried once more after 60 s; the Live page shows "not calibrated" in red; the
  status, `/api/debug` and the log say which axis has no limits; "Calibrate Pan/Tilt" fixes it.
  `ptz_calibrate=off` is for diagnosis only (README diff).
- **A run left unfinished by a dead onvifd.** Its last move keeps running in motor.ko (into an end stop,
  up to 6.4 s for pan) until the next onvifd starts, about 2 s later, and sends `3` to both axes.
- **Integration order.** No longer critical: S98tuning creates `/tmp/booted` only for an onvifd that
  calibrates (1.1; tested with the v0.7 binary). Still ship both together, or the calibration stays
  with the vendor app.
- **Behaviour change.** After a reboot the camera faces onvifd's home position (camera.conf `home`,
  default the centre). Before, it faced the vendor's saved swann_config `Pan`/`Tilt` degrees, which
  onvifd's moves never updated, so they were stale stock values. Set `home` to the monitoring view.
  The cold path also waited for a `start_led` process (none exists in cctv-sd) and registered nothing
  else that the warm path lacks: 0x21aa4, a PrivacyMode listener, runs on both paths (checklist step 10
  checks night vision on the warm path).
- **Timing assumption.** The per-move deadlines assume about 1.6 ms per step, with a 2.2× margin plus
  3 s. This was measured only on the fake; checklist R1 measures the real step time on v0.7 first. A
  much slower real kthread would show `still moving` failures, which are visible and retried once by
  themselves.
- **ONVIF clients.** For about 15 s, ContinuousMove and the other refused calls get a fault, and
  GetStatus says MOVING.

**Rollback, no reflash:** `POST /api/config ptz_calibrate=app` and reboot. The vendor app calibrates
again at each of its starts; onvifd stays passive at start. **Full rollback:** reflash the previous
rootfs. Reverting only `S98tuning` also gives the old behaviour: no `/tmp/booted`, the app calibrates,
and onvifd does not.

## 5. Sizes and hashes

| Artifact | Bytes | SHA-256 |
|---|---|---|
| `sdimage/onvif/build/onvifd` (new) | 304,672 | `fa92fb907efd1694b63eac7216ada5f3e861e40b1136731f2b9d938f9c926ec2` |
| first version of this change (replaced) | 300,528 | `ef30d15696492a4ee934380465429c56b79d02e156f21da45fdb66b47cd096df` |
| shipped v0.7 `onvifd` (before) | 291,480 | `938732d99b5dab73b7dc4ade682356ba9178b7958ac887829df87bff6a5da2de` |
| `sdimage/onvif/web_assets.h` | 92,411 | `ff82f76c391e572e32c0b1acb41240a0526f5991004afbb9b5a9c2eddc5d518d` |
| `sdimage/onvif/ptz/diffs/S98tuning.diff` | 1,991 | `874fcc074bd708d4259565140bd31265c21bd656940a8910b9f351d68b6578ac` |

Packed, alone in a squashfs as `build.sh` packs it (xz, 64 KiB blocks), onvifd goes from 118,784 to
122,880 bytes (xz -9e alone: 109,636 → 114,588 bytes, +4,952). The rootfs goes from 1,650,688 to about
1,656,000 bytes (limit 2,097,152). `S98tuning` grows by 11 lines. app.sq and data.sq are unchanged.
RAM: about 2 KB of state and stack buffers; no new heap use. `/tmp/cctv_ptz_cal`: under 500 bytes.

Build: `wsl -d Ubuntu-24.04 -- bash /mnt/c/cctv-1/sdimage/onvif/ptz/build_onvifd.sh [out]`. It uses
zig 0.17.1 (pinned, with the wheel's SHA-256 if it has to install it) and refuses any `-Wall -Wextra`
warning or a stale `web_assets.h`. The same command on Windows (README, plus `-Wall -Wextra`) gives the
same bytes (checked for this binary: both give `fa92fb90…`). Checked earlier: the shipped v0.7 binary
rebuilds bit for bit from its source.

## 6. Licences

- **onvifd changes, web page, tests, scripts, checker:** cctv-sd's own code, under the same terms as
  the rest of `sdimage/onvif`. The tree declares no licence for it (no SPDX tag, no LICENSE file); the
  owner should pick one. No third-party source was added.
- **Shipped binary:** statically links musl (MIT), as before, built with zig 0.17.1 (MIT; LLVM parts
  Apache-2.0 WITH LLVM-exception).
- **Test-only, not shipped:** Python standard library (PSF-2.0); qemu-user-static (GPL-2.0);
  Linux FUSE kernel interface (no libfuse); the image's BusyBox (GPL-2.0-only, already in the image).
- **Vendor code:** the vendor app (proprietary) and `motor.ko` (declared GPL) were only disassembled
  for interoperability. Nothing of them is copied; the fake re-implements the observed protocol.

## 7. Verified vs not verified

- **Verified offline:**
  - every vendor fact in section 0 (disassembly, 24 automatic checks);
  - onvifd against a model of `motor.ko` built from that disassembly (96 checks, including real-speed
    timing, CPU use and polling rate during a run, onvifd killed during its runs, restarts after failed,
    aborted and cut-short runs, the second try, and the pause between requested runs);
  - the test suite catches broken variants (27/27, section 2), among them a busy-polling main loop, a
    status poll on every pass, a missing run count, a status that forgets the last result, no pause, no
    second try, an abort that does not cancel it, and the ±1000 tilt window;
  - the S98tuning change with the image's BusyBox, including its check of `/usr/sbin/onvifd` with the
    real new and v0.7 binaries;
  - all existing suites;
  - `-Wall -Wextra` gives no warnings; the web page script passes `node --check`, and its position
    line was run in node against a fake DOM (`tests/ptz/web_check.js`);
- **Not verified (needs the camera):**
  - that the real `motor.ko` and kthread behave like the model (timing, the `0`/`2` equivalence, end
    stops); checklist R1 gives the real step time from v0.7's log first;
  - that the app takes its warm path with `/tmp/booted` (the code says it does; checklist steps 3, 6 and
    11 show it), and that night vision works on that path (step 10);
  - the direction and sound of the end-stop runs (R2, step 2);
  - what happens to a move of a killed onvifd on the real driver (the fake runs it to its end, as the
    decoded module does);
  - tracking while and after a calibration, and whether the app bounds its tracking moves itself when
    an axis has no limits;
  - the earlier video start;
  - the web page in a browser (its script ran only in node, against a fake DOM; the red "not
    calibrated" line and the 429 text were not seen rendered).

## v0.8 integration (2026-11-29)

Integrated into cctv-sd v0.8: `diffs/S98tuning.diff`, `diffs/audit.sh.diff` and `diffs/README.md.diff` applied;
`diffs/STOCK_AUDIT.md.diff` hunks 1 and 3 applied, hunk 2 merged with kmod's correction of the same motor.ko line;
"done" there reads "v0.8, RAM test pending" until the camera test. onvifd v0.8 (`FIRMWARE "cctv-sd v0.8"`) adds the
Wi-Fi RSSI to `/api/debug` and answers `GET /favicon.ico` with 204; built with `-Wall -Wextra` without warnings
(Windows zig and `build_onvifd.sh` give the same bytes: 306,872 B, sha256 `ba7542a0...`). On it
`tests/ptz/run.sh` 96/96, `mutants.sh` 27/27 broken variants caught, `s98tuning_check.sh` 12/12, `web_check.js`
all passed. `audit.sh` now also lists S98tuning under `cmd_exe`: the new comment that names the removed vendor
`cmd_exe`, not a use of it. RAM test: `sdimage/V08_RAMTEST.md` (A1.8, A1.11, A3, A5).
