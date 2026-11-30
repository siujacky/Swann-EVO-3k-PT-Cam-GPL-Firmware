# ISP, day/night, AE and AWB of the stock camera app (MIS4001): what the vendor does and how we replicate it

Analysis of the two xmtrace recordings of the stock `swann_2505ac` (sha256 `56319964…dceb`) plus the
stock PQBin tuning files, the app binary and `xm_isp.ko`. Written 2026-11-29 for the vendor-free
firmware (vf-capture / libvfisp, `sdimage/vf/include/vf_isp_api.h`). The camera was not touched for
this work.

Evidence tags used below:

| Tag | Meaning |
|---|---|
| **[V]** | verified: seen in the recordings or the files, or an instruction/constant checked byte for byte by `isp/isp_analyze.py` |
| **[D]** | derived from reading the disassembly (app or `xm_isp.ko`); not yet seen in live data |
| **[I]** | inferred: consistent with the evidence, not checked |
| **[U]** | unknown: needs the next recording (section 10.2) |

Data files are in `isp/` (section 1). Addresses are ARM virtual addresses in `swann_2505ac` (file
offset = address − 0x10000) or offsets in `xm_isp.ko` `.text`.

---

## 0. Corrections to the brief (read first)

1. **The 58 snapshots contain no data.** run1 has 7 `SNAP` records and run2 51; every one reports 0
   mappings, 0 pages read, 0 bytes stored **[V]**. The app never calls `mmap()` on `/dev/mem` or
   `/dev/mmz_userdev`. Its only `mmap()` calls are 5 on `/dev/venc` (stream ring, > 512 KiB, not
   eligible). Every ISP buffer is mapped by the driver inside an `XM_IOC_MMB_USER_REMAP(_CACHED)`
   ioctl (21 + 5,500 calls), which the tracer does not treat as a mapping. That is the documented
   limitation in `xmtrace/README.md` ("mappings a driver creates inside an ioctl"). So **no BE/FE
   register buffer, statistics buffer or proc buffer content was recorded**, in day or in night. No
   offset-level "what changes between snapshots" can be read from these runs. Section 3 maps the
   buffers from the ioctl records instead. Section 10.2 gives the fix: snapshots keyed on the remap
   ioctls, plus `cat /proc/umap/isp`.
2. **The "day" phases were night.** In auto mode the app switched to NIGHT 3.0 s after its own
   start-up DAY state in **both** runs. The room was dark (04:0x local time, `avg_luma` 3–4).
   - run1 has no steady day at all: DAY 50.92–53.89 s, then NIGHT to the end (147 s).
   - run2's "day 90–207 s" was auto-NIGHT. The forced NIGHT at 208 s re-applied night (the state
     byte was already 1).
   - Real day in run2 = 524.5–665.5 s only: forced DAY until the auto set at 662.5 s, which went back
     to NIGHT 3 s later. While forced, the app prints no `[DN]` line and reads no statistics.

   Section 2 has the full timeline. This changes how the decoder's default `--snap` windows
   (day 90–207, night 227–523) must be read. Both windows are night.
3. **After init the app writes no sensor register over `/dev/i2c-0`.** All 196 writes fall in
   45.12–45.51 s **[V]**. Rate control cannot hide later writes: the tracer keeps the first 200
   writes of every slave+register key in full, and the exposure and gain registers have exactly one
   recorded write each. AE reaches the sensor another way: the app's MIS4001 driver puts 6 register records into
   the BE algorithm buffer at +0x189c, and `xm_isp.ko` writes them over I2C itself
   (`__i2c_transfer`) at frame start, from a delay-matched queue **[D]** (section 6).
4. **The PQBin `isp` section is not a register image.** It is a 111,304-byte dump of the ISP
   library's attribute space ("vreg"), and a live AE/AWB state at export time is included. The BE
   register buffer the hardware gets is 9,216 bytes, and the closed library *computes* it every frame
   from that vreg, the current ISO/CT and the statistics. Copying the PQBin into the BE buffer
   programs garbage. The third-party `xm_pqbin_apply_isp_vreg()` does exactly that: delete it
   (section 11).

---

## 1. Sources, tools, data files

Inputs (read-only): `sdimage/xmtrace/captures/run{1,2}/` (`xmtrace.bin` via `xmtrace_decode.py --json`
→ `decoded.json`, `main-current` with the `[DN]` lines, `session.txt`, `sysinfo.txt`, `console.log`),
`extract/data/PQBin_{day,night}_mis4001{,_60HZ}.bin`, `extract/app/swann_2505ac`,
`extract/data/modules/xm_isp.ko`. Disassembly: `arm-linux-gnueabihf-objdump` (WSL) and
`sdimage/xmtrace/tools/arm_xref.py`. Struct layouts were cross-checked against the sibling GK7206V100
xmedia SDK headers (`rtsp replacement/openhisilicon/kernel/include/gk7206v100/xmedia_{isp,ae,awb}.h`,
"All rights reserved": used for reading only, nothing copied). Where a layout matched those headers
it is said so; matching is checked on the values, struct by struct.

Regenerate every data file (standard library only, about 10 s; it also checks 13 instruction words
and 13 constants of the app and 10 register literals of the kernel module, and stops on any
mismatch):

```
python -I C:\cctv-1\sdimage\vf\spec\isp\isp_analyze.py --root C:\cctv-1
```

| File (`isp/`) | Content |
|---|---|
| `timeline.csv` | both runs: IRCTL sets, switch windows, motor `6 x` writes, IR GPIOs, PQBin opens, `_IOR('Y',0x0e,4)`, ISP lines of the app log, `[DN]` state changes (trace seconds) |
| `dn_run1.csv`, `dn_run2.csv` | every `[DN]` line with trace time: state, avg_luma, flags, RG, BG, diff, counters, means |
| `isp_buffers.csv` | ISP MMZ buffers (phys, slot size, slots, MMB name, app mappings, flush counts, role) |
| `isp_ioctls.csv` | every `/dev/isp` and `/dev/mmz_userdev` request: counts, threads, first/last time, example bytes |
| `mis4001_i2c_recorded.csv` | the I2C traffic of both runs (probe reads, 196 init writes) |
| `mis4001_again_table.csv` | the 128-entry analog gain table (code → gain) with the 0x401d/0x4003 values |
| `be_buffer_layout.csv` | BE buffer: the 7 DMA windows and the non-DMA areas the kernel uses |
| `stat_buffer_layout.csv` | BE statistics buffer layout (6,088 bytes) |
| `pqbin_sections.csv` | PQBin container: sections, versions, sizes, offsets, md5 |
| `pqbin_diff.csv` | every differing u32: day60↔night60, day50↔night50, day50↔day60, night50↔night60 |
| `ae_vreg_fields.csv` | the AE section decoded field by field for all four files |
| `awb_vreg.json` | AWB section: light calibration, CCM tables, saturation, day↔night differences |
| `isp_vreg_small_diffs.json` | the small ISP-section differences, day vs night |
| `gamma_day_night.csv` | the 1025-node day and night gamma curves |
| `dn_decision.json` | day/night decision constants read from the binary, the instruction checks and the rules |
| `kernel_checks.json` | `xm_isp.ko` sha256 and the register literals found in it |

---

## 2. What actually happened in the two recordings

Trace time 0 = app start under the tracer. Wall clock = HDR realtime (run1 10:08:26.830 UTC, run2
10:11:53.775 UTC); app log svlogd stamps were converted with it **[V]**.

| Time (s) | run1 | run2 |
|---|---|---|
| 1.0–14.0 | PT end-stop calibration (motor) | same |
| 14.10–15.01 | app's own IR-cut pulse by GPIO: pin 23 = 1 (14.10), pin 24 = 0 (14.40), pin 23 = 0 (14.70), pin 24 = 0 (15.00), IR LED pin 20 = 0 (15.006) | same |
| 45.02–45.51 | sensor probe (GC3003 at 0x3f: no answer; MIS4001 at 0x30: id 0x13/0x11), 196 init writes, SYS/VB/VI/ISP/VPSS/VENC up | same |
| 50.918 | `Set to DAY mode`: `6 0`, PQBin_day_mis4001_60HZ imported (50.93) | same |
| 53.893 | auto decision → `Set to NIGHT mode`: `6 1`, PQBin_night imported (53.91) | same |
| 53.9–end | NIGHT (auto): no valid stats 54.4–64.1, then `[DN]` lines at 1.7/s (54–90 s), 6.6/s (90–120 s), 8.6/s (120–147 s) | NIGHT (auto): 38 `[DN]` lines 54.0–111.2 (median 0.9 s apart), then none |
| 208.177 | – | IRCTL force night (state byte was already 1): `6 1` 208.193, PQBin_night 208.206 |
| 524.404 | – | IRCTL force day: `6 0` 524.492, PQBin_day 524.506 → the only real DAY |
| 662.502 | – | IRCTL auto (algorithm state word set to 0 = day): `[DN]` resumes in DAY, night_cnt 0…29 |
| 665.493 | – | auto → `Set to NIGHT mode`: `6 1`, PQBin_night 665.506 |
| 147 / 804 | app stopped (run1 at 147 s, run2 at 804 s); the buffered `puts()` lines `[DN] >>> switch to NIGHT (open IR + IR-cut)` (one per auto switch) appear only now | one line in run1, two in run2 |

Mains frequency: the app chose the 60 Hz files ("Load 60 HZ IQ") **[V]**. It reads config key 10
and compares it with 50 (`0x1e89c`) **[D]**.

---

## 3. ISP memory and the per-frame protocol

### 3.1 The ISP MMZ buffers

All of them come from ioctl results (`GET_*_INFO`, `USER_REMAP*`). MMB names come from the kernel's
leak report when the app exits (`sysinfo.txt`, `console.log`) **[V]**.

| MMB name | Phys | Layout | App mapping | Written by | Read by |
|---|---|---|---|---|---|
| `isp_be_buff` (48 KiB) | 0x3DEBE000 | 5 slots × 0x2400 (9,216 B): 0x3DEBE000, …C0400, …C2800, …C4C00, …C7000 | `REMAP_CACHED` 0xB400 once at 45.12 | app, one slot per frame, then `FLUSH_DCACHE_DIRTY` of that slot | kernel: 7 DMA windows → BE registers; sync block → sensor I2C |
| `isp_fe_buff` (4 KiB) | 0x3DECA000 | 1 × 0x100 | `REMAP_CACHED` once | app every frame (+ flush) | kernel; no FE register DMA was found (`hal_isp_alg_get_fe_ctrl_args` is a stub) |
| `isp_be_stat` (12 KiB) | 0x3DECD000 | 2 × 0x17C8 (6,088 B): 0x3DECD000, 0x3DECE7C8 | `REMAP_CACHED` 0x2F90 once (ISP thread); the day/night tick remaps one 0x17C8 half per tick | kernel every frame (`hal_isp_stt_format_be_statistics`) | ISP thread (AE/AWB), day/night tick |
| `isp_fe_stat` (4 KiB) | 0x3DECC000 | 1 × 8 B | `REMAP_CACHED` once (ISP thread) and again on every day/night tick | kernel | app |
| `isp_user_proc` (16 KiB) | 0x3DED1000 | text | `REMAP_CACHED` once | app every 1.5 s, between `_IO('M',0x0c)` (lock) and `_IO('M',0x0d)` (unlock) | kernel proc entry `/proc/umap/isp` (`drv_isp_proc_show_buff`, same semaphore) |
| (logmpp) | 0x3C301000 | 4 KiB | `USER_REMAP` (uncached) | app/kernel log | – |

`isp_ioctls.csv` has the counts. The app makes 20 BE writes per second (15,000 `GET/PUT_ALG_BUFF`
in 750 s). Statistics come at 20/s (ISP thread) plus 10/s (day/night tick, auto mode only):
18,000 `GET/PUT_STAT_BUFF`.

### 3.2 Bring-up (ISP part, both runs identical) **[V]**

```
open /dev/isp                       (tid 2140, 45.114 s)
ISP_BIND_FD            0x40044d00   in 1
ISP_OPEN_PIPE          0x40b44d01   180 B: +0x00 2304, +0x04 1728, +0x0c 0x110 (raw pixel format; stats are
                                     formatted only for 0x110), +0x14 0x00010002, +0x18 1, +0x1c 0x3006 (MIS4001
                                     register), +0x4c 2, +0xac 0xfc00 (63x = route max gain), +0xb0 0x60 (sensor
                                     8-bit I2C address); all other words 0
ISP_SET_PIPE_ATTR      0x400c4d0e   {30, 1, 75}
ISP_GET_STAT_BUFF_INFO 0x80204d08   out {0x3DECD000, 0x17c8, 2, 0x3DECC000, 8, 1}
MMB_USER_REMAP_CACHED  fe_stat 8 B, be_stat 0x2f90
_IOR('M',0x0b,16)      0x80104d0b   out {0x3DED1000, 0x4000}      (user proc buffer)
MMB_USER_REMAP_CACHED  proc 0x4000
ISP_GET_ALG_BUFF_INFO  0x80204d04   out {0x3DEBE000, 0x2400, 5, 0x3DECA000, 0x100, 1}
MMB_USER_REMAP_CACHED  fe 0x100, be 0xb400
ISP_GET_ALG_BUFF       0x80204d05   out {idx 0, 0xc007a935, BE phys, 0, 0, 0xc007a935, FE phys, 0}
FLUSH_DCACHE_DIRTY FE 0x100, BE slot 0x2400
ISP_PUT_ALG_BUFF       0x40204d06   same 32 bytes back
_IO('M',0x0c), _IO('M',0x0d)        first proc refresh
```

Word +4 of the `GET_ALG_BUFF` output is the constant 0xc007a935 in all 15,000 calls. It is not a size
(the third party calls it uninitialised kernel stack); use `ALG_BUFF_INFO`'s 0x2400. The first two
`ISP_WAIT_FRAME_START` calls fail with 0x80010006 after 78 ms (sensor not streaming yet).

### 3.3 Per-frame loop (ISP thread, tid 2145, 20 fps) **[V]**

```
ISP_WAIT_FRAME_START   0x00004d07   blocks ~50 ms
ISP_GET_STAT_BUFF      0x80204d09   out {idx, 0x17c8, be_stat phys (alternates 0x3DECD000 / 0x3DECE7C8), 0,
                                         0, 8, 0x3DECC000, 0}
ISP_PUT_STAT_BUFF      0x40204d0a   same bytes back, 0.4 ms later
ISP_GET_ALG_BUFF       0x80204d05   next slot (0,1,2,3,4,0,…)
FLUSH_DCACHE_DIRTY     FE (0x3DECA000, 0x100), BE slot (0x2400)
ISP_PUT_ALG_BUFF       0x40204d06   ~0.3 ms after GET; the whole sequence takes < 1 ms of the 50 ms frame
every 1.5 s: _IO('M',0x0c) … _IO('M',0x0d)   (proc text refresh, ~2.6 ms)
```

Day/night tick (`SAMPLE_IR_AUTO_Thread`, tid 1925, every 100 ms, **auto mode only**):
`GET_STAT_BUFF` → `REMAP_CACHED` fe_stat (8 B) and the current be_stat half (0x17C8) → read → 2 ×
`USER_UNMAP` → `PUT_STAT_BUFF` **[V]**. In forced day or night the tick reads nothing.

### 3.4 BE algorithm buffer (one 0x2400 slot) **[D]** (`be_buffer_layout.csv`)

At frame start, `hal_isp_alg_get_be_ctrl_args` (`xm_isp.ko` 0x800) hands the DMA engine 7 windows.
All 7 register literals are present in the module **[V]**:

| Window | BE offset | Length | ISP register address |
|---|---|---|---|
| 0 | 0x0000 | 0x00E4 | 0x30101110 |
| 1 | 0x00E4 | 0x0490 | 0x30102000 (the AWB statistics registers 0x301020d4… and the zone bank bit 0x301022e8 are in this block) |
| 2 | 0x08C0 | 0x0BF0 | 0x3010334C |
| 3 | 0x14B0 | 0x0014 | 0x30104444 |
| 4 | 0x14C4 | 0x00F8 | 0x30106000 |
| 5 | 0x15BC | 0x00B8 | 0x30107000 |
| 6 | 0x1674 | 0x00E4 | 0x30108000 |

Kernel-defined areas outside the DMA windows (or patched by the kernel):

| BE offset | Content | Evidence |
|---|---|---|
| 0x0574–0x08BF | not DMA-ed | window table |
| 0x0E7C, 0x0E8C, 0x0E90 | the kernel sets bit 0 and bits 8..11 of 0xE7C, and writes width−1 / height−1 into bits 0..13 of 0xE8C / 0xE90 | `get_be_ctrl_args` 0x81c–0x870 |
| 0x038C, 0x0390 | four 16-bit gains, written by the kernel in step with the sensor registers: 0x38C = s[0x814]<<16 \| s[0x818], 0x390 = s[0x820]<<16 \| s[0x81c] (s = sync block). Most likely the DGN block (WB × ISP digital gain, R/Gr/Gb/B; the proc text has a "DGN INFO" section with exactly these 8 fields) **[I]** | `hal_isp_sync_be_config` 0xf10 |
| 0x1858 (64 B) | statistics attribute: +8 u16 zone rows, +10 u16 zone cols, +0x10 46-byte grid info | `hal_isp_stt_get_be_attr_addr`, `set_be_attr` |
| 0x1898 (u32) | sync block valid flag (must be ≠ 0) | `hal_isp_sync_get_sync_args` 0xf60 |
| 0x189C (2,064 B) | `xmedia_sensor_regs_info` (the layout matches the GK7206 header): +0 bus type (0 I2C), +4 i2c dev, +8 u8 cfg_to_valid_delay_max, +12 reg_num (≤ 64), +16 records of 32 B {update, u8 delay_frame_num, cfg_pos, dev_addr, reg_addr, addr_bytes, data, data_bytes}. The kernel carries set update flags from one slot to another, so a change is not lost when a slot is skipped | `get_sync_args`, `drv_isp_sync_config_sensor` 0x5404, `hal_isp_alg_inherit_be_sync_cfg` 0xb3c |
| 0x20AC/0x20B0/0x20B4/0x20B8 | sync block +0x814…+0x820: the gains that go to 0x38C/0x390 | `hal_isp_sync_be_config` |
| 0x2124 (u32) + 0x2128 (u16[257]) | 257-node 12-bit LUT. If 0x2124 ≠ 0 the kernel sets bit 31 of 0x30103328 and writes the 257 values one at a time through 0x30103328 (index \| 0x720000) and 0x3010332c (bits 0..11), then sets bit 16 of 0x30103324. If 0x2124 = 0 it clears bit 31 (LUT off). Most likely the gamma curve, the 1025-node PQBin table taken at every 4th node **[I]** | `hal_isp_alg_update_be_ctrl_args` 0xd2c |

What fills the DMA windows (CCM, CSC, NR, sharpening, demosaic, the WB enables) is the closed
library's converter output. **No offset inside the windows is verified** **[U]**.

### 3.5 BE statistics buffer (6,088 B, written by the kernel) **[D]** (`stat_buffer_layout.csv`)

From `hal_isp_stt_format_be_statistics` (0x300). Hardware sources:

- BE registers 0x30101000 (+0x7100);
- AE zone SRAM 0x30190000 (two banks of 0x300);
- AE histogram SRAM 0x30191000 (0x404).

The literals are present in the module **[V]**; the kernel strings say "ioremap ae zone sram" /
"ae hist sram".

| Offset | Size | Content |
|---|---|---|
| 0x0000 | 8 | u64 frame counter |
| 0x0008 / 0x000A | 2 + 2 | zone rows / cols (from BE+0x1858; hardware maximum 8 × 12) |
| 0x000C | 0x600 | AE zones [rows][12] × 4 u32, row stride 0xC0. Value = 8-bit SRAM byte × 256: c0 = byte0, c1 = byte1, c2 = byte2, c3 = byte1 again. Probably R, G, B, G **[I]**. These are the only per-zone statistics the kernel formats, so AE and AWB presumably both use them **[I]** |
| 0x060C | 16 | four u32 averages of the zones |
| 0x061C | 0x1000 | u32 hist[1024]: the 256 hardware bins at hist[4·i]; hist[1023] = SRAM word 0x400 |
| 0x1620 | 46 | grid info (u16 y[rows+1], u16 x[cols+1], u8 status) |
| 0x1650 | 0x30 | group A: six u64 sums (34 bit, regs 0x301020d4…0x30102100). **+0x1650/+0x1658/+0x1660 are the raw R/G/B sums the day/night algorithm uses** |
| 0x1680 | 4 | group A count (22 bit) |
| 0x1688 | 0x14 | group B: 2 × u64 (42 bit), u32 (30 bit), count at 0x169C |
| 0x16A0 | 0x18 | group C: 2 × u64, u32, count at 0x16B4 |
| 0x16B8 | 8 | 4 × u16 from regs 0x30104450/0x30104454 |
| 0x16C0 | 0x100 | 256 B from regs 0x30103a00/0x30103b00 (bank bit 1 of 0x30103900) |
| 0x17C0 | 4 | 24-bit value from reg 0x30103958/0x3010395c |

Cross-check: the app's AWB statistics struct (16,640 B, filled by `0x501774`) carries this block
verbatim from +0x4098. The three counts the day/night code tests sit at the same relative positions
(+0x30, +0x4c, +0x64) as 0x1680/0x169C/0x16B4 **[D]**. The sums are pre-white-balance (raw):
under IR they come out R/G 1.09, B/G 1.03, as expected for 850 nm. With the day gains (R ×2.3) they
would be near 2 **[I]**.

The AE exposure-info struct the vendor exposes (5,476 B, `xmedia_ae_exp_info`, the layout matches
the GK7206 header) has `avg_luma` (u8) at +0x1030. That is the brightness the day/night code reads
**[V]** (instruction check).

### 3.6 What a snapshot series would have shown (expected, for the next recording) **[I]**

- Per frame, the next BE slot (0→4) is rewritten.
- AE changes reach the 6 records at BE+0x189C (data plus update = 1 only for changed registers) and
  the 4 gains at BE+0x20AC.
- AWB changes reach the DGN gains and the CCM, inside the windows.
- The LUT at BE+0x2128 changes only at a day/night switch.
- The stat buffer halves alternate.

In a dark steady scene (as recorded) AE sits at its limits and nothing but the frame counters would
move.

---

## 4. The day ↔ night switch, step by step

### 4.1 Timing of all five switches **[V]** (`timeline.csv`)

| Switch | Trigger | IrLedOp / `Set to …` | motor write | PQBin fopen | import done | first `[DN]` in new state |
|---|---|---|---|---|---|---|
| run1/run2 start | DN init callback(DAY) | 50.918 | `6 0` 50.919 | day 50.932 | 50.935 | 50.94 DAY |
| run1/run2 auto | night_cnt reached 30 | 53.893 | `6 1` 53.893 | night 53.906 | 53.911 | 53.99 NIGHT |
| run2 forced night | IRCTL 208.177 | 208.193 (next 100 ms tick) | `6 1` 208.193 | night 208.206 | 208.211 | (forced: none) |
| run2 forced day | IRCTL 524.404 | 524.492 | `6 0` 524.492 | day 524.506 | 524.507 | (forced: none) |
| run2 auto | IRCTL auto 662.502, then 30 ticks | 665.493 | `6 1` 665.494 | night 665.506 | 665.507 | 665.59 NIGHT |

Order inside the app (`0x19850` → event 5 IrLedOp → `0x15d48` → `0x18d04`):

1. `write(stepper0, "6 1"|"6 0")`: motor.ko moves the IR-cut and switches the IR LED.
2. After 13 ms: `ISP_IrSwitchToIr` (`0x19a44`) or `ISP_IrSwitchToNormal` (`0x199b0`):
   - `0x1e89c(night)` picks the file (key 10: 50 or 60 Hz);
   - `0x2df30` imports it (`fopen`, then `isp_vreg_import` of isp 111,304 B, awb 1,120 B and
     ae 7,280 B, 119,852 B in total, 3–5 ms);
   - the AWB saturation attribute is set: night `op_type = 1` (manual), `saturation = 0`; day
     `op_type = 0` (auto) **[D]**.

The trace shows nothing else at a switch. There is no new ISP ioctl, no VI/VPSS/VENC change and no
I2C write. The only extra calls are one `_IOR('Y',0x0e,4)` on `/dev/sys` inside every import
(in 0xffffffff, out 1) and OSD region updates. Everything else the switch changes lives in the next
BE slots written after the import.

### 4.2 What the vendor's night state consists of

| Part | Day | Night | Source |
|---|---|---|---|
| IR-cut / IR LED | `6 0` (filter in, LED off) | `6 1` (filter out, LED on) | trace **[V]** |
| Colour | AWB saturation auto (table: 128 at all 16 ISO levels) | **saturation manual = 0 → monochrome** | code **[D]**, PQBin AWB+0x3E0/+0x3E4 **[V]** |
| CCM flag (AWB+0x2D0, next to the CCM block) | 1 | 0 (CCM most likely off) | PQBin **[V]**, meaning **[I]** |
| Gamma | strong curve: node 1 = 77, node 512 = 2880 | near-linear shadows (node 1 = 14), brighter mid-tones (node 512 = 3380) | PQBin **[V]** |
| AE target per ISO | 58 58 50 43 35 28 28 28 20 20 (ISO 100…51200) | 20 at every ISO | PQBin **[V]** |
| AE histogram weighting | hist_ratio_slope 8 8 32 64 128…; max_hist_offset 16 16 16 32 64… | 128 / 64 everywhere | PQBin **[V]** |
| One per-ISO table pair (isp+0x1AD64 and an identical copy at +0x1AE74, 12 × u16) | 96 96 80 72 64 56 48 48 48 48 48 48 | 96 96 90 88 80 72 64 64 64 64 64 64 | PQBin **[V]**; module (NR or sharpening strength) **[U]** |
| Two (w,h) pairs (isp+0x108, +0x11C) | 2304 × 1728 | 2047 × 1295 | PQBin **[V]**; module (window/crop of a block) **[U]** |
| isp+0xC58 (u16 pair) | 12800, 9216 | 12800, 0 | PQBin **[V]**; meaning **[U]** |
| Every other byte of the isp section, whatever module it belongs to (BLC, DPC, demosaic, NR, sharpening, CSC, shading, DRC, dehaze…) | identical in both files | | PQBin **[V]** |

So the night look is IR + monochrome + a darker AE target (20, about Y 65/255 after the night gamma)
+ shadow-flat gamma + one raised per-ISO table. NR and sharpening otherwise follow the shared per-ISO
tables; at night they act harder only because the gain is higher.

### 4.3 Auto after a forced mode

A forced mode never touches the algorithm's own state word (`0x7b74dc`). At 662.5 s the tracer
reset it to the current state (day); the algorithm then counted night conditions and switched after
30 ticks (`timeline.csv`). Our implementation must re-arm its state from the applied mode the same
way.

---

## 5. PQBin

### 5.1 Container **[V]** (all four MIS4001 files, `pqbin_sections.csv`)

| Offset | Content |
|---|---|
| 0x00 | "ISP_BIN\0" + 8 zero bytes |
| 0x10 | u32 0 |
| 0x14 | 4 descriptors × 32 B: u32 module id (0x00584D00 isp, …01 awb, …02 ae), u32 version (0x52100001 isp, 0x00001001 awb/ae), u32 size, char name[16], u32 the vreg's virtual address in the exporting process; a zero id ends the list |
| 0x94 | payloads back to back: isp 111,304 + awb 1,120 + ae 7,280 = 119,704 → 119,852 total |

The app log prints the same sizes ("isp[0].length=111304 …"). The third-party `xm_pqbin.c`
**parser** reads this layout correctly. Its `xm_pqbin_apply_isp_vreg()` is wrong (section 11).

### 5.2 What the sections are

- **ae (7,280 B):** offsets 0x000–0x363 match `xmedia_ae_exposure_attr` (GK7206 header) value by
  value: run interval, manual attrs, ranges, speed, tolerance, iso list, compensation, ev_bias,
  hist parameters, ae_mode, anti-flicker, delays, route **[V]** (`ae_vreg_fields.csv`).
  0x364–0x13AF is the AE's live `xmedia_ae_exp_info` at export time: exposure, gains, 1024-bin
  histogram, avg_luma at +0x1030, lines_per_500ms 22,500, fps 25.00, ISO, the effective route.
  The tuning was exported at 25 fps; our app runs at 20.
- **awb (1,120 B):**
  - +0x1C light calibration: 7 × {CT, R gain, B gain} (8.8);
  - +0x2D0 CCM flag;
  - +0x2DC a manual/initial CCM;
  - +0x2F0 seven CCMs by CT (sign-magnitude 8.8);
  - +0x3C0 auto saturation[16];
  - +0x3E0 saturation op_type;
  - +0x3E4 manual saturation;
  - +0x440 live state at export (gains, CT).

  (`awb_vreg.json`) **[V]** values; field names **[I]** by value pattern.
- **isp (111,304 B):** the ISP library's attribute space for all modules (starts {1, 0x80C, 0,
  2304, 1728, …}). Its internal layout is not documented and only partly identified (gamma at
  +0x12740) **[U]**.

### 5.3 50 Hz vs 60 Hz **[V]**

Only AE+0x11C `anti_flicker.frequency` (50 / 60) differs, plus the runtime snapshot and the
effective route (60 Hz: max 33,332 µs = 4 × 8.333 ms at 25 fps; 50 Hz: 39,911 µs). The isp section
is identical. The AWB difference is only in the live state.

### 5.4 Gamma (`gamma_day_night.csv`) **[V]**

isp+0x12740 holds u32 3, then iso[16] (100…3,276,800), then three 1025-node u16 tables (0..4095).
The three are identical within each file. Node i takes the 12-bit input 4·i.

| Node | 1 | 2 | 4 | 8 | 16 | 32 | 64 | 128 | 256 | 512 | 768 | 1024 |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| day | 77 | 130 | 206 | 314 | 465 | 680 | 984 | 1414 | 2021 | 2880 | 3539 | 4095 |
| night | 14 | 29 | 58 | 115 | 228 | 447 | 856 | 1559 | 2534 | 3380 | 3811 | 4095 |

The night curve is about linear (×14.3) for the first ~60 nodes: no shadow boost, so less visible
noise. It is brighter above 1/8 of full scale. Through these curves, the AE targets (8-bit linear
mean) map to: day 58 → Y≈120, 50 → 111, 28 → 82, 20 → 69; night 20 → Y≈65.

### 5.5 How the vendor gets from the PQBin to the BE image **[D]/[I]**

1. `isp_vreg_import` copies the three sections into the ISP/AWB/AE libraries' vreg memory.
2. Every frame, the library's module converters compute register values from the vreg attributes,
   interpolated at the current ISO (gain) and CT (AWB), using the new statistics.
3. They write those values into the BE slot: the 7 windows, the LUT at +0x2128, the stat attr at
   +0x1858, the sync block at +0x189C.

The night BE image is therefore a function of (night vreg, current ISO, current CT, saturation 0).
It is not a copy of anything in the file. To reproduce it without the vendor library we need either
the converter (not available) or captured BE images (section 10.2).

---

## 6. Sensor, exposure and gain (MIS4001)

### 6.1 Mode **[V]/[D]**

- 2304 × 1728, 10-bit linear, 2-lane MIPI at 678 Mbit/s per lane (`VI_SET_MIPI_PHY_CFG` 0x2a6).
- HTS 0x310E/0x310F = 0x0BC5 = 3013 (also returned by the driver's hmax getter `0x52f7e4`).
- VTS 0x310C/0x310D: 1800 at the mode's 25 fps; `mis4001_master_calc_fps` (`0x5323a8`) sets
  VTS = 1800 × 25 / fps = **2250 at 20 fps**. The init writes 0x08CA = 2250.
- Line time = 1 / (20 × 2250) = **22.222 µs** (pixel clock 135.6 MHz).
- Max exposure = VTS − 4 = **2246 lines = 49.911 ms**. That is the route's 49,911 µs.
- Mains period in lines at 20 fps: 60 Hz → 375 lines (8.333 ms); 50 Hz → 450 lines (10 ms).

### 6.2 The per-frame sensor registers (set up by `0x53225c`) **[V]** instruction checks

`regs_info`: bus I2C dev 0, `cfg_to_valid_delay_max` = 3, `reg_num` = 6. Every record has
delay_frame_num 2, cfg_pos 0, addr_bytes 2, data_bytes 1, and dev_addr from the driver context.
That is 0x60 (8-bit form), going by the log "set slave addr 0x60" and OPEN_PIPE +0xb0 **[I]**:

| # | Register | Data (driver function) |
|---|---|---|
| 0 | 0x3101 | exposure lines, low byte |
| 1 | 0x3100 | exposure lines, high byte (lines clamped to ≤ 0x3FFB, `0x52f5bc`) |
| 2 | 0x4007 | 0x78 if 200 < lines < VTS(prev) − 200, else 0xC4 |
| 3 | 0x3102 | analog gain code 0..127 (`0x52f560`) |
| 4 | 0x401D | 0xA7 if code > 31, else 0xA0 |
| 5 | 0x4003 | 0x0A if code > 31, else 0x0B |

Per frame, `0x532314` sets update = 1 only on records whose data changed and copies the block
(2,064 B) to the BE buffer. At every frame start `drv_isp_sync_route` copies the slot's sync block
into a 6-deep kernel queue (`hal_isp_sync_get_sync_args`). `drv_isp_sync_config_sensor` then
writes each updated record from the queued block that is (cfg_to_valid_delay_max −
delay_frame_num) = 1 frame old. The same routine copies the ISP-side gains of the matching older
block into the BE slot about to be DMA-ed (`hal_isp_sync_be_config`), then flushes the slot. That
puts sensor exposure and ISP gain on the same output frame **[D]**.

The 6 init writes at 45.197 s are exactly this set, sent once over `/dev/i2c-0`: 0x3101 = 0xC5,
0x3100 = 0x08 (2245 lines), 0x4007 = 0xC4, 0x3102 = 0x01, 0x401D = 0xA0, 0x4003 = 0x0B **[V]**.

### 6.3 Analog gain table (`0x76a618`, `mis4001_again_table.csv`) **[V]**

gain_x1024(code) = (1024 << (code >> 5)) + ((code & 31) << (5 + (code >> 5))), code 0..127:

- 1.0 … 1.969 in steps of 1/32;
- 2.0 … 3.938 in steps of 1/16;
- 4 … 7.875 in steps of 1/8;
- 8 … 15.75 in steps of 1/4.

The driver (`0x52ef9c`) clamps at 0x3F00 (15.75×, code 127) and otherwise picks the largest entry
≤ the request. The sensor driver has no digital gain: dgain range 0x40..0x40 = 1×. Further gain is
ISP digital gain (the AE route's last node). The PQBin export snapshots fit the table: day again
0x5C0 = code 14, night 0xAC0 = code 43.

### 6.4 The path **[D]**

```
AE (vendor lib) → mis4001 driver: inttime_update(lines) + gains_update(code) (+ VTS)
  → regs_info at BE+0x189C (update flags) → PUT_ALG_BUFF
  → xm_isp.ko drv_isp_sync_route at frame start: queue the sync block (6 deep)
  → drv_isp_sync_config_sensor: I2C (bus 0, 0x60) from the block (max_delay − delay) frames back
  → the sensor's own 2-frame register latency
ISP digital gain / WB: sync block +0x814..+0x820 of the matching queued block
  → hal_isp_sync_be_config writes BE 0x38C/0x390 of the slot about to be DMA-ed, then flush
```

---

## 7. AE (recipe 2)

### 7.1 The vendor's parameters (`ae_vreg_fields.csv`) **[V]**

| Parameter | Day | Night |
|---|---|---|
| run interval | every frame | same |
| exposure time range | 30 µs … 1 s (route-limited to 49,911 µs = 2246 lines) | same |
| gain maxima | again: no limit in the file (0x051EB851), the sensor caps at 15.75×; dgain 128× (the sensor has no digital gain); ISP dgain 256×; system gain 32768×. The route ends at 63× = 0xFC00 | same |
| gain threshold | 100× | same |
| speed / black_speed_bias / tolerance | 128 / 128 / **±2** | same |
| ISO list / used levels | 100·2^n / 10 | same |
| target ("compensation", 8-bit linear AE mean) | 58 58 50 43 35 28 28 28 20 20 | **20** |
| ev_bias | 1.0 | 1.0 |
| strategy | highlight priority | same |
| hist_ratio_slope / max_hist_offset | 8 8 32 64 128… / 16 16 16 32 64… | 128… / 64… |
| ae_mode | fixed frame rate (no slow shutter) | same |
| anti-flicker | on, 60 Hz (50 Hz file: 50), mode 1 (auto) | same |
| delay | black 8 frames, white 0 | same |
| route | (30 µs, 1×) → (49,911 µs, 1×) → (49,911 µs, 63×) | same |
| ISO definition | ISO = 100 × again × dgain × ISP dgain. Checked on the 4 export snapshots: 1.4375 × 1.006 → 144, 2.6875 × 1.003 → 269, 1.219 × 1.023 → 124, 2.25 × 1.001 → 225 | |

At export the day snapshots sat 3–5 below the configured target (53 vs 58, 55 vs 58). The
histogram terms lower the effective target. The night snapshots sat exactly at 20.

### 7.2 What the recordings show

AE register traffic is invisible (section 0.3). From the `[DN]` lines (10 Hz, `avg_luma`):

- DAY in the dark room: 3–4. AE is presumably at its maximum (fixed frame rate, 63×) **[I]**.
- Night steady: 18. The target 20 is reached within the tolerance and AE stops at the lower edge.
- After IR on: 3 → 8 → 30 → 30 → **209** (run1: 173) within 0.4 s. AE still holds the dark
  exposure when the IR LED lights the room.
- The next valid line is 18, 2.1 s later in run2 (9.7 s later in run1, no valid stats in between).
  AE converged from ~200 to 18 in ≤ 2.1 s (≤ 42 frames).

### 7.3 Our AE

Uses libvfisp's statistics and the vendor parameters.

1. **Measure** every frame after `GET_STAT_BUFF`:
   - Y = mean over zones of (c0 + c1 + c2 + c3) / 4 / 256 (8-bit linear, the scale of the vendor
     targets). Use center weights 2:1 until the vendor weight table is known **[U]**.
   - Histogram: hist[4·i], 256 bins.
2. **Target** T(ISO) = the compensation table interpolated in log2(ISO) between the 10 levels and
   held above 51,200. Then highlight protection: if more than 2 % of pixels are in the top 4 bins,
   reduce T by up to 8 (the vendor's day hist terms do the equivalent; exact law **[U]**).
3. **Hold** when |Y − T| ≤ 2.
4. **Latency.** Expect a write to show in the statistics about 3 frames later **[I]**: the vendor
   declares delay_frame_num 2 with a maximum of 3, and the statistics describe the frame before.
   Update only every 3rd frame, or track the predicted exposure. Measure the real latency with
   10.2 B.
5. **Step** in exposure value E = lines × again × ispdgain (Q10):
   E ← E · clamp((T / max(Y, 1))^0.6, 0.5, 2.0).
   Darkening steps wait 8 frames (black delay 8). Brightening steps apply at once (white delay 0).
   Measured target: converge from 200 to 20 in < 2 s, like the vendor.
6. **Split** (vendor route):
   - lines first, 1 … 2246. Anti-flicker on: for lines ≥ 375 (60 Hz) or 450 (50 Hz) use
     floor(lines / P) · P, so the maximum is 1875 lines (60 Hz) / 1800 lines (50 Hz);
   - then analog gain by table 1 … 15.75×;
   - then ISP digital gain up to 4× (total 63×). Until the DGN format is captured, cap at 15.75×
     with ISP gain 1× (night with IR needed only 2.7× in the vendor export).
7. **Write**:
   - 0x3100/0x3101 (lines), 0x4007 (0x78 / 0xC4 rule, previous VTS);
   - 0x3102 (code), 0x401D/0x4003 (code > 31);
   - preferred: through the BE sync block (records exactly as in 6.2: delay 2, update flags,
     valid flag at BE+0x1898), so the kernel times them;
   - fallback: `/dev/i2c-0` right after `WAIT_FRAME_START`, the point where the kernel itself
     writes cfg_pos-0 records. All 6 writes go out back to back (about 1 ms), so one frame never
     sees half an update.
   - VTS stays 2250: fixed 20 fps like the vendor.
8. **Day/night profile**: at the switch, load T = 20 and the night hist terms. Keep E (the IR LED
   then over-exposes for about 0.5 s, as the vendor does), or drop E by ×8 at the switch to avoid
   the 209 flash. That is our choice, not vendor behaviour.

---

## 8. AWB (recipe 3)

### 8.1 Vendor data (`awb_vreg.json`) **[V]**

Light calibration (WB gains, G = 1):

| CT (K) | 2300 | 2856 | 4000 | 4150 | 5000 | 6500 | 7500 |
|---|---|---|---|---|---|---|---|
| R gain | 1.188 | 1.434 | 1.660 | 1.891 | 2.137 | 2.328 | 2.492 |
| B gain | 3.355 | 2.723 | 2.168 | 2.270 | 1.707 | 1.465 | 1.371 |

4150 K sits off the curve (a fluorescent point). CCM per CT (×256, rows sum to 256):

| CT (K) | CCM |
|---|---|
| 7500 | [271 31 −46; −38 326 −32; 4 −80 332] |
| 6500 | [275 31 −51; −45 334 −34; 6 −89 340] |
| 5000 | [266 67 −77; −45 322 −21; 18 −118 356] |
| 4150 | [308 70 −122; −75 312 19; 9 −113 360] |
| 4000 | [289 87 −121; −65 314 7; 22 −131 365] |
| 2856 | [272 167 −184; −77 334 −1; 42 −244 458] |
| 2300 | [292 248 −284; −98 331 24; 41 −336 550] |

The manual/initial CCM at awb+0x2DC is [385 −108 −21; −126 333 49; −39 −402 697].

Saturation: auto 128 at all ISO, manual 190 in the day file (unused, auto is selected); the night
file has manual 0.

The live AWB state at export was day R 2.32 / B 1.71 at 5621 K, and night R 1.92 / B 1.83 at
4646 K with a live "saturation" field of 0 **[I]**.

Where the WB gains live at runtime: no ioctl argument carries them. Every ISP ioctl argument in
both traces is a buffer descriptor **[V]**. They are written into the BE slot. The only gain fields
whose location is proven are the four 16-bit values the kernel moves from the sync block
(BE+0x20AC…0x20B8) into BE 0x38C/0x390 at frame start **[D]**. That they are R/Gr/Gb/B WB × ISP
digital gain is **[I]**.

### 8.2 Our AWB

Runs every 4th frame, day only.

1. Per zone (rows × cols from stat+8/+10): r = c0 / c1, b = c2 / c1 (raw), Y as in AE.
2. Keep a zone if Y is between 8 and 230 (no black, no clipped) and (r, b) lies within a band of
   ±0.08 (in r and b) around the polyline through the calibration points (r = 1 / R gain,
   b = 1 / B gain).
3. If fewer than 4 % of zones pass, hold the gains (no white reference). Otherwise use the
   pass-weighted mean (r̄, b̄), project it onto the polyline, read off CT by interpolation, and set
   gains R = 1 / r̂, B = 1 / b̂, G = 1.
4. Smooth with α = 0.15 per run and clamp to the calibration hull (R 1.1…2.6, B 1.3…3.5).
5. CCM = linear interpolation in mired between the two CCM tables around CT, × saturation.
   Saturation 128 = identity: the vendor's auto table is flat 128.
6. Write the gains to the DGN block (BE 0x38C/0x390 by way of the sync block, format **[U]** until
   captured) and the CCM to its window offsets **[U]**.

### 8.3 Night

The vendor sets saturation 0 and the CCM flag 0. Our equivalent: grey output, either a CCM whose
three rows are all [77 150 29] (BT.601 luma × 256) or the CSC U/V rows at zero with output DC 128.
Which BE fields to touch follows from the captured day/night diff **[U]**.

Set WB to the IR balance rather than the day gains. The `[DN]` sums give R/G 1.09, B/G 1.03 under
IR, so R gain 0.92, B gain 0.97, about 1.0. A day gain left in place (R ×2.3) would amplify R
noise ×2.3 into the luma.

---

## 9. Day/night decision (recipe 4)

### 9.1 The vendor algorithm (`0x19c80`, constants checked in `dn_decision.json`) **[V]**

Runs every 100 ms, auto mode only. Inputs:

- `luma` = `avg_luma` (AE exposure info +0x1030).
- R, G, B = group-A sums (stat +0x1650/+0x1658/+0x1660) divided by the first non-zero count of
  C/B/A. The divisor cancels in the ratios.
- No non-zero count → skip the tick (no update, no counter change). G ≤ 1e−6 → skip.

```
RG = R/G;  BG = B/G;  diff = |RG − BG|
very_dark = luma <= 3;  dark = luma <= 20;  bright = luma >= 50
state DAY:
    if dark and (very_dark
                 or (BG > 0.65 and diff < 0.14)                 # grey, dim: about to need IR
                 or (RG > 1.3 and BG > 0.48 and diff > 0.55)):  # strong red cast
        night_cnt += 1;  day_cnt = 0
        if night_cnt >= 30: state = NIGHT, counters = 0, switch(NIGHT)      # 3.0 s
    else: night_cnt = 0
state NIGHT:
    if bright or BG < 0.8 or (BG < 0.9 and diff > 0.1):        # visible light / colour back
        day_cnt += 1;  night_cnt = 0
        if day_cnt >= 40: state = DAY, counters = 0, switch(DAY)            # 4.0 s
    else: day_cnt = 0
```

The config defaults {0.65, 0.14, 0.8, 0.18, 30, 40} sit at `0x1a3e0`. 0.18 is not used by this
function. 1.3/0.48/0.55/0.9/0.1 are literals. The luma limits are instruction immediates (#3, #20,
#49).

### 9.2 Measured inputs (`dn_run*.csv`) **[V]**

| Condition | luma | RG | BG | diff | Result |
|---|---|---|---|---|---|
| DAY, dark room, IR off | 3–4 | 0.55–0.64 | 0.67–0.72 | 0.06–0.14 | grey + dark → night_cnt rises every tick → NIGHT after 3.0 s (both runs) |
| NIGHT, IR on, steady | 18 | 1.09 | 1.03 | 0.06 | no day condition (BG ≥ 0.9, luma < 50) → day_cnt 0 |
| NIGHT, first 0.5 s (IR LED ramp, AE overshoot) | 3–209 | 0.56–1.02 | 0.69–1.01 | 0.00–0.13 | day_cnt 1–2 (BG < 0.8 or bright on single ticks), then reset |

In run2 most night ticks had no valid count (38 lines in 54.0–111.2 s, none after that until auto
at 662.5 s). In run1 the valid-tick rate rose from 1.7/s to 8.6/s over the 90 s of night. With IR
the raw ratios move away from the daylight locus and the white-point counts drop **[I]**. In
ticks without a valid count the vendor simply does not decide **[V]** (code).

### 9.3 Properties

- Hysteresis comes from the colour test, not from a luma band. Night → day needs BG < 0.8, or
  BG < 0.9 with diff > 0.1, or luma ≥ 50, on 40 consecutive valid ticks.
- The night AE target 20 keeps steady IR-lit scenes far below the luma ≥ 50 "bright" test. That is
  why IR does not flip it back to day.
- There is no dwell timer beyond the 3 s / 4 s counters.

Risk: an IR-reflective near object that drives luma ≥ 50 for 4 s would switch to day and then back
3 s later. The vendor avoids it only through the AE target.

### 9.4 Ours

1. Same rule, same constants, same 10 Hz tick.
2. Inputs from our own statistics: luma = the AE's Y (the vendor's scale), R/G/B = group-A sums,
   validity = count C, B or A > 0.
3. Reset both counters at every switch, and from the applied state when leaving a forced mode
   (section 4.3).
4. Keep `isp.dn_dwell_s` (`vf_ctl.h`, default 60) as an extra minimum time between *automatic*
   switches. The vendor has none. 60 s delays the morning switch by at most a minute. A fixed dwell
   alone does **not** stop a loop: when the IR light itself makes the scene "bright" (the 9.3 risk),
   NIGHT -> DAY -> NIGHT simply repeats every dwell (review 2026-11-29: 30 IR switches in 30 min).
   So every automatic switch that comes less than twice the current dwell after the previous one
   (a quick reversal) doubles the dwell for the next one, up to 1 h; a state that lasted longer
   brings it back to 60 s, and a forced mode starts over (`algo.c` dn_backoff; test_algo t_dn_loop:
   5 switches in the first 30 min, 7 in 2 h, then 1 per hour).
5. `vf_isp_api.h`: `struct vf_isp_status.ev_x100` alone is not the decision input. Add avg_luma,
   RG×100, BG×100, diff×100, the valid count and the two counters, so the UI and logs can show why
   it switched.

---

## 10. Recipe 1: putting the ISP into the vendor's day or night state

### 10.1 What is exact today

- **Ioctl sequence**: bring-up and per-frame loop as recorded (3.2, 3.3); stats through
  `GET/PUT_STAT_BUFF` and the cached remap of the buffer `GET_STAT_BUFF_INFO` returns.
- **Sync block**: BE+0x1898 ≠ 0, regs_info at BE+0x189C exactly as in 6.2, data and update flags
  from our AE.
- **IR**: motor.ko `6 1` / `6 0` (vf-capture's `host->ir_request`). The app only pulses GPIO 23/24
  once at start-up before the motor driver takes over. Do not touch GPIO 20/23/24 directly.
- **Tuning parameters**: AE (7.1), AWB calibration, CCM, saturation (8.1), gamma (5.4), D/N (9.1),
  all with values.
- **Gamma LUT**: BE+0x2124 = 1 and BE+0x2128 = the 257 values taken at every 4th node of the
  1025-node curve; day or night curve from `gamma_day_night.csv` **[I]** (verify with a capture).

### 10.2 What is missing: the BE window contents. How to get them (in order of cost)

**A. Read the vendor's own ISP status text (no tracer).** `/proc/umap/isp` prints the
`isp_user_proc` buffer, which the library refreshes every 1.5 s (lock/unlock ioctls 0x4d0c/0x4d0d,
semaphore shared with `drv_isp_proc_show_buff`) **[D]**. The app's strings show its sections:

- AAC (zone rows/cols, windows);
- BLC, DPC, CROSSTALK, CSC (hue, luma, contrast, saturation, gamut);
- DEHAZE, DRC, ELSC, GAMMA, HLC, LCAC, SHARPEN, STNR;
- **DGN** (wb_gain_r/gr/gb/b, isp_dgain_*);
- **AE INFO** (int_time, again, isp_dgain, iso, ae_target, vmax, hmax, anti_flick…);
- **AWB INFO** (r/gr/gb/b gains, co_temp, sat, ccm_en, ccm00…22).

In a maintenance boot with the stock app run
`cat /proc/umap/isp > /tmp/isp_day_N.txt` 3× in forced day and 3× in forced night (irMode or the
xmtrace IRCTL) and upload. That gives the live WB gains, CCM, saturation, AE target and exposure
values directly. It is read-only and needs no tracer.

**B. xmtrace 1.2: snapshots keyed on the remap ioctls.**

- Record each successful `XM_IOC_MMB_USER_REMAP(_CACHED)` (0xc0506d14/15: out +0 phys, +8 size,
  +16 virt) as a mapping and drop it on `USER_UNMAP` (in +16 virt).
- Snapshot by physical range through the existing `/dev/mem` window (MMZ check unchanged):
  - after `ISP_PUT_ALG_BUFF`: its BE slot (in +8 phys, 0x2400) and FE (in +24 phys, 0x100). The
    app flushed the slot just before, so DRAM is current;
  - after `ISP_GET_STAT_BUFF`: the stat half (out +8 phys, 0x17C8);
  - `isp_user_proc` every 10 s.
- Rate: one BE slot per second plus every frame inside switch windows, with 512-byte dedupe.
- Expected size: ~10–30 KiB/s steady, ~200 KiB per switch window.
- Also take three short scenes: lights on (true day with colour), lights off (auto night), and a
  forced day in the dark (high gain).

A BE diff day ↔ night then locates the CCM/CSC, gamma LUT, DGN and NR fields. Sync records per frame
give the AE dynamics and exposure/gain values that 7.3 leaves open.

**C. (optional, offline) run the vendor ISP library in qemu-user.** Use an LD_PRELOAD shim that fakes
`/dev/isp` and `/dev/mmz_userdev` (`GET_ALG_BUFF_INFO`, remap into a file, `WAIT_FRAME_START`, and
synthetic stats at a chosen luma/CT) to make the closed converter emit BE images for any
ISO/CT/day/night combination. This is weeks of work, so only do it if A + B leave gaps.

### 10.3 Vendor-free day ↔ night switch, step by step

Once A/B are done.

1. Decision (9.4) says NIGHT.
2. `host->ir_request(1)` → motor.ko `6 1`. Do not wait. The vendor imports 13 ms later, while the
   filter moves.
3. On the ISP thread, at the next frame:
   - load the night profile: AE T = 20 + hist terms; night gamma LUT (BE+0x2124/0x2128);
   - set the colour path to grey (CCM rows equal / CSC chroma 0);
   - set WB to the IR balance; CCM flag off;
   - use the per-ISO table pair at its night values;
   - continue with captured night base windows, patched with the dynamic fields
     (sync block, DGN gains, LUT).
4. Reset the D/N counters. `host->daynight_changed(NIGHT, "auto")`.
5. Day is the mirror image: `6 0`, day profile, saturation per AWB (128), CCM from CT, day gamma.

---

## 11. Third-party code (`rtsp replacement/src`): what holds up

| Item | Verdict |
|---|---|
| `xm_pqbin.c` parser (header, 32-byte descriptors, payload at 0x94, exact size) | **correct** on all four MIS4001 files. Reuse |
| `xm_pqbin_apply_isp_vreg()` (copy the isp section into the BE buffer) | **wrong data class**: 111 KB of attributes into a 9 KB register image. Delete, not just gate |
| `xm_sensor_i2c.c` MIS4001 gain table, 0x3102/0x401D/0x4003, 0x3100/0x3101, the 0x4007 rule, VTS at 0x310C/0x310D | **match** the vendor driver (6.2, 6.3). Reuse. Fix: `xm_sensor_set_exposure_lines()` defaults VTS to 1500 (the 2304×1296 mode); this mode needs 1800 at 25 fps or 2250 at 20 fps. Write frame-synchronously (sync block or right after frame start) and allow for the 2-frame latency |
| `xm_ae.c` exposure-first split + anti-flicker quantisation | usable skeleton. Target and statistics differ from the vendor (YUV 118/255 vs linear 20–58 on ISP zone statistics) |
| `xm_ae.c` day/night (gain thresholds, 6 ticks) | **flaps under IR**: with IR on, gain drops and luma rises, which reads as "day", then IR off, dark, night again. Replace with 9.1 |
| `xm_awb_isp.c` BE offsets (+0x078 mask, +0x250 CSC, +0x298 WB, +0x2A0 DGain) | **unverified**, and inconsistent with the handback's own list (+0x354/+0x374/+0x38C/+0x390). The kernel evidence only shows gains at +0x38C/+0x390 from the sync block. Measuring on NV21 output is a different loop from the vendor's raw statistics. Do not write these offsets until a BE capture confirms them |
| Handback section 7.A claims | Confirmed by disassembly: the 7 BE DMA windows (register literals present), and the sensor sync at BE+0x189C (built at runtime by the app's driver at `0x53225c`: 6 records, delay 2). Verified on data or bytes: `be_size` 0x2400 × 5 (trace), avg_luma at exp-info+0x1030 and the confirm ticks 30/40 (instruction/constant checks). "+4 uninitialised" is plausible (always 0xc007a935). The chip is iPRO8500RV11AL, not GK7206V100. The GK7206 headers match several layouts (AE exp info, AE exposure attr, sensor regs info) and must be checked struct by struct |

---

## 12. Open items (owner of each = the next recording unless noted)

1. BE window contents day/night: CCM, CSC, DGN format, NR/sharpen and the meaning of the
   per-ISO table pair isp+0x1AD64 / +0x1AE74 (10.2 A/B).
2. Is the 257-node LUT at BE+0x2128 the gamma? Confirm with a capture at a switch.
3. AE dynamics (speed law, weighting table, histogram terms): per-frame sync records from 10.2 B.
4. Zone byte order (R, G, B?) of the AE SRAM: a capture under coloured light.
5. Meaning of isp+0x108/+0x11C (2047 × 1295 in the night file) and isp+0xC58: they come from the
   night file's export (different resolution?). Compare with the captured night BE image.
6. A real daylight recording with colour (lights on, IR off) to see the night→day path. None of the
   recorded ticks met a day condition except the 1–2 transient ticks.
