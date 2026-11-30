# RUN3_DELTA: what run3-lit changes for vf-capture, vf-npu and vf-audio

2026-11-29. This is a synthesis of the three run3-lit analyses (`RUN3_ISP.md`, `RUN3_NPU_UMAP.md`, `RUN3_TRACE.md`,
all in this folder) against the vendor-free code as it stood at about 09:15 local. It covers:

- an independent spot check of the claims the changes rest on (section 1);
- the points where the analyses disagree (section 2);
- a ranked list of code changes (section 3);
- the spec sections that are now wrong (section 4);
- what the next recording still has to answer (section 5).

The camera was not touched. The recording was only read: all 20 `SHA256SUMS` entries of
`sdimage/xmtrace/captures/run3-lit/` verified before and after this work. No image was rendered. Nothing under
`sdimage/vf/` was changed outside `spec/run3/`; the only new files are this document and `delta/` (section 6).

**Tags**, as in the run3 documents:

| Tag | Meaning |
|---|---|
| **[V]** VERIFIED | seen in the recorded data (dump, status page, app log, trace) |
| **[D]** DERIVED | computed from data, from the stock files, or read from code/disassembly |
| **[I]** INFERRED | consistent with the evidence, not proven |
| **[U]** | unknown |

**Path conventions.**
- `spec/` = `sdimage/vf/spec/`.
- `cap/` = `sdimage/xmtrace/captures/run3-lit/`.
- Code paths are relative to `sdimage/vf/`.

**Code read** (sha256 prefix, so line numbers can be re-found if the files move): `capture/src/isp.c` d93f8063,
`algo.c` 91d76588, `algo.h` 9fe15bca, `xm.h` 3c019769, `vfc.h` 587484b6, `conf.c` 57466250, `main.c` 1031c47f,
`motor.c` 2afd5429, `pqbin.c` c1d3c447, `include/vf_ctl.h` 2b5baf15, `vf_frames.h` 1d620cff, `vf_audio.h` e01cf0ec,
`vf_ring.h` b27cf357, `vf_isp_api.h` e3a057fc, `capture/DEVIATIONS.md` e095132c, `CAMERA_TEST.md` d10766f9,
`rtspd/src/vf_rtspd.c` e2e44543. vf-npu and vf-audio do not exist yet: only their headers (`vf_frames.h`,
`vf_audio.h`, `vf_events.h`) and the registry keys in `vf_ctl.h`.

---

## 0. In short

1. **A vendor BE base image now exists, and it should replace the `regs` default.** run3 captured the vendor's own
   per-frame BE images. In steady state the 5 slots are identical except for 2 counters. The day and night replay
   slots in `isp/replay/` are byte-identical to the recorded slots, have all sensor update flags at 0 and contain no
   pointers **[V]**. The current default `isp.be=regs` depends on reset register values that are unknown. It also
   hands the kernel a zero statistics attribute **[D]**.
2. **vf-capture has two gain bugs** **[V]/[D]**:
   - It assumes 8.8 for the sync gains (0x100 = 1.0 in `isp.be=zero` and as the `regs` fallback), but they are Q12
     (4096 = 1.0).
   - With `isp.awb_apply=1` it puts the WB gains into the ISP digital gain path (0x20ac → 0x38c/0x390). The WB
     registers are 0x374/0x378. On the vendor base the WB would then be applied twice.
3. **The AE and day/night luma is on the wrong scale** **[V]** *(corrected 2026-11-29, review of the code changes: the
   histogram mean below is the vendor's `ori_avg`, i.e. the [DN] luma and the status text. Its AE regulates another
   measure, the highlight-weighted histogram mean: R3)*:
   - vf takes the zone mean, which is 7.7 % below the vendor's measure. The vendor uses the mean of all 1,024
     histogram words.
   - vf rounds; the vendor's `avg_luma` is the floor. In 9 of the 12 matched `[DN]` lines rounding gives the wrong
     value.
4. **The vendor's night grey is two bytes and one bit** **[V]**: the chroma pair at 0x8c2/0x8c3 goes 100/100 → 0/0
   and the CCM enable (0x1474 bit 31) goes 1 → 0, with the CSC unchanged. The night NV12 output is exactly
   U = V = 128. Swapping the day base for the night base does all of it. The "CCM luma rows / CSC U/V = 0" plan
   of ISP_NIGHT_SPEC 8.3 is not needed.
5. **The day/night state machine mostly behaves like the vendor's** **[D]** (code):
   - It re-arms from the applied state and resets the counters on a return to auto, which is what produced the
     vendor's 40-tick, 4.0 s return to DAY in run3 **[V]**.
   - One deviation: the re-arm's "dwell already satisfied" does not take effect after a forced switch. `dn_force`
     stores the time only when the state changes, so the 60 s dwell counts from the forced switch.
   - The luma (item 3) and the status telemetry are also missing.
6. **vf-npu.** The frame contract is wrong (NV21, RGB×3). The person/pet tensor layout and quantisation are known.
   The score caps make the registry defaults ineffective: pet 0.55 switches the stride-8 head off. The NPU
   context structs (INIT_CFG, DDR protect) are still not captured, and they gate any vendor-free NPU run **[U]**.
7. **vf-audio** **[V]**:
   - The mic runs at 8 kHz with the kernel VQE (HPF, AGC, AEC, ANR) enabled. But `aec_fail 1` and `enable_ec n`
     appear on every page.
   - Clients really use the ONVIF `audioback` track, and vf-rtspd has no audio at all.
   - The vendor leaves the speaker amplifier on after a back-channel PLAY.
   - The vendor's YAMNet logged "dog" 37 times in this lit room and never in the dark runs.

---

## 1. Spot checks (re-done from the raw dumps, independent of the analysts' scripts)

Scripts: `delta/scripts/r3d_checks.py` (writes `delta/spot_checks.json`) and `delta/scripts/r3d_awb.py` (writes
`delta/awb_vf_vs_vendor.json`). Both use the standard library only and run with `python -I`. They have their own
MMZ1 record reader and their own status-text parser (`delta/scripts/r3d_lib.py`).

| # | Claim (owner of the claim) | My result | Data | Verdict |
|---|---|---|---|---|
| SC1 | WB gains at BE 0x374 (R<<16\|Gr) / 0x378 (B<<16\|Gb), Q12. ISP digital gain at 0x38c/0x390 (g<<16\|g) and 0x20ac…0x20b8 (4 × g), Q12, = 16 × AE `isp_dgain`×256 (ISP, orchestrator) | **12/12** settled samples (A1, A2, B2, C2 × 3). Examples: A2 0x374 = 0x1d301000 (7472, 4096), 0x378 = 0x21501000 (8528, 4096), 0x38c = 0x10001000; B2 0x38c = 0x10401040 = 4160 = 16 × 260 (AE isp_dgain 260). 0x384 = 1 in all 18 samples. Of the moving samples only C1 s2 matches; B1 s0–s2 and C1 s0/s1 differ from the up to 1.5 s-old text, and their 5 slots differ too (AWB/AE moving) | `cap/isp_*.mmz` | **[V]** |
| SC2 | Night grey = 0x8c0 bytes 100/100 → 0/0 plus 0x1474 bit 31 1 → 0, CSC unchanged; night NV12 chroma = 128 (ISP, NPU, TRACE) | 0x8c0 = 0x64640000 exactly when text `sat_type` = 0, and 0 when it is 1. 0x1474 bit 31 = text `ccm_en`: **18/18**. CSC 0x1492…0x14af: **1 distinct value in 90 slots** (s12: 58 153 301 −87 −169 256 256 −215 −41, offsets 0/2048/2048). `frames_B`: **0** of 5 × 115,200 chroma bytes ≠ 128 (A: 87.7–87.9 k ≠ 128, C: 93.4–94.9 k) | `cap/isp_*.mmz`, `cap/frames_*.mmz` | **[V]** |
| SC3 | BE 0x2124 = 1 and 0x2128 = the PQBin gamma at nodes 0, 4, …, 1024: day curve in day, night curve at night (ISP) | enable 90/90. Day curve **60/60** A/C slots (night curve 0/60). Night curve **30/30** B slots (day curve 0/30) | `cap/isp_*.mmz`, `spec/isp/gamma_day_night.csv` | **[V]**. vf-capture's `isp.gamma` writes exactly this |
| SC4 | AE `ori_avg` = 64·Σ j·h[j] / Σ h over the 1024 words. `[DN]` means = group-A sums ÷ count C (then B, then A). `avg_luma` = floor(ori/256) (ISP, TRACE) | ori within **0.31 %** of the text in **24/24** settled halves. **12/12** auto samples have exactly one half whose means match a `[DN]` line to 2 decimals. In those 12, floor(ori/256) = the logged luma. 9 of them have a fraction ≥ 0.5 (A2 56.58, C1 55.91, C2 56.56 …), so round() would be wrong there. The zone mean gives 51.1–52.3 against the logged 55–56 (A1: 13084 vs 14175 = −7.7 %). Leaving out word 1023 costs −0.2 % in day and −10 % in B1 (1121 vs 1248). Histogram total 63,700,992 = 16 × 2304 × 1728. The 40 NIGHT ticks run 08:20:04.958 → 08:20:08.858 with day_cnt 0 … 39 and luma 18 | `cap/isp_*.mmz`, `cap/main-current` | **[V]** |
| SC5 | Sync block: header {valid 1 \| bus 0, dev 0, delay_max 3, num 6}. 6 records of 8 × u32 {upd, 2, 0, 0x60, reg, 2, data, 1}. µs at 0x20cc = trunc(lines × 22.222). Again at 0x20f4 = MIS4001 table(code). The 0x4007/0x401D/0x4003 rules. Update = 1 exactly on changed data (ISP) | header 90/90; records 90/90; µs 90/90; again 90/90; rules 90/90; update flag = (data changed vs the previous frame's slot) **72/72**; all flags 0 in the **60/60** steady slots. 0x2120 = frame + 1 and FE+0x08 = newest frame in all samples | `cap/isp_*.mmz` | **[V]** |
| SC6 | CCM at 0x1480: 9 × s12 × 512, memory order c00 c01 c10 c02 c11 c12 c20 c21 c22 (orchestrator, ISP) | A2/C2: BE = 2 × text in the swapped order (6/6), straight order 0/6. Rows sum to 512 in **90/90** slots, night included. B2: neither order equals the text (the text prints the manual CCM) | `cap/isp_*.mmz` | **[V]** (resolves 2.1) |
| SC7 | xmcl output 0 = 0x3f380000, 14,080 B, 80×44×2, scale 0.229784, zp 255. Input 0x3f6d6000 RGBX8888 921,600 B. svp thresholds 0.00 (NPU) | exactly as stated (`umap_A1`). Score levels: s8 {251: 0.285, 252: 0.334, 253: 0.387, 254: 0.443, 255: 0.500}; s16 max 0.752; s32 max 0.877 | `cap/umap_A1_litday.txt` | **[V]** page / **[D]** levels |

Additional checks made while reviewing (numbers used in section 3):

- **Replay assets** **[V]**:
  - `be_day_base.bin` = A2 slot of frame 3097, `be_dayC_base.bin` = C2 frame 9428 and `be_night_base.bin` = B2
    frame 6427; `fe_day.bin`/`fe_night.bin` = the recorded FE. All byte for byte.
  - Update flags 0.
  - A scan for u32 values in the MMZ range or ≥ 0xbf000000 finds only table bytes (0x3c3a3836 at 0x1600, 0xc0…
    words in the statistics config), no pointers **[D]**.
  - Day and night bases differ in 221 words, all inside the fields of RUN3_ISP 4.3.
- **vf's AWB on the run3 statistics** **[D]**. `r3d_awb.py` mirrors `algo.c awb_step()` with the PQBin points of
  ISP_NIGHT_SPEC 8.1. It converges to R 1.758–1.796 / B 2.213–2.230 ("4068–4093 K"). The vendor ran
  R 1.809–1.824 / B 2.082–2.098 at 4244–4277 K. So R is 0.8–3.6 % low and B 6.3 % high: vf would render the warm
  room slightly bluer.
- **Exposure ratio across the switch** **[D]** from **[V]** values, as line × gain products:
  - day A: 2245 × 2.5625 = 5753;
  - auto-day C: 2245 × 2.4375 × 1.0039 = 5494;
  - forced night B2 (lamp + IR): 749 × 1.0156 = 761.

  That is a factor of 7.2–7.6.
- **Speaker amplifier** **[V]**:
  - Trace tid 913 does SETUP and SET_VALUE {0, 17, 1} at t = 68.840/68.842 s. That is 08:15:17.50, the app log's
    `[BC] speaker enabled (UDP)`.
  - There is no later write of GPIO 17, and the AO page shows `fifout_rok 0`.

  So the amplifier stayed on for the last ~437 s with nothing played.
- **Kernel AEC** **[V]**: every AI page (6/6) shows `aec_fail :1`, `enable_ec :n`, `drv_ec_empt :0`, while the
  VQE attribute shows `aec :y`.
- **Sound AI** **[V]**:
  - `cap/main-current` has 37 × "Sound detected: dog". 3 are from the boot instance before the recording.
  - There are 26 `EVENT - SoundDetection` lines, and the detections come every 3–9 s in bursts.
  - `captures/run1` and `run2` `main-current` have 0 sound, 0 human and 0 pet lines.

---

## 2. Where the analyses disagree, and the resolution

| Topic | Statements | Resolution |
|---|---|---|
| CCM at night | NPU/UMAP: "the CCM layout (elements 2/3 swapped) holds only by day; at night the BE keeps a day-like matrix" (for the ISP spec to resolve). ISP: layout holds in all 90 slots (row sums); at night the text prints the manual CCM while the BE holds a disabled auto CCM | **The layout holds day and night** (SC6: rows sum to 512 in 90/90 only in the swapped order). At night the BE CCM is the AWB's running auto matrix with the enable bit cleared, so it has no effect (0x1474 bit 31 = 0, SC2). The text-vs-BE mismatch at night says nothing about the layout **[V]** |
| Auto after forced night | Task brief and project memory: "the app set DAY immediately when switched to auto". All three analyses: 40 ticks | **40 qualifying ticks**: 3.90 s from the first tick, 3.996 s from the IRCTL (08:20:04.863 → 08:20:08.859) **[V]** (SC4). The memory note `cctv-sd-camera-project.md` ("Vendor 'auto' after forced night sets DAY at once") is wrong on this point. It is outside this folder and was not changed |
| `avg_luma` rounding | TRACE: floor **[I]**; ISP: floor **[V]** 12/12 | **floor [V]**. 9 of the 12 matched lines distinguish floor from round |
| Kernel echo cancelling | NPU/UMAP: "the kernel AI VQE chain (HPF, AGC, AEC, ANR) is enabled" | The VQE attribute says `aec y`, but the channel shows `aec_fail 1` and `enable_ec n` on every page. **Whether the AEC works is [U]** |
| AE route maximum | ISP and TRACE: text route 15.75 × 4.996 ≈ 78.7×; PQBin and ISP_NIGHT_SPEC: 63× | Still open **[V]** conflict. vf-capture keeps a configurable cap (R6) |
| Time bases | NPU: local = 08:14:08 + (mono − 84.96 s) ± 1 s; TRACE: mono 84.982437 at t = 0; ISP: UTC = uptime + 51163.73…51163.76 | Consistent to about 22 ms; for vf work they are interchangeable |
| 0x384 | Orchestrator "= 1 (enable?)"; ISP: DGN enable **[I]** | Constant 1 in all samples **[V]**; meaning **[I]**. Keep the base value |

---

## 3. Ranked changes

**Confirmed as is (no change).** run3 checks these parts of the current code against the vendor:

| Part | Code | Evidence |
|---|---|---|
| Sync block | `isp.c compose_slot` / `sync_rec`: valid 1; header bus 0, dev 0, delay_max 3, 6 records; records {update, delay 2, cfg_pos 0, 0x60, reg, 2, data, 1}; update = 1 only where the data changed | SC5: 90/90, 72/72 **[V]** |
| Sensor formulas | `algo.c mis_exposure_regs` (0x4007 / 0x401D / 0x4003 rules) and `mis_again_x1024` | the same formulas pass all 90 recorded slots in SC5 **[V]** |
| Gamma | the LUT written with `isp.gamma` | SC3 **[V]** |
| Day/night rule | the constants, the validity order C → B → A (`stats_measure`), the counters printed before the update | RUN3_TRACE 5.2: 3,466 ticks **[V]** |
| IR commands | motor.ko `6 1` / `6 0`, 3 bytes | RUN3_TRACE 4.1 **[V]** |
| Bring-up | the replayed sequence | byte-identical across runs apart from the owner's encoder values, which vf-capture already uses (RUN3_TRACE 3.2 **[V]**) |

The order of the list below is by expected effect on the first RAM test (CAMERA_TEST.md V4/V5) and on correctness, then by cost. "Risk"
means what can go wrong on the camera:
- **L**: local, cannot stop streaming.
- **M**: can degrade the picture or behaviour; shows in the RAM test.
- **H**: can stall the ISP or kernel. No item here is H; R1 is the closest and keeps the existing fallbacks.

| Rank | Component | Change | Where | Evidence | Risk |
|---|---|---|---|---|---|
| R1 | vf-capture ISP | New `isp.be=vendor`: the captured day/night BE base slots (+ FE) as the slot base; default after V4 passes | `isp.c` isp_prepare / compose_slot / isp_initial_buffers; `vfc.h`, `conf.c`, `vf_ctl.h`, `build_vf_test.sh`, new `capture/data/` + generator | RUN3_ISP §4.1, §4.3, §9; `isp/replay/*`; SC1–SC5 | M |
| R2 | vf-capture ISP | Gain fields: Q12 (4096 = 1.0); WB → 0x374/0x378; sync gains 0x20ac… = ISP digital gain (4 equal values) | `isp.c` isp_prepare, read_regs, compose_slot; `xm.h`; `algo.h` | RUN3_ISP §4.2.1; SC1 | L (bug fix) |
| R3 | vf-capture AE + D/N | Luma = mean of all 1024 histogram words (×64 → ori); `avg_luma` = floor(ori/256) | `algo.c` stats_measure, dn_tick; `algo.h` struct meas; `tests/test_algo.c` | RUN3_ISP §7.2/7.3; RUN3_TRACE §5.3; SC4 | L |
| R4 | vf-capture D/N switch | Switch = swap the base (chroma pair, CCM enable, gamma, DRC, ELSC, 0x14b4, ISO words); scale AE ×1/8 / ×8 at the switch | `isp.c` apply_dn, compose_slot; `algo.c` ae_scale (exists, unused) | RUN3_ISP §4.2.5, §4.3, §9; RUN3_TRACE §4.3; SC2, SC3 | L–M |
| R5 | vf-capture ISP | Per-frame bookkeeping: frame counters 0x1858 / 0x2120 / FE+0x08, AE copies 0x20c8…0x20f8, vendor FE image; first slot at bring-up as recorded | `isp.c` compose_slot, put_slot, isp_initial_buffers; DEVIATIONS D11/D12 | RUN3_ISP §4.1, §4.2.9, §6; SC5 | L |
| R6 | vf-capture AE | Route parity: top step 2245 lines with anti-flicker on; ISP digital gain for the fine steps and above 15.75× (configurable cap); ISO incl. ISP gain; target linear in ISO, rounded | `algo.c` ae_apply, ae_target_for, ae_init; `algo.h` MIS_MAX_LINES; `isp.c` | RUN3_ISP §3 (AE rules), §5; RUN3_TRACE §4.3 | L–M |
| R7 | vf-capture AWB | WB (Q12) to 0x374/0x378; keep the base CCM (4277 K) and ELSC; `isp.awb_apply` default 1 with `vendor` after V4 | `isp.c` compose_slot, run_algorithms; `algo.c` awb_step (output scale); `vf_ctl.h` | RUN3_ISP §4.2.1–4.2.3; `delta/awb_vf_vs_vendor.json` | M |
| R8 | vf-capture D/N | Telemetry: inputs also in forced modes, term that fired, count source; replay test with run3's 3,466 ticks | `isp.c` run_algorithms, status_part; `algo.c/h` dn_tick, dn_state; `tests/test_algo.c` t_dn_replay | RUN3_TRACE §5.2–5.5; `trace/dn_ticks_run3.csv` | L |
| R9 | vf-npu contract | AI ring NV12 (not NV21); RGBX8888 = 640×360×4; FOV = whole sensor (anamorphic); network rows 0…351 | `include/vf_frames.h`, `include/vf_ring.h` | RUN3_NPU_UMAP §1.4, §2.1–2.3; SC2, SC7 | L |
| R10 | vf-npu | Post-processing recipe: six tensors, HWC/4-byte cells, read window, cache, decode, NMS, validity | new vf-npu (decode module); reference `npu_umap/scripts/npu_decode.py` | RUN3_NPU_UMAP §1.2, §1.3, §1.7; `npu_umap/person_pet_model.json` | M |
| R11 | vf-npu | Thresholds in the quantised domain per head; fix the registry defaults against the score caps | `include/vf_ctl.h` npu.person_score / npu.pet_score; vf-npu | RUN3_NPU_UMAP §1.2, §1.7.5; SC7 | M |
| R12 | vf-npu | Night: input is grey; vendor "pet" on a human face in IR; carry VF_AIF_NIGHT and treat night classes carefully | vf-capture AI meta; vf-npu events | RUN3_NPU_UMAP §1.6, §2.1 | M |
| R13 | vf-audio | Device and VQE configuration as recorded (8 kHz, ADC boost 15 dB, DAC −1 dB, VQE on), with the AEC status checked; fix the 16 kHz header constant | new vf-audio; `include/vf_audio.h`; `vf_ctl.h` audio.* mapping | RUN3_NPU_UMAP §3.7; `cap/umap_*` ai/aio/ao pages | M |
| R14 | vf-audio | Speaker amplifier (GPIO 17) on only while talk-back plays; no start-up prompt | new vf-audio | RUN3_TRACE §3.3; trace t 68.84 s; `cap/main-current` | L |
| R15 | vf-rtspd + vf-audio | Audio track (PCMU from mic ring) and the ONVIF `audioback` back channel (clients ask for it) | `rtspd/src/vf_rtspd.c`; `vf_audio.h` talk socket | `cap/main-current` lines 196–203, 730–737 | M |
| R16 | sound AI (vf-npu/vf-audio) | Do not port the vendor's YAMNet thresholds (8.0); it calls this room "dog" every few seconds | design note for the sound detector | `cap/main-current`; run1/run2 logs | L |
| R17 | vf-capture | Start guard must not treat vf-npu / vf-audio as conflicts | `capture/src/main.c` media_owner(), media_devs[] | code reading **[D]** | L |
| R18 | vf-capture | MJPEG channel is fixqp with qfactor 0: set a quality before `jpeg.fps` > 0 | `feeder.c` / `venc.c` (snapshot start) | `cap/umap_*` rc/jpege pages; `npu_umap/crosscheck.csv` X18 | L–M |
| R19 | docs/comments/tests | Correct the stale comments, registry texts, DEVIATIONS, CAMERA_TEST expectations; mask the OPEN_PIPE padding | see R19 | RUN3_TRACE §3.2, §4.1; SC1–SC3 | none |

### R1. `isp.be=vendor`: the captured vendor BE image as the slot base (vf-capture)

**What.** Add a fourth BE mode that copies the vendor's own per-frame image:
- day = `be_day_base.bin`: A2, lit room, ISO 256, 4277 K, gamma day, DRC identity, chroma 100/100, CCM on;
- night = `be_night_base.bin`: B2, lamp + IR, ISO 101, 3204 K, gamma night, DRC lift, chroma 0/0, CCM off;
- FE = `fe_day.bin`.

`be_dayC_base.bin` (C2, ISO 245) is a second day image. It differs from A2 only in dynamic fields and the ISO words
0x161c bit 16 and 0x162f/0x166f. Either works as the day base; A2 is the one RUN3_ISP §9 names.

**Where.**
1. `vfc.h`: add `BEM_VENDOR` to `enum be_mode`.
2. `conf.c` conf_apply_kv: `isp.be` is parsed by the 3-slot `parse_enum`, so extend it to 4 values.
3. `include/vf_ctl.h` `isp.be`: enum `none|zero|regs|vendor`. Keep the default `regs` until CAMERA_TEST V4 has
   passed with `vendor`, then make `vendor` the default.
4. `isp.c` `isp_prepare`: load and check both bases and the FE: exact sizes 0x2400 / 0x100, and a pinned sha256 as
   for the sensor table. On a mismatch, log it and fall back to `regs`, like the existing /dev/mem fallback.
5. `isp.c` `compose_slot`: `memcpy(slot, base[I.dn_applied], 0x2400)` instead of `I.base`, then the per-frame
   patches of R2/R5/R6/R7.
6. `isp.c` `isp_initial_buffers`: with `vendor`, hand over the first slot before the first frame, as recorded at
   45.1171. That removes DEVIATIONS D12 for this mode.
7. Data:
   - new `capture/tools/gen_be_base.py` copies the three files from `spec/run3/isp/replay/` and checks them against
     `replay_assets.json`;
   - they go to `capture/data/be_{day,night}_mis4001_2304x1728.bin` and `fe_mis4001.bin`, marked VENDOR DATA like
     `mis4001_2304x1728_20fps.regs`;
   - `build_vf_test.sh` installs them under `/usr/share/vf/`.
8. Tests: `tests/mock_hw.c` (slot contents accepted), `tests/xm_compare.py` (the new mode in its mode loop).

**Why.**
- The vendor writes exactly this image every frame. In steady state its 5 slots differ only at 0x1858/0x2120
  (RUN3_ISP §4.1, 12/12 **[V]**).
- Every word that changes between day and night is in a named field (RUN3_ISP §4.3, `isp/be_field_map.csv`
  **[V]**).
- The replay files are the recorded slots, with update flags 0 and no pointers (section 1 **[V]/[D]**).

The current default `regs` has unknowns that the base removes **[D]** (code) / **[I]** (hardware):
- `read_regs()` copies only the 7 DMA windows into a zeroed image. So the statistics attribute at 0x1858 (rows/cols
  8/12, zone 192×216, grid) is **0**, and the kernel formats the zone statistics from it (ISP_NIGHT_SPEC 3.4;
  RUN3_ISP 4.2.9: stat+0x1620 = BE+0x1868). With `regs` the AE zones are therefore probably empty.
- The WB words 0x374/0x378, the DGN enable 0x384 and the statistics window enable 0x00e4 bit 31 **[I]** come from
  whatever the BE registers hold in a vf boot, where no vendor library has run. Their reset values are **[U]**. Zero
  WB or a disabled statistics block would mean a black or green picture, or no AE and no day/night.
- The vendor base has all of these at the vendor's values: 0x00e4 = 0x800008ff / 0x6bf, 0x374 = 0x1d301000,
  0x384 = 1, and the stat attribute in place.

**Risk M.**
- This is the first time the image goes to hardware, but it is the vendor's own image for the same sensor mode.
- The static fields are the lit-room values: ELSC and CCM at 4277 K, DRC identity, the NR/sharpen windows at
  ISO 256. In a dark room or in daylight they are off-tuning, not broken **[I]**.
- The unknown windows 0/4/5/6 are replayed blind.
- Mitigation: keep `regs`/`none`/`zero` as they are, add a `vendor` stage first in CAMERA_TEST V4c, and keep the STOP
  rules unchanged.
- Provenance: vendor-derived data, like the sensor register table vf-capture already ships.

### R2. Gain scale and placement (vf-capture, bug fix)

**Bugs** (current code):
1. `isp_prepare` (`isp.be=zero`) sets `I.unity[i] = 0x100`, commented "1.0 in 8.8, the AWB library's scale
   [INFERRED]". `read_regs` uses the same 0x100 fallback when a live word is 0. The sync gains are **Q12**:
   4096 = 1.0. Evidence: AE `isp_dgain` 256 (×256) ↔ 0x20ac 4096; 260 ↔ 4160 (SC1, 12/12 **[V]**). So 0x100 is a
   1/16 gain. In `zero` the DGN enable 0x384 is also 0, so the effect there is **[U]**.
2. `compose_slot` writes `unity × awb.rgain/bgain` into `BE_SYNC_GAIN` (0x20ac/0x20b8). The kernel copies that into
   0x38c/0x390, which is the **ISP digital gain** (4 equal values in every vendor slot, = text DGN isp_dgain_*
   **[V]**). The WB registers are 0x374 = R<<16 | Gr and 0x378 = B<<16 | Gb (= text DGN wb_gain_* **[V]**).
   - With today's `regs` the WB lands in a register the vendor uses for a channel-equal gain. The channel order
     inside 0x38c is **[I]**.
   - With the vendor base, where 0x374/0x378 already hold 1.824/2.082, `awb_apply=1` would apply the WB **twice**:
     R ≈ 3.3×, B ≈ 4.3× **[D]**.

**Fix.**
- `xm.h`: name the fields `BE_WB` 0x374 (2 × u32), `BE_DGN_EN` 0x384, `BE_ISP_DGAIN` 0x38c (2 × u32), `BE_SYNC_GAIN`
  0x20ac (4 × u32, ISP digital gain), and `Q12_ONE` 4096.
- `compose_slot`:
  - `g` = the ISP digital gain from the AE (R6), 4096 while R6 is not done;
  - 0x20ac/0x20b0/0x20b4/0x20b8 = g;
  - 0x38c = 0x390 = g<<16 | g, as the vendor's newest slots carry; the kernel re-patches the DMA-ed slot from an
    older queued block, 2 frames late (RUN3_ISP 4.2.1 **[D]**);
  - WB only when `awb_apply` and day: 0x374 = R<<16 | 4096, 0x378 = B<<16 | 4096 (R, B in Q12, clamped
    4096…65535). Otherwise leave the base's words.
- `read_regs`: drop the "unity from 0x38c" logic, or use 4096 for zeros. Unity is now a constant.

**Risk L.** Ship it together with R1. Without it, R1 plus `awb_apply=1` gives the double WB.

### R3. One luma for AE and day/night: the vendor's histogram mean (vf-capture)

**Now.**
- `algo.c stats_measure` takes `m->y` from the zones: (c0+c1+c2+c3)/4/256 with a 2:1 centre weight, where
  c3 = c1, so it is (R+2G+B)/4. The histogram is used only when the zones are missing.
- The histogram loop reads only words 4·i (`ST_HIST + 16*i`, i < 256), so it misses word 1023.
- `dn_tick` uses `luma = lround(m->y)`.

**Vendor** **[V]** (SC4):
- `ori_avg` = 64 · Σ_{j=0..1023} j·h[j] / Σ h. It is within 0.31 % in 24/24 settled halves.
- `avg_luma` = floor(ori/256), the value the 3/20/50 day/night thresholds are defined on.
- **Correction (2026-11-29, review).** This section first said that the AE targets (day 56, night 20) are defined on
  `ori_avg` too. They are not. The stock app's AE (0x5269dc, weights from 0x523b90, error = target − measure at
  0x526ba4) regulates a *weighted* histogram mean: 64 · Σ w[j>>4]·j·h[j] / Σ w[j>>4]·h[j] with
  w[i] = trunc(4 + A·(i/64)^(s/128)), where s = `hist_ratio_slope` (PQBin ae+0xe4) and A = `max_hist_offset` (ae+0x104)
  at the current ISO (strategy 0 = highlight priority) **[D]**. On the raw halves it equals the status text's
  ae_target − error within 0.2 % in 24/24 steady halves **[V]**: A2 14734, C2 14684–14692, B2 5104 against `ori_avg`
  14491 / 14478 / 4723. In B1 it is 25.5 / 22.2 / 20.3 against the target 20, so the vendor's AE was on its way to the
  target there (darkening, then holding), while `ori_avg` read 4.6–6.2.
- The zone mean is 7.7 % low (A1: 13084 vs 14175).
- Leaving out word 1023 costs −0.2 % in day and −10 % in the clipped B1 scene, where word 1023 = 63–182 k, the
  clipped share **[V]** values / **[I]** meaning.

**Fix.**
- `stats_measure`: compute `m->ori` from all 1024 words and set `m->y = ori/256` with `y_src` = histogram always.
  Keep the zones for AWB and as future AE weights.
- Base `top_frac` on word 1023 plus the 64-bin overflow at stat+0x17c0 (RUN3_ISP 4.2.6 **[V]**).
- `dn_tick`: `luma = (int)floor(m->ori / 256)`.
- `algo.h`: add `ori` to `struct meas`.
- `tests/test_algo.c t_stats`: new expectations. Add a fixture of 4 run3 stat halves (expected values in
  `delta/spot_checks.json` SC4, e.g. A1 s0 h1 → ori 14169.1 → luma 55; C2 s0 h0 → 14478.3 → 56).

**Risk L.** Effect: the day/night thresholds then mean what the vendor's mean. (AE: see the correction above; with
`ori_avg` as its measure vf settled on the vendor's exposure only where both measures lie within the tolerance, and
brightened B1 ×2 where the vendor darkened.)

### R4. The day/night switch = a base swap plus an exposure jump (vf-capture)

**What the vendor's switch changes in the BE** **[V]** (RUN3_ISP §4.3, SC2, SC3):

| Field | Day → night |
|---|---|
| chroma pair 0x8c2/0x8c3 | 100/100 → 0/0 |
| CCM enable 0x1474 bit 31 | 1 → 0 |
| gamma LUT 0x2128 | day → night curve |
| DRC curve 0x1174 | identity → shadow lift (B2: 1.44×; B1: 3.5×, per frame) |
| ELSC set | follows the CT |
| 0x14b4/0x14b8 | 0x3648 → 0x283f (meaning **[U]**) |
| ISO words | night values |
| CSC | **never changes** |

The result is U = V = 128 in every night pixel.

**Fix.**
- `apply_dn` sets `I.dn_applied`. `compose_slot` already keys the gamma on it and, with R1, the base too. No other
  BE write is needed for the colour.
- Keep the PQBin night AE targets (`ap_night`, already there).
- Add `ae_scale(&I.ae, 1.0/8)` on day → night and `ae_scale(&I.ae, 8)` on night → day:
  - the settled lit-room exposure ratio is 7.2–7.6 (section 1 **[D]**);
  - the vendor's AE needed 1.2 s to day, and in forced night with the lamp in view it held `ori_avg` ≈ 4 (its own measure
    was on target, R3 correction) for at least
    19 s and settled only by +117 s (RUN3_TRACE 4.3 **[V]**);
  - in a dark room the day side is at its limit anyway, so ×8 only gets there sooner **[I]**.
- Order:
  - vendor: motor write (12.3–13.7 ms blocking), then the PQBin import, then the new BE from the next frame **[V]**;
  - vf: `motor_ir()` is queued to the motor thread and the next slot uses the new base. The BE may change about
    14 ms before the IR-cut write returns, and the optical change completes 100–300 ms after the write (RUN3_TRACE
    4.3 **[V]**). So the order does not matter.
- Drop ISP_NIGHT_SPEC 8.3 / 10.3's "CCM luma rows / CSC U/V = 0" plan.

**Night WB.** vf sets the AWB gains to 1.0 at night (`run_algorithms`); the vendor keeps its AWB running
(B2 1.19/2.24 **[V]**). With chroma 0 this changes only the luma mix (B weight). Either is acceptable **[D]**. Write
4096/4096 to 0x374/0x378 when `awb_apply`, or keep the night base's values.

**Risk L–M.** The B2 DRC curve is a snapshot of an AUTO curve that changes per frame. As a static night curve in a
dark room it may lift noise **[I]**. A dark-room night base comes from the next recording (5.3).

### R5. Per-frame bookkeeping and the first slot (vf-capture)

- Every PUT: 0x1858 = frame counter (+1 per PUT), 0x2120 = frame + 1, FE = `fe_mis4001.bin` with FE+0x08 = frame
  (instead of the zeroed FE `put_slot` writes today). All are vendor behaviour **[V]** (SC5, 90/90 and 18/18).
- Every AE step, keep the AE copies consistent **[V]** 90/90:

  | Offset | Value |
  |---|---|
  | 0x20c8 | ISO = floor(100·sys_gain/1024) |
  | 0x20cc | µs = trunc(lines × 10⁶ / 45000) |
  | 0x20dc | ISP digital gain (Q12) |
  | 0x20f4 | again ×1024 |
  | 0x20f8 | 1024 |

- The kernel reads the copies, for every frame and in every mode (corrected 2026-11-29, review): xm_isp.ko
  `hal_isp_alg_get_frame_info` copies the 88 bytes 0x20c8…0x211f of the slot in use; xm_vpss.ko puts 0x2110 / 0x2114
  into the video frame's words +88 / +92 and all of them into its supplement **[D]**. Whether it reads the counters is
  **[U]**. Writing them costs nothing.
- `isp_initial_buffers`: with a base, hand over the first slot at bring-up as recorded (R1).
- **Risk L.**

### R6. AE route parity (vf-capture)

1. **Top step with anti-flicker on.**
   - `ae_apply` caps lines at `(MIS_MAX_LINES / P) · P` = 5 × 375 = **1875** at 60 Hz (1800 at 50 Hz).
   - The vendor runs **2245** lines (49,888 µs) with `anti_flick 1` in both lit-day phases **[V]** (SC5 A/C).
     2245 lines is 6 × 8.333 ms − 0.2 % (60 Hz) and 5 × 10 ms − 0.2 % (50 Hz).
   - Allow `MIS_MAX_LINES` as the top step when the next flicker multiple exceeds it by ≤ 1 %. Without this vf uses
     16.5 % less exposure and about 20 % more gain than the vendor in the same light **[D]**.
   - `algo.h MIS_MAX_LINES` 2246 → **2245**: the vendor's maximum in use = floor(49,911 µs / 22.222 µs) **[V]/[D]**.
2. **ISP digital gain.** Vendor rule **[D]** (13/13 settled samples, RUN3_ISP §3):
   - again = the largest MIS4001 entry ≤ sys_gain;
   - ISP dgain (Q12) = 16 · floor(256 · sys_gain / again). The gain is quantised in ×256 first: C2 sys_gain 2513,
     again 2496 → 257 → 4112, which is the text value; floor(4096 · 2513/2496) would give 4123.

   Use it for the fraction between analog steps, which are 1.6–3 % apart, and above 15.75×. Put the gain into
   0x20ac… (R2). Add a cap setting, e.g. `isp.max_gain_x`, defaulting to 63× (PQBin) until the 63× vs 78.7×
   question is settled (section 2).
3. **ISO and target.**
   - ISO = floor(100 · total gain / 1024), including the ISP gain **[D]** (vf now uses again only).
   - Target = round(linear-in-ISO interpolation of the PQBin table) **[I]**: one distinguishing point, ISO 256 →
     linear 55.76 → 56, which the text shows, against log2 55.15 → 55. Today `ae_target_for` interpolates in log2.
4. **Do not copy the vendor's night AE speed** *(reason corrected 2026-11-29, review)*. The steps are 1–4 lines/frame
   (RUN3_ISP §5, RUN3_TRACE 4.3 **[V]**); vf's (T/Y)^0.6 step with a 2× clamp is faster. Keep it. The `ori_avg` ≈ 4 for
   ≥ 19 s in forced night was not slowness: the measure the vendor regulates was on target (R3 correction), and vf has
   to regulate the same one.

**Risk L–M.** More gain means more noise in the dark. The ISP-gain/sensor timing is aligned by the kernel, since the
gain travels with the sync block (ISP_NIGHT_SPEC 6.2; 2-frame lag RUN3_ISP 4.2.1 **[D]**).

### R7. AWB writes (vf-capture)

- Output path: R2 (Q12 to 0x374/0x378).
- **CCM.** Hold the base's 4277 K matrix in `vendor`.
  - The vendor's CCM is not the PQBin CCM at the text CT, and no simple saturation of it fits better than ±45/256
    (RUN3_ISP 4.2.3 **[D]**).
  - Do not implement ISP_NIGHT_SPEC 8.2 step 5 (mired interpolation × saturation) before a daylight capture exists
    (5.7).
  - If a CCM is ever written: 0x1480, memory order c00 c01 c10 c02 c11 c12 c20 c21 c22, s12 × 512, rows summing to
    512 (SC6 **[V]**).
- **ELSC.** Hold the base set. The coefficients follow the CT and the derived block 0x4e4…0x573 has known formulas
  (RUN3_ISP 4.2.2 **[V]**), but only 4 CT sets exist.
- **Accuracy.** vf's AWB lands R −0.8…−3.6 % / B +6.3 % against the vendor in this room (section 1 **[D]**), slightly
  bluer. That is fine for a first test. Optional: add the vendor's lit-room point (4277 K: R 1.824, B 2.082) to the
  calibration polyline **[I]**.
- `isp.awb_apply` default → 1 once `vendor` has passed V4. With 0, the base's fixed lamp-light gains stay, which is
  wrong in daylight **[I]**.
- **Risk M.** Colour has not been compared in daylight.

### R8. Day/night telemetry and the run3 replay (vf-capture)

- **Already right** **[D]** (code) = vendor **[V]**:
  - leaving a forced mode re-arms from the applied state;
  - counters reset at every switch;
  - validity C → B → A.

  For run3's case (forced night for 123 s, then auto) this code gives the vendor's 40 ticks, 4.0 s.
- **Fix (bug, [D] code).** The intent is that the dwell is satisfied on a return to auto: `run_algorithms` calls
  `dn_force(&I.dn, I.dn_applied, now − dwell)` with the comment "re-arm (4.3)". But `dn_force` stores
  `last_switch_ms` only when the state changes. The earlier forced switch has already set the state, so
  `last_switch_ms` stays at the time of the forced switch. If the owner goes back to auto within `isp.dn_dwell_s`
  (60 s) of forcing a mode, vf keeps IR on for up to the rest of the dwell; the vendor switched after 4.0 s.
  - Fix: a `dn_rearm(d, state, now − dwell)` that sets `last_switch_ms` unconditionally. Use it at the auto
    re-arm only.
  - Test: force night, set auto after 5 s in a lit scene. Expect DAY after 40 ticks.

  This matches RUN3_TRACE 5.5 item 7: keep the dwell only between automatic switches.
- **Add.**
  - In forced modes, compute the tick inputs for the status only, never to decide.
  - In `dn_state`, keep the term that fired (`bright`, `BG<0.8`, `BG<0.9&diff>0.1`, `very_dark`, `grey`, `red`) and
    the count source (C/B/A) with its value.
  - `status_part`: publish them (RUN3_TRACE 5.5 item 9 **[I]**). A forced night in light would then show "day
    condition on every frame".
- **Test.** `tests/test_algo.c t_dn_replay` reads `spec/isp/dn_run{1,2}.csv`. Add run3:
  - `spec/run3/trace/dn_ticks_run3.csv` has another column order: convert it, or add a parser;
  - it contains the first recorded night → day switch (40 ticks, SC4) and 3,426 DAY ticks without a night count.
- **Risk L.**

### R9. AI frame contract (vf-npu, headers shared with vf-capture)

| Header item | Now | Change | Evidence |
|---|---|---|---|
| `vf_frames.h` ring | `VF_RING_AI "ai.nv21"`, kind NV21 by default | `"ai.nv12"`, `VF_KIND_NV12` | VPSS ochn pix_fmt 0 = NV12, U first **[V]** (RUN3_NPU_UMAP 2.1; frames fit 0.66/0.355 vs ≥ 2.2) |
| `vf_frames.h` RGB size | `VF_AI_FRAME_RGB` = 640×360×**3** | 640×360×**4** = 921,600; add `VF_KIND_RGBX8888` in `vf_ring.h` if an RGBX ring is used | xmcl input RGBX8888, 921,600 B **[V]** (SC7) |
| conversion | not specified | BT.601 **full range**: R = Y + 1.402(V−128), G = Y − 0.344136(U−128) − 0.714136(V−128), B = Y + 1.772(U−128); byte order R,G,B,X with X = 0; chroma upsampling nearest or bilinear (indistinguishable **[U]**) | RUN3_NPU_UMAP 2.2 **[V]** (47 night rows bit-exact) |
| field of view | meta[2]/[3] "field of view" | the whole 2304×1728 sensor, squeezed 4:3 → 16:9 (x ÷ 3.6, y ÷ 4.8), no crop: meta[2] = 0, meta[3] = 10000 \| 10000<<16 | RUN3_NPU_UMAP 2.3 **[V]** page + **[D]** Spearman 0.997 |
| network rows | – | the model reads AI rows 0…351 only (pad row 352 and column 640 = 0). Nothing below AI y = 352 (sensor row 1690) is ever detected | RUN3_NPU_UMAP 1.4 **[V]/[D]** |
| `vf_ring.h` comments | `VF_KIND_NV21` "(VPSS pixel format 2)"; line ~782 "vf-npu converts NV21 straight from the ring" | pix_fmt 2 is YUV-SP422 (VI channel and VPSS pipe); the AI channel is NV12 | RUN3_NPU_UMAP 3.2 **[V]** |

The producer side needs no change: VPSS(1,2) is configured as recorded (USER mode, depth 1 **[V]**).
- Who converts: NPU_AUDIO_SPEC §5 already lists the options.
- The VGS job (336-B task, dst pixfmt 0xcd, stride 2560, about 4.4 ms of hardware time **[V]**) matches the vendor
  bit for bit.
- A CPU conversion now has an exact definition.
- **Risk L.** No consumer exists yet.

### R10. vf-npu post-processing recipe (normative where [V]/[D])

1. **Tensors** **[D]** (model file, sha256 ee5e8a09…). Layout **[V]** (dump, xmcl page):

   | Head | Offset in work mem | Grid W×H | Ch (padded) | Bytes | Scale | zp |
   |---|---|---|---|---|---|---|
   | box s8 | 0x20000 | 80×44 | 4 | 14,080 | 0.0708858 | 2 |
   | cls s8 | 0x70000 | 80×44 | 2 (4) | 14,080 | 0.229784 | 255 |
   | box s16 | 0x30000 | 40×22 | 4 | 3,520 | 0.0634158 | 0 |
   | cls s16 | 0x60000 | 40×22 | 2 (4) | 3,520 | 0.555299 | 253 |
   | box s32 | 0x40000 | 20×11 | 4 | 880 | 0.0989383 | 0 |
   | cls s32 | 0x50000 | 20×11 | 2 (4) | 880 | 0.491041 | 251 |

   Each tensor is HWC with 4 bytes per cell and row stride W × 4. Physical address = npu_work_mem + offset. The
   person/pet model uses work bytes 0…0x14E000 only.
2. **When to read.**
   - After the 5th WAIT_IRQ of a run.
   - The analysts' "8.3 ms window" applies to the vendor's continuous 20 fps schedule. vf-npu starts each inference
     itself, so the outputs stay valid until **its own** next INFERENCE **[D]**.
   - `npu_work_mem` is mapped cached by the vendor. Either invalidate 0x20000…0x73700 (`MMB_FLUSH_DCACHE_DIRTY`;
     clean + invalidate **[I]**), or copy the 36,960 B through an uncached map: about 2.5 ms at the measured
     11–24 MB/s **[V]** speed.
3. **Dequantise / threshold.** real = (q − zp) × scale. For the class heads compare `q ≥ q_thr`, with
   q_thr = ceil(zp + logit(conf)/scale) (R11).
4. **Decode** **[I]**: YOLOv8 dist2bbox with reg_max 1.
   - Centre ((gx+0.5)·s, (gy+0.5)·s).
   - l, t, r, b = (q − zp)·scale·s.
   - Clip to 640×352.
   - The value ranges fit, but no positive cell was ever captured.
5. **NMS** per class, IoU 0.45, at most about 20 boxes **[I]**. The vendor's values are not published (svp page
   0.00 **[V]**).
6. **Validity check.** The class padding bytes must be constant. The constant is **[U]**.
7. **Class order** person = 0, pet = 1 **[I]**.
8. **Coordinates.** Report in 1/10000 of the sensor through the FOV meta (R9).
9. Reference implementation: `spec/run3/npu_umap/scripts/npu_decode.py`.

**Gating unknown, not in run3 (xmtrace 1.1)** **[U]**: the INIT_CFG context (216 B, net_info 1,736 B at
ctx+0x5c, third-party claim) and the 24-byte DDR-protect struct (NPU_AUDIO_SPEC 1.9). Without them vf-npu cannot
run the model without the vendor runtime (5.1).

**Risk M.**

### R11. Detection thresholds against the quantisation caps (vf-npu, `vf_ctl.h`)

- **Caps** **[D]**: stride 8 ≤ 0.500, stride 16 ≤ 0.752, stride 32 ≤ 0.877.
- **Reachable stride-8 scores** **[D]**: 0.285 / 0.334 / 0.387 / 0.443 / 0.500 for q = 251…255.
- **Registry defaults**:
  - `npu.person_score` 500: stride 8 fires only at q = 255, and only with `≥`.
  - `npu.pet_score` 550: q_thr = 256 for stride 8, so the stride-8 pet head is **off** **[D]**.
- **Effective q thresholds** (s8/s16/s32) **[D]**:

  | conf | s8 | s16 | s32 |
  |---|---|---|---|
  | 0.25 | 251 | 252 | 249 |
  | 0.30 | 252 | 252 | 250 |
  | 0.35 | 253 | 252 | 250 |
  | 0.40 | 254 | 253 | 251 |
  | 0.45 / 0.50 | 255 | 253 | 251 |
  | 0.55 | – | 254 | 252 |

**Change.**
- vf-npu compares per head in the q domain, as above.
- `vf_ctl.h` documents that only these steps exist.
- Defaults pending a capture with persons **[I]**: person 400, pet ≤ 500.
- Pet events are noise for the elder-care use and could default to off. That is an owner decision.
- The vendor's `.data` record (… 55, 51 …) may be thresholds of 0.55/0.51 **[I]**. If so, the vendor's stride-8 head
  never fired.

**Risk M.** False alarms against missed persons, untested.

### R12. Night input (vf-npu)

- The AI frames at night are exactly grey (R = G = B **[V]**).
- In IR the vendor logged `PetDetection` twice while a human face filled the picture, and `HumanDetection` never in
  the whole run **[V]**. Whether that is the class order, an IR misclassification or a disabled vendor setting is
  **[U]**.
- vf-capture sets `VF_AIF_NIGHT` in the AI meta (`vf_frames.h`, already defined).
- At night vf-npu should report a "pet" as an unclassified presence, or require a higher person score **[I]**, and
  log night detections separately until 5.2 has data.
- **Risk M.**

### R13. vf-audio device configuration (new daemon; `vf_audio.h`, `vf_ctl.h`)

**Recorded configuration to replay** **[V]** (`cap/umap_*` ai/aio/ao pages; calls in NPU_AUDIO_SPEC 2.2):

| Part | Configuration |
|---|---|
| AI | ADC0, 8 kHz, mono, 16 bit, frame_num 16, 160 samples (20 ms), queue mode, single-ended input; ADC boost 15 dB (log "Set mic volume: 15"), digital 0 dB; DMA ring 0x3F5CB000, cb_size 1,280 |
| VQE v1.1.2 (enabled by `'Z' 0x0b {0,0,1,1}`) | HPF 80 Hz; AGC level −6, boost 20, floor −100, ratio 12, attack 8, release 20; AEC with ec_source AO0; ANR max_sprs_gain 6, sprs_level 2; vad/wns/eq/dereverb off |
| AO | DAC0, 8 kHz, mono, frame_num 10, 160 samples; DAC −1 dB (log "Set speaker volume: −1"); DMA ring 0x3F5D0000; speaker ring acomm 0x1f0200 (7,460 B, app-allocated) |

**Caveat.** `aec_fail 1` / `enable_ec n` on all six pages **[V]**: the AEC may not run (section 2). Do not rely on the
kernel AEC for talk-back until 5.5 has tested it.

**Fixes.**
- `vf_audio.h VF_RING_PCM_RATE` 16000 "(UNVERIFIED)" → **8000**. If YAMNet needs 16 kHz, say that the 8 → 16 kHz
  resample is done in software.
- `vf_ctl.h`: define `audio.mic_gain_db` 0 as the vendor's 15 dB boost and `audio.spk_volume` 70 as the vendor's
  −1 dB (or state the mapping) **[I]**.
- Make the AGC and ANR settable. ANR and AGC can suppress or pump a faint voice, which matters for a fall monitor
  **[I]**.

**Risk M.**

### R14. Speaker amplifier and prompt (vf-audio)

- GPIO 17 is the amplifier enable, active high.
- The vendor sets it at an RTSP PLAY with `audioback` and **never clears it**. In run3 it was on from 08:15:17.5 to
  the exit (~437 s) with nothing played (`fifout_rok 0`) **[V]**.
- vf-audio:
  - amplifier on at the first talk datagram;
  - off at `VF_TALK_F_END`, or `VF_TALK_IDLE_MS` after the last datagram;
  - keep the vendor prompt's 0.50 s between amplifier-on and the first sample (NPU_AUDIO_SPEC 2.5 **[V]**), by
    buffering or dropping **[I]**.
- v0.8 has no `/mnt/data/ready4pairing.pcm` (ENOENT, "fail to read audio file" **[V]**), so there is no start-up
  prompt.
- **Risk L.**

### R15. RTSP audio and the ONVIF back channel (vf-rtspd + vf-audio)

- The vendor server offers `…/profile.0/track1` (video), `track2` (audio) and `audioback`.
- Clients used `audioback` (UDP) twice in `cap/main-current` **[V]**:
  - session `6d78fac2…` at 08:14:01, in the boot instance before the recording started;
  - session `bacecc92…` at 08:15:17, in the recorded app.

  The app log shows `[BC] SETUP audioback track, transport=UDP` and `PLAY: audback.enable=1 … speaker enabled
  (UDP)`.
- `vf_rtspd.c` has no audio at all **[D]** (code).
- Add:
  - an audio track: PCMU/8000 from `mic.pcmu`;
  - a recvonly back-channel track: ONVIF `Require: www.onvif.org/ver20/backchannel`, RTP PCMU →
    `vf_talk_send()`, UDP and TCP-interleaved.

  Protocol details are **[I]**; the vendor's codecs are not in the log **[U]**.
- Digest authentication and the session limits stay as they are.
- **Risk M.** This adds a new parsing surface.

### R16. Sound detection (whoever runs YAMNet)

- The vendor's YAMNet (5 classes, threshold 8.0 each **[V]**) logged "Sound detected: dog" 37 times in this lit room
  (26 events, in bursts every 3–9 s). It logged none in the dark runs1/2 **[V]**.
- The likely source is the ceiling fan, whose light was on **[I]**.
- Do not port the vendor thresholds. Use per-class thresholds with persistence. For elder care only "Help Calling"
  (and perhaps glass breaking) matters **[I]**.
- Collect the mic audio for this (5.6).
- **Risk L** (design).

### R17. vf-capture's start guard vs vf-npu / vf-audio

- `main.c media_owner()` refuses to start (exit 79) when any other process holds one of `media_devs[]`. That list
  includes `/dev/npu.0`, `/dev/vgs`, `/dev/ai`, `/dev/ao`, `/dev/acomm` and `/dev/mmz_userdev` **[D]** (code).
- vf-npu and vf-audio will hold exactly these. Every vf-capture restart (75 on a restart key, 69 after a stall) would
  then loop on 79 while they run.
- Fix: exempt vf's own daemons, by their pid files in `/run/vf` plus `/proc/<pid>/comm`. Keep refusing the vendor
  app, S99camera and unknown holders **[I]** (design).
- **Risk L.**

### R18. MJPEG snapshots (vf-capture, D15)

- The rc and jpege pages show channel 2 as MJPEG **fixqp** with fix QP 0 and "qfactor 0", never started **[V]**
  (`npu_umap/crosscheck.csv` X18).
- vf-capture's D15 replays this channel when `jpeg.fps` > 0. What qfactor 0 produces is **[U]**: possibly the lowest
  quality, or rejected.
- Before turning snapshots on, either set a quality through the MJPEG RC parameters (the offset is **[U]**), or run
  CAMERA_TEST V6c with a visual check of `snap.jpg`.
- **Risk L–M.** Only with `jpeg.fps` > 0, which is off by default.

### R19. Stale comments, registry texts, docs and tests

| Where | Now | Fix |
|---|---|---|
| `capture/src/motor.c` header; `include/vf_isp_api.h` (host->ir_request) | "the write sleeps ~10 ms" / "a 10 ms write" | **12.3–13.7 ms**, in all 10 switches of 3 runs **[V]** |
| `capture/src/xm.h` | `BE_SYNC_GAIN` "DGN gains [INFERRED meaning]"; `BE_GAMMA_EN` "[INFERRED: gamma]" | ISP digital gain, Q12 **[V]**; gamma **[V]**. Add the run3 field names (R2) |
| `capture/src/isp.c` isp_prepare | `0x100 /* 1.0 in 8.8 ... [INFERRED] */` | Q12 (R2) |
| `include/vf_ctl.h` | `isp.be` "regs = the live register values (until a captured image exists)"; `isp.gamma` "(BE+0x2124, INFERRED)"; `isp.awb_apply` "(BE 0x38c/0x390 gain format INFERRED)" | a captured image exists (R1); gamma **[V]**; WB at 0x374/0x378 Q12 (R2) |
| `capture/DEVIATIONS.md` | D11 "the BE window contents are not known"; D12; D13 | D11: known for the vendor's two states (`vendor` mode); D12: not needed with `vendor`; D13: the vendor's re-arm and 40-tick return seen in run3 |
| `CAMERA_TEST.md` | V4 knows `regs`/`none`/`zero`; V4b pass rule "`exp_lines` 1875 with code 127 in a dark scene"; V5 | add the `vendor` stage (first); 2245 lines after R6; V5: with `vendor` the night picture must be grey (U = V = 128), with `regs` it will be colour |
| `capture/tools/gen_vseq.py` / `tests/xm_compare.py` | ISP_OPEN_PIPE sent byte-exact including +173 0xfc | +173…+175 are uninitialised padding (0xfc run1/run2, 0xd8 run3 **[V]/[D]**): mask them in the compare, and sending 0 is allowed |
| `README.md` | "VPSS(1,2) 640x360 (for vf-npu, later)" | add "NV12, full sensor FOV (anamorphic)" (R9) |

---

## 4. Spec corrections (section → now wrong → fix)

### 4.1 ISP_NIGHT_SPEC.md

| § | Wrong now | Fix |
|---|---|---|
| 0, 4.3; task brief; project memory | auto after a forced night → DAY "at once" | 40 qualifying ticks: 3.90 s from the first tick, 3.996 s from the command **[V]** |
| 3.2 | OPEN_PIPE "+0xac 0xfc00 (63x = route max gain)" | the builder writes +0…+171, u8 +172 (bus) and u32 +176 only; +173…+175 are stack padding (0xfc run1/run2, 0xd8 run3) **[V]/[D]** |
| 3.4 (kernel areas) | 0x38C/0x390 "most likely WB × ISP digital gain [I]" | ISP digital gain only: Q12, 4 equal values **[V]**, kernel-patched 2 frames late **[D]**. WB is at 0x374 (R<<16\|Gr) / 0x378 (B<<16\|Gb), Q12, written by the app directly **[V]** |
| 3.4 | regs_info "{update, u8 delay_frame_num, …}" | all 8 fields are u32 (32-byte records) **[V]** |
| 3.4 (end) | "No offset inside the windows is verified [U]" | located: WB, DGN enable **[I]**, ISP dgain, ELSC + derived block, chroma pair 0x8c2/0x8c3, DRC curve 0x1174, CCM 0x1480 + enable 0x1474 bit 31, CSC 0x1492, statistics window 0x00e4; see `run3/isp/be_field_map.csv` **[V]/[I]** |
| 3.4, 10.1, 12.2 | LUT at 0x2128 "most likely gamma [I]" | the PQBin gamma at every 4th node, day/night **[V]** |
| 3.5 | +0x0000 "u64 frame counter" | always 0 **[V]** |
| 3.5 | zones "probably R, G, B, G [I]" | c0/c1/c2 = R/G/B, c3 = c1 **[V]/[D]** |
| 3.5 | +0x16C0 "256 B", +0x17C0 "24-bit value" | a 64 × u32 histogram (24-bit saturating) and its overflow count **[V]**. hist word 1023 = the clipped share **[V]** values / **[I]** meaning |
| 3.6 | "AWB changes reach the DGN gains" | WB goes to 0x374/0x378 directly; the rest of the prediction holds **[V]** |
| 4.1 step 2 | "After 13 ms: ISP_IrSwitchToIr"; import "3–5 ms" | the 12.3–13.7 ms is the blocking motor write; the PQBin fopen follows 0.2–0.3 ms after it returns; import 1.5–4.7 ms warm, 22.3 ms cold **[V]** |
| 4.2 | "CCM flag 0 (CCM most likely off) [I]"; isp+0x108/+0x11C "window/crop [U]" | CCM enable bit 0x1474 bit 31 = 0 at night **[V]**; the text then prints the manual CCM while the BE keeps a disabled auto CCM **[V]**; isp+0x108/+0x11C = the AF windows (text 2016 × 1280 at night) **[I]** |
| 6.1 | "Max exposure = VTS − 4 = 2246 lines" | the vendor's maximum in use is 2245 lines = 49,888 µs (floor of 49,911 µs / 22.222 µs) **[V]** |
| 6.2 | dev_addr 0x60 **[I]**; the ISP gain "1 frame old" | 0x60 **[V]**; in the DMA-ed slots the ISP gain is 2 frames old **[D]**; update flag only on changed data, 72/72 **[V]** |
| 7.1 | route "ends at 63×" | the status text's route ends at again 15.75 × ISP dgain 4.996 ≈ 78.7×, against 63× in the PQBin: open **[V]** |
| 7.3 step 1 | Y = mean over zones, centre weights | [DN]: Y = 64·Σ j·h[j]/Σ h over the 1024 histogram words, ÷ 256 (zones 7.7 % lower) **[V]**; AE: the weighted mean of R3's correction **[D]/[V]** |
| 7.3 step 2 | T interpolated in log2(ISO) | linear in ISO, rounded, with ISO = floor(100 · sys_gain/1024) **[I]** (one distinguishing point) |
| 7.3 step 2 | highlight protection: T lowered by up to 8 | the vendor does not change T for it: the weights of its measure (R3's correction) are its highlight priority **[D]**; added 2026-11-29 |
| 7.3 step 4 | a write shows "about 3 frames later"; update every 3rd frame | 4–5 frames after the frame start whose statistics decided it: slot taken at n+1, sensor records written at n+2 (xm_isp.ko), statistics at n+4/n+5 **[D]**; B1 of run3 shows 4 **[I]**; added 2026-11-29 |
| 7.3 step 5 | "darkening steps wait 8 frames, brightening steps apply at once" | the other way round: too **dark** for 8 frames (black delay) before AE brightens, too bright: at once (white delay 0); stock app 0x5271e8, 0x526c34 **[D]**; added 2026-11-29 |
| 7.3 step 6 | anti-flicker maximum 1875 / 1800 lines; "cap at 15.75× with ISP gain 1× until the DGN format is captured" | the vendor runs 2245 lines with anti-flicker on **[V]**; the ISP gain format is known (Q12 at 0x20ac) **[V]** |
| 8.1 (end) | "the only gain fields whose location is proven are 0x38C/0x390 … WB × ISP [I]" | WB 0x374/0x378; CCM 0x1480 (s12 ×512, order c00 c01 c10 c02 c11 c12 c20 c21 c22) + enable bit; the text CCM is sign-magnitude in day and two's complement at night **[V]** |
| 8.2 steps 5–6 | CCM = mired interpolation × saturation; gains "to the DGN block by way of the sync block" | the vendor's CCM is not that (±45/256) **[D]**; WB to 0x374/0x378 and CCM to 0x1480, both directly in the slot **[V]** |
| 8.3 | night grey by CCM rows [77 150 29] or CSC U/V = 0; WB to the IR balance | vendor: CCM enable 0 + chroma pair 0x8c2/0x8c3 = 0, CSC unchanged **[V]**; the vendor keeps its AWB running at night (B2 1.19/2.24) **[V]** (vf's 1.0 is a choice) |
| 9.2 | dark-room inputs only | add the lit room: IR + lamp RG 0.91–0.94 / BG 0.71–0.76 (a day condition on every tick); warm-light day RG 0.56–0.61 / BG 0.46–0.50, luma 40–66 **[V]** |
| 9.4 item 2 | "luma = the AE's Y (the vendor's scale)" | luma = floor(ori_avg/256) with ori from the histogram **[V]**; item 5: add the count source (C/B/A) |
| 10.2 A/B | to be done | done for the ISP by run3 (mmzdump + `/proc/umap`). The per-frame snapshot series (B) is still needed for the AE law (5.4) |
| 10.3 step 3 | "set the colour path to grey (CCM rows equal / CSC chroma 0)" | swap to the captured night base (chroma pair 0, CCM enable 0) **[V]** |
| 12 | items 1, 2, 4, 5, 6 open | 2, 4, 6 done; 5 → AF windows **[I]**; 1 partly (CCM, CSC, DGN located; NR, sharpening and demosaic windows still **[U]**) |

### 4.2 BRINGUP_SPEC.md

| § | Wrong now | Fix |
|---|---|---|
| 2 / `gen.py` | thread roles by order of first appearance | by behaviour: a warm boot (`/tmp/booted`) has no `ptz_calibration` thread, and run3 adds an RTSP back-channel thread **[V]** |
| 3 / 4 timeline | the cold-boot timing only | warm boot: no calibration, everything 14.09 s earlier, the 30 s pre-probe wait unchanged **[V]** |
| 5.3 | 0x3DECC000 / 0x3DECD000 "isp_be_stat (INFERRED)" | 0x3DECC000 = `isp_fe_stat` (8 B used), 0x3DECD000 = `isp_be_stat` (2 × 0x17C8) **[V]**; full map of 56 MMBs in `run3/npu_umap/mmz_map.csv` |
| 5.4 (and its enum note) | pix_fmt 2 = NV21 **[I]** | pix_fmt 2 = YUV-SP422 (VI channel, VPSS pipe); pix_fmt 0 = NV12 (output channels) **[V]** |
| 5.6 | OPEN_PIPE "+173 0xfc ?" | padding **[V]/[D]** |
| 5.7 | frame +112/+120 "kernel addresses" | `VbPool_supC` + 0x100 × block index (+0x58) **[D]** (two examples) |
| 5.8 | chn 2 rc mode 8 meaning **[I]**; v0.7 RC values | MJPEG fixqp (fix QP 0, "qfactor 0", QP 10…51) **[V]**; v0.8: HD 3072 kbit/s, QP 26–40, I-QP 26–40 **[V]** |
| 5.9 | RGN 0xc0 "ARGB1555/4444 UNKNOWN" | ARGB1555 **[V]** |
| 5.11 | the start-up prompt plays `ready4pairing.pcm` | v0.8: the file is missing (ENOENT), the amplifier is on 2.5 s, and no ACOMM user ring is made **[V]** |
| 10 | run-to-run noise list | add the kernel-returned `GET_RC_PARAM` words +252/+268 (changed by 0x10000 in run3) **[V]** |

### 4.3 NPU_AUDIO_SPEC.md

| § | Wrong now | Fix |
|---|---|---|
| 1.1 / 1.4 | the app log "dims=[6,2,44,80]" for all outputs | a print bug **[I]**; grids 80×44 / 40×22 / 20×11 (input 640×352 + pad) **[D]/[V]** |
| 1.7 | pix_fmt 0 "chroma order cannot be checked"; RGBX order unknown | NV12 **[V]**; R,G,B,X with X = 0 **[V]**; VGS = BT.601 full range **[V]**; the AI image = the whole sensor field, anamorphic **[V]/[D]** |
| 1.9 | RGBX order, NV12 vs NV21, NPU outputs open | the first two are answered; the output layout is answered, but the class tensors are still missing (the dump is time-smeared) **[V]** |
| 2.4 | "the canceller is in user space" | the kernel VQE (HPF, AGC, AEC, ANR) is also enabled on the mic channel, but `aec_fail 1` / `enable_ec n` leave the AEC status **[U]** **[V]** |
| 2.5 | the prompt is played | not in v0.8 (file missing) **[V]** |
| 2.6 / 2.7 | "the RTSP back-channel, if the vendor server offers one (unknown)" | it does: an `audioback` track over UDP; PLAY switches GPIO 17 on and nothing switches it off **[V]** |
| 3.1 | 0xc0 ARGB1555 or 4444 | ARGB1555 **[V]** |
| 5 | `VF_RING_PCM_RATE` 16 kHz | 8 kHz **[V]**. `VF_AI_FRAME_RGB` × 4 and kind NV12 confirmed **[V]** |
| new | – | the vendor YAMNet's false "dog" (37×) in the lit room **[V]**; mic boost 15 dB, DAC −1 dB **[V]** |

### 4.4 The task brief (orchestrator facts)

| Fact | Result |
|---|---|
| RGBX R,G,B,X (X = 0) | **[V]** |
| NV12 | **[V]** |
| 0x374 WB | **[V]** |
| 0x384 = 1 | **[V]** (enable **[I]**) |
| 0x38C ISP dgain | **[V]** (Q12, 2 frames late) |
| CCM order with elements 2/3 swapped | **[V]**, night included (row sums 90/90) |
| 0x20CC / 0x20F4 | **[V]** |
| steady slots differ only at 0x1858/0x2120 | **[V]**, not while AE or AWB move |
| "the app set DAY immediately when switched to auto" | **wrong**: 40 ticks, 4.0 s **[V]** |

---

## 5. What the next recording (xmtrace 1.2, dark room, talk-back) still has to answer

Ordered by what each answer unblocks.

1. **NPU context structs (gates vf-npu, R10).**
   - At `NPU_INIT_CFG`, copy 216 B at `*(u32*)arg`, plus 1,736 B at `*(ctx+0x5c)`.
   - Copy the 24-byte DDR-protect struct before and after every GET/SET in the first 5 frames.
   - Run this once in day and once at night.
2. **Intact NPU outputs with a person (R10–R12).**
   - On the return of the vision thread's 5th WAIT_IRQ, copy the six output ranges (36,960 B; RUN3_NPU_UMAP 1.9)
     at ≥ 1 Hz.
   - Scene: a person walking, sitting and lying down, in day and in IR, with the app log. Note whether
     HumanDetection is enabled in the vendor settings.
   - This answers the class order, the box decode, the padding byte value, the score distribution and the vendor's
     event thresholds against HumanDetection/PetDetection.
3. **Day → night in auto, in a dark room (R3, R4, R8).** Lamp on → lamp off → on again, all in auto, with `m`
   marks. This answers:
   - the grey, very_dark and red tests, the 30-tick count and the dark boundary 20/21;
   - the night AE from +0.1 s (the ticks run in auto);
   - a dark-room night BE base, to check "only dynamic fields differ" **[I]**;
   - histograms with the DRC curve, for the DRC law.
4. **Per-frame BE and statistics (R6).** Snapshot every slot after `ISP_PUT_ALG_BUFF` and the stat half after
   `GET_STAT_BUFF` (keyed on the remap results) for 10 s around each switch and in a step scene (a card over half
   the lens). This answers:
   - the AE control law (speed, highlight term, the "error" field);
   - the ISP-gain lag;
   - a forced DAY in the dark: which gain limit applies, 63× or 78.7×;
   - the per-ISO words at ISO 400–3200 (dim light);
   - the target law, linear or log2.
5. **Talk-back (R13–R15).**
   - Send a known signal (1 kHz 3 s, silence 3 s, sweep, speech) to the vendor's `audioback` over UDP and
     TCP-interleaved, in 3 bursts with `m` marks. Play a known sound into the mic during one burst.
   - Record: the SDP / codec; the speaker acomm ring 0x1f0200 at 0x3F5D2000 (sample the 164-B header and the frame
     headers at ≥ 50 Hz); the AO calls (pause/resume/VQE); the GPIO 17 timing; "Set speaker volume"; the AI EC
     frames (0x0c/0x0e?); whether `aec_fail` changes; the WebRTC AEC errors.
   - Follow the value pointer at +8 of `SET_DEV_PARAM` (0xc00c5a0f / 0xc00c5806) for the real ADC/DAC gain values.
6. **Mic ring and the "dog" (R13, R16).**
   - Sample the mic ring header and frames at 0x3F5CC000, to fix vf-audio's reader (40-B meta + 320-B frames
     **[I]**).
   - Switch the ceiling fan off and on within one session, with marks, to see whether the YAMNet "dog" follows it.
7. **Daylight with colour (R7).**
   - Window light, 5000–6500 K, plus a darker day scene. This gives the CCM-from-CT law, the WB and ELSC at a
     daylight CT, and whether the DRC stays at identity in a dark day.
   - Take `/proc/umap/isp` and the BE dumps as in run3.
8. **The vendor's own route into auto (R8).** Use the app's own command (or irMode) instead of the tracer's IRCTL,
   to see whether 0x7b74dc is re-armed. An exhaustive disassembly search for writers is the alternative.
9. **Small items.**
   - VGS `'J' 0x06` (336 B): follow the user pointer at +332 (the detection box struct, for an OSD later).
   - The VENC `GET_RC_PARAM` words +252/+268.
   - Start MJPEG channel 2 once, to see what qfactor 0 produces (R18).
10. **Keep** from run3: `[DN]` lines, `/proc/umap/*` per phase, mmzdump of BE/FE/stat/proc, SHA256SUMS.
    - Take the NPU ranges only, never the 2 MiB block: it is time-smeared at 11–24 MB/s.
    - For vf itself: in the first vf RAM test, mmzdump the slots vf-capture hands over and compare them with
      `be_day_base.bin` / `be_night_base.bin`. Only the R2/R5/R6/R7 fields may differ.

---

## 6. Files of this delta (`spec/run3/delta/`)

| File | Content |
|---|---|
| `scripts/r3d_lib.py` | MMZ1 reader, slot/stat helpers, a parser for the ISP library's `\|` tables |
| `scripts/r3d_checks.py` | SC1–SC7 → `spot_checks.json` (prints a summary) |
| `scripts/r3d_awb.py` | vf's AWB arithmetic on the run3 statistics against the vendor gains → `awb_vf_vs_vendor.json` |
| `spot_checks.json` | every per-sample row of SC1–SC7 |
| `awb_vf_vs_vendor.json` | 12 samples: the vendor's R/B/CT, vf's R/B/CT, zones used, grey-world gains |
| `SHA256SUMS` | sha256 of the above and of this document |

Regenerate (a few seconds, standard library):

```
python -I C:\cctv-1\sdimage\vf\spec\run3\delta\scripts\r3d_checks.py C:\cctv-1\sdimage\vf\spec\run3\delta\spot_checks.json
python -I C:\cctv-1\sdimage\vf\spec\run3\delta\scripts\r3d_awb.py C:\cctv-1\sdimage\vf\spec\run3\delta\awb_vf_vs_vendor.json
```
