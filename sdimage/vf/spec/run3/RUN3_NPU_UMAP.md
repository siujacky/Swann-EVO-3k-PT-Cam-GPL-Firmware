# run3-lit: NPU outputs, AI frames and the /proc/umap status pages

2026-11-29. Analysis of the run3-lit recording (cctv-sd v0.8, maintenance boot, room light on, camera looking
at the ceiling). Nothing was run on the camera for this document and no recording file was changed.

- **Inputs** (read only; `SHA256SUMS` checked, all 20 files OK): `sdimage/xmtrace/captures/run3-lit/`
  - `npu_A_litday.mmz` (a0344836…7dbe), `frames_{A_litday,B_night_lit,C_auto_after_night}.mmz`,
    `umap_{A1,A2,B1,B2,C1,C2}_*.txt`, `isp_*.mmz` (only used for two cross-checks), `xmtrace.bin`,
    `main-current`, `session.txt`, `sysinfo.txt`;
  - the recording driver log `rec.log` (session scratchpad `run3lit/`);
  - stock files: `extract/data/models/yolov8_person_pet_640x360_rgb888hwc.bin` (700,088 B, sha256
    ee5e8a09…cdd5) and `extract/app/swann_2505ac` (sha256 56319964…3dceb, the build that ran in run3).
- **Earlier specs cross-checked:** `sdimage/vf/spec/BRINGUP_SPEC.md` (BS) and `NPU_AUDIO_SPEC.md` (NAS).
- **Data and scripts:** `sdimage/vf/spec/run3/npu_umap/` (section 5). `npu_umap/img/` holds rendered frames
  that show a person: keep them local, never publish them.

**Evidence marks** (every claim carries one):

| Mark | Meaning |
|---|---|
| VERIFIED | seen in the recorded data (a status page, a buffer dump, the app log, the trace) |
| DERIVED | computed from data or from the stock model/app files (parsing, fitting, arithmetic) |
| INFERRED | plausible reading, not proven by the data |

**Times.** Local time = 08:14:08 + (CLOCK_MONOTONIC − 84.96 s) (session.txt `start`; ±1 s). Trace time
t = monotonic − 84.97 s. Dump moments: frames_A 08:15:28.0, npu_A 08:15:37.5 (t = 89.5 s), frames_B
08:18:22.3, frames_C 08:20:39.2. Phases: A lit AUTO/day 08:14:44–08:18:01, B forced NIGHT 08:18:01–08:20:08,
C AUTO, set DAY by the app at 08:20:08.

---

## 0. Results in short

1. **NPU outputs** (DERIVED from the model file; layout VERIFIED in the dump and on the xmcl page): three
   (box, class) pairs on square grids **80×44, 40×22, 20×11** (strides 8/16/32). The network sees only rows
   0–351 of the 640×360 image (VERIFIED: zero pad row and column in the work buffer), so the grids are 44/22/11
   rows, not 45/23/12. Each tensor is HWC uint8 at `npu_work_mem + seg × 64 KiB`, 4 bytes per cell (2 class
   channels + 2 padding bytes). Box = 4 distances l, t, r, b in grid units (no DFL); class = logits.
   Table in 1.2.
2. **Quantisation caps the scores** (DERIVED): the class zero points 255/253/251 limit the stride-8 head to a
   score of at most **0.500**, stride 16 to 0.752, stride 32 to 0.877. Thresholds must be chosen with that in
   mind (1.7).
3. **The NPU dump holds no usable class scores** (VERIFIED): reading 2 MiB through `/dev/mem` takes ~90–190 ms
   (11–24 MB/s), i.e. about three inferences, and the first layers of each inference overwrite the output
   segments (DERIVED). Only the stride-8 box tensor of the previous frame survived. **No detection can be
   asserted or excluded from it**; the stride-8 box field shows no object signature at the head position
   (1.6). The vendor logged **no HumanDetection** in the whole run and **PetDetection twice in phase B**
   (night, a face in the centre of the picture).
4. **AI image** (VERIFIED): RGBX byte order R, G, B, X and VPSS frames NV12 (U first) in A and C; X = 0 in
   all three phases; B (night) is exactly monochrome, so its byte and chroma order cannot be observed. The VGS converts with **BT.601 full range** (fit error 0.37/0.48 levels vs 2.9 for limited;
   47 rows of the night frame are bit-exact R = G = B = Y). The 640×360 image is the **whole 2304×1728 sensor
   field squeezed 4:3 → 16:9** (x ÷ 3.6, y ÷ 4.8), no crop.
5. **Status pages:** everything a replayer needs is in section 3, with a 48-item cross-check (3.8,
   `npu_umap/crosscheck.csv`). Main corrections: **VI/VPSS pix_fmt 2 = YUV-SP422, not NV21**; RGN format
   0xc0 = **ARGB1555**; `0x3DECC000` = **isp_fe_stat**; MJPEG rc mode 8 = **fixqp**; the mic path runs the
   **kernel VQE (HPF + AGC + AEC + ANR)**; v0.8 RC = QP 26..40 for P and I, HD 3072 kbit/s. New: the full MMZ
   map (56 MMBs, 5,888 KB free), the H.264E private VB pools, VGS also blending the OSD every frame.
6. **Day/night outside the ISP** (VERIFIED): no configuration line of VI, VPSS, VENC, H264E, RC, JPEGE, VB,
   MMZ, SYS, VGS, RGN, audio or NPU changes between A, B and C. Frame rate stays 20 fps (VTS 2250 in all
   phases). The night picture is exactly monochrome (U = V = 128, R = G = B).

---

## 1. NPU: the person/pet YOLOv8 outputs

### 1.1 What the vendor runs (`/proc/umap/xmcl.774`, identical in all six captures; `svp_774`, differing only in CostTime/FrameRate)

| Item | Value | Status |
|---|---|---|
| Runtime | "xmcl software version v0.1.0.1 # [12:00:53] Oct 28 2025" | VERIFIED |
| Model header | patch_size 65536, patch_count 32, unsign_input 0, relu_n 0, use_tflite 1, layer_cnt 102, per_tensor N, use_npu_accel 0, mode 0, postprocess 0, input 640×360 (each row printed twice, both handle 0) | VERIFIED |
| layer_cnt 102 | = the 102 op-3 (quantisation) records of sec[0] in the model file | DERIVED |
| Input | handle 0, 1 input, uint8, **0x3f6d6000** (`svp_rgb_mem`), 921,600 B, is_ext_input True, 640×360×3, RGBX8888 | VERIFIED |
| Outputs | Outputnum **6**, uint8; output 0: Outputaddr **0x3f380000**, Outputsize **14080**, QAT-scale **0.229784**, 80×44×2, QAT-zp **255** | VERIFIED |
| Output 0 = hw layer 111 | the cls stride-8 tensor: same dims, scale (op-3 record #101 float = 0.229784) and zero point (hw layer 111 = 255) | DERIVED |
| Outputaddr | 0x3f380000 is the work-buffer base, not the tensor address: the end-of-frame bytes at +0 are layer 110's 80×44×32 activation (row period 2560 B), not a class tensor (1.5) | DERIVED |
| App log | "After xmedia_cl_graph_get_output (num=6): Output[0..5]: dims=[6,2,44,80]" for all six indices: the same dims printed six times | VERIFIED (text); INFERRED (a print bug showing output 0 only) |
| svp page | "AlgType:People DetThr:0.00 IotThr:0.00 ClsThr:0.00 MaxNum:0 CostTime:47–52 ms FrameRate:20–21"; tracker "Btetck:0 … motion:0 ToMThr:0.50 ToSThr:0.90 ToSAge:10"; FR recogn / Fa cap: NA | VERIFIED |
| Thresholds | **none published**: DetThr/IotThr/ClsThr are 0.00 in every phase | VERIFIED |

**Session timing in run3** (trace, 39 fully recorded vision frames, v0.8; same pattern as run1/run2, NAS 1.4):
5 × INFERENCE/WAIT_IRQ per frame, run lengths median **26.1 / 0.30 / 1.72 / 0.49 / 9.85 ms**, open → close
42.4 ms, period 50.1 ms. Gap from the end of run 5 to the next frame's run 1: median **8.3 ms** (7.1–35.6).
VERIFIED (`npu_umap/trace/npu.txt`).

### 1.2 The six outputs

Parsed from the model with `npu_umap/scripts/npu_model.py` (DERIVED); full layer table in
`npu_umap/person_pet_model.json`.

| Head | op-3 rec | hw layer | Grid W×H | Stride | Channels | Bytes/cell | Offset in npu_work_mem | Bytes | Scale | Zero point | Real range | Max score |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| box s32 | #86 | 96 | 20×11 | 32 | 4 (l,t,r,b) | 4 | 0x40000 (seg 4) | 880 | 0.0989383 | 0 | 0 … 25.2 | – |
| cls s32 | #89 | 99 | 20×11 | 32 | 2 (+2 pad) | 4 | 0x50000 (seg 5) | 880 | 0.491041 | 251 | −123.3 … 1.96 | 0.877 |
| box s16 | #92 | 102 | 40×22 | 16 | 4 | 4 | 0x30000 (seg 3) | 3,520 | 0.0634158 | 0 | 0 … 16.2 | – |
| cls s16 | #95 | 105 | 40×22 | 16 | 2 (+2 pad) | 4 | 0x60000 (seg 6) | 3,520 | 0.555299 | 253 | −140.5 … 1.11 | 0.752 |
| box s8 | #98 | 108 | 80×44 | 8 | 4 | 4 | 0x20000 (seg 2) | 14,080 | 0.0708858 | 2 | −0.14 … 17.9 | – |
| cls s8 | #101 | 111 | 80×44 | 8 | 2 (+2 pad) | 4 | 0x70000 (seg 7) | 14,080 | 0.229784 | 255 | −58.6 … 0.00 | **0.500** |

- **Physical addresses** = 0x3F380000 + offset: 0x3F3C0000, 0x3F3D0000, 0x3F3B0000, 0x3F3E0000, 0x3F3A0000,
  0x3F3F0000. Total 36,960 B. DERIVED.
- **How the table is built** (DERIVED from the file, cross-checked as noted):
  - op-3 record bit 44 marks a graph output; bits 12–43 are its float32 scale. Exactly six records are marked.
  - The op-3 field at bits 68–77 is a layer reference; the hardware layer is ref + 6 (112 hardware layers in
    sec[4] minus 106 network layers in the op-0 header). The six resolve to layers 96, 99, 102, 105, 108, 111:
    the last layers of the six YOLOv8 head branches (1×1 kernels INFERRED; the kernel size is not decoded).
  - Each hardware layer is three 16-byte records in sec[4]. The third gives in_w/in_h/in_c (bits 1/13/25),
    out_c (49), the output zero point (77–84) and the output segment (112–116); the second gives out_w (25)
    and out_h (73).
  - The output-0 row of the xmcl page matches layer 111 in dims, size, scale and zero point: VERIFIED for
    that output.
- **Head structure** (channel counts DERIVED, kernel sizes INFERRED from YOLOv8):
  - box branch = conv (C→16), conv (16→16), conv (16→4);
  - class branch = conv (C→32), conv (32→32), conv (32→2);
  - C = 32 / 64 / 128 for strides 8 / 16 / 32.
  - Four box channels means reg_max = 1: there is no DFL softmax, so the four values are the distances
    themselves (INFERRED). Box zero points 0/0/2 make the values (almost) non-negative (DERIVED).
- **Class order** (INFERRED): channel 0 = person, channel 1 = pet, from the model name "person_pet" and the
  vendor's "PERSON_PET_YOLOV8". Not verified: 1.8.

### 1.3 Memory layout rules (normative for vf-npu)

| Rule | Evidence | Status |
|---|---|---|
| Work buffer = seg_cnt × seg_size = 32 × 65,536 B | op-0 header; xmcl patch_count/patch_size | VERIFIED |
| A layer writes its output at work + seg × 65,536, contiguous, possibly across several segments | layer 0 at seg 0 (905,092 B) and layer 1 at seg 14 fit back to back; the end-of-frame bytes at seg 0/2 are the layers the model places there (1.5) | VERIFIED |
| Tensor = HWC, row-major (y, x, c); row stride = W × channel stride | row periods measured in the dump: 2564 B (641 × 4, layer 0), 320 B (80 × 4, layer 108), 1280 B (80 × 16, layer 106), 2560 B (80 × 32, layer 110) | VERIFIED |
| Channel stride = c rounded up to a multiple of 4 | c = 3 → 4 (layer 0; padding byte 0); c = 2 → 4 (xmcl output 0: 80 × 44 × 4 = 14,080 B); c = 4/16/32 unpadded | VERIFIED |
| The person/pet model uses work bytes 0 … 0x14E000 only (segments 0–20) | max layer extent (layer 1: seg 14 + 450,560 B) = 0x14E000 (DERIVED). In the dump, segments 21–31 hold a 0x55-dominated pattern with scattered bit flips and identical histograms per segment: never written since boot (VERIFIED pattern; INFERRED: DRAM power-up content) | DERIVED + VERIFIED |
| Outputs are valid only between the end of run 5 and the start of the next run 1 | layer 0 of the next frame alone rewrites segments 0–13, layers 1–7 rewrite 2–10; window median 8.3 ms per 50 ms frame (1.1) | DERIVED |

### 1.4 Network input geometry

- **What the NPU reads** (DERIVED): hardware layer 0 is a pad layer, 640×353×3 → 641×353×3. Layer 1 is a
  3×3 stride-2 convolution to 320×176. The network therefore works on a 640×352 image plus one zero column
  and one zero row (TensorFlow "SAME" padding of 640×352). That gives grids 80×44, 40×22 and 20×11.
- **What the dump shows** (VERIFIED, layer 0's output copy):
  - row r of the copy equals row r of the AI image (mean abs difference 0.6–1.3 levels against the RGBX image
    dumped 9 s earlier, in the static ceiling rows);
  - copy row 352 is all zeros, and so is column 640;
  - image rows 352–359 are never seen by the network.
- **Coordinates:** cell (gx, gy) of stride s covers x ∈ [gx·s, (gx+1)·s) and y ∈ [gy·s, (gy+1)·s) of the AI
  image. The stride is square: 640/80 = 352/44 = 8.
- **Mapping to other planes** (DERIVED from 2.3: full field of view, no crop):

  | Plane | x factor | y factor |
  |---|---|---|
  | sensor 2304×1728 | 3.6 | 4.8 |
  | HD 2560×1920 | 4 | 5.333 |
  | SD 960×720 | 1.5 | 2 |

  Boxes can never extend below AI-image y = 352, i.e. sensor row 1690.

### 1.5 What `npu_A_litday.mmz` contains

One sample of 0x3F380000:0x200000, started at monotonic 174.433 s (08:15:37.5).

- **Read speed** (VERIFIED from the mmzdump timestamps): `/dev/mem` uncached 32-bit loads run at 11–24 MB/s.
  - frames_* VB range, 1.73 MB: 132–154 ms;
  - ISP BE range, 46 KB: 1.9–3.2 ms.
  - The 2 MiB NPU read therefore took roughly 90–190 ms, i.e. 2–4 inferences.
- **Region by region** (VERIFIED by structure):

| Work offset | Content | Meaning |
|---|---|---|
| 0x00000–0x1B800 | 80-wide × 32-ch rows (period 2560 B) | layer 110 output of frame N (end-of-frame state) |
| **0x20000–0x23700** | **80×44×4 tensor (period 320 B, not 1280/2560)** | **layer 108 = box stride 8 of frame N: the only intact output** |
| 0x23700–0x29F0C | 80 × 16-ch rows (period 1280 B) | remainder of layer 106 (80×44×16 at seg 2), frame N |
| 0x29F0C–0x34950 | RGBX rows 67–83 of the AI image, X = 0, 641 px/row | layer 0 of frame N+1 (the NPU overtook the slow read here) |
| 0x80534–0x89B70 | RGBX rows 205–219 | layer 0 of frame N+1 |
| 0xD4D50–0xDCF84 | RGBX rows 340–351 + the zero row 352 | layer 0 of frame N+1 |
| other bytes of segments 3–20 | activations of frame N+1 (and later) | not outputs |
| 0x150000–0x1FFFFF | 0x55 pattern | never written by this model |

- **Class tensors** (VERIFIED): at 0x30000/0x50000/0x60000/0x70000 the bytes have none of the class-tensor
  structure. Their "padding" bytes take values 0–6 instead of one constant, and the row correlation at
  layer 111's offset is −0.02. All three class tensors and the stride-16/32 box tensors were overwritten
  before the read reached them.
- **Reading the timeline** (INFERRED, consistent with every region above): the read started in the idle gap
  after frame N (segments 0–2 still in their end-of-frame state). Frame N+1 began while it was in segment 2
  and overtook it there; from then on the read saw frame N+1 (and later frames) in progress.

### 1.6 Is a detection present?

- **From the dump: undecidable** (VERIFIED that the class scores are missing).
- **What the stride-8 box tensor shows** (DERIVED):
  - It decodes to plausible boxes everywhere, as YOLO box branches do on background cells. Distances are 0.3–12.6
    grid units, median box 60×75 px.
  - Inside a real object, the left distance grows by one grid unit per cell to the right and the right distance
    shrinks by one (dl/dx = +1, dr/dx = −1; dt/dy = +1, db/dy = −1).
  - Measured gradients:

    | Region | dl/dx | dr/dx | dt/dy | db/dy |
    |---|---|---|---|---|
    | head (gx 62–74, gy 36–43) | +0.08 | +0.11 | +0.04 | −0.30 |
    | right wall (gx 66–72, gy 20–28) | −0.21 | −0.11 | −0.09 | −0.34 |
    | plain ceiling | −0.06 | −0.05 | −0.07 | −0.10 |

  - So no stride-8 object is visible. The head in the bottom-right corner (about 180×60 px visible in the
    AI image) is more likely an object for the stride-16/32 heads (INFERRED), which were not captured.
- **Input at the dump moment** (VERIFIED): the surviving input rows 340–351 still show the head at the bottom
  right (skin-coloured pixels at x ≈ 470–640).
- **The vendor's own events** (VERIFIED, `main-current`):
  - no `HumanDetection` event anywhere in run3;
  - `EVENT - PetDetection` at 08:18:15.3 and 08:18:25.0 (phase B, IR, monochrome; a face filled the centre of
    the picture, `frames_B` at 08:18:22);
  - no pan/tilt move (all stepper reads `pos: 0, status: idle`, although `Motion Tracking "enable"`).
  - Whether the face counted as "pet" (class order, or an IR misclassification) or human events are disabled
    in the vendor settings cannot be told from this data (1.8).
- **Hints of detector activity in the trace** (VERIFIED calls; meaning INFERRED):
  - The vision thread (tid 906) read both stepper positions 13 times without moving: 3 times in A (t = 119.9,
    162.9, 206.4 s), 3 in B (238.2, 265.5, 270.0 s) and 7 in C (377.6 … 488.7 s). A tracker that checks the
    motor when it has a target would do this, so the stock detector probably reported something in A and C
    too, without any HumanDetection event.
  - The SD-feeder thread issued 8 `VGS 'J' 0x06` requests (336 B, in place on the 960×720 frame; the box data
    is behind a user pointer at +332 that the trace does not follow) at t = 246.7–257.2 s, around the two
    PetDetection events. It looks like the stock app drawing its detection box (also noted in
    `RUN3_TRACE.md`).
  - None of these falls on the NPU dump (t = 89.5 s; nearest 119.9 s).

### 1.7 Post-processing recipe for vf-npu

Normative where marked VERIFIED/DERIVED; thresholds are a recommendation.

1. **After the 5th WAIT_IRQ of a frame**, before the next INFERENCE:
   - make the CPU view coherent: `MMB_FLUSH_DCACHE_DIRTY` over work + 0x20000 … 0x73700 (all six outputs),
     because the vendor maps `npu_work_mem` cached (BS 5.3). INFERRED that flush = clean + invalidate here;
   - or keep an uncached mapping and copy the 36,960 B (about 2.5 ms at the measured uncached speed);
   - then decode or copy. The next inference destroys the outputs (1.3).
2. **Dequantise:** real = (q − zp) × scale, with the per-tensor scale and zero point of 1.2. A 256-entry
   table per tensor is enough. For class tensors, compare q against an integer threshold instead:
   `q_thr = ceil(zp + logit(conf) / scale)`.
3. **Decode** each pair (s = 8, 16, 32; W = 640/s; H = 352/s):

   ```c
   for (gy = 0; gy < H; gy++) for (gx = 0; gx < W; gx++) {
       const uint8_t *c = cls + (gy * W + gx) * 4;      /* c[0] person?, c[1] pet?, c[2..3] padding */
       const uint8_t *b = box + (gy * W + gx) * 4;      /* l, t, r, b */
       for (k = 0; k < 2; k++) {
           if (c[k] < q_thr[s]) continue;
           score = 1 / (1 + exp(-(c[k] - zp_cls) * sc_cls));
           cx = (gx + 0.5f) * s;  cy = (gy + 0.5f) * s;
           x1 = cx - (b[0] - zp_box) * sc_box * s;   y1 = cy - (b[1] - zp_box) * sc_box * s;
           x2 = cx + (b[2] - zp_box) * sc_box * s;   y2 = cy + (b[3] - zp_box) * sc_box * s;
           clip to [0, 640] x [0, 352]; emit {k, score, x1, y1, x2, y2};
       }
   }
   ```

   Status of each step:
   - cell offsets, grids and quantisation: DERIVED; layout VERIFIED (1.3);
   - (gx + 0.5)·s anchors with l, t, r, b distances in stride units: INFERRED. This is the standard YOLOv8
     `dist2bbox`; the value ranges fit, but no positive cell was captured.
4. **NMS:** per class, greedy, sorted by score, IoU threshold 0.45; at most ~20 boxes. INFERRED: the
   vendor's values are not on the svp page.
5. **Score threshold:**
   - Quantisation steps are coarse near the top. The stride-8 head can only output 0.334, 0.387, 0.443 or
     0.500 for q = 252–255; stride 16 gives 0.365 / 0.500 / 0.635 / 0.752 for q = 252–255; stride 32 gives
     0.380 / 0.500 / 0.620 / 0.728 / 0.814 / 0.877 for q = 250–255 (DERIVED).
   - Any threshold above 0.5 silently disables the stride-8 head (small, distant persons).
   - Recommended start: conf 0.25 → q_thr = 251 (s8), 252 (s16), 249 (s32). For fall detection, tune on a
     capture with known persons (1.9). INFERRED.
6. **Output coordinates** for ONVIF/metadata: multiply as in 1.4. Report the 640×352 domain if downstream
   code needs the network's view.
7. **Not needed:** the vendor's output order (index 0 = layer 111, the rest UNKNOWN). vf-npu addresses
   tensors through the model records, so the order is irrelevant. DERIVED.

Reference implementation: `npu_umap/scripts/npu_decode.py`.
- It refuses to decode a pair whose class padding bytes are not constant, the only self-check available.
- On `npu_A_litday.mmz` it reports all three class tensors as overwritten and finds 0 candidates; the same
  holds with `--force`.

### 1.8 Still open (NPU)

| Unknown | Why it matters | Lead |
|---|---|---|
| Class order (person/pet) | the vendor raised PetDetection on a human face at night | capture the class tensors while a person is in view (1.9) |
| Vendor confidence / NMS thresholds | vf-npu parity with the stock events | svp page publishes 0.00 |
| The app `.data` record of the detector | could hold the thresholds | file offset 0x78A628 (VA 0x79A628): {ptr "PERSON_PET_YOLOV8", 5, 10, −1, 8, 0, 0, 0, **55, 51**, 640, 360, 15, 3, 2, 1}. 55/51 might be percent thresholds (INFERRED only). 0.55 would rule out every stride-8 detection (max 0.5) |
| Padding byte value of the class tensors | a cheap validity check | expected constant (layer 0 pads with 0); not yet observed for an intact class tensor |

### 1.9 How to capture intact outputs next time

- **Copy only the six output ranges**, not the 2 MiB:

  ```
  mmzdump -n 200 -i 5 OUT 0x3F3A0000:0x3700 0x3F3F0000:0x3700 0x3F3B0000:0xDC0 0x3F3E0000:0xDC0 0x3F3C0000:0x370 0x3F3D0000:0x370
  ```

  - That is 36,960 B, about 2.5 ms per sample against an 8 ms window per 50 ms frame, so roughly 1 sample
    in 8 should be intact. The output file is ~7.4 MB in `/tmp`.
  - Keep the samples whose three class tensors have constant padding.
- **Better:** in xmtrace 1.2, copy the same ranges on the return of the vision thread's 5th WAIT_IRQ
  (NAS 1.9).
- **What to record alongside:** a person walking in view in day and in IR, plus the app log, to fix the
  class order and to compare scores with the HumanDetection/PetDetection events.

---

## 2. AI frames (`frames_*.mmz`)

Each file holds VB pool 2: 5 × 640×360 YUV 4:2:0 semi-planar blocks.
- Blocks are at 0x3DD0F000 + k × 0x54600 (Y at +0, chroma at +0x38400 = +230,400, stride 640).
- Next comes `svp_rgb_mem` (640×360×4).
- The block layout is VERIFIED: every block decodes cleanly, and block 3 = 0x3DE0C200 is the frame address
  NAS 1.7 recorded.

### 2.1 Byte order and chroma order, all three phases

Scripts: `npu_umap/scripts/frames_fit.py` → `npu_umap/frames_fit.json`, plus the checks quoted below.

| Phase | X byte | Chroma | Byte order R,G,B | Chroma order NV12 | Status |
|---|---|---|---|---|---|
| A lit day | 0 everywhere | chroma bytes 89–175 | best: RGBX/NV12 0.66 levels mean abs error (high-chroma pixels 0.96) vs BGRX/NV21 2.34 (4.6), RGBX/NV21 and BGRX/NV12 worse | skin region: even chroma byte 119 (Cb < 128), odd byte 150 (Cr > 128); RGBX byte 0 = 126.5 > byte 2 = 82.9 | VERIFIED |
| B night IR | 0 everywhere | **U = V = 128 in every byte of all 5 blocks** | not observable (R = G = B in every pixel) | not observable | VERIFIED (monochrome) |
| C auto/day | 0 everywhere | chroma bytes 61–178 | best: RGBX/NV12 0.355 (0.42) vs BGRX/NV21 2.21 (4.8) | skin: Cb 113, Cr 149; R 126 > B 70 | VERIFIED |

The orchestrator's quick numbers (NV12 4.3 vs NV21 12.2) are reproduced: 4.23 vs 12.18 with a BT.601-limited
probe. The full-range matrix of 2.2 lowers the NV12 error to 0.66 (A) / 0.355 (C).

### 2.2 The VGS colour conversion

- **Least squares fit** of [R,G,B] = M·[Y,U,V,1] (DERIVED). Each RGBX row is paired with the VB block that
  matches it best, and the 60 % best-matching rows are used, without pixels clipped at 0–2 or 253–255:
  - A: luma gain 0.999, black level −0.13; C: gain 1.002, black +0.21.
  - So the conversion is **full range**: no 16…235 expansion.
- **Standard matrices**, mean abs error in levels (DERIVED):

  | Matrix | A | C |
  |---|---|---|
  | **BT.601 full** | **0.366** | **0.484** |
  | own fit | 0.383 | 0.515 |
  | BT.709 full | 0.697 | 0.695 |
  | BT.601 limited | 2.936 | 2.910 |
  | BT.709 limited | 2.966 | 2.939 |

  - BT.601 full has 94.7 % (A) / 92.1 % (C) of the channel values within ±1.
  - On high-chroma pixels it beats BT.709 full by 1.8× in A (0.96 vs 1.75) and 3.4× in C (0.42 vs 1.43).
- **Night proof** (VERIFIED): rows 0–46 of the night RGBX image are bit-identical to Y of VB block 3 (R = G =
  B = Y, Y 9–65). A limited-range expansion would be off by 14.1 levels there.
- **Result:**

  ```
  R = Y + 1.402 (V − 128)    G = Y − 0.344136 (U − 128) − 0.714136 (V − 128)    B = Y + 1.772 (U − 128)
  ```

  rounded and clipped to 0..255, X = 0. VERIFIED (statistically in A/C, exactly in B).
- **Chroma upsampling:** nearest and bilinear (cosited or centred) give the same error within noise.
  Undetermined.
- **Range of the frames themselves** (VERIFIED):
  - The YUV frames use the full range: Y reaches 255 in all phases (all 20 codes 236–255 occur), and 1.4 % of
    night Y values are < 16.
  - The ISP page nevertheless reports "CSC: BT601, limited" (saturation 36 day / 0 night). For vf this means:
    feed the NPU with the VGS conversion above, or a CPU BT.601 full-range conversion, never a limited-range
    one.

### 2.3 How the 640×360 image is formed

- **Configuration** (VERIFIED, VPSS page):
  - pipe 1 input 2304×1728 YUV-SP422, pipe crop N;
  - ochn 2 640×360 YUV-SP420, USER mode, scale_mode NORMAL;
  - no ochn pre/post crop, no EXT channel;
  - VI pipe crop N, LDC off.
- The whole sensor field is resampled with x ÷ 3.6 and y ÷ 4.8: an **anamorphic 4:3 → 16:9 squeeze**. Objects
  appear 4/3 wider than in reality (DERIVED).
- **Image check** (DERIVED): the ISP AE zone grid (8 rows × 12 columns of 192×216 sensor pixels, BE statistics
  at +0x0C) was compared with 12×8 block means of the AI image.
  - Spearman rank correlation: full field **0.997** (A and C), centre 16:9 crop 0.955–0.958. Vertical flip
    gives 0.73–0.79, horizontal mirror −0.41 to −0.46.
  - B scores 0.60 (scene change between the ISP and frame dumps), and full field still wins.
- The NPU then uses rows 0–351 (1.4).

### 2.4 Capture caveats

- **Tearing:** the five VB blocks and the RGBX image are read over 130–150 ms while VPSS rewrites one block
  every 50 ms and VGS rewrites `svp_rgb_mem` every frame. Blocks can mix two frames.
- **No exact source block in A and C:** the RGBX image matched no block exactly (best row error 0.3–0.7
  levels: sensor noise between frames). The colour fit is therefore statistical there, and exact only in B.
  VERIFIED.
- **Content:**
  - A and C: ceiling, vent, fan with its light, wall edge; a head at the bottom right.
  - B: a different view (window blinds, ceiling lamp, a face in the centre). No stepper move was recorded
    (stepper reads `pos: 0` throughout; VERIFIED), so the camera was probably moved by hand (INFERRED).

---

## 3. Status pages (`/proc/umap/*`, six captures A1, A2, B1, B2, C1, C2)

- **Static** (byte-identical in all six captures; VERIFIED, `npu_umap/umap_static.txt`): acomm, adec, aenc,
  cipher, jpege, logmpp, media-mem, vo_dev0, vo_dev1, xmcl.774.
- **Changing** (counters, pointers, run information only; VERIFIED, `npu_umap/umap_line_diffs.txt`): ai, aio,
  ao, chnl, h264e, isp, rc, rgn, svp_774, sys, vb, venc, vgs, vi, vpss.
- Module builds: "RATEL SPC023", built Nov 27 2025; MMZ "SPC022", Jan 29 2026.

### 3.1 VI, MIPI and sensor timing

| Item | Value | Status |
|---|---|---|
| Mode | pipe 1: VICAP→VIPROC **online**, VIPROC→VPSS **online** (= SYS_INIT pipe 1 {1,1,0}) | VERIFIED |
| Switch config | groups 0/1 normal, soc_master_slave, ext off (unused) | VERIFIED |
| Dev | dev 1, MIPI, raw10, 2 lanes, linear, lane_inverse N, enabled, **mipi_rate 678** | VERIFIED |
| Bind | dev 1 → pipe 1 | VERIFIED |
| Pipe 1 | bypass none, isp_bypass N, gdc_en N, nr_en Y, nr_cmp none, 2304×1728, raw, 10 bit, cmp none, fr −1/−1, VC 0, crop N, dump N, low delay N | VERIFIED |
| Chn 0 | 2304×1728, mirror N, flip N, fr −1/−1, **pix_fmt sp422**, LINEAR, SDR8; LDC disabled (`vi_ldc_mesh` 32 KB still allocated) | VERIFIED |
| Interrupts | VIPROC online: 2 interrupts per frame (40/s), cost 51–262 µs (max 331) | VERIFIED |
| Sensor (ISP page) | MIS4001 2304×1728 linear, 2 lanes, input clock 24 MHz, MIPI CSI, 10 bit, max_fps 25.00; bayer grbg; fps 20.00 / real 20.00; **vmax 2250** in all phases | VERIFIED |
| Line time | 1 / (20 × 2250) = **22.22 µs**; max integration 49,888–49,911 µs = 2245 lines = VTS − 5 | DERIVED |
| MIPI load | 2304 px × 10 bit = 23,040 bit per line = 17.0 µs at 2 × 678 Mbit/s, i.e. 76 % of the line time (packet overhead ignored) | DERIVED |
| Frame rate at night | 20 fps (vmax unchanged; night int_time 1,977 / 16,644 µs in the lit room) | VERIFIED |

### 3.2 VPSS (group/pipe 1)

| Item | Value | Status |
|---|---|---|
| Pipe | 2304×1728, **YUV-SP422**, SDR, fr −1/−1, stitch N, sync N, **nr_en Y**, ref_cmp N, crop N | VERIFIED |
| 3DNR reference | MMB `pipe1_y3d` 0x3DED5000, 5,971,968 B = one 2304×1728 YUV 4:2:0 frame | VERIFIED (MMB) / DERIVED (meaning) |
| ochn 0 / 1 / 2 | USER mode, 2560×1920 / 960×720 / 640×360, YUV-SP420, fr −1/−1, depth 1, no mirror/flip, scale NORMAL; each sends 20 frames/s | VERIFIED |
| Not used | EXT ochn, pre/post crop, low delay, wrap, splicing | VERIFIED |
| Work | 16 tasks (15 free, 1 busy), err 0, reset 0, task time 39.8 ms (max 40.5) | VERIFIED; INFERRED: the online task spans the 38.4 ms sensor readout (1728 lines × 22.22 µs) |

Pixel formats (VERIFIED; corrects BS 5.4 / NAS 1.7):

| Code | Format |
|---|---|
| 0 | YUV-SP420 with U first (NV12) |
| 2 | YUV-SP422 semi-planar (VI chn and VPSS pipe) |
| 1 | not seen |

### 3.3 VENC, H264E, RC, JPEGE, CHNL

| Item | chn 0 | chn 1 | chn 2 | Status |
|---|---|---|---|---|
| Type / size | H.264 2560×1920 | H.264 960×720 | MJPEG 960×720 | VERIFIED |
| Profile, buf_size, by_frame | hp, 3,686,400, Y | hp, 518,400, Y | –, 691,200, Y | VERIFIED |
| gop_mode / ip_qp_delta | normal_p / 2 | normal_p / 2 | N/A / 0 | VERIFIED |
| GOP / stat_tm / vi_fr / trg_fr | 20 / 2 / 20 / 20 | 20 / 2 / 20 / 20 | 0 / 1 / 20 / 20 | VERIFIED |
| rc_mode, bit rate | vbr, **3072** kbit/s | vbr, 1536 | **fixqp** (fix_i/p_qp 0), 0 | VERIFIED |
| QP min/max, I min/max | **26/40, 26/40** | **26/40, 26/40** | 10/51, 10/51 | VERIFIED (app log "vidQpSetting: max_qp: 40, max_i_qp: 40, min_qp: 26, min_i_qp: 26") |
| VBR run param | chg_ps 90, I prop 1..100, max_re_enc 0 | same | – | VERIFIED |
| Run comm | row_qp_delta 1, first_frm_start_qp −1, direction_thrd 8, lost_en N (thr 83,886,080), rc_priority bitrate, super-frame none (500,000/500,000), no scene-change / adaptive I | same | row 0, dir 0 | VERIFIED |
| Syntax | CABAC I and P; transform 4×4 for I and P; q_matrix N; POC type 2; deblock idc 0, alpha 0, beta 0; no slice split, no intra refresh | same | – | VERIFIED; column alignment INFERRED (the page prints 11 values for 12 headers, B entropy missing) |
| Other | rcn_ref_share_buf Y, en_pred Y, base 1 / enhance 0; fg/bg skip coef 8/8, Scene_0; CU prediction AUTO; ROI none; crop off | same | – | VERIFIED |
| Module params | h264e: one_pack 0, **h264e_vb_source 1** (private VB pools), power_save_en 1, mini_buf 0, qp_hstgrm 0, multi_share_buf 0; venc: buffer_cache 0, frame_buf_recycle 0, max_chn 16; jpege: clear_strm_buf 1, dering 0, share_buf 0 | | | VERIFIED |
| Stream ring (kernel VA) | 0xCE400000, 3,686,336 B free when empty | 0xCE800000, 520,128 | 0xCEA00000, 692,224 (never written) | VERIFIED |
| Input picture | pool-0 blocks 0x3C303000 / 0x3CA0B000 / 0x3D113000 | pool-1 blocks 0x3D81C000 … 0x3DB13600 | none | VERIFIED |
| Run state | 20 fps, interval 49.5–53 ms, no lost/discarded/skipped frames | same | never started (start 0, pic_recv 0) | VERIFIED |
| Instant bit rate | 1.9–2.7 Mbit/s, start_qp 30–40 | 0.09–1.04 Mbit/s, start_qp 26–27 | – | VERIFIED (scene-dependent) |
| CHNL | VEDU_0 runs chn 0+1; per frame hw_cost ≈ 32.8–36.4 k (chn 0) + 4.7–5.2 k (chn 1); JPGE_0 paused, chn 2 IDLE, start_ok 0 | | | VERIFIED; INFERRED (unit µs: ~38 ms of encoder time per 50 ms, VEDU ~75 % busy) |

Run-comm values: VERIFIED. Their RC-param offsets (+192 = 8 = direction_thrd, +196 = row_qp_delta,
+200 = first_frm_start_qp): INFERRED by unique value.

### 3.4 VB pools

`npu_umap/vb_pools.csv` (VERIFIED). max_pool_cnt **512** (the kernel overwrote the app's 20); 9 pools,
19 blocks (13 common, 6 private).

| Pool | Phys | Block size × count | Owner | Use |
|---|---|---|---|---|
| 0 | 0x3C303000 | 7,372,800 × 3 | common | VPSS ochn 0 (2560×1920) → VENC 0 (bind) |
| 1 | 0x3D81C000 | 1,036,800 × 5 | common | VPSS ochn 1 (960×720) → SEND_FRAME → VENC 1 |
| 2 | 0x3DD0F000 | 345,600 × 5 | common | VPSS ochn 2 (640×360); one block held by USER (the AI thread) |
| 3 / 4 | 0x3E90E000 / 0x3E90F000 | 512 × 1 each | H264E (−2) | `h264e0_pic_info` |
| 5 | 0x3E910000 | 7,941,120 × 1 | H264E | `h264e0_rcn0` (reconstruction/reference) |
| 6 / 7 | 0x3F1C2000 / 0x3F1C3000 | 256 × 1 each | H264E | `h264e1_pic_info` |
| 8 | 0x3F1C4000 | 1,116,928 × 1 | H264E | `h264e1_rcn0` |

- **Block offsets** (DERIVED): pool 0 = base + k × 0x708000; pool 1 = base + k × 0xFD200; pool 2 = base + k ×
  0x54600.
- **Per-pool supplement block** (`VbPool_supC`, 4 KB right after each common pool: 0x3D81B000, 0x3DD0E000,
  0x3DEB5000; VERIFIED): this is where the frame descriptor's private addresses point.
  - +112 = supC + 0x100 × block index, and +120 = +112 + 0x58.
  - Examples: pool 1 block 0 → 0x3DD0E000; pool 2 block 3 → 0x3DEB5300 (BS 5.7, NAS 1.7). DERIVED from these
    two.
- **Block holders** (VERIFIED): free counts move between 0 and 3 with the holders. Pool 0 min_free = 0 means all
  three 2560×1920 blocks were in use at some moment.

### 3.5 MMZ map (`/proc/umap/media-mem`, identical in all six captures)

- **Totals** (VERIFIED): zone 0x3C300000–0x3FFFFFFF, 62,464 KB; 56 MMBs; used 56,576 KB, free **5,888 KB**.
- **Free holes:**

  | Range | Size | Freed buffer |
  |---|---|---|
  | 0x3F5D9000–0x3F62AFFF | 328 KB | vision model_buf remainder |
  | 0x3F9B7000–0x3FA92FFF | 880 KB | YAMNet model_buf |
  | 0x3FB6E000–0x3FFFFFFF | 4,680 KB | – |

- **Full list with roles:** `npu_umap/mmz_map.csv`.

| Phys | Size | Name | Role |
|---|---|---|---|
| 0x3C300000 | 4 KB | sys_scale_coef | kernel scaler coefficients |
| 0x3C301000 | 4 KB | **usr_level** | the LOGMPP_GET_BUF_INFO buffer the app maps (log levels) |
| 0x3C302000 | 4 KB | vgs_reg_node | kernel VGS node list |
| 0x3C303000 | 21,600 KB | VbPool | pool 0 |
| 0x3D81B000 | 4 KB | VbPool_supC | pool 0 supplement |
| 0x3D81C000 | 5,064 KB | VbPool | pool 1 |
| 0x3DD0E000 | 4 KB | VbPool_supC | pool 1 supplement |
| 0x3DD0F000 | 1,688 KB | VbPool | pool 2 (AI frames) |
| 0x3DEB5000 | 4 KB | VbPool_supC | pool 2 supplement |
| 0x3DEB6000 | 32 KB | vi_ldc_mesh | VI LDC (disabled) |
| 0x3DEBE000 | 48 KB | isp_be_buff | 5 BE slots × 0x2400 |
| 0x3DECA000 | 4 KB | isp_fe_buff | FE 0x100 |
| 0x3DECB000 | 4 KB | isp_frame_info_ | 0x58 used |
| 0x3DECC000 | 4 KB | **isp_fe_stat** | FE statistics, 8 B used |
| 0x3DECD000 | 12 KB | **isp_be_stat** | 2 × 0x17C8 |
| 0x3DED0000 | 4 KB | isp_attr_buff | stat attributes (5 × 8 + 5 × 0x40) |
| 0x3DED1000 | 16 KB | isp_user_proc | ISP status text |
| 0x3DED5000 | 5,832 KB | pipe1_y3d | VPSS 3DNR reference |
| 0x3E487000 / 0x3E488000 | 4 + 4 KB | vpss1_luma / vpss1_luma_chec | VPSS luma statistics |
| 0x3E489000 … 0x3F0A2FFF | 4 + 48 + 3,608 + 516 + 452 + 4 + 4 + 7,756 KB | h264e0_Node / cabac / **Str0** / Str_Ring / mv_out / pic_info ×2 / rcn0 | H.264 chn 0 (Str0 = the stream ring) |
| 0x3F0A3000 … 0x3F2D4FFF | 4 + 48 + 516 + 516 + 64 + 4 + 4 + 1,092 KB | h264e1_… (same set) | H.264 chn 1 |
| 0x3F2D5000 | 684 KB | jpege2_str | MJPEG ring (unused) |
| 0x3F380000 | 2,048 KB | npu_work_mem | person/pet NPU work memory |
| 0x3F580000 … 0x3F5CAFFF | 148 + 52 + 60 + 16 + 8 + 16 KB | rgn_pin_pon0…5 | OSD canvases, handles 0–5 |
| 0x3F5CB000 | 4 KB | **ai_dma_buf0** | AI DMA ring (cb_size 1280) |
| 0x3F5CC000 | 4 KB | notify_wr_mem | acomm 0x1e0100 (mic FIFO) |
| 0x3F5CD000 | 8 KB | ai_proc_buf0_0 | AI proc block |
| 0x3F5CF000 | 4 KB | notify_wr_mem | acomm 0x1e0400 (EC FIFO) |
| 0x3F5D0000 | 4 KB | **ao(0) dma** | AO DMA ring (cb_size 1280) |
| 0x3F5D1000 | 4 KB | ao(0/0) proc | AO proc block |
| 0x3F5D2000 | 8 KB | notify_wr_mem | acomm 0x1f0200 (speaker FIFO, app ALLOC) |
| 0x3F5D4000 | 20 KB | img buff | YAMNet input |
| 0x3F62B000 | 684 KB | npu_buf | person/pet DMA blob |
| 0x3F6D6000 | 900 KB | svp_rgb_mem | VGS RGBX, NPU input |
| 0x3F7B7000 | 2,048 KB | work_buff | YAMNet work memory |
| 0x3FA93000 | 876 KB | npu_buf | YAMNet DMA blob |

- **Flags** (INFERRED): the app's own ALLOCs and the VB/reference pools show kvirt 0 and flags 0 (no kernel
  mapping). Kernel buffers show flags 1 or 3 (mapped; 3 probably cached).
- **Replay note:** a vf replayer must take addresses from its own call results (BS 12). If it keeps the
  vendor's allocation order it should get the same map (INFERRED). Buffers it can avoid (DERIVED):
  - jpege2_str, 684 KB, by not creating the MJPEG channel;
  - YAMNet, 2.9 MB (work_buff 2,048 + npu_buf 876 + img buff 20 KB), if sound AI is not used;
  - vi_ldc_mesh (32 KB) is allocated by the kernel VI module even with LDC off; possibly unavoidable.

### 3.6 SYS, VGS, RGN, LOGMPP, CIPHER, VO

| Page | Facts | Status |
|---|---|---|
| sys | bind table: one row `vpss 1 0 → venc 0 0`, send_cnt = frames, reset_cnt 0; process 774 run, config_valid 1; scaler coefficient table: 19 ratio ranges → LEVEL_0…18 (identical for luma and chroma, H and V); MEM TABLE empty | VERIFIED |
| vgs | max_job_num 128, max_task_num 200; newest 8 jobs: **VPSS jobs with 3 tasks, osd = 1**, size 132,224 (= 1024×74 + 352×74 + 304×100, the chn 0 OSD regions; hw 3.3 ms) or 17,664 (= 336×24 + 112×24 + 144×48, chn 1; hw 1.4 ms), and **USER jobs** with 1 task, 230,400 px (640×360), online 1, total 4.5–5.2 ms, hw 4.42–4.54 ms; no abnormal jobs | VERIFIED; INFERRED: one OSD job per channel per frame |
| rgn | 6 overlayex handles, **ARGB1555**, sizes 1024×74, 352×74, 304×100, 336×24, 112×24, 144×48, bg_color 1, canvases 0x3F580000 … 0x3F5C7000, strides 2048/704/608/672/224/288, canvas_num 1; attached to VPSS 1 chn 0 (0–2) / chn 1 (3–5), shown, positions (768,1826) (24,1826) (2230,1790) (312,688) (8,688) (806,660), alpha1 170, alpha0 170 (text) or 0 (logos), layer 0, no invert, mode 0. is_used/buf0 toggles between captures (canvas being drawn) | VERIFIED |
| logmpp | 64 KB log buffer, read 0 / write 0 (nothing logged); kernel and user level 3 for every module | VERIFIED |
| cipher | chn 0 close, AES ECB, key length 16, SW key, interrupt off: unused | VERIFIED |
| vo_dev0/1 | config false, enable false (defaults BT1120 720P@60): no display output | VERIFIED |

### 3.7 Audio: AI, AO, AIO, ACOMM, AENC, ADEC

| Item | Value | Status |
|---|---|---|
| AI dev | ADC0, 8 kHz, 1 ch, 16 bit, frame_num 16, 160 samples/frame, queue mode, input **single-ended** | VERIFIED |
| AI DMA | cb_phy **0x3F5CB000** (`ai_dma_buf0`), cb_size 1280 = 4 × 320 B, interrupt every 20.02 ms (frm_time 20,020 µs), isr 45–61 µs | VERIFIED |
| AI chn 0 | enabled, share_mode n, ai_bind n, enable_org n, **enable_ec n**, ec_source AO0, ec_chn 0, aec_fail 1; the app acquires and releases every frame (usr_acq_ok within 2 of buf_write); usr_acq_empt grows ~2.8/s (empty polls) | VERIFIED |
| AI post | in/work rate 8000, 1 → 1 ch, gain on, gain_val 0 | VERIFIED |
| **AI VQE v1.1.2** | alg_type 0; **hpf y (80 Hz), agc y, aec y, anr y**; vad, wns, eq, dereverb, custom n. AGC: level −6, boost_gain 20, floor −100, ratio 12, attack 8, release 20. AEC v1.1.0: cng 0, all levels 0. ANR v1.1.0: max_sprs_gain 6, sprs_level 2 | VERIFIED; INFERRED: enabled by the app's `'Z' 0x0b {0,0,1,1}` |
| AIO ADC | 8000 Hz, mono, 16 bit, **boost gain 15 dB**, digital gain 0 dB, mute 0 (= log "Set mic volume: 15") | VERIFIED; INFERRED: the ADC_GAIN parameter value is 15 |
| AO dev | DAC0, 8000 Hz, 1 ch, 16 bit, frame_num 10, 160 samples, queue; cb_phy **0x3F5D0000** (`ao(0) dma`), cb_size 1280, interrupt every 20.02 ms; **vol_db −1**, not muted; aec_rptr follows cb_rptr (the echo reference) | VERIFIED |
| AO chn 0 | enabled, 8000 → 8000, volume_db 0; fifout_size 3200 (10 × 320 B), fifout_rtry = interrupt count, **fifout_rok 0**: nothing was played in run3 | VERIFIED |
| AIO DAC | gain −1 dB, mute 0, volume −1 (= log "Set speaker volume: −1") | VERIFIED |
| AIO buffers | ADC aip and DAC aop 1280 B each; read/write pointers advance in 0x140 (320 B) steps | VERIFIED |
| ACOMM | notify mem 0: 0x1e0100 ipc 3084; 1: 0x1e0200 native 3084; 2: 0x1e0400 ipc 3084; 3: 0x1f0200 ipc 7460; all binder yes. The prompt ring of run1 (8,436 B) is absent: in v0.8 `fopen(/mnt/data/ready4pairing.pcm)` fails with ENOENT (trace t = 36.30 s), so no prompt is played | VERIFIED |
| AENC / ADEC | only version and dump settings (/tmp, 10 MB, es/pcm false): no channels | VERIFIED |

### 3.8 Cross-check against BRINGUP_SPEC and NPU_AUDIO_SPEC

All 48 items with evidence: `npu_umap/crosscheck.csv`.

**CONFIRMED** (VERIFIED by the pages and data):
- **VI:** dev 1 / pipe 1, MIPI RAW10 2-lane 678 Mbit/s; pipe settings; the online modes of SYS_INIT
  {1,1,0} (X01–X03, X05).
- **Timing:** 20 fps from VTS 2250; exposure seed = VTS − 5 lines (X06, X07).
- **VPSS:** pipe, three channels, depth 1, no crop, the 16:9 squeeze; pix_fmt 0 = NV12 (X08–X11).
- **VENC:** sizes, High profile, buffers, VBR/GOP 20/stat 2/IP delta 2, change_pos and I-prop, rings; the
  single kernel bind (X12, X13, X16, X19, X20).
- **VB:** pools and addresses; max_pool_cnt forced to 512; pool 0 → VENC 0 (X21, X22).
- **MMZ:** every address of run1/run2 unchanged in v0.8 (X26).
- **RGN:** handles, positions, alpha, single canvas (X29).
- **VGS:** USER job time (X31).
- **Audio:** AI/AO formats, acomm ring ids/types/sizes, no AENC/ADEC use (X32, X33, X36, X38).
- **NPU:** 6 outputs, RGBX input by physical address, the 32 × 64 KiB work buffer (X40–X42).
- **Day/night:** a switch changes nothing outside the ISP's own path (X48).

**CORRECTED:**

| Item | Earlier spec | Now |
|---|---|---|
| VI/VPSS pix_fmt 2 (X04, X08) | NV21 (BS 5.4, INFERRED) | **YUV-SP422** |
| RGN format 0xc0 (X28) | ARGB1555 or 4444 UNKNOWN | **ARGB1555** |
| 0x3DECC000 (X25) | "isp_be_stat" (INFERRED) | **isp_fe_stat**; 0x3DECD000 = isp_be_stat |
| MJPEG rc mode 8 (X18) | meaning INFERRED | **fixqp**, GOP 0, stat 1, QP 10..51 |
| Echo cancelling (X37) | the app's WebRTC AEC (NAS 2.4) | a **kernel VQE chain** (HPF 80 Hz, AGC, AEC, ANR) runs on the mic channel; WebRTC is a second, user-space path |
| RC in v0.8 (X14, X15) | run1/run2 (v0.7): HD 4096 kbit/s, QP 22–40, I 20–36 | HD **3072**, QP and I-QP **26–40** |

**NEW:**
- **NPU** (X42–X45): output table, grids and layout; work usage 0x14E000; the svp tracker parameters and the
  absence of published thresholds.
- **Encoder:** H.264 tool set (X46); VEDU load (3.3).
- **VB/MMZ:** 6 private H.264E VB pools (X23); the supplement block behind frame +112/+120 (X24); MMB names
  usr_level (X27), ai_dma_buf0, ao(0) dma, pipe1_y3d, isp_frame_info_, isp_attr_buff; the full map and its
  free holes (3.5).
- **VGS** blends the OSD of both stream channels every frame (X30).
- **Audio values:** mic boost 15 dB, DAC −1 dB (X34, X35); audio DMA rings; no playback in run3 (X39).
- **Unused blocks:** VO and cipher (X47).

**Still open after run3:** the class tensors, class order and vendor thresholds (1.8); the ring headers of
the acomm FIFOs (not dumped); the DDR-protect and INIT_CFG structs (NAS 1.9).

### 3.9 Day/night: what changes outside the ISP

Compared over A1/A2 (day, auto), B1/B2 (forced night, 15 s and 116 s after the switch) and C1/C2 (auto → day):

| Area | Change at the switch | Status |
|---|---|---|
| VI, VPSS, VENC/H264E/JPEGE, RC base/QP parameters, VB pool table, MMZ map, SYS bind, VGS/RGN configuration, AI/AO/AIO/ACOMM settings, xmcl, svp thresholds | **none**: every configuration line identical in all six captures | VERIFIED |
| Frame rate | none: 20 fps everywhere, vmax 2250 | VERIFIED |
| Picture | night output monochrome: U = V = 128 in all VB blocks, RGBX R = G = B (ISP CSC saturation 36 → 0) | VERIFIED |
| Bit rate | scene-dependent instantaneous bit rate and start QP (1.9–2.7 Mbit/s HD); no mode dependence visible | VERIFIED |
| Device calls (trace) | motor `6 1` at t = 233.19 s (night), `6 0` at 360.20 s (day); no pan/tilt move | VERIFIED |
| App log | "Set to NIGHT mode" 08:18:01.857 + PQBin_night_mis4001_60HZ import; "Set to DAY mode" 08:20:08.858 + PQBin_day import; PetDetection ×2 in B | VERIFIED |

So a vendor-free pipeline needs nothing outside the ISP at a switch, apart from the IR-cut/LED
(motor.ko "6 1"/"6 0") and the ISP parameter set. The AI input becomes grey at night, which a detector
trained on colour may handle worse (INFERRED).

---

## 4. Orchestrator facts re-checked

| Fact given | Result | Status |
|---|---|---|
| VGS RGBX byte order R,G,B,X (X = 0) | confirmed in A and C (2.1); X = 0 in all three; B monochrome | VERIFIED |
| VPSS pix_fmt 0 frames are NV12 (4.3 vs 12.2) | reproduced (4.23 vs 12.18); with the right matrix 0.66 vs ≥ 2.3 | VERIFIED |
| BE +0x374 = 4 × u16 WB gains (4096, R, 4096, B) = DGN wb_gain_* | slot 0 equals the status text in 14 of 18 samples. The other 4 (B1 × 3, C1 sample 0) differ slightly, and in 4 samples (B1 s1/s2, C1 s0/s1) the five slots are not yet identical; both happen while the AWB was still moving | VERIFIED |
| BE +0x1480 CCM, 12-bit two's complement × 2, order c00,c01,c10,c02,c11,c12,c20,c21,c22 (elements 2/3 swapped) | holds in every **day** sample (A1, A2, C1, C2; C1 sample 0 off by ≤ 3 units while moving). **At night it does not:** the B text shows the night CCM [385, −108, −21; −126, 333, 49; −39, −402, 697], while BE +0x1480 keeps a day-like matrix (in that order: 576, −90, −151, −230, 393, 14, 7, −453, 702) | VERIFIED; for the ISP spec to resolve |
| Text CCM encoding | day text: sign-magnitude u16 (32857 = −89); night text: two's complement u16 (65428 = −108); rows always sum to 256 | VERIFIED |

---

## 5. Data and reproduction (`sdimage/vf/spec/run3/npu_umap/`)

**Data:**

| File | Content |
|---|---|
| `person_pet_model.json` | parsed person/pet model: header, 112 hardware layers (dims, channel stride, segment, offset, zero point), the six outputs |
| `person_pet_sec4_raw.txt` | the 112 hardware layers with their three raw sec[4] records |
| `npu_A_decode.txt` | decoder report on `npu_A_litday.mmz` |
| `extra_checks.txt` | output of `extra_checks.py` |
| `frames_fit.json` | byte-order, chroma-order and colour-matrix fits per phase |
| `mmz_map.csv`, `vb_pools.csv` | MMZ map with roles; VB pool table |
| `umap_static.txt`, `umap_line_diffs.txt` | static pages; every changed line of every page across A1…C2 |
| `crosscheck.csv` | the 48 cross-check items |
| `trace/summary.txt`, `trace/npu.txt`, `trace/motor.txt` | `xmtrace_decode.py` output for run3 |
| `img/` | **private, contains a person**: rendered VB and RGBX frames of A/B/C, the surviving NPU input rows, stride-8 box maps. Do not publish |

**Scripts** (Python 3 + numpy, run with `python -I`; the capture files are opened read-only):

| Script | Purpose |
|---|---|
| `npu_model.py MODEL OUT.json` | model parser |
| `npu_decode.py MODEL.json WORKMEM [--conf C --iou I --force]` | reference YOLOv8 decoder with the validity check |
| `frames_fit.py CAPTURE_DIR OUT.json` | the frame fits |
| `umap_tables.py CAPTURE_DIR OUT_DIR` | MMZ/VB tables and the static-page list |
| `extra_checks.py CAPTURE_DIR` | the remaining numbers of 1.4–1.6, 2.1–2.3 and 4; output kept in `extra_checks.txt` |

`extra_checks.py` covers:
- the work-buffer row-period fingerprints and the 0x55 tail (68.5 % of its bytes are exactly 0x55);
- the zero pad row and column, and the skin test on the surviving input rows;
- the box gradient test;
- the skin chroma check and the exact night rows;
- the AE-zone Spearman test;
- the BE/text comparison.

All scripts read only the files listed at the top.
