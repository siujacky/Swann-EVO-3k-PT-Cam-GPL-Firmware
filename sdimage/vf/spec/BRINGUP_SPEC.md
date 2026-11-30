# Vendor app bring-up: the device calls, decoded (xmtrace run1 + run2)

2026-11-29. Written from the two recordings of the real vendor app `swann_2505ac` (v2.3.76) on the camera, made
with our LD_PRELOAD tracer `sdimage/xmtrace` 1.1. Nothing was run on the camera for this document.

- **What it is for:** the input for our own media pipeline (vf-capture / libvfisp, vf-npu, vf-audio): the exact calls,
  their order, their arguments, and what a replayer must change in them.
- **Machine-readable twin:** `sdimage/vf/spec/bringup.json`. It holds every bring-up record of both runs, with
  decoded fields, the I2C table, the MMZ map, loop examples, the switch windows and the teardown. Section 14 lists
  its keys. This document cites it as `json:<key>`.
- **Sources:**

  | Run | `xmtrace.bin` sha256 | Length | Records | What happened |
  |---|---|---|---|---|
  | run1 | `68a6571b49b477fa66bc0502056bf708cfe13d3dea40ed8faffdeeb9e90eb883` | 147.7 s | 7,627 | start, pan/tilt calibration, bring-up, auto day/night, SIGTERM |
  | run2 | `09c46ed04f24138fbf698a5cb343e6f1262bbe32cec70980c99ad84d29a0cf29` | 804.6 s | 11,920 | same, then forced night 208.2 s, forced day 524.4 s, auto 662.5 s, SIGTERM |

  Both runs: no dropped records, no copy faults. Decoded with `xmtrace_decode.py --json` (`decoded.json` next to each
  log), cross-checked against the app's own log (`main-current`), `sysinfo.txt` (dmesg after exit) and the stock kernel
  modules in `extract/data/modules` (disassembled for this document).
- **Third-party material** (`rtsp replacement/src/*/..._abi.h`, `sensor_tables.h`) was used as a name table only, and
  checked against the recording. Where it is wrong, section 13 says so.

**Evidence marks.** Every decoded field carries one:
- **CONFIRMED** means the recording itself shows it: two calls agree (a phys address returned by one call and used by
  the next), the app's own log prints the value, or the measured behaviour fits (a timeout of 75 ms gives 77.7 ms calls).
- **INFERRED** means it comes from a third-party header, a kernel symbol name, kernel code read for this document, or the
  HiSilicon SDK the xmedia SDK derives from.
- **UNKNOWN** means not decoded.

`t` is seconds since the traced app started (`CLOCK_MONOTONIC`, taken at the call **entry**; a blocking call ends at
`t + dur`). Hex in `in`/`out` is argument memory in byte order. Values below are run1 unless noted.

---

## 0. Results in short

1. **The bring-up is deterministic.** run1 and run2 issue the same calls in the same order, with byte-identical hardware
   arguments: VB, SYS, VI, ISP, VPSS, VENC, RC, VUI, RGN, audio and all 196 sensor writes. Only these differ: the pid
   inside two `/proc` names and a GPIO pid, stack garbage in read-only arguments, a VENC buffer-id counter, frame
   sizes, and timestamps. Every milestone up to the stream start falls within 1 ms in the two runs; the stream loop
   starts 4 ms later in run2. All MMZ physical addresses are identical too.
2. **Topology** (CONFIRMED):
   - path: sensor → **VI dev 1** → **VI pipe 1** → **ISP pipe 1** → **VPSS group 1**. None of these is index 0.
   - `SYS_INIT` sets pipe 1 to `{1,1,0}` (VI→ISP online), all other pipes to `{0,1,0}`. The earlier review claimed
     `{0,1,0}` for every pipe.
   - MIPI: 2 lanes, RAW10, **678 Mbit/s** per lane (not 594).
   - frame rate: **20 fps**, set by VTS = 0x08ca (2250 lines).
   - VB: three pools only (2560x1920 ×3, 960x720 ×5, 640x360 ×5 = 29.0 MB), no RAW pool.
3. **The app pulses the sensor clock and reset itself.** It sends the same five `SYS_MOD_CTRL` calls as `enable_sensor`
   (24 MHz, reset held 347 µs). It does so 5 ms **after** its I2C probe, so the probe only works because the sensor is
   already clocked (S97media's `enable_sensor`, or the previous app run). A vendor-free pipeline must clock and reset
   the sensor before its first I2C access.
4. **Sensor init.** It is the third-party `xm_mis4001_2304x1728_25fps_regs` table, byte for byte, except one register
   pair:
   - `0x310c/0x310d` = 0x08/0xca (VTS 2250, 20 fps) instead of 0x07/0x08 (VTS 1800, 25 fps);
   - the table's two delays (35 ms, 3 ms) are kept.

   After the table come six AE sync registers and three mirror/flip passes. **No user-space I2C write follows**, in
   either run, through all seven IR switches (2 in run1, 5 in run2). AE runs in the ISP library and reaches the sensor via the kernel (the
   per-frame BE buffer, section 5.6). Nothing was hidden by rate limiting, because I2C keys are per register.
5. **Per frame, the ISP library fills one BE register buffer (one of 5, 0x2400 B) and the FE buffer (0x100 B).** It
   flushes both in full and hands them to the kernel: `GET_ALG_BUFF` → 2× `FLUSH_DCACHE_DIRTY` → `PUT_ALG_BUFF`.
   - **The contents are not in the recording.** All 51 MMZ snapshots of run2 (and the 7 of run1) visited 0 mappings and
     stored 0 bytes. The app maps MMZ only through `MMB_USER_REMAP(_CACHED)` ioctls, and xmtrace's snapshot table sees
     only `mmap()`.
   - So the BE images for day, night and the switches are still missing: the critical gap for ISP quality. Section 12
     has the tracer fix.
6. **VENC:**
   - chn 0: H.264 High 2560x1920.
   - chn 1: H.264 High 960x720.
   - both: VBR, GOP 20, 20/20 fps, IP QP delta 2. Max bit rate 4096 / 1536 kbit/s, set by `SET_CHN_ATTR` after create.
     QP max 40, min 22, I-frame max 36, min 20. All values match the app log.
   - chn 2: **MJPEG** (PT 1002) 960x720. Started and stopped at once; it never produced a frame.
   - The RC-param QP fields sit at +232..+244. The third-party header puts them 8 bytes too early.
7. **Only one kernel bind exists:** VPSS(1,0) → VENC 0.
   - VENC 1 is fed in user space: a thread acquires VPSS(1,1) and calls `SEND_FRAME`.
   - The AI path is VPSS(1,2) 640x360 → VGS (NV12 → RGBX8888) → NPU, every frame, with an open/close of
     `/dev/npu.0` per inference.
8. **The high-count calls:**
   - `SYS 0x80085904` = get the current PTS (µs, `sched_clock`), 3× per frame by the ISP library.
   - `SYS 0x40185920` = write text into a user `/proc` entry ("xmcl"/"svp" debug), 2× per NPU frame.
   - Neither programs hardware.
9. **Correction to the recording plan:** in **both** runs the room was dark.
   - The app set day at 50.92 s and switched itself to **night at 53.89 s**, 30 ticks of 100 ms later.
   - So run1's "steady day" and run2's "day 90-207 s" were **night** (IR on, night PQBin).
   - Real day only exists in run2 from 524.5 s (forced) to 665.5 s, when auto went back to night.
   - At a switch the device-call stream changes only by these:
     - a motor write `6 1`/`6 0`;
     - an fopen of the PQBin file;
     - one `SYS 0x8004590e` read;
     - in auto mode, the 10 Hz statistics reads start or stop.

   Everything else changes inside MMZ.
10. **The rate limit hid nothing of the bring-up:** every bring-up key stayed far below 200 occurrences. Per-frame keys
    are complete for the first 3-15 s of streaming (until 48.6-60.6 s), then sampled 1/500; run2 adds 2.5 s of full
    detail after each switch. Since every new key is recorded 200 times, no new kind of call can have been missed (section 11).

---

## 1. What the recording can and cannot show

| Seen | Not seen |
|---|---|
| every ioctl/open/close/read/write/mmap on device files, with argument bytes before and after | memory behind pointers inside arguments: VPSS frames written by ACQUIRE, VENC pack descriptors, NPU configs (`INIT_CFG`, `*_DDR_PROTECT`), AI/AO gain values, `/proc` text |
| I2C traffic from user space (I2C_RDWR and write()) | I2C sent by the kernel (ISP sensor sync at vsync) |
| the 4-byte `in`/`out` of small requests | `poll()`/`select()` (not hooked): the VENC loop waits in one before `QUERY_STATUS`, audio reads its FIFOs from shared memory |
| MMZ addresses and sizes (ALLOC/REMAP/FLUSH arguments) | MMZ **contents**: the snapshot feature only covers `mmap()`ed `/dev/mem`/`/dev/mmz_userdev`; the app uses `MMB_USER_REMAP` (0 bytes in 58 snapshots) |
| file names the app opens | contents of regular files (PQBin import goes to SysV shm) |

---

## 2. Threads

Thread order of first appearance is the same in both runs (tids differ). Roles are named from what they do:

| Role (json) | run1 tid | run2 tid | First call | What it does |
|---|---|---|---|---|
| main | 868 | 1925 | 0.000 s | start-up, GPIO, 100 ms day/night tick (reads ISP statistics only in auto mode), IR switch, teardown on SIGTERM |
| ptz_calibration | 879 | 1931 | 1.03 s | pan/tilt end-stop calibration (the app skips it when `/tmp/booted` exists) |
| media | 1060 | 2140 | 45.02 s | the whole media bring-up, then the VENC stream loop (chn 0 and 1) |
| isp | 1065 | 2145 | 45.12 s | ISP library: per-frame `WAIT_FRAME_START`, statistics, BE/FE buffers, PTS |
| npu_person | 1067 | 2147 | 45.25 s | YOLOv8 person/pet: VPSS(1,2) → VGS → NPU, every frame from 50.25 s |
| sd_feeder | 1066 | 2146 | 45.21 s | VPSS(1,1) 960x720 → `VENC_SEND_FRAME` chn 1, every frame |
| osd | 1069 | 2149 | 45.39 s | RGN clock overlays: canvas update once per second for the two time-stamp regions |
| sound_ai | 1072 | 2152 | 45.43 s | yamnet on the NPU, about every 3 s |
| prompt_playback | 1108 | 2160 | 50.79 s | start-up voice prompt: speaker amp GPIO 17 on, ACOMM ring, amp off at 54.18 s |
| led_blink | 1109 | 2161 | 50.79 s | status LEDs GPIO 19/21 at 1 Hz (bindlocal answers these) |
| media_packer | 1110 | 2162 | 50.89 s | one fopen of `/mnt/config/media_packer` (absent) |

---

## 3. Timeline and the gaps that matter

Phase starts (first marker record of each phase; `json:bringup.<run>.phases`):

| phase | run1 start (s) | run2 start (s) | delta (ms) |
|---|---|---|---|
| P00 app start: config files, popen | 0.0014 | 0.0013 | -0.0 |
| P01 pan/tilt end-stop calibration | 1.0259 | 1.0257 | -0.2 |
| P02 dev.ini, GPIO set-up (LEDs, button IRQ), SD block device | 14.0985 | 14.0981 | -0.3 |
| P03 30 s without device calls (vendor SD-card/network handling) | 15.0176 | 15.0170 | -0.6 |
| P04 sensor probe over I2C (0x3f fails, 0x30 = MIS4001) | 45.0237 | 45.0231 | -0.5 |
| P05 VB size queries, SYS_EXIT, VB_EXIT, VB_SET_CONFIG, SYS_INIT | 45.1095 | 45.1091 | -0.5 |
| P06 MMZ + logmpp, VI_INIT, VPSS_INIT, SYS link config | 45.1110 | 45.1105 | -0.5 |
| P07 sensor clock 24 MHz + reset pulse (SYS_MOD_CTRL) | 45.1130 | 45.1125 | -0.5 |
| P08 ISP pipe 1 open, statistics/alg buffers, first BE/FE image | 45.1147 | 45.1142 | -0.5 |
| P09 VI dev 1 MIPI 2-lane 678 Mbps, pipe 1, chn 0 | 45.1206 | 45.1201 | -0.5 |
| P10 MIS4001 register init, stream on, AE sync registers, mirror/flip | 45.1222 | 45.1218 | -0.5 |
| P11 VPSS group 1 + 3 channels | 45.1999 | 45.1991 | -0.8 |
| P12 VENC chn 0/1/2, rate control, bind, VUI | 45.2015 | 45.2007 | -0.8 |
| P13 VGS, user /proc entries, YOLOv8 model load into MMZ | 45.2076 | 45.2070 | -0.6 |
| P14 RGN OSD regions (6) | 45.2483 | 45.2475 | -0.8 |
| P15 audio AI/AO/ACOMM, mirror/flip re-applied | 45.3816 | 45.3815 | -0.1 |
| P16 VENC stream loop starts (first frames) | 45.5090 | 45.5131 | +4.2 |

Milestones (call entry times; blocking calls end at entry + duration):

| Milestone | run1 (s) | run2 (s) | Δ |
|---|---|---|---|
| sensor ID read OK (0x3000/0x3001 = 0x13 0x11) | 45.1079 | 45.1076 | -0.3 ms |
| `SYS_INIT` | 45.1109 | 45.1104 | -0.5 ms |
| sensor reset released | 45.1136 | 45.1131 | -0.5 ms |
| `ISP_OPEN_PIPE` | 45.1149 | 45.1144 | -0.5 ms |
| first `PUT_ALG_BUFF` (initial BE/FE image) | 45.1173 | 45.1169 | -0.5 ms |
| `VI_ENABLE_CHN` | 45.1219 | 45.1215 | -0.5 ms |
| first sensor write `0x300a=0x01` | 45.1222 | 45.1218 | -0.5 ms |
| stream on `0x3006=0x00` (end of the table) | 45.1842 | 45.1835 | -0.7 ms |
| first ISP frame start (3rd `WAIT_FRAME_START` returns) | 45.2874 | 45.2867 | -0.7 ms |
| `SYS_BIND` VPSS(1,0)→VENC 0 | 45.2074 | 45.2068 | -0.6 ms |
| first VPSS(1,1) frame (acquire returns) | 45.3266 | 45.3259 | -0.7 ms |
| first `VENC_GET_STREAM` chn 0 / chn 1 | 45.5103 / 45.5121 | 45.5144 / 45.5162 | +4 ms |
| first person-NPU inference | 50.2627 | 50.2655 | +3 ms |
| IR `6 0` (day) / `6 1` (night) | 50.9188 / 53.8928 | 50.9185 / 53.8931 | 0 |

**Timing that a replayer must respect:**

| What | Measured | Status |
|---|---|---|
| sensor reset pulse: `{0x3f,0x79,1}` → `{0x3f,0x79,0}` | 347 µs (enable_sensor: ≥ 200 µs) | CONFIRMED |
| after `0x300a=0x01, 0x3006=0x02` (soft reset + standby) before the table | 35.3 ms (third-party table: `usleep 35000`) | CONFIRMED |
| table: one `write()` of 3 bytes per register | ~150 µs each, 174 writes in 26.5 ms | CONFIRMED |
| after stream on `0x3006=0x00` before `0x4501=0xf0` | 3.25 ms (table: `usleep 3000`) | CONFIRMED |
| stream on → first ISP frame start | 103 ms. The two `WAIT_FRAME_START` calls before it return `0x80010006` after 77.7 ms each (75 ms timeout from `ISP_SET_PIPE_ATTR`) | CONFIRMED |
| frame period | 49-50 ms (20 fps) | CONFIRMED |
| `AI_ENABLE_DEV`, `AO_ENABLE_DEV` | block 14.7 ms and 20.0 ms | CONFIRMED |
| `VPSS_EXIT`, `VI_EXIT` (teardown) | block 56 ms each | CONFIRMED |
| mirror/flip re-application (two more passes at 45.43-45.50 s) | puts the sensor into standby for ~36 ms twice; one frame-start interval stretches to 68-73 ms | CONFIRMED; not needed by a replayer |

**Gaps that do not matter for media:**
- 1.0-14.1 s: pan/tilt calibration.
- 15.0-45.0 s: 30 s without any device call. The app's log continues with the SD-card mount ("formatting...") right
  after it. This is vendor SD/network handling, not a hardware wait.
- The media bring-up itself takes **0.40 s**, from `/dev/vb` open to the first stream.
- VENC holds frames from ~45.33 s. The app starts draining at 45.51 s, after the audio set-up.
- Person detection starts 5 s after the video.

---

## 4. The ordered sequence (media thread, run1), decoded

Every call of the media thread from the sensor probe to the first two frames of both H.264 channels. The six I2C
write groups are summarised here and listed in full in section 6. The other threads start in parallel:
- `isp`: 45.1226 s, `WAIT_FRAME_START`;
- `sd_feeder`: 45.2125 s, VPSS(1,1) acquire;
- `npu_person`: 45.2530 s, open `/dev/npu.0`, `GET_DDR_PROTECT`, `SET_DDR_PROTECT`, then idle until 50.25 s;
- `osd`: 45.3862 s;
- `sound_ai`: 45.4340 s, yamnet model load.

The complete interleaved list of all threads, with full argument hex and decoded fields for every record, is
`json:bringup.run1.records` (625 records) and `json:bringup.run2.records` (617). A one-line-per-call view is
`json:bringup.<run>.compact`.

Before 45.02 s (phases P00-P03): config files are opened. Then `popen("ps | grep start_led")`, `/dev/stepper0/1`
opened O_RDWR, and the calibration moves (section 5.12). After that, `dev.ini` and `/dev/gpio` set-up of pins 19, 21,
24, 23, 20, 17 and 16. Pin 16 gets a pid registration (answered by bindlocal) and the button IRQ (EALREADY). Several
set-ups return EALREADY (S04gpio did them). Last comes an open/close of `/dev/mmcblk1p2`.

| # | t (s) | gap ms | call | request | decoded arguments | ret |
|---|---|---|---|---|---|---|
| 1 | 45.0237 |  | open /dev/i2c-0 |  | flags 0x2 | fd 12 |
| 2 | 45.0238 | 0.1 | i2c-0 I2C_SLAVE_FORCE | `0x00000706` | address 0x3f | 0 |
| 3 | 45.0239 | 0.1 | i2c-0 I2C_RDWR | `0x00000707` | W 0x3f 03f0 R 0x3f  | -1 EAGAIN (41.9 ms) |
| 4 | 45.0659 | 42.0 | i2c-0 I2C_RDWR | `0x00000707` | W 0x3f 03f1 R 0x3f  | -1 EAGAIN (41.8 ms) |
| 5 | 45.1078 | 41.9 | close /dev/i2c-0 |  |  |  |
| 6 | 45.1078 | 0.0 | open /dev/i2c-0 |  | flags 0x2 | fd 12 |
| 7 | 45.1079 | 0.1 | i2c-0 I2C_SLAVE_FORCE | `0x00000706` | address 0x30 | 0 |
| 8 | 45.1079 | 0.0 | i2c-0 I2C_RDWR | `0x00000707` | W 0x30 3000 R 0x30 13 | 2 |
| 9 | 45.1082 | 0.2 | i2c-0 I2C_RDWR | `0x00000707` | W 0x30 3001 R 0x30 11 | 2 |
| 10 | 45.1083 | 0.2 | close /dev/i2c-0 |  |  |  |
| 11 | 45.1095 | 1.2 | open /dev/vb |  | flags 0x2 | fd 12 |
| 12 | 45.1097 | 0.2 | vb VB_GET_BUFFER_CONFIG | `0xc040420f` | 2560x1920 -> size 0x708000 | 0 |
| 13 | 45.1100 | 0.2 | vb VB_GET_BUFFER_CONFIG | `0xc040420f` | 960x720 -> size 0xfd200 | 0 |
| 14 | 45.1102 | 0.2 | vb VB_GET_BUFFER_CONFIG | `0xc040420f` | 640x360 -> size 0x54600 | 0 |
| 15 | 45.1103 | 0.2 | open /dev/sys |  | flags 0x2 | fd 13 |
| 16 | 45.1105 | 0.1 | sys SYS_EXIT | `0x00005901` |  | 0 |
| 17 | 45.1105 | 0.0 | close /dev/sys |  |  |  |
| 18 | 45.1106 | 0.1 | vb VB_EXIT | `0x0000420a` |  | 0 |
| 19 | 45.1106 | 0.0 | close /dev/vb |  |  |  |
| 20 | 45.1107 | 0.0 | open /dev/vb |  | flags 0x2 | fd 12 |
| 21 | 45.1107 | 0.1 | vb VB_SET_CONFIG | `0x40c84209` | supplement 1, max_pool_cnt 20; pools 7372800x3, 1036800x5, 345600x5 | 0 |
| 22 | 45.1109 | 0.1 | open /dev/sys |  | flags 0x2 | fd 13 |
| 23 | 45.1109 | 0.1 | sys SYS_INIT | `0xc0685900` | pipe 1 {1,1,0}, pipes 0,2-7 {0,1,0}, cfg_valid 1 | 0 |
| 24 | 45.1110 | 0.1 | open /dev/mmz_userdev |  | flags 0x2 | fd 14 |
| 25 | 45.1110 | 0.1 | open /dev/logmpp |  | flags 0x2 | fd 15 |
| 26 | 45.1111 | 0.1 | logmpp LOGMPP_GET_BUF_INFO | `0x80104c04` | -> phys 0x3c301000, 0x1000 | 0 |
| 27 | 45.1112 | 0.1 | mmz_userdev MMB_USER_REMAP | `0xc0506d14` | phys 0x3c301000 size 4096 -> VA 0xb67ef000 | 0 |
| 28 | 45.1113 | 0.1 | open /dev/vi |  | flags 0x0 | fd 16 |
| 29 | 45.1113 | 0.1 | vi VI_INIT | `0x00004901` |  | 0 |
| 30 | 45.1120 | 0.7 | open /dev/vpss |  | flags 0x0 | fd 17 |
| 31 | 45.1121 | 0.1 | vpss VPSS_INIT | `0x00005000` |  | 0 |
| 32 | 45.1125 | 0.4 | open /dev/venc |  | flags 0x2 | fd 18 |
| 33 | 45.1126 | 0.1 | sys SYS_SET_YUV2RGB_LINK_CFG | `0x4004591c` | 0 | 0 |
| 34 | 45.1127 | 0.1 | sys SYS_SET_OSD_LINK_CFG | `0x40045918` | 1 | 0 |
| 35 | 45.1130 | 0.3 | sys SYS_MOD_CTRL | `0xc00c5915` | {dev 9, op 0x3c, val 0} | 0 |
| 36 | 45.1131 | 0.1 | sys SYS_MOD_CTRL | `0xc00c5915` | {9, 0x3d clk set, 24000000} | 0 |
| 37 | 45.1132 | 0.1 | sys SYS_MOD_CTRL | `0xc00c5915` | {dev 9, op 0x3c, val 1} | 0 |
| 38 | 45.1132 | 0.0 | sys SYS_MOD_CTRL | `0xc00c5915` | {dev 63, op 0x79, val 1} | 0 |
| 39 | 45.1136 | 0.3 | sys SYS_MOD_CTRL | `0xc00c5915` | {dev 63, op 0x79, val 0} | 0 |
| 40 | 45.1136 | 0.1 | open /dev/i2c-0 |  | flags 0x2 | fd 19 |
| 41 | 45.1137 | 0.1 | i2c-0 I2C_SLAVE_FORCE | `0x00000706` | address 0x30 | 0 |
| 42 | 45.1147 | 1.0 | open /dev/isp |  | flags 0x0 | fd 20 |
| 43 | 45.1148 | 0.1 | isp ISP_BIND_FD | `0x40044d00` | pipe 1 | 0 |
| 44 | 45.1149 | 0.1 | isp ISP_OPEN_PIPE | `0x40b44d01` | 2304x1728, wdr 0, 0x110, sync {reg 2 B, val 1 B, reg 0x3006}, bus 0, addr 0x60 | 0 |
| 45 | 45.1153 | 0.4 | isp ISP_SET_PIPE_ATTR | `0x400c4d0e` | {30, 1, 75 ms} | 0 |
| 46 | 45.1154 | 0.1 | isp ISP_GET_STAT_BUFF_INFO | `0x80204d08` | -> BE stat 0x3decd000 0x17c8 x2, FE stat 0x3decc000 8 x1 | 0 |
| 47 | 45.1155 | 0.1 | mmz_userdev MMB_USER_REMAP_CACHED | `0xc0506d15` | phys 0x3decc000 size 8 -> VA 0xb67c1000 | 0 |
| 48 | 45.1155 | 0.1 | mmz_userdev MMB_USER_REMAP_CACHED | `0xc0506d15` | phys 0x3decd000 size 0x2f90 -> VA 0xb67be000 | 0 |
| 49 | 45.1157 | 0.1 | isp ISP_GET_PROC_BUFF_INFO | `0x80104d0b` | -> 0x3ded1000, 0x4000 | 0 |
| 50 | 45.1157 | 0.1 | mmz_userdev MMB_USER_REMAP_CACHED | `0xc0506d15` | phys 0x3ded1000 size 0x4000 -> VA 0xb679e000 | 0 |
| 51 | 45.1158 | 0.1 | isp ISP_GET_ALG_BUFF_INFO | `0x80204d04` | -> BE 0x3debe000 0x2400 x5, FE 0x3deca000 0x100 x1 | 0 |
| 52 | 45.1158 | 0.1 | mmz_userdev MMB_USER_REMAP_CACHED | `0xc0506d15` | phys 0x3deca000 size 256 -> VA 0xb679d000 | 0 |
| 53 | 45.1159 | 0.1 | mmz_userdev MMB_USER_REMAP_CACHED | `0xc0506d15` | phys 0x3debe000 size 0xb400 -> VA 0xb6791000 | 0 |
| 54 | 45.1171 | 1.2 | isp ISP_GET_ALG_BUFF | `0x80204d05` | BE 0 0x3debe000, FE 0x3deca000 | 0 |
| 55 | 45.1172 | 0.2 | mmz_userdev MMB_FLUSH_DCACHE_DIRTY | `0x400c6432` | phys 0x3deca000 VA 0xb679d000 size 256 | 0 |
| 56 | 45.1173 | 0.1 | mmz_userdev MMB_FLUSH_DCACHE_DIRTY | `0x400c6432` | phys 0x3debe000 VA 0xb6791000 size 0x2400 | 0 |
| 57 | 45.1173 | 0.0 | isp ISP_PUT_ALG_BUFF | `0x40204d06` | BE 0 0x3debe000, FE 0x3deca000 | 0 |
| 58 | 45.1174 | 0.1 | sys SYS_GET_CUR_PTS | `0x80085904` | -> 0x8393923 us | 0 |
| 59 | 45.1175 | 0.1 | isp ISP_LOCK | `0x00004d0c` |  | 0 |
| 60 | 45.1199 | 2.4 | isp ISP_UNLOCK | `0x00004d0d` |  | 0 |
| 61 | 45.1199 | 0.1 | sys SYS_GET_CUR_PTS | `0x80085904` | -> 0x83942fe us | 0 |
| 62 | 45.1205 | 0.5 | open /dev/vi |  | flags 0x0 | fd 21 |
| 63 | 45.1206 | 0.1 | vi VI_BIND_FD | `0x40044900` | 0x10000 | 0 |
| 64 | 45.1206 | 0.1 | vi VI_SET_DEV_CONFIG | `0x403c4903` | MIPI CSI, RAW10, 2 lanes, linear | 0 |
| 65 | 45.1210 | 0.3 | vi VI_SET_MIPI_PHY_CFG | `0x40044907` | 678 Mbit/s per lane | 0 |
| 66 | 45.1210 | 0.1 | vi VI_ENABLE_DEV | `0x00004905` |  | 0 |
| 67 | 45.1211 | 0.1 | vi VI_BIND_DEV_PIPE | `0x40044908` | pipe 1 | 0 |
| 68 | 45.1212 | 0.1 | open /dev/vi |  | flags 0x0 | fd 22 |
| 69 | 45.1212 | 0.1 | vi VI_BIND_FD | `0x40044900` | 256 | 0 |
| 70 | 45.1213 | 0.1 | vi VI_CREATE_PIPE | `0x4030490d` | 2304x1728, pix 0x110, 10 bit, bnr_en 1, fr -1/-1 | 0 |
| 71 | 45.1214 | 0.1 | vi VI_START_PIPE | `0x00004910` |  | 0 |
| 72 | 45.1217 | 0.2 | open /dev/vi |  | flags 0x0 | fd 23 |
| 73 | 45.1217 | 0.1 | vi VI_BIND_FD | `0x40044900` | 256 | 0 |
| 74 | 45.1218 | 0.1 | vi VI_SET_CHN_CONFIG | `0x402c4925` | 2304x1728, pix_fmt 2, depth 1, fr -1/-1 | 0 |
| 75 | 45.1219 | 0.1 | vi VI_GET_PIPE_CONFIG | `0x8030490f` | -> same as CREATE_PIPE | 0 |
| 76 | 45.1219 | 0.0 | vi VI_ENABLE_CHN | `0x00004929` |  | 0 |
| 77 | 45.1221 | 0.2 | sys SYS_MOD_CTRL | `0xc00c5915` | {9, 0x3e clk get} -> 24000000 | 0 |
| 78 | 45.1222 | 0.1 | i2c-0 write() x2 |  | 300a=01 3006=02 | 0.2 ms |
| 79 | 45.1577 | 35.3 | i2c-0 write() x174 |  | 174 register writes, first 4220=2b 4221=6b, last 4501=ff 3006=00 (section 6) | 26.5 ms |
| 80 | 45.1875 | 3.2 | i2c-0 write() x1 |  | 4501=f0 | 3 |
| 81 | 45.1982 | 10.7 | i2c-0 write() x6 |  | 3101=c5 3100=08 4007=c4 3102=01 401d=a0 4003=0b | 0.8 ms |
| 82 | 45.1991 | 0.2 | i2c-0 I2C_RDWR | `0x00000707` | W 0x30 3007 R 0x30 00 | 2 |
| 83 | 45.1993 | 0.2 | i2c-0 write() x3 |  | 300b=00 3007=00 300b=01 | 0.3 ms |
| 84 | 45.1998 | 0.1 | open /dev/vpss |  | flags 0x0 | fd 24 |
| 85 | 45.1999 | 0.1 | vpss VPSS_BIND_FD | `0x40045002` | 0x10000 | 0 |
| 86 | 45.2000 | 0.1 | vpss VPSS_CREATE_PIPE | `0x40585003` | 2304x1728, pix_fmt 2, nr_en 1, fr -1/-1 | 0 |
| 87 | 45.2001 | 0.1 | open /dev/vpss |  | flags 0x0 | fd 25 |
| 88 | 45.2002 | 0.1 | vpss VPSS_BIND_FD | `0x40045002` | 0x10000 | 0 |
| 89 | 45.2003 | 0.1 | vpss VPSS_SET_OCHN_CFG | `0x4034500a` | 2560x1920, pix_fmt 0, depth 1 | 0 |
| 90 | 45.2003 | 0.0 | open /dev/vpss |  | flags 0x0 | fd 26 |
| 91 | 45.2005 | 0.2 | vpss VPSS_BIND_FD | `0x40045002` | 0x10001 | 0 |
| 92 | 45.2005 | 0.1 | vpss VPSS_SET_OCHN_CFG | `0x4034500a` | 960x720, pix_fmt 0, depth 1 | 0 |
| 93 | 45.2006 | 0.0 | open /dev/vpss |  | flags 0x0 | fd 27 |
| 94 | 45.2006 | 0.1 | vpss VPSS_BIND_FD | `0x40045002` | 0x10002 | 0 |
| 95 | 45.2007 | 0.0 | vpss VPSS_SET_OCHN_CFG | `0x4034500a` | 640x360, pix_fmt 0, depth 1 | 0 |
| 96 | 45.2007 | 0.0 | vpss VPSS_ENABLE_OCHN | `0x0000500d` |  | 0 |
| 97 | 45.2008 | 0.1 | vpss VPSS_ENABLE_OCHN | `0x0000500d` |  | 0 |
| 98 | 45.2008 | 0.0 | vpss VPSS_ENABLE_OCHN | `0x0000500d` |  | 0 |
| 99 | 45.2009 | 0.1 | vpss VPSS_START_PIPE | `0x00005005` |  | 0 |
| 100 | 45.2014 | 0.5 | open /dev/venc |  | flags 0x2 | fd 28 |
| 101 | 45.2015 | 0.1 | venc VENC_SET_CHN | `0x4004450c` | chn 0 | 0 |
| 102 | 45.2016 | 0.1 | open /dev/venc |  | flags 0x1002 | fd 29 |
| 103 | 45.2016 | 0.1 | venc VENC_CREATE_CHN | `0x40684500` | H.264 High 2560x1920, buf 0x384000, VBR gop 20, 20/20 fps, max 2560 kbit/s | 0 |
| 104 | 45.2021 | 0.5 | venc VENC_GET_BUF_INFO | `0x80204509` | -> ring 0x3e496000 size 0x384000 PT 96 id 0x1125 | 0 |
| 105 | 45.2028 | 0.7 | mmap /dev/venc (fd 29) |  | len 0x708000 offset 0x3e496000 | 0xb5e70000 |
| 106 | 45.2029 | 0.1 | venc VENC_GET_CHN_ATTR | `0xc0684531` | -> current attr | 0 |
| 107 | 45.2034 | 0.6 | venc VENC_GET_RC_PARAM | `0xc1104503` | -> defaults (qp 51/24, I 51/24, change_pos 90, reenc 2) | 0 |
| 108 | 45.2035 | 0.1 | venc VENC_SET_RC_PARAM | `0x41104502` | change_pos 80, reenc 0, qp 45/40, I 36/28 | 0 |
| 109 | 45.2036 | 0.1 | venc VENC_START_RECV | `0x40044504` | -1 (unlimited) | 0 |
| 110 | 45.2040 | 0.4 | open /dev/venc |  | flags 0x2 | fd 30 |
| 111 | 45.2041 | 0.1 | venc VENC_SET_CHN | `0x4004450c` | chn 1 | 0 |
| 112 | 45.2041 | 0.1 | venc VENC_CREATE_CHN | `0x40684500` | H.264 High 960x720, buf 0x7e900, VBR gop 20, 20/20 fps, max 1024 kbit/s | 0 |
| 113 | 45.2046 | 0.5 | venc VENC_GET_BUF_INFO | `0x80204509` | -> ring 0x3f0b0000 size 0x7f000 PT 96 id 0x1126 | 0 |
| 114 | 45.2048 | 0.2 | mmap /dev/venc (fd 29) |  | len 0xfe000 offset 0x3f0b0000 | 0xb5d72000 |
| 115 | 45.2049 | 0.0 | venc VENC_GET_CHN_ATTR | `0xc0684531` | -> current attr | 0 |
| 116 | 45.2049 | 0.1 | venc VENC_GET_RC_PARAM | `0xc1104503` | -> defaults (qp 51/24, I 51/24, change_pos 90, reenc 2) | 0 |
| 117 | 45.2050 | 0.1 | venc VENC_SET_RC_PARAM | `0x41104502` | change_pos 80, reenc 0, qp 45/40, I 36/28 | 0 |
| 118 | 45.2050 | 0.1 | venc VENC_START_RECV | `0x40044504` | -1 (unlimited) | 0 |
| 119 | 45.2053 | 0.2 | open /dev/venc |  | flags 0x2 | fd 31 |
| 120 | 45.2054 | 0.1 | venc VENC_SET_CHN | `0x4004450c` | chn 2 | 0 |
| 121 | 45.2055 | 0.1 | venc VENC_CREATE_CHN | `0x40684500` | MJPEG (PT 1002) 960x720, buf 0xa8c00, rc mode 8 {20, 20, 30} | 0 |
| 122 | 45.2057 | 0.2 | venc VENC_GET_BUF_INFO | `0x80204509` | -> ring 0x3f2d5000 size 0xa9000 PT 1002 id 0x1127 | 0 |
| 123 | 45.2058 | 0.1 | mmap /dev/venc (fd 29) |  | len 0x152000 offset 0x3f2d5000 | 0xb5c20000 |
| 124 | 45.2058 | 0.0 | venc VENC_GET_CHN_ATTR | `0xc0684531` | -> current attr | 0 |
| 125 | 45.2059 | 0.1 | venc VENC_GET_RC_PARAM | `0xc1104503` | -> defaults (qp 51/24, I 51/24, change_pos 90, reenc 2) | 0 |
| 126 | 45.2060 | 0.1 | venc VENC_START_RECV | `0x40044504` | -1 (unlimited) | 0 |
| 127 | 45.2060 | 0.1 | venc VENC_GET_CHN_ATTR | `0xc0684531` | -> current attr | 0 |
| 128 | 45.2061 | 0.1 | venc VENC_SET_CHN_ATTR | `0x40684530` | H.264 High 2560x1920, buf 0x384000, VBR gop 20, 20/20 fps, max 4096 kbit/s | 0 |
| 129 | 45.2061 | 0.1 | venc VENC_GET_RC_PARAM | `0xc1104503` | -> defaults (qp 51/24, I 51/24, change_pos 90, reenc 2) | 0 |
| 130 | 45.2065 | 0.3 | venc VENC_SET_RC_PARAM | `0x41104502` | change_pos 90, reenc 0, qp 40/22, I 36/20 | 0 |
| 131 | 45.2067 | 0.3 | venc VENC_GET_CHN_ATTR | `0xc0684531` | -> current attr | 0 |
| 132 | 45.2068 | 0.1 | venc VENC_SET_CHN_ATTR | `0x40684530` | H.264 High 960x720, buf 0x7e900, VBR gop 20, 20/20 fps, max 1536 kbit/s | 0 |
| 133 | 45.2069 | 0.1 | venc VENC_GET_RC_PARAM | `0xc1104503` | -> defaults (qp 51/24, I 51/24, change_pos 90, reenc 2) | 0 |
| 134 | 45.2071 | 0.2 | venc VENC_SET_RC_PARAM | `0x41104502` | change_pos 90, reenc 0, qp 40/22, I 36/20 | 0 |
| 135 | 45.2073 | 0.2 | venc VENC_STOP_RECV | `0x00004505` |  | 0 |
| 136 | 45.2074 | 0.0 | sys SYS_BIND | `0x40185905` | VPSS(1,0) -> VENC(0,0) | 0 |
| 137 | 45.2074 | 0.1 | venc VENC_GET_H264_VUI | `0x801c451c` | -> timing_info 0 | 0 |
| 138 | 45.2075 | 0.1 | venc VENC_SET_H264_VUI | `0x401c451b` | timing_info 1, 1000/40000 (20 fps) | 0 |
| 139 | 45.2075 | 0.1 | venc VENC_GET_H264_VUI | `0x801c451c` | -> timing_info 0 | 0 |
| 140 | 45.2076 | 0.0 | venc VENC_SET_H264_VUI | `0x401c451b` | timing_info 1, 1000/40000 (20 fps) | 0 |
| 141 | 45.2076 | 0.0 | open /dev/vgs |  | flags 0x2 | fd 32 |
| 142 | 45.2082 | 0.5 | sys SYS_CREATE_USER_PROC | `0xc040591e` | "xmcl.<pid>" (name + app pid), text buffer 4096 B | 0 |
| 143 | 45.2083 | 0.1 | sys SYS_CREATE_USER_PROC | `0xc040591e` | "svp_<pid>" (name + app pid), text buffer 0x4000 B | 0 |
| 144 | 45.2325 | 24.2 | open /mnt/data/models/yolov8_person_pet_640x360_rgb888hwc.bin |  | file | fd 33 |
| 145 | 45.2328 | 0.2 | open /mnt/data/models/yolov8_person_pet_640x360_rgb888hwc.bin |  | file | fd 33 |
| 146 | 45.2350 | 2.2 | mmz_userdev MMB_ALLOC | `0xc0506d0a` | "inst_buf" size 3280 -> phys 0x3f380000 | 0 |
| 147 | 45.2351 | 0.1 | mmz_userdev MMB_USER_REMAP | `0xc0506d14` | phys 0x3f380000 size 3280 -> VA 0xb58c6000 | 0 |
| 148 | 45.2352 | 0.1 | mmz_userdev MMB_USER_UNMAP | `0xc0506d16` | VA 0xb58c6000 | 0 |
| 149 | 45.2352 | 0.1 | mmz_userdev MMB_FREE | `0x40506d0c` | phys 0x3f380000 | 0 |
| 150 | 45.2353 | 0.1 | mmz_userdev MMB_ALLOC | `0xc0506d0a` | "npu_work_mem" size 0x200000 -> phys 0x3f380000 | 0 |
| 151 | 45.2353 | 0.0 | mmz_userdev MMB_USER_REMAP_CACHED | `0xc0506d15` | phys 0x3f380000 size 0x200000 -> VA 0xb56c7000 | 0 |
| 152 | 45.2356 | 0.3 | open /mnt/data/models/yolov8_person_pet_640x360_rgb888hwc.bin |  | file | fd 33 |
| 153 | 45.2357 | 0.1 | mmz_userdev MMB_ALLOC | `0xc0506d0a` | "model_buf" size 0xaaeb8 -> phys 0x3f580000 | 0 |
| 154 | 45.2358 | 0.1 | mmz_userdev MMB_USER_REMAP | `0xc0506d14` | phys 0x3f580000 size 0xaaeb8 -> VA 0xb561c000 | 0 |
| 155 | 45.2359 | 0.1 | open /mnt/data/models/yolov8_person_pet_640x360_rgb888hwc.bin |  | file | fd 33 |
| 156 | 45.2371 | 1.2 | mmz_userdev MMB_ALLOC | `0xc0506d0a` | "npu_buf" size 0xaa0d8 -> phys 0x3f62b000 | 0 |
| 157 | 45.2372 | 0.1 | mmz_userdev MMB_USER_REMAP | `0xc0506d14` | phys 0x3f62b000 size 0xaa0d8 -> VA 0xb5570000 | 0 |
| 158 | 45.2421 | 5.0 | mmz_userdev MMB_VIRT_GET_PHYS | `0xc0506d17` | VA 0xb56c7000 -> phys 0x3f380001 | 0 |
| 159 | 45.2458 | 3.7 | mmz_userdev MMB_USER_UNMAP | `0xc0506d16` | VA 0xb561c000 | 0 |
| 160 | 45.2459 | 0.1 | mmz_userdev MMB_FREE | `0x40506d0c` | phys 0x3f580000 | 0 |
| 161 | 45.2460 | 0.1 | mmz_userdev MMB_ALLOC | `0xc0506d0a` | "svp_rgb_mem" size 0xe1000 -> phys 0x3f6d6000 | 0 |
| 162 | 45.2460 | 0.1 | mmz_userdev MMB_USER_REMAP | `0xc0506d14` | phys 0x3f6d6000 size 0xe1000 -> VA 0xb548f000 | 0 |
| 163 | 45.2476 | 1.6 | sys SYS_WRITE_USER_PROC | `0x40185920` | proc 1, 502 B | 0 |
| 164 | 45.2478 | 0.2 | sys SYS_WRITE_USER_PROC | `0x40185920` | proc 1, 502 B | 0 |
| 165 | 45.2483 | 0.4 | open /dev/rgn |  | flags 0x2 | fd 33 |
| 166 | 45.2484 | 0.2 | open /mnt/data/logo_3k.argb |  | file | fd 34 |
| 167 | 45.2494 | 1.0 | open /mnt/data/Perfect DOS VGA 437.ttf |  | file | fd 34 |
| 168 | 45.3198 | 70.4 | rgn RGN_CREATE | `0x40205200` | handle 0 1024x74 fmt 0xc0 | 0 |
| 169 | 45.3205 | 0.7 | rgn RGN_ATTACH_TO_CHN | `0x40805206` | handle 0 -> VPSS(1,0) at (768,1826) | 0 |
| 170 | 45.3206 | 0.1 | rgn RGN_GET_CANVAS | `0xc0305208` | handle 0 -> canvas 0x3f580000 size 0x25000 stride 2048 | 0 |
| 171 | 45.3207 | 0.1 | mmz_userdev MMB_USER_REMAP | `0xc0506d14` | phys 0x3f580000 size 0x25000 -> VA 0xb4f5a000 | 0 |
| 172 | 45.3215 | 0.8 | rgn RGN_UPDATE_CANVAS | `0x4004520a` | handle 0 | 0 |
| 173 | 45.3219 | 0.3 | rgn RGN_CREATE | `0x40205200` | handle 1 352x74 fmt 0xc0 | 0 |
| 174 | 45.3223 | 0.4 | rgn RGN_ATTACH_TO_CHN | `0x40805206` | handle 1 -> VPSS(1,0) at (24,1826) | 0 |
| 175 | 45.3225 | 0.2 | rgn RGN_GET_CANVAS | `0xc0305208` | handle 1 -> canvas 0x3f5a5000 size 0xcb80 stride 704 | 0 |
| 176 | 45.3226 | 0.1 | mmz_userdev MMB_USER_REMAP | `0xc0506d14` | phys 0x3f5a5000 size 0xcb80 -> VA 0xb56b3000 | 0 |
| 177 | 45.3231 | 0.5 | rgn RGN_UPDATE_CANVAS | `0x4004520a` | handle 1 | 0 |
| 178 | 45.3234 | 0.3 | rgn RGN_CREATE | `0x40205200` | handle 2 304x100 fmt 0xc0 | 0 |
| 179 | 45.3238 | 0.4 | rgn RGN_ATTACH_TO_CHN | `0x40805206` | handle 2 -> VPSS(1,0) at (2230,1790) | 0 |
| 180 | 45.3239 | 0.1 | rgn RGN_GET_CANVAS | `0xc0305208` | handle 2 -> canvas 0x3f5b2000 size 0xed80 stride 608 | 0 |
| 181 | 45.3240 | 0.1 | mmz_userdev MMB_USER_REMAP | `0xc0506d14` | phys 0x3f5b2000 size 0xed80 -> VA 0xb4f4b000 | 0 |
| 182 | 45.3243 | 0.3 | rgn RGN_UPDATE_CANVAS | `0x4004520a` | handle 2 | 0 |
| 183 | 45.3248 | 0.5 | open /mnt/data/Perfect DOS VGA 437.ttf |  | file | fd 35 |
| 184 | 45.3749 | 50.1 | rgn RGN_CREATE | `0x40205200` | handle 3 336x24 fmt 0xc0 | 0 |
| 185 | 45.3753 | 0.4 | rgn RGN_ATTACH_TO_CHN | `0x40805206` | handle 3 -> VPSS(1,1) at (312,688) | 0 |
| 186 | 45.3754 | 0.1 | rgn RGN_GET_CANVAS | `0xc0305208` | handle 3 -> canvas 0x3f5c1000 size 0x3f00 stride 672 | 0 |
| 187 | 45.3755 | 0.1 | mmz_userdev MMB_USER_REMAP | `0xc0506d14` | phys 0x3f5c1000 size 0x3f00 -> VA 0xb56af000 | 0 |
| 188 | 45.3759 | 0.4 | rgn RGN_UPDATE_CANVAS | `0x4004520a` | handle 3 | 0 |
| 189 | 45.3761 | 0.3 | rgn RGN_CREATE | `0x40205200` | handle 4 112x24 fmt 0xc0 | 0 |
| 190 | 45.3770 | 0.9 | rgn RGN_ATTACH_TO_CHN | `0x40805206` | handle 4 -> VPSS(1,1) at (8,688) | 0 |
| 191 | 45.3771 | 0.1 | rgn RGN_GET_CANVAS | `0xc0305208` | handle 4 -> canvas 0x3f5c5000 size 0x1500 stride 224 | 0 |
| 192 | 45.3772 | 0.1 | mmz_userdev MMB_USER_REMAP | `0xc0506d14` | phys 0x3f5c5000 size 0x1500 -> VA 0xb56ad000 | 0 |
| 193 | 45.3775 | 0.3 | rgn RGN_UPDATE_CANVAS | `0x4004520a` | handle 4 | 0 |
| 194 | 45.3778 | 0.4 | rgn RGN_CREATE | `0x40205200` | handle 5 144x48 fmt 0xc0 | 0 |
| 195 | 45.3781 | 0.3 | rgn RGN_ATTACH_TO_CHN | `0x40805206` | handle 5 -> VPSS(1,1) at (806,660) | 0 |
| 196 | 45.3782 | 0.1 | rgn RGN_GET_CANVAS | `0xc0305208` | handle 5 -> canvas 0x3f5c7000 size 0x3600 stride 288 | 0 |
| 197 | 45.3783 | 0.1 | mmz_userdev MMB_USER_REMAP | `0xc0506d14` | phys 0x3f5c7000 size 0x3600 -> VA 0xb4f47000 | 0 |
| 198 | 45.3812 | 2.9 | rgn RGN_UPDATE_CANVAS | `0x4004520a` | handle 5 | 0 |
| 199 | 45.3816 | 0.4 | open /dev/ai |  | flags 0x2 | fd 35 |
| 200 | 45.3818 | 0.2 | open /dev/ao |  | flags 0x2 | fd 36 |
| 201 | 45.3819 | 0.1 | open /dev/adec |  | flags 0x2 | fd 37 |
| 202 | 45.3820 | 0.1 | open /dev/aenc |  | flags 0x2 | fd 38 |
| 203 | 45.3821 | 0.1 | ai AI_GET_DEFAULT_ATTR | `0xc0545a00` | 8000 Hz mono 16 bit, 160 samples, depth 16 | 0 |
| 204 | 45.3821 | 0.1 | ai AI_SET_DEV_ATTR | `0x40545a01` | 8000 Hz mono 16 bit, 160 samples, depth 16 | 0 |
| 205 | 45.3822 | 0.1 | ai AI_ENABLE_DEV | `0xc0045a04` | dev 0 | 0 (14.7 ms) |
| 206 | 45.3970 | 14.8 | ai AI_CREATE_CHN | `0x40085a06` | dev 0 chn 0 | 0 |
| 207 | 45.3971 | 0.1 | ai AI_GET_DEV_ATTR | `0xc0545a02` | 8000 Hz mono 16 bit, 160 samples, depth 16 | 0 |
| 208 | 45.3972 | 0.1 | open /dev/acomm |  | flags 0x2 | fd 39 |
| 209 | 45.3973 | 0.1 | acomm ACOMM_MEM_BIND | `0xc0285302` | id 0x1e0100 -> 3084 B, phys 0x3f5cc000 | 0 |
| 210 | 45.3974 | 0.1 | mmz_userdev MMB_USER_REMAP | `0xc0506d14` | phys 0x3f5cc000 size 3084 -> VA 0xb56ac000 | 0 |
| 211 | 45.3975 | 0.1 | ai AI_GET_SHARE_MODE | `0xc0045a12` | -> 0 | 0 |
| 212 | 45.3976 | 0.1 | open /dev/acomm |  | flags 0x2 | fd 40 |
| 213 | 45.3977 | 0.1 | acomm ACOMM_MEM_ADD | `0x40285300` | type 1, 3084 B, VA 0xb58c7e00, phys 0x0, id 0x1e0200 | 0 |
| 214 | 45.3977 | 0.1 | ai AI_GET_PROC_PHYADDR | `0xc0105a0a` | -> proc phys 0x3f5cd000 | 0 |
| 215 | 45.3978 | 0.1 | mmz_userdev MMB_USER_REMAP | `0xc0506d14` | phys 0x3f5cd000 size 616 -> VA 0xb4d45000 | 0 |
| 216 | 45.3983 | 0.5 | acomm ACOMM_MEM_WAKEUP | `0xc0085304` | id 0x1e0100 | 0 |
| 217 | 45.3984 | 0.2 | acomm ACOMM_MEM_WAKEUP | `0xc0085304` | id 0x1e0100 | 0 |
| 218 | 45.3988 | 0.4 | acomm ACOMM_MEM_WAKEUP | `0xc0085304` | id 0x1e0100 | 0 |
| 219 | 45.3989 | 0.1 | ai AI_VQE_ENABLE | `0xc0105a0b` | {0, 0, 1, 1} | 0 |
| 220 | 45.3990 | 0.1 | open /dev/acomm |  | flags 0x2 | fd 41 |
| 221 | 45.3991 | 0.1 | acomm ACOMM_MEM_BIND | `0xc0285302` | id 0x1e0400 -> 3084 B, phys 0x3f5cf000 | 0 |
| 222 | 45.3992 | 0.1 | mmz_userdev MMB_USER_REMAP | `0xc0506d14` | phys 0x3f5cf000 size 3084 -> VA 0xb4b44000 | 0 |
| 223 | 45.3997 | 0.5 | ai AI_ENABLE_CHN | `0x40085a08` | dev 0 chn 0 | 0 |
| 224 | 45.3998 | 0.1 | ai AI_SET_DEV_PARAM | `0xc00c5a0f` | param 0x20000001, value behind a pointer | 0 |
| 225 | 45.3999 | 0.1 | ao AO_GET_DEF_ATTR | `0xc0345800` | -> default 16000 Hz, depth 10, 160 | 0 |
| 226 | 45.3999 | 0.1 | ao AO_SET_DEV_ATTR | `0xc0345801` | 8000 Hz mono 16 bit, depth 10, 160 | 0 |
| 227 | 45.4000 | 0.1 | ao AO_GET_DEV_ATTR | `0xc0345802` | 8000 Hz mono 16 bit, depth 10, 160 | 0 |
| 228 | 45.4001 | 0.1 | ao AO_ENABLE_DEV | `0xc0045804` | dev 0 | 0 (20.0 ms) |
| 229 | 45.4202 | 20.1 | ao AO_CREATE_CHN | `0xc0085807` | dev 0 chn 0 | 0 |
| 230 | 45.4204 | 0.2 | ao AO_GET_CHN_PROC | `0xc010580d` | -> proc phys 0x3f5d1000 | 0 |
| 231 | 45.4205 | 0.1 | mmz_userdev MMB_USER_REMAP | `0xc0506d14` | phys 0x3f5d1000 size 572 -> VA 0xb4b43000 | 0 |
| 232 | 45.4206 | 0.1 | open /dev/acomm |  | flags 0x2 | fd 42 |
| 233 | 45.4207 | 0.1 | mmz_userdev MMB_ALLOC | `0xc0506d0a` | "notify_wr_mem" size 0x1d24 -> phys 0x3f5d2000 | 0 |
| 234 | 45.4207 | 0.1 | mmz_userdev MMB_USER_REMAP | `0xc0506d14` | phys 0x3f5d2000 size 0x1d24 -> VA 0xb4b41000 | 0 |
| 235 | 45.4208 | 0.1 | acomm ACOMM_MEM_ADD | `0x40285300` | type 0, 0x1d24 B, VA 0xb4b41000, phys 0x3f5d2000, id 0x1f0200 | 0 |
| 236 | 45.4209 | 0.1 | open /dev/acomm |  | flags 0x2 | fd 43 |
| 237 | 45.4212 | 0.3 | ao AO_ENABLE_CHN | `0xc0085809` | dev 0 chn 0 | 0 |
| 238 | 45.4220 | 0.7 | gpio GPIO_SETUP | `0x00000001` | group 0 pin 17 val 1 | -1 EALREADY (8.2 ms) |
| 239 | 45.4303 | 8.3 | gpio GPIO_SET_VALUE | `0x00000006` | group 0 pin 17 val 0 | 0 |
| 240 | 45.4305 | 0.2 | i2c-0 write() x1 |  | 3006=02 | 3 |
| 241 | 45.4668 | 36.3 | i2c-0 I2C_RDWR | `0x00000707` | W 0x30 3007 R 0x30 00 | 2 |
| 242 | 45.4671 | 0.3 | i2c-0 write() x5 |  | 300b=00 3007=00 300b=01 3006=00 3006=02 | 0.7 ms |
| 243 | 45.5034 | 35.6 | i2c-0 I2C_RDWR | `0x00000707` | W 0x30 3007 R 0x30 00 | 2 |
| 244 | 45.5036 | 0.3 | i2c-0 write() x4 |  | 300b=00 3007=00 300b=01 3006=00 | 0.5 ms |
| 245 | 45.5071 | 3.0 | ai AI_SET_DEV_PARAM | `0xc00c5a0f` | param 0x20000001, value behind a pointer | 0 (1.2 ms) |
| 246 | 45.5086 | 1.5 | ao AO_SET_DEV_PARAM | `0xc00c5806` | param 0x3000002, value behind a pointer | 0 |
| 247 | 45.5090 | 0.4 | venc VENC_QUERY_STATUS | `0x80584508` | -> cur packs 4 | 0 |
| 248 | 45.5091 | 0.1 | venc VENC_GET_BUF_INFO | `0x80204509` | -> ring 0x3e496000 size 0x384000 PT 96 id 0x1125 | 0 |
| 249 | 45.5096 | 0.6 | munmap |  | 0xb5e70000 len 0x708000 | 0 |
| 250 | 45.5102 | 0.6 | mmap /dev/venc (fd 29) |  | len 0x708000 offset 0x3e496000 | 0xb5e70000 |
| 251 | 45.5103 | 0.1 | venc VENC_GET_STREAM | `0xc1884506` | pack ptr, capacity 4 -> packs 4, seq 0 | 0 |
| 252 | 45.5108 | 0.5 | venc VENC_RELEASE_STREAM | `0x41804507` | packs 4 seq 0 (echo) | 0 |
| 253 | 45.5112 | 0.4 | acomm ACOMM_MEM_STATUS | `0xc0045305` | -> 0 | 0 |
| 254 | 45.5113 | 0.1 | open /dev/acomm |  | flags 0x2 | fd 45 |
| 255 | 45.5115 | 0.2 | acomm ACOMM_MEM_BIND | `0xc0285302` | id 0x1e0200 -> 3084 B, phys 0x0 | 0 |
| 256 | 45.5118 | 0.2 | venc VENC_QUERY_STATUS | `0x80584508` | -> cur packs 4 | 0 |
| 257 | 45.5118 | 0.1 | venc VENC_GET_BUF_INFO | `0x80204509` | -> ring 0x3f0b0000 size 0x7f000 PT 96 id 0x1126 | 0 |
| 258 | 45.5120 | 0.1 | munmap |  | 0xb5d72000 len 0xfe000 | 0 |
| 259 | 45.5121 | 0.1 | mmap /dev/venc (fd 29) |  | len 0xfe000 offset 0x3f0b0000 | 0xb5d72000 |
| 260 | 45.5121 | 0.0 | venc VENC_GET_STREAM | `0xc1884506` | pack ptr, capacity 4 -> packs 4, seq 0 | 0 |
| 261 | 45.5123 | 0.1 | venc VENC_RELEASE_STREAM | `0x41804507` | packs 4 seq 0 (echo) | 0 |
| 262 | 45.5125 | 0.2 | venc VENC_QUERY_STATUS | `0x80584508` | -> cur packs 1 | 0 |
| 263 | 45.5127 | 0.2 | venc VENC_GET_BUF_INFO | `0x80204509` | -> ring 0x3e496000 size 0x384000 PT 96 id 0x1125 | 0 |
| 264 | 45.5127 | 0.1 | venc VENC_GET_STREAM | `0xc1884506` | pack ptr, capacity 1 -> packs 1, seq 1 | 0 |
| 265 | 45.5128 | 0.1 | venc VENC_RELEASE_STREAM | `0x41804507` | packs 1 seq 1 (echo) | 0 |
| 266 | 45.5129 | 0.1 | venc VENC_QUERY_STATUS | `0x80584508` | -> cur packs 1 | 0 |
| 267 | 45.5130 | 0.1 | venc VENC_GET_BUF_INFO | `0x80204509` | -> ring 0x3f0b0000 size 0x7f000 PT 96 id 0x1126 | 0 |
| 268 | 45.5130 | 0.1 | venc VENC_GET_STREAM | `0xc1884506` | pack ptr, capacity 1 -> packs 1, seq 1 | 0 |
| 269 | 45.5131 | 0.1 | venc VENC_RELEASE_STREAM | `0x41804507` | packs 1 seq 1 (echo) | 0 |

Open flags: `0x2` O_RDWR, `0x0` O_RDONLY, `0x1002` O_RDWR|O_DSYNC. The O_RDWR|O_DSYNC fd is the second `/dev/venc`
fd, used only for the stream-ring mmaps. VI, VPSS and ISP are opened read-only.

---

## 5. Per device

### 5.1 `/dev/sys` (xm_common.ko `sys_ioctl` 0x311c)

| Request | Name | Arguments (recorded) | Status |
|---|---|---|---|
| `0x00005901` | SYS_EXIT | none. At start, after the VB size queries; also the second-last teardown call | CONFIRMED |
| `0xc0685900` | SYS_INIT | 8 × `{vicap_viproc, viproc_vpss, gdc_vpss}` + cfg_valid 1. **pipe 1 = {1,1,0}**, pipes 0, 2-7 = {0,1,0} | values CONFIRMED, field names INFERRED (third-party) |
| `0x4004591c` | SET_YUV2RGB_LINK_CFG | 0 (stored at sys+0xc4, read by `drv_sys_get_yuv2rgb_link_cfg`) | INFERRED (kernel symbols) |
| `0x40045918` | SET_OSD_LINK_CFG | 1 (`sys_set_osd_link_reg`) | INFERRED |
| `0xc00c5915` | SYS_MOD_CTRL `{dev, op, value}` | `{9,0x3c,0}` clock off; `{9,0x3d,24000000}`; `{9,0x3c,1}` clock on; `{0x3f,0x79,1}` reset assert; 347 µs; `{0x3f,0x79,0}` release; after VI start `{9,0x3e,<stack>}` → 24000000 | CONFIRMED |
| `0x40185905` | SYS_BIND `{src mod,dev,chn; dst mod,dev,chn}` | `{9 VPSS, 1, 0} → {18 VENC, 0, 0}` | CONFIRMED |
| `0x80085904` | GET_CUR_PTS | out u64 µs = `sched_clock()/1000` + sync offset (`drv_sys_get_timestamp`); ~0.29 s ahead of CLOCK_MONOTONIC | CONFIRMED (values), INFERRED (formula from kernel code) |
| `0xc040591e` | CREATE_USER_PROC (64 B) | name `xmcl.<pid>` (text buffer 0x1000) and `svp_<pid>` (0x4000); the rest is app pointers | INFERRED (kernel: `osal_create_proc_entry` + kmalloc(+56)) |
| `0x40185920` | WRITE_USER_PROC (24 B) | `{u8 id, ?, u64 user text ptr, u32 len, ?}`; kernel copies the text into the entry | INFERRED (kernel code) |
| `0x4004591f` | REMOVE_USER_PROC | id; teardown | INFERRED |
| `0x8004590e` | read sys .data+0x15c | returns 1 in both runs; read once at each IR switch by the main thread | name UNKNOWN, behaviour CONFIRMED |

The kernel also implements `0x4004590d` (set the word `0x8004590e` reads), `0x40045911` set timezone (±86400 s),
`0x4004591a` VGS link cfg and the `0x8004591x` getters. The app does not call them.

### 5.2 `/dev/vb` (xm_common.ko `base_ioctl`)

| Request | Name | Recorded |
|---|---|---|
| `0xc040420f` | VB_GET_BUFFER_CONFIG, a size calculator (`vb_get_buffer_config`) | in `{+16 w, +20 h, +24 align 16}` → out `{+28 total, +48 total, +52 luma, +56 stride}`: 2560x1920 → 7,372,800; 960x720 → 1,036,800; 640x360 → 345,600 (= w·h·3/2) CONFIRMED |
| `0x0000420a` | **VB_EXIT**: frees all pools and clears the config (kernel 0x1ab4) | at start, between SYS_EXIT and SET_CONFIG; last call of teardown. CONFIRMED. The third-party header calls it VB_INIT, wrongly |
| `0x40c84209` | VB_SET_CONFIG (200 B); the kernel also creates the pools here (0x1ec2) and overwrites max_pool_cnt with 512 | `{supplement 1, max_pool_cnt 20, pool[0] {7372800, 3, remap 0}, pool[1] {1036800, 5, 0}, pool[2] {345600, 5, 0}, pool[3..15] 0}` CONFIRMED (sizes match the log "VPSS0/1/2 blk_size") |

No separate VB init call exists. Pool use, from the frame records:
- pool 1 (960x720) carries VPSS chn 1 frames;
- pool 2 carries chn 2 frames;
- pool 0 (2560x1920) is left for chn 0, which is bound to VENC and never acquired (INFERRED).

The VPSS frame info reports the pool id at +152 (CONFIRMED).

### 5.3 `/dev/mmz_userdev` and the MMZ map

`struct mmb_info` (80 B) as in `xmtap_abi.h`, CONFIRMED by consistency:
- +0 phys, +4 align, +8 size, +12 order;
- +16 user VA (out of REMAP);
- +20 prot|flags 0x103;
- +24 mmb name[16], +40 mmz name[32].

The app's MMZ calls:

| Request | Use |
|---|---|
| `0xc0506d0a` MMB_ALLOC | name + size → phys |
| `0x40506d0c` MMB_FREE | phys |
| `0xc0506d14` MMB_USER_REMAP | uncached mapping, phys+size → VA (+16). Used for the log ring, model and NPU buffers, OSD canvases, audio FIFOs |
| `0xc0506d15` MMB_USER_REMAP_CACHED | cached mapping: ISP buffers and statistics, `npu_work_mem` |
| `0xc0506d16` MMB_USER_UNMAP | VA only |
| `0xc0506d17` MMB_VIRT_GET_PHYS | VA → phys. Returns phys **+1** (0x3f380001) for the cached `npu_work_mem` (INFERRED: a cached flag) |
| `0x400c6432` MMB_FLUSH_DCACHE_DIRTY | `{phys, VA, size}`, before the kernel reads a buffer the app wrote |

Allocations and mappings (run1; run2 identical; the day/night tick's 10 Hz statistics re-maps are omitted;
`json:mmz.<run>`):

| t (s) | thread | op | name | phys | size |
|---|---|---|---|---|---|
| 45.1112 | media | REMAP |  | 0x3c301000 | 0x1000 |
| 45.1155 | media | REMAP_CACHED |  | 0x3decc000 | 0x8 |
| 45.1155 | media | REMAP_CACHED |  | 0x3decd000 | 0x2f90 |
| 45.1157 | media | REMAP_CACHED |  | 0x3ded1000 | 0x4000 |
| 45.1158 | media | REMAP_CACHED |  | 0x3deca000 | 0x100 |
| 45.1159 | media | REMAP_CACHED |  | 0x3debe000 | 0xb400 |
| 45.2350 | media | ALLOC | inst_buf | 0x3f380000 | 0xcd0 |
| 45.2351 | media | REMAP |  | 0x3f380000 | 0xcd0 |
| 45.2352 | media | FREE |  | 0x3f380000 | 0x0 |
| 45.2353 | media | ALLOC | npu_work_mem | 0x3f380000 | 0x200000 |
| 45.2353 | media | REMAP_CACHED |  | 0x3f380000 | 0x200000 |
| 45.2357 | media | ALLOC | model_buf | 0x3f580000 | 0xaaeb8 |
| 45.2358 | media | REMAP |  | 0x3f580000 | 0xaaeb8 |
| 45.2371 | media | ALLOC | npu_buf | 0x3f62b000 | 0xaa0d8 |
| 45.2372 | media | REMAP |  | 0x3f62b000 | 0xaa0d8 |
| 45.2459 | media | FREE |  | 0x3f580000 | 0x0 |
| 45.2460 | media | ALLOC | svp_rgb_mem | 0x3f6d6000 | 0xe1000 |
| 45.2460 | media | REMAP |  | 0x3f6d6000 | 0xe1000 |
| 45.3207 | media | REMAP |  | 0x3f580000 | 0x25000 |
| 45.3226 | media | REMAP |  | 0x3f5a5000 | 0xcb80 |
| 45.3240 | media | REMAP |  | 0x3f5b2000 | 0xed80 |
| 45.3755 | media | REMAP |  | 0x3f5c1000 | 0x3f00 |
| 45.3772 | media | REMAP |  | 0x3f5c5000 | 0x1500 |
| 45.3783 | media | REMAP |  | 0x3f5c7000 | 0x3600 |
| 45.3974 | media | REMAP |  | 0x3f5cc000 | 0xc0c |
| 45.3978 | media | REMAP |  | 0x3f5cd000 | 0x268 |
| 45.3992 | media | REMAP |  | 0x3f5cf000 | 0xc0c |
| 45.4205 | media | REMAP |  | 0x3f5d1000 | 0x23c |
| 45.4207 | media | ALLOC | notify_wr_mem | 0x3f5d2000 | 0x1d24 |
| 45.4207 | media | REMAP |  | 0x3f5d2000 | 0x1d24 |
| 45.4408 | sound_ai | ALLOC | inst_buf | 0x3f5d4000 | 0x3e0 |
| 45.4409 | sound_ai | REMAP |  | 0x3f5d4000 | 0x3e0 |
| 45.4411 | sound_ai | FREE |  | 0x3f5d4000 | 0x0 |
| 45.4412 | sound_ai | ALLOC | work_buff | 0x3f7b7000 | 0x200000 |
| 45.4412 | sound_ai | REMAP |  | 0x3f7b7000 | 0x200000 |
| 45.4418 | sound_ai | ALLOC | model_buf | 0x3f9b7000 | 0xdb028 |
| 45.4418 | sound_ai | REMAP |  | 0x3f9b7000 | 0xdb028 |
| 45.4438 | sound_ai | ALLOC | npu_buf | 0x3fa93000 | 0xdac28 |
| 45.4439 | sound_ai | REMAP |  | 0x3fa93000 | 0xdac28 |
| 45.4540 | sound_ai | FREE |  | 0x3f9b7000 | 0x0 |
| 45.4541 | sound_ai | ALLOC | img buff | 0x3f5d4000 | 0x4a80 |
| 45.4541 | sound_ai | REMAP |  | 0x3f5d4000 | 0x4a80 |
| 147.0256 | main | FREE |  | 0x3f6d6000 | 0x0 |
| 147.0257 | main | FREE |  | 0x3f62b000 | 0x0 |
| 147.0262 | main | FREE |  | 0x3f380000 | 0x0 |

Names of kernel-owned buffers, from the kernel's "MMB LEAK" lines at app exit (`json:mmz_names_from_dmesg`):

| phys | size | name |
|---|---|---|
| 0x3ded1000 | 16 KiB | `isp_user_proc` |
| 0x3deca000 | 4 KiB | `isp_fe_buff` (app maps 0x100) |
| 0x3debe000 | 48 KiB | `isp_be_buff` (app maps 0xb400 = 5 × 0x2400) |
| 0x3decc000 / 0x3decd000 | - | `isp_be_stat` appears in the kernel's release lines; that it names these statistics buffers is INFERRED |
| 0x3f5cc000 | 4 KiB | `notify_wr_mem` = AI FIFO 0x1e0100 |
| 0x3f5cd000 | 8 KiB | `ai_proc_buf0_0` |
| 0x3f5cf000 | 4 KiB | `notify_wr_mem` = AI FIFO 0x1e0400 |
| 0x3f5d1000 | 4 KiB | `ao(0/0) proc` |
| 0x3f5d2000 | 8 KiB | `notify_wr_mem` = AO FIFO 0x1f0200 (the app's ALLOC) |

Further fixed addresses:
- VENC stream rings: 0x3e496000 (0x384000), 0x3f0b0000 (0x7f000), 0x3f2d5000 (0xa9000).
- VPSS frames come from the VB pools (e.g. 0x3d81c000 for 960x720).

All addresses are equal in run1 and run2 (CONFIRMED). A replayer must still take them from its own call results.

### 5.4 VI and MIPI (`/dev/vi`, xm_vi.ko)

The bound id of `VI_BIND_FD` is `grp<<24 | dev<<16 | pipe<<8 | chn` (kernel `drv_vi_ioctl` 0x7ae, CONFIRMED). The app
opens four fds:

| fd | bound id | Used for |
|---|---|---|
| 16 | none | VI_INIT, VI_EXIT |
| 21 | 0x00010000 = **dev 1** | `VI_SET_DEV_CONFIG` `{intf 3 MIPI-CSI, data type 1 RAW10, lane_mode 1 = 2 lanes, wdr 0, lane map/PN swap all 0}`; `VI_SET_MIPI_PHY_CFG` **678**; `VI_ENABLE_DEV`; `VI_BIND_DEV_PIPE` 1 |
| 22 | 0x00000100 = **pipe 1** | `VI_CREATE_PIPE` `{bypass 0, isp_bypass 0, rgbir 0, bnr_en 1, bnr_cmp 0, 2304x1728, pix 0x110, compress 0, bit_width 1 = 10 bit, fr -1/-1}`; `VI_START_PIPE` |
| 23 | 0x00000100 = pipe 1 chn 0 | `VI_SET_CHN_CONFIG` `{2304x1728, pix_fmt 2, dyn 0, video 0, compress 0, mirror 0, flip 0, depth 1, fr -1/-1}`; `VI_GET_PIPE_CONFIG` (`0x8030490f`, returns the CREATE_PIPE attribute); `VI_ENABLE_CHN` |

- Values: CONFIRMED.
- Enum meanings (RAW10, 2 lanes, pix_fmt 2 = NV21): INFERRED from the third-party header. They are consistent with the
  log ("2lane", "10BIT", "linear mode", "mipi_rate: 678").
- VI is started **before** the sensor streams: `VI_ENABLE_CHN` at 45.1219 s, stream on at 45.1842 s.

### 5.5 Sensor (MIS4001) clock, reset, I2C

1. **Probe:** I2C_SLAVE_FORCE 0x3f.
   - Two I2C_RDWR reads of 0x03f0 and 0x03f1 (GC3003 ID registers) fail with EAGAIN after 42 ms each.
   - The fd is closed and reopened; I2C_SLAVE_FORCE 0x30; I2C_RDWR 0x3000 → 0x13, 0x3001 → 0x11.
   - CONFIRMED. A replayer for this camera can skip the GC3003 probe (84 ms).
   - The ID read at 45.108 s comes **before** the app's own clock/reset (45.113 s): the sensor must already be running
     from `enable_sensor` at boot.
2. **Clock and reset:** `SYS_MOD_CTRL` ×5 (5.1), then a third open of `/dev/i2c-0` with I2C_SLAVE_FORCE 0x30. This fd
   carries all writes.
3. **Init:** 196 `write()`s of `{reg_hi, reg_lo, val}` in the order of section 6.
   - 177 of them are exactly the third-party table `xm_mis4001_2304x1728_25fps_regs`, except
     `0x310d=0xca, 0x310c=0x08` (VTS 0x08ca). The table has 0x08/0x07 (VTS 0x0708).
   - The log says "mis4001 set fps = 20.000000". CONFIRMED: 2250 × 25 / 1800 ≈ 20 fps.
4. **AE seed:** `0x3101=0xc5 0x3100=0x08 0x4007=0xc4 0x3102=0x01 0x401d=0xa0 0x4003=0x0b`, 10.7 ms after `0x4501=0xf0`.
   - These are the six registers of the vendor's sensor-sync records (review V12: enable_sensor 0x34a04, copied to
     BE+0x189c). INFERRED meaning: 0x3100/0x3101 exposure 0x08c5 = 2245 lines (VTS − 5, i.e. maximum),
     0x3102/0x4007/0x401d/0x4003 gain.
5. **Mirror/flip:** `I2C_RDWR` read of 0x3007 (= 0), then `0x300b=0, 0x3007=0, 0x300b=1`.
   - This runs three times. The 2nd and 3rd passes (45.43-45.50 s) bracket it with standby `0x3006=0x02` …
     `0x3006=0x00`.
   - Final state is the same as after pass 1. 0x300b reads as a group-update latch (INFERRED).
6. **After 45.504 s: no user-space I2C at all** (run1 to 147 s, run2 to 805 s, through 2 and 5 IR switches). CONFIRMED.
   I2C rate-limit keys are slave+register, and no register reached 200 writes. Exposure and gain therefore reach the
   sensor only through `xm_isp.ko` at vsync, from the sensor-sync part of the BE buffer the ISP library writes every frame
   (INFERRED: review V12, `__i2c_transfer` in xm_isp.ko).
   - Correlation with ISP calls: the values ride on every `PUT_ALG_BUFF` (20/s). Their contents are not recorded.
   - `ISP_SYNC_ENABLE` (`0x40044d13`) is **never** called.

### 5.6 ISP (`/dev/isp`, xm_isp.ko `isp_ioctl` 0x4b38), pipe 1

Bring-up (media thread, fd 20, opened read-only):

| Request | Name | Recorded |
|---|---|---|
| `0x40044d00` | ISP_BIND_FD | 1 (pipe ≤ 7) CONFIRMED |
| `0x40b44d01` | ISP_OPEN_PIPE (180 B) | see below |
| `0x400c4d0e` | ISP_SET_PIPE_ATTR: 12 B copied to ctx+16..+27 | `{30, 1, 75}`. ctx+24 = 75 is the **frame-start wait timeout in ms** (`drv_isp_pipe_wait_frame_start` uses `osal_msecs_to_jiffies(ctx+24)`; measured 77.7 ms timeouts) CONFIRMED; 30 and 1 UNKNOWN |
| `0x80204d08` | ISP_GET_STAT_BUFF_INFO | BE statistics 0x3decd000, 0x17c8 B × 2; FE statistics 0x3decc000, 8 B × 1. The app REMAP_CACHEDs 0x3decc000 (8) and 0x3decd000 (0x2f90 = both BE stat buffers) CONFIRMED |
| `0x80104d0b` | ISP_GET_PROC_BUFF_INFO (`drv_isp_proc_get_buff_info`) | 0x3ded1000, 0x4000 (`isp_user_proc`), REMAP_CACHED CONFIRMED |
| `0x80204d04` | ISP_GET_ALG_BUFF_INFO | BE 0x3debe000, **0x2400 × 5**; FE 0x3deca000, 0x100 × 1; REMAP_CACHED 0xb400 and 0x100 CONFIRMED |
| `0x80204d05` → `0x400c6432` ×2 → `0x40204d06` | GET_ALG_BUFF, flush FE 0x100 and BE 0x2400, PUT_ALG_BUFF | first BE/FE image at 45.1173 s, **before** VI is configured CONFIRMED |
| `0x00004d0c` / `0x00004d0d` | ISP_LOCK / ISP_UNLOCK: `osal_down`/`osal_up` on ctx+0x518 | first pair at 45.1175-45.1199 s on the media thread, then every **1.500 s** on the isp thread, held 2.4-7.5 ms, no device call inside. Timing CONFIRMED; purpose INFERRED (user-space ISP bookkeeping) |

`ISP_OPEN_PIPE` argument (offset: value):

| Offset | Value | Meaning | Status |
|---|---|---|---|
| +0 / +4 | 2304 / 1728 | sensor size | CONFIRMED |
| +8 | 0 | WDR mode linear | INFERRED |
| +12 | 0x110 | the third-party header calls it bayer_fmt; the value is the RAW pixel format | INFERRED |
| +16 | 0 | sensor-sync type? | UNKNOWN |
| +20 (u16) / +22 (u16) | 2 / 1 | register address bytes / data bytes (MIS4001: 16-bit regs, 8-bit values) | INFERRED |
| +24 | 1 | ? | UNKNOWN |
| +28 | 0x3006 | a sensor register (the sensor's standby/stream register) | INFERRED |
| +76 | 2 | ? | UNKNOWN |
| +172 / +173 | 0 / 0xfc | I2C bus 0 / ? | INFERRED / UNKNOWN |
| +176 | 0x60 | sensor address in 8-bit form (log "set slave addr 0x60") | CONFIRMED |
| rest | 0 | | |

A replayer sends it byte-exact. The six exposure/gain sync records are **not** in this blob.

**Per frame** (isp thread; 20/s; `json:loop_examples_run1`), with
`ALG_BUFF = {u32 BE idx, kernel garbage, u64 BE phys, u32 FE idx, garbage, u64 FE phys}`:

```
WAIT_FRAME_START (arg 1)        blocks ~49 ms; 0x80010006 after 75 ms if no frame
GET_STAT_BUFF  -> {BE stat idx 0/1, 0x17c8, phys 0x3decd000 + idx*0x17c8, FE idx 0, 8, 0x3decc000}
SYS_GET_CUR_PTS
PUT_STAT_BUFF  (echo)
GET_ALG_BUFF   -> {BE idx 0..4 round robin, phys 0x3debe000 + idx*0x2400, FE 0, 0x3deca000}
FLUSH_DCACHE_DIRTY {0x3deca000, VA, 0x100}
FLUSH_DCACHE_DIRTY {BE phys, VA, 0x2400}     the whole BE buffer is flushed every frame (so the app writes into it)
PUT_ALG_BUFF   (echo)
SYS_GET_CUR_PTS x2
```

- The `+4`/`+20` words of the ALG struct are uninitialised kernel stack (0xc007a935), as review V3 found. CONFIRMED.
- The input bytes of these `_IOR` calls are stale user stack: +0 holds the previous PTS.
- The main thread adds its own statistics reads in auto mode (sections 7 and 8).

### 5.7 VPSS (`/dev/vpss`, xm_vpss.ko), group 1

`VPSS_BIND_FD` stores the word verbatim: group = bits 16-23, channel = bits 0-7 (kernel 0x1918/0x1864, CONFIRMED). The
app opens five fds:

| fd | bound | Calls |
|---|---|---|
| 17 | none | `VPSS_INIT` / `VPSS_EXIT` |
| 24 | 0x00010000 = group 1 | `VPSS_CREATE_PIPE` `{max 2304x1728, pix_fmt 2, dyn 0, fr -1/-1, nr_en 1, rest 0}`; `VPSS_START_PIPE` (after enabling the channels) |
| 25 | 0x00010000 = chn 0 | `SET_OCHN_CFG {mode 0, scale 0, 2560x1920, video 0, pix_fmt 0, dyn 0, cmp 0, fr -1/-1, mirror 0, flip 0, depth 1}`; bound to VENC 0, never acquired |
| 26 | 0x00010001 = chn 1 | 960x720, same attributes; acquired by `sd_feeder` |
| 27 | 0x00010002 = chn 2 | **640x360** (the AI channel), same attributes; acquired by `npu_person` |

- No crop or aspect call exists. Channel 0 is **upscaled** 2304x1728 → 2560x1920 (both 4:3). Channel 2 squeezes 4:3 into
  16:9. CONFIRMED that no other VPSS call is made.
- Frame rate -1/-1 everywhere: every channel runs at the sensor's 20 fps.
- `ACQUIRE_OCHN_FRAME {timeout 1000 ms, user pointer to a 160-B frame}`; `RELEASE_OCHN_FRAME` passes the 160-B frame back.

The frame layout is that of `xmtap_abi.h` `xm_video_frame_info`, CONFIRMED by the recorded values:

| Offset | Field | Example (chn 1) |
|---|---|---|
| +0 | time_ref | 0, 2, 4, … |
| +4 / +8 | width / height | 960 / 720 |
| +16..+47 | Y header, C header, Y, C phys | C = Y + w·h, e.g. 0x3d81c000 / 0x3d8c4c00 |
| +56 / +60 | Y / C stride | 960 |
| +68 | pixel format | 0 |
| +96 | u64 PTS in µs | sched clock |
| +112 / +120 | private phys | 0x3dd0e000 / +0x58 |
| +136 / +140 | kernel VAs | |
| +152 | VB pool id | 1 |
| +156 | module id | 9 = VPSS |

The 160-B struct in `xm_pipeline_abi.h` does not match.

### 5.8 VENC (`/dev/venc`, xm_venc.ko `venc_unlocked_ioctl` 0xa7e4)

Five fds:
- fd 18: plain open, no calls; closed at exit.
- fd 28, 30, 31: `VENC_SET_CHN` 0, 1, 2. The channel ops go to the fd's channel.
- fd 29: opened `O_RDWR|O_DSYNC`, used only for the three ring mmaps.

Per channel the bring-up is:

```
SET_CHN n -> CREATE_CHN -> GET_BUF_INFO -> mmap(fd 29, 2*size, offset = ring phys) -> GET_CHN_ATTR
-> GET_RC_PARAM -> SET_RC_PARAM (H.264 only) -> START_RECV(-1)
```

then for chn 0 and 1:

```
GET_CHN_ATTR -> SET_CHN_ATTR (bit rate) -> GET_RC_PARAM -> SET_RC_PARAM (final QPs)
```

then `STOP_RECV` on chn 2, `SYS_BIND`, and `GET/SET_H264_VUI` on chn 0 and 1.

Channel attribute (104 B, CREATE / GET `0xc0684531` / SET `0x40684530`):

| Offset | Field | chn 0 | chn 1 | chn 2 | Status |
|---|---|---|---|---|---|
| +0 | payload type | 96 H.264 | 96 | **1002 MJPEG** | CONFIRMED (kernel compares 26 and 1002) |
| +4/+8 | max size | 2560x1920 | 960x720 | 960x720 | CONFIRMED |
| +12 | stream buffer | 0x384000 (w·h·3/4) | 0x7e900 | 0xa8c00 (w·h) | CONFIRMED |
| +16 | profile | 2 High | 2 High | 0 | CONFIRMED (SDP profile-level-id 640032 / 64001F) |
| +20 | by_frame | 1 | 1 | 1 | INFERRED |
| +24/+28 | picture size | 2560x1920 | 960x720 | 960x720 | CONFIRMED |
| +32 | ? | 1 | 1 | 0 | UNKNOWN |
| +60 | rc mode | 2 = H.264 VBR | 2 | 8 | CONFIRMED (log "h264_vbr") / INFERRED for 8 |
| +64 | GOP | 20 | 20 | 20 | CONFIRMED (1 s) |
| +68 | stat time | 2 | 2 | 20 | INFERRED |
| +72/+76 | src/dst fps | 20/20 | 20/20 | 30/0 | CONFIRMED for H.264 |
| +80 | max bit rate kbit/s | 2560 → **4096** | 1024 → **1536** | 0 | CONFIRMED (log "set ch[0] bitrate to 4096", "ch[1] … 1536") |
| +88 | GOP mode | 0 normal P | 0 | 0 | INFERRED |
| +92 | IP QP delta | 2 | 2 | 0 | INFERRED |

For chn 2 (rc mode 8) the words at +64..+76 are 20, 20, 30, 0. Their MJPEG meaning (frame rates, a quality factor) is
INFERRED at best; the H.264 labels of those rows do not apply to it.

Rate-control parameter (272 B, GET `0xc1104503` → SET `0x41104502`). The app reads the defaults, sets intermediate
values, then the final ones:

| Offset | Field | Default (GET) | 1st SET | Final SET (both H.264 channels) | Status |
|---|---|---|---|---|---|
| +0..+191 | QP thresholds I/P/B [16] each | 0,0,0,0,3,3,5,5,8,8,8,15,15,20,25,25 | same | same | CONFIRMED values |
| +192 / +196 / +200 | ?, row QP delta?, first-frame start QP | 8 / 1 / -1 | same | same | INFERRED |
| +212 | VBR change_pos | 90 | 80 | 90 | INFERRED |
| +216 / +220 | max / min I prop | 100 / 1 | same | same | INFERRED |
| +224 | max re-encode times | 2 | 0 | 0 | INFERRED |
| +228 | QP map enable | 0 | 0 | 0 | INFERRED |
| **+232** | **max QP** | 51 | 45 | **40** | CONFIRMED (log "vidQpSetting: max_qp 40") |
| **+236** | **min QP** | 24 | 40 | **22** | CONFIRMED (min_qp 22) |
| **+240** | **max I QP** | 51 | 36 | **36** | CONFIRMED (max_i_qp 36) |
| **+244** | **min I QP** | 24 | 28 | **20** | CONFIRMED (min_i_qp 20) |
| +248..+271 | kernel-returned tail | 0 | 0 | 0x1f0 (chn 0) / 0xc8 (chn 1), 0xbf9256c3, 0, 0, 0, 0xbf98dea1 | echo what GET returned |

The owner's QP floor of 26 goes into +236 (min QP) and +244 (min I QP).

VUI (28 B, GET `0x801c451c` → SET `0x401c451b`): +8 timing_info_present 0 → 1, +12 num_units_in_tick 1000, +16
time_scale 40000. CONFIRMED: the SPS in the app's SDP carries 1000/40000, i.e. 20 fps. The other bytes are copied from
GET.

`GET_BUF_INFO` (32 B out):

| Field | chn 0 | chn 1 | chn 2 |
|---|---|---|---|
| u64 ring phys | 0x3e496000 | 0x3f0b0000 | 0x3f2d5000 |
| u64 kernel VA | | | |
| ring size | 0x384000 | 0x7f000 | 0xa9000 |
| payload type | 96 | 96 | 1002 |
| ? | 1 | 1 | 1 |
| **buffer id** | 0x1125 | 0x1126 | 0x1127 |

- The buffer id is a global counter (run2: 0x112b-0x112d), constant while the app runs. CONFIRMED.
- The ring is mapped as `mmap(NULL, 2*size, PROT_RW, MAP_SHARED, fd29, phys)`. The kernel maps the same pages twice, so
  a pack that wraps is contiguous (review V1).
- The app re-maps rings 0 and 1 once more right before its first `GET_STREAM` (same address back).

**Stream loop** (media thread, alternating chn 0 and chn 1, 40 calls/s each; the wait is a `poll`/`select` the tracer
does not see):

```
QUERY_STATUS (88 B out: +12 cur packs)        CONFIRMED that cur packs becomes the next capacity
GET_BUF_INFO                                  every frame (the app checks the buffer id)
GET_STREAM {+0 1 (timeout ms, INFERRED), +8 pack-array user ptr, +12 capacity}
           -> {+12 pack count, +16 seq, +20.. stream info}   4 packs for the first IDR, then 1
RELEASE_STREAM = GET_STREAM output from +8 (384 B)
```

The pack descriptors (136 B each) are written behind the pointer and are not recorded; the data is read from the
mirrored ring.

**chn 1 feeder** (`sd_feeder`, 20/s):

```
VPSS_ACQUIRE (1,1) -> VENC_SEND_FRAME fd 30 -> VPSS_RELEASE
VENC_SEND_FRAME (0x40d04527, 208 B, kernel venc_receive_pic):
    +0 timeout 1000 ms; +4..+47 app pointers/random words (UNKNOWN); +48..+207 the 160-B VPSS frame just acquired (CONFIRMED)
```

### 5.9 OSD (`/dev/rgn`, xm_region.ko; command table in .data)

| Request | Name | Recorded |
|---|---|---|
| `0x40205200` | CREATE | `{0, handle, 1, 1, 1, width, height, 0xc0}`; handles 0-5: 1024x74, 352x74, 304x100, 336x24, 112x24, 144x48 (match the log) CONFIRMED |
| `0x40805206` | ATTACH_TO_CHN (128 B) | `{handle, mod 9, grp 1, chn, 1, 1, alpha 0xaaaa/0xaa00, …, +96 x, +100 y}`. Handles 0-2 on VPSS(1,0) at (768,1826), (24,1826), (2230,1790); handles 3-5 on VPSS(1,1) at (312,688), (8,688), (806,660). CONFIRMED (log) |
| `0xc0305208` | GET_CANVAS | out `{+12 size, +16 phys, +28 stride, +32 w, +36 h, +40 fmt}`; canvases at 0x3f580000, 0x3f5a5000, 0x3f5b2000, 0x3f5c1000, 0x3f5c5000, 0x3f5c7000; the app REMAPs each |
| `0x4004520a` | UPDATE_CANVAS | handle |
| `0x40105207` / `0x40045201` | DETACH / DESTROY | teardown, handles 0-5 |

The pixel format 0xc0 (192) is the log's "pixel format: 192"; its encoding (ARGB1555/4444) is UNKNOWN. The osd thread
updates handles 0 and 3 (the clocks) once per second each: GET_CANVAS, draw, UPDATE_CANVAS. The AI channel 2 has no
OSD.

### 5.10 VGS and NPU (person/pet and sound)

VGS (`/dev/vgs`, opened by media at 45.2076 s, used by `npu_person`). The command table in xm_vgs.ko .data gives the
names:

| Request | Name | Recorded |
|---|---|---|
| `0xc0044a00` | CREATE_JOB | out job handle (e.g. 0x01800b89) |
| `0x41504a04` | ADD_TASK_SCALE (336 B) | +0 handle; **+8 src frame** = the VPSS(1,2) frame (640x360, fmt 0, strides 640); **+168 dst frame** 640x360, pixel format **0xcd (RGBX8888)**, stride 2560, phys **0x3f6d6000** (`svp_rgb_mem`, 0xe1000 = 640·360·4) CONFIRMED |
| `0x40044a02` | SUBMIT_JOB | handle |
| `0x40084a03` | WAIT_DONE | `{handle, 2000 ms}`, ~4-6 ms |
| `0x00004a12` | exit (by table order), teardown | INFERRED |

NPU (`/dev/npu.0`). Names come from `xm_npu_abi.h`; the numbers were verified against xm_npu.ko by the earlier review.

Person/pet, every frame (≈20/s, `json:loop_examples_run1."npu_person …"`):

```
VPSS_ACQUIRE (1,2) 640x360
VGS CREATE_JOB / ADD_TASK_SCALE (-> RGBX 0x3f6d6000) / SUBMIT_JOB / WAIT_DONE
MMB_VIRT_GET_PHYS x2 (svp_rgb_mem, npu_work_mem)
SYS_WRITE_USER_PROC ("svp" text)
open /dev/npu.0
NPU_INIT_CFG   (arg = user pointer to the net context; contents not recorded)
NPU_IMG_EXT_CFG (arg = 0x3f6d6000, the RGBX image phys)            CONFIRMED
MMB_VIRT_GET_PHYS
repeat ~5x: [FLUSH npu_work_mem 2 MiB] NPU_INFERENCE (ret 3) -> NPU_WAIT_IRQ (ret ~2490-2500, 0.2-26 ms)
            -> NPU_GET_DDR_PROTECT / NPU_SET_DDR_PROTECT (arg = user pointer to a 24-B struct; not recorded)
NPU_STOP, close /dev/npu.0
SYS_WRITE_USER_PROC
VPSS_RELEASE (1,2)
```

- Rates (run2): INFERENCE/WAIT 100/s, SET_DDR 80/s, GET_DDR 40/s; INIT_CFG, IMG_EXT_CFG, STOP, VGS jobs 20/s.
- At thread start (45.253 s) the thread opens the NPU and calls GET/SET_DDR_PROTECT once. Inference starts at 50.25 s.

yamnet (`sound_ai`):
- MMZ `inst_buf` (freed), `work_buff` 2 MiB at 0x3f7b7000, `model_buf` (freed after load), `npu_buf` 0xdac28 at
  0x3fa93000, `img buff` 0x4a80 at 0x3f5d4000.
- Inference: INIT_CFG, IMG_EXT_CFG 0x3f5d4000, then [FLUSH work_buff, INFERENCE, WAIT_IRQ] ×2, STOP, close.
- First at 48.49 s, then about every 3 s (51.6, 54.8, 58.3 s seen; later ones are sampled away).
- At 48.49 s it used and closed the fd the person thread had opened at 45.25 s. The two models serialise through
  open/close.

### 5.11 Audio (`/dev/ai`, `/dev/ao`, `/dev/acomm`; also `/dev/adec`, `/dev/aenc` opened, never used)

The AI and AO command tables were read from the modules (ai_ioctl table in .rodata+0x58).

| Step (order) | Call | Recorded |
|---|---|---|
| 1 | AI GET_DEFAULT_ATTR → SET_DEV_ATTR (84 B) | `{dev 0, work_mode 1, 8000 Hz, 1 ch, 16 bit, depth 16, 160 samples/frame (20 ms), i2s 0, +60 expand 1}` CONFIRMED |
| 2 | AI ENABLE_DEV 0 (14.7 ms), CREATE_CHN {0,0}, GET_DEV_ATTR | |
| 3 | ACOMM BIND id **0x1e0100** | → `{type 0 MMZ, size 0xc0c, kernel VA, phys 0x3f5cc000}`; the app REMAPs it (the AI FIFO). BIND output layout CONFIRMED: +0 type, +8 size, +16 VA, +24 phys, +32 id |
| 4 | AI GET_SHARE_MODE `0xc0045a12` | → 0 |
| 5 | ACOMM ADD `{type 1, 0xc0c, user VA 0xb58c7e00, id 0x1e0200}` | an app-internal ring through the notify manager (bound again later by the media thread) |
| 6 | AI GET_PROC_PHYADDR → 0x3f5cd000, REMAP 0x268 | |
| 7 | ACOMM WAKEUP 0x1e0100 ×3 | |
| 8 | AI VQE_ENABLE `0xc0105a0b` {0,0,1,1} | |
| 9 | ACOMM BIND id **0x1e0400** | → 0xc0c at 0x3f5cf000, REMAP |
| 10 | AI ENABLE_CHN {0,0} | |
| 11 | AI SET_DEV_PARAM {0, 0x20000001 ADC gain, value pointer} | value not recorded (log "Set mic volume: 15"); a second call at 45.507 s |
| 12 | AO GET_DEF_ATTR (default 16000 Hz) → SET_DEV_ATTR → GET | `{dev 0, work_mode 1, 8000 Hz, 1 ch, 16 bit, depth 10, 160}` CONFIRMED |
| 13 | AO ENABLE_DEV 0 (20.0 ms), CREATE_CHN {0,0}, GET_CHN_PROC → 0x3f5d1000 (REMAP 0x23c) | |
| 14 | MMB_ALLOC `notify_wr_mem` 0x1d24 → 0x3f5d2000, REMAP; **ACOMM ADD `{type 0, 0x1d24, VA, phys 0x3f5d2000, id 0x1f0200}` before AO ENABLE_CHN** | CONFIRMED order (review A6) |
| 15 | AO ENABLE_CHN {0,0} | |
| 16 | GPIO 17 SETUP (EALREADY), SET 0 | speaker amp off |
| 17 | AO SET_DEV_PARAM {0, 0x03000002 DAC gain, pointer} | value not recorded (log "Set speaker volume: -1") |
| 18 | ACOMM STATUS; ACOMM BIND 0x1e0200 → `{type 1, 0xc0c, VA 0xb58c7e00}` | |

- `SET_EC_SOURCE` and `ENABLE_ECFRAME` are **never** called. Echo handling is the app's own, in user space (the log shows
  WebRTC AEC errors).
- No AI read loop is visible: the app reads the FIFOs from the mapped memory after poll.

Start-up prompt (`prompt_playback`, both runs):

| Time | Action |
|---|---|
| 50.7936 s | GPIO 17 := 1 |
| 51.29 s | fopen `ready4pairing.pcm`; ACOMM ADD and BIND of a user ring (`type 1`, 0x20f4 B, an id that is a user pointer) |
| 54.184 s | GPIO 17 := 0 |

So the speaker amplifier is **active high**, switched on ~0.5 s before playback (CONFIRMED; review A13).

### 5.12 GPIO and motor

- **GPIO** (`/dev/gpio`, vendor 20-B struct `{group, pin, val, both, rising}`, command 1 set-up, 6 set value,
  5 register pid, 0 IRQ):
  - 19 and 21 (LEDs, group 7) set up and 0;
  - 24, 23 (IR-cut) set-up returns EALREADY; then 23:=1, 300 ms, 24:=0, 300 ms, 23:=0, 300 ms, 24:=0. The app pulses
    the IR-cut to "day" itself at start, directly over gpio, not through motor.ko;
  - 20 (IR LED) := 0;
  - 17 (speaker) := 0;
  - 16 (button) set-up as input, register pid (bindlocal answers), IRQ both edges (EALREADY);
  - later: LED blink at 1 Hz; GPIO 17 around the prompt.
- **Motor:** calibration on `/dev/stepper0` (tilt) and `/dev/stepper1` (pan):

  ```
  "5 0" (no limits), "0 896,1500" (896 steps at 1500 us)
  poll "pos: …" every 514 ms until idle
  "0 -448,1500", "4" (position := 0), "5 896" (limits ±448)
  then pan: "5 0", "0 4096,1500", "0 -2048,1500", "4", "5 4096" (±2048)
  ```

  - Done at 14.02 s.
  - IR: `"6 0"` / `"6 1"` on stepper0 at each switch.
  - Exit: `"3"` (stop) on both.

---

## 6. Sensor I2C init table (complete, in order)

`/dev/i2c-0`, slave 0x30, each item one `write(fd, {reg>>8, reg&0xff, val}, 3)`. "R" = I2C_RDWR (write 2-byte register,
read 1 byte). Identical in run1 and run2 (also identical timing within 1 ms). `json:sensor_i2c.<run>` has every
operation with time and gap.

```
# 45.0239 s, 1 op
  R3f:03f0=EAGAIN
# 45.0659 s, 1 op; 42.0 ms after the previous group
  R3f:03f1=EAGAIN
# 45.1079 s, 2 ops; 42.0 ms after the previous group
  R30:3000=13 R30:3001=11
# 45.1222 s, 2 ops; 14.1 ms after the previous group
  300a=01 3006=02
# 45.1577 s, 174 ops; 35.3 ms after the previous group
  4220=2b 4221=6b 4222=ab 4223=eb 3011=2b 3302=02 3307=71 3306=01 3309=01 3308=04
  330a=04 330b=09 310f=c5 310e=0b 310d=ca 310c=08 3115=90 3114=00 3117=8f 3116=09
  3111=6c 3110=00 3113=2d 3112=07 3128=0f 3129=ff 3012=03 3f00=01 3f02=07 3f01=00
  3f04=2a 3f03=00 3f06=a5 3f05=04 3f08=ff 3f07=1f 3f0a=a4 3f09=01 3f0c=38 3f0b=00
  3f0e=ff 3f0d=1f 3f10=ff 3f0f=1f 3f13=07 3f12=00 3f15=9d 3f14=01 3f17=31 3f16=00
  3f19=73 3f18=01 3f1b=00 3f1a=00 3f1d=a9 3f1c=04 3f1f=ff 3f1e=1f 3f21=ff 3f20=1f
  3f23=85 3f22=00 3f25=27 3f24=01 3f28=46 3f27=00 3f2a=07 3f29=00 3f2c=3f 3f2b=00
  3f2e=70 3f2d=01 3f30=38 3f2f=00 3f32=3f 3f31=00 3f34=d1 3f33=00 3f36=c0 3f35=00
  3f38=2f 3f37=02 3f3a=5d 3f39=02 3f4f=5d 3f4e=02 3f51=5d 3f50=02 3f53=5d 3f52=02
  3f55=50 3f54=02 3f3c=9a 3f3b=00 3f3e=09 3f3d=04 3f40=93 3f3f=01 3f42=8f 3f41=00
  3f44=b0 3f43=04 312b=4a 312a=00 312f=b2 312e=00 3124=09 4200=09 4201=00 4204=ff
  4205=3f 4214=60 420c=50 420e=94 4216=6c 4217=dc 4218=02 4240=8d 4242=03 4224=00
  4225=09 4226=c0 4227=06 4228=00 4229=09 422a=c0 422b=06 422c=00 422d=09 422e=c0
  422f=06 4230=00 4231=09 4232=c0 4233=06 4509=0f 4505=00 4501=ff 4502=33 4503=11
  4501=f0 4502=30 4503=10 3a01=a0 401e=3c 401d=a0 3012=03 3e00=00 3e01=10 400d=30
  3500=1b 3501=03 3508=0a 3508=04 3513=01 3514=09 3515=0b 3702=80 3704=80 3706=80
  3708=80 400d=30 4004=00 4005=30 4009=09 400a=48 4006=86 4019=08 401b=00 3f42=58
  3f49=60 3f38=38 4501=ff 3006=00
# 45.1875 s, 1 op; 3.3 ms after the previous group
  4501=f0
# 45.1982 s, 10 ops; 10.7 ms after the previous group
  3101=c5 3100=08 4007=c4 3102=01 401d=a0 4003=0b R30:3007=00 300b=00 3007=00 300b=01
# 45.4305 s, 1 op; 230.8 ms after the previous group
  3006=02
# 45.4668 s, 6 ops; 36.3 ms after the previous group
  R30:3007=00 300b=00 3007=00 300b=01 3006=00 3006=02
# 45.5034 s, 5 ops; 35.6 ms after the previous group
  R30:3007=00 300b=00 3007=00 300b=01 3006=00
```

Registers written more than once:
- 0x3006 (standby/stream) and 0x300b;
- 0x3007 (mirror/flip, all 0);
- 0x4501, 0x4502, 0x4503 (ff/33/11 → f0/30/10, an access-enable pair around the table);
- 0x3508 (0x0a → 0x04), 0x3f38 (0x2f → 0x38), 0x3f42 (0x8f → 0x58);
- 0x3012, 0x400d, 0x401d (same value twice).

Distinct registers: 173.

---

## 7. Steady-state loops and their rates

Rates from the occurrence counters of run2 (steady state; "per frame" at 20 fps). Each loop body is listed in sections
5.6-5.11; full examples with arguments are in `json:loop_examples_run1`.

| Thread | Loop | Calls per frame | Rate |
|---|---|---|---|
| isp | WAIT_FRAME_START, GET/PUT_STAT, GET_ALG, FLUSH ×2, PUT_ALG, PTS ×3 | 10 | 20 frames/s; PTS 60/s |
| isp | ISP_LOCK/UNLOCK | - | every 1.500 s |
| media | QUERY_STATUS, GET_BUF_INFO, GET_STREAM, RELEASE_STREAM for chn 0 and chn 1 | 8 | 40/s per request |
| sd_feeder | VPSS ACQUIRE (1,1), VENC SEND_FRAME, VPSS RELEASE | 3 | 20/s |
| npu_person | ACQUIRE (1,2), VGS ×4, VIRT_GET_PHYS ×3, SYS proc ×2, open, INIT_CFG, IMG_EXT, ~5 × (FLUSH, INFERENCE, WAIT_IRQ), GET_DDR ×2, SET_DDR ×4, STOP, close, RELEASE | ~40 | INFERENCE 100/s |
| main | day/night tick in **auto** mode: GET_STAT_BUFF, REMAP_CACHED FE + BE stat, UNMAP ×2, PUT_STAT_BUFF | - | 10/s; stops in forced day/night (run2 208-662 s), resumes in auto (CONFIRMED) |
| osd | GET_CANVAS, UPDATE_CANVAS for handles 0 and 3 | - | 2/s per request |
| sound_ai | INIT_CFG, IMG_EXT_CFG, 2 × (FLUSH, INFERENCE, WAIT_IRQ), STOP | - | about every 3 s |

The two calls that had no name before:
- **`SYS 0x80085904` = SYS_GET_CUR_PTS**: 8-byte µs time from `sched_clock`. Three per frame by the ISP library, to stamp
  statistics/AE. A replayer can use its own clock.
- **`SYS 0x40185920` = SYS_WRITE_USER_PROC**: copies a text buffer into the `/proc` entry created by
  `SYS_CREATE_USER_PROC` ("xmcl.<pid>", "svp_<pid>"). Twice per NPU frame (before and after inference). Debug text only;
  skip.

Other high counts:
- `MMB_FLUSH_DCACHE_DIRTY` ≈140/s: 40/s from the ISP thread, the rest from the NPU thread flushing the 2 MiB
  `npu_work_mem` before inference segments (INFERRED from sampled records).
- `MMB_VIRT_GET_PHYS` 60/s: NPU thread, 3 per frame.

---

## 8. Day/night

Events (`json:day_night_events`):

| run | t (s) | thread | event |
|---|---|---|---|
| run1 | 50.919 | main | motor /dev/stepper0 '6 0' - IR off (day) |
| run1 | 50.933 | main | fopen /mnt/data/PQBin_day_mis4001_60HZ.bin |
| run1 | 50.934 | main | SYS 0x8004590e -> 01000000 |
| run1 | 53.893 | main | motor /dev/stepper0 '6 1' - IR on: IR-cut + IR LED (night) |
| run1 | 53.907 | main | fopen /mnt/data/PQBin_night_mis4001_60HZ.bin |
| run1 | 53.908 | main | SYS 0x8004590e -> 01000000 |
| run2 | 50.918 | main | motor /dev/stepper0 '6 0' - IR off (day) |
| run2 | 50.932 | main | fopen /mnt/data/PQBin_day_mis4001_60HZ.bin |
| run2 | 50.933 | main | SYS 0x8004590e -> 01000000 |
| run2 | 53.893 | main | motor /dev/stepper0 '6 1' - IR on: IR-cut + IR LED (night) |
| run2 | 53.906 | main | fopen /mnt/data/PQBin_night_mis4001_60HZ.bin |
| run2 | 53.908 | main | SYS 0x8004590e -> 01000000 |
| run2 | 208.177 | tracer | xmtrace IR set: mode 0 -> 2 |
| run2 | 208.193 | main | motor /dev/stepper0 '6 1' - IR on: IR-cut + IR LED (night) |
| run2 | 208.206 | main | fopen /mnt/data/PQBin_night_mis4001_60HZ.bin |
| run2 | 208.207 | main | SYS 0x8004590e -> 01000000 |
| run2 | 209.178 | tracer | xmtrace IR reached: mode 2 -> 2 |
| run2 | 524.403 | tracer | xmtrace IR set: mode 2 -> 1 |
| run2 | 524.492 | main | motor /dev/stepper0 '6 0' - IR off (day) |
| run2 | 524.506 | main | fopen /mnt/data/PQBin_day_mis4001_60HZ.bin |
| run2 | 524.507 | main | SYS 0x8004590e -> 01000000 |
| run2 | 525.406 | tracer | xmtrace IR reached: mode 1 -> 1 |
| run2 | 662.502 | tracer | xmtrace IR set: mode 1 -> 0 |
| run2 | 665.494 | main | motor /dev/stepper0 '6 1' - IR on: IR-cut + IR LED (night) |
| run2 | 665.506 | main | fopen /mnt/data/PQBin_night_mis4001_60HZ.bin |
| run2 | 665.507 | main | SYS 0x8004590e -> 01000000 |

**What a switch does at the device level** (main thread, both directions, all seven IR writes):
1. `write(stepper0, "6 1")` (night) or `"6 0"` (day). motor.ko does the IR-cut pulse and the IR LED.
2. 14 ms later: `fopen` of the PQBin of the new mode. The 60 Hz files are used ("Load 60 HZ IQ").
   - The import goes into the ISP library's shared memory; the log shows isp 111,304 B, awb 1,120 B, ae 7,280 B.
3. 1 ms later: one `SYS 0x8004590e` read (returns 1).
4. Nothing else: no I2C, no new ioctl, no change in the ISP call pattern. The new settings travel in the BE/FE buffers
   (not recorded).
5. In **auto** mode the main thread reads statistics every 100 ms (BE stat 0x17c8 B for R/G/B means, FE stat 8 B). In
   forced mode it does not.

**Auto decision timing** (CONFIRMED):
- day → night came 2.974 s (run1), 2.975 s (run2 start) and 2.992 s (run2 after auto) after the decision state was
  "day". That is the 30-tick confirm of review N6.
- The `[DN]` log lines show `avg_luma` 3-5 and `is_dark_env=1`: the room was dark.

So:
- run1 50.92-53.89 s and run2 50.92-53.89 s and 524.49-665.49 s are **day**;
- everything else after 53.89 s is **night**.
- The `--session` default windows of the decoder ("day 90-207 s") are therefore both night in run2.
- The recording has no real day-light scene and no auto switch towards day.

---

## 9. Teardown (SIGTERM)

The `finish` step kills the app. The main thread then runs (run1; run2 identical in order, `json:teardown`):

| t (s) | call | detail |
|---|---|---|
| 146.9935 | fopen /mnt/sdcard/boot/time_backup | mode w |
| 147.0256 | mmz_userdev MMB_FREE | phys 0x3f6d6000 |
| 147.0257 | mmz_userdev MMB_FREE | phys 0x3f62b000 |
| 147.0262 | mmz_userdev MMB_FREE | phys 0x3f380000 |
| 147.0263 | vgs VGS_EXIT? | 0xb8c |
| 147.0266 | close /dev/vgs fd 32 | |
| 147.0266 | sys SYS_REMOVE_USER_PROC |  |
| 147.0268 | write /dev/stepper1 | "3" (stop) |
| 147.0405 | write /dev/stepper0 | "3" (stop) |
| 147.0545 | close /dev/venc fd 28 | |
| 147.0546 | close /dev/venc fd 30 | |
| 147.0546 | close /dev/venc fd 31 | |
| 147.0547 | close /dev/venc fd 29 | |
| 147.0547 | close /dev/venc fd 18 | |
| 147.5654 | rgn RGN_DETACH |  |
| 147.5656 | rgn RGN_DESTROY |  |
| 147.5657 | rgn RGN_DETACH |  |
| 147.5658 | rgn RGN_DESTROY |  |
| 147.5659 | rgn RGN_DETACH |  |
| 147.5660 | rgn RGN_DESTROY |  |
| 147.5661 | rgn RGN_DETACH |  |
| 147.5661 | rgn RGN_DESTROY |  |
| 147.5662 | rgn RGN_DETACH |  |
| 147.5663 | rgn RGN_DESTROY |  |
| 147.5663 | rgn RGN_DETACH |  |
| 147.5665 | rgn RGN_DESTROY |  |
| 147.5666 | close /dev/rgn fd 33 | |
| 147.5666 | vpss VPSS_EXIT | 0x1 (55.9 ms) |
| 147.6226 | close /dev/vpss fd 25 | |
| 147.6227 | close /dev/vpss fd 26 | |
| 147.6227 | close /dev/vpss fd 27 | |
| 147.6227 | close /dev/vpss fd 24 | |
| 147.6227 | close /dev/vpss fd 17 | |
| 147.6228 | vi VI_EXIT | 0x1 (56.1 ms) |
| 147.6789 | close /dev/vi fd 21 | |
| 147.6789 | close /dev/vi fd 22 | |
| 147.6789 | close /dev/vi fd 23 | |
| 147.6790 | close /dev/vi fd 16 | |
| 147.6790 | close /dev/logmpp fd 15 | |
| 147.6791 | close /dev/mmz_userdev fd 14 | |
| 147.6791 | sys SYS_EXIT | 0x0 |
| 147.6792 | close /dev/sys fd 13 | |
| 147.7209 | vb VB_EXIT (third-party name VB_INIT is wrong) | 0x0 |
| 147.7210 | close /dev/vb fd 12 | |

After the last call the process exits. The kernel closes the remaining fds:
- isp fd 20, i2c fd 19;
- ai, ao, adec, aenc, the acomm fds, gpio, stepper0/1.

Not called explicitly:
- `VENC_DESTROY_CHN`, `VENC_STOP_RECV` (chn 0/1), `SYS_UNBIND`;
- `ISP_CLOSE_PIPE`;
- AI/AO disable, `NPU` deinit.

The kernel's release paths handle them. `venc_close` destroys the fd's channel (INFERRED from review V4). The MMZ
release prints "MMB LEAK" for every still-mapped buffer (CONFIRMED, `sysinfo.txt`).

---

## 10. run1 versus run2

| Aspect | Result |
|---|---|
| Thread set and order | identical (11 threads, same roles) |
| Bring-up sequence (to the first frames) | identical per thread. Differences only: the pid in `GPIO_REGISTER_PID` and in the `/proc` names; uninitialised stack in `_IOR` inputs; the VENC buffer id (0x1125.. vs 0x112b..); QUERY/GET_STREAM byte counts; PTS values; ±1 step in the calibration position reads |
| Hardware-programming arguments | byte-identical: VB, SYS_INIT, SYS_MOD_CTRL, VI, ISP open/attr, VPSS, VENC attr/RC/VUI, RGN, audio, 196 I2C writes |
| MMZ physical addresses | identical |
| Timing | every milestone within 1 ms before the stream starts; the stream loop starts 4.2 ms later in run2 |
| After bring-up | same loops and rates; run2 additionally has the three forced switches |
| Teardown | identical order |

Script: `cmp.py` in the session scratch folder; `json:bringup.run1/run2` hold both sequences.

---

## 11. What the rate limit hid

Limits:
- first 200 records per key in full, then every 500th;
- run2 switch windows: 20 s, up to 50 changed records per key.

Calls not recorded: run1 81,152, run2 864,419. Recorded sampled records: 224 / 1,790; window records: 0 / 2,299.

- **Bring-up: nothing hidden.** At the first GET_STREAM no key had more than 21 occurrences.
- **Keys above 200 occurrences** (per-frame loops, plus LED blink, OSD and ISP lock):

| device | request | name | calls run1 | calls run2 | rate /s | full records until (run1 / run2) | threads |
|---|---|---|---|---|---|---|---|
| /dev/gpio | `0x00000006` | GPIO_SET_VALUE | 109 | 618..1117 | 0.98 | - / 239.792 | led_blink, main, media, prompt_playback |
| /dev/isp | `0x00004d07` | ISP_WAIT_FRAME_START | 2000..2499 | 15000..15499 | 19.99 | 55.115 / 55.119 | isp |
| /dev/isp | `0x00004d0c` | ISP_LOCK (osal_down ctx+0x518) | 69 | 500..999 | 0.67 | - / 343.975 | isp, media |
| /dev/isp | `0x00004d0d` | ISP_UNLOCK (osal_up ctx+0x518) | 69 | 500..999 | 0.67 | - / 343.978 | isp, media |
| /dev/isp | `0x40204d06` | ISP_PUT_ALG_BUFF | 2000..2499 | 15000..15499 | 19.99 | 55.215 / 55.219 | isp, media |
| /dev/isp | `0x40204d0a` | ISP_PUT_STAT_BUFF | 3000..3499 | 18000..18499 | 23.89 | 53.793 / 53.793 | isp, main |
| /dev/isp | `0x80204d05` | ISP_GET_ALG_BUFF | 2000..2499 | 15000..15499 | 19.99 | 55.215 / 55.218 | isp, media |
| /dev/isp | `0x80204d09` | ISP_GET_STAT_BUFF | 3000..3499 | 18000..18499 | 23.89 | 53.792 / 53.793 | isp, main |
| /dev/mmz_userdev | `0x400c6432` | MMB_FLUSH_DCACHE_DIRTY | 13500..13999 | 106000..106499 | 140.54 | 50.161 / 50.165 | isp, media, npu_person, sound_ai |
| /dev/mmz_userdev | `0xc0506d15` | MMB_USER_REMAP_CACHED | 1500..1999 | 5500..5999 | 7.37 | 60.492 / 60.492 | main, media |
| /dev/mmz_userdev | `0xc0506d16` | MMB_USER_UNMAP | 1500..1999 | 5500..5999 | 7.37 | 60.592 / 60.594 | main, media, sound_ai |
| /dev/mmz_userdev | `0xc0506d17` | MMB_VIRT_GET_PHYS | 5500..5999 | 45500..45999 | 60.95 | 53.417 / 53.417 | media, npu_person, sound_ai |
| /dev/npu.0 | `0x40046e1e` | NPU_INFERENCE (start one segment) | 9500..9999 | 75500..75999 | 100.59 | 52.245 / 52.241 | npu_person, sound_ai |
| /dev/npu.0 | `0x80046e20` | NPU_STOP | 1500..1999 | 15000..15499 | 20.32 | 60.072 / 60.064 | npu_person, sound_ai |
| /dev/npu.0 | `0xc0046e1f` | NPU_INIT_CFG | 1500..1999 | 15000..15499 | 20.32 | 60.028 / 60.023 | npu_person, sound_ai |
| /dev/npu.0 | `0xc0046e21` | NPU_IMG_EXT_CFG | 1500..1999 | 15000..15499 | 20.32 | 60.028 / 60.023 | npu_person, sound_ai |
| /dev/npu.0 | `0xc0046e2a` | NPU_SET_DDR_PROTECT | 7500..7999 | 60000..60499 | 79.94 | 52.762 / 52.757 | npu_person |
| /dev/npu.0 | `0xc0046e2b` | NPU_GET_DDR_PROTECT | 3500..3999 | 30000..30499 | 39.97 | 55.247 / 55.259 | npu_person |
| /dev/npu.0 | `0xc0086e29` | NPU_WAIT_IRQ | 9500..9999 | 75500..75999 | 100.59 | 52.245 / 52.241 | npu_person, sound_ai |
| /dev/rgn | `0x4004520a` | RGN_UPDATE_CANVAS | 200 | 1500..1999 | 2.0 | - / 141.576 | media, osd |
| /dev/rgn | `0xc0305208` | RGN_GET_CANVAS | 200 | 1500..1999 | 2.0 | - / 141.575 | media, osd |
| /dev/sys | `0x40185920` | SYS_WRITE_USER_PROC | 3500..3999 | 30000..30499 | 40.3 | 55.123 / 55.133 | media, npu_person, sound_ai |
| /dev/sys | `0x80085904` | SYS_GET_CUR_PTS | 6000..6499 | 46000..46499 | 60.62 | 48.56 / 48.564 | isp, media |
| /dev/venc | `0x40d04527` | VENC_SEND_FRAME | 2000..2499 | 15000..15499 | 19.99 | 55.309 / 55.313 | sd_feeder |
| /dev/venc | `0x41804507` | VENC_RELEASE_STREAM | 4000..4499 | 30000..30499 | 39.97 | 50.347 / 50.365 | media |
| /dev/venc | `0x80204509` | VENC_GET_BUF_INFO | 4000..4499 | 30000..30499 | 39.97 | 50.292 / 50.297 | media |
| /dev/venc | `0x80584508` | VENC_QUERY_STATUS | 4000..4499 | 30000..30499 | 39.97 | 50.347 / 50.364 | media |
| /dev/venc | `0xc1884506` | VENC_GET_STREAM | 4000..4499 | 30000..30499 | 39.97 | 50.347 / 50.364 | media |
| /dev/vgs | `0x40044a02` | VGS_SUBMIT_JOB | 1500..1999 | 15000..15499 | 19.98 | 60.221 / 60.217 | npu_person |
| /dev/vgs | `0x40084a03` | VGS_WAIT_DONE | 1500..1999 | 15000..15499 | 19.98 | 60.221 / 60.217 | npu_person |
| /dev/vgs | `0x41504a04` | VGS_ADD_TASK_SCALE | 1500..1999 | 15000..15499 | 19.98 | 60.221 / 60.217 | npu_person |
| /dev/vgs | `0xc0044a00` | VGS_CREATE_JOB | 1500..1999 | 15000..15499 | 19.98 | 60.22 / 60.216 | npu_person |
| /dev/vpss | `0x40a05016` | VPSS_RELEASE_OCHN_FRAME | 3500..3999 | 30000..30499 | 39.97 | 52.808 / 52.812 | npu_person, sd_feeder |
| /dev/vpss | `0xc0085015` | VPSS_ACQUIRE_OCHN_FRAME | 3500..3999 | 30000..30499 | 39.97 | 52.758 / 52.762 | npu_person, sd_feeder |

What this means:
- **New kinds of calls cannot be hidden**: every new key gets 200 full records. Both runs have the same 122 device+request keys, all
  with their first records.
- **Loop structure is fully visible:**
  - for the first 3-15 s of streaming (until ~48.6-60.6 s);
  - for 2.5 s after each run2 switch (50 records per key);
  - in the 1/500 samples spread over both runs.
- **Hidden** are rare events on an already-busy key. For example a `GET_STREAM` error, a VPSS acquire timeout, an
  extra QUERY, or a `WAIT_FRAME_START` timeout during an IR switch.
  - No failing call appears anywhere in either run, outside the expected start-up failures (GC3003 probe EAGAIN ×2,
    the two pre-stream frame-start timeouts, GPIO EALREADY).
  - Occurrence counts stay linear (e.g. WAIT_FRAME_START 20.0/s over 740 s), so there was no lasting frame loss.
    Single lost frames would not show.
- **Per-frame argument detail** after the limit is sampled. Examples: the BE index sequence, IDR spacing in GET_STREAM,
  VPSS time_ref.
  - It is regular in every full stretch, so this does not matter for a replayer.
  - The missing MMZ contents (section 12) have nothing to do with the rate limit.

---

## 12. What a replayer must patch, and what is still missing

**Patch table** (per field in `json:requests.*.fields_in/out[].patch`):

| Class | Fields | Do |
|---|---|---|
| user_ptr | VPSS ACQUIRE +4; VENC GET_STREAM +8 / RELEASE +0; SYS WRITE_USER_PROC +8; AI/AO SET_DEV_PARAM +8; NPU INIT_CFG/DDR_PROTECT args; MMB_USER_UNMAP and MMB_VIRT_GET_PHYS +16 (VA); MMB_FLUSH_DCACHE_DIRTY +4 (VA) | point at your own buffers |
| phys | everything returned by ALLOC, GET_*_INFO, GET_CANVAS, ACOMM BIND, AI/AO proc, VENC GET_BUF_INFO, ISP GET_ALG/STAT_BUFF | take from your own call results. The values are stable, but do not hard-code them |
| from_prev | ISP PUT_ALG = GET_ALG out; PUT_STAT = GET_STAT out; VPSS RELEASE = the acquired frame; VENC RELEASE = GET_STREAM out from +8; VENC SEND_FRAME +48 = acquired VPSS(1,1) frame; VGS task +8 = acquired VPSS(1,2) frame | echo |
| handle | VI/VPSS BIND_FD words, VENC SET_CHN, RGN handles, VGS job handle, BE/FE/stat indices, VENC buffer id | from context |
| garbage | input bytes of every `_IOR` request; ISP ALG +4/+20; SEND_FRAME +4..+47 | zero them |
| timestamp / pid | SYS_GET_CUR_PTS out; frame PTS; `/proc` names with the pid | own values |

**Still missing for a vendor-free pipeline:**
1. **The BE (0x2400 × 5) and FE (0x100) buffer contents per frame**, for day, night, the switches and several light
   levels. These carry AE (sensor-sync records), AWB, CCM, gamma, NR and sharpening.
   - Fix in xmtrace 1.2: in the `MMB_FLUSH_DCACHE_DIRTY` hook (it has phys, VA and size), copy the range through the
     tracer's own read-only `/dev/mem` window **after** the real flush returns. Only then is the data in DRAM, and it is
     still before the app's `PUT_ALG_BUFF`. Do it for the BE/FE sizes (0x2400 / 0x100), for every Nth frame and for
     every frame inside a switch window. Read the statistics buffers the same way right after `GET_STAT_BUFF` returns.
   - Also add the ranges announced by `MMB_USER_REMAP(_CACHED)` to the snapshot table, for the statistics buffers.
2. **Memory behind pointers:** NPU `INIT_CFG` context and DDR-protect structs, VENC pack descriptors, AI/AO gain values.
   These need per-request deep copies (sizes: NPU net info 1736 B / hw ctx 216 B per the third-party header; DDR
   protect 24 B; pack 136 B × count).
3. **A real day scene and an auto switch to day:** record with light.
4. Audio data flow (poll thresholds written into the FIFO header): not visible to ioctl hooks; memory only.

---

## 13. Corrections to earlier material

| Source | Claim | Recording |
|---|---|---|
| RTSP_REPLACEMENT_REVIEW_2 V6 | "vendor table has {0,1,0} for every pipe" | SYS_INIT sends **{1,1,0} for pipe 1** (the pipe in use), {0,1,0} for the others |
| `xm_pipeline_abi.h` (`XM_DEFAULT_MIPI_RATE_MBPS`, "verified 0x34eb8") | MIPI rate 594 | **678** Mbit/s (log agrees); review V12 had left the vendor value open (594 only for sensor type 19) |
| `xm_pipeline_abi.h` | `XM_IOCTL_VB_INIT 0x420a` | it is **VB_EXIT**; VB_SET_CONFIG creates the pools |
| `xm_pipeline_abi.h` | RC param `h264_cbr {max_i_prop +0xd4, …, max_qp +0xdc, min_qp +0xe0, max_i_qp +0xe4, min_i_qp +0xe8}` | the app runs **VBR**: change_pos +0xd4, max/min I prop +0xd8/+0xdc, re-encode +0xe0, QP map +0xe4, **max_qp +0xe8, min_qp +0xec, max_i_qp +0xf0, min_i_qp +0xf4** |
| `xm_pipeline_abi.h` | `XM_PT_JPEG 26` for the snapshot channel | the app's third channel is **MJPEG, PT 1002**, 960x720, and is idle |
| `xm_pipeline_abi.h` | 160-B `xm_vpss_frame_info_kern` | wrong; `xmtap_abi.h` `xm_video_frame_info` matches |
| `xm_pipeline_abi.h` | ISP_OPEN_PIPE +12 = bayer format | holds 0x110 |
| review V12 / `xm_pipeline_abi.h` | the 156-B sensor-sync blob of ISP_OPEN_PIPE must be filled (xm_capture leaves it zero) | the vendor's blob is nearly empty too: only +20 (2/1), +24 (1), +28 (0x3006), +76 (2) and +176 (0x60) are set. The six AE sync records are not in it (per V12 they go to BE+0x189c) |
| `xm_pipeline_abi.h` | VI_BIND_FD / VPSS_BIND_FD packing | packing right (kernel-checked); the app uses **dev 1 / pipe 1 / group 1**, not 0 |
| `sensor_tables.h` | MIS4001 25 fps table | the app's table is the same except VTS 0x08ca (20 fps) |
| `xm_audio_abi.h` | AI 0x0b, 0x12 | 0x0b = VQE_ENABLE, 0x12 = GET_SHARE_MODE (ai_ioctl table) |
| task brief | "51 snapshots of MMZ buffers (ISP BE/FE/stat …)" | all 51 (and run1's 7) stored **0 bytes**, 0 mappings visited |
| task brief | run1 "steady day", run2 "day 90-207 s" | **night** from 53.89 s in both runs (dark room); real day in run2 only 524.5-665.5 s |
| review N5 context | the app drives IR only through motor.ko | at start it also pulses the IR-cut pins 23/24 directly over `/dev/gpio` (300 ms steps) and sets the IR LED pin 20 low |

---

## 14. `bringup.json` keys

| Key | Content |
|---|---|
| `generated_from` | sha256 of each `xmtrace.bin` and `decoded.json`, record counts |
| `conventions` | units, status and patch classes |
| `threads` | role notes; tid → role per run |
| `requests` | one entry per device+request: name, status, kernel handler, direction/size, `fields_in`/`fields_out` (offset, size, name, status, patch, note), `replay` note, per-run stats (calls, rate, threads, time of the 200th record) |
| `bringup.<run>` | `t_end`, `phases`, `compact` (one line per call) and `records`: every device record from app start to the first frames of both H.264 channels, with `t`, `t_ret`, `dt_thread_ms`, thread, fd, request, name, `in`/`out` hex, decoded fields, return, duration and phase |
| `sensor_i2c.<run>` | every I2C operation with slave, register, value, time and gap |
| `mmz.<run>` | ALLOC/FREE/REMAP list; `mmz_names_from_dmesg` |
| `loop_examples_run1` | full-argument examples of each steady-state loop |
| `day_night_events` | motor IR writes, PQBin opens, SYS 0x0e reads, tracer IR actions |
| `switch_windows_run2` | per window: main-thread records and per-key counts |
| `teardown.<run>` | the main thread's teardown records |
| `summary` | the decoded configuration in one block |

Generator: `gen.py` + `decoders.py` (session scratch folder `bringup\`), inputs `captures/run{1,2}/decoded.json` and
`sysinfo.txt`. The files were not modified.
