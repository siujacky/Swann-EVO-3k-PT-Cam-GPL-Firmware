# vf test rootfs: RAM test on the camera (main session)

The first run of the vendor-free media stack on the camera: `vf-capture` (sensor, ISP, VPSS, VENC
-> VFR1 rings) and `vf-rtspd` (RTSP from the rings) **instead of** `swann_2505ac`, in a testboot of
`rootfs-vftest.sq` with `cctv_media=vf` on the kernel command line, set through the RAM-only U-Boot
environment. Nothing is flashed and nothing is saved: no `saveenv`, the flash stays as it is (v0.8),
and the next power cycle boots v0.8 from flash again.

Order: **0** image + staging, **V** the vf boot (V0 kernel argument ... V8 soak, V9 results), **W** the same image
without `cctv_media=vf` (vendor mode = v0.8 behaviour, and the A/B reference), **E** end + recovery.

Conventions as in `sdimage/V08_RAMTEST.md`: **STOP** = do not go on: note the time and the lines,
collect the logs (E2) and end the test (E1). Shell blocks run on the camera's serial root shell
(the testboot console, or `python -E -P tools\sd_boot.py sh "cmd" ...`) unless marked `# PC`
(PowerShell in `C:\cctv-1`). `-> ...` says what must come back. `CAM` = the camera's address,
`PC` = the PC's LAN address.

Rules for the whole test:
- The watchdog is **not armed** in a testboot (console=ttyAMA0): a hang stays hung. If the camera
  does not answer within 2 minutes: `reset` on COM52 if U-Boot is up, else power-cycle it.
- Never run the vendor app, `enable_sensor` or a second `vf-capture` by hand while vf-capture runs
  (they share the sensor, the ISP and the encoder). `vf-capture` refuses to start when
  `swann_2505ac` runs or `/run/vf/vendor.lock` exists, but not the other way round.
- In this boot (kernel command line) `vf-guard` only **reports** (`[sd] vf: video up ...`, or
  `[sd] vf: no video for N s ... no fallback`): it never stops the stack and never starts the vendor
  app. The vendor-app fallback is only for camera.conf `media=vf` flash boots, which this test does
  not make.
- Never write `5 ...` to `/dev/stepper0|1`. vf-capture writes only `6 1` / `6 0` (IR) to `/dev/stepper0`.
- Settings for this test go into `/run/vf/capture.conf` (tmpfs, gone at the next boot), never into
  `/mnt/persist`. Nothing in this test writes `/mnt/persist` (vf-capture and vf-rtspd only read it;
  the crash-guard file `vf-trying` is only used for camera.conf `media=vf` boots without console).
- The PC may hold at most 4 RTSP connections to the camera at once (vf-rtspd's per-address limit);
  run the clients of V3 one after the other (VLC plus one script is fine).
- Do not write the U-Boot environment, camera.conf or passwords into files of the repository.

## 0. Image and staging

`C:\cctv-1\sdimage\vf\out\` (built by `sdimage/vf/build_vf_test.sh`, reproducible: built twice, same bytes):

| File | Bytes | md5 | sha256 |
|---|---|---|---|
| `rootfs-vftest.sq` (RAM only, **never flash**) | 1,495,040 | `ff1e6b514f949ea2ab956d1dde3db00c` | `743071ced932e97ed3be5d3d3f608b740b5a8c3b2f68b214c78336e56a72ab02` |

It is release v0.8's `rootfs.sq` (md5 `58f9e407b3d142ada6ac6e1fd67d9b4f`, checked by the build) with:
`/usr/bin/vf-capture` (0.2.1), `/usr/bin/vf-rtspd` (0.1.1), `/usr/bin/vf-ringcat`, `/usr/share/vf/`
(vendor data: the recorded MIS4001 table and the three recorded BE/FE images of `isp.be=vendor`
(`be_day_mis4001_2304x1728.bin`, `be_night_...bin`, `fe_mis4001.bin`, sha256-pinned in vf-capture;
VENDOR_DATA.txt, NOTICE, build-info.txt), `/etc/init.d/S99vf`, a new
`/etc/init.d/S99camera` (the media switch; v0.8's own script runs unchanged from
`/usr/libexec/cctv/S99camera.v08` in vendor mode), `/usr/libexec/cctv/vf-media-mode`, `vf-supervise`
and `vf-guard`, and `/etc/sd-image-version` starting with `VF RAM-TEST`. onvifd is v0.8's, unchanged
(`sdimage/vf/onvifd/onvifd-vf-health.diff` is the proposed change; not in this image).

Optional, before staging (PC, WSL): `wsl -d Ubuntu-24.04 -u root -- sh /mnt/c/cctv-1/sdimage/vf/tests/binfmt.sh on`
then `wsl -d Ubuntu-24.04 -- bash /mnt/c/cctv-1/sdimage/vf/tests/run_all.sh` -> `ALL PASSED` (about 15 minutes;
it rebuilds `out\rootfs-vftest.sq` with the same bytes).

Staging (the flashed v0.8 runs a flash boot without a serial shell; reach a maintenance boot as in
`V08_RAMTEST.md` section 0: `sd_boot.py catch --secs 300` plus the API reboot in a second window, then
`sd_boot.py maintboot`):

```sh
# PC: only this file, in a folder of its own
New-Item -ItemType Directory -Force C:\cctv-1\stage-vf
Copy-Item sdimage\vf\out\rootfs-vftest.sq C:\cctv-1\stage-vf\
python -m http.server 8765 --bind PC --directory C:\cctv-1\stage-vf
# PC, a second window (the camera in the maintenance boot):
python -E -P tools\sd_boot.py stage --url http://PC:8765/rootfs-vftest.sq --md5 ff1e6b514f949ea2ab956d1dde3db00c --name vftest.sq
#   -> staged on SD p1: vftest.sq  md5 ff1e6b514f949ea2ab956d1dde3db00c verified
# PC: stop the server (Ctrl-C)
```

## V. The vf boot (cctv_media=vf)

### V0. Kernel argument through the RAM-only environment, checked BEFORE testboot

`sd_boot.py testboot` sets `bootarg_console`, `bootarg_mtdparts` and `silent_linux`, runs the stock
`run set_bootargs`, prints the resulting `bootargs` line and boots **at once**: its printout comes
too late to stop a wrong boot. So the extra argument goes into a variable that `set_bootargs`
expands and testboot does not set (`loglevel`: `setenv` joins its arguments with a space, so
`loglevel=<V> cctv_media=vf` lands in `bootargs`), and the line is previewed with the same
variables before testboot runs.

```sh
# PC (from the maintenance boot or a testboot shell; reboot-catch stops in U-Boot):
python -E -P tools\sd_boot.py reboot-catch          # -> stopped in U-Boot - livingstyle# prompt is up
python -E -P tools\uboot_cmd.py "printenv loglevel" "printenv set_bootargs"
#   -> loglevel=<V> (note V, one token)  and set_bootargs contains  loglevel=${loglevel}
python -E -P tools\uboot_cmd.py "setenv loglevel <V> cctv_media=vf" "printenv loglevel"
#   -> loglevel=<V> cctv_media=vf
# the preview: the same variables testboot sets for the console, then set_bootargs (RAM only)
python -E -P tools\uboot_cmd.py "setenv bootarg_console ttyAMA0,115200" "setenv silent_linux no" "run set_bootargs" "printenv bootargs"
#   -> bootargs=... loglevel=<V> cctv_media=vf ... console=ttyAMA0,115200 ...
```

- Go on only when the preview line contains `loglevel=<V> cctv_media=vf` (with your `<V>`) and
  `console=ttyAMA0,115200`. Otherwise fix it at the prompt and preview again: `loglevel` not defined,
  or `set_bootargs` without `${loglevel}` -> use another variable that `set_bootargs` expands and
  testboot does not set (for example `bootarg_init`: `setenv bootarg_init <its value> cctv_media=vf`);
  `loglevel=cctv_media=vf` (V lost) -> `setenv loglevel <V> cctv_media=vf` again with the value.
- Then:

```sh
python -E -P tools\sd_boot.py testboot --from-sd --name vftest.sq --secs 300
#   -> "vftest.sq: squashfs, ... bytes used - fits the 2 MiB initrd window"
#   -> the printed bootargs line = the preview (mtdparts aside): "loglevel=<V> cctv_media=vf" ... "console=ttyAMA0,115200"
```

- If testboot's line still lacks `cctv_media=vf`, the boot that follows is a vendor-mode boot (W),
  not harmful: let it come up, do not run V steps in it (`/run/vf/media.mode` says `vendor ...`), then
  `reboot-catch` and V0 again.
- `uboot_cmd.py` and `testboot` never save the environment: `reset` or a power cycle forgets the change.

### V1. Serial boot log (testboot records it to `sdimage\logs\boot-*.log`)

1. `Unknown kernel command line parameters "cctv_media=vf", will be passed to user space.` (expected:
   the kernel hands it on; `/proc/cmdline` keeps it).
2. Everything up to `[sd] /etc/init.d/S98tuning start` as in `V08_RAMTEST.md` A1.1-A1.8 (v0.8's
   scripts, unchanged): `enable_sensor: 0x0`, `[sd] tuning applied (...)` as in Boot A.
3. `[sd] media: vendor-free stack (kernel command line (cctv_media=vf)) - swann_2505ac is not started,
   S99vf runs vf-capture + vf-rtspd`. **STOP**: `[sd] main app started` (the vendor app runs: the switch
   failed - nothing of vf runs then, but report it).
4. `[sd] network manager started`, the join and DHCP lines; `[sd] onvifd started (http :80)` and,
   about a second later, the pan/tilt calibration (onvifd's, once per boot, as in V08_RAMTEST A1.11).
5. Last of rcS: `[sd] vf: vf-capture + vf-rtspd started (vf kernel command line (cctv_media=vf); logs
   /var/log/vf-capture, /var/log/vf-rtspd, /var/log/vf-guard.log)`.
6. About 10 s later (vf-guard, from the background): `[sd] vf: video up <N> s after the start
   (vf-capture main + view frames, vf-rtspd running)`. Note `<N>`.
7. **STOP** (power-cycle if the shell does not answer): `Unable to handle kernel`, `Oops`,
   `Kernel panic`, `Internal error`, `BUG:` anywhere after S99vf; or no shell prompt.
   `[sd] vf: no video for <N> s (<why>) - ... no fallback, the stack keeps trying` (after 4 minutes
   without video): go to V2 for the logs, then STOP.

### V2. Shell checks: the switch, the daemons, the bring-up

```sh
cut -c1-60 /etc/sd-image-version          # -> VF RAM-TEST (RAM only, never flash this rootfs; base ...
cat /proc/cmdline                          # -> ... cctv_media=vf ...
cat /run/vf/media.mode                     # -> vf kernel command line (cctv_media=vf)
vf-capture -V; vf-rtspd -V                 # -> vf-capture 0.2.1, vf-rtspd 0.1.1
pidof swann_2505ac || echo none            # -> none
ls /run/vf/vendor.lock 2>&1                # -> No such file or directory
/etc/init.d/S99vf status                   # -> vf-capture: running (pid N), vf-rtspd: running (pid M),
                                           #    vf-guard: running; last: video up ..., then capture.json
cat /var/log/vf-guard.log                  # -> "<uptime> video up <N> s after the start ..."
vf-capture -k; echo "rc=$?"                # -> the two PQBin lines, the sensor-table line and the BE/FE images line
                                           #    ("BE/FE base images /usr/share/vf/{...}: sha256 8689060002194ef5 14769e266f8b7d43
                                           #    db542a79e343d462 (vendor data)"), rc=0 (reads files only; touches no device)
cat /var/log/vf-capture/current
```

`/var/log/vf-capture/current` must show these lines, in about this order (svlogd timestamps in front;
numbers in `<...>` are the camera's own; the IR worker's `motor.ko` line and the ISP thread's lines
may come a little earlier or later; this is the sequence the kernel model on the PC produces):

```
vf-capture: I ring /run/vf/ring/main.h264: generation 1, 256 slots, 2048 KiB
vf-capture: I ring /run/vf/ring/view.h264: generation 1, 256 slots, 1024 KiB
vf-capture: I ring /run/vf/ring/snap.jpg: generation 1, 16 slots, 1024 KiB
vf-capture: I sensor: MIS4001 (id 0x1311) on i2c-0 0x30
vf-capture: I VB pools: 5971968 x3, 1036800 x5, 345600 x5
vf-capture: I ISP buffers: BE 0x3debe000 (5 x 0x2400), FE 0x3deca000 (0x100), statistics 0x3decd000 (2 x 0x17c8)
vf-capture: I PQBin /mnt/data/PQBin_day_mis4001_60HZ.bin: gamma[1]=77 gamma[512]=2880, AE target 58..20 over 10 ISO levels, flicker 60 Hz, 7 AWB points
vf-capture: I PQBin /mnt/data/PQBin_night_mis4001_60HZ.bin: gamma[1]=14 gamma[512]=3380, AE target 20..20 over 10 ISO levels, flicker 60 Hz, 7 AWB points
vf-capture: I ISP: BE image regs, AE via sync records (gain up to 63x with the ISP digital gain), gamma on, AWB gains computed only
vf-capture: I day/night: DAY - IR off (start)
vf-capture: I motor.ko: "6 0" (IR off)
vf-capture: I sensor table /usr/share/vf/mis4001_2304x1728_20fps.regs: 177 writes, sha256 3189b22cf51275f5 (vendor data)
vf-capture: I venc 0: VBR max 3072 kbit/s, GOP 40, QP 26..40, I-QP 26..40
vf-capture: I venc 1: VBR max 1536 kbit/s, GOP 40, QP 26..40, I-QP 26..40
vf-capture: I pipeline up: main 2304x1728, view 960x720, AI 640x360, MJPEG 960x720, 20 fps
vf-capture: I running (main 2304x1728 3072 kbit/s, view 960x720 1536 kbit/s, QP >= 26, GOP 40, snapshots off (jpeg.fps=0))
vf-capture: I ISP: first frame start
vf-capture: I isp.be=regs: <n> of 1283 register words non-zero; stat window <w>, WB <a> <b>, DGN enable <c>, ISP gain <d> <e>
```

- No `snapshots (MJPEG channel) on` line: the MJPEG channel is created, started and stopped at
  bring-up exactly as the vendor app does, and is not used afterwards until V6c (DEVIATIONS.md D15).
- `W sensor not answering: clock + reset first, then probe again` before the sensor line is allowed
  (S97media's enable_sensor normally leaves the sensor clocked; the fallback repeats the recorded
  clock/reset sequence). Note it.
- Note `<n>`, the statistics window word, the two WB words, the DGN enable and the two ISP gain words: the
  live register values at the places where the vendor's image has 0x800008ff, 0x1d301000 / 0x21501000
  (day, 4277 K), 1 and 0x10001000 (A/B material: what a boot without the vendor library leaves there; a zero
  statistics window or WB word would explain an empty statistics grid or a black picture in `regs`).
- **STOP**: any `vf-capture: E` line (it names the call, its request number and the kernel's code,
  e.g. `VPSS_... (0x....): 0x8001....`). `isp.be=regs: /dev/mem: ...` with `isp.be=regs not possible: running as
  isp.be=vendor (the recorded images)` is only a `W`: this boot runs the vendor stage already (`"be":"vendor"`,
  `"be_note"`), note it and judge the picture as in V4a; `E isp.be=regs not possible, the vendor images neither`
  is a STOP (no statistics, no AE). `isp.be=vendor: ... - running as isp.be=regs` is a `W` too (an image file
  is missing or wrong in this rootfs: a packaging error, report it, V4a then needs `regs`).
  Also STOP: `no encoded frame from venc <n> (main|view) for ... ms` (the supervisor restarts it after
  30 s: collect E2 after the second time, then STOP); `vf-supervise: capture exited with ...` lines;
  `venc <n>: ... (<k> in a row)` warnings that keep coming (an encoder channel that keeps failing);
  `W ISP_OPEN_PIPE: 0x80010010 ...` in this first bring-up (S97media or an earlier start left the ISP pipe open).

```sh
cat /var/log/vf-rtspd/current
#   -> vf-rtspd: listening on :554 (view: /live/profile.0, main: /live/HD)
#   -> vf-rtspd: login: Digest required (from /mnt/persist/cctv/camera.conf)
#      (or "login: no camera password set: open, as the vendor server" when the camera has no password;
#       "login: streams refused (fail closed): ..." = camera.conf missing or unreadable: STOP, report it)
cat /run/vf/status/capture.json; echo
#   -> "state":"running", "last_frame_age_ms" < 200, streams.main / view "frames" growing by about
#      20 per second (run it twice, 10 s apart), "errors":0, "drops":0, "remaps":0;
#      "isp":{"be":"regs","be_active":1,"be_note":"", "luma" (the vendor's [DN] luma: ori / 256), "ori",
#      "ae_luma" (what AE regulates: the vendor's highlight-weighted mean, as of its last decision), "ae_target",
#      "exp_lines" (at most 2245), "isp_dgain" (Q12: 4096 = 1.0), "iso", "dn":"day", "dn_luma" / "dn_rg" /
#      "dn_bg" / "dn_cnt_src" (the D/N inputs), "dn_terms", "dn_dwell_s":60, "dn_reversals":0, "handed_lines" ...,
#      "sensor_lines":-1 (read-back off), "be_phys" / "fe_phys" (for mmzdump, V4e)}
vf-ringcat -i main.h264                      # -> name main ... gen 1 ... / frames <growing> ... /
                                             #    desc 2304x1728 20/1 fps 3072 kbit/s gop 40 ... / alive yes
vf-ringcat -i view.h264                      # -> desc 960x720 20/1 fps 1536 kbit/s gop 40 ... / alive yes
top -n 1 | head -n 15                        # -> vf-capture and vf-rtspd a few % CPU each (no busy loop)
free; cat /proc/loadavg
ls /proc/umap; for f in vi isp vpss venc sys vb; do [ -f /proc/umap/$f ] && { echo "== $f"; cat /proc/umap/$f; }; done
#   -> keep the output (A/B with W3: the same files under the vendor app); /proc/umap/isp shows
#      vf-capture's own text ("vf-capture 0.2.1 ISP state ...", DEVIATIONS.md D9)
dmesg | tail -n 40                           # -> no new errors from the xm_* modules
dmesg > /tmp/dmesg.v2                        # the kernel lines of a good first bring-up: V4 compares with them
```

### V3. Streams from the PC (vf-rtspd)

Use the camera's admin login (the one the web page and `v08_check.py --user/--password` use) when a
camera password is set; leave `user:pw@` out when none is set. One client at a time (at most 4
connections per PC address).

```sh
# PC
python -I sdimage\vf\tests\cv2_client.py "rtsp://admin:PW@CAM:554/live/profile.0" 15 "rtsp_transport;tcp" sdimage\logs\vf_view.png
#   -> "opened": true, "frames" >= 250, "shape": [720, 960, 3], "first_frame_s" < 3
python -I sdimage\vf\tests\cv2_client.py "rtsp://admin:PW@CAM:554/live/HD" 15 "rtsp_transport;tcp" sdimage\logs\vf_hd.png
#   -> "shape": [1728, 2304, 3]
python -I sdimage\vf\tests\cv2_client.py "rtsp://admin:PW@CAM:554/live/profile.0" 10 "rtsp_transport;udp"
#   -> frames >= 150 over UDP
python -I sdimage\vf\rtspd\tests\rtsp_client.py rtsp://CAM:554/live/profile.0 --user admin --password PW --secs 8
#   -> "ok": true: first access unit an IDR, no RTP sequence gaps, markers + timestamps consistent, RTCP SR seen,
#      "ts_gaps": 0 (no access unit dropped)
python -I sdimage\vf\rtspd\tests\rtsp_client.py rtsp://CAM:554/live/HD --user admin --password PW --udp --secs 8
#   -> "ok": true, "seq_gaps": 0 (UDP is paced: a large IDR should arrive whole over Wi-Fi; note any gaps)
python -I sdimage\vf\rtspd\tests\rtsp_client.py rtsp://CAM:554/live/profile.0 --user admin --password wrong --expect-fail 401
#   -> passes (401) - only with a camera password set
```

- Look at `sdimage\logs\vf_view.png` and `vf_hd.png` (V4). VLC also works (`rtsp://CAM:554/live/profile.0`, it asks
  for the login).
- ONVIF clients get the same URLs from onvifd (`GetStreamUri` -> `/live/profile.0` / `profile.1`).
- `sdimage\v08_check.py --boot test` in vf mode: expected FAILs are `processes` (no vendor app) and,
  with a camera password set, `streams` (rtsp_probe.py has no login; vf-rtspd requires it); all other
  checks as in Boot A.
- On the camera afterwards: `cat /run/vf/status/rtspd.json` -> `"lag_drops"` 0 (no viewer fell more
  than about 1 s behind), `"refused_per_ip"` 0, `"evicted"` 0.
- **STOP**: no picture at all on both streams while capture.json shows frames growing (report: the
  ring/RTSP side), or vf-rtspd exits (`/etc/init.d/S99vf status`).

### V4. The picture, AE, and the ISP back-end stages - `isp.be=vendor` FIRST

vf-capture runs the vendor's recipe on ISP register images. run3-lit captured the vendor's own images
(`sdimage/vf/spec/run3/`): in steady state the vendor writes the SAME image every frame, except a few fields
(frame counters, the sensor sync records, the ISP digital gain, the AE copies, the WB). `isp.be` picks what
each slot starts from:
- `vendor` (**the first stage of this test; the default of the next build when V4a passes**): the recorded
  image of the APPLIED state from `/usr/share/vf` (day: run3 A2, lit room, 4277 K, ISO 256, chroma 100/100,
  CCM on; night: B2, forced night with the lamp, CCM off, chroma 0/0 = the vendor's grey), checked by size
  and sha256; per frame only the fields above are rewritten, a day/night switch swaps the image, the first
  slot is handed to the kernel at bring-up as the vendor does. A wrong or missing file: a warning and `regs`.
- `regs` (default): the live BE registers, read once (read-only `/dev/mem`) after the first frame start.
- `zero`: zeroed windows with unity gains (a diagnostic, the riskiest stage - last, and only if needed).
- `none`: no BE buffer handed back at all - a **fixed-exposure diagnostic**, never a stage for V5-V8: the kernel
  formats statistics only for a frame that had a slot, so there is no AE, no AWB and no automatic day/night; the
  exposure stays at the seed (2245 lines, code 1) and `"be_note"` says so.

The gain formats are run3's now (RUN3_DELTA R2): the ISP digital gain and the WB gains are Q12 (4096 = 1.0);
the WB words are BE 0x374/0x378. (The old build wrote 8.8 gains: the ISP ran at 1/16 in `zero`.)

**The rules of EVERY stage switch (V4a is the first).** `isp.be` is a restart setting, and a capture.conf that does
not name it brings the default (`regs`) back: vf-capture tears the whole pipeline down, exits with 75, vf-supervise
starts it again at once and the whole bring-up runs. Before and after each switch:

```sh
dmesg > /tmp/dmesg0                        # before it
# ... the switch (a printf / echo into /run/vf/capture.conf), then within 15 s:
dmesg | grep -vxFf /tmp/dmesg0             # -> nothing (or only lines that /tmp/dmesg.v2, the first bring-up, has too)
cat /run/vf/status/capture.json; echo      # -> "state":"running"; again 5 s later: "isp_thread", main and view frames grown
```

- **STOP** on any of these, in every stage:
  - a kernel line that the first bring-up did not print. The media modules do not name themselves in their run-time
    messages: `ASSERT failed at: ... drivers/gmp/isp/...` (an endless loop in the kernel follows: no shell,
    power-cycle), `vi pipe ...`, `osal_release - release failed!` (the teardown left the ISP pipe open);
  - a `vf-capture: E` line; `W ISP_OPEN_PIPE: 0x80010010, an earlier process left the ISP pipe open ...` (the
    teardown just before it failed: DEVIATIONS.md D18; vf-capture closes the pipe once and goes on, report it
    all the same), `W ISP: frames still start after VI_EXIT` (the teardown could not quiet the ISP), `E ISP_OPEN_PIPE
    (0x40b44d01): 0x80010010`, `E VI_CREATE_PIPE (...): 0x80010010`;
  - not `"state":"running"` within 15 s, or frames that do not grow; `no encoded frame from venc ...`;
    `ISP_WAIT_FRAME_START` warnings;
  - the teardown blocks: no `pipeline down` and `exit 75` within 10 s, `capture did not stop - KILL`, `ps` shows
    vf-capture still there afterwards (state `D`);
  - the picture is black, white, garbage blocks or stripes that W does not have; the camera does not answer.
- **Recovery**: `printf 'isp.be=regs\n' > /run/vf/capture.conf` at once and wait 40 s (a failed start is repeated
  after 30 s). If it streams again, collect E2; when the reason was only the picture, V4b and V4c may still be run
  in `regs`; a kernel line, an `E` line, a blocked teardown or a failed bring-up ends the test (E1). If it does not
  stream again: E2, then power-cycle (the ISP state lives in the kernel until a reboot).

**V4a. The vendor image: switch to it and judge the picture** (the rules above hold; this also tests the teardown):

```sh
# the reference: if W (the vendor app, section W) has not been run yet, take its pictures first:
#   reboot without cctv_media, cv2_client.py ... sdimage\logs\w_view.png / w_hd.png, then boot vf again (V0)
dmesg > /tmp/dmesg0
echo isp.be=vendor > /run/vf/capture.conf; sleep 12; tail -n 30 /var/log/vf-capture/current
#   -> "a restart setting changed: restarting the pipeline", "pipeline down", "exit 75",
#      "vf-supervise: capture exited with 75 after N s (run 1) - restart in 0 s", then V2's bring-up lines with
#        ISP buffers: BE 0x3debe000 (5 x 0x2400) ...
#        isp.be=vendor: be_day_mis4001_2304x1728.bin, be_night_..., fe_mis4001.bin (VENDOR DATA, sha256 8689060002194ef5 14769e266f8b7d43 db542a79e343d462)
#        ISP: BE image vendor, AE via sync records (gain up to 63x with the ISP digital gain), gamma on, AWB gains computed only
cat /run/vf/status/capture.json; echo
#   -> "state":"running"; "isp":{"be":"vendor","be_active":1,"be_note":"", "frame_no" counting up by one per
#      frame (20 per second: the slots handed over), "wb_r":0,"wb_b":0 (the base's WB, 4277 K lamp light),
#      "ae_luma" within 2 of "ae_target" in a steady scene, "ae_settled":1, "isp_dgain" >= 4096 ...}
#      ("luma", the [DN] luma, may lie below it: 18 against 20 in run3's forced night, 5 with a lamp in view)
dmesg | grep -vxFf /tmp/dmesg0             # -> nothing new (the rules above)
# PC: the same pictures as V3, into new files
python -I sdimage\vf\tests\cv2_client.py "rtsp://admin:PW@CAM:554/live/profile.0" 15 "rtsp_transport;tcp" sdimage\logs\vf_vendor_view.png
python -I sdimage\vf\tests\cv2_client.py "rtsp://admin:PW@CAM:554/live/HD" 15 "rtsp_transport;tcp" sdimage\logs\vf_vendor_hd.png
# the mean colour of each picture (B, G, R): a warm-lit white ceiling gives about equal numbers (run3 vendor: R 129 G 128 B 129)
python -I -c "import cv2; [print(f, cv2.imread('sdimage/logs/' + f).reshape(-1,3).mean(0).round(1)) for f in ('vf_vendor_view.png','w_view.png')]"
```

- **A correct DAY picture** (judge against the W pictures of the same scene, same light): the same exposure
  (not darker or brighter by more than a third of a stop; a wrong gain format shows as a black or very dark
  picture), the same colours (white and grey surfaces neutral, no green/magenta cast, skin natural; the
  mean B, G, R of a mostly white scene within 10 % of each other and of W's), no stripes, tearing, garbage
  blocks or noise that W does not have, the edges not obviously softer or sharper than W. Off-colour in
  DAYLIGHT (the base is tuned for 4277 K lamp light) is no failure of the base itself: try V4d
  `isp.awb_apply=1` (the AWB's own WB gains in BE 0x374/0x378) and note which is better.
- **A correct NIGHT picture**: force night (the file must keep `isp.be=vendor`, or the stage falls back to
  `regs`): the click and the log line "NIGHT - IR on (manual), the vendor's night image (grey)"; the picture is
  grey IR, never coloured (the vendor's output is exactly U = V = 128 in every pixel, RUN3_ISP 4.2.5). Save it and
  measure its colour:

```sh
printf 'isp.be=vendor\nisp.daynight=night\n' > /run/vf/capture.conf; sleep 5
# PC
python -I sdimage\vf\tests\cv2_client.py "rtsp://admin:PW@CAM:554/live/profile.0" 8 "rtsp_transport;tcp" sdimage\logs\vf_vendor_night.png
python -I -c "import cv2,numpy as np; im=cv2.imread(r'sdimage\logs\vf_vendor_night.png').astype(int); print('B-G', np.abs(im[:,:,0]-im[:,:,1]).mean().round(2), 'R-G', np.abs(im[:,:,2]-im[:,:,1]).mean().round(2))"
#   -> both below 2.0 (the H.264 round trip; the ISP's own output has exactly 0)
# camera: back to the day picture, still the vendor stage (colour again, as the first picture of V4a)
printf 'isp.be=vendor\nisp.daynight=day\n' > /run/vf/capture.conf; sleep 5; printf 'isp.be=vendor\n' > /run/vf/capture.conf
```

- **Pass**: frames grow on main and view (`"frames"` by about 20 per second each, `"errors":0`), no `E` line,
  the day picture as above (or only colour off in daylight, noted), the night picture grey. Note `"frame_no"` and
  the picture differences to W (`vf_vendor_*.png` next to `w_*.png`).
- **STOP** (vendor stage): any of the rules of every stage switch, also later in this step (the forced night and
  day are no stage switch, but the picture, frame, `E`-line and kernel-line rules hold); a coloured night picture.
  Recovery as above.

**V4b. Does AE reach the sensor through the sync records?** (still the main mechanism no recording shows
directly; with the vendor image, no stage switch here - after a failed V4a write the stage that runs, `regs`,
instead of `vendor` in both lines). `isp.sensor_readback=1` makes the ISP thread read the exposure registers
0x3100/0x3101 (lines) and 0x3102 (gain code) back from the sensor once a second and put them next to what it
handed over (DEVIATIONS.md D17; off again at the end):

```sh
printf 'isp.sensor_readback=1\nisp.be=vendor\n' > /run/vf/capture.conf; sleep 4
ae() { grep -oE '"(luma|ae_luma|ae_target|ae_settled|exp_lines|handed_lines|handed_code|isp_dgain|sensor_lines|sensor_code|sensor_match|sensor_read_errors)":-?[0-9.]*' /run/vf/status/capture.json | tr '\n' ' '; echo; }
ae; sleep 2; ae; sleep 2; ae               # steady scene
# now change the light the camera sees: cover half the lens with a card (or switch a lamp) for 10 s
ae; sleep 3; ae; sleep 3; ae               # changed scene
# take the card away
ae; sleep 3; ae
printf 'isp.be=vendor\n' > /run/vf/capture.conf     # read-back off, still the vendor stage (no restart)
```

- **Pass**: in the steady scene `"ae_settled":1` and `"sensor_match":1` in at least 2 of the 3 lines
  (`sensor_lines` = `handed_lines`, `sensor_code` = `handed_code`); with the card, `handed_lines` (or
  `handed_code`) changes and `sensor_lines` / `sensor_code` follow within 3 s, and `ae_luma` comes back to
  within 2 of `ae_target` within about 5 s (unless the exposure is at its limit: `exp_lines` 2245 with
  `handed_code` 127 and `isp_dgain` near 16384 (= 4.0x, the 63x cap) in a dark scene, or 1 line in a very
  bright one). `"sensor_read_errors":0`. (The fine AE steps use the ISP digital gain, `isp_dgain`: it changes
  without any sensor write, so `sensor_match` is not expected to change with it. 2245 lines is the longest
  exposure of the vendor's route.)
- **Fail** (the sync records do not reach the sensor): `sensor_code` stays at the seed **1** (and
  `sensor_lines` at 2245) while `handed_code` / `handed_lines` change, or `ae_luma` never follows the target
  although the exposure is not at a limit. Then: note the `ae` lines, collect E2, **STOP** and report. There is no
  other stage to go on with: `none` has no statistics and so no AE (its `sensor_match` is 1 because nothing moves).
- `"sensor_read_errors"` growing, or `sensor_lines` -1 with read-back on: an I2C problem - **STOP**.

**V4c. The other stages, only if the picture (V4a) is wrong in vendor mode**: `regs` (what this build starts with)
first, `zero` last; compare the pictures with V4a. Each line is a stage switch: the rules of every stage switch
above hold for each of them.

```sh
dmesg > /tmp/dmesg0; echo isp.be=regs > /run/vf/capture.conf; sleep 12; tail -n 25 /var/log/vf-capture/current   # as V2
dmesg | grep -vxFf /tmp/dmesg0; cat /run/vf/status/capture.json; echo
# PC: cv2_client.py ... sdimage\logs\vf_view_regs.png  (as in V3)
dmesg > /tmp/dmesg0; echo isp.be=zero > /run/vf/capture.conf; sleep 12; tail -n 25 /var/log/vf-capture/current
dmesg | grep -vxFf /tmp/dmesg0; cat /run/vf/status/capture.json; echo
# PC: cv2_client.py ... sdimage\logs\vf_view_zero.png
# only to see whether the picture path itself is alive without any BE slot (a fixed exposure, no AE, no day/night).
# Whether frames flow at all without one is not known: if they do not grow, note it and go on with the last line
dmesg > /tmp/dmesg0; echo isp.be=none > /run/vf/capture.conf; sleep 12; tail -n 25 /var/log/vf-capture/current
#   -> V2's bring-up lines with "W isp.be=none: no BE slot, no statistics: fixed exposure, ... (a diagnostic)" and
#      "ISP: BE image none, AE off (no statistics), ..."; "luma":0.00 and "exp_lines":2245 for good
# PC: cv2_client.py ... sdimage\logs\vf_view_none.png
printf 'isp.be=vendor\n' > /run/vf/capture.conf     # back (or the stage that looked best, never none): for V5-V8
```

**V4d. Live switches** (no restart; vf-capture re-reads the file within a second: `settings re-read from
/run/vf/capture.conf`), one at a time in the vendor stage (`isp.be=vendor` in the file), a picture after each:

```sh
printf 'isp.be=vendor\nisp.gamma=0\n' > /run/vf/capture.conf        # gamma LUT off (the LUT itself is the vendor's, run3: compare)
printf 'isp.be=vendor\nisp.awb_apply=1\n' > /run/vf/capture.conf    # the AWB's WB gains in BE 0x374/0x378 (Q12): "wb_r"/"wb_b" in capture.json
printf 'isp.be=vendor\nisp.ae=hold\n' > /run/vf/capture.conf        # exposure frozen: "exp_lines" and "isp_dgain" stay put
printf 'isp.be=vendor\nisp.brightness=40\n' > /run/vf/capture.conf  # brighter (AE target +); -40 darker
printf 'isp.be=vendor\nisp.max_gain_x=16\n' > /run/vf/capture.conf  # analog gain only (no ISP gain above 15.75x): "gain_x1024" <= 16384
printf 'isp.be=vendor\n' > /run/vf/capture.conf                     # all back
```

- Note which stage and switches give the best picture (vendor + `isp.awb_apply=1` in daylight?): it
  decides the defaults of the next build (`isp.be` becomes `vendor` when V4a passed).
- **STOP**: an `E` line or a kernel message after a switch; the camera not answering.

**V4e (optional, when the slot really is the question). What the kernel holds against what vf-capture hands over**
(RUN3_DELTA 5.10): copy `sdimage/mmzdump/out/mmzdump` to the camera (`/tmp`, as in the run3 recording; it only
reads the MMZ, `/dev/mem` read-only) and, with `isp.be=vendor` streaming in a steady scene:

```sh
/tmp/mmzdump -n 3 -i 500 /tmp/vf_be.mmz 0x3DEBE000:0xb400 0x3DECA000:0x100
#   use the "ISP buffers: BE ..., FE ..." addresses of the log / "be_phys" of capture.json if they differ
# PC, after copying /tmp/vf_be.mmz out: compare with the recorded images (only the per-frame fields may differ)
python -I sdimage\vf\capture\tools\be_dump_check.py --dump vf_be.mmz
#   -> "15 slots checked: all match a vendor image outside the per-frame fields" / "== be_dump_check: PASS"
#      (samples can hold the kernel's own 2-frames-late 0x38c/0x390 patch, which the check allows)
```

A `FAIL` here says which slot, which byte offset and what: note it (compare with `capture.json`), not a STOP by itself
(STOP when the picture is wrong, V4a).

### V5. Day / night (IR through motor.ko, never GPIO), in the vendor stage

The vendor's rule decides (3 s of a dark grey scene -> night, 4 s of colour or a bright scene ->
day), with a minimum of 60 s between automatic switches that **doubles after every quick reversal**
(an automatic switch less than twice the dwell after the previous one: 60 -> 120 -> 240 s ... up to
1 h, back to 60 s after a state that lasted) - so a cover/uncover pair here costs one doubling. Use the
vendor stage for the whole of V5 (`printf 'isp.be=vendor\n' > /run/vf/capture.conf`; or the stage V4 settled on).

**V5a. The vendor's picture in each state.** The day/night switch swaps the whole image: log lines
`day/night: NIGHT - IR on (auto), the vendor's night image (grey)` / `DAY - IR off (auto), the vendor's day image`.
A wrong or coloured night picture: note it (a vendor-stage STOP reason if it is not grey).

**V5b. Forced night in a lit room, then back to auto: DAY after 4 s.** (the vendor's own 40-tick rule: run3
switched to auto at 08:20:04.96 and to DAY at 08:20:08.86, RUN3_TRACE 4.2; the old build waited out the
60 s dwell). With the room light ON:

```sh
printf 'isp.be=vendor\nisp.daynight=night\n' > /run/vf/capture.conf; sleep 5
grep -E 'day/night|motor.ko' /var/log/vf-capture/current | tail -n 3    # -> NIGHT - IR on (manual) + the click; "night" in capture.json
dn() { grep -oE '"(dn|dn_mode|dn_switches|dn_reversals|dn_dwell_s|dn_luma|dn_rg|dn_bg|dn_terms|dn_day_cond)":("[^"]*"|[0-9.-]*)' /run/vf/status/capture.json | tr '\n' ' '; echo; }
dn      # -> "dn_mode":"night" and, in the LIT room (IR + lamp: run3 RG 0.91 BG 0.75), "dn_day_cond":1 and
        #    "dn_terms":"BG<0.8+BG<0.9&diff>0.1" - the inputs are computed (status only), the forced mode never decides
printf 'isp.be=vendor\nisp.daynight=auto\n' > /run/vf/capture.conf; sleep 8
grep -E 'day/night|motor.ko' /var/log/vf-capture/current | tail -n 3
#   -> "motor.ko: \"6 0\" (IR off)" and "day/night: DAY - IR off (auto), the vendor's day image" about 4 s after the auto command
#      (svlogd time stamps: compare the NIGHT line and the DAY line; 40 ticks at 10 Hz from the first tick)
```

- **Pass**: DAY within about 6 s of the `auto` command (up to 1 s for the settings re-read, then 40 ticks at 10 Hz =
  4.0 s); the picture is colour again, `dn_day_cond` was 1 while forced. **Fail** (note, report; not a camera problem): still NIGHT after
  10 s with the light on and `dn_day_cond` 1 in the status (the re-arm is wrong: RUN3_DELTA R8), or `dn_day_cond` 0
  (the scene is simply not lit enough for the vendor's rule: RG / BG of `dn`, try brighter).

**V5c. Auto, in the dark, then light** (in the vendor stage; wait 130 s after V5b's automatic DAY first: a NIGHT less
than 120 s (twice the dwell) after it would itself count as a quick reversal, and then the way back to DAY takes
120 s instead of 60).

```sh
sleep 130
# cover the lens completely (a cloth; not the hand on the dome while it moves), auto
printf 'isp.be=vendor\n' > /run/vf/capture.conf
sleep 15; grep -E 'day/night|motor.ko' /var/log/vf-capture/current | tail -n 3
#   -> motor.ko: "6 1" (IR on)   day/night: NIGHT - IR on (auto), the vendor's night image (grey)   - the IR-cut click
grep -oE '"(luma|ae_luma|ae_target)":[0-9.]*' /run/vf/status/capture.json    # -> ae_luma 18..22 in NIGHT (target 20)
# uncover; the switch back needs a bright scene (the vendor's rule) and at least 60 s after the last switch
sleep 90; grep -E 'day/night|motor.ko' /var/log/vf-capture/current | tail -n 4
#   -> motor.ko: "6 0" (IR off)   day/night: DAY - IR off (auto), the vendor's day image   (a dark room may stay NIGHT: fine)
#   -> and, expected after this quick pair: a "W day/night: <n> quick reversal(s) in a row ...: the next
#      automatic switch waits at least 120 s" line (n >= 1; the dwell doubles after every quick reversal)
```

Then leave the camera alone for 10 minutes in the scene it will watch (normal room light, or the
room dark so that it is at NIGHT with the IR on), in the vendor stage, auto (`printf 'isp.be=vendor\n' >
/run/vf/capture.conf`, the file as V5c left it):

```sh
dn() { grep -oE '"(dn|dn_switches|dn_reversals|dn_dwell_s)":("[a-z]*"|[0-9]*)|"luma":[0-9.]*' /run/vf/status/capture.json | tr '\n' ' '; echo; }
dn; sleep 600; dn; grep -E 'day/night' /var/log/vf-capture/current | tail -n 5
```

- **STOP** (vendor stage, any V5 step): the night picture is coloured (V4a's check), or a switch makes the picture black /
  white / garbage, or the stream stops: V4a's recovery (`printf 'isp.be=regs\n' > /run/vf/capture.conf`).
- **STOP** (flapping): `dn_switches` grew by more than 2 in those 10 minutes, or two automatic
  switches came within 5 minutes of each other while nobody touched the camera, or a switch does not
  click (check `motor.ko: write ...` lines). Note `quick reversal` lines and the `luma` at night: a
  night `luma` above 49 with the IR on in a static scene is the IR-lights-a-near-object case the
  back-off contains - report where the camera points.

### V6. Encoder settings live (the owner's rate control), then the snapshots

Every file write below keeps `isp.be=vendor` (use the stage that passed V4): a file without it makes
`isp.be` fall back to its default, a restart key, and vf-capture restarts (exit 75) in the middle of the step.

**V6a/b. Bit rates.**

```sh
printf 'isp.be=vendor\nvenc.main.bitrate=2048\nvenc.view.bitrate=1024\n' > /run/vf/capture.conf; sleep 3
grep 'venc [01]: VBR' /var/log/vf-capture/current | tail -n 2     # -> 2048 and 1024 kbit/s
# PC: rtsp_client.py ... --secs 20 on both paths: the bytes per second drop (its JSON has bytes and seconds)
printf 'isp.be=vendor\n' > /run/vf/capture.conf; sleep 3                                 # -> back to 3072 / 1536
```

**V6c. The MJPEG channel, its first run ever** (DEVIATIONS.md D15: the vendor app created, started
and stopped VENC 2 but never fed or read it, so this kernel path has not run under any recording; run3's
rc/jpege pages show it as MJPEG fixqp with fix QP 0 and "qfactor 0": what quality that gives is unknown, and
`jpeg.quality` is not applied (RUN3_DELTA R18), so look at the picture before relying on snapshots).
Only after V2-V6b passed; watch the console while it runs:

```sh
dmesg | tail -n 3                                                 # remember the last line
printf 'isp.be=vendor\njpeg.fps=1\n' > /run/vf/capture.conf; sleep 6
grep -E 'snapshots|venc 2' /var/log/vf-capture/current | tail -n 5    # -> "snapshots (MJPEG channel) on", no venc 2 W/E lines
dmesg | tail -n 10                                                # -> nothing new from xm_venc / xm_jpege
grep -o '"snap":{[^}]*}' /run/vf/status/capture.json; sleep 5; grep -o '"snap":{[^}]*}' /run/vf/status/capture.json
#   -> "frames" growing by about 1 per second, "errors":0, "drops":0
grep -o '"jpeg_sent":[0-9]*' /run/vf/status/capture.json          # -> growing with it
vf-ringcat -l snap.jpg > /tmp/snap.jpg; ls -l /tmp/snap.jpg; hexdump -C -n 4 /tmp/snap.jpg
#   -> some 10-200 KB, starting "ff d8 ff" (a few KB or 1 MB would be the qfactor: note the size)
cat /run/vf/status/capture.json; echo                             # -> main and view frames still growing, errors 0
printf 'isp.be=vendor\njpeg.fps=0\n' > /run/vf/capture.conf; sleep 3             # -> "snapshots (MJPEG channel) off"
```

- Copy `/tmp/snap.jpg` to the PC (console: `hexdump` is enough for the header; or leave it for E2)
  and look at it: the 960x720 view picture, its quality (blocky or flat areas, very small or very large file:
  the qfactor 0 case, R18). Broken, flat grey or absurdly sized pictures: snapshots stay off, report it.
- **STOP**: a kernel message after `jpeg.fps=1`; `venc 2` warnings or errors; `snap` errors
  growing; main or view frames stop growing; vf-capture exits. First `printf 'isp.be=vendor\njpeg.fps=0\n'
  > /run/vf/capture.conf` (stops the channel within a second), then collect E2. Snapshots stay off
  (the default) for V7 and V8 unless this step passed.

### V7. Stop, start, crash (teardown of only what vf-capture created)

```sh
dmesg > /tmp/dmesg0
/etc/init.d/S99vf stop
#   -> [sd] vf: stopped   (within a few seconds; never "did not stop - KILL")
tail -n 6 /var/log/vf-capture/current        # -> "pipeline down", "exit 0"
pidof vf-capture vf-rtspd vf-guard || echo none   # -> none
cat /proc/umap/venc 2>/dev/null | head -n 20 # -> compare with V2: vf-capture's channels are gone
/etc/init.d/S99vf start; sleep 15; /etc/init.d/S99vf status   # -> both running again, frames growing,
                                                              #    vf-guard: running; last: video up ...
dmesg | grep -vxFf /tmp/dmesg0               # -> nothing new (no "osal_release - release failed!": D18)
grep 'ISP_OPEN_PIPE' /var/log/vf-capture/current   # -> nothing since the stop (a graceful stop closes the ISP pipe)
# a crash (no teardown at all): the kernel closes the devices, vf-supervise restarts after 1 s
dmesg > /tmp/dmesg0; kill -KILL $(cat /run/vf/capture.pid); sleep 15; tail -n 30 /var/log/vf-capture/current
#   -> "vf-supervise: capture exited with 137 ...", then the bring-up lines again and "running"
dmesg | grep -vxFf /tmp/dmesg0               # -> nothing new
```

- PC clients keep working across these restarts (vf-rtspd follows the new ring generation; a
  playing client may see a pause and a new IDR).
- The KILL may hit the ISP thread outside its WAIT_FRAME_START (a few ms of each 50 ms frame). Then the kernel
  gives up closing (`osal_release - release failed!` in dmesg, about 2 s later than usual) and keeps the ISP pipe and
  VI's: the next bring-up logs `W ISP_OPEN_PIPE: 0x80010010, an earlier process left the ISP pipe open: ISP_CLOSE_PIPE,
  then again` and probably stops at `E VI_CREATE_PIPE (...): 0x80010010` (DEVIATIONS.md D18). Known, not a failure of
  this step: note it, E2, reboot into V0 for the rest.
- **STOP**: the bring-up after `stop`/`start` fails, or after a KILL without that kernel line (an `E` line in a call
  that worked the first time = something was left behind: `E ISP_OPEN_PIPE (0x40b44d01): 0x80010010` among them), or
  `osal_release - release failed!` after the graceful stop. Collect E2; a reboot clears it.

### V8. Soak (30-60 minutes, a viewer connected)

```sh
# PC: VLC or cv2_client.py "rtsp://...:554/live/profile.0" 1800
# camera, every 10 minutes:
cat /run/vf/status/capture.json; echo; cat /run/vf/status/rtspd.json; echo
free; cat /proc/loadavg; grep -c 'exited with' /var/log/vf-capture/current; tail -n 2 /var/log/vf-guard.log
```

- Run the soak with the stage that passed V4 (`printf 'isp.be=vendor\n' > /run/vf/capture.conf` when V4a passed):
  frames grow at 20 per second on main and view, `errors` / `drops` stay 0 or nearly, memory stays
  flat, no `exited with` lines, `dn_switches` changes only with the light, rtspd.json `lag_drops`
  stays 0 for a viewer on the LAN, vf-guard.log has nothing after `video up`, the picture stays right
  through light changes.

### V9. Results to keep

`/var/log/vf-capture/current`, `/var/log/vf-rtspd/current`, `/var/log/vf-guard.log`,
`/run/vf/status/*.json`, the V2 `/proc/umap` output, the V4b read-back lines, `dmesg`, the PNG
pictures, `/tmp/snap.jpg` (V6c), the V4e `vf_be.mmz` + `be_dump_check.py` output if it was made, and which
`isp.be` stage / switches looked best (the vendor stage's verdict decides the next default).

## W. The same image in vendor mode (v0.8 behaviour, and the A/B reference)

```sh
python -E -P tools\sd_boot.py reboot-catch                        # U-Boot; the env is the flash's again
python -E -P tools\sd_boot.py testboot --from-sd --name vftest.sq --secs 300   # no cctv_media
```

1. Boot log: `[sd] main app started` (v0.8's S99camera through the switch), no `[sd] vf:` line.
2. Shell:
   ```sh
   cat /run/vf/media.mode                # -> vendor default
   ls /run/vf/vendor.lock                # -> exists
   pidof swann_2505ac                    # -> a pid
   pidof vf-capture vf-rtspd vf-guard || echo none   # -> none
   vf-capture -q; echo "rc=$?"           # -> refuses: ".../vendor.lock exists ...", rc=79 (touches no device)
   ```
3. A/B material: the same `/proc/umap/*` loop as in V2 and `cv2_client.py ... sdimage\logs\w_view.png` /
   `w_hd.png` (the vendor's HD is 2560x1920). Then `python -I sdimage\v08_check.py --boot test`
   -> as in V08_RAMTEST Boot A (vendor mode must be v0.8 exactly).

## E. End and recovery

1. End: `python -E -P tools\sd_boot.py reboot-catch`, then power-cycle the camera without catching
   (or `reset` at the U-Boot prompt): it boots v0.8 from flash, the RAM-only env is gone. Check
   from the PC that v0.8 is back: `python -I sdimage\v08_check.py --boot flash`.
2. Before ending after a STOP, if the shell answers: `cat /var/log/vf-capture/current
   /var/log/vf-rtspd/current /var/log/vf-guard.log; cat /run/vf/status/*.json; dmesg | tail -n 80`
   (from the console recording or `sd_boot.py sh`).
3. A hang (no shell, no console output): power-cycle; U-Boot autoboots v0.8 from flash. An oops
   reboots the kernel by itself; that is also a plain v0.8 flash boot afterwards.
4. Nothing to undo on the camera: no flash write, no saveenv, nothing in `/mnt/persist` (the test
   wrote only to `/run`, `/tmp`, `/var`).
5. `vftest.sq` may stay on SD p1 for the next round.
