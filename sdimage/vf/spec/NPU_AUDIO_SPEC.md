# NPU, audio, OSD and JPEG: what the vendor app does, and a check of the third-party code

Scope: the NPU, audio, OSD/region and JPEG device traffic of the stock `swann_2505ac`, taken from the two
xmtrace recordings. It also checks the third-party tree (`C:\cctv-1\rtsp replacement\src`) against the same
recordings. Analysis only: no camera access, no third-party code built or run. Date 2026-11-29.

Supporting data: `npu_audio_data/` next to this file (section 6).

---

## 0. Sources, method, limits

| Item | Value |
|---|---|
| R1 | `sdimage/xmtrace/captures/run1`: 147.7 s, day bring-up incl. pan/tilt calibration |
| R2 | `.../run2`: 804.6 s. Bring-up, then day. Forced night at 207.2 s, day at 523.5 s, auto at 662.2 s |
| Integrity | `SHA256SUMS` verified with CR stripped: R1 `xmtrace.bin` 68a6571b…b883, R2 09c46ed0…cf29, all files OK |
| Decoder | `sdimage/xmtrace/xmtrace_decode.py` (`--summary/--devices/--npu/--audio/--mmap/--motor/--timeline`) and each run's `decoded.json` |
| Stock files used to interpret (read only) | `C:\cctv-1\extract\data\models\*`; `extract\data\modules\xm_{common,ai,ao,vgs,region}.ko` (objdump/nm); `extract\app\swann_2505ac` (address lookups only) |

Conventions:

- **Times.** Times are trace seconds (the decoder's `t`; 0 = start of the traced app).
- **`#n`.** This is the tracer's per-key occurrence counter.
- **Rate control.** K = 200, M = 500: the first 200 calls of a key are recorded in full, then every 500th.
  - Per-frame keys (NPU, VGS, VPSS, ISP, VENC stream calls) are therefore complete only for the first
    ~40 frames. NPU INFERENCE runs 5 times per frame, so it runs out first.
  - Call counts after that are lower bounds, rounded down to a multiple of 500.
- **Addresses.** Physical addresses are identical in R1 and R2; user and kernel virtual addresses differ.
  R1 values are shown. R2 is byte-identical apart from those addresses (diffed).

Thread ids:

| Role | R1 | R2 |
|---|---|---|
| main | 868 | 1925 |
| media init | 1060 | 2140 |
| ISP 3A loop | 1065 | 2145 |
| SD feeder (VPSS ochn 1 → VENC chn 1) | 1066 | 2146 |
| vision AI | 1067 | 2147 |
| OSD clock | 1069 | 2149 |
| sound AI (YAMNet) | 1072 | 2152 |
| prompt player | 1108 | 2160 |

**Limits.** Every NOT EXERCISED / NOT CAPTURED below comes from one of these:

1. **No MMZ content was captured.** This corrects the task brief, which describes the 51 R2 snapshots as MMZ
   buffer contents.
   - R1 has 7 SNAP records and R2 has 51, but every one visited 0 mappings and stored 0 bytes
     (`STATS snap_bytes=0`).
   - The app maps media memory only through `/dev/mmz_userdev` `USER_REMAP` / `USER_REMAP_CACHED`. Those are
     mappings the driver creates inside an ioctl, which the tracer cannot see (xmtrace README).
   - Its only `mmap()` calls are five `/dev/venc` stream rings, and those are not snapshot-eligible.
   - So none of these is in the recordings: ISP BE/FE register images, ISP statistics, acomm audio rings, NPU
     buffers, OSD canvases.
2. **Pointer arguments are not followed.** The tracer copies only `_IOC_SIZE` bytes, so the recording shows
   the pointer, not the value it points to. Affected:
   - NPU `INIT_CFG`, `GET_DDR_PROTECT`, `SET_DDR_PROTECT`: 4-byte arguments that hold a user pointer.
   - AI/AO `SET_DEV_PARAM`: a value pointer at +8.
3. **Unhooked calls.** `poll`, `select`, `usleep` and plain memory stores are not hooked. How the app waits
   on acomm and moves PCM through the rings is invisible.
4. **Events that never happened.** There was no talk-back, no RTSP or TCP-8686 client audio, no detection
   event (none in either app log) and no JPEG snapshot.

---

## 1. NPU

### 1.1 Users, models, cadence

| | Vision | Sound |
|---|---|---|
| Thread | R1 1067 / R2 2147 | R1 1072 / R2 2152 |
| Model | `/mnt/data/models/yolov8_person_pet_640x360_rgb888hwc.bin`, 700,088 B, fopen ×4 (rb, r, rb, r) at 45.2325 | `/mnt/data/models/yamnet_audio/model.xmm`, 897,064 B, fopen ×4 at 45.4340 |
| Input | VPSS group 1, ochn 2, 640x360, converted by VGS to RGBX (921,600 B) | `img buff` 19,072 B = 64×298×1 u8. CPU-built; it is the size of `yamnet_audio/input_data0.bin` |
| Hardware runs per session | 5 × (INFERENCE + WAIT_IRQ) | 2 × (INFERENCE + WAIT_IRQ) |
| Cadence | Every frame. Open → next open: median 50.0 ms (46.7–78.8) = 20 fps | Every 3.0–3.5 s. R2: 48.46, 51.87, 54.86, 58.32 s, then sampled records |
| Session (open → close) | Median 42 ms (40.0–48.0) | 26–28 ms |
| WAIT_IRQ per run (median; 39 full frames per run) | 26.0 / 0.21 / 1.64 / 0.41 / 9.8 ms | 14.9 ms / 5 µs |

- **Models.** The vendor never opens `yolov8_pet_640x360_rgb888hwc.bin` or `gnn_head_detect_…bin`.
- **App log.** The relevant lines:
  - "START PERSON/PET DETECT (YOLOv8)" and "After xmedia_cl_graph_get_output (num=6)": 6 outputs.
  - "Sound AI thread start".
  - Thresholds of 8.0 for five classes: Baby Cry, Cat Meowing, Dog Barking, Glass Breaking, Help Calling.
- **No overlap.** In 200 complete sessions per run, no session of one thread starts before the other thread's
  `close`. The vendor serializes the NPU (`npu_sessions_run*.txt`).
- **Duty cycle.** About 85 % at 20 fps: 42 ms per 50 ms frame, plus about 27 ms every ~3.3 s.

### 1.2 Model loading and MMZ buffers (same physical addresses in R1 and R2)

| t | Thread | Call | mmb name | Phys | Size | Mapping | Content |
|---|---|---|---|---|---|---|---|
| 45.2350 | 1060 | ALLOC → REMAP → UNMAP → FREE within 0.2 ms | `inst_buf` | 0x3f380000 | 3,280 (0xcd0) | uncached, temporary | = person/pet sec[0] |
| 45.2353 | 1060 | ALLOC + **REMAP_CACHED** | `npu_work_mem` | 0x3f380000 | 2,097,152 | cached, VA 0xb56c7000 | NPU work and feature maps |
| 45.2357 | 1060 | ALLOC + REMAP, freed at 45.2459 | `model_buf` | 0x3f580000 | 700,088 | uncached, temporary | whole model file |
| 45.2371 | 1060 | ALLOC + REMAP | `npu_buf` | 0x3f62b000 | 696,536 (0xaa0d8) | uncached | **sec[4]+[5]+[6]+[7]** |
| 45.2460 | 1060 | ALLOC + REMAP | `svp_rgb_mem` | 0x3f6d6000 | 921,600 (0xe1000) | uncached | RGBX 640x360 (VGS output) |
| 45.4408 | 1072 | ALLOC → … → FREE | `inst_buf` | 0x3f5d4000 | 992 (0x3e0) | temporary | = yamnet sec[0] |
| 45.4412 | 1072 | ALLOC + REMAP | `work_buff` | 0x3f7b7000 | 2,097,152 | uncached, flushed explicitly | YAMNet work |
| 45.4418 | 1072 | ALLOC + REMAP, freed at 45.4540 | `model_buf` | 0x3f9b7000 | 897,064 | temporary | whole file |
| 45.4438 | 1072 | ALLOC + REMAP | `npu_buf` | 0x3fa93000 | 896,040 (0xdac28) | uncached | **sec[4..7]** |
| 45.4541 | 1072 | ALLOC + REMAP | `img buff` | 0x3f5d4000 | 19,072 | uncached | 64×298 u8 input |

- **Model header.** Each model file starts with a 32-byte header holding eight section sizes, with
  32 + sum = file size (`model_sec0_headers.txt`). Measured:
  - person/pet: sec[0] = 3,280, sec[4..7] = 5,376 + 9,728 + 669,152 + 12,280 = 696,536.
  - yamnet: sec[0] = 992, sec[4..7] = 1,344 + 23,328 + 842,208 + 29,160 = 896,040.
- **Work buffer.** The 2 MiB is `seg_cnt × seg_size` = 32 × 65,536 from the op-0 record of sec[0], for both
  models.
- **At exit.** At 147.0256 the main thread frees `svp_rgb_mem`, `npu_buf` and `npu_work_mem`.
- **MMZ total for the NPU.** About 6.7 MB resident, plus about 1.6 MB temporary during load.

### 1.3 Start-up

1. **45.2530.** `open("/dev/npu.0", O_RDWR)` from thread 1067 returns fd 34.
2. **45.2532.** `GET_DDR_PROTECT(&p)`, then at **45.2533** `SET_DDR_PROTECT(&p)`, with p = 0xb677eb00
   (R2 0xb6728b00). The fd stays open.
3. **48.4871.** The YAMNet thread's first run uses that same fd 34 without opening it, and closes it at
   48.5117 (R2: 48.4588–48.4878).
   - So the vendor runtime keeps one process-wide NPU fd.
   - From then on, every session opens and closes its own fd.
4. **Never called.** `NPU_INIT` 0xc0046e27, `NPU_UNINIT` 0xc0046e28 and `NPU_CLK_SET` 0xc0046e24 are not
   called in either run.

### 1.4 Vision frame loop

One full frame, R1 50.4101–50.4596; offsets are from 50.4101. All 39 fully recorded frames in each run have
the same sequence (`ai_thread_run1_first120.txt`).

| # | t (offset) | Call | Argument / result |
|---|---|---|---|
| 1 | +0.0 ms | VPSS `RELEASE_OCHN_FRAME` (fd 27) | the previous frame's 160-byte descriptor |
| 2 | +0.1 | VPSS `ACQUIRE_OCHN_FRAME` (fd 27) | {timeout 1000 ms, frame ptr}. Returns after 0.03 ms (a frame is always queued) |
| 3 | +0.2 | VGS `'J' 0x00` create_job | in 0xffffffff → out handle (e.g. 0x01800b89) |
| 4 | +0.4 | VGS `'J' 0x04` add_task, 336 B | src = this frame, dst = `svp_rgb_mem`. Fields in 1.7 |
| 5 | +0.4 | VGS `'J' 0x02` submit_job | {handle} |
| 6 | +1.6 | VGS `'J' 0x03` wait_job | {handle, 2000 ms}. Median 4.8 ms (R1) / 5.2 ms (R2), range 3.3–9.9 |
| 7 | +5.0 | `MMB_VIRT_GET_PHYS` ×2 | `svp_rgb_mem` VA → 0x3f6d6000; `npu_work_mem` VA → **0x3f380001** |
| 8 | +5.7 | `/dev/sys 'Y' 0x20` | /proc text {index 0, buffer, 0x1000}. Debug only (1.6) |
| 9 | +5.8 | `open("/dev/npu.0")` → fd 34 | |
| 10 | +5.9 | `NPU_INIT_CFG` | arg → u32 0xb6780380 (context pointer) |
| 11 | +6.0 | `NPU_IMG_EXT_CFG` | arg → u32 **0x3f6d6000** (input physical address, by value) |
| 12 | +6.0 | `MMB_VIRT_GET_PHYS` | `npu_work_mem` → 0x3f380001 |
| 13 | +6.4 | `INFERENCE`(0) → **3**; `WAIT_IRQ`(0) → **2487** | 25.9 ms |
| 14 | +32.9 | `GET_DDR_PROTECT`(&p); `SET_DDR_PROTECT`(&p) | p = 0xb677eb00 (same struct as at start-up) |
| 15 | +33.1 | `INFERENCE` → 3; `WAIT_IRQ` → 2500 | 0.2 ms |
| 16 | +33.4 | `SET_DDR_PROTECT`(&p) | |
| 17 | +33.7 | `INFERENCE` → 3; `WAIT_IRQ` → 2500 | segment ≈ 2.1 ms (WAIT issued 2.1 ms after INFERENCE, returned in 9 µs). Median 1.6 ms over 39 frames |
| 18 | +36.2 | `GET_DDR_PROTECT`(&p); `SET_DDR_PROTECT`(&p) | |
| 19 | +36.4 | `INFERENCE` → 3; `WAIT_IRQ` → 2500 | 0.4 ms |
| 20 | +36.9 | `SET_DDR_PROTECT`(&p) | |
| 21 | +37.4 | `INFERENCE` → 3; `WAIT_IRQ` → 2494 | 11.1 ms (median 9.8 over 39 frames) |
| 22 | +48.6 | `NPU_STOP`(0) → 0; `close(34)` | |
| 23 | +49.3 | `/dev/sys 'Y' 0x20` | {index 1, buffer, 0x1f8}. Debug only |
| 24 | +49.5 | VPSS `RELEASE_OCHN_FRAME`, then the next ACQUIRE | frame held for median 49.5 ms (46.8–76) |

**Per frame**, then: 5 INFERENCE, 5 WAIT_IRQ, 2 GET_DDR, 4 SET_DDR, 1 INIT_CFG, 1 IMG_EXT_CFG, 1 STOP,
1 open and 1 close.

**Cache flushes.** The vision thread also issues `MMB_FLUSH_DCACHE_DIRTY` over all 2 MiB of `npu_work_mem`,
about 4–5 times per frame (279 µs each). The exact positions are not resolved:

- The flush key is shared with the ISP thread, whose calls filled the first 200 records before the AI loop
  started.
- The count is estimated from the sampled records: 19 of 27 in R1 and 206 of 362 in R2 come from the vision
  thread, against about 135–140 flushes per second in total.

### 1.5 Sound session (R1 48.4854–48.5117; repeats every 3.0–3.5 s)

1. `MMB_VIRT_GET_PHYS` of `img buff` (→ 0x3f5d4000) and of `work_buff` (→ 0x3f7b7000), then `'Y' 0x20`.
2. `open` (except the first run, see 1.3).
3. `INIT_CFG`(→ u32 0xb4624000; R2 0xb45ce000), then `IMG_EXT_CFG`(→ 0x3f5d4000).
4. `FLUSH_DCACHE_DIRTY` of `work_buff` (2 MiB, 0.6 ms).
5. `INFERENCE` → 3; `WAIT_IRQ` → 2493 (14.9 ms).
6. `FLUSH_DCACHE_DIRTY` of `work_buff` again.
7. `INFERENCE` → 3; `WAIT_IRQ` → 2500 (5 µs).
8. `STOP`, `close`.

The sound session never touches DDR protect.

### 1.6 Argument and return semantics

| Call | Number | Argument | Return |
|---|---|---|---|
| INIT_CFG | 0xc0046e1f | 4 bytes = user pointer to the runtime context, constant per model (vision 0xb6780380 / R2 0xb672a380; sound 0xb4624000 / R2 0xb45ce000). Contents not captured | 0 |
| IMG_EXT_CFG | 0xc0046e21 | 4 bytes = **physical address by value** (0x3f6d6000 / 0x3f5d4000) | 0 |
| INFERENCE | 0x40046e1e | 0 | **3** in every recorded call: R1 219 records of ≥ 9,500 calls, R2 354 of ≥ 75,500 |
| WAIT_IRQ | 0xc0086e29 | 0 | **2486..2500** = jiffies left of a 2500-jiffy wait. 26 ms ↔ 2487 means 2 ms per jiffy (HZ = 500), so a 5 s timeout. 0 (timeout) was never seen |
| GET/SET_DDR_PROTECT | 0xc0046e2b / 0xc0046e2a | 4 bytes = user pointer to one fixed 24-byte struct (0xb677eb00 / R2 0xb6728b00): the same for GET and SET, at start-up and per frame. A GET is followed by its SET 0.1 ms later, enough for the runtime to edit the struct. Values not captured | 0 |
| STOP | 0x80046e20 | 0 | 0 |
| MMB_VIRT_GET_PHYS | 0xc0506d17 | 80-byte mmb_info with the VA at +16 | Phys at +0. **0x3f380001 for the cached work buffer**, a plain address for uncached ones. If this is used, mask bit 0 (hypothesis: bit 0 = cached) |

**The `/dev/sys` calls around sessions are debug only.** In `xm_common.ko` (`xm_modules_evidence.txt`):

- `0xc040591e` (`'Y' 0x1e`, 45.2082/45.2083) calls `osal_create_proc_entry` with the names `xmcl.<pid>` and
  `svp_<pid>`.
- `0x40185920` (`'Y' 0x20`) copies {index byte, u64 user buffer at +8, length at +16} from user space into
  that `/proc` entry's text.
- `0x4004591f` (`'Y' 0x1f`, 147.0266) removes entry 1.

A re-implementation does not need any of the three.

### 1.7 Input path: VPSS, then VGS, then the NPU

**VPSS.**

- The AI fd 27 is bound with `VPSS_BIND_FD` 0x00010002 = (group 1 << 16) | channel 2.
- ochn 2 is set at 45.2007 with `SET_OCHN_CFG`: {mode 0, scale 0, w 640, h 360, video_fmt 0, **pix_fmt 0**,
  dyn 0, cmp 0, src −1, dst −1, mirror 0, flip 0, **depth 1**}.
- The AI thread is the only consumer of ochn 2. It holds one frame at a time.

**Frame descriptor.** 160 bytes, R1 50.3076. It matches xmtap_abi.h `xm_video_frame_info`:

| Offset | Value |
|---|---|
| +0 | index 0xc4 |
| +4 / +8 | 640 / 360 |
| +16 / +24 / +32 | y_head / c_head / y_phy = 0x3de0c200 |
| +40 | c_phy 0x3de44600 (= y_phy + 640×360) |
| +56 / +60 | strides 640 / 640 |
| +68 | pixel_fmt **0** |
| +92 | 1 |
| +96 | pts (µs, monotonic) |
| +112 / +120 | 0x3deb5300 / 0x3deb5358 |
| +136 | two kernel VAs |
| +152 | pool 2 |
| +156 | mod 9 |

**Pixel format 0.** Both third-party headers define 0 as YUV_SEMIPLANAR_420, i.e. NV12 (U first): xmtap_abi.h
NV12 = 0 / NV21 = 1, and xm_pipeline_abi.h NV12 = 0 / NV21 = 2. The VI channel and the VPSS pipe input use 2;
only the output channels use 0. The chroma order cannot be checked without frame content (1.9).

**VGS.** The conversion runs in hardware. The vendor never maps a frame and never opens `/dev/mem`.

- Names come from `xm_vgs.ko` (`drv_vgs_create_job/add_task/submit_job/wait_job`), matched by argument size.
- Task layout (336 bytes, constant apart from the handle and the source addresses; identical in R1 and R2):

| Offset | Field | Value |
|---|---|---|
| +0 | handle | from create_job |
| +12 / +16 | src w / h | 640 / 360 |
| +24, +32, +40 | src y_head, c_head, y_phy | frame Y address |
| +48 | src c_phy | frame UV address |
| +64 / +68 | src strides | 640 / 640 |
| +76 | src pixfmt | 0 |
| +96 | | 1 |
| +160 / +164 | | 0xffffffff / 0x25 |
| +172 / +176 | dst w / h | 640 / 360 (full frame, no crop or pad) |
| +184, +200 | dst y | 0x3f6d6000 |
| +216, +224 | dst strides | 2560 (4 bytes per pixel) |
| +236 | dst pixfmt | **0xcd** |
| +256 | | 1 |
| +320 / +324 | | 0xffffffff / 0x25 |

- The VGS result goes straight into `svp_rgb_mem` through the hardware, and `IMG_EXT_CFG` passes its physical
  address. There is no CPU copy at any stage.

**Related `/dev/sys` link settings** at bring-up (`xm_common.ko`):

- 45.1126: `'Y' 0x1c` = 0 sets the YUV2RGB link cfg (stored at +0xc4).
- 45.1127: `'Y' 0x18` = 1 sets the OSD link cfg (+0xbc, and calls `sys_set_osd_link_reg`).
- The VGS link cfg (`'Y' 0x1a`) is never set.

### 1.8 What vf-npu has to replay (normative, from the recording)

**Once at start:**

1. Allocate the work buffer: `MMB_ALLOC` 2 MiB (`seg_cnt × seg_size`), mapped `REMAP_CACHED`.
2. Allocate the model blob: `MMB_ALLOC` of sec[4..7] in a contiguous buffer (uncached), filled from the file.
3. Allocate the input buffer: `MMB_ALLOC` 921,600 B for RGBX. YAMNet needs 19,072 B instead.
4. `open /dev/vgs`.
5. `open /dev/npu.0`, then one `GET_DDR_PROTECT` and `SET_DDR_PROTECT` on the same struct.

**Per vision frame**, in this exact order:

1. VPSS acquire (group 1, ochn 2).
2. VGS create, add (as in 1.7), submit, wait (2000 ms).
3. `open npu`, `INIT_CFG`(&ctx), `IMG_EXT_CFG`(&rgb_phys).
4. Five `INFERENCE`/`WAIT_IRQ` pairs, with DDR protect between them: GET+SET, SET, GET+SET, SET.
5. Flushes (or invalidations) of the work buffer around the CPU reads.
6. `STOP`, `close`, then the VPSS release.

**Return values.** Treat INFERENCE ≥ 0 and WAIT_IRQ > 0 as success.

**One owner.** One process owns `/dev/npu.0` and serializes the vision and YAMNet sessions; the vendor never
overlaps them.

**Frame rate.** A lower rate than the vendor's 20 fps is a free choice: the session is self-contained.

### 1.9 Not in the recordings, and how to get it

| Unknown | Why it matters | How to get it |
|---|---|---|
| The 24-byte DDR-protect values at start-up and at each segment boundary | Without them only the start-up GET→SET replay is known | Tracer: for 0xc0046e2a/2b, also copy 24 bytes at `*(u32*)arg` before and after |
| The context behind INIT_CFG (third-party claim: 216-byte hw_ctx, with net_info pointed to at +0x5c, 1,736 B) | The physical addresses the vendor programs. Does the runtime change it between segments? | Tracer: copy 216 bytes at `*arg` and 1,736 bytes at `*(ctx+0x5c)` at INIT_CFG, and again before each INFERENCE of the first 5 frames |
| What ends a hardware segment | The person/pet model has 0 CPU ops, yet the vendor runs 5 segments | **Lead:** in its sec[0] op-3 layer records, the 3-bit field at bits 8–10 equals 2 in exactly **4** records, which gives 5 segments. YAMNet has none; its 2 segments match its 3 CPU ops (`model_op3_fields.txt`). Check against the app's runtime around 0x4a1f00–0x4a21a8 (third-party pointer) |
| RGBX byte order (R,G,B,X?) and NV12 vs NV21 | Colour correctness of any CPU path | Tracer: treat USER_REMAP results (phys, size) as snapshot-eligible mappings, then snapshot `svp_rgb_mem`. Read 1–2 VPSS frames by physical address from the ACQUIRE output (inside MMZ, through the tracer's own `/dev/mem` window) |
| NPU outputs; YAMNet class order | Post-processing ground truth | Snapshot `npu_work_mem` after the 5th WAIT_IRQ while a person walks in view, and log what the app shows. The app logged no detection |

---

## 2. Audio

### 2.1 Devices and parameters

**Devices.**

- Opened at 45.3816–45.3820 by thread 1060: `/dev/ai`, `/dev/ao`, `/dev/adec`, `/dev/aenc`.
- Then **7 × `/dev/acomm`**: fds 39–43 and 45 at 45.397–45.511, plus fd 50 from the prompt thread at 51.2955.
- `/dev/aenc` and `/dev/adec` get **no ioctl at all**. Coding is in user space: the log shows "FDKAAC decoder
  init OK!", and G.711 is used for RTSP.
- There is no `/dev/aio`: `xm_aio.ko` is kernel-only.

**Parameters.** These are the 84-byte AI and 52-byte AO attributes:

| | AI (mic) | AO (speaker) |
|---|---|---|
| dev / work_mode | 0 / 1 | 0 / 1 (the default from GET_DEF is 0) |
| Sample rate | **8000 Hz** (default 8000) | **8000 Hz** (the default from GET_DEF is **16000**) |
| Channels / bits | 1 / 16 | 1 / 16 |
| frame_depth | 16 | **10** |
| Samples per frame | 160 (20 ms, 320 B) | 160 |
| Other | +60 expand_flag = 1 | i2s fields 0 |

### 2.2 Start-up sequence (R1; R2 identical apart from addresses)

`audio_calls_run1.txt` holds every byte.

| t | Call (number) | In / out (u32 words) |
|---|---|---|
| 45.3821 | AI GET_DEFAULT_ATTR (0xc0545a00) | out {0,1,8000,1,16,16,160,0×8, +60 = 1, 0×5} |
| 45.3821 | AI SET_DEV_ATTR (0x40545a01) | same 84 bytes |
| 45.3822 | AI ENABLE_DEV (0xc0045a04) | {0}, 14.7 ms |
| 45.3970 | AI CREATE_CHN (0x40085a06) | {0,0} |
| 45.3971 | AI GET_DEV_ATTR (0xc0545a02) | out = the set attribute |
| 45.3973 | acomm MEM_BIND (0xc0285302), fd 39 | in id 0x001e0100 → out {type 0, bound 0, size **3084**, 0, kvirt 0xc4efb000 (u64 +16), phys **0x3f5cc000** (u64 +24), id (u64 +32)} |
| 45.3974 | MMB_USER_REMAP 0x3f5cc000, 0xc0c | app maps the mic ring (uncached) |
| 45.3975 | AI `'Z' 0x12` = **get_share_mode** | in 0xc0 (stack) → out 0 |
| 45.3977 | acomm MEM_ADD (0x40285300), fd 40 | {type **1**, 0, 3084, +12 0xb6fe5ce4, +16 user VA 0xb58c7e00 (heap), phys 0, id **0x001e0200**}: an app-owned ring in user memory |
| 45.3977 | AI GET_PROC_PHYADDR (0xc0105a0a) | in {0,0,0,1} → out phys **0x3f5cd000** (u64 +8). Then USER_REMAP 0x268 (616 B) |
| 45.3983–.3988 | acomm MEM_WAKEUP (0xc0085304) ×3 | {0x001e0100} |
| 45.3989 | AI **`'Z' 0x0b` = ai_ioctl_vqe_enable** (0xc0105a0b) | **{dev 0, chn 0, 1, 1}** |
| 45.3991 | acomm MEM_BIND, fd 41 | id **0x001e0400** → {0,0,3084,0, kvirt 0xc4f13000, phys **0x3f5cf000**}. Then USER_REMAP 0xc0c |
| 45.3997 | AI ENABLE_CHN (0x40085a08) | {0,0} |
| 45.3998 | AI SET_DEV_PARAM (0xc00c5a0f) | {0, **0x20000001** (ADC gain), value pointer}. Value not captured |
| 45.3999 | AO GET_DEF_ATTR (0xc0345800) | out {0,0,**16000**,1,16,10,160,0…} |
| 45.3999 | AO SET_DEV_ATTR (0xc0345801) | {0,1,8000,1,16,10,160,0…} |
| 45.4000 | AO GET_DEV_ATTR (0xc0345802) | out = the set attribute |
| 45.4001 | AO ENABLE_DEV (0xc0045804) | {0}, 20.0 ms |
| 45.4202 | AO CREATE_CHN (0xc0085807) | {0,0} |
| 45.4204 | AO GET_CHN_PROC_INFO (0xc010580d) | out phys **0x3f5d1000**. Then USER_REMAP 0x23c (572 B) |
| 45.4207 | MMB_ALLOC `notify_wr_mem` | phys **0x3f5d2000**, **7,460 B (0x1d24)**, USER_REMAP (uncached) at VA 0xb4b41000 |
| 45.4208 | acomm MEM_ADD, fd 42 | {type **0**, 0, 7460, +12 0x004c7348, +16 VA 0xb4b41000, phys 0x3f5d2000, id **0x001f0200**} |
| 45.4212 | AO **ENABLE_CHN** (0xc0085809) | {0,0}: after the MEM_ADD |
| 45.4220/.4303 | `/dev/gpio` SETUP {0,17,1} (EALREADY), SET_VALUE {0,17,**0**} | speaker amplifier off |
| 45.5071 | AI SET_DEV_PARAM | {0, 0x20000001, pointer}, a second time (1.2 ms) |
| 45.5086 | AO SET_DEV_PARAM (0xc00c5806) | {0, **0x03000002** (DAC gain), pointer}. The log says "Set speaker volume: -1" at the same time |
| 45.5112 | acomm GET_STATUS (0xc0045305), fd 40 | {0} |
| 45.5115 | acomm MEM_BIND, fd 45 | id 0x001e0200 → out {type 1, 0, 3084, 0, 0xb58c7e00, …}: binds the app's own ring |

**No steady-state ioctls.** After this there are no audio ioctls in steady state, in 147 s and in 805 s:
audio moves only through shared memory.

**No teardown.** Nothing is torn down at exit in either run: no DISABLE, DESTROY, MEM_RM or MEM_UNBIND.

### 2.3 acomm rings

| Id | Type | Phys | Size | Created by | Mapped by the app | Role |
|---|---|---|---|---|---|---|
| 0x001e0100 | 0 (MMZ) | 0x3f5cc000 | 3,084 | xm_ai (CREATE_CHN) | USER_REMAP | mic PCM. 3,084 = 164 header + 40 meta + 2,880 = 8 × (40 + 320): consistent with the third-party layout, but not observed |
| 0x001e0400 | 0 | 0x3f5cf000 | 3,084 | xm_ai, after **vqe_enable {0,0,1,1}** | USER_REMAP | echo-cancelling (EC) ring, same geometry |
| 0x001e0200 | 1 (user) | VA 0xb58c7e00 | 3,084 | the app (MEM_ADD), bound back at 45.5115 | — | app-internal fan-out of mic frames |
| 0x001f0200 | 0 | 0x3f5d2000 | 7,460 | the app (`notify_wr_mem`, MEM_ADD) | USER_REMAP (uncached) | speaker PCM, read by xm_ao |
| 0xb6c2f1d8 (a pointer value) | 1 | VA 0xb34c4000 | 8,436 | prompt thread at 51.2959 | — | app-internal ring for the prompt |

The AI proc block (616 B at 0x3f5cd000) and the AO proc block (572 B at 0x3f5d1000) are kernel status
structs that the app maps read-only.

### 2.4 Echo cancelling

- **The app does not use 0x0c or 0x0e.** In neither run does it call `ENABLE_ECFRAME` (0xc00c5a0c),
  `ENABLE_ORGFRAME` (0xc00c5a0d) or `SET_EC_SOURCE` (0xc0105a0e).
- **What it does at start-up.** It enables the AI VQE path with `'Z' 0x0b` {0,0,1,1}, then binds the EC ring
  0x001e0400. Handler names come from `xm_ai.ko`'s 18-entry ioctl table and the matching handler order
  (`xm_modules_evidence.txt`):

  | Cmd | Handler |
  |---|---|
  | 0x0b | vqe_enable: reads {dev ≤ 1, chn ≤ 2, enable, ec_enable}; destroys the EC buffer when disabling |
  | 0x0c | enable_ecframe |
  | 0x0d | enable_orgframe |
  | 0x0e | set_ec_source |
  | 0x0f | set_dev_param |
  | 0x11 / 0x12 | set / get_share_mode |

- **The reference signal.** `xm_ao.ko` exports `ao_get_aec_data` / `ao_hal_get_aec_data`: the kernel AO
  provides the echo reference to xm_ai.
- **The canceller is in user space.** The vendor's canceller is WebRTC AEC. During the prompt, at ≈52.2 s, the app
  logs "tpa_webrtc_aec_ref_aud(third_party_apis/webrtc/aec.c:169) WebRtcAec_BufferFarend error! 12004"
  (12004 = WebRTC's bad-parameter code). So even the vendor's own echo cancelling misbehaves in this
  configuration.

### 2.5 The playback that did happen: the pairing prompt

| t (R1) | Event |
|---|---|
| 50.7907 / 50.7936 | prompt thread: `/dev/gpio` SETUP {0,17,1}, SET_VALUE {0,17,**1**}: amplifier **on** |
| 51.2949 | fopen `/mnt/data/ready4pairing.pcm` (20,736 B, i.e. 1.30 s at 8 kHz/16-bit mono), +0.50 s after amp on |
| 51.2955–.2960 | acomm open, MEM_ADD + MEM_BIND of the app's 8,436-byte user ring (id 0xb6c2f1d8) |
| (no ioctl) | PCM reaches the speaker through memory writes to `notify_wr_mem`. **No MEM_WAKEUP on 0x001f0200, no AO ioctl** |
| 54.1825 / 54.1841 | SETUP, SET_VALUE {0,17,**0**}: amplifier **off**, 2.89 s after the file was opened |

GPIO 17 is the amplifier enable, **active high**, driven by the app through `/dev/gpio`.
`sdimage/kmod/INTEGRATION.md` explains why a sysfs export of the same pin also works: `gpio_driver.ko` never
requests its lines.

### 2.6 Not exercised

- Talk-back from any source: RTSP back-channel, the TCP 8686 "SWSW" protocol (server up: "TCP server
  initialized with libev on port 8686"), the cloud.
- `xm_ai` calls: 0x03 CLR, 0x05/0x07/0x09 DISABLE/DESTROY, 0x0c/0x0d/0x0e EC/ORG frames and EC source, 0x11
  set_share_mode.
- `xm_ao` calls: 0x03, 0x05, 0x08, 0x0a, 0x0b/0x0c pause/resume, 0x0e set_chn_vqe_enable.
- acomm MEM_RM and MEM_UNBIND.
- ADC mute (0x20000000) and DAC mute (0x03000000).
- Any `/dev/aenc` or `/dev/adec` ioctl.
- YAMNet detections.
- The gain values themselves (behind pointers).

### 2.7 What a talk-back recording needs

1. **A source the app accepts.** The candidates:
   - The 8686 "SWSW" protocol: local, unauthenticated, framing known from STOCK_AUDIT / the follow-ups (magic
     SWSW, LE length at +20, payload at +24, 6,400-byte buffer).
   - The RTSP back-channel, if the vendor server offers one (unknown).

   Find the codec first. FDK-AAC is initialised, so AAC ADTS is likely; G.711 is possible. The handler at
   0x53c80 in the app shows which. Then build a PC sender with a fixed test signal: 1 kHz tone 3 s, silence
   3 s, a sweep 3 s, then speech.
2. **Marks.** Write `m` at the start and the end of each burst, so the AO/AI/acomm calls beyond K are kept.
   Use 3 bursts of 5–10 s in a 60 s recording, and play a known sound into the mic during one burst for the
   echo-cancelling data.
3. **Tracer extensions:**
   - Follow the value pointer at +8 of 0xc00c5a0f and 0xc00c5806 (4 bytes).
   - Register USER_REMAP/REMAP_CACHED results as snapshot-eligible mappings. Then sample the 164-byte headers
     of the rings at 0x3f5cc000, 0x3f5cf000 and 0x3f5d2000, plus the first frame headers, at ≥ 50 Hz during
     the bursts: rptr, wptr, poll threshold, 40-byte frame header, and the EC frame format.
   - Hook `poll`/`select` on `/dev/acomm` and `/dev/ai` fds, to learn how the app waits.
4. **Expected new calls,** to be confirmed:
   - AI 0x0c/0x0e (the EC frame source);
   - AO 0x0b/0x0c (pause/resume) or 0x0e (VQE);
   - a MEM_ADD/BIND for the talk-back path;
   - GPIO 17 on/off;
   - "Set speaker volume" lines.
   Also keep the app log, for the WebRTC AEC errors.

---

## 3. OSD/region and JPEG

### 3.1 Regions (`/dev/rgn`, all set up by thread 1060 at 45.3198–45.3812)

| Handle | Content | Attached to | Position | Size | Canvas phys / bytes / stride | Alpha word (ATTACH +24) |
|---|---|---|---|---|---|---|
| 0 | date/time text | VPSS grp 1 ochn 0 (2560x1920) | (768, 1826) | 1024×74 | 0x3f580000 / 151,552 / 2048 | 0xaaaa |
| 1 | camera-name text | ochn 0 | (24, 1826) | 352×74 | 0x3f5a5000 / 52,096 / 704 | 0xaaaa |
| 2 | logo (`/mnt/data/logo_3k.argb`) | ochn 0 | (2230, 1790) | 304×100 | 0x3f5b2000 / 60,800 / 608 | 0xaa00 |
| 3 | date/time | ochn 1 (960x720) | (312, 688) | 336×24 | 0x3f5c1000 / 16,128 / 672 | 0xaaaa |
| 4 | camera name | ochn 1 | (8, 688) | 112×24 | 0x3f5c5000 / 5,376 / 224 | 0xaaaa |
| 5 | logo | ochn 1 | (806, 660) | 144×48 | 0x3f5c7000 / 13,824 / 288 | 0xaa00 |

**Calls per region:**

| Call | Number | Fields |
|---|---|---|
| create | `'R' 0x00`, 32 B | {0, handle, 1, 1, 1, w, h, **0xc0**} |
| attach | `'R' 0x06`, 128 B | {handle, mod 9 (VPSS), dev 1, chn 0/1, 1, 1, alpha, …, x at +96, y at +100} |
| get canvas | `'R' 0x08`, 48 B | in {−1, handle} → out {−1, handle, 0, size, phys, 0, 0, stride, w, h, 0xc0, 0} |
| map | USER_REMAP of the canvas phys | once, uncached |
| update canvas | `'R' 0x0a`, 4 B | {handle} |

- **Pixel format.** Format 192 (0xc0) with stride = 2 × width is a 16-bit ARGB format. ARGB1555 versus 4444
  cannot be told apart from the trace.
- **Fonts.** The text comes from `/mnt/data/Perfect DOS VGA 437.ttf` (log: "Font Size 78",
  "Text Dimensions 3872*74").
- **Canvas memory.** The canvases are kernel-allocated MMBs inside the range freed by the vision `model_buf`.
- **Clock updates.** Each second the OSD thread repeats get-canvas + update-canvas for handles 0 and 3 (in R2,
  ≥ 1,500 by 805 s). The canvas addresses never change (single buffer).
- **Exit.** At R1 147.5654–147.5666 each handle gets `'R' 0x07` detach {handle, 9, 1, chn} (16 B), then
  `'R' 0x01` destroy {handle}.
- **Link setting.** `/dev/sys 'Y' 0x18` = 1 (OSD link cfg) is set at 45.1127.

### 3.2 JPEG

**The MJPEG channel.** VENC channel 2 (fd 31) is MJPEG, set up at 45.2053–45.2073:

| Step | Detail |
|---|---|
| Create | `CREATE_CHN` {en_type **1002** (0x3ea, MJPEG; not 26 = JPEG), 960, 720, buffer 691,200, profile 0, by_frame 1, 960, 720, …, rc_mode (+60) **8**, +64 20, +68 20, +72 30} |
| Map | `/dev/venc` mmap of length 0x152000 (2 × 0xa9000) at offset 0x3f2d5000 |
| Read back | `'E' 0x31` and `'E' 0x03` |
| Start / stop | START_RECV(−1) at 45.2060, **STOP_RECV at 45.2073** |

**Never used.** It is never bound and never fed. There is no QUERY_STATUS and no GET_STREAM on it in either
run.

**Not exercised.** The snapshot path is not exercised. A snapshot recording would show whether the app uses
START_RECV + SEND_FRAME (`'E' 0x27`) + GET_STREAM on channel 2.

---

## 4. Third-party cross-check

### 4.1 Section 7 of `HANDBACK_TO_CLAUDE.md` (note: it calls the SoC "GK7206V100")

#### A. Video

**A.1: ISP BE register image**

| Item | Verdict | Evidence |
|---|---|---|
| Bitfield layout and values (WB/DGain at BE+0x354…, CSC +0x8c0/+0x1490.., CCM, gamma, NR, sharpening, per-ISO) | NOT EXERCISED | no MMZ content (limit 1). The BE buffers are mapped with REMAP_CACHED |
| `GET_ALG_BUFF_INFO` gives be_size 0x2400 × 5 | **CONFIRMED** | 45.1162 out {BE 0x3debe000, 0x2400, 5, FE 0x3deca000, 0x100, 1} |
| FE/BE GET/PUT cadence | **CONFIRMED** | ISP thread: WAIT_FRAME_START (~49 ms), then GET/PUT_STAT, GET_ALG, PUT_ALG, every frame (≥ 2,000 by 145 s = 20/s). The BE index rotates over 5 buffers 0x2400 apart. Each frame flushes the BE (0x2400) and FE (0x100). STAT GET/PUT ≈ 30/s (threads 1065 + 868) |

**A.2: sensor sync, MIPI and SYS_MOD_CTRL**

| Item | Verdict | Evidence |
|---|---|---|
| `ISP_OPEN_PIPE` 156-byte sync blob = enable_sensor's 6 × 32 B records | **REFUTED** | 45.1149: all zero except +20 = 0x00010002, +24 = 1, +28 = **0x3006**, +76 = 2. Also +12 = **0x110** (the header calls it bayer_fmt 0..3) and +172 = 0x0000fc00, +176 = **0x60** |
| Timing of `ISP_SYNC_ENABLE` | **REFUTED** | 0x40044d13 is never called in either run |
| MIPI lane rate 594 vs 400 Mbps | **REFUTED** (both) | `VI_SET_MIPI_PHY_CFG` = 0x2a6 = **678** (45.1210) |
| Does the app send SYS_MOD_CTRL after enable_sensor? | **CONFIRMED: yes** | 45.113002 {9, 60, 0} clock off; .113098 {9, 61, 24000000}; .113156 {9, 60, 1}; .113204 {0x3f, 121, 1} reset; .113551 {0x3f, 121, 0} (0.35 ms); .122140 {9, 62} → 24000000. This is between the I2C probe (45.024–45.108) and the init writes. The header's numbers and device ids are right |
| MIS4001 init vs `sensor_tables.h` | **CONFIRMED with one correction** | 175 of 177 entries of `xm_mis4001_2304x1728_25fps_regs` identical in order. VTS: the app writes 0x310d = **0xca**, 0x310c = **0x08** (0x08ca = 2250 lines → 20 fps), the table 0x0708. Then 19 more writes up to 45.504: 3101/3100/4007/3102/401d/4003 and 300b/3007/3006 sequences (`mis4001_vs_sensor_tables.txt`) |
| Exposure/gain/VTS registers | VTS **CONFIRMED** (0x310c/0x310d); exposure/gain registers **CONFIRMED** as written once at 45.198; a user-space runtime path is **REFUTED** | after 45.504 there is **no user-space I2C** in either run (805 s, 3 switches). Runtime AE sensor writes happen in the kernel |

**A.3: SYS, VB, VPSS and VENC**

| Item | Verdict | Evidence |
|---|---|---|
| SYS_INIT work mode {0,1,0} | **partly REFUTED** | 45.1109: pipes 0 and 2–7 are {0,1,0}, but **pipe 1 is {1,1,0}**, and pipe 1 is the one in use (VI dev 1/pipe 1, ISP pipe 1, VPSS group 1). cfg_valid = 1 |
| SYS_EXIT / VB_EXIT before init | **CONFIRMED**, with a naming correction | 45.1105 SYS_EXIT, then 45.1106 `/dev/vb` **0x420a**. 0x420a is **VB_EXIT**: `xm_common.ko` destroys every pool and clears the 200-byte config. The header calls it VB_INIT; the app never sends it after VB_SET_CONFIG |
| VB pools ≤ 29 MB | **CONFIRMED** | 3 × 7,372,800 + 5 × 1,036,800 + 5 × 345,600 = 29,030,400 B; supplement 1; +4 = **20** (not 512) |
| Mirrored second-fd `/dev/venc` mmap + generation check | Mirror **CONFIRMED**; xm_capture's mmap details **REFUTED** | len = 2 × buf_size (0x708000, 0xfe000, 0x152000) on a second fd. **The offset is the stream buffer's physical address** (0x3e496000/0x3f0b0000/0x3f2d5000 = GET_BUF_INFO +0) with prot RW, and **no SET_CHN on the map fd**. GET_BUF_INFO +28 counter 0x1125/0x1126 seen |
| `VENC_SET_RC_PARAM` offsets for 20 fps and QP floor 26 | thresholds and +0xc0..+0xd0 **CONFIRMED**; the H.264 union **REFUTED** for the app's mode | the app uses **VBR** (rc_mode 2). Union at 45.2065: +0xd4 90, +0xd8 100, +0xdc 1, +0xe0 0, +0xe4 0, **max_qp +0xe8 = 40, min_qp +0xec = 22, max_i_qp +0xf0 = 36, min_i_qp +0xf4 = 20** (the log's "vidQpSetting" values). The header's CBR offsets (+0xdc..+0xe8) are not exercised. 20 fps: CREATE src/dst 20, gop 20, stat_time 2 |
| Hardware JPEG channel attributes | exists, **CONFIRMED**; use NOT EXERCISED | section 3.2: payload 1002 (MJPEG), absent from the header |
| Cached MMZ remap 0xc0506d14/15 | **CONFIRMED** | the 80-byte `mmb_info` layout. REMAP_CACHED is used for ISP alg/stat buffers and NPU work memory; USER_REMAP for models, canvases and audio rings. VPSS frames are never mapped into user space |

**A.4: day/night**

| Item | Verdict | Evidence |
|---|---|---|
| AWB R/G/B and avg_luma source offsets | NOT EXERCISED | stat content not captured. The app log `[DN]` lines give the values, not the offsets |
| Confirm ticks 30 (day→night) / 40 (night→day) | 30 **CONFIRMED**; 40 NOT EXERCISED | in DAY, night_cnt reaches 29 and the next tick switches (R2 50.92→53.89 and 662.5→665.49). The highest day_cnt seen in NIGHT is 2 |
| 50 vs 60 Hz PQBin | 60 Hz **CONFIRMED** for this configuration | `PQBin_{day,night}_mis4001_60HZ.bin` opened at 50.93/53.91 and at each R2 switch (208.21, 524.51, 665.51). The selection rule is not exercised |
| stepper0 "6 1"/"6 0" | **CONFIRMED** (3 bytes, **no newline**); serialization with moves NOT EXERCISED | R2: 50.92 "6 0", 53.89 "6 1", 208.19 "6 1", 524.49 "6 0", 665.49 "6 1". xm_capture writes "6 1\n" (4 bytes): untested |

#### B. Audio

| Item | Verdict | Evidence |
|---|---|---|
| B.1 `ACOMM_MEM_BIND` 40-byte response layout | **CONFIRMED** | 45.3973 (2.2): type, prev_bound, size, kvirt u64 at +16, phys u64 at +24, id u64 at +32 |
| B.1 poll_thresh 360 at base+0x18 | NOT EXERCISED | memory store; poll is not hooked. Ring size consistent (2.3) |
| B.1 40-byte AI frame header | NOT EXERCISED | memory |
| B.1 ADC gain 0x20000001, range 0..30 dB, −90 mute | id **CONFIRMED** (45.3998, 45.5071); range and value NOT EXERCISED | value behind the pointer; the app never sends ADC_MUTE |
| B.2 `ACOMM_MEM_ADD(0x001f0200)` before `AO_ENABLE_CHN` | **CONFIRMED** | 45.4208 MEM_ADD, then 45.4212 0xc0085809 |
| B.2 raw S16_LE PCM, rptr advance, flow control | NOT EXERCISED | memory. During the prompt the app makes no AO ioctl and **no MEM_WAKEUP** (2.5) |
| B.2 DAC 0x03000002 gain curve | id **CONFIRMED** (45.5086); curve NOT EXERCISED | value behind the pointer (log "-1"); no DAC_MUTE |
| B.3 GPIO 17 polarity and timing | **CONFIRMED**: active high | 2.5: on 0.50 s before the PCM, off 2.89 s after it started; driven from user space |
| B.3 Does xm_aio.ko register 0x2008f10c drive GPIO 17? | NOT EXERCISED | kernel register; the app drives GPIO 17 itself |
| B.4 `SET_EC_SOURCE` + `ENABLE_ECFRAME` + ring 0x1e0400 during talk-back | NOT EXERCISED (no talk-back) | at start-up the app instead sends **vqe_enable 0xc0105a0b {0,0,1,1}** and binds 0x001e0400 (2.4). 0x0c and 0x0e never appear |

#### C. NPU

| Item | Verdict | Evidence |
|---|---|---|
| C.1 `NPU_SET_DDR_PROTECT`: init values only, or per layer? | **per-segment updates CONFIRMED**; values NOT CAPTURED | 2 GET + 4 SET per vision frame between the 5 runs (1.4); one GET+SET at start-up; none for YAMNet. The struct sits behind a pointer (0xb677eb00) |
| C.2 live RGBX8888 detection boxes | NOT EXERCISED | no detection events; outputs not captured |
| C.2 RGBX8888 input | geometry **CONFIRMED** | 640x360, 4 bytes per pixel, stride 2560, VGS 0xcd, 921,600-byte `svp_rgb_mem`, physical address passed by value. Byte order not exercised |
| C.2 gnn_head 20-channel layout | NOT EXERCISED | the app never loads gnn_head or the pet-only model |
| C.2 VPSS ochn 2 next to a capture process | NOT EXERCISED | the vendor's AI thread is the only consumer: group 1, depth 1, timeout 1000 ms |

#### D. rtsp_proxy / minimal bindlocal

| Item | Verdict | Evidence |
|---|---|---|
| D.1, D.2 | NOT EXERCISED | the recordings preload `xmtrace.so` + our `/lib/bindlocal.so` (cctv-sd v0.7); RTSP traffic is not traced |

### 4.2 ABI headers, item by item (every struct and number the recording touches)

#### `xm_npu/xm_npu_abi.h`

| Item | Verdict | Evidence |
|---|---|---|
| INFERENCE, INIT_CFG, STOP, IMG_EXT_CFG, WAIT_IRQ, SET_DDR, GET_DDR (numbers, sizes, directions) | **CONFIRMED** | 1.6. **Return values: INFERENCE = 3, WAIT_IRQ = 2486..2500** (the header and the code assume 0) |
| CLK_SET, INIT, UNINIT | NOT EXERCISED | never called (xm_npu does not call them either) |
| `xm_npu_ddr_protect` 24 B "via &ptr" | indirection **CONFIRMED**; contents NOT CAPTURED | the 4-byte arg holds a user pointer, the same for GET and SET |
| DDR_INIT_* / DDR_RUN_* constants | NOT CAPTURED | |
| RGBX input format | size, stride, format **CONFIRMED**; RGB order and "no normalization" NOT EXERCISED | 1.7 |
| `xm_npu_net_info` / `xm_npu_hw_ctx` | NOT CAPTURED (behind the INIT_CFG pointer) | `ext_img_addr` = the IMG_EXT_CFG value by value **CONFIRMED**; image_phy = work buffer plausible (the vendor looks up the work-buffer physical address right before INIT_CFG and INFERENCE) |
| Model layout (sec[4..7] contiguous DMA blob; 2 MiB work buffer) | **CONFIRMED** | sizes match `npu_buf` and `npu_work_mem` (1.2) |
| YAMNet: 64×298×1 input; 3 s window | input **CONFIRMED** (19,072 B `img buff`); period 3.0–3.5 s consistent | |
| YAMNet classes ([4] = "other") | **REFUTED** as labels | the vendor configures 5 thresholds: Baby Cry, Cat Meowing, Dog Barking, **Glass Breaking**, Help Calling. Index order NOT EXERCISED |

#### `xm_audio/xm_audio_abi.h`

| Item | Verdict | Evidence |
|---|---|---|
| AI 0x00, 0x01, 0x02, 0x04, 0x06, 0x08, 0x0a, 0x0f (numbers and sizes) | **CONFIRMED** | 2.2 |
| AI 0x03, 0x05, 0x07, 0x09 | NOT EXERCISED | xm_audio calls 0x05/0x07/0x09 at teardown; the vendor never does |
| AI 0x0b (vqe_enable), 0x12 (get_share_mode) | missing from the header | exercised |
| `xm_ai_dev_attr_arg` 84 B | **CONFIRMED**, field by field | 45.3821 |
| `xm_audio_chn_id` 8 B | **CONFIRMED** | {0,0} |
| `xm_audio_proc_info` 16 B | **CONFIRMED** | u64 phys out at +8 (0x3f5cd000; AO 0x3f5d1000). The input +8/+12 are ignored by the kernel (the app passes stack garbage) |
| `xm_audio_dev_param_arg` 12 B | **CONFIRMED** | {dev, id, user pointer}; ids 0x20000001 and 0x03000002 used. Mute ids NOT EXERCISED |
| AO 0x00, 0x01, 0x02, 0x04, 0x06, 0x07, 0x09, 0x0d (all `_IOWR`) | **CONFIRMED** | |
| AO 0x03, 0x05, 0x08, 0x0a, 0x0b, 0x0c, 0x0e | NOT EXERCISED | |
| `xm_ao_dev_attr_arg` 52 B | **CONFIRMED** | default 16000 Hz, set to 8000; frame_depth 10 |
| acomm MEM_ADD, MEM_BIND, MEM_WAKEUP, GET_STATUS | **CONFIRMED** | |
| acomm MEM_RM, MEM_UNBIND | NOT EXERCISED | |
| Notify ids AI 0x001e0100 / AO 0x001f0200 | **CONFIRMED** | the header lacks 0x001e0400 (EC ring) and 0x001e0200 (the app's user ring) |
| `xm_acomm_bind_arg` 40 B | **CONFIRMED** | +12 "reserved": the app passes a code/library address on ADD (0x004c7348, 0x004c72d0, 0xb6fe5ce4). +16 for type 1 holds the **caller's user VA**, not a kernel VA |
| `xm_acomm_ring_hdr` 164 B, `xm_ai_frame_hdr` 40 B | NOT EXERCISED | memory; sizes consistent |
| AENC/ADEC CREATE/DESTROY | NOT EXERCISED | the vendor never ioctls `/dev/aenc` or `/dev/adec` |

#### `xmtap/xmtap_abi.h`

| Item | Verdict | Evidence |
|---|---|---|
| `xm_mmb_info` 80 B | **CONFIRMED** | phys +0, align +4, size +8, order +12, mapped +16, prot/flags 0x103 at +20, mmb_name +24, mmz_name +40 empty |
| MMB ALLOC, FREE, USER_REMAP(_CACHED), USER_UNMAP, VIRT_GET_PHYS (numbers) | **CONFIRMED** | the cached lookup returns phys \| 1 |
| `xm_dirty_area` 12 B and FLUSH_DCACHE_DIRTY | **CONFIRMED** | {phys, virt, size} |
| VENC CREATE_CHN, GET_STREAM 392, RELEASE 384, QUERY_STATUS 88, GET_BUF_INFO 32, SET_CHN (numbers and sizes) | **CONFIRMED** | `xm_venc_buf_info`: phys +0, kernel VA +8, buf_size +16, payload +20, a counter at +28. GET_STREAM +0 = 1 (timeout), +8 = pack array pointer, +12 = pack count. Pack contents sit behind a pointer |
| VENC REQUEST_IDR, DESTROY_CHN | NOT EXERCISED | |
| VPSS BIND_FD (grp << 16) \| chn | **CONFIRMED** | 0x00010000/1/2 |
| VPSS ACQUIRE {ms, ptr} | **CONFIRMED** | |
| VPSS RELEASE 160 B = `xm_video_frame_info` | **CONFIRMED** | 1.7 |
| VPSS SET_OCHN_ATTR / GET_OCHN_ATTR | NOT EXERCISED | |
| `XM_PIXFMT_NV21 = 1` | conflicts with xm_pipeline_abi.h (2) | VI and VPSS pipe use 2, VPSS outputs 0; which enum is right is not decidable from the trace |
| ACOMM numbers | **CONFIRMED** | |

#### `xm_capture/xm_pipeline_abi.h`

| Item | Verdict | Evidence |
|---|---|---|
| SYS_INIT 104 B | layout **CONFIRMED** | values as in A.3 (pipe 1 online) |
| SYS_EXIT, SYS_BIND 24 B | **CONFIRMED** | {VPSS 9, dev 1, chn 0} → {VENC 18, 0, 0} is the only bind |
| SYS_UNBIND | NOT EXERCISED | |
| SYS_MOD_CTRL 12 B and the TBB constants | **CONFIRMED** | A.2 |
| `/dev/sys` `'Y'` 0x04, 0x0e, 0x18, 0x1c, 0x1e, 0x1f, 0x20 | missing from the header | exercised: 0x04 = `drv_sys_get_timestamp` (µs); 0x18/0x1c link cfg; 0x1e/0x1f/0x20 `/proc` text; 0x0e reads a global (returns 1) |
| VB_SET_CONFIG 200 B (12-byte pool entries) | **CONFIRMED** | `max_pool_cnt` 20, not "kernel sets 512" |
| VB_INIT 0x420a | **REFUTED** | it is VB_EXIT |
| VB_CREATE_POOL, VB_GET_CONFIG | NOT EXERCISED | |
| `'B' 0x0f` (64 B, buffer-size query) | missing from the header | exercised |
| VI SET_DEV_CONFIG 60 B {3, RAW10, 2-lane} | **CONFIRMED** | |
| VI CREATE_PIPE 48 B | **CONFIRMED** | bnr 1, 2304x1728, 0x110, 10 bit, −1, −1 |
| VI SET_CHN_CONFIG 44 B | **CONFIRMED** | the app uses depth 1 |
| VI BIND_FD packing | app values: dev fd 0x00010000, pipe and chn fds 0x00000100; `VI_BIND_DEV_PIPE` = 1 | under the header's packing that is dev 1 / pipe 1 |
| VI `'I' 0x0f` (48 B read-back of the pipe config) | missing from the header | exercised |
| VI GET/DISABLE/UNBIND/DESTROY/STOP | NOT EXERCISED | |
| ISP BIND_FD | number **CONFIRMED** | the app uses pipe **1** |
| ISP OPEN_PIPE 180 B | size **CONFIRMED**; field meanings **REFUTED** (A.2) | |
| ISP SET_PIPE_ATTR 12 B {w, h, wdr} | **REFUTED** | the app sends **{30, 1, 75}** |
| ISP GET_ALG/STAT_BUFF_INFO 32 B | **CONFIRMED** | STAT: BE 0x3decd000 0x17c8 × 2, FE 0x3decc000 8 × 1 |
| `xm_isp_buf_node` 32 B | **CONFIRMED** | in ALG buffers +4/+20 hold a kernel-looking 0xc007a935 (garbage, as claimed); in STAT buffers they carry the sizes (0x17c8, 8) |
| WAIT_FRAME_START | **CONFIRMED** | arg 1; returns 0 or 0x80010006 |
| ISP `'M'` 0x0b (16-byte buffer 0x3ded1000/0x4000), 0x0c, 0x0d | missing from the header | exercised |
| ISP CLOSE_PIPE, IS_ONLINE, WAIT_EVENT, SYNC_ENABLE, GET_INIT_PARAM, SYNC_RESET | NOT EXERCISED | |
| VPSS INIT, EXIT, START_PIPE, ENABLE_OCHN | **CONFIRMED** | |
| VPSS CREATE_PIPE 88 B | **CONFIRMED** | 2304, 1728, 2, 0, −1, −1, nr 1 |
| VPSS SET_OCHN_CFG 52 B | **CONFIRMED** | the app uses pix_fmt **0** and depth **1** |
| VPSS `xm_vpss_frame_info_kern` (phy_addr[3] at +0) | **REFUTED** | the descriptor starts with index/w/h; xmtap's `xm_video_frame_info` is right |
| VPSS DESTROY/STOP_PIPE, SET/GET_OCHN_ATTR, DISABLE_OCHN | NOT EXERCISED | |
| VENC CREATE_CHN 104 B | **CONFIRMED** | en_type 96 / 1002 (no MJPEG in the header), profile 2 (HP), rcn_ref_share 1, rc_mode 2 / 8 |
| VENC RC_PARAM | A.3 | |
| VENC START/STOP_RECV, GET/RELEASE_STREAM, GET_BUF_INFO, SET_CHN | **CONFIRMED** | |
| VENC REQUEST_IDR, DESTROY_CHN | NOT EXERCISED | |
| VENC `'E'` 0x30 / 0x31 (set/get chn attr, 104 B), 0x1b / 0x1c (28 B: {0x100, 0x10001, 1, 1000, 40000, …} = VUI timing for 20 fps), 0x27 (SEND_FRAME 208 B, feeds chn 1) | missing from the header | exercised |
| Motor "6 1"/"6 0" | **CONFIRMED** | without "\n" |

### 4.3 Calls the vendor never makes, or makes in another order

**`xm_npu` (`xm_npu_drv.c`, `xm_npu_cli.c`)**

1. **CRIT: return checks.** `run_npu_hw` treats any non-zero INFERENCE or WAIT_IRQ return as an error
   (`xm_npu_drv.c:265-274`). On the camera these return 3 and 2486–2500, so the daemon fails on its first
   inference and the main loop exits (`xm_npu_cli.c:508-510`).
2. **CRIT: one hardware run per frame.** The vendor runs 5 for this model and 2 for YAMNet, with DDR-protect
   updates between them.
3. **Session lifetime.** `INIT_CFG` and `IMG_EXT_CFG` are issued once at open and the fd stays open; there is
   no STOP between frames. The vendor opens, configures, runs, stops and closes in every session.
4. **DDR protect.** The SET values are guessed constants {0x800000ff, 0x80000001, 0x033f033f}, and the saved
   value is restored at close. The vendor GETs and SETs one struct and never restores.
5. **VPSS binding.** `VPSS_BIND_FD` = (0 << 16) | 2: group 0. The vendor uses group 1 (`xm_npu_cli.c:479`).
6. **Frame path.**
   - `/dev/mem` `O_SYNC` (uncached) mmap of each frame, with a CPU NV21 → RGBX conversion done with byte loads
     from uncached memory. That costs far more than the measured 3–5 ms, which was benchmarked on cached host
     memory.
   - Plus a memcpy into MMZ and a 921,600-byte flush.
   - The vendor uses VGS from the physical address and never opens `/dev/mem`.
   - The converter assumes NV21; the vendor's frames carry pix_fmt 0 (NV12 by both third-party enums).
7. **No serialization** against a second NPU user.
8. **Allocator.** MMZ allocation tries `IOC_MMB_ALLOC_V2` (0xc0506d0d) first (`mpi_neo/src/mpi_sys.c`). The
   vendor only uses 0xc0506d0a.
9. **Minor.** ACQUIRE timeout 500 ms (vendor 1000). Work-buffer flush once per frame (vendor ~4–5). 3 Hz
   cadence (a design choice). The YAMNet label table differs.

**`xm_audio` (`xm_audio.c`)**

1. **AI order.** The daemon does SET_DEV_PARAM (ADC_MUTE = 0, ADC_GAIN = 20) before CREATE_CHN, then
   ENABLE_CHN, then MEM_BIND. The vendor does CREATE, then BIND 0x001e0100, then VQE_ENABLE + BIND
   0x001e0400, then ENABLE_CHN, then ADC_GAIN only (twice).
2. **No EC ring.** It never calls VQE_ENABLE and never binds the EC ring. That is fine for push-to-talk, but it
   differs from the vendor's state.
3. **Ring mapping.** It maps the mic ring through `/dev/mem` `O_RDWR|O_SYNC` and writes `poll_thresh` into the
   kernel's ring header. The vendor uses USER_REMAP, and its writes are unknown.
4. **AO set-up.**

   | | Vendor | xm_audio |
   |---|---|---|
   | frame_depth | 10 | 16 |
   | DAC parameters | DAC_GAIN only, after ENABLE_CHN | DAC_MUTE + DAC_GAIN before CREATE_CHN |
   | AO ring | 7,460 B, uncached, `notify_wr_mem` | 12,288 B, cached, `xm_ao_ring` |
   | When | once at start, always enabled | opened on demand per playback (enable/disable cycles untested) |

5. **Wake-ups.** It sends `MEM_WAKEUP(0x001f0200)` after every 20 ms write. The vendor issues none during
   playback.
6. **Teardown.** MEM_UNBIND, MEM_RM, AI/AO DISABLE_CHN, DESTROY_CHN and DISABLE_DEV are kernel paths the vendor
   never runs, even at exit.
7. **Amplifier.** GPIO 17 goes through sysfs. That works, and the polarity is right, but the amplifier comes
   on at the first write; the vendor gives a 0.5 s lead.

**`xm_capture` (`xm_capture.c`)**

1. **CRIT: VB.** `VB_SET_CONFIG` is followed by `/dev/vb 0x420a` ("VB_INIT"), which is VB_EXIT and clears the
   config just set (`xm_capture.c:1301-1306`). `max_pool_cnt` is 512 (vendor 20), with 4 pools (vendor 3).
2. **Object numbering.** SYS_INIT has pipe 0 online (vendor pipe 1). VI uses dev 0 / pipe 0, ISP pipe 0 and
   VPSS group 0 (vendor: 1 for all).
3. **VI/ISP values.** MIPI 594 (vendor 678). VI channel depth 0 (vendor 1). ISP OPEN_PIPE +12 = bayer, a zero
   sync blob and sns_mode 0 (vendor 0x110 / {0x00010002, 1, 0x3006, …, 2} / 0x60). SET_PIPE_ATTR = {w, h, 0}
   (vendor {30, 1, 75}). The MIS4001 runs at **25 fps with VTS 1800** (`xm_capture.c:1231-1232`); the vendor
   runs 20 fps with VTS 2250 (0x08ca).
4. **Missing clock and reset.** There is no SYS_MOD_CTRL sequence. The vendor app does it itself, just before
   the sensor init.
5. **Extra ISP calls.** `ISP_SYNC_ENABLE` and `ISP_CLOSE_PIPE`: the vendor never calls them.
6. **No 3A loop.** There is no per-frame WAIT_FRAME_START / STAT / ALG loop (vendor: every frame) and no
   `'M'` 0x0b/0x0c/0x0d.
7. **VPSS.** ochn pix_fmt 2 and depth 0/0/2 (vendor 0 and 1/1/1). It also issues `SET_OCHN_ATTR` (0x500b),
   which the vendor never calls.
8. **Binds.** `SYS_BIND` VI → VPSS and VPSS ochn 1 → VENC 1: the vendor binds neither. It binds only VPSS 0 →
   VENC 0 and feeds channel 1 through `'E' 0x27` SEND_FRAME.
9. **VENC channel attributes.**

   | | Vendor | xm_capture |
   |---|---|---|
   | Rate control | VBR | CBR |
   | Profile | HP | MP |
   | Stream buffer | 3,686,400 / 518,400 B | 512 / 256 KiB |
   | Frame rate (src/dst) | 20 | 25 (MIS4001) |
   | GOP | 20 | 50 (2 × fps) |
   | stat_time | 2 | 1 |
   | `'E'` 0x30/0x31/0x1b/0x1c | yes (VUI timing included) | none |

10. **VENC mmap and reads.**
    - It sends SET_CHN on the map fd and maps at offset 0 with PROT_READ. The vendor maps at the physical
      address, RW, with no SET_CHN.
    - REQUEST_IDR at start is never sent by the vendor.
    - It calls GET_STREAM with a 35 ms timeout. The vendor calls QUERY_STATUS, then GET_STREAM with a 1 ms
      timeout.
11. **Runtime AE.** AE writes the sensor over user-space I2C (`xm_sensor_i2c.c:270-360`). The vendor does no
    user-space I2C after bring-up.
12. **`/dev/mem`** is used for frames and ISP buffers. The vendor never opens it.
13. **Teardown.** It destroys individual objects. The vendor only issues VPSS_EXIT, VI_EXIT, SYS_EXIT and
    VB_EXIT at exit.

**`xm_rtspd` (`xmtap/xm_rtspd.c`, `xmtap_ring.c`, `h264_rtp.c`)**

- **No device calls.** It reads `/dev/shm` rings, uses poll() and IPv4 only, and has no eventfd, timerfd or
  IPv6. That fits this kernel; `/dev/shm` must be a mounted tmpfs.
- **Nothing to check.** The recordings exercise nothing of it.
- **Inheritance.** It inherits every xm_capture defect through the rings.

### 4.4 Verdict per component

How these compare with `RTSP_REPLACEMENT_REVIEW_2.md` section 3:

- `xm_capture`: unchanged (**rewrite**), with more evidence.
- `xm_npu`: changes from "adopt with fixes" to **rewrite of the runtime**.
- `xm_audio`: now **adopt with fixes**, where Review 2 said "rewrite" for the acomm reader and talk-back. The
  BIND layout and the ADD-before-ENABLE order they fixed are confirmed.
- `xm_rtspd`: unchanged.

**`xm_capture`: REWRITE** (as vf-capture, by replaying the recorded sequence call for call).

Reuse:

- the structs this recording confirms (4.2): SYS_INIT, SYS_BIND, SYS_MOD_CTRL, VB config, VI dev/pipe/chn,
  VPSS pipe/ochn, ISP buf info/node, VENC create, buf info, frame info from xmtap;
- `sensor_tables.h`, with VTS 0x08ca for 20 fps;
- `venc_ring_copy_wrap` and the buffer re-check.

If any part is kept, fix at least: items 1–13 of 4.3, plus the RC union (VBR offsets) and the ISP OPEN_PIPE
and SET_PIPE_ATTR images. Copy the vendor's bytes until their fields are understood.

**`xm_npu`: REWRITE the runtime** (`xm_npu_drv.c` and the grab path of `xm_npu_cli.c`).

**ADOPT WITH FIXES** the model parser (`xm_xmm_model.c`: section map, DMA blob and work-buffer size all match
the vendor's allocations) and the YOLOv8 decode / tracker (unverified against real outputs).

The new runtime must:

1. accept INFERENCE ≥ 0 and WAIT_IRQ > 0;
2. replay the per-session sequence of 1.4 and 1.8;
3. loop over the hardware segments with the DDR-protect pattern. The values and the segment rule come from the
   tracer extension in 1.9; until then, try GET → SET of the unmodified struct;
4. bind group 1 ochn 2;
5. convert with VGS into an MMZ RGBX buffer, with no `/dev/mem`;
6. allocate through `ALLOC` (not V2);
7. serialize vision and YAMNet;
8. take YAMNet labels from the vendor's list (order to be verified).

**`xm_audio`: ADOPT WITH FIXES.** The AI set-up and all audio structs match the recording.

1. Order: AI CREATE, then BIND, then (optional VQE + EC bind), then ENABLE_CHN, then ADC_GAIN. Drop ADC_MUTE.
2. Map rings with `MMB_USER_REMAP` by physical address instead of `/dev/mem`.
3. Keep the `poll_thresh` write only once a ring recording confirms that the vendor does it.
4. AO: frame_depth 10.
5. Set up AO once at start and keep it enabled, like the vendor. If the per-playback open stays, RAM-test
   enable/disable cycles.
6. Use a ring sized like the vendor's (7,460 B uncached) or test 12,288 B.
7. Drop the per-write MEM_WAKEUP.
8. Program DAC_GAIN once after ENABLE_CHN. Find the value (log "-1") with the pointer-following tracer.
9. Give the amplifier a ~0.5 s lead before the first talk-back frame.
10. RAM-test the teardown paths, which the vendor never runs.
11. Full-duplex echo cancelling stays open until a talk-back recording (2.7) exists.

**`xm_rtspd`: keep the Review 2 verdict** (fallback only: rewrite on VFR1, or RSD + vf-rss; adopt `h264_rtp.c`
with fixes). The recordings cannot confirm the handback's claimed R1–R20 fixes, so re-check them against the R
list before any use.

---

## 5. Consequences for `sdimage/vf`

- **`vf_frames.h` (AI ring).** The vendor never copies AI frames. VGS converts straight from the VPSS frame's
  physical address into an MMZ RGBX buffer, and the NPU reads that physical address. Options, best first:
  - vf-capture runs the VGS job and hands an MMZ RGBX buffer (physical address in the slot meta) to vf-npu.
  - The `ai.*` ring's data area lives in MMZ, so vf-npu can run VGS on a slot (check `vf_ring_valid()` after
    the ~5 ms job).
  - CPU conversion from a cached copy, at 4 fps.

  Corrections in either case:
  - `VF_AI_FRAME_RGB` must be 640×360×**4** = 921,600 (RGBX), not ×3.
  - The kind is NV12 (pix_fmt 0) unless a frame capture proves NV21.
- **`vf_audio.h`.** The mic runs at **8 kHz** in the vendor's configuration (AI SET_DEV_ATTR 8000; AO default
  16000 overridden to 8000). `VF_RING_PCM_RATE 16000` is unverified for AI; YAMNet's 16 kHz input comes from an
  8 → 16 kHz resample in software.
- **No `/dev/mem` needed.** The vendor maps every buffer it touches with `/dev/mmz_userdev` USER_REMAP or
  REMAP_CACHED by physical address. That includes kernel-allocated ones: acomm rings, AI/AO proc blocks, OSD
  canvases, ISP alg and stat buffers. vf daemons can drop `/dev/mem` entirely, a SECURITY gain.
- **MMZ budget.**
  - NPU about 6.7 MB.
  - OSD canvases 299,776 B (kernel).
  - Audio rings about 20 KB.
  - VB pools 29.0 MB at the vendor's 2560x1920 main stream. The owner wants native 2304x1728, which is smaller.

---

## 6. Data and reproduction

Everything is in `C:\cctv-1\sdimage\vf\spec\npu_audio_data\`.

**Data files:**

| File | Content |
|---|---|
| `inventory_run1_run2.txt` | per (device, request): max occurrence, recorded count, time span, threads, return values, median duration, and the first record's full bytes as u32 words |
| `npu_sessions_run{1,2}.txt` | complete NPU sessions per thread, call sequences, WAIT_IRQ statistics, argument values, overlap check |
| `ai_thread_run1_first120.txt`, `yamnet_thread_run1.txt` | full call lists of the two NPU threads |
| `mmz_calls_run{1,2}.txt` | every MMB alloc/remap/free/lookup, decoded |
| `audio_calls_run{1,2}.txt` | every `/dev/ai`, `/dev/ao`, `/dev/acomm`, `/dev/aenc`, `/dev/adec` call with all bytes |
| `rgn_calls_run{1,2}.txt` | region calls |
| `mis4001_vs_sensor_tables.txt` | recorded MIS4001 writes vs the third-party tables |
| `model_sec0_headers.txt`, `model_op3_fields.txt` | model sec[0] headers (work buffer, segments), op-3 field histogram |
| `xm_modules_evidence.txt` | objdump/nm extracts: xm_ai/xm_ao ioctl tables; vqe_enable; VB 0x420a = exit; sys `'Y'` 0x20/0x18/0x1c handlers |

**Scripts** (`scripts/`, Python 3, standard library):

| Script | Purpose |
|---|---|
| `inventory.py` | the per-request inventory |
| `npustat.py` | NPU sessions |
| `tid.py` | one thread's calls |
| `devdump.py` | full bytes for chosen devices; run it with `MSYS_NO_PATHCONV=1` from Git Bash |
| `mmz.py` | MMZ calls |
| `i2ccmp.py` | MIS4001 comparison |
| `sec0.py`, `op3.py` | model headers |

All read `captures/run*/decoded.json`, which they never modify.
