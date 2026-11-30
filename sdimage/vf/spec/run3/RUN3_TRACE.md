# run3-lit: the tracer log, the bring-up on cctv-sd v0.8, the switches and the day/night ticks in a lit room

Analysis of the recording `sdimage/xmtrace/captures/run3-lit/` (2026-11-29 08:14–08:22 local, CST = UTC − 6 h):
the stock app `swann_2505ac` (sha256 `56319964…dceb`) under xmtrace 1.1, in a maintenance boot of cctv-sd v0.8,
room light on, camera looking at the ceiling. Written for the vendor-free firmware (`sdimage/vf/`). The camera was
not touched for this document and the recording files were only read (all 20 entries of `SHA256SUMS` verified).
No picture was rendered: the frame dumps were used for three numbers per buffer (mean Y, U, V) only.

Evidence tags (as in ISP_NIGHT_SPEC):

| Tag | Meaning |
|---|---|
| **[V]** | verified: seen in the recorded data (trace, app log, mmzdump, status text) |
| **[D]** | derived: computed from the data, or read from the disassembly of `swann_2505ac` |
| **[I]** | inferred: consistent with the evidence, not checked |

"t" is trace seconds (CLOCK_MONOTONIC since the tracer's header record; t = 0 is 14:14:08.6636 UTC =
08:14:08.6636 local, CLOCK_MONOTONIC 84.982437 s). Data files are in `trace/` (section 1).

---

## 0. Results in short

1. **The current decoder works on this 1.1 log.** `xmtrace_decode.py` (sha256 `83a2a192…38d8`, unchanged while this
   was written; snapshot in `trace/decoder/`) decodes all 11,100 records: 0 problems, 0 dropped, 0 missing sequence
   numbers **[V]**. It also re-decodes run1 and run2 byte-identically to their existing `decoded.json` **[V]**. No 1.1
   decoder had to be reconstructed.
2. **The bring-up hardware programming is byte-identical to run1/run2 except for the owner's encoder settings.**
   All 196 sensor writes, VB, SYS, VI, ISP, VPSS, RGN, VGS, NPU and audio arguments are the same **[V]**. The
   differences are:
   - VENC chn 0 bit rate 3072 instead of 4096 kbit/s;
   - VENC chn 0/1 QP limits min 26 / max I 40 / min I 26 instead of 22 / 36 / 20;
   - one byte of uninitialised struct padding in `ISP_OPEN_PIPE`;
   - the expected run-to-run noise (pids, stack garbage, VENC buffer ids).

   The timing and the main thread differ because `/tmp/booted` exists: there is no pan/tilt calibration, no
   `ps | grep start_led`, and the app logs "Device is warm booted." Everything starts 14.09 s earlier. Section 3 has
   the full list.
3. **Correction: `ISP_OPEN_PIPE` +0xac is not a gain.** ISP_NIGHT_SPEC 3.2 calls +0xac "0xfc00 (63x = route max
   gain)". Bytes +173…+175 are padding the app never writes (`isp_init` 0x503584 stores only the u8 at +172 and the
   u32 at +176) **[D]**. They hold stack garbage: 0xfc in run1/run2, 0xd8 in run3 **[V]**.
4. **The switches are the same mechanism in light as in the dark** **[V]**:
   - IrLedOp, then a motor `write("6 x")` that blocks 12.3–13.7 ms in every one of the 10 switches of the 3 runs;
   - PQBin `fopen` 0.2–0.3 ms after the write returns;
   - the import, with one `SYS 0x8004590e` read inside;
   - nothing else: no I2C, no VI/VPSS/VENC call, no new ioctl. The ISP per-frame loop runs on.

   New in run3:
   - The first night→day switch by the algorithm ever recorded.
   - The night import took about 22 ms instead of about 3 ms (first use of the night file since boot; cold page
     cache **[I]**).
   - The raw colour ratios show the IR-cut/IR-LED change complete 100–200 ms after the motor write **[V]**.
5. **Correction: the auto switch to DAY took 4.0 s, not "immediately".** The tracer's auto command came at t =
   356.1995 (08:20:04.863) and set the algorithm's state word to NIGHT. The algorithm counted 40 consecutive day
   conditions (BG 0.75–0.76 < 0.8) on its 10 Hz tick and switched at t = 360.1953 (08:20:08.859), 3.996 s later
   **[V]**. 08:20:08 is the time of the DAY switch, not of the auto command.
6. **The vendor rule (ISP_NIGHT_SPEC 9.1) reproduces all 3,466 `[DN]` ticks exactly.** It reproduces:
   - the flags;
   - the ratios (recomputed from the means);
   - every printed counter (printed before the tick's own update, which the disassembly confirms);
   - the switch tick (the predicted one is 0.4 ms before the motor write).

   **[V]/[D]** The tick inputs are proven on the BE statistics dumps: R/G/B means = group-A sums (stat
   +0x1650/+0x1658/+0x1660) ÷ count C (+0x16B4). In night, counts A and B were 0–1 while C was about 9,000 **[V]**.
7. **In this lit room, the vendor rule leaves NIGHT by itself after 4.0 s, in auto mode only.** With IR on and the
   room light on: RG 0.91–0.94, BG 0.71–0.76, diff 0.16–0.23, avg_luma 18. BG < 0.8 holds on every tick, so the rule
   leaves NIGHT. In forced night the tick reads nothing and never leaves **[V]**. Without the tracer's state re-arm,
   the vendor algorithm would still have believed "day" (its state word is not touched by forced modes) and kept the
   camera in IR **[D]**.

   In DAY it never counts a night condition:
   - luma 40–66, so "dark" is never true;
   - the 8 dark ticks right after the switch had BG 0.47–0.49, below the 0.65 grey threshold.

   The rule is loop-free in this room **[V]**. Under warm light the grey day→night path cannot fire, so in a dimly
   lamp-lit room the vendor only goes to night at luma ≤ 3 **[D]**. Section 5.5 has what this means for vf.

---

## 1. Sources, tools, data files

Inputs (read-only):
- `captures/run3-lit/` (`xmtrace.bin` sha256 `eba49c06…96e`, `main-current` `5a3e2e86…8d2`, `session.txt`,
  `sysinfo.txt`, `isp_*.mmz`, `frames_*.mmz`, `umap_*.txt`);
- `captures/run1`, `captures/run2`;
- the driver log `scratchpad/run3lit/rec.log`;
- `extract/app/swann_2505ac`, `extract/data/PQBin_*`;
- the specs BRINGUP_SPEC, ISP_NIGHT_SPEC.

Disassembly: `arm-linux-gnueabihf-objdump` (WSL) and `sdimage/xmtrace/tools/arm_xref.py`.

Regenerate everything (standard-library Python, about 30 s; run1/run2 are read from their `decoded.json`, which the
current decoder reproduces byte for byte):

```
cd C:\cctv-1\sdimage\vf\spec\run3\trace
python -I decoder\xmtrace_decode_snapshot.py ..\..\..\..\xmtrace\captures\run3-lit\xmtrace.bin --json decoded_run3.json
for %s in (cmp_bringup keys_compare dn_ticks switches proc_text facts) do python -I scripts\%s.py .
```

| File (`trace/`) | Content |
|---|---|
| `decoder/xmtrace_decode_snapshot.py` | copy of `sdimage/xmtrace/xmtrace_decode.py` as used (sha256 `83a2a192…38d8`, 07:40) |
| `decoded_run3.json`, `decoded_run3_all.txt`, `decoded_run3_summary.txt` | the decoded log (`--json`, `--all --session`, `--summary`) |
| `bringup_diff.txt` | run1↔run2, run1↔run3, run2↔run3 per thread role, with the run-to-run noise of BRINGUP_SPEC §10 masked; word-level diff of every changed record |
| `bringup_diff_raw.txt` | the same with only pointers normalised (shows the masked noise) |
| `bringup_milestones.csv` | 21 milestones in the three runs, absolute and relative to the first sensor probe |
| `keys_compare.txt` | device+request keys new/missing in run3, role changes, regular files opened |
| `dn_ticks_run3.csv` | every `[DN]` tick: trace time, phase, all fields, recomputed RG/BG/diff, rule condition and term, simulated counters, check flags |
| `dn_summary.txt` | phase tables, threshold evidence, the tick sequences around the switches, the BE-statistics cross-check |
| `dn_stat_crosscheck.csv` | R/G/B sums and counts A/B/C of all 36 BE-stat halves, the means they give, the nearest tick |
| `switch_sequences.txt`, `switch_timeline.csv` | the three IR switches step by step (trace + app log) |
| `isp_proc_timeline.csv` | AE/AWB/CSC/DGN fields of the ISP status text in 24 samples (18 mmzdump, 6 umap) |
| `run3_trace_facts.json` | the key numbers of this document, machine-readable |
| `scripts/*.py` | the generators (`r3lib.py` shared helpers) |

---

## 2. The log, the clocks and the phases

### 2.1 Decoder status **[V]**

- Header: `xmtrace 1.1`, pid 774, `LD_PRELOAD='/tmp/xmtrace.so /lib/bindlocal.so'`, copy method `process_vm_readv`,
  cap 12 MiB, K = 200, M = 500, IR override armed.
- Records: 11,100 in all:

  | Type | Count |
  |---|---|
  | IOCTL | 10,276 |
  | OPEN | 285 |
  | CLOSE | 245 |
  | RW | 229 |
  | SNAP | 32 |
  | STATS | 8 |
  | I2C | 7 |
  | IRCTL | 5 |
  | NOTE | 5 |
  | MMAP | 5 |
  | MUNMAP | 2 |
  | HDR | 1 |

- Span 506.15 s. 532,399 calls were not recorded (rate limit). 1,121 records are 1/500 samples and 2,188 were kept
  by the three switch windows.
- Integrity: dropped 0, write failures 0, copy faults 0, sequence gaps 0.
- The 32 `SNAP` records stored 0 bytes (0 mappings). This is the known 1.1 limitation: MMZ is mapped inside
  `MMB_USER_REMAP` ioctls. The MMZ contents of this run come from `mmzdump` instead.
- Decoder: every section (`--summary`, `--all`, `--json`, `--session`) runs without an error. The 1.2-only
  sections are empty for a 1.1 log, as documented.

### 2.2 Clock alignment

- **Trace ↔ wall clock.** The header's CLOCK_REALTIME is used. App-log (svlogd) lines then agree with the trace to
  well under 1 ms **[V]**. Examples:
  - IrLedOp is logged 0.3–0.4 ms before the motor write it causes, in all three switches;
  - SIGTERM is logged 0.2 ms after the trace's `time_backup` fopen.
- **mmzdump ↔ trace.** The header's CLOCK_MONOTONIC (84.982437 s) is subtracted. The BE-statistics dumps then match
  `[DN]` ticks 0–20 ms away to the second decimal of the means (section 5.3) **[V]**.
- **umap pages** carry no time stamp. They are placed with the driver log: trace ≈ driver − 8.75 s **[D]**. The
  offset is fitted on the six mmzdump samples, where it ranges 8.46–8.80 s, so a umap time is good to about ±0.4 s.

### 2.3 Phases (trace seconds) **[V]**

| t (s) | local | event |
|---|---|---|
| −5.43 / −0.40 / −0.02 | 08:14:03 / :08 | session `check` / `stopped` / `start`. The boot instance (pid 335) logged its media bring-up at 08:13:25 and DAY at 08:13:30, and ran until 08:14:06 without `[DN]` lines. `/mnt/config/ir_dbg` is touched only by `start` (PROCEDURE.md) |
| 0.0013 | 08:14:08.665 | IRCTL armed (mode 0 auto, state 0, algorithm state 0) |
| 30.933 | 08:14:39.597 | media thread: sensor probe (start of the media bring-up) |
| 31.372 | 08:14:40.036 | first VENC frame |
| 35.920 | 08:14:44.584 | start-up DAY (`6 0`, day PQBin). **Phase A** (auto, lit, DAY) begins |
| 76.8–78.2, 80.0, 89.5, 185.5–186.9 | | `isp_A1`, `frames_A`, `npu_A`, `isp_A2` dumps |
| 203.2–232.1 | 08:17:32–08:18:01 | luma 40–49 instead of 55–56 (a person in the bottom-right corner **[I]**) |
| 233.1122 | 08:18:01.776 | IRCTL set mode 0 → 2 (force night). **Phase B** begins. Motor `6 1` at 233.1943 |
| 250.98–252.39, 254.30, 352.06–353.47 | | `isp_B1`, `frames_B`, `isp_B2` |
| 356.1995 | 08:20:04.863 | IRCTL set mode 2 → 0 (auto, algorithm state := night). **Phase C** begins |
| 358.2017 | 08:20:06.865 | IRCTL mark (window only) |
| 360.1953 | 08:20:08.859 | the algorithm's DAY switch (`6 0`) |
| 387.9–389.3, 391.2, 502.2–503.7 | | `isp_C1`, `frames_C`, `isp_C2` |
| 505.526 | 08:22:34.190 | SIGTERM (session `finish`), app exit 506.15 |

Session step → IRCTL latency: night +334 ms, auto +742 ms, mark +164 ms. The tracer polls `/tmp/xmtrace_ir` from its
ioctl hook, at most once a second **[V]**.

---

## 3. Bring-up compared with run1 and run2

### 3.1 Method

Records are grouped per thread role. Roles are assigned by what a thread does first, not by order of appearance:
run3 has no calibration thread, so the order-based map of BRINGUP_SPEC's `gen.py` would mislabel every thread.
They are compared with difflib from app start to the first `VENC_GET_STREAM` of the second channel.

Keys hold the argument bytes in the request's direction (`_IOW` in, `_IOR` out, `_IOWR` both). User and kernel
pointers are normalised. These are masked, all of them shown to differ between run1 and run2 for non-hardware
reasons (BRINGUP_SPEC §10):
- `VENC_GET_CHN_ATTR` / `GET_RC_PARAM` inputs (stack);
- `SEND_FRAME` +4…+47;
- the frame PTS;
- the VENC buffer id;
- the stream-loop byte counts;
- the pid in `/proc` names and in `GPIO_REGISTER_PID`;
- the calibration position reads.

With these masks, run1↔run2 is identical in every role, apart from one extra stream-loop record at the window end
**[V]**. Every remaining run1↔run3 difference is therefore real.

### 3.2 Every difference

| # | What | run1 / run2 | run3 | Cause | Tag |
|---|---|---|---|---|---|
| 1 | PT end-stop calibration | thread `ptz_calibration`, 38 stepper records 1.03–14.06 s, then `swann_config.dat` read at 14.04 s | absent | `access("/tmp/booted")` succeeds: 0x15460 skips the "Waiting for start_led…" path, 0x3ea0c logs "Device is warm booted." (run1/run2: "cold booted", which runs `echo 123 > /tmp/booted`) | [V] log + trace, [D] code |
| 2 | `popen("ps \| grep 'start_led' \| grep -v grep")` | 0.0059 s | absent | same branch | [V] |
| 3 | main-thread order | `/dev/stepper0/1` opened at 1.026 s; two `pos` reads at 14.07/14.08 s; dev.ini 14.10 s | dev.ini 0.0066 s, GPIO set-up 0.008–0.92 s (same calls, same 300 ms IR-cut pulses), `/dev/stepper0/1` opened at 0.925 s, `mmcblk1p2` 0.927 s | warm-boot path | [V] |
| 4 | absolute timing | sensor probe 45.024 s | 30.933 s (−14.091 s) | 1 + 3. The 30 s wait before the probe is unchanged (30.0 s) | [V] |
| 5 | `ISP_OPEN_PIPE` byte +173 | 0xfc | 0xd8 | uninitialised padding: the builder (0x503770–0x5037c8) copies +0…+15, memcpy +16…+171 (156 B), strb +172 (bus), str +176 (0x60). +173…+175 are never written, and there is no memset of the struct | [V] value, [D] code |
| 6 | VENC chn 0 `SET_CHN_ATTR` +80 (max bit rate) | 4096 | **3072** | owner setting (log "set ch[0] bitrate to 3072") | [V] |
| 7 | VENC chn 0 and chn 1 final `SET_RC_PARAM` | +236 min QP 22, +240 max I QP 36, +244 min I QP 20 | **26, 40, 26** (+232 max QP 40 unchanged) | owner QP floors (log "max_qp: 40, max_i_qp: 40, min_qp: 26, min_i_qp: 26") | [V] |
| 8 | `GET_RC_PARAM` output, echoed by `SET_RC_PARAM`, +252 / +268 | 0xbf9256c3 / 0xbf98dea1 (run1 = run2) | 0xbf9156c3 / 0xbf97dea1 (both channels) | kernel-returned; meaning unknown. Not user stack: ASLR moves the main stack between runs while run1 = run2 here | [V] values |
| 9 | first reader of `/mnt/config/swann_config.dat` | ptz thread 14.042 s | media thread 31.1154 s, between chn 0's final `SET_RC_PARAM` and chn 1's `GET_CHN_ATTR` | lazy load by whichever thread asks first | [V] / [I] |
| 10 | `/proc` entries | `xmcl.868`, `svp_868` | `xmcl.774`, `svp_774` | pid | [V] |
| 11 | OSD font rendering | RGN_CREATE handle 0 70 ms after the font open | 22 ms faster (handle 0) and 28 ms faster (handle 3) | v0.8's Px437 font in place of the stock `Perfect DOS VGA 437.ttf`, same path | [V] timing, [I] cause |
| 12 | stream start | first GET_STREAM probe + 0.4864 s | probe + 0.4389 s (−47.5 ms) | 11. The mirror/flip passes and the last I2C write move with it (−48 ms) | [V] |
| 13 | start-up prompt | `ready4pairing.pcm` read; ACOMM user ring (ADD + BIND, 0x20f4 B); GPIO 17 high 50.794–54.184 s (3.39 s) | `fopen` → ENOENT; no ACOMM ring; GPIO 17 high 35.794–38.297 s (2.50 s) | v0.8 data partition has no prompt file (log "fail to read audio file") | [V] |
| 14 | start-up DAY set | probe + 5.895 s | probe + 4.987 s (−908 ms) | the vendor Wi-Fi SSID scan took 0.25 s instead of 1.15 s (log "[SCAN]" → "Configuration found!") | [V] |

The following are identical, byte for byte or within 1 ms **[V]**:
- the I2C probe (GC3003 EAGAIN ×2, MIS4001 id 0x13/0x11);
- all 196 sensor writes and 7 reads, in the same order;
- the SYS_MOD_CTRL clock/reset sequence (reset pulse 343 µs vs 348/347 µs);
- VB, SYS_INIT, VI, ISP buffers, VPSS, VUI, RGN, VGS, NPU and audio;
- every MMZ physical address;
- the 2 frame-start timeouts (77.9 ms) before the first frame, 8.5 ms later.

The v0.8 `enable_sensor` at boot did its job: the probe at 31.017 s reads the chip id before the app's own
clock/reset **[V]**. Whether the libstdc++ shim is loaded cannot be seen in a device-call trace. Its only possible
trace is different stack garbage (row 5) **[I]**.

Teardown (SIGTERM): the same 44 main-thread records in the same order. It is faster (0.62 s instead of 0.73 s;
VPSS_EXIT 41.5 ms instead of 55.9 ms) **[V]**.

### 3.3 Run-time differences after the bring-up (whole recording, `keys_compare.txt`) **[V]**

| What | Detail | Cause |
|---|---|---|
| New request `/dev/vgs 0x41504a06` (`_IOW('J',0x06,336)`) | 8 calls in the `sd_feeder` thread at 246.7–257.2 s. +8 and +168 = the same VPSS(1,1) 960×720 frame (in place), +328 = 1, +332 = a user pointer | around the two "EVENT - PetDetection" (08:18:15, 08:18:24): the app draws its detection box on the SD stream **[I]** |
| Stepper position reads by `npu_person` | 13 `pos` read pairs at 120–489 s, no move | "Motion Tracking enable" with detections in light **[I]**. run1/run2 had none |
| New thread writes GPIO 17 := 1 at 68.84 s, never reset | the RTSP back-channel thread ("[BC] speaker enabled (UDP)" at 08:15:17) | an RTSP client with audioback (`sn bacecc92…`). run1/run2 had no RTSP client at all |
| GPIO 17 prompt thread | see 3.2 #13 | |

No key of run1/run2 is missing in run3 **[V]**.

---

## 4. The switches: forced NIGHT and auto → DAY

### 4.1 Timing of all switches, run3 next to run1/run2 (ISP_NIGHT_SPEC 4.1) **[V]**

All offsets are relative to the motor write. The write duration is the `dur` of the `write()` record.

| Switch | Trigger | IrLedOp (log) | motor write, blocking | PQBin fopen | `SYS 0x8004590e` (inside the import) | "Import ISP total len" | first `[DN]` after |
|---|---|---|---|---|---|---|---|
| run1/run2 start-up DAY | DN init callback | 50.918 | `6 0`, 13.6 ms | +13.9 / +13.8 | +14.8 / +14.7 | ≈ +16 | 50.936 DAY |
| run1/run2 auto NIGHT | 30th night tick | 53.893 | `6 1`, 13.6 / 13.0 ms | +13.8 / +13.2 | +14.8 / +14.5 | | 53.99 NIGHT |
| run2 forced NIGHT | IRCTL 208.177 (+16 ms) | 208.193 | `6 1`, 12.9 ms | +13.1 | +13.7 | +17.9 | none (forced) |
| run2 forced DAY | IRCTL 524.404 (+89 ms) | 524.492 | `6 0`, 13.7 ms | +13.9 | +14.3 | | none |
| run2 auto NIGHT | IRCTL auto 662.502 → 30 ticks | 665.493 | `6 1`, 12.5 ms | +12.7 | +13.1 | | 665.59 NIGHT |
| **run3 start-up DAY** | DN init callback ("Athena SDK init done!" +26 ms before) | **35.9195** | `6 0` 35.9199, **13.7 ms** | **+13.9** | **+14.7** (0.05 ms) | +15.4 | **35.9362 DAY** (+16.3 ms) |
| **run3 forced NIGHT** | **IRCTL 233.1122 (+82.1 ms)**, the next 100 ms tick | **233.1939** | `6 1` 233.1943, **13.5 ms** | **+13.7** | **+31.9, 2.33 ms long** | **+36.0** | **none** for 123 s (forced: no statistics read, no line) |
| **run3 auto → DAY** | **IRCTL auto 356.1995; ticks 356.2947 … 360.1949 (40)** | **360.1950** | `6 0` 360.1953, **12.3 ms** | **+12.6** | **+13.5** (0.06 ms) | +15.6 | **360.2939 DAY** (+98.6 ms) |

Steps inside the app, unchanged from the dark-room runs:

1. A decision: the 30th/40th tick, or a forced mode on the next 100 ms tick. Then event 5 IrLedOp ("Set to
   NIGHT/DAY mode").
2. `write(stepper0, "6 1"|"6 0")`. It blocks 12.3–13.7 ms in all 10 switches of the three runs.
   - ISP_NIGHT_SPEC 4.1 describes this as "after 13 ms": that is this write's duration.
   - `vf_isp_api.h` comments "a 10 ms write". The measured value is 12.3–13.7 ms.
3. 0.2–0.3 ms after the write returns, `fopen` of the PQBin of the new mode (60 Hz files, "Load 60 HZ IQ").
4. The import (`isp_vreg_import` of isp / awb / ae, 119,852 B). It contains one `_IOR('Y',0x0e,4)` on `/dev/sys`
   (in 0xffffffff, out 1).
5. The AWB saturation/CCM settings, in process (no ioctl; see 4.3 for their effect).
6. The next tick.

Nothing else happens, in either direction:
- no I2C;
- no VI/VPSS/VENC call;
- no new ioctl;
- the ISP thread's per-frame loop continues unchanged;
- the other threads show only their normal loops in [−1 s, +3 s] (`switch_sequences.txt`) **[V]**.

The ISP loop records in the windows are rate-limited samples, so a single lost frame would not show.

New in run3:

- **The night import took about 22 ms** (fopen → "Import ISP total len" 22.3 ms; the `SYS 0x0e` call 18 ms after
  the fopen and itself 2.3 ms long). The other imports took 1.5–4.7 ms from fopen to "Import ISP total len" (run3
  start-up 1.5, auto day 3.1; run2 forced night 4.7), with the `SYS 0x0e` call 0.4–1.3 ms after the fopen. The
  boot instance had only imported the day file, so this was the first read of the night file since boot **[I]**
  (cold page cache: squashfs on SPI NOR).
- **IRCTL → motor latency is the tick phase:** +82 ms here, +16 ms and +89 ms in run2. The forced mode is applied
  on the next 100 ms tick **[V]**.
- **The forced mode stops the statistics reads at once.** The window opened at 233.1122 keeps every main-thread
  record from then on. After the switch it contains no `GET_STAT_BUFF`/`REMAP` of the main thread until the auto
  command; the first comes at 356.2945, 95 ms after it **[V]**.

### 4.2 The auto → DAY switch, tick by tick **[V]** (`dn_summary.txt`)

```
356.1995  IRCTL auto: mode 2 -> 0, algorithm state word := 1 (night = the current state byte)
356.2945  main: GET_STAT_BUFF, REMAP fe_stat 8 B + be_stat half 0x17c8, 2 x UNMAP, PUT_STAT_BUFF  (95 ms later)
356.2947  [DN] state=NIGHT luma 18 RG 0.92 BG 0.76 diff 0.16  night_cnt 0 day_cnt 0   (day condition: BG<0.8 and BG<0.9&diff>0.1)
356.3946  [DN] ... day_cnt 1
   ...    every 0.1 s (spacing 0.0999 s median), day_cnt 2 ... 38, RG 0.91-0.92, BG 0.75-0.76, diff 0.16, luma 18
360.1949  [DN] state=NIGHT luma 18 RG 0.91 BG 0.75 day_cnt 39      <- 40th qualifying tick; the counter becomes 40
360.1949+ puts("[DN] >>> switch to DAY (close IR + IR-cut)")       (buffered stdout, see 4.4)
360.1950  log: EVENT - IrLedOp, Set to DAY mode
360.1953  write(stepper0, "6 0")   12.3 ms
360.2079  fopen PQBin_day_mis4001_60HZ.bin
360.2088  SYS 0x8004590e -> 1
360.2110  log: Import ISP total len: 119852
360.2939  [DN] DAY luma 12 RG 0.72 BG 0.49 diff 0.22   (IR-cut moving: half-way ratios)
360.3948  [DN] DAY luma  7 RG 0.57 BG 0.48 diff 0.10   (day ratios from here on)
360.39-360.89  luma 7-8 for 6 ticks (dark = 1, no night count: not grey)
360.99  14,  361.09  28,  361.19  54,  361.29  94,  361.39  100 (AE overshoot),  361.49  96 ... 362.29  56, then 55-56
```

The printed counters are the values before the tick's own update. The printf at 0x19e78 comes before the decision
code at 0x19e7c… **[D]**. This is why the first tick after the re-arm prints `day_cnt=0`, and the switch happens on
the tick that prints 39 (run2's auto night likewise printed `night_cnt` 0…29) **[V]**.

### 4.3 AE and AWB around the switches **[V]** (`isp_proc_timeline.csv`, frames, BE buffers)

The ISP library's status text (`isp_user_proc`, refreshed every 1.5 s) at the 24 sampled moments:

| Sample (t) | after | AE luma (ori_avg/256) | AE target | int_time µs | again | ISP dgain | AWB CT K | sat / sat_type / ccm_en | WB R / B (÷256) | CSC saturation |
|---|---|---|---|---|---|---|---|---|---|---|
| umap A1 (≈75.6), isp A1 (76.8–78.2) | DAY +40 s | 55.4–55.5 | 14336 (56) | 49888 | 2624 (2.56×) | 256 (1.0) | 4277 | 255 / 0 / 1 | 467 / 533 (1.82 / 2.08) | 36 |
| umap A2, isp A2 (184–187) | DAY +150 s | 56.4–56.6 | 14336 | 49888 | 2624 | 256 | 4277 | 255 / 0 / 1 | 467 / 533 | 36 |
| umap B1 (≈249.7) | NIGHT +16.5 s | **4.1** | 5120 (20) | **1977** | 1024 | 258 | 2838 | **0 / 1 / 0** | 326 / 663 (1.27 / 2.59) | **0** |
| isp B1 s0/s1 (251.0/251.7) | NIGHT +17.9 s | **3.7** | 5120 | 4288 (text); BE per frame 3533 → 3333, then 2822 → 2711 | 1024 | 256 | 2953 | 0 / 1 / 0 | 340 / 653 | 0 |
| isp B1 s2 (252.4) | NIGHT +19.3 s | 4.7 | 5120 | 2666 | 1024 | 256 | 2828 | 0 / 1 / 0 | 321 / 662 | 0 |
| umap B2, isp B2 (≈350.7–353.5) | NIGHT +117–120 s | **18.4–18.6** | 5120 | **16644** | 1024 | 260 | 3204 | 0 / 1 / 0 | 304 / 573 (1.19 / 2.24) | 0 |
| umap C1, isp C1 (≈386.3–389.3) | DAY +26–29 s | 55.6–55.9 | 14336 | 49888 | 2496 (2.44×) | 257 | 4248–4314 | 255 / 0 / 1 | 463–469 / 526–536 | 36 |
| umap C2, isp C2 (≈500.7–503.7) | DAY +141 s | 56.5–56.6 | 14336 | 49888 | 2496 | 257 | 4244 | 255 / 0 / 1 | 463 / 537 | 36 |

Frames (VB pool 2, 5 buffers, mean of the planes only):
- A (t 80.0): Y 128.4, U 128.1, V 128.9.
- **B (t 254.3, night +21 s): Y 32.3–33.5, U = V = 128.0 exactly (monochrome)**.
- C (t 391.2): Y 128.4, U 125.3, V 130.4.

0.6–0.7 % of pixels are ≥ 250 in all three (the lamp).

What this adds to ISP_NIGHT_SPEC 4.2/8.3:

- **Night = AWB saturation manual 0 and CCM off: confirmed live** **[V]**. sat_type 1, sat 0, ccm_en 0, CSC
  saturation 36 → 0, and the output is exactly grey (U = V = 128.0). Back in day: sat_type 0, sat 255, ccm_en 1,
  CSC 36. The AWB keeps running in night: CT and gains move between B1 and B2.
- **The CCM the status text prints in night is not the BE CCM.** In night the text shows the manual CCM
  [385 −108 −21; −126 333 49; −39 −402 697] (= PQBin awb+0x2DC). The BE window at +0x1480 holds
  [576 −90 −230; −151 393 14; 7 −453 702] (text order) in all 30 night slots, unchanged from +18 s to +120 s and
  close to the day CCM **[V]**. With ccm_en 0 the module is presumably bypassed and the coefficients are stale
  **[I]**.
- **The orchestrator's BE claims hold in the night samples too.** All 90 slots (5 slots × 18 samples) were
  compared with the status text of the same sample **[V]**:
  - +0x374 = (4096, R, 4096, B), equal to the DGN text in steady samples (B2: 4864 / 9168);
  - +0x38C = 4 × ISP dgain (B2: 4160);
  - +0x20CC = int_time;
  - +0x20F4 = again.

  Where values are still moving (B1, C1 s0/s1) the text lags the BE by up to its 1.5 s refresh, so some slots
  differ there. One more mismatch in the transient samples: in B1 the BE carries int_time 3533 → 2711 µs frame by
  frame while the text holds one value.
- **The CCM order is confirmed in 66 slots.** The BE CCM equals the text CCM, with elements 2/3 swapped and the
  ×2 12-bit encoding, in every slot where both describe the same moment: all 30 A slots, all 30 C2 slots, C1 s2
  and 2 slots of C1 s1 **[V]**. It cannot be checked in B, because there the text is not the BE value.
- **Night AE in the lit room was slow and hunting.** *(Corrected 2026-11-29, review: it was neither far from its target
  nor hunting. "Luma" here is `ori_avg`; the measure the AE regulates, the highlight-weighted histogram mean of
  RUN3_ISP 7.2, was 25.5 → 22.2 → 20.3 in B1 against the target 20: the lamp in view. The exposure came down to that
  target and held.)*
  - +16.5…+19.3 s after the forced night: luma about 4 against target 20, exposure 2.0–4.3 ms, falling per frame;
    the status text's "error" changes sign (−1168, +1037, −392).
  - The frame at +21 s: mean Y about 33.
  - Settled by +117 s: 16,644 µs (749 lines, about 2 × 8.33 ms anti-flicker), gain 1.0, luma 18.6.

  **[V]** values; the cause (highlight priority with the lamp in view, night histogram terms, or flicker below one
  mains period) is **[I]**.
- **After night → day the AE needs about 1.2 s.** Luma 18 → 7 (IR off, filter in), a 0.6 s plateau at 7–8, up to
  100 at +1.2 s (overshoot), settled 55–56 at +2.1 s **[V]**.
- **IR-cut timing from the raw ratios.** The first tick after the motor write (+98.6 ms) shows half-way ratios
  (RG 0.72); the next (+199.5 ms) shows day ratios (RG 0.57). The run2 night switch is the mirror image (RG
  0.64 → 0.71 → 1.00 at +99/+199/+299 ms). As seen by the statistics, which describe a frame or two earlier, the
  optical change completes within 100–200 ms (to day) and 200–300 ms (to night) of the motor write **[V]**.
- **The first tick after a day import shows luma 53.** The import overwrites the AE's live exposure info with the
  PQBin snapshot: day 60 Hz file AE+0x1394 = 53, night file = 20 **[V]**. The tick 1.6 ms after the start-up import
  printed 53 (run1/run2: also 53), one tick later 55. Only a tick within one frame of an import sees this, and the
  counters were reset by the switch anyway **[D]**.
- **The AE target is interpolated linearly in ISO.** The day target prints 14336 (56.0) at ISO 256 and at ISO 245.
  The PQBin table has 58 at ISO 200 and 50 at ISO 400. Linear-in-ISO interpolation with rounding gives 56 at both
  ISOs; log2-in-ISO gives 55 at 256. ISP_NIGHT_SPEC 7.3 step 2 assumes log2 **[I]**: two samples only, possibly
  hidden histogram terms.

### 4.4 The buffered stdout lines

The app's `puts()` output is block-buffered (stdout is the pipe to svlogd). At exit it reaches the log as one block
time-stamped 08:22:34.8205–.8206:

```
import bin data success!                       <- import 1  (start-up day, t 35.935)
import bin data success!                       <- import 2  (forced night, t 233.230)
[DN] >>> switch to DAY (close IR + IR-cut)     <- the auto switch
import bin data success!                       <- import 3  (auto day, t 360.211)
```

Placement of the `[DN] >>> switch to DAY` line: **t = 360.1949…360.1953 (08:20:08.8585…08:20:08.8589)**, between
the 40th NIGHT tick's printf and the motor write. Evidence:
- **[V]** stdout order: after import 2, before import 3.
- **[D]** code order at 0x19ed0–0x19f10:
  - state := 0 and both counters := 0;
  - `if [DN+0x2c]` (the `ir_dbg` flag) `puts("[DN] >>> switch to DAY…")` at 0x19f5c;
  - then the switch callback `[DN+0x24](0)`: IrLedOp, motor, import.
- **[V]** the tick printf at 360.1949 and IrLedOp at 360.1950.

The puts at 0x2dff8 ("import bin data success!") runs after each successful import, so there are 3 lines for 3
imports. The boot instance printed 1. Only the automatic decision prints a `>>>` line: neither the start-up DAY
(init callback) nor the forced night has one. That is consistent with one line per auto switch in run1/run2
**[V]**.

---

## 5. The vendor day/night algorithm in real light

### 5.1 The ticks per phase **[V]** (`dn_ticks_run3.csv`)

3,466 ticks in all, 10.0/s. Spacing: median 0.0999 s, range 0.058–0.116 s. The only gap is the forced phase B
(233.094–356.295).

| Phase (state) | Ticks | t (s) | avg_luma min / med / max | RG | BG | diff | R / G / B mean (median) | very_dark / dark / bright ticks | ticks meeting the rule's condition | max night_cnt / day_cnt |
|---|---|---|---|---|---|---|---|---|---|---|
| A (auto, DAY) | 1,973 | 35.94–233.09 | 40 / 55 / 66 | 0.56–0.61 (0.58) | 0.46–0.50 (0.49) | 0.06–0.15 (0.09) | 643 / 1111 / 545 | 0 / 0 / 1,696 | 0 (night) | 0 / 0 |
| B (forced NIGHT) | 0 | 233.11–356.20 | (no ticks; BE statistics give RG 0.911–0.938, BG 0.710–0.754, diff 0.158–0.228 in 6 samples) | | | | | | | |
| C (auto, NIGHT) | 40 | 356.29–360.19 | 18 / 18 / 18 | 0.91–0.92 | 0.75–0.76 | 0.16 | 62407 / 68176 / 51510 | 0 / 40 / 0 | 40 (day: BG < 0.8 **and** BG < 0.9 & diff > 0.1) | 0 / 39 |
| C (auto, DAY) | 1,453 | 360.29–505.50 | 7 / 55 / 100 | 0.56–0.72 (0.57) | 0.47–0.50 (0.48) | 0.07–0.22 (0.08) | 633 / 1111 / 539 | 0 / 8 / 1,444 | 0 (night) | 0 / 0 |

Luma histogram:
- A: 55 (865 ticks), 56 (785), 48 (154), 49 (61), 47 (25), 46 (21); 40–45 and 50–66 rare.
- C day: 55 (738), 56 (691); the switch transient 7, 8, 12, 14, 28, 54, 59–100 once or a few times each.

### 5.2 The rule checked against the data

The simulation applies ISP_NIGHT_SPEC 9.1 with the constants of `dn_decision.json`. It starts each auto segment from
the logged state and checks every later tick. Over 3,466 ticks:
- 0 counter mismatches;
- 0 flag mismatches;
- 0 ratio mismatches (RG/BG/diff recomputed from the printed means agree with the printed 2-decimal values);
- one predicted switch, DAY at 360.1949: the motor write follows 0.4 ms later **[V]**.

| Rule element (9.1) | Status in run3 |
|---|---|
| bright = luma ≥ 50 | **[V]** exact boundary: 49 → 0 (61 ticks), 50 → 1 (19 ticks); also `cmp #49; movgt` **[D]** |
| dark = luma ≤ 20 | **[V]** 18 → dark, 28 → not dark; boundary 20/21 not in the data; `cmp #20; movle` **[D]** |
| very_dark = luma ≤ 3 | not exercised (min luma 7); `cmp #3` **[D]** |
| NIGHT → DAY: bright or BG < 0.8 or (BG < 0.9 and diff > 0.1) | **[V]** fires on all 40 C-NIGHT ticks (two terms at once); boundaries not exercised; code 0x19e84–0x19ebc **[D]** |
| DAY → NIGHT: dark and (very_dark or (BG > 0.65 and diff < 0.14) or (RG > 1.3 and BG > 0.48 and diff > 0.55)) | **[V]** never true in 3,426 DAY ticks, including 8 dark ones (BG ≤ 0.49) |
| 40 consecutive ticks → DAY | **[V]** switch on the 40th: 3.900 s from the first tick, 3.996 s from the auto command |
| 30 consecutive ticks → NIGHT | not exercised in run3 (run1/run2 **[V]**) |
| reset of the other counter, counters := 0 at the switch | **[V]** (night_cnt 0 throughout; both 0 after the switch) |
| printed counters = before the update | **[V]** (0 on the first tick, 39 on the switching tick) / **[D]** 0x19e5c–0x19e78 |
| forced mode: no statistics read, no decision | **[V]** 123 s without a tick or a main-thread statistics read |

### 5.3 The inputs, proven on the BE statistics dumps **[V]** (`dn_stat_crosscheck.csv`)

For all 36 captured BE-statistics halves (6 files × 3 samples × 2 halves), mean = group-A sum ÷ the first non-zero
of count C (+0x16B4), B (+0x169C), A (+0x1680). The sums are R +0x1650, G +0x1658, B +0x1660. This reproduces the
nearest `[DN]` tick (0.5–20 ms away) to two decimals in phases A and C. Examples:

| Sample | cnt A / B / C | R / G / B mean | tick |
|---|---|---|---|
| A1 s0 h1 (76.803) | 1,865,231 / 1,865,231 / 1,962,282 | 635.93 / 1101.59 / 541.87 | 76.794: 635.93 / 1101.59 / 541.87 |
| C1 s0 h0 (387.891) | 1,942,714 / 1,942,714 / 1,977,828 | 640.70 / 1105.38 / 526.61 | 387.894: 640.70 / 1105.38 / 526.61 |
| B2 s0 h1 (352.060, forced night) | **0 / 0 / 9,141** | 62140.77 / 68110.08 / 51231.50 (RG 0.912, BG 0.752) | (no tick; C-NIGHT ticks 4 s later: 62,000–63,000 / 68,000 / 51,500, RG 0.92, BG 0.76) |

- **The divisor is count C.** In night it is 9,100–29,000, against about 1.97 M in day. Counts A and B drop to 0–1
  (B2) or about 4,000–10,000 (B1). That is why the night "means" are about 100× the day ones. The ratios are
  unaffected **[V]**. What count C counts (an AWB white-point qualification **[I]**) is not known.
- **avg_luma = AE ori_avg ÷ 256, rounded down:**

  | ori_avg | ÷ 256 | tick |
  |---|---|---|
  | 14175 | 55.4 | 55 |
  | 14475 | 56.5 | 56 |
  | 14222 | 55.6 | 55 |
  | 14470 | 56.5 | 56 |

  **[V]** values; floor **[I]**. Night ori_avg 4749 → 18.6 against the C-NIGHT ticks' 18 **[V]**.
- **Stat +0x0000 is not a frame counter.** It is 0 in all 36 halves; ISP_NIGHT_SPEC 3.5 calls it "u64 frame
  counter" **[V]**.

### 5.4 Would the vendor rule leave NIGHT by itself in this lit room with IR on?

**Yes, in auto, after 4.0 s, and phase C shows it** **[V]**. With IR and the room light:
- RG 0.91–0.94, BG 0.71–0.76, diff 0.16–0.23 (6 forced-night BE samples plus 40 ticks);
- luma 18 (target 20, never "bright").

BG < 0.8 holds, and so does BG < 0.9 with diff > 0.1. Every valid tick is a day condition, so the camera leaves
NIGHT on the 40th tick. Both terms have margin: BG would have to rise above 0.8 and diff fall below 0.1 to stop it.

Two qualifications:

1. **In forced night it never leaves.** The tick reads no statistics (123 s in phase B, while the statistics would
   have qualified on every frame) **[V]**.
2. **It leaves only because the tracer re-armed the algorithm.** The algorithm keeps its own state word
   (0x7b74dc = struct 0x7b74a8 + 0x34) and a forced switch does not touch it. The writers found are the DN init
   (0x19ae0, `str r8, [r4]`) and the decision function itself (0x19da4 := 1, 0x19ed8 := 0), which runs only in
   auto. None of the 7 code sites that reference the struct stores at +0x34 **[D]** (a targeted search, not an
   exhaustive one). The tracer's auto command sets that word to the current state byte (night). Had it not, the word would still have said DAY
   from phase A **[V]** (IRCTL `algo-state 0` at the forced set). In DAY state the rule looks only for night
   conditions:
   - luma 18 is dark;
   - but the scene is not grey (diff 0.16 ≥ 0.14), not very dark and not red.

   So the camera would have stayed in IR night in a lit room, with the algorithm believing it was day **[D]**. Our
   state machine must re-arm from the applied state when it leaves a forced mode (9.4 item 3), and run3 shows that
   doing so gives the right result in 4 s.

### 5.5 What this means for our vf day/night (ISP_NIGHT_SPEC 9.4)

1. **Keep the vendor rule and its constants** (9.4 item 1). In this lit room it behaves as wanted:
   - DAY stays DAY (no night condition in 3,426 ticks, including the dark transient after a switch);
   - IR night with the light on returns to DAY in 4.0 s;
   - nothing oscillated over 145 s after the switch.

   The asymmetry is what prevents loops. Into night needs a grey or very dark scene. Out of night needs visible
   colour (BG < 0.8). A warm lamp, which pulls BG down under IR, also keeps the day scene non-grey. **[V]** for this
   room, **[D]** in general.
2. **The colour test depends on the light source.**

   | Scene | raw RG | raw BG |
   |---|---|---|
   | warm room light, day | 0.56–0.61 | 0.46–0.50 |
   | dark room, sensor noise (run1/run2) | 0.55–0.64 | 0.67–0.72 |
   | IR + room light | 0.91–0.94 | 0.71–0.76 |
   | IR only (run1/run2) | 1.09 | 1.03 |

   So under warm light the grey path never fires. In a dimly lamp-lit room the vendor stays in colour day, at
   maximum gain, until luma ≤ 3. For an elder-care monitor at night with a dim lamp that is a dark, noisy colour
   picture instead of IR **[D]**.

   Do not "fix" it by dropping the colour test: under IR the same lamp gives BG < 0.8, back to day after 4 s, a
   loop **[D]**. If the owner wants IR in lamp light, offer it as a forced night or a schedule (`isp.daynight=night`),
   not as a change of the automatic rule **[I]**.
3. **Re-arm from the applied state** when leaving a forced mode (9.4 item 3), and **reset both counters at every
   switch**. Both are confirmed necessary (5.4) **[V]/[D]**.
4. **Validity = count C, then B, then A**, exactly in that order. At night A and B were 0–1 while C was about 9,000.
   A divisor taken from A, or a validity test on A, would skip or garble night ticks **[V]**. Take R/G/B from the
   group-A sums. With no non-zero count, make no decision and leave the counters unchanged (9.1).
5. **Use the same luma scale:** the AE exposure info avg_luma, 8-bit linear, `ori_avg >> 8`. (The AE targets, day 56 at
   ISO about 250 here, night 20, are on the AE's weighted measure, RUN3_ISP 7.2 correction 2026-11-29; in the
   steady samples it lies 1.5–1.8 % (A, C) and 8 % (B2) above `ori_avg`.) The "bright" test (≥ 50) only fires in day-exposed scenes. An AE that targets 118/255
   output luma, like the third-party code, would break the thresholds **[V]/[D]**.
6. **A settle time after a switch is cheap insurance.**
   - After night → day the vendor AE left 6–8 dark ticks (0.6–0.8 s at luma 7–14). Here they were harmless only
     because the light was warm (not grey).
   - Under neutral or cool light, an AE that needs more than 3 s to recover after the IR goes off would count 30
     dark-and-grey ticks and bounce back to night.
   - So either recover in under 3 s, as the vendor did (1.2 s), or ignore the first 2 s of ticks after a switch
     **[D]**.
7. **The dwell `isp.dn_dwell_s` (default 60)** is not needed for this room. It only delays legitimate automatic
   switches; e.g. the light going on would wait up to 60 s after a previous automatic switch. Keep it, as 9.4 says,
   only between automatic switches, and do not apply it to a user mode change. The re-arm switch in run3 came 4.0 s
   after the mode change **[I]**.
8. **The night AE needs a better answer to a bright lamp in view than the vendor's** (its highlight priority exposes for
   the lamp, RUN3_ISP 7.2 correction). The vendor sat at luma about
   4 with 2–4 ms exposure for at least 19 s after a forced night in this room, and settled only by +117 s at
   16.6 ms. That is outside the day/night rule, but it is what the viewer sees: frame Y about 33 at +21 s
   **[V]**.
9. **Status for the UI** (9.4 item 5, `vf_isp_status`): add avg_luma, RG×100, BG×100, diff×100, the count used
   (C/B/A) and its value, night_cnt, day_cnt and the rule term that fired ("BG<0.8", "grey", "very_dark", …), as in
   `dn_ticks_run3.csv`. In forced modes keep computing these inputs, unlike the vendor. run3's forced night would
   then have shown "day condition on every frame" **[I]**.

---

## 6. Corrections to earlier material

| Source | Claim | run3 evidence |
|---|---|---|
| ISP_NIGHT_SPEC 3.2; BRINGUP_SPEC 5.6 | `ISP_OPEN_PIPE` "+0xac 0xfc00 (63x = route max gain)" / "+173 0xfc ?" | +173…+175 are never-written padding: 0xfc in run1/run2, 0xd8 in run3. A replayer can send 0 **[V]/[D]** |
| task brief | "C AUTO again from 08:20:08 (the app set DAY immediately when switched to auto)" | auto at 08:20:04.863 (t 356.1995); DAY at 08:20:08.859 after 40 ticks (+3.996 s); forced night ended at 08:20:04.86, IR stayed on until 08:20:08.86 **[V]** |
| ISP_NIGHT_SPEC 4.1 | "After 13 ms: ISP_IrSwitchToIr" | the 12.3–13.7 ms is the blocking motor `write()` itself; the PQBin fopen follows 0.2–0.3 ms after it returns **[V]** |
| ISP_NIGHT_SPEC 4.1 | import "3–5 ms" | holds for the warm imports (1.5–4.7 ms, fopen → "Import ISP total len"); the first night import in run3 took 22.3 ms (cold file **[I]**) **[V]** |
| ISP_NIGHT_SPEC 3.5 | stat +0x0000 "u64 frame counter" | 0 in all 36 halves **[V]** |
| ISP_NIGHT_SPEC 4.2 / 8.3 | "CCM flag 0 (CCM most likely off)"; the night CCM is the manual one | status text: ccm_en 0 and the manual CCM; BE +0x1480 keeps a day-like CCM throughout night. The printed night CCM is not in the BE **[V]** |
| `vf_isp_api.h` comment | motor "a 10 ms write" | 12.3–13.7 ms in all 10 switches **[V]** |
| BRINGUP_SPEC §2 / `gen.py` | thread roles by order of first appearance; the `ptz_calibration` thread | absent on a warm boot (`/tmp/booted`); run3 adds an RTSP back-channel thread. Roles must be matched by behaviour **[V]** |
| BRINGUP_SPEC 5.11 | start-up prompt plays `ready4pairing.pcm` | v0.8: file missing (ENOENT), amp on 2.5 s, no ACOMM user ring **[V]** |
| ISP_NIGHT_SPEC 7.3 step 2 | AE target interpolated in log2(ISO) | day target 56.0 at ISO 256 and 245 fits linear-in-ISO with rounding, not log2 **[I]** (2 samples) |

Confirmed rather than corrected:
- ISP_NIGHT_SPEC 9.1, every exercised term (5.2);
- the tick inputs, as group-A sums ÷ count C (5.3);
- night = saturation manual 0, ccm_en 0, monochrome output (4.3);
- the switch call sequence (4.1);
- "the app skips its end-stop calibration when /tmp/booted exists" (3.2 #1);
- the orchestrator's BE fields +0x374 / +0x38C / +0x20CC / +0x20F4, and the CCM order in day (4.3).

---

## 7. Still unknown

1. The kernel-returned `GET_RC_PARAM` words +252 / +268: their meaning, and why they changed by 0x10000 between
   run1/run2 and run3 on both channels.
2. Whether the vendor's own route into auto mode (not the tracer's) re-arms the algorithm state word. Not
   exercised. A targeted search found no other writer of 0x7b74dc than the DN init and the decision function **[D]**;
   an exhaustive check (every store that can reach the struct) was not made.
3. The day→night side in light: the grey and red tests, very_dark, the 30-tick count, and the dark boundary at
   20/21. A dimming-lights recording (lamp only, then off) would cover them.
4. Night AE between +0.1 s and +16 s after the forced night: forced mode prints no ticks and no snapshot was
   taken in that interval. (Why the AE then held luma about 4 with 2–4 ms exposure is answered: RUN3_ISP 7.2
   correction, its weighted measure was on target.) An auto-mode
   recording in which the room light goes off and on again, with the lamp in view, would show the night AE through
   the ticks.
5. What count C counts, and when A and B become 0.
6. The name and struct of VGS request 0x06 (336 B), used for the detection box on the SD stream.
7. Why the BE CCM stays at its day-like value in night (bypass with stale coefficients **[I]**).
8. The AE route in the status text does not match the PQBin. All 24 samples show 4 nodes: (30 µs, 1×),
   (49,911 µs, 1×), (49,911 µs, again 16128), (49,911 µs, again 16128, ISP dgain 5116). That multiplies to about
   78.7×, while the PQBin route ends at sys_gain 64512 (63×) **[V]**. Which limit the library applies is open
   (for the ISP analysis).
