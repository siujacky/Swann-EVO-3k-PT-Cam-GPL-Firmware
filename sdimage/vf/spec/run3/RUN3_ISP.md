# run3-lit: the ISP's BE/FE register buffers and statistics, decoded from real memory

Analysis of the MMZ dumps of the recording `sdimage/xmtrace/captures/run3-lit/` (2026-11-29 08:14–08:22 local,
CST = UTC − 6 h): stock app `swann_2505ac` under xmtrace 1.1 on cctv-sd v0.8 (maintenance boot), room light on,
camera looking at the ceiling. This is the first recording with ISP buffer contents (run1/run2 had none,
ISP_NIGHT_SPEC 0.1). Written for the vendor-free firmware (`sdimage/vf/`). The camera was not touched. The recording
was only read: all 20 entries of its `SHA256SUMS` verify. No picture was rendered: from the frame dumps the analysis
computes numbers only (means, ranges, per-zone luma).

Evidence tags (the task's three words, as in ISP_NIGHT_SPEC):

| Tag | Meaning |
|---|---|
| **[V]** VERIFIED | seen in the recorded data: an exact equality or invariant that `isp/run3_isp_analyze.py` checks (`isp/checks.json`) |
| **[D]** DERIVED | computed from the data (fit, formula reproduced on all samples) or taken from earlier disassembly |
| **[I]** INFERRED | consistent with the evidence, not proven |
| **[U]** | unknown |

Offsets are byte offsets in one 0x2400-byte BE slot unless noted. "Register" is the ISP register a DMA window
puts that word at (window table of ISP_NIGHT_SPEC 3.4).

---

## 0. Results in short

1. **The BE register map is located for every field that changes.** There are 239 words (frame counters not
   counted) that differ between the 18 sampled slots. Each one is in a named field: WB gains, ISP digital gain,
   CCM and its enable bit, lens shading (ELSC) with its derived block, a 64-node tone (DRC) curve, the 257-node
   gamma LUT, a chroma gain pair, per-ISO tuning values, the sensor sync records and the AE copies **[V]**. Every
   non-zero byte of all 90 slots lies inside one of the 80 fields of `isp/be_field_map.csv` **[V]**.
2. **CCM element order: confirmed.** Memory holds `c00, c01, c10, c02, c11, c12, c20, c21, c22` as 12-bit two's
   complement ×512 (512 = 1.0). Three tests support it. It equals 2 × the text CCM in all 9 steady day samples,
   with two different matrices (A and C). Its rows sum to exactly 512 in all 90 slots, also at night, where the BE
   CCM differs from the text. The straight order (`c02` third) fails both tests (0/9, 0/90) **[V]**.
3. **The words after the CCM are the RGB→YUV CSC.** It is BT.601 full range (×512) at 0x1492, with output offsets
   0/0x800/0x800 at 0x14a6/0x14aa/0x14ae, and the same in every slot, day and night **[V]**. Memory order is
   `Y_B, Y_R, Y_G, U_R, U_G, U_B, V_R, V_G, V_B` **[D]**: a per-zone luma model fits 4–5× better with it than with
   `58` read as Y_R. The output is full range (NV12 Y 10…255 in day), although the text says "limited" **[V]**.
4. **The gamma LUT is the PQBin curve.** BE+0x2124 = 1 and BE+0x2128 = 257 × u16 = the PQBin 1025-node gamma at
   nodes 0, 4, …, 1024. It is the day curve in all 60 A/C slots and the night curve in all 30 B slots, exactly **[V]**.
5. **What makes the vendor's night picture grey:** the CCM is switched off (0x1474 bit 31 = text `ccm_en` = 0), the
   CSC is unchanged, and the byte pair at 0x8c2/0x8c3 goes from 100/100 to 0/0. The night NV12 output has
   U = V = 128 in every pixel **[V]**. That the byte pair is the chroma gain is **[I]** (it is the only changed word
   that can do it).
6. **The sensor sync block matches ISP_NIGHT_SPEC 6.2/6.3.** All 90 slots pass the checks **[V]**:
   - header {bus 0, dev 0, delay_max 3, 6 records};
   - each record is eight u32 words {update, delay 2, cfg_pos 0, dev 0x60, reg, 2, data, 1};
   - exposure lines → `int_time` µs = trunc(lines × 22.222);
   - gain code → MIS4001 table;
   - the 0x4007, 0x401D and 0x4003 rules;
   - update = 1 exactly on the records whose data changed (72/72 frame pairs).

   The ISP digital gain the app writes (0x20ac…) shows up in the kernel-patched 0x38c/0x390 **two frames later**
   **[D]**.
7. **Statistics.** The [DN] tick reads the group-A R/G/B sums divided by the first non-zero count of C, B, A. In all
   12 auto-mode samples exactly one statistics half reproduces a logged [DN] line to the last printed digit
   (R/G/B_mean, RG, BG, Y_mean = (R+G+B)/3) **[V]**.
   - The luma `ori_avg` (status text and [DN]; what AE regulates is another mean, 7.2) is the index-weighted mean of the 1024-word histogram: 64·Σ j·h[j]/Σ h. It is within
     0.5 % in all 24 steady halves **[V]**.
   - The [DN] `avg_luma` is floor(that/256) in 12/12 **[V]**.
   - stat+0x16c0 is a 64-bin histogram (24-bit counters) with its overflow count at stat+0x17c0 **[V]**.
   - The "frame counter" at stat+0 is always 0 **[V]**.
8. **AE rules reproduced from the status text** in all 13 settled samples **[D]**:
   - again = the largest MIS4001 table entry ≤ sys_gain;
   - ISP dgain (×256) = floor(256·sys_gain/again);
   - ISO = floor(100·sys_gain/1024);
   - day target = round(PQBin compensation interpolated linearly in ISO) × 256;
   - night target = 20 × 256.
9. **Replay assets** are in `isp/replay/`: day (A2), auto-day (C2) and night (B2) BE base slots and the FE buffer,
   each identical across its 5 slots except the frame counters. A vendor-free AE/AWB rewrites per frame
   only the fields listed in section 9.
10. **Still unknown:** the meaning of most static window contents (windows 0, 4, 5, 6 and the statistics
    configuration in window 1). Also unknown: the w3 day/night word, the per-ISO laws (only 2 ISO points were
    captured), the DRC curve law and the CCM-from-CT law. The FE is a stub. Section 10 lists the rest.

---

## 1. Inputs, tool, output files

Inputs (read-only): `isp_{A1,A2,B1,B2,C1,C2}_*.mmz` (3 samples 0.7 s apart × {BE 0xb400, FE 0x100, FE stat 8,
BE stat 0x2f90, user proc 0x4000}), `frames_{A,B,C}_*.mmz`, `umap_*.txt`, `main-current`, `session.txt`, and
`sdimage/vf/spec/isp/gamma_day_night.csv`. The record format is that of `sdimage/mmzdump/mmzdump.c`. The stock
decoder `mmzdump_decode.py` split the files cleanly (90 records, no error); the analysis reads the records itself.

Regenerate everything (standard library only, a few seconds; 55 checks, printed and in `checks.json`).
Four of them are expected below 100 %: the two "straight CCM order" counter-checks (0/9, 0/90) and the two
histogram totals explained in 7.1.

```
python -I C:\cctv-1\sdimage\vf\spec\run3\isp\run3_isp_analyze.py
```

| File (`isp/`) | Content |
|---|---|
| `run3_isp_analyze.py` | the analysis (reads the recording only; renders no image) |
| `checks.json` | every check with pass/total, plus the time base, the per-sample slot/frame, the [DN] matches and the AE rule table |
| `proc_values.csv` | every status-text field × 18 mmzdump samples + 6 `/proc/umap/isp` pages (`U_A1`…), with a varies/static flag |
| `proc_text_parsed.json` | the 24 texts parsed into sections → blocks (header, rows) |
| `be_field_map.csv` | **the BE field map**: offset, size, DMA window, register, name, encoding, value in A2/C2/B2, day≠night, status, what a vendor-free AE/AWB must rewrite, evidence |
| `be_diff_ABC.csv` | every u32 that differs between any two of the 18 newest slots: A2/B2/C2 value, field, and the set of values in each phase's 15 slots |
| `be_slot_variation.csv` | per sample, the words that differ between its 5 slots |
| `be_words_nonzero.csv` | every non-zero u32 of the three base slots with window/register/field |
| `sync_records.csv` | per slot (90): frame, the 6 sensor register values, update flags vs data changes, lines, µs, gain code, table gain, AE copies, 0x38c, WB |
| `awb_ccm_elsc.csv` | per sample: AWB/DGN/CCM/ELSC values from the text next to the BE decode |
| `stat_summary.csv` | per statistics half (36): zone means, histogram totals/mean, groups A/B/C, counts, 0x16b8, 64-bin total, overflow, [DN]-formula means and the matching [DN] line |
| `stat_zones.csv` | all 8 × 12 AE zones (c0..c3, 8-bit) of every half |
| `drc_hist_and_curve.csv` | the 64-bin histogram + overflow of every half next to the BE DRC curve of that sample |
| `frames_summary.csv` | per VB frame: Y/U/V mean/min/max and the share of U = V = 128; RGBX channel means |
| `replay/` | `be_day_base.bin`, `be_dayC_base.bin`, `be_night_base.bin`, `fe_day.bin`, `fe_night.bin`, `replay_assets.json` |
| `SHA256SUMS` | sha256 of all of the above |

---

## 2. Time base and the 18 samples

**Clock.** mmzdump stamps CLOCK_MONOTONIC (= uptime). The app log has svlogd UTC stamps. The 12 exact [DN]
matches (section 7.3) pin the relation: UTC seconds of day = uptime + 51163.729…51163.762 **[D]**. A [DN] tick reads
a statistics half before the dump copies it, and a half is rewritten every 100 ms. Local time = UTC − 6 h.

**What the app did** (log lines) **[V]**:

| Local time | Event |
|---|---|
| 08:14:44.583 | app start: `Set to DAY mode`, PQBin_day_60HZ imported; auto mode, [DN] ticks every 100 ms from 08:14:44.6 |
| 08:18:01.858 | forced NIGHT (IRCTL), PQBin_night imported; no [DN] ticks while forced |
| 08:20:04.958 | auto again: first tick in state NIGHT, luma 18, RG 0.92, **BG 0.76** |
| 08:20:08.859 | the app's own switch to DAY after 40 consecutive ticks with BG 0.75–0.76 < 0.8 (day_cnt 0…39), i.e. 3.90 s. This is the ISP_NIGHT_SPEC 9.1 night→day rule seen in practice for the first time **[V]**. It is not an immediate switch |
| 08:22:34.8 | app stopped (the buffered `[DN] >>> switch to DAY` puts line appears) |

**The samples** (newest slot of each, values from the BE buffer) **[V]**:

| Sample | Local time | State | AE (BE) | AWB (text CT; BE WB R/B) | Slots |
|---|---|---|---|---|---|
| A1 s0–s2 | 08:15:25.5–26.9 | DAY +41 s, settled | 2245 lines = 49,888 µs, code 41 = 2.5625×, ISP dgain 1.0, ISO 256 | 4277 K; 7472/8528 | identical except counters |
| A2 s0–s2 | 08:17:14.2–15.6 | DAY +150 s, settled | same as A1 | 4277 K; 7472/8528 | identical except counters |
| B1 s0–s2 | 08:18:19.7–21.1 | forced NIGHT +18 s, **AE moving** | 163 → 120 lines (3.62 → 2.67 ms), code 0, ISP dgain 4096/4112, ISO 100 | 2953 → 2828 K; WB moving | AE/AWB fields differ per frame |
| B2 s0–s2 | 08:20:00.8–02.2 | forced NIGHT +119 s, settled | 749 lines = 16,644 µs, code 0, ISP dgain 4160 (1.0156×), ISO 101 | 3204 K; 4864/9168 | identical except counters |
| C1 s0–s2 | 08:20:36.6–38.0 | auto DAY +28 s, **AWB moving** | 2245 lines, code 39 = 2.4375×, ISP dgain 4112, ISO 245 | 4248–4252 K; WB/CCM change per frame | s2 settled |
| C2 s0–s2 | 08:22:31.0–32.4 | auto DAY +142 s, settled | as C1 | 4244 K; 7408/8592 | identical except counters |

Frames (VB pool 2, 5 × 640×360 NV12) were taken at 08:15:28.7 (A), 08:18:23.0 (B) and 08:20:39.9 (C).

---

## 3. The ISP library status text (`isp_user_proc`)

- The mmzdump text is the `/proc/umap/isp` page without its "Version:" header and without the three kernel
  sections IRQ / ALG / STAT INFO **[V]**. The library rewrites it every 30 frames = 1.5 s: proc count 30 at isp_run
  899 **[V]**. A text can therefore be up to 1.5 s older than the BE slot dumped with it. That is why the
  text-vs-BE checks use only the settled samples.
- It has 22 sections: ISP, SENSOR, VREG, TIME, AWB, AE, BLC, AAC, ANTI FALSE COLOR, CA, CROSSTALK, CSC, DEHAZE,
  DGN, DPC, DRC, ELSC, GAMMA, HLC, LCAC, SHARPEN, STNR. 256 fields per sample are in `proc_values.csv` **[V]**.

Fields that change between phases (settled samples) **[V]**:

| Field | A (day) | B2 (forced night) | C2 (auto-day) | Note |
|---|---|---|---|---|
| AWB co_temp / ELSC ct | 4277 | 3204 (B1: 2953, 2828) | 4244 | ELSC ct = AWB co_temp in 18/18 |
| AWB r_gain / b_gain (×256) | 467 / 533 | 304 / 573 | 463 / 537 | ×16 = DGN wb_gain_r/b |
| AWB sat / sat_type / ccm_en | 255 / 0 / 1 | 0 / 1 / 0 | 255 / 0 / 1 | |
| AWB ccm00…ccm22 | sign-magnitude u16: [580 −89 −235; −150 390 16; 6 −449 699] | two's-complement u16: [385 −108 −21; −126 333 49; −39 −402 697] = the PQBin manual CCM awb+0x2DC | [584 −88 −240; −153 392 17; 8 −454 702] | in night the text shows the manual CCM, not the BE one (4.2.3) |
| AE sys_gain / again / isp_dgain(×256) / iso | 2626 / 2624 / 256 / 256 | 1040 / 1024 / 260 / 101 | 2513 / 2496 / 257 / 245 | |
| AE int_time / exp_value | 49888 / 368532 | 16644 / 48683 | 49888 / 352607 | |
| AE ori_avg / ae_target / error | 14175–14491 / 14336 (=56·256) / −93…−398 | 4723–4749 / 5120 (=20·256) / −2…16 | 14470–14478 / 14336 / −348…−356 | |
| CSC saturation | 36 | 0 | 36 | no BE word holds 36 (4.2.5) |
| DGN wb_gain_r / wb_gain_b | 7472 / 8528 | 4864 / 9168 | 7408 / 8592 | = BE 0x374/0x378 |
| DGN isp_dgain_r/gr/gb/b | 4096 | 4160 | 4112 | = BE 0x20ac… (= 16 × AE isp_dgain) |
| ELSC r/g/b_max, coef0…5 (3 rows) | 42/81/40, row R −50 112 20 −53 73 1 | 49/79/30, row R −59 133 23 −62 87 1 | 42/81/39 | = BE 0x30c… |
| AAC af_wina/af_winb width × height | 2304 × 1728 | **2016 × 1280** | 2304 × 1728 | not in the BE buffer |

Static in all 18 mmzdump texts and the 6 umap pages **[V]**:
- AE: speed 128, black/white delay 8/0, anti_flick 1, slow_mode 1, vmax 2250, route nodes (30 µs, 1×) →
  (49911 µs, 1×) → (49911 µs, again 16128 = 15.75×) → (49911 µs, again 15.75×, ISP dgain 5116 = 4.996×). The last
  node is 78.7× in total, not "63×".
- BLC 128 × 4; AAC zones 8 × 12 of 192 × 216; AWB window 2304 × 1728.
- CSC enable 1, hue 0, luma 50, contrast 0, BT601, "limited".
- DPC on (dynamic_str 120); crosstalk off; dehaze off; HLC 1023/1023.
- LCAC on (strength 32); anti-false-colour on (16/255); CA on (all 4 sub-enables).
- DRC on, HIST_DEFINE, AUTO, curve_weight 12, dark/bright ratios and weights 11/11, 8 10 12, 0 0 8.
- ELSC strength 48; GAMMA, SHARPEN, STNR enabled.

AE rules that reproduce the text in all 13 settled samples (A1, A2, B2, C2 and B1 s2) **[D]**:

```
again_x1024     = largest MIS4001 table entry <= sys_gain        (2626 -> 2624, 2513 -> 2496, 1040 -> 1024)
isp_dgain_x256  = floor(256 * sys_gain / again_x1024)            (256, 257, 260, 256)
DGN isp_dgain   = 16 * isp_dgain_x256                            (4096, 4112, 4160)
iso             = floor(100 * sys_gain / 1024)                   (256, 245, 101, 100)
ae_target       = 256 * round(PQBin day compensation, linear in ISO)   (ISO 245/256 -> 56 -> 14336)
                  night: 256 * 20 = 5120
```

The AF windows at night (2016 × 1280) are the PQBin night file's isp+0x108/+0x11C pairs (2047 × 1295) aligned
down to 32 × 16 **[I]**. That resolves ISP_NIGHT_SPEC open item 5 as "AF statistics windows". No BE word changes
to 2016/2015 or 1280/1279 at night **[V]**. The only 1280 is the static 0x500 at BE+0x0000, the same in day and
night. So they do not matter for us (fixed-focus lens).

---

## 4. The BE register buffer (`isp_be_buff`, 5 × 0x2400)

### 4.1 Slots, counters, queue

- The 5 slots hold the last 5 frames the app wrote. BE+0x1858 is the frame number, which goes up by 1 per slot, so
  the slots are always 5 consecutive frames (18/18). BE+0x2120 = frame + 1 in all 90 slots **[V]**.
  FE+0x08 = the newest slot's frame number (18/18) **[V]**. Between samples 0.7 s apart the counter moves 14–15
  frames (20 fps) **[V]**.
- In the settled samples (A1, A2, B2, C2) the 5 slots are identical except 0x1858 and 0x2120 (12/12) **[V]**. This
  confirms the orchestrator's observation. While AE or AWB moves (B1, C1 s0/s1), the AE/AWB fields differ from
  slot to slot (`be_slot_variation.csv`) **[V]**.
- The kernel's own view (`/proc/umap/isp` ALG INFO) **[V]**:
  - `isp_be_buff` node_num 5, cur_busy 2–3, min_free 3;
  - `be_attr` 5 × 0x40;
  - `fe_format_cnt` 0, so the FE statistics are never formatted.
- Zero areas in all 90 slots **[V]**:
  - 0x0574–0x08bf (the gap between windows 1 and 2, as ISP_NIGHT_SPEC 3.4 says);
  - 0x1758+4 … 0x1857;
  - unused sync records 6…63 (0x196c–0x20ab);
  - 0x232c–0x23ff.

  The non-zero bytes outside the 7 DMA windows are only the known kernel areas (0x1858 attr, 0x1898 sync,
  0x20ac gains, AE copies, LUT), plus one unknown word 0x1758 = 1 **[V]**.

### 4.2 Register map

The full table with all 80 entries is `isp/be_field_map.csv`. Day = A2, night = B2.

| BE offset | Register | Field | Encoding | Day | Night | Tag |
|---|---|---|---|---|---|---|
| 0x0000 | 0x30101110 | ? | u32 | 0x500 | same | [U] |
| 0x0004 | 0x30101114 | black level R/Gr/Gb/B | 4 × u16 (12 bit) | 128 ×4 | same | [I] (= text BLC) |
| 0x0040 | 0x30101150 | ? (second black level?) | 3 × u16 | 128 ×3 | same | [U] |
| 0x00e4 | 0x30102000 | statistics window | u32 bit31 en \| W−1; u32 H−1 | 0x800008ff, 0x6bf | same | [I] |
| 0x00ec–0x014b | 0x30102008 | statistics configuration (white-point regions?) | static block | | same | [U] |
| 0x014c | 0x30102068 | statistics luma weights | 3 × u32 | 77, 150, 29 (BT.601 ×256) | same | [I] |
| 0x01b8–0x021b | 0x301020d4 | statistics result registers (groups A/B/C) | written as 0 | 0 | 0 | [D] |
| 0x030c/0x031c/0x032c | 0x30102228 | **ELSC coefficients** R/G/B | per channel 16 B (4.2.2) | 4277 K set | 3204 K set | [V] |
| 0x033c | 0x30102258 | **ELSC r/g/b_max** | u16 r, u16 g, u16 b (0x340) | 42, 81, 40 | 49, 79, 30 | [V] |
| 0x0374 | 0x30102290 | **WB gains** | u32 R<<16\|Gr, u32 B<<16\|Gb; u16, 4096 = 1.0 | R 7472, B 8528 | R 4864, B 9168 | [V] |
| 0x0384 | 0x301022a0 | DGN enable | u32 | 1 | 1 | [I] |
| 0x038c | 0x301022a8 | **ISP digital gain** | 2 × u32 of 2 u16, 4096 = 1.0 | 4096 ×4 | 4160 ×4 | [V] (kernel-patched, 4.2.1) |
| 0x03a0–0x03bb | 0x301022bc | geometry (2304/1728, W−1/H−1, 0x0fc8d8c0, 0x001d964d) | 7 × u32 | | same | [U] |
| 0x04e4–0x0573 | 0x30102400 | **ELSC derived terms** | formulas 4.2.2 | | | [V] |
| 0x08c0 | 0x3010334c | **chroma gain pair** | u8 at +2, +3 | 100, 100 | 0, 0 | [I] (4.2.5) |
| 0x0e7c, 0x0e8c, 0x0e90 | 0x30103908… | kernel: bit0 \| bit8; W−1; H−1 | u32 | 0x101, 0x8ff, 0x6bf | same | [V] |
| 0x1174 | 0x30103c00 | **DRC tone curve** | 64 × u16, 10-bit out | identity 16·i | shadow lift | [V] values, [I] name |
| 0x11f4 | 0x30103c80 | DRC parameters | 6 × u16 | 3073 0 0 754 4505 5633 | same | [U] |
| 0x1474 | 0x30103f00 | **CCM enable** | bit 31 | 1 | 0 | [V] |
| 0x1480 | 0x30103f0c | **CCM** | 9 × s12, 512 = 1.0, order c00 c01 c10 c02 c11 c12 c20 c21 c22 | [1160 −178 −470; −300 780 32; 12 −898 1398] | auto CCM, unused | [V] |
| 0x1492 | 0x30103f1e | **CSC RGB→YUV** | 9 × s12, 512 = 1.0, order Y_B Y_R Y_G U_R U_G U_B V_R V_G V_B | 58 153 301 −87 −169 256 256 −215 −41 | same | [V] values, [D] order |
| 0x14a6/0x14aa/0x14ae | 0x30103f32… | CSC offsets Y/U/V | u16 | 0, 0x800, 0x800 | same | [I] |
| 0x14b4, 0x14b8 | 0x30104448 | ? (day/night dependent) | u32; u32 (0x18ff<<16 \| same) | 0x3648 | 0x283f | [U] |
| 0x14bc, 0x14c0 | 0x30104450 | result registers (source of stat+0x16b8) | 0 | 0 | 0 | [D] |
| 0x14c4–0x1537, 0x153c, 0x1544–0x155f | 0x30106000 | window 4 static block (NR/sharpen?) | | | same | [U] |
| 0x153a, 0x1542 & 0xfff | 0x30106076 | ISO-dependent value | u16 | 672 (ISO 256) | 700 (ISO 100); C: 678 (ISO 245) | [I] |
| 0x15fc / 0x163c | 0x30107040 / 0x30107080 | two 56-byte banks (equal except the u8 at +0x33) | | | | [V] |
| 0x160a, 0x161b (+0x40) | 0x3010704e | ISO-dependent value | u16, u8 | 92 | 96 | [I] PQBin isp+0x1AD64 or +0x1AD84 per-ISO table |
| 0x161c bit16 (+0x40) | 0x30107060 | ? | bit | A: 1 | 0; C: 0 | [U] |
| 0x162f / 0x166f | 0x30107073 / 0x301070b3 | ? | u8 | A: 2 / 5 | 1 / 4; C: 1 / 4 | [U] |
| 0x1674–0x1757 | 0x30108000 | window 6 static (three tables of 0x40) | | | same | [U] |
| 0x1758 | – | ? | u32 | 1 | 1 | [U] |
| 0x1858 | – | **frame number**; start of the 64-byte statistics attribute | u32 | | | [V] |
| 0x1860 / 0x1864 | – | zone rows/cols; zone width/height | 2 × u16 each | 8, 12; 192, 216 | same | [V] (= text AAC) |
| 0x1868 | – | zone grid y[9], x[13] (+ status) | u16 | 0…1728 / 0…2304 | same | [V] (= stat+0x1620) |
| 0x1898 | – | sync valid | u32 | 1 | 1 | [V] |
| 0x189c | – | sync header: bus, dev, delay_max, reg_num | 4 × u32 | 0, 0, 3, 6 | same | [V] |
| 0x18ac + 32·i | – | **sensor records** 0x3101, 0x3100, 0x4007, 0x3102, 0x401D, 0x4003 | 8 × u32 each, data at +0x18 | section 5 | | [V] |
| 0x20ac–0x20bb | – | **sync ISP gains** (sync block +0x814…+0x820) | 4 × u32 (u16, 4096 = 1.0) | 4096 | 4160 | [V] |
| 0x20c8 / 0x20cc / 0x20dc / 0x20f4 / 0x20f8 | – | AE copies: ISO, int_time µs, ISP dgain, again, dgain | u32 | 256, 49888, 4096, 2624, 1024 | 101, 16644, 4160, 1024, 1024 | [V] |
| 0x210c, 0x2114 | – | ? | u32 | 1, 1 | same | [U] |
| 0x2120 | – | frame + 1 | u32 | | | [V] |
| 0x2124 / 0x2128 | – | **gamma enable / LUT** | u32 / 257 × u16 (12 bit) | 1 / day curve | 1 / night curve | [V] |

#### 4.2.1 WB gains and ISP digital gain

- **0x374/0x378** = the four WB gains as u16, 4096 = 1.0: word 0x374 = R<<16 | Gr, word 0x378 = B<<16 | Gb. They
  equal text DGN wb_gain_r/gr/gb/b in all 12 settled samples **[V]**. The AWB gains of the AWB section (×256) × 16
  give the same numbers **[V]**.
- **0x38c/0x390** = the ISP digital gain for 4 channels, the same number 4 times. It equals text DGN
  isp_dgain_* = 16 × AE isp_dgain, 12/12 **[V]**. The channel order (R<<16 | Gr, B<<16 | Gb, as for WB) is **[I]**,
  because all four are always equal. ISP_NIGHT_SPEC 3.4 thought these words held "WB × ISP digital gain". The WB
  gains are separate.
- **The kernel patch, seen in the data.** In the two newest slots of a sample, 0x38c/0x390 = the app's own value,
  which is the same as 0x20ac of that slot. In older (already DMA-ed) slots it is the value of 0x20ac **two frames
  earlier** **[D]**. In B1 s0, frames 4390/4391 carry 0x1000 while their own 0x20ac is 0x1010 and frame 4389 has
  0x1000. In B1 s1, the already DMA-ed frame 4405 carries 0x1010 = frame 4403's 0x20ac, while frame 4404 had
0x1000. A one-frame delay contradicts both.
  `sync_records.csv` column `038c_differs_from_20ac`.

#### 4.2.2 ELSC (lens shading) — coefficients and derived block

Per channel c (0 = R, 1 = G, 2 = B), base 0x30c + 0x10·c **[V]** (12/12 settled samples equal the text):

```
+0x0  bits 0..22  coef0 (two's complement, 23 bit)
+0x4  u16 coef1,  +0x6 u16 coef4
+0x8  bits 0..22  coef3 (two's complement, 23 bit), +0xB u8 coef2
+0xC  u32 coef5 (1 in day and B2, 0 in B1)
0x33c u16 r_max, 0x33e u16 g_max, 0x340 u16 b_max
```

The block 0x4e4–0x573 is computed from these. All of these hold in all 90 slots, settling ones included **[V]**:

```
0x4e4 + 8c = 16*coef0     0x4e8 + 8c = 127
0x4fc + 4c = -4*coef0     0x508 + 4c = -4*coef1   (21-bit two's complement)
0x514 + 8c = 16*coef3     0x518 + 8c = 127
0x52c + 4c = -4*coef3     0x538 + 4c = -4*coef4   (21-bit two's complement)
0x544 + 8c = 16*coef5     0x548 + 8c = 0
0x55c..0x570 (6 words) = 0x7ffffffc if coef5 != 0 else 0
```

So the whole ELSC state is the 18 coefficients plus r/g/b_max. They follow the AWB colour temperature (text ELSC
ct = co_temp) **[V]**. Four CT sets were captured: 4277 K (A), 4244–4252 K (C), 3204 K (B2) and 2953/2828 K (B1). In
B1 (bright IR scene) coef5 = 0, the 0x544… terms and the six 0x7ffffffc words are 0, and r/g/b_max are 3–4 × the
day values (158/172/148). What coef5 switches is **[U]**. coef2 is stored but appears in no derived term **[V]**.

#### 4.2.3 CCM (0x1474, 0x1480) — the element-order question

- Encoding: 9 × u16 at 0x1480…0x1491, of which only the low 12 bits are used (two's complement, 512 = 1.0) **[V]**.
  Memory order `c00, c01, c10, c02, c11, c12, c20, c21, c22`, with cRC named as in the status text.
- Checks **[V]**:
  - BE = 2 × text in all 9 settled day samples (A1, A2: [580 −89 −235; −150 390 16; 6 −449 699]; C2:
    [584 −88 −240; −153 392 17; 8 −454 702]). With the straight order (c02 as the 3rd element): 0/9.
  - In this order the three rows sum to 512 in all 90 slots, including all 30 night slots, where the BE CCM
    ([576 −90 −230; −151 393 14; 7 −453 702]) is not the matrix the text prints. In the straight order: 0/90.
  - The output of the mostly white ceiling scene is neutral (whole-image VGS RGBX mean R 129.4 / G 127.8 /
    B 128.6). The straight-order reading (row gains 1.33/0.67/1.0) could not give that.
  - A per-zone chroma model (zone stats → WB → CCM → gamma → CSC vs NV12 U/V) correlates better with the
    confirmed order: corr U/V 0.89/0.98 vs 0.83/0.92 in A. That is only supporting evidence, because the ELSC is
    not modelled **[D]**.
- **Bit 31 of 0x1474 = CCM enable.** It equals text `ccm_en` in 18/18 samples: 1 in day, 0 in forced night **[V]**.
- In night the text prints the **manual** CCM [385 −108 −21; −126 333 49; −39 −402 697] (= PQBin awb+0x2DC) in
  two's complement (6/6). The BE meanwhile holds an auto CCM with the enable bit cleared. The day text prints
  sign-magnitude u16 (bit 15 = sign) **[V]**.
- The day CCM is not the PQBin CCM table at the text CT. A saturation matrix with s ≈ 2 (= sat 255/128) applied to
  the table fits only to ±45/256. The CCM-from-CT law is **[U]**.

#### 4.2.4 CSC (0x1492–0x14af)

- 9 × s12 (×512): 58, 153, 301, −87, −169, 256, 256, −215, −41. That is BT.601 full range: Y 0.299/0.587/0.114,
  Cb −0.169/−0.331/0.5, Cr 0.5/−0.419/−0.081. It is identical in all 90 slots, day and night **[V]**.
- Element order: is the first element (58) Y's B coefficient (memory `Y_B, Y_R, Y_G, U_R…`) or Y's R coefficient?
  Zone stats → WB → CCM → gamma → Y, compared with the NV12 zone means over 83/84 unclipped zones, gives a ratio
  spread of 0.043 / 0.041 for `Y_B` first against 0.196 / 0.167 for `Y_R` first (A / C). The colour slope is
  0.03 against 0.3, so it is `Y_B` first **[D]** (`checks.json` csc_model). The U/V rows read the same either way.
- Offsets: Y 0 (0x14a6), U and V 0x800 = 128 in 12 bit (0x14aa, 0x14ae) **[I]**. The output is full range (day Y
  10…255) although the text says `range limited` **[V]**.
- VGS cross-check: the RGBX image equals the BT.601 full-range inverse of a VB buffer read as NV12 with R,G,B,X
  byte order. Mean abs error 0.76 (A) / 0.46 (C) per channel. NV21+BGRX gives 2.47, the other combinations 9–11
  **[V]**. This confirms the orchestrator's NV12 / RGBX findings with a residual about 6× smaller than theirs.

#### 4.2.5 Night grey: chroma gain pair (0x8c0)

The word 0x8c0, the first word of window 2 (register 0x3010334c), is 0x64640000 in day (bytes 100, 100 at
+2/+3) and 0 in forced night. It equals 100 in every sample with sat_type 0 and 0 with sat_type 1 (18/18) **[V]**.
In every night NV12 pixel U = V = 128 (5/5 buffers) **[V]**. Because the CSC is unchanged, this pair is the only
changed field that can zero the chroma. It is the chroma (saturation) gain **[I]**. Whether 100 = 64 + CSC
saturation 36 is a guess to test **[I]**.

#### 4.2.6 DRC curve (0x1174) and its histogram

- 64 × u16, 10-bit output **[V]**:
  - identity (16·i) in all 60 day slots;
  - forced night B2: 0 23 46 69 91 114 … 338 356 373 387 400 … 800 816 … 1008. That is a 1.44× shadow lift
    merging into identity from node 50 (800);
  - B1 (bright IR scene at 2.7 ms): 0 57 111 162 211 … 590 597 603 …, a 3.5× shadow lift. It changes frame to
    frame.
- stat+0x16c0 is a 64-bin histogram (24-bit counters, the ×16 weighting of section 7). Its overflow count is at
  stat+0x17c0: Σ bins + overflow = 16·W·H in 31/36 halves, and the 5 misses have a bin stuck at 16777215 **[V]**.
  The matching sizes (64 bins → 64 nodes) and the text `DRC tm_type HIST_DEFINE, op AUTO` make it the DRC's input
  **[I]**. The law that turns histogram and weights into the curve is **[U]**. `drc_hist_and_curve.csv` has both
  for every half.

#### 4.2.7 Gamma (0x2124/0x2128)

0x2124 = 1 and 0x2128 = 257 × u16 = `gamma_day_night.csv` at nodes 0, 4, …, 1024: 60/60 day slots and 30/30 night
slots, exact **[V]**. Day starts 0 206 314 396 465 …, night 0 58 115 …; both end at 4095. This confirms ISP_NIGHT_SPEC
3.4/10.1, where it was [I].

#### 4.2.8 ISO-dependent tuning words

| Word | A (ISO 256) | C (ISO 245) | B (ISO 100/101) |
|---|---|---|---|
| 0x153a and 0x1542 & 0xfff (0x1542 bit 15 = 1) | 672 | 678 | 700 |
| 0x160a, 0x161b, 0x164a, 0x165b | 92 | 92 | 96 |
| 0x161c, 0x165c bit 16 | 1 | 0 | 0 |
| u8 0x162f / 0x166f | 2 / 5 | 1 / 4 | 1 / 4 |

- 92/96 fits the PQBin per-ISO pair (isp+0x1AD64 and its copy at +0x1AE74; day 96 96 80 …) interpolated linearly
  in ISO: ISO 256 → 91.5 → 92, ISO 245 → 92.4 → 92, ISO 100 → 96 **[I]**. Window 5 has two banks, matching the
  PQBin's two copies. isp+0x1AD84 (96 96 80 64 …) gives the same three numbers, so the two tables cannot be told
  apart from these samples.
- The bits at 0x161c and the u8 pair differ between A and C (ISO 256 vs 245) but are equal in B and C. That points
  to a threshold between ISO 245 and 256, or a history effect **[U]**.

#### 4.2.9 Statistics attribute and the AE copies

- The attribute at 0x1858–0x1897 holds:
  - +0 the frame number;
  - +8/+10 rows 8 / cols 12;
  - +0xc/+0xe zone width 192 / height 216 (new);
  - +0x10 the grid: y 0…1728 in steps of 216, x 0…2304 in steps of 192, status 0. The kernel copies it to
    stat+0x1620.

  All **[V]**.
- 0x20c8 ISO, 0x20cc int_time µs, 0x20dc ISP dgain, 0x20f4 again, 0x20f8 dgain (1024) equal the text in all
  settled samples **[V]**. 0x20cc = trunc(lines × 22.222 µs) ±1 in all 90 slots **[V]**. The kernel reads
  them (corrected 2026-11-29: `hal_isp_alg_get_frame_info` copies 0x20c8…0x211f for VI / VPSS) **[D]**. They lie past
  the 0x830-byte sync block (0x1898 + 0x830 = 0x20c8) **[D]**.

### 4.3 Day (A) vs forced night (B) vs auto-day (C): every changed word

`be_diff_ABC.csv` lists all 239 words. Grouped **[V]** (interpretation tags as in 4.2):

| BE range | Field | A → B (night) | A → C (auto-day after night) | Settling (B1 / C1) |
|---|---|---|---|---|
| 0x030c–0x0343 | ELSC coefficients and max | 4277 K set → 3204 K set | small CT step (4277 → 4244) | per frame |
| 0x0374–0x037b | WB gains | R 7472 → 4864, B 8528 → 9168 | R 7408, B 8592 | per frame |
| 0x038c–0x0393 | ISP dgain | 4096 → 4160 | 4112 | per frame (2-frame-late patch) |
| 0x04e4–0x0573 | ELSC derived | follows the coefficients; 0x544…/0x55c… go to 0 in B1 | follows | per frame |
| 0x08c0 | chroma gain pair | 100/100 → 0/0 | 100/100 | – |
| 0x1174–0x11f3 | DRC curve | identity → shadow lift | identity | per frame in B1 |
| 0x1474 | CCM enable | 1 → 0 | 1 | – |
| 0x1480–0x1491 | CCM | day → auto CCM (unused) | 4244 K CCM | per frame in C1 |
| 0x14b4–0x14bb | w3 word | 0x3648 → 0x283f | 0x3648 | – |
| 0x1538, 0x1540 | ISO word | 672 → 700 | 678 | – |
| 0x1608–0x162f, 0x1648–0x166f | ISO words, bank 0/1 | 92 → 96; bit16 1 → 0; u8 2/5 → 1/4 | 92; bit16 0; u8 1/4 | – |
| 0x18ac–0x1967 | sensor records | 2245 lines, code 41 → 749 lines, code 0 (0x4007 0xc4 → 0x78, 0x401d a7 → a0, 0x4003 0a → 0b) | code 41 → 39 | update flags, data per frame |
| 0x20ac–0x20bb, 0x20dc | sync ISP gains | 4096 → 4160 | 4112 | per frame |
| 0x20c8, 0x20cc, 0x20f4 | AE copies | ISO 256 → 101, 49888 → 16644 µs, 2624 → 1024 | ISO 245, again 2496 | per frame |
| 0x2128–0x2329 | gamma LUT | day → night curve | day | – |

Nothing else changes: CSC, BLC, statistics configuration, the window 4/5/6 static blocks, the stat attribute (apart
from its frame number) and the sync header are identical in all 90 slots **[V]**. The PQBin day/night difference at
isp+0xC58 (12800, 9216 → 12800, 0) has no matching BE word: no BE u16 equals 9216 or 12800 **[V]**. Its role stays
**[U]**.

---

## 5. Sensor sync block vs the AE text and the MIS4001 formulas

Header at 0x1898: valid 1, bus type 0 (I2C), i2c dev 0, cfg_to_valid_delay_max 3, reg_num 6 **[V]**. Each record
is **eight u32 words** (not u8 fields): update, delay_frame_num 2, cfg_pos 0, dev_addr 0x60, reg_addr, addr_bytes
2, data, data_bytes 1 **[V]** (90/90). The register order is 0x3101, 0x3100, 0x4007, 0x3102, 0x401D, 0x4003.

| Sample | 0x3101/0x3100 → lines | µs = lines × 22.222 | BE 0x20cc | text int_time | 0x4007 | 0x3102 code → gain | BE 0x20f4 / text again | 0x401D / 0x4003 |
|---|---|---|---|---|---|---|---|---|
| A, C | 0xc5/0x08 → 2245 | 49888.9 | 49888 | 49888 | 0xc4 (> VTS − 200) | A 41 → 2624 (2.5625×); C 39 → 2496 | 2624 / 2624; 2496 / 2496 | 0xa7 / 0x0a (code > 31) |
| B2 | 0xed/0x02 → 749 | 16644.4 | 16644 | 16644 | 0x78 (200 < 749 < 2050) | 0 → 1024 | 1024 / 1024 | 0xa0 / 0x0b |
| B1 s2 | 0x78/0x00 → 120 | 2666.7 | 2666 | 2666 | 0xc4 (< 200) | 0 → 1024 | 1024 | 0xa0 / 0x0b |

All rules of ISP_NIGHT_SPEC 6.2/6.3 hold in 90/90 slots **[V]**: lines → µs, the gain table, 0x4007, 0x401D/0x4003.
The update flag is 1 exactly on the records whose data differs from the previous frame (72/72 frame pairs) **[V]**.
A slot written as-is with all flags 0 therefore does not touch the sensor **[D]**.

**AE dynamics in B1** (per frame, `sync_records.csv`) **[V]**. 18 s after the forced night, exposure steps down
1–4 lines per frame, with only 0x3101 flagged:
- 163 → 159 → 156 → 153 → 150 (frames 4389–4393);
- 127 → 126 → 124 → 123 → 122 (4403–4407);
- 120 held (4417–4421).

The ISP dgain dithers between 4096 and 4112. This happened while `ori_avg` was far below the night target 5120
(text 950/1211, histogram mean 1171–1587) and the text error turned negative (−392). The top histogram
word was 63k–182k (0.1–0.3 % of the ×16-weighted pixels clipped; B2 has 0). The reading "the night AE first
removes clipping and approaches the target only afterwards" was wrong (corrected 2026-11-29): its weighted measure
(7.2) was above the target, 25.5 and 22.2 against 20, so it darkened towards it, and at 20.3 it held.

---

## 6. FE buffer and FE statistics

- `isp_fe_buff` (0x100) **[V]**:
  - +0x08 the frame number (= the newest BE slot);
  - +0x12 u16 20 (fps **[I]**);
  - +0x14 3013 (= HTS 0x0bc5, ISP_NIGHT_SPEC 6.1);
  - +0x18 2250 (= VTS, text vmax);
  - everything else 0.

  It is the same in all 18 samples apart from the frame number. The FE register path is a stub (ISP_NIGHT_SPEC
  3.1), so this is bookkeeping.
- `isp_fe_stat` (8 B) = 8 × 0xff in every sample, and the kernel's `fe_format_cnt` is 0 **[V]**: there are no FE
  statistics.

---

## 7. Statistics buffer (`isp_be_stat`, 2 × 0x17c8)

### 7.1 Layout check (ISP_NIGHT_SPEC 3.5)

| Offset | Spec claim | run3 data | Tag |
|---|---|---|---|
| 0x0000 | u64 frame counter | **always 0** (36/36 halves) | [V] correction |
| 0x0008/0x000a | rows/cols | 8 / 12 (36/36) | [V] |
| 0x000c | zones [8][12] × 4 u32, byte × 256, c3 = c1, "probably R, G, B" | low byte 0 and c3 = c1 in 36/36. c0/c1/c2 = R/G/B: with the vendor WB the means agree within 1–4 % (A1: R × 1.824 = 17837, G 17120, B × 2.082 = 17316); with R and B swapped they would be +19 % / −11 % off | [V] / [D] |
| 0x060c | 4 averages | = floor(Σ zones / 96) (36/36) | [V] |
| 0x061c | hist[1024], bins at 4·i, hist[1023] = SRAM word 0x400 | non-zero only at 4·i and 1023. **Σ = 16 × 2304 × 1728 = 63,700,992** (34/36; the 2 misses are C2 s0/s1 half 0, −21228/+484, whose 64-bin totals are exact: torn copies **[I]**) | [V] |
| 0x1620 | grid info 46 B | = BE+0x1868 | [V] |
| 0x1650 | group A 6 × u64; +0x1650/58/60 = R/G/B sums | exact (7.3). **Words 0–2 are not conditioned by count A**: B2 half 1 has cntA = 0 and sums of 5.7·10⁸. ÷ 1,990,656 (= W·H/2) they give 12-bit means close to the zone means (A1: 627/1086/534 vs 611/1070/520) | [V] / [D] |
| 0x1680, 0x169c, 0x16b4 | counts A, B, C | day: A = B ≈ 1.87–1.94 M, C ≈ 1.96–1.98 M. Night B2: A = B = 0–1, C ≈ 9.1–9.3 k | [V] |
| 0x16b8 | 4 × u16 | day 13–25 / 4–10 / 425–830 / 141–320; B1 35–52 / 22–37 / 1124–1692 / 717–1191; B2 0 | [V] values, [U] meaning |
| 0x16c0 | 256 B | **64 × u32 histogram, 24-bit saturating** (4.2.6) | [V] |
| 0x17c0 | 24-bit value | **the 64-bin histogram's overflow count** (Σ bins + 0x17c0 = 16·W·H) | [V] |

### 7.2 AE luma

*Correction (2026-11-29, review of the code changes): `ori_avg` below is the [DN] luma and the status text's figure. The
vendor's AE regulates the histogram mean weighted by w[j>>4] = trunc(4 + A·(i/64)^(s/128)) (i = j>>4; s, A = PQBin
hist_ratio_slope / max_hist_offset at the ISO; stock app 0x523b90, 0x5269dc) **[D]**. It equals ae_target − error of the
text within 0.2 % in 24/24 steady halves **[V]**; in B1 it was 25.5 → 22.2 → 20.3 against the target 20. So B1 (section 5)
is not "clipping first, target later": the AE was going to its target. The targets 56 and 20 are on this weighted
scale, not on `ori_avg`.*

`ori_avg` (text) = 64·Σ_j j·h[j] / Σ_j h[j] over the 1024 words (j = word index). It is within 0.5 % in all 24
settled halves; the text is up to 1.5 s older, and A1 gives 14167–14182 vs 14175 **[V]**. The zone means do not give
it: zone (R+2G+B)/4 = 13084 and zone BT.601 Y = 13921 in A1 vs ori 14175. So ISP_NIGHT_SPEC 7.3 step 1 ("Y = mean of
the zones") is not the vendor's measure **[V]**.
The statistics luma weights are probably 77/150/29 (BE 0x14c) **[I]**.

### 7.3 The [DN] ticks reproduced

For all 12 auto-mode samples (A1, A2, C1, C2 × 3) exactly one half gives R/G/B_mean = groupA[0..2] / (first non-zero
of cntC, cntB, cntA) equal to a logged [DN] line to two decimals **[V]**:

| Sample / half | [DN] line (local) | R_mean / G_mean / B_mean | RG / BG / diff | Y_mean | avg_luma vs floor(hist mean/256) |
|---|---|---|---|---|---|
| A1 s0 h1 | 08:15:25.458 | 635.93 / 1101.59 / 541.87 | 0.58 / 0.49 / 0.09 | 759.80 | 55 / 55.35 |
| A2 s0 h1 | 08:17:14.158 | 645.43 / 1120.10 / 551.49 | 0.58 / 0.49 / 0.08 | 772.34 | 56 / 56.58 |
| C1 s0 h0 | 08:20:36.557 | 640.70 / 1105.38 / 526.61 | 0.58 / 0.48 / 0.10 | 757.56 | 55 / 55.91 |
| C2 s0 h0 | 08:22:30.958 | 635.02 / 1122.91 / 541.55 | 0.57 / 0.48 / 0.08 | 766.49 | 56 / 56.56 |

The other 8 matches are in `checks.json`. In all 12: avg_luma = floor(hist mean / 256), RG/BG from the unrounded
ratios, Y_mean = (R+G+B)/3 **[V]**. Each matching [DN] line was logged less than 0.1 s before the dump.

Consequences:
- The [DN] "means" are whole-frame sums divided by a conditioned count. In daylight the count is ≈ the whole frame,
  so they are means. Under IR the count collapses (B2 cntC ≈ 9 k), and the logged "means" of 60,000+ are not means:
  only RG/BG are meaningful there **[V]**. A vendor-free day/night decision must use the ratios, as the vendor does.
- Lit room through the IR filter: RG 0.57–0.58, BG 0.48–0.49 (raw, pre-WB). With the WB gains that gives 1.05/1.02,
  i.e. neutral. Forced night with lamp + IR: RG 0.91–0.92, BG 0.75–0.76 **[V]**.

### 7.4 What a vendor-free AE/AWB/DN needs from the statistics

- AE: the weighted histogram mean of 7.2 (target 56·256 day at ISO ~250, 20·256 night); the weights are the highlight
  term. Day/night luma: 64·Σ j·h[j]/Σh.
- AWB: zone R/G/B (pre-WB, c0..c2) or the group sums.
- Day/night: groupA[0..2] ratios.

All **[V]** as measurement definitions. The vendor's weighting and AWB white-point logic stay **[U]**.

---

## 8. Checks of ISP_NIGHT_SPEC and of the facts handed over by the orchestrator

| Claim | Result | Tag |
|---|---|---|
| 3.4: 7 DMA windows; 0x0574–0x08bf not DMA-ed | gap is zero in 90/90 slots; all non-zero data outside the windows is in the kernel areas (+ 0x1758) | [V] consistent |
| 3.4: 0xe7c bit0 / bits 8..11, 0xe8c/0xe90 = W−1/H−1 | 0x101, 0x8ff, 0x6bf | [V] |
| 3.4: 0x38c/0x390 "most likely WB × ISP digital gain" | **ISP digital gain only**; WB is at 0x374/0x378 | [V] correction |
| 3.4: 0x1858 attr: +8 rows, +10 cols, +0x10 grid | yes, plus +0 frame number and +0xc zone w/h | [V] |
| 3.4: regs_info with u8 fields | in the BE every field is a u32 (32-byte records) | [V] correction |
| 3.4: 0x20ac… = sync +0x814…+0x820 → 0x38c/0x390 | yes, values = ISP dgain; delay 2 frames | [V]/[D] |
| 3.4/10.1: 0x2124/0x2128 "most likely gamma" | exact PQBin gamma at every 4th node, day/night | [V] |
| 3.4: "no offset inside the windows is verified" | WB, ISP dgain, ELSC, CCM + enable, CSC, DRC, chroma pair, statistics window/grid now located | [V]/[I] |
| 3.5: stat+0 u64 frame counter | always 0 | [V] correction |
| 3.5: zones R, G, B probably | R, G, B by WB neutrality | [D] |
| 3.5: +0x16c0 256 B, +0x17c0 24-bit value | 64-bin histogram + its overflow count | [V] |
| 3.5/9.1: DN = groupA sums / first non-zero count C, B, A | 12/12 exact; Y_mean = (R+G+B)/3 | [V] |
| 3.5: sums are raw, pre-WB | yes (RG 0.58 × 1.82 ≈ 1) | [V] |
| 4.2: CCM flag 0 at night → CCM off | BE bit 31 of 0x1474 = 0 | [V] |
| 6.2: update = 1 only on changed records | 72/72 | [V] |
| 6.2/6.3: register rules, gain table | 90/90 | [V] |
| 7.1: route ends at 63× | text route ends at 15.75× again × 4.996× ISP dgain = 78.7×. RUN3_TRACE.md also shows OPEN_PIPE +0xac is padding, not a gain | [V] correction |
| 7.3: AE measure = zone mean | the vendor uses the weighted histogram mean (7.2) | [V] correction |
| 8.2/8.3: WB into "the DGN block via the sync block", night grey via CCM rows or CSC | WB at 0x374/0x378 directly; night = CCM off + chroma pair 0, CSC unchanged | [V]/[I] |
| 9.1: night → day after 40 ticks of BG < 0.8 | seen: 08:20:04.958 → 08:20:08.859 | [V] |
| 12.2/12.4/12.5 open items | gamma: done; zone order: R,G,B [D]; isp+0x108/0x11C = AF windows [I] | |
| Orchestrator: RGBX order R,G,B,X with X = 0 | yes: X = 0 in every pixel, R,G,B best (MAE 0.46–0.76 vs ≥ 9.3 for BGRX) | [V] |
| Orchestrator: VPSS fmt 0 = NV12 | yes (2.47 for NV21+BGRX, ≥ 10.4 for NV21+RGBX) | [V] |
| Orchestrator: +0x374 WB, +0x384 = 1, +0x38c ISP dgain | yes; 0x384 meaning [I]; 0x38c is kernel-patched 2 frames late | [V] |
| Orchestrator: CCM order with elements 2/3 swapped, check with night/other | holds for A, C (9/9) and for the night BE CCM by row sums (90/90) | [V] |
| Orchestrator: +0x20cc int_time, +0x20f4 again | yes, plus 0x20c8 ISO, 0x20dc ISP dgain, 0x20f8 dgain | [V] |
| Orchestrator: steady slots differ only at +0x1858/+0x2120 | 12/12 settled samples; not while AE/AWB move | [V] |

The NPU dump (`npu_A_litday.mmz`) and the frame contents beyond the numbers above are outside this ISP analysis
(see RUN3_NPU_UMAP.md).

---

## 9. Replay assets (`isp/replay/`)

| File | Source | State | sha256 |
|---|---|---|---|
| `be_day_base.bin` (9216 B) | A2 s1, slot 2, frame 3097, 08:17:14.9 | lit day: 2245 lines, code 41, ISP dgain 1.0, ISO 256, WB 7472/8528, CCM 4277 K, gamma day, DRC identity | `86890600…8b82` |
| `be_dayC_base.bin` | C2 s1, slot 3, frame 9428, 08:22:31.7 | auto-day after night: code 39, ISP dgain 4112, ISO 245, WB 7408/8592, CCM 4244 K | `3ec2ef1b…65c3` |
| `be_night_base.bin` | B2 s1, slot 2, frame 6427, 08:20:01.5 | forced night, lamp + IR: 749 lines, code 0, ISP dgain 4160, ISO 101, WB 4864/9168, CCM off, chroma 0, gamma night, DRC lift | `14769e26…7a94` |
| `fe_day.bin` / `fe_night.bin` (256 B) | A2 s1 / B2 s1 | identical except the frame number at +0x08 | `db542a79…01b4` / `74df9138…78b2` |

Each base is identical to the other 4 slots of its sample except the counters **[V]**. All update flags are 0
**[V]**, so writing a base unchanged should not write the sensor **[D]**. Full hashes and the AE/AWB state are in
`replay_assets.json` and `isp/SHA256SUMS`.

**What a vendor-free pipeline writes into the slot it got from `ISP_GET_ALG_BUFF`** (memcpy the base first, then
patch, flush, `ISP_PUT_ALG_BUFF`; ISP_NIGHT_SPEC 3.3):

| When | Fields | Encoding |
|---|---|---|
| every frame | 0x1858 frame number, 0x2120 = frame + 1, FE+0x08 frame number. Whether the kernel checks them is [U]: keep them counting like the app, +1 per PUT | u32 |
| every AE step | sensor records 0x18ac…: data at +0x18 of 0x3101 (lines & 0xff), 0x3100 (lines >> 8), 0x4007 (0x78 if 200 < lines < 2050 else 0xc4), 0x3102 (code), 0x401D (0xa7 if code > 31 else 0xa0), 0x4003 (0x0a / 0x0b). update = 1 only on records whose data changed | u32 |
| every AE step | ISP dgain: 0x20ac…0x20b8 (4 × u32) and 0x38c/0x390 (2 × (g<<16 \| g)). The kernel re-patches 0x38c/0x390 two frames later | u16, 4096 = 1.0 |
| every AE step (keep consistent) | AE copies 0x20c8 ISO = floor(100·total/1024), 0x20cc µs = trunc(lines × 22.222), 0x20dc ISP dgain, 0x20f4 again | u32 |
| per ISO (optional, else hold the base) | 0x153a/0x1542 (672…700), 0x160a/0x161b/0x164a/0x165b (92/96), 0x161c/0x165c bit16, 0x162f/0x166f | see 4.2.8 |
| every AWB run | WB 0x374 (R<<16 \| Gr), 0x378 (B<<16 \| Gb); CCM 0x1480 in the order c00 c01 c10 c02 c11 c12 c20 c21 c22 (s12, ×512, rows summing to 512) | u16 |
| on CT change (optional) | ELSC 0x30c–0x343 + derived block 0x4e4–0x573 (4.2.2 formulas); captured sets at 4277/4244/3204/2953/2828 K | – |
| at a day/night switch | gamma LUT 0x2128 (day/night curve, 0x2124 = 1), chroma pair 0x8c2/0x8c3 (100/100 ↔ 0/0), CCM enable 0x1474 bit 31, DRC curve 0x1174 (identity ↔ B2 curve), 0x14b4/0x14b8 (0x3648 ↔ 0x283f), ISO words at night values. Simplest: switch the whole base slot (day ↔ night) and then apply the dynamic fields | – |
| never | CSC 0x1492–0x14af, BLC, statistics window/config, stat attribute 0x1858+8…, sync header, window 4/5/6 static blocks, 0x0e7c/0x0e8c/0x0e90 (kernel), statistics result registers | – |

A night base taken in a dark room would differ only in the dynamic fields (AE, WB, ELSC, DRC curve) **[I]**. The
switch-time fields above are all mode constants in this recording.

---

## 10. What is still unknown

1. Meaning of the static window contents: window 0 (0x000 0x500, 0x040 3 × 128, 0x0c0 5-bit fields), window 1
   statistics configuration (0x0ec–0x14b, the byte table 0x158–0x1af, 0x308, 0x344–0x357, 0x3a0 geometry/scale),
   windows 4, 5, 6 (probably NR, sharpening, demosaic, DPC, LCAC/CA tables), flags 0x1758, 0x210c, 0x2114. They
   are captured and replayable, but not understood. Tuning them means more captures with single attributes changed.
2. 0x14b4/0x14b8: day 0x3648, night 0x283f, plus the result registers read into stat+0x16b8 (4 counts).
3. The per-ISO laws: only ISO 100 and 245/256 were seen. 0x161c bit16 and the u8 at 0x162f/0x166f differ between
   A and C without a clear cause.
4. The DRC curve law (histogram → 64-node curve with the text weights), and whether day stays at identity in
   darker day scenes.
5. The CCM-from-CT law (not the PQBin table at the text CT, not a simple saturation of it) and the WB white-point
   logic (groups B/C, their conditions and the A/B/C counts). Daylight (5000–6500 K) CCM/WB/ELSC sets were not
   captured. The lamp put the room at ~4250 K.
6. Chroma pair 0x8c0: name [I]; its relation to the text CSC saturation 36 / AWB sat 255.
7. Whether the kernel reads the frame counters. (The AE copies it does read: xm_isp.ko `hal_isp_alg_get_frame_info`
   copies 0x20c8…0x211f of every slot it uses **[D]**, corrected 2026-11-29.)
8. The channel order inside 0x38c/0x390 and 0x20ac…0x20b8 (always four equal values).
9. The AE control law: its speed (B1 shows only that exposure moves 1–4 lines, ≈ 1–2.5 %, per frame). (The "highlight
   term seen in B1" and the "error" field are answered, 7.2 correction: error = target − the weighted mean.)
10. PQBin isp+0xC58 (9216 → 0 at night) has no BE counterpart.
11. Group B/C sums: two 2¹⁶-scaled ratio-like sums (C/cnt ≈ B/G and R/G in day) plus a third sum. Their exact
    definition is [U].

---

## 11. Corrections to the earlier specs (summary)

1. **BE 0x38c/0x390 hold the ISP digital gain only, not "WB × ISP gain".** The WB gains are at 0x374/0x378
   (ISP_NIGHT_SPEC 3.4, 8.1, 8.2).
2. **The regs_info copy in the BE uses u32 fields** (32-byte records), not u8 (3.4).
3. **stat+0 is not a frame counter: it is 0.** stat+0x16c0/0x17c0 are a 64-bin histogram and its overflow (3.5).
4. **The vendor's luma is a histogram mean, not the zone mean:** avg_luma = floor(ori_avg/256) for [DN], the weighted
   mean for AE (7.2, 7.3).
5. **The AE route ends at 78.7×** (again 15.75 × ISP dgain 4.996), not 63× (7.1, 6.3).
6. **Night grey comes from three things:** CCM enable off, CSC unchanged, chroma byte pair 0x8c2/0x8c3 = 0
   (8.3, 10.3).
7. **The ISP-gain lag in the BE is 2 frames** (DMA-ed slots carry 0x20ac of the frame 2 earlier), not 1 (6.2).
8. **The text's CSC "limited" range is not what comes out: the ISP output is full range** (BRINGUP/VPSS users).
9. **"C AUTO from 08:20:08"** is the app's own rule-based switch, 3.9 s (40 ticks) after auto was set at
   08:20:04.96. The task brief called it immediate.
