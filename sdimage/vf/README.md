# sdimage/vf - the vendor-free media stack (test stage)

The camera's video without the vendor's user space: `vf-capture` drives the closed `xm_*.ko`
kernel modules exactly as the stock app `swann_2505ac` does (recorded with xmtrace, runs 1 and 2; the
ISP's register images and statistics with mmzdump, run3-lit), `vf-rtspd` serves the encoded streams. The
kernel, the `xm_*.ko` modules, motor.ko and the stock PQBin tuning files on the data partition stay. **Status:** everything is tested offline against the
recorded kernel replies and the recordings themselves; nothing of it has run on the camera yet:
`CAMERA_TEST.md` is the RAM test.

```
sensor MIS4001 --MIPI--> VI dev 1 / pipe 1 --> ISP pipe 1 --> VPSS group 1
                                                 |  vf-capture: AE / AWB / day-night, BE slots
                VPSS(1,0) 2304x1728 --SYS_BIND--> VENC 0 H.264 main  --+
                VPSS(1,1)  960x720  --SEND_FRAME-> VENC 1 H.264 view  --+--> /run/vf/ring/{main,view}.h264 --> vf-rtspd :554
                                    --SEND_FRAME-> VENC 2 MJPEG       --+--> /run/vf/ring/snap.jpg  (jpeg.fps > 0 only:
                VPSS(1,2)  640x360 NV12 (whole sensor, anamorphic;             off by default, DEVIATIONS.md D15)
                           for vf-npu, later)
```

## Layout

| Path | What |
|---|---|
| `spec/` | the three specs from the recordings (BRINGUP, ISP_NIGHT, NPU_AUDIO) and their data; `spec/run3/`: the lit-room recording (RUN3_ISP, RUN3_NPU_UMAP, RUN3_TRACE, RUN3_DELTA = what it changed here) |
| `include/` | shared headers: VFR1 ring (`vf_ring.h`), events + status files, settings registry (`vf_ctl.h`), exit codes; `tests/run.sh` |
| `capture/` | `vf-capture` (`src/`), the recorded vendor data generated from `spec/bringup.json` by `tools/gen_vseq.py` (`src/vseq_gen.c`, `data/mis4001_2304x1728_20fps.regs` - VENDOR DATA), the recorded BE/FE images of `isp.be=vendor` (`data/be_day_*.bin`, `be_night_*.bin`, `fe_*.bin`, VENDOR DATA, see `data/VENDOR_DATA.txt`; made by `tools/gen_be_base.py` from `spec/run3/isp/replay`, pinned by sha256 in `src/bebase.c`), run3 test fixtures `tests/data/` (`tools/gen_run3_fixtures.py`), the kernel model `tests/mock_hw.c`, the call logger `tests/trace_shim.c` + `tests/xm_compare.py` (the diff against the recordings' `decoded.json`), `tests/test_algo.c`, `tests/test_isp.c` (the ISP thread in closed loop), `DEVIATIONS.md` |
| `rtspd/` | `vf-rtspd` (RTSP/RTP over TCP and UDP, Digest login with the camera password) and the RFC 6184 packetizer; `tests/rtsp_client.py`, `tests/slots_test.py` |
| `tools/vf-ringcat.c` | look into a ring from the shell (`-i`, `-l`, `-n`, `-t`) |
| `init/` | `S99vf`, the `S99camera` switch, `vf-media-mode`, `vf-supervise`, `vf-guard` (the video watch) |
| `onvifd/` | `onvifd-vf-health.diff`: the proposed onvifd change (not applied; `check_diff.sh` tests it) |
| `build_vf_test.sh` | the TEST rootfs: release v0.8 + the stack -> `out/rootfs-vftest.sq` (RAM only) |
| `tests/` | `run_all.sh` (every offline test), `mock_variants.sh`, `xm_compare.sh`, `e2e_rtsp.sh`, `init_switch.sh`, `binfmt.sh`, `stack_run.sh`, `cv2_client.py` |
| `CAMERA_TEST.md` | the RAM test on the camera, step by step (main session) |

## Build and test (WSL Ubuntu-24.04; pinned zig 0.17.1, as the other cctv-sd builds)

```sh
bash /mnt/c/cctv-1/sdimage/vf/build_vf_test.sh        # binaries (reproducible) + out/rootfs-vftest.sq, SHA256SUMS, MD5SUMS
# once per WSL boot, as root (the init tests run the image's ARM BusyBox in a chroot):
wsl -d Ubuntu-24.04 -u root -- sh /mnt/c/cctv-1/sdimage/vf/tests/binfmt.sh on
bash /mnt/c/cctv-1/sdimage/vf/tests/run_all.sh        # about 15 minutes -> ALL PASSED
```

`run_all.sh`: the headers (native + ARM), vf-capture's algorithms against the vendor's own `[DN]`
logs (runs 1-3) and the PQBin files, the run3 statistics against the vendor's luma, AE measure, AE decisions
and `[DN]` lines, the recorded BE slots recomposed byte for byte (and the day/night loop that the back-off
has to stop), the real ISP thread in closed loop with the kernel's slot pipeline (switches and light steps
without overshoot, the white balance over a night, no statistics), vf-capture linked
with the kernel model (native ASan/UBSan and ARM under qemu: all 128 bring-up calls and 186 sensor
writes of run2 in order, every `_IO` value, every `isp.be` mode, live settings, snapshots on and off,
an encoder error storm, restart, a kill, stall, buffer re-map, the refusal guards, teardown), the same calls
traced and compared with the recordings' own `decoded.json` (run1 and run2, not through
`bringup.json`: only DEVIATIONS.md's differences may show), the ring end to end through vf-rtspd
with an RTSP client (TCP, UDP, Digest, bit-exact NAL units, restarts, login change, a stalled
viewer, the connection slots, the login file states), the rootfs build, the init switch and the
video watch with the image's BusyBox, the onvifd diff.

## On the camera

- **Which stack:** `/usr/libexec/cctv/vf-media-mode` decides once per boot (`/run/vf/media.mode`):
  `cctv_media=vf` / `cctv_media=vendor` on the kernel command line, else camera.conf `media=vf`
  (with a crash guard, except in console boots: `/mnt/persist/cctv/vf-trying` is removed only once
  the video has been up and the camera has run 10 minutes; a vf boot that ends earlier or never gets
  video makes the next boot a vendor boot), else the vendor app (v0.8 unchanged).
- **Daemons:** `S99vf` starts `vf-capture` and `vf-rtspd`, each under `vf-supervise` (svlogd logs in
  `/var/log/vf-capture`, `/var/log/vf-rtspd`; restart by exit code: 0 -> 1 s, 69 hardware -> 30 s,
  75 setting -> at once, 78 data -> 300 s, 79 conflict -> 10 s, others 1 s doubling to 60 s,
  64 usage -> no restart; vf-capture exits with 69 when the main or the view stream delivers no
  frame for 10 s), and `vf-guard`, which watches the daemons' own counters every 5 s
  (`[sd] vf: video up ...` on the console, `/var/log/vf-guard.log`). In a camera.conf `media=vf`
  flash boot it hands the camera to the vendor app (v0.8's S99camera) when there is no video
  within 4 minutes, or none for 5 minutes after it was up; in kernel-command-line and console
  boots it only reports. `S99vf stop | start | status`. None of them touches the watchdog (onvifd
  feeds it).
- **One owner of the media hardware:** vf-capture refuses to start (exit 79) while the vendor app, its
  S99camera loop, `/run/vf/vendor.lock`, another vf-capture or any other holder of a media device is there;
  vf-npu and vf-audio (later) pass, but only on the devices they own and only when their pid in
  `/run/vf/<name>.pid` and their `/proc/<pid>/comm` agree (R17).
- **Run-time files** (`/run/vf`, tmpfs): `ring/` (VFR1 rings), `status/capture.json` and
  `rtspd.json` (every 2 s), `lock/`, `capture.conf` (owner overrides, re-read every second),
  `rtsp.auth` (optional `user:password` overriding camera.conf), `media.mode`, `vendor.lock`
  (vendor boots: vf-capture refuses to start), `guard.state`, `*.pid`.
- **Settings:** registry `include/vf_ctl.h`; persistent ones in `/mnt/persist/cctv/vf.conf`, this
  boot's in `/run/vf/capture.conf`. vf-capture implements `venc.main.*` / `venc.view.*` (bitrate,
  qp_min, qp_max, iqp_min, iqp_max, gop), `venc.main.size` (native / vendor), `jpeg.fps` (**0 = off,
  the default** until snapshots have run on the camera), `isp.daynight`, `isp.mains_hz`,
  `isp.brightness`, `isp.dn_dwell_s` (60 s; doubles after every quick reversal, up to 1 h),
  `isp.awb` (hold; the presets act as auto), `isp.be` (**`regs`** the default until CAMERA_TEST V4 has passed
  with `vendor` = the vendor's recorded images; `zero`; `none` = no statistics, a fixed-exposure diagnostic), `isp.gamma`, `isp.awb_apply` (WB gains into
  BE 0x374/0x378, Q12), `isp.max_gain_x` (63), `isp.ae`, `isp.sensor_readback` (test aid). `jpeg.quality` is not
  applied (D15 / RUN3_DELTA R18).
- **Streams:** `/live/profile.0` (and `profile.1`, any path without "HD") = 960x720, `/live/HD` =
  2304x1728, H.264 at 20 fps; Digest login with onvifd's camera login (camera.conf) when a password
  is set, open when camera.conf has none (as the vendor server), refused (503) when camera.conf or
  `rtsp.auth` is missing or unreadable. Limits: 6 playing sessions, 10 connections, 4 per client
  address (a new connection replaces the oldest one without a session when all 10 are taken),
  connections without a session closed 10 s after their last request; a viewer whose queue holds
  about 1 s of its stream skips to the next IDR; UDP leaves paced (4 x the bit rate).

## Third-party code ("C:\cctv-1\rtsp replacement\src", treated as untrusted data)

Only parts the reviews (`RTSP_REPLACEMENT_REVIEW*.md`) confirmed were reused, with credit in the
file headers: the RFC 6184 packetization of `xmtap/h264_rtp.c` (`rtspd/src/rtp_h264.c`, reworked),
the PQBin container layout of `xm_capture/xm_pqbin.c` (`capture/src/pqbin.c`, parser only), and
`xm_sensor_i2c.c` as a cross-check of the MIS4001 exposure/gain formulas. Its `xm_rtspd` server was
not used (the reviews list R1-R20 against it); `vf-rtspd` is new and answers each item.
