# vf-capture: where it does not replay the vendor's calls

vf-capture replays the stock app's bring-up as recorded (run2, `../spec/bringup.json`,
`tools/gen_vseq.py` -> `src/vseq_gen.c`): the same requests, in the same order, with the same
bytes and the same `_IO` values, except handles, user/kernel addresses and time stamps (the
generator masks those classes) and the deviations below. Two independent checks hold vf-capture to
this list:

- the kernel model (`tests/mock_hw.c`) checks every media-thread call of the bring-up against the
  recording with exactly this list applied (its `patches[]` table and the skips), the `_IO` values of
  every thread, the MJPEG channel at run time (D15) and that the recorded sensor writes it leaves
  out are D16's;
- `tests/xm_compare.py` (run by `../tests/xm_compare.sh`) compares a traced run (`tests/trace_shim.c`)
  with the recordings themselves (run1 and run2 `decoded.json`), not with `bringup.json` or the
  generator's output, in every `isp.be` mode (regs, zero, none, vendor), with snapshots and with the
  sensor read-back: a word may differ only where run1 and run2 differ or where this list says so, and
  every recorded call vf-capture does not make must carry one of these numbers;
- with `isp.be=vendor` the kernel model also checks every BE slot handed over (D11): outside the
  per-frame fields it must be one of the two recorded vendor images, byte for byte;
- `tests/test_isp.c` runs the real ISP thread in closed loop with the kernel's slot / sync pipeline
  (disassembled from xm_isp.ko) on a virtual clock: exposure, white balance and statistics (D11, D13, AE).

So a new deviation fails the offline tests until it is listed here and there.

Recorded values are run2's (made with v0.7's dev.ini: HD cap 4096, QP floors 22 / I 20); the BE/FE
images, the AE rules and the statistics definitions are run3-lit's (spec/run3/, 2026-11-29, room light
on, cctv-sd v0.8).

| # | Call(s) | Vendor (recording) | vf-capture | Why |
|---|---|---|---|---|
| D1 | sensor probe | probes GC3003 (I2C 0x3f) before the MIS4001 (0x30) | MIS4001 only; when it does not answer: the recorded clock + reset sequence (5 `SYS_MOD_CTRL` images, 350 us before release), then probe again | the camera has a MIS4001; the GC3003 probe only costs time |
| D2 | `VB_GET_BUFFER_CONFIG` (main) | 2560x1920 (+16/+20) | 2304x1728 | main stream at the sensor's native size (`venc.main.size=native`, default; `vendor` gives back 2560x1920) |
| D3 | `VB_SET_CONFIG` pool 0 | 7,372,800 B x3 | 5,971,968 B x3 (2304x1728x1.5) | follows D2 (the size `VB_GET_BUFFER_CONFIG` returns) |
| D4 | `SYS_GET_CUR_PTS` (`_IOR('Y',0x04,8)`) | the ISP library reads the system PTS | not made | vf-capture stamps frames with its own CLOCK_MONOTONIC (90 kHz for RTP from the encoder's pts when present) |
| D5 | `VPSS_SET_OCHN_CFG` ch 0 | 2560x1920 (upscaled from 2304x1728) | 2304x1728 | D2 |
| D6 | `VENC_CREATE_CHN` 0 / 1 | ch0 2560x1920, buffer 3,686,400, GOP 20, 2560 kbit/s; ch1 GOP 20, 1024 kbit/s | ch0 2304x1728, buffer 2,985,984, GOP 40, 3072 kbit/s; ch1 GOP 40, 1536 kbit/s; so the main stream ring is mapped as 2 x 0x2d9000 instead of 2 x 0x384000 | the owner's rate control (v0.8: HD cap 3072, view 1536, GOP 2 s at 20 fps); D2 |
| D7 | `VENC_SET_CHN_ATTR` 0 / 1 | ch0 4096 kbit/s, ch1 1536, GOP 20 | ch0 3072, ch1 1536, GOP 40; live changes from the control file repeat GET/SET | as D6 |
| D8 | `VENC_SET_RC_PARAM` (final) | QP 22..40, I-QP 20..36 | QP 26..40, I-QP 26..40 (`venc.*.qp_min/qp_max/iqp_min/iqp_max`); the first SET keeps the recorded values | the owner's QP floor 26 (v0.8's S98tuning gives the vendor app the same) |
| D9 | `SYS_CREATE_USER_PROC` (`_IOWR('Y',0x1e,64)`: "xmcl.&lt;pid&gt;", "svp_&lt;pid&gt;"), `SYS_WRITE_USER_PROC` (`_IOW('Y',0x20,24)`); the ISP library's text in `isp_user_proc` | /proc debug text of the vendor's NPU / xmcl code; the ISP library's state every 1.5 s | the user-proc calls are not made; the `isp_user_proc` buffer gets vf-capture's own text (frames, day/night, AE, AWB), with the vendor's protocol (`ISP_LOCK`, write, flush, `ISP_UNLOCK`, every 1.5 s): `cat /proc/umap/isp` | no vendor NPU code runs; the proc text is only read by people |
| D10 | `/dev/vgs`, `/dev/rgn`, `/dev/ai`, `/dev/ao`, `/dev/adec`, `/dev/aenc`, `/dev/acomm`, `/dev/gpio`, `/dev/npu.0`, and the MMZ calls for their buffers (`MMB_ALLOC`, `MMB_FREE`, `USER_REMAP(_CACHED)`, `USER_UNMAP`, `VIRT_GET_PHYS` after the first of these opens); the model, logo and font files | opened and used (OSD, audio, GPIO, NPU) | never opened, no MMZ allocated | no OSD (label / time) yet, audio and NPU are separate daemons (NPU_AUDIO_SPEC), IR goes through motor.ko only (never GPIO) |
| D11 | `ISP_GET_ALG_BUFF` / `ISP_PUT_ALG_BUFF` slot contents; the FE slot | the closed ISP library's per-frame BE image (in steady state the same image every frame except the fields below, run3); its FE slot (0x100 B, flushed every frame) | **`isp.be=vendor`** (the recorded image as the base; the default once CAMERA_TEST V4 has passed with it, until then `regs`): the vendor's own recorded image of the APPLIED state, day = run3 A2 frame 3097 (`be_day_mis4001_2304x1728.bin`, lit room, ISO 256, 4277 K), night = B2 frame 6427 (`be_night_...bin`, forced night with the lamp: CCM off, chroma pair 0/0, night gamma, DRC lift - the vendor's grey), FE = `fe_mis4001.bin`; VENDOR DATA files of `/usr/share/vf` with the sha256 pinned in `src/bebase.c`, anything else (missing, wrong size, wrong hash) falls back to `regs`. Per frame only: the sync block (valid, header, 6 records; update = 1 only on a changed record), the ISP digital gain (Q12 at 0x20ac..0x20b8 and 0x38c/0x390), the WB gains with `isp.awb_apply=1` (Q12 at 0x374/0x378: day = AWB, night = 1.0), the gamma LUT (`isp.gamma`, = the base's LUT), the AE copies (0x20c8 ISO, 0x20cc us, 0x20dc, 0x20f4, 0x20f8, and 0x210c = 0x2114 = 1), the frame counters (0x1858, 0x2120 = +1, FE+0x08). A day/night switch swaps the base. **`regs`** (default): the live BE registers (read once, read-only `/dev/mem` mapping of 0x30101000..0x30109000, `O_RDONLY\|O_SYNC`: not in the recording) as base, plus the sync records, the ISP gain (Q12), WB with `isp.awb_apply`, the gamma LUT, the AE copies; without `/dev/mem` the recorded images (as `vendor`, log W and `be_note`), without those too `none` (log E); `zero`: zeroed windows + the same fields as `regs`; `none`: no slot handed back - a **fixed-exposure diagnostic**: the kernel formats statistics only with the attribute of a slot it has taken (xm_isp.ko `drv_isp_stat_fmt_be_statistics` / `drv_isp_stat_set_be_attr`, run on the real module: 0 of 1522 words), so there is no AE, no AWB and no automatic day/night; log W and `be_note` say so. Its I2C path for the six AE registers is only reached by a change of the gain cap or the mains frequency. In `regs` / `zero` the FE slot is zeroed and the frame counters are not written | the BE contents were unknown before run3; the protocol around them is known (GET -> write -> flush FE 0x100 / BE 0x2400 -> PUT); the kernel's FE copy is a stub (`hal_isp_alg_get_fe_ctrl_args`), so the FE bytes reach no register. The AE copies are part of the 88 bytes 0x20c8..0x211f the kernel does read out of every slot (`hal_isp_alg_get_frame_info`; xm_vpss.ko puts 0x2110 / 0x2114 into the video frame's words +88 / +92 and all of them into its supplement), so every mode that hands slots over writes them. Earlier bugs fixed with run3 (RUN3_DELTA R2): the ISP gain was written as 8.8 (0x100 = 1/16 instead of 4096 = 1.0) and `awb_apply` wrote the WB gains into that channel-equal gain path, not into the WB registers |
| D12 | the first `ISP_GET_ALG_BUFF` / flushes / `ISP_PUT_ALG_BUFF` at bring-up (45.1171 s) | handed over before the first frame | **resolved (no longer skipped in any mode)**: handed over before `VI_START_PIPE` in all four modes (`vendor`, `zero`, `regs`, `none`), matching the recording 128 of 128 | skipping this slot in `regs`/`none` caused `vf-vi-crash`: in online mode `xm_vi.ko` `hal_vi_viproc_online_config` calls `drv_isp_alg_get_be_args` + `drv_isp_update_be_args`; when no BE slot is queued `be_phys == 0`, `drv_isp_update_be_args` returns `-EINVAL` without clearing the uninitialized `kmalloc`'d `be_ctrl_args`, and `xm_vi.ko` ignores the error and dereferences heap garbage (`Oops` at `hal_vi_vicap_dvp_as_tg_close+0x402`). Default `isp.be` is now `vendor`; `regs` and `none` hand over a clean zeroed-window slot with `update=0` sync records at bring-up |
| D13 | day / night | the vendor's rule only (10 Hz, 30 / 40 confirm ticks), evaluated by its own thread (`SAMPLE_IR_AUTO_Thread`) with its own `GET_STAT_BUFF` / `REMAP` / 2 x `UNMAP` / `PUT_STAT_BUFF` per tick | the same rule and constants (replayed against the vendor's `[DN]` log: no difference), evaluated in the ISP thread on every 2nd frame's statistics (10 Hz, no extra calls), on the vendor's own measures (luma = floor(ori_avg / 256) over all 1024 histogram words, group A / the first non-zero count of C, B, A); leaving a forced mode re-arms from the APPLIED state with the dwell satisfied (`dn_rearm`), as the vendor re-arms and run3's forced night in light went back to DAY on its own 40th tick (4.0 s); plus a minimum dwell of 60 s between automatic switches (`isp.dn_dwell_s`) that doubles after every quick reversal (an automatic switch less than twice the dwell after the previous one) up to 1 h, and back to 60 s after a state that lasted; the owner's override (`isp.daynight=auto/day/night`, which also resets the back-off); IR via motor.ko `6 1` / `6 0` as the vendor; at a switch the AE jumps x 1/8 (night) / x 8 (day) (the lit-room exposure ratio is 7.2-7.6 in run3) - only with valid statistics, else nothing could correct it - and decides again 8 frames later | the task's hysteresis + dwell; no flapping at dusk, and a loop (the IR light itself making the scene "bright") dies out instead of switching every minute (`tests/test_algo.c` t_dn_loop: 5 switches in the first 30 min, 7 in 2 h, then 1 per hour) |
| D14 | `MMB_USER_UNMAP` | never (the process exit unmaps) | every MMZ map vf-capture made is unmapped at teardown, before `SYS_EXIT` / `VB_EXIT` | a clean teardown that leaves nothing behind for the next start |
| D15 | VENC 2 (MJPEG 960x720) at run time, only with `jpeg.fps` > 0 (**default 0 = off**) | created, started and stopped at bring-up (rows 119-135 of BRINGUP_SPEC section 4), then never fed or read in either recording: this kernel path (xm_jpege encode and drain) has never run under the vendor app | the feeder sends `START_RECV {-1}`, then the VPSS(1,1) frame with `SEND_FRAME` at `jpeg.fps` (the same 208-byte image as for VENC 1), `STOP_RECV` (value 0x58, as the bring-up's) when snapshots go off; the stream thread polls channel 2 while it receives and reads it the vendor's way (`QUERY_STATUS`, `GET_BUF_INFO` + re-map, `GET_STREAM`, `RELEASE_STREAM`) into `snap.jpg` | snapshots for the web page / ONVIF; off until CAMERA_TEST.md V6c has run it on the camera. run3's rc/jpege pages show the channel as MJPEG **fixqp** with fix QP 0 and qfactor 0, never started (RUN3_DELTA R18): where the rate control keeps the qfactor is unknown, so `jpeg.quality` is not applied (registry `VF_KF_LATER`), the first use logs a warning and V6c checks the picture |
| D16 | the 2nd and 3rd mirror/flip pass (45.43-45.50 s): `3006=02`, read 0x3007, `300b=00 3007=00 300b=01 3006=00 3006=02`, read 0x3007, `300b=00 3007=00 300b=01 3006=00` | 10 writes and 2 reads after the first pass, each pass puts the sensor into standby for ~36 ms (a 68-73 ms frame interval) | not made (the first pass, `300b=00 3007=00 300b=01`, is) | the same final state (0x3007 = 0, 0x300b = 1, streaming); BRINGUP_SPEC: "not needed by a replayer" |
| D17 | `isp.sensor_readback=1` (a test aid, **default 0**) | no sensor read at run time | once a second the ISP thread reads 0x3100, 0x3101, 0x3102 back over `/dev/i2c-0` (`I2C_RDWR`, as the probe and the mirror pass read) and reports them next to the values it handed over (`capture.json` `isp.sensor_lines` / `sensor_code` / `sensor_match`) | CAMERA_TEST.md V4b: does AE reach the sensor through the sync records? |
| D18 | `ISP_WAIT_FRAME_START` at teardown (from the main thread, after `VI_EXIT`, before `SYS_EXIT`); `ISP_CLOSE_PIPE` (`_IO('M',2)`) at bring-up | the stock app's ISP thread is inside WAIT when the app ends; it never calls CLOSE_PIPE | WAIT is called until one does not return 0 (at most 4: a pending frame start, then the 75 ms timeout). When `ISP_OPEN_PIPE` answers 0x80010010 (the pipe is open), `ISP_CLOSE_PIPE` once and `ISP_OPEN_PIPE` again, with a W line | xm_isp.ko marks the pipe busy from a WAIT that returned 0 until the next one is called (ctx+0x830); with the mark set `close(/dev/sys)` gives up after 500 x msleep(1) (0x80010013, kernel line `osal_release - release failed!`) and closes neither the ISP pipe nor VI's: every later start fails at ISP_OPEN_PIPE until a reboot. vf-capture joins its ISP thread after a WAIT that returned 0, so without this every stop or restart ended there (reproduced and fixed on the real xm_isp.ko + xm_common.ko under qemu). The CLOSE_PIPE covers a pipe left by an earlier process; after a process that was killed or crashed **outside** WAIT xm_vi.ko keeps its pipe too, then VI_CREATE_PIPE answers 0x80010010 and only a reboot helps |

Behaviour that is not a device call (so nothing above), but differs from the vendor's library - AE, AWB, DRC,
CCM, ELSC and the per-ISO tuning run in it, closed (RUN3_DELTA R6/R7):

- **AE, the measure**: the vendor's (stock app 0x523b90, 0x5269dc, error at 0x526ba4): not the plain histogram
  mean (that is `ori_avg`, the [DN] luma and the status text) but the mean weighted by w[j >> 4] with
  w[i] = trunc(4 + A (i/64)^(s/128)), s = `hist_ratio_slope` (PQBin ae+0xe4) and A = `max_hist_offset`
  (ae+0x104) at the current ISO, interpolated and rounded as the vendor does (0x523b04). This IS its
  highlight priority; vf has no other highlight rule. On run3's statistics it equals the status text's
  target - error within 0.2 % in 24 of 24 steady halves, and ae_step decides as the vendor did in all 18
  samples (A, C, B2 hold; B1, the lamp in view at night: darker, darker, hold - the vendor was ON its
  target there, 25.5 / 22.2 / 20.3 against 20, while the plain mean read 4.6-6.2). Not taken over: the
  group term behind `hist_stat_adjust` (0 in all PQBin files).
- **AE, the law**: vf's own on that measure and the vendor's targets (PQBin table linear in ISO, rounded),
  tolerance 2 and delays (too dark: not before 8 frames, `black_delay`; too bright: at once, `white_delay`
  0; 0x5271e8, 0x526c34): a decision every 5 frames with the factor (target/measure)^0.6 limited to 0.5..2.
  5 frames because a decision of frame n is in the statistics of frame n+4 or n+5 (slot n is taken at frame
  start n+1, its sensor records are written at n+2, the first frame integrated with them is n+3 or n+4:
  xm_isp.ko, run3 B1); a shorter period acts again before it sees the last step and rings. The vendor
  decides every frame, with steps of 1-2 % (run3 B1).
- **AE, the route**: top step 2245 lines with anti-flicker on (the vendor's), steps k x 8333 us / k x 10000 us
  (trunc lines: 374 749 1124 1499 1874 at 60 Hz, run3 B2 = 749), below them floor(lines) with the rest in the
  gain (each of the 90 recorded states can be set), ISP digital gain floor(256 x gain / again) between the
  analog steps and up to `isp.max_gain_x` (63, the PQBin's; the status text's route ends at 78.7).
- **AWB**: the calibration polyline of the PQBin, no CCM / ELSC writes (the base's, R7): in run3's warm room
  R 0.8-3.6 % low and B 6.3 % high against the vendor (slightly bluer); `isp.awb_apply=0` keeps the recorded
  4277 K gains, and the AWB starts from them. At night the slots carry gains of 1.0 (the vendor keeps its AWB
  running; with chroma 0 only the luma mix changes); vf's AWB rests with the day's gains, so the first DAY
  slot has them.
- **Held from the recorded image** (`isp.be=vendor`): the CCM, the ELSC, the DRC curve (identity by day, B2's
  shadow lift at night: the vendor recomputes it per frame), the per-ISO tuning words (ISO 256 / 101): off
  tuning in other scenes, not broken. The vendor's exact laws (DRC from the histogram, CCM from CT, per ISO)
  are unknown (RUN3_ISP 10).

Not deviations (as recorded): the call order and arguments of SYS / VB / VI / MIPI / ISP / VPSS /
VENC bring-up, the binds (`SYS_BIND` only VPSS(1,0) -> VENC 0; VENC 1 fed with `SEND_FRAME` from
VPSS(1,1)), the MJPEG channel 2 at bring-up (created, started, stopped; its run-time use is D15),
the stream read path (second `/dev/venc` fd, mirrored mmap, `GET_BUF_INFO` generation check, 136-byte
packs, `RELEASE_STREAM` echo), the sensor table (177 writes and the recorded waits,
`data/mis4001_2304x1728_20fps.regs`), the AE seed and the first mirror/flip pass, the teardown order
of BRINGUP_SPEC section 9 (each step only for what this run set up; D18 adds its WAITs after VI_EXIT). The value argument of every
`_IO` request is the recorded one (`src/xm.h` "_IO value arguments": `VI_ENABLE_CHN` 5,
`VENC_STOP_RECV` 0x58, `ISP_WAIT_FRAME_START` 1, `VI_EXIT` 1, `VPSS_EXIT` 1, all others 0 - the same
in every call of both recordings). `ISP_OPEN_PIPE` is sent as recorded (run1's bytes); its bytes +173..+175
are struct padding the app never writes (0xfc in run1 and run2, 0xd8 in run3: RUN3_TRACE 3.2 #5), masked in
both compares (sending 0 would do as well). `/dev/stepper0` is opened `O_RDWR`, as the stock app opens it.
The input of the GET requests whose answer is all the app uses (`VENC_GET_CHN_ATTR`,
`VENC_GET_RC_PARAM`, the value word of the `SYS_MOD_CTRL` clock get) is the app's stale stack;
vf-capture passes zeros there (BRINGUP_SPEC: input "stale stack", the kernel answers it).
