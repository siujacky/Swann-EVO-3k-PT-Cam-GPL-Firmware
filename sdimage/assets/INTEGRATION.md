# parts: new app.sq and data.sq (roadmap Step 1 #6 and Step 2 #10)

Component directory: `sdimage/assets/`. Owned files changed: `sdimage/build_parts.sh`,
`sdimage/overlay/etc/init.d/S81mount_fs`, `sdimage/overlay/etc/init.d/S98tuning` (diffs against their v0.7
content: `assets/diffs/*.diff`). Nothing was run on or sent to the camera; everything below was checked offline
unless it is marked **(camera)** or **(inferred)**.

## 0. Review round: what changed

| Finding | Change (and the test that shows it) |
|---|---|
| 1 (major) the test rootfs could mix versions | `make_test_rootfs.sh` takes **nothing from the overlay but `S81mount_fs`**, and only over the base's own v0.7 copy (any other copy: ERROR); every other file stays the base's. The base argument is mandatory (no stale default). The base's sha256, md5, onvifd firmware string and version are logged, sha256 and firmware also go into the banner. The base's init scripts are checked against the new images (`assets/init_refs.py`): a base whose `S97media` runs `/mnt/app/enable_sensor` with an app.sq without it (enable_sensor diff C) is refused. Tests: `tests/test_rootfs_check.sh` T1-T8 + 3 mutants; T2 applies the real `onvif/ptz/diffs/S98tuning.diff` to an overlay copy and shows the test rootfs keeps the base's S98tuning (no `/tmp/booted`); the mutant "S98tuning taken from the overlay again" (the old behaviour) fails T2. The pre-fix script itself (reconstructed in a scratch copy, run once) fails T1, T2, T3, T5 and T6. Why the base is not required to equal the overlay: the new data.sq is to be flashed first under the flashed v0.7 rootfs (section 7), so that rootfs, unchanged, is the base to test it with |
| 2 staging app/data on the SD card | Section 7.1: never as `rootfs.sq`, md5 check right before `flashpart`, no plain `testboot` after a `push`. Optional integrator diff `diffs/sd_boot.py.optional.diff`: `testboot` refuses whatever in RAM is not a squashfs of at most 2 MiB (superblock `bytes_used`, both paths), `stage` / `testboot --from-sd` take `--name`. Checked offline by `tests/sdboot_diff_check.py` (applied to a temporary copy; sd_boot.py is never run) |
| 3 font failure signature | Section 2.6 (disassembly re-checked) and STOP criteria in section 6 |
| 4 "banner + version text" was weaker than stated | Wording fixed (section 8). And `S81mount_fs` now builds views only when the serial console is on (`console=ttyAMA0`, as testboot/maintboot set it; the same test onvifd and `/sbin/maint-shell` use): a test rootfs flashed by mistake boots exactly like its base (test_mount scenario F, mutant M7). With the optional sd_boot.py diff the test rootfs is staged as `partstest.sq`, so `flash` (which takes `rootfs.sq`) cannot pick it up |
| 5 comments counted as loaded modules | `init_refs.py` strips shell comments; build_parts.sh, check_parts.py and make_test_rootfs.sh use it. The reproducibility build in run.sh uses an overlay whose S97media comments name `xm_bogus` and `/mnt/app/no_such_tool`: accepted, byte-identical images; `insmod xm_bogus.ko` in code: refused (build_checks O2) |
| 6a README diff conflicts with regdb's | Our README hunk now inserts after step 5 and leaves the lines regdb's diff uses alone: it applies before and after `regdb/README-optional.diff` and `onvif/ptz/diffs/README.md.diff`, same result (checked by run.sh) |
| 6b only data could hold our files | `build_parts.sh`: `OURS_APP=()` for app (e.g. the libs C++ shim); build_checks P1 (changed app file not declared: refused) / P2 (declared: MANIFEST.app marks it `test`) |
| 6c expectations hard-coded | test_mount.sh takes the file counts from MANIFEST.*; check_parts.py's app spec is rules instead of a literal tree (swann_2505ac stock; no stock file but enable_sensor; every file stock or declared ours; `lib/libstdc++.so.6` resolves; everything the overlay's scripts use is there): it passes with enable_sensor diffs B + C together and fails with C alone; make_test_rootfs.sh prints the boot lines to expect |
| 6d flash-order claims | Section 7: they cover this change set; with enable_sensor diff C the rootfs with diff B goes first (build_parts.sh refuses C without B in the overlay: build_checks O3; make_test_rootfs.sh refuses it under v0.7: T3) |
| 7 the app flash gains nothing | Section 7: flash data now, app later in one go with a functional app change |
| 8 nits | 8x16 needs the owner's OK, full change list (2.1); `lsmod` wording (6); readdir order (3.4); run.sh prints every step's whole output; the WORK guard resolves `..`, `.` and symlinks (build_checks W1: 11 cases, run on a copy whose delete line only prints); silent prompts are an owner decision (2.3) |

## 1. What changes

| Partition | Change | Reason |
|---|---|---|
| app | `program_name` removed | Only the removed stock `main_app_monitor.sh` read it. No string in `swann_2505ac` or `enable_sensor`, no hit in the rootfs, overlay or onvifd sources |
| data | removed `PQBin_{day,night}_{50,60}HZ_other.bin` | The app names only the six mis4001/gc3003 tuning files (absolute paths) plus dev.ini overrides; its only `PQBin_` prefix belongs to the PQ *export* function (`PQBin_%Y%m%d%H%M%S` + `%s.bin`) |
| data | removed `res/` (3 files) | SDK demo settings; no path or key string in the app |
| data | removed `modules/load` | Vendor loader, replaced by `S97media`; nothing calls it |
| data | removed `modules/xm_dbi.ko`, `xm_lsadc.ko`, `xm_pm.ko`, `xm_fb.ko` | Never loaded (dbi, lsadc) or always fail (pm: needs lsadc; fb: no framebuffer core). The app's only `insmod %s` is for `/mnt/data/modules/gpio_driver.ko` (os_adapters/gpio_linux.c) |
| data | removed the 8 voice prompts (`ready4pairing`, `Setup_is_in_progress`, `Connection_succeeded`, `Connection_failed`, `update_start`, `update_successed`, `update_failed`, `success` `.pcm`) | Pairing / OTA / factory-test sounds; a missing file is logged and skipped (section 2.3) |
| data | removed `logo_960x720.argb` | The app never reads it (section 2.2) |
| data | `Perfect DOS VGA 437.ttf` = **Px437 IBM VGA 9x16** v2.2 (CC BY-SA 4.0) | Licence hygiene; same OSD box sizes (section 2.1) |
| data | `logo_3k.argb` = `sdimage/logo/logo_3k.argb` (byte-exact, tools/make_logo.py) | Our watermark built in; the bind mount is then a no-op |
| data | `siren_sw.pcm` = our own siren (`assets/make_siren.py`), same format, length and level | No vendor audio left; same behaviour if ever triggered (section 2.4) |
| data | `NOTICE.txt` added (731 B) | Font attribution (CC BY-SA 4.0) and origin of our 3 files |
| data | **kept**: `xm_otp.ko`, `xm_cipher_drv.ko`, `PQBin_*_gc3003.bin`, all models, all other modules | xm_otp/xm_cipher_drv: remove the files only after a RAM test without loading them (section 2.5); gc3003: named by the app (sensor variant) |
| rootfs | `S81mount_fs`: RAM-test views, only when the rootfs carries `/usr/share/cctv-partstest` **and** the serial console is on | No loop driver: new images cannot be mounted from the SD card (section 3) |
| rootfs | `S98tuning`: watermark bound only if the data partition's file exists **and differs** from ours | Rootfs and data can be flashed in either order (tested, section 4) |

`build_parts.sh` also has: `OUT=<dir>` / `WORK=<dir>` / `OVERLAY=<dir>` overrides (defaults unchanged: `sdimage/out`,
`~/cctv-parts`, `sdimage/overlay`; an empty `OUT` is refused, and so is a `WORK` that does not resolve (after `..`, `.`
and symlinks) to a directory strictly below `$HOME` or `/tmp`), byte-reproducible images (fixed timestamps,
`SOURCE_DATE_EPOCH`), checks (every stock file the app names is present except the 8 prompts; everything the
overlay's init scripts use from `/mnt/app` and `/mnt/data` is present - programs, literal paths, the modules
S97media loads, comments ignored (`assets/init_refs.py`); every file not listed in `OURS` / `OURS_APP` is
byte-identical to stock), and `MANIFEST.app` / `MANIFEST.data` + `SHA256SUMS.parts` next to the images.

Files of this component (`sdimage/assets/`):

| Path | What |
|---|---|
| `font/Px437_IBM_VGA_9x16.ttf`, `font/LICENSE.TXT`, `font/README.TXT` | the OSD font, unmodified, with the pack's licence and readme |
| `fetch_font.sh` | pinned download + SHA-256/MD5 check + extraction of the three font files (`check`: verify only) |
| `make_siren.py` | generates `siren_sw.pcm` (integer-only, deterministic) |
| `NOTICE.data.txt` | becomes `/mnt/data/NOTICE.txt` |
| `init_refs.py` | what a rootfs's init scripts use from `/mnt/app` / `/mnt/data` (comments ignored) and whether an image (manifest or tree) has it |
| `make_test_rootfs.sh` | builds the parts RAM-test rootfs from a given base (section 3) |
| `make_build.sh` | refreshes `build/` (temporary OUT, never `sdimage/out`) and runs the tests into `build/tests.log` |
| `app_font_sim.py` | model of the app's OSD font rendering (FreeType via ctypes) |
| `tests/run.sh` + `check_parts.py`, `build_checks.sh`, `font_test.py`, `siren_test.py`, `test_rootfs_check.sh`, `test_mount.sh`, `check_view.py`, `sdboot_diff_check.py` | offline tests (section 4) |
| `build/` | built artifacts: `app.sq`, `data.sq`, `MANIFEST.{app,data}`, `rootfs-partstest.sq` (base: the flashed v0.7), `SHA256SUMS`, `MD5SUMS`, build and test logs |
| `docs/` | OSD previews (stock vs new font, as the app renders them) |
| `diffs/` | the changes to the three owned files (already applied), the optional README diff, the optional sd_boot.py diff |
| `analysis/` | the two analysis helpers behind section 2 (not used by build or tests) |

## 2. Decisions and evidence

Method: `swann_2505ac` 2.3.76 (sha256 `56319964…`, stock) is a non-PIE ARM (A32) binary whose strings are reached
through PC-relative literals (`ldr rX,[pc,#n]; add rX,pc,rX`). A capstone-based constant tracker mapped 17,600
string references to code addresses; the functions below were then read in `arm-linux-gnueabihf-objdump` output.
Addresses are virtual addresses in that binary.

### 2.1 OSD font: Px437 IBM VGA 9x16

How the app uses the font (app/fonts.c, third_party_apis/freetype2/freetype2.c, decoded):
- `0x40dc8`: OSD charset of **88 chars** (`a-z A-Z 0-9 ~!@#$%^&*()_+[]\:"<>?,./-` and space); other chars are logged
  as `Not supported char "%c"!`.
- `0x43d7c` draw_and_save: `FT_Set_Pixel_Sizes(face, 0, size)`, per char `FT_Load_Char(face, c, FT_LOAD_RENDER |
  FT_LOAD_TARGET_MONO)` (flags `0x20004`); picture width = sum of `max(bitmap.width, advance.x >> 6)` (+ kerning),
  height = max `bitmap_top` + max (`rows - bitmap_top`); glyphs placed at the pen position (bitmap_left ignored).
  Logs `Font Size       : %d` and `Text Dimensions : %d * %d`.
- `0x40880` app_fonts_get_font: cell width = picture width / 88; `0x40aec` app_fonts_get_str_image: every OSD string
  is cut cell by cell from that picture, width rounded up to 16.
- Sizes from the OSD region table in `.data` at `0x7aa564` (enable, chn, rgn, W, H, font size, logo w, logo h):
  2560x1920 → **78 px** (clock, label) + logo 304x100; 960x720 → **25 px** + logo region 144x48.
- The clock string is `%04d-%02d-%02d %s %02d:%02d:%02d` with SUN..SAT (`0x1a4d0`, table `0x79e338`), e.g.
  `2026-11-28 SAT 23:59:59` (23 chars); the label is swann_config.dat `Name` (onvifd allows letters, digits,
  space and `. - _ : # ( )`). All of these are in the 88-char set.

Metrics (fontTools, design units):

| | stock Perfect DOS VGA 437 | **Px437 IBM VGA 9x16** (chosen) | Px437 IBM VGA 8x16 |
|---|---|---|---|
| unitsPerEm | 4096 | 1600 | 1600 |
| pixel grid | 256 units = 1 px (16 px em) | 100 units = 1 px (16 px em) | 100 units |
| ascent / descent | 3072 / 1024 (12 / 4 px) | 1200 / 400 (12 / 4 px) | 1200 / 400 |
| advance (all 88 chars) | 2304 = **9 px** | 900 = **9 px** | 800 = 8 px |
| hinting | fpgm/prep/cvt | cvt only | cvt only |
| cmap | (0,3) (1,0) (3,1) | (0,3) (1,0) (3,1) | same |
| 88 OSD chars present | yes | yes | yes |
| kern / GPOS | none | none | none |

The app's renderer reproduced with the system FreeType 2.13.2 (`assets/app_font_sim.py`, ctypes; the app links its
own FreeType 2 statically, version unknown, at least 2.12 by its module names `ot-svg` / `svg-hooks` (inferred)):

| size | stock: cell, picture | 9x16: cell, picture | 8x16: cell | clock box (23 chars) |
|---|---|---|---|---|
| 25 px (960x720) | 14 px, 1232 x 24 (asc 19, desc 5) | **14 px, 1232 x 24 (19, 5)** | 13 px | 336 x 24 |
| 78 px (2560x1920) | 44 px, 3872 x 74 (asc 59, desc 15) | **44 px, 3872 x 74 (59, 15)** | 39 px | 1024 x 74 |

So the OSD boxes keep exactly their size and position with 9x16 (8x16 would be 11 % narrower).
**Expected visual difference:** at the design size (16 px, integer scale) 75 of the 88 glyphs are pixel-identical
to the stock font; 13 differ: `m v w x M T V W X Y Z 0 ~` (the VGA ROM's 9-dot alternates: one column wider, `0`
wider with the same dot, a different tilde). At the camera's sizes (25 and 78 px, not multiples of 16) more glyphs
differ by a few edge pixels because the stock font carries TrueType hinting code and Px437 does not (25 px: 21
glyphs identical, e.g. digits `2 4 8` differ by 2..5 px, `3 5 6 7 9` by 7..11 px; the 13 alternates by 26..85 px).
The text keeps its size, position, weight and VGA look. Previews as the app renders them (white = text pixels):
`assets/docs/osd_{stock,new}_{25,78}px.png`, `assets/docs/charset_stock_over_new_{16,25}px.png`.

**Owner sign-off needed:** the task named Px437 IBM VGA **8x16**; this component ships **9x16** from the same pack
and licence because it keeps the OSD boxes exactly. If the owner prefers the exact stock glyph shapes of 8x16 (only
`v` and `~` differ in design; boxes 11 % narrower), the change is not one line: `fetch_font.sh` (member name and
SHA-256), the file in `assets/font/`, `build_parts.sh` (`FONT_SHA256`, source path, header), `tests/check_parts.py`
(`FONT_SHA`), `NOTICE.data.txt` (font name), `tests/font_test.py` (it requires the stock cell size and rejects 13/39 px
cells by design: give it the 8x16 cells as the new expectation), `tests/run.sh` (font path), `diffs/README.md.diff`
and this file; then rebuild data.sq and rerun the tests.

Download: `https://int10h.org/oldschool-pc-fonts/download/oldschool_pc_font_pack_v2.2_linux.zip` (v2.2,
2020-11-21; no signatures published): sha256 `b30dc3ecc9931ad2dd8be7517dd01813c8834a1911b582ab7643191b41a3d759`,
md5 `e4e114151d7d9d4baf7b0f69b6645043` = the md5 on the project's download page; two downloads gave the same bytes.
Member `ttf - Px (pixel outline)/Px437_IBM_VGA_9x16.ttf`, sha256
`6e28fafe0d5d85a4697eeb34c3a408c96cda863a7350ef5d05df76878c030184`, shipped unmodified (`assets/font/`, with the
pack's `LICENSE.TXT` and `README.TXT`). `assets/fetch_font.sh` re-downloads and verifies; `fetch_font.sh check`
verifies the committed files.

### 2.2 Watermark logos

- `0x1b1f8` (watermark init): reads `/mnt/data/logo_3k.argb` once (ReadFileAndSize, HAL+84), then creates the 6 OSD
  regions of the table above. `/mnt/data/logo_3k.argb` is the app's only logo path; there is no `.argb` or
  `logo_` string for the 960x720 file, and the SD logo region is 144x48 (the file is 144x47), filled by scaling
  (`sd_scale_thread`, inferred from the names). So `logo_960x720.argb` is never read → removed. **(camera)**: the
  RAM test confirms it (our logo must still appear on the 960x720 stream).
- data.sq carries `logo_3k.argb` = `sdimage/logo/logo_3k.argb` (60,800 B = 304x100 ARGB1555, sha256
  `82cf81dc0fc9435e54bbecc084dbcb5af1eb414d3fbd35725f9a6144ed24dd28`; build_parts.sh refuses the vendor logo).
- `S98tuning` binds `/etc/cctv/<logo>` only when `/mnt/data/<logo>` exists and `cmp` says it differs, and logs either
  `[sd] watermark: /mnt/data/logo_3k.argb is ours` or `[sd] watermark: /etc/cctv/... bind-mounted over ...`.
  The rootfs keeps `/etc/cctv/logo_*.argb` (needed while an older data partition may be flashed).

### 2.3 Voice prompts: removed

- `0x246ec` user_led_sound_cb (user_main.c, `LED_SOUND Event: %d`): event 0 → `ready4pairing`, 1 →
  `Setup_is_in_progress`, 2 → `Connection_succeeded`, 3 → `Connection_failed`, 11/12/13 → `update_start` /
  `update_successed` / `update_failed`; all other events only set LED patterns. `success.pcm` is played only by the
  factory mic/speaker test (`npcnnt_slot_handler_FMSetEnableMicSpeakerTest_thread`, TCP 8686 slot protocol) and next
  to `/mnt/data/err.pcm` (a prompt that is missing even in stock).
- Playing = HAL+808 = `0x585ac`: stores the path and starts `media_audio_play_audio_file_thread` (`0x58614`) unless
  one runs. The thread switches the speaker amplifier on (+500 ms), reads the whole file with ReadFileAndSize
  (`0x435b0`: `fopen` fails → returns -1, size and buffer untouched = 0/NULL), then: size ≤ 0 → logs
  **`fail to read audio file: %s`** (media/audio.c line 209), frees its buffers, after 2 s switches the amplifier off
  and clears its thread handle. No retry, no crash, later plays work. ("Audio file not found" is the REST API's
  message on TCP 85, which does not run.)
- Which events the app raises in cctv-sd was not traced (the callback is handed over at `0x24c00`; its callers were not
  followed). Pairing (0..3 after the vendor's AP pairing) and OTA (11..13) do not run here (inferred). If the app
  raises event 2/3 on its own Wi-Fi checks, the camera used to say "Connection succeeded/failed" and is now silent
  (the RAM test shows it: `LED_SOUND Event` / `fail to read audio file` lines). Saves about 212 KiB packed.
- **Owner decision:** silent (this build) or own recordings. For a fall monitor in a bedroom no voice is the quieter
  default, but if the RAM-test log shows events 2/3 on Wi-Fi loss/recovery, the owner loses an audible "Wi-Fi lost"
  cue and should decide whether it is wanted. Own prompts (espeak-ng/Piper, 8 kHz s16le, our own work) can be added
  later as new files with the stock names (`OURS` in build_parts.sh).

### 2.4 Siren: replaced with our own

- Format of the stock `siren_sw.pcm` (252,058 B, no header): raw signed 16-bit little-endian mono, **8000 Hz**.
  Evidence: as s16le it is a clean waveform (no byte noise; mean -1.8, peak 23013) whose zero-crossing frequency
  sweeps about 840 → 1770 Hz in 1.4 s cycles with ~0.45 s gaps; the play thread sends non-`ulaw` files as 16-bit PCM
  frames of 160 bytes (a `ulaw` name is decoded from u-law first); the voice prompts in the same format have a pitch of
  150..195 Hz when read at 8 kHz (300..390 Hz at 16 kHz is implausible for these voices) and 99 % of their energy
  below 3 kHz; the mic and RTSP audio run at 8 kHz.
- Users of the file: TCP 8686 slot handlers (custom-siren preview) and `tpa_swann_user_play_siren_thread` (Swann
  cloud command / PIR siren). None is reachable in cctv-sd (inferred).
- Ours (`make_siren.py`, integer-only, byte-identical on every machine): same length (126,029 samples), a "whoop"
  like the stock one: 0.2 s silence, 11 x (1.0 s sweep 650 → 1650 Hz, 0.4 s silence), silence to the end. RMS 6089
  vs stock 5963 (+0.18 dB), peak 10400 vs 23013 (not louder), no DC, no clipping. sha256
  `806509cd22593f7e4ec8441373750aeeb839d1a4710d599156e534c8366100b9`. Kept rather than removed so that a siren still
  sounds if the app ever plays it (a safety device should not go silent unexpectedly); 60 KiB packed vs 80 KiB.

### 2.5 xm_otp.ko stays

The rootfs agent stops loading it; its file stays until a RAM test without it has shown video, audio and AI
unchanged. Then add `modules/xm_otp.ko` (and later `modules/xm_cipher_drv.ko`) to `REMOVE` in build_parts.sh. The
overlay's S97media no longer loads it, so build_parts.sh accepts that; `make_test_rootfs.sh` with a base whose
S97media still loads it (v0.7) then refuses (`MISSING S97media: /mnt/data/modules/xm_otp.ko`). Add `xm_otp` to
`ABSENT_OK` in `init_refs.py` only when such a base must still be tested (its insmod would print
`[sd] media: xm_otp FAILED`, harmless by the rootfs agent's analysis).

### 2.6 What a broken font does to the vendor app (finding 3, disassembly re-checked)

`draw_and_save` (`0x43d7c`): FT_Init_FreeType (`bl 0x3ccd64`), FT_New_Face (`bl 0x3d27c4`) and FT_Set_Pixel_Sizes
(`bl 0x3d5ba0`) each branch on a non-zero result to a stub (`0x441e8` / `0x44250` / `0x4421c`) that logs `"%s\n"`
through `0x3b174` with `third_party_apis/freetype2/freetype2.c` (lines 358 / 364 / 370) and `draw_and_save`, and then
jumps back to the next step (`b 0x43db4` / `b 0x43dd0` / `b 0x43de8`). In the glyph loop FT_Load_Char
(`bl 0x3d1ef8` at `0x43e48`) is not checked: the next instruction reads `face->glyph` (`ldr r4, [r7, #84]`). With a
font file that cannot be opened there is no valid face, so this read faults (inferred from the code; not run): the
app dies at every start, S99camera prints `[sd] main app exited - restarting in 3 s` every few seconds, no video,
RTSP or AI. Likelihood: low - the font is pinned by SHA-256 (build, and the view's check at boot), loads in FreeType
2.13.2 (font_test.py), and a missing stock font would do the same. The RAM test's STOP criteria (section 6) catch it.

## 3. RAM test without a loop driver: views in a test rootfs

### 3.1 The views (S81mount_fs)

The kernel has no loop driver, so `app.sq` / `data.sq` files cannot be mounted from the SD card. Instead a **test
rootfs** carries `/usr/share/cctv-partstest/`: `MANIFEST.app`, `MANIFEST.data` (every entry of the new images: type,
mode, size, SHA-256, source, path) and the new images' files that are not on the camera yet (source `test`: font,
logo, siren, NOTICE.txt = 339,853 B, +73,728 B packed).

`S81mount_fs` (the same file in normal and test rootfs) builds the views when `/usr/share/cctv-partstest` exists
**and** `/proc/cmdline` has `console=ttyAMA0` (sd_boot.py `testboot`, `load`/`boot` and `maintboot` set it; a normal
boot from flash has the stock `console=null`, STOCK_AUDIT.md), per partition:
1. mounts the flash partition read-only at `/run/partstest/flash.<app|data>`;
2. mounts a 64 KiB tmpfs at `/run/partstest/view.<app|data>`, creates the manifest's directories (with their
   modes) and symlinks, and for every file an empty file with the flash or test-rootfs file bind-mounted on it;
3. checks **every** file of the view against the manifest's SHA-256 (BusyBox `sha256sum -c`);
4. sets the view read-only (`mount -o remount,bind,ro`) and moves it onto `/mnt/app` / `/mnt/data`
   (the bind mounts move with it).
Removed files are simply absent. Any error or mismatch → `[sd] <p>: RAM-TEST view FAILED - using the flash
partition as it is`, the half-built view is detached (`umount -l`) and the flash mount is moved to `/mnt/<p>`: the
camera keeps working, the test is just not valid. A normal rootfs has no `/usr/share/cctv-partstest`: two plain
mounts with the same messages as before (`[sd] app mounted`, `[sd] data mounted`). A test rootfs booted without the
console (flashed by mistake, normal boot) prints `[sd] parts test rootfs without the serial console: no test views,
flash partitions as they are` and does the same two plain mounts: it runs exactly like its base.

### 3.2 The test rootfs (make_test_rootfs.sh)

`make_test_rootfs.sh <base rootfs.sq> <parts dir> [<out.sq>]` - both arguments required. The base is **the rootfs the
new images are to run under**:
- the rootfs flashed on the camera now (`sdimage/release/v0.7/rootfs.sq`): tests the images before they are flashed
  under it - the configuration of flash order "data first" (section 7). `build/rootfs-partstest.sq` is this one.
- or the new production rootfs from `build.sh` of the same integration state: tests them with the rootfs that will
  be flashed next.

The test rootfs is that base **unchanged** plus `/usr/share/cctv-partstest` and a new `/etc/sd-image-version`. Of the
overlay only `S81mount_fs` is taken (the views need it), and only over the base's own copy of v0.7's S81mount_fs
(sha256 `ee4ff027…`) or if the base has the overlay's already; any other copy stops the build. So no script of
another version meets the base's programs (for example onvif/ptz's S98tuning, which creates `/tmp/booted` and needs
the new onvifd, or an S97media that expects another `enable_sensor`). The log names the base (size, sha256, md5,
onvifd firmware string, version text) and lists the base's init scripts that differ from the overlay (a NOTE, not an
error: it says which rootfs is tested).

Checks: the manifests describe the images exactly (entries, types, link targets, SHA-256); the base's init scripts
find everything they use from `/mnt/app` and `/mnt/data` in the new images (`init_refs.py`; e.g. v0.7's S97media runs
`/mnt/app/enable_sensor`, so an app.sq without it is refused with "this base cannot RAM-test them" and "flash that
rootfs before these images"); the result fits the 2 MiB initrd window. The version line becomes
`PARTS RAM-TEST (RAM only, never flash this rootfs; base <sha256:12> <onvifd firmware>; app.sq <sha:12> data.sq
<sha:12>) | <base version text>`, and the script prints the console lines the boot must show (counts from the
manifests).

### 3.3 Build, stage, boot

```
# WSL - images (or use assets/build/) and the test rootfs of the flashed v0.7:
OUT=/mnt/c/cctv-1/sdimage/out/parts bash /mnt/c/cctv-1/sdimage/build_parts.sh
bash /mnt/c/cctv-1/sdimage/assets/make_test_rootfs.sh /mnt/c/cctv-1/sdimage/release/v0.7/rootfs.sq \
     /mnt/c/cctv-1/sdimage/out/parts /mnt/c/cctv-1/sdimage/out/parts/rootfs-partstest.sq
# or, for the new production rootfs: build.sh first (OUT=<dir> keeps sdimage/out), then its rootfs.sq as the base
# or everything at once into assets/build (+ tests):  bash /mnt/c/cctv-1/sdimage/assets/make_build.sh [<base>]
```
Staging (from a running camera with Wi-Fi, PC serving the files on port 8765):
- current sd_boot.py: `sd_boot.py stage --url http://<pc>:8765/rootfs-partstest.sq --md5 08b646a7e1be33d7a82be907413dccf3`
  (the md5 of `build/rootfs-partstest.sq`), reach U-Boot, `sd_boot.py testboot --from-sd`. **Before any later
  `sd_boot.py flash`, stage the production rootfs again** (flash writes whatever `rootfs.sq` is on the card) and check
  the size `flash` prints (`rootfs.sq: N bytes loaded`): N must be the production image's size, not 1,724,416.
- with the optional sd_boot.py diff (section 5): `stage ... --name partstest.sq` and `testboot --from-sd --name
  partstest.sq`: `rootfs.sq` on the card stays the production image, so `flash` cannot take the test rootfs.
The app/data images themselves are staged only for flashing (section 7.1), never as `rootfs.sq`.

### 3.4 Differences from a real squashfs mount

"flash" files are the stock files every cctv-sd app/data partition since v0.5 carries (build_parts.sh asserts they are
byte-identical to stock; at boot the SHA-256 check proves it on the camera). Differences, none of which the app is
known to look at: tmpfs + bind mounts in `/proc/mounts`, other inode numbers and statfs values, the order `readdir`
returns entries in (tmpfs vs squashfs; nothing known depends on it), and `/run/partstest/flash.*` stays mounted.

## 4. Offline tests

`wsl -d Ubuntu-24.04 -- bash /mnt/c/cctv-1/sdimage/assets/tests/run.sh [<parts dir> [<base rootfs.sq>]]`
(no root; about 1 minute; without a parts dir it builds the images twice itself; base default: the flashed
`sdimage/release/v0.7/rootfs.sq`). It prints every step's whole output; `assets/make_build.sh` writes it to
`build/tests.log`. Result of the last run (exit code 0): **11 passed, 0 failed**.

| Step | What it proves | Broken variants that must fail (all do) |
|---|---|---|
| script syntax | bash -n; `S81mount_fs`/`S98tuning` with the camera's ARM BusyBox `sh -n` (qemu); Python parses | |
| fetch_font.sh check | committed font/licence files = pinned hashes | |
| build twice | two builds in different WORK dirs give byte-identical app.sq, data.sq, manifests; the second one uses an overlay whose S97media comments name `xm_bogus` and `/mnt/app/no_such_tool` (comments do not count) | |
| integration diffs | `diffs/{build_parts.sh,S81mount_fs,S98tuning}.diff` reverse-apply to the current files; `README.md.diff` applies to README.md, before and after regdb's and onvif/ptz's README diffs (same result); enable_sensor's diff C still applies to build_parts.sh; `sd_boot.py.optional.diff` applies to a copy, compiles, its `check_initrd` accepts the v0.7 rootfs and refuses app.sq, data.sq, a non-squashfs and an empty `md` output | |
| build_checks.sh | WORK guard: `$HOME`, `$HOME/.`, `$HOME/`, `$HOME/x/../..`, `$HOME/x/../../y`, `/tmp`, `/tmp/../etc`, `/`, `<tmp>/../../y` refused, `<tmp>/a/../b` and `/tmp/x` accepted (on a copy whose delete line only prints) | O2 S97media loads `xm_bogus.ko`; O3 build_parts.sh + enable_sensor diff C with an S97media that runs `/mnt/app/enable_sensor`; P1 changed app file not in OURS_APP (P2: in OURS_APP → accepted, `test` in MANIFEST.app) |
| check_parts.py | 17 checks: headers (xz, 64 KiB, fit); app: swann_2505ac stock, no stock file but enable_sensor, every file stock or declared ours, libstdc++.so.6 resolves; data = stock minus the 22 files, 37 stock files byte-identical, our 4 files pinned, 13 app-named stock files present; everything the overlay's init scripts use (34 uses, 24 modules) present; manifests exact | 12 defects: ISP file missing; vendor logo back; stock font back; xm_osal.ko missing; res/face.json left; a model changed; program_name left; enable_sensor gone while S97media runs it; app file changed, not declared; libstdc++.so.6 dangling; S97media loads a missing module; S97media runs a missing program. And 3 harmless changes must pass: a comment naming a missing module, a comment naming a missing program, enable_sensor diffs B + C together |
| font_test.py | app's renderer (FreeType) at 25/78 px: same cell, height, ascent, descent; 88 chars; glyphs fit cells | 8 px cells; 7 px cells (glyphs wider than cells); cmap cut at `0` |
| siren_test.py | length = stock, RMS ±1 dB, peak ≤ stock, no clip/DC, 11 rising 500..2000 Hz sweeps with silence, regenerates identically | 6 dB louder; 16 kHz pitch; cut short; 8-bit samples |
| make_test_rootfs.sh | the test rootfs of the flashed v0.7 builds, manifests match the images, base scripts vs images OK, ≤ 2 MiB | |
| test_rootfs_check.sh | T1 test rootfs = base + payload + S81mount_fs + version line, every other entry identical (type, mode, link, SHA-256), version names base sha + firmware; T2 overlay copy with onvif/ptz's S98tuning (`/tmp/booted`) and a changed S97media: the base's are kept, NOTE names them; T3 app.sq without enable_sensor under v0.7: refused; T4 the same under a base running `/usr/sbin/enable_sensor` (the tests' stand-in for B's `/usr/libexec/cctv/enable_sensor`: any rootfs path counts): accepted; T5 unknown S81mount_fs: refused; T6 missing arguments: usage; T7 a test rootfs as base: refused; T8 no manifests: refused | mutants of make_test_rootfs.sh: S98tuning taken from the overlay again (fails T2); no init_refs check (fails T3); any S81mount_fs replaced (fails T5) |
| test_mount.sh | the real `S81mount_fs` + `S98tuning` under the real ARM BusyBox (qemu-arm-static), chrooted in the unpacked rootfs with a read-only root, in a user+mount+pid namespace; squashfs mounts emulated by read-only binds of unpacked images and `/proc/cmdline` by a bound file (testboot: `console=ttyAMA0,115200`; flash boot: `console=null`) - the only test doubles; checks what a process sees under /mnt (entries, types, link targets, SHA-256 of every file, EROFS on create and on open-for-write of every file, mount counts, leftovers, log lines) | 7 mutants, see below |

test_mount.sh scenarios (flash = the camera's partitions; the emulated v0.6 flash was checked identical to
`sdimage/out/{app,data}.sq`, the images flashed now; file counts from the manifests):
- **A** test rootfs of the flashed v0.7, testboot, v0.6/v0.7 flash → `/mnt/app`, `/mnt/data` equal the new images,
  read-only; app 3 files (0 test, 3 flash), data 41 files (4 test, 37 flash); mounts: `/mnt/app` 4, `/mnt/data` 43
  (v0.7's S98tuning binds `/etc/cctv/logo_3k.argb` over the view's identical file).
- **A2** test rootfs of a production rootfs with the new S98tuning → views; "is ours", `/mnt/data` 42 mounts.
- **B** one flash file changed → data view refused (`PQBin_day_mis4001.bin: FAILED`), flash used as it is, no
  leftover mounts; app view still OK.
- **F** test rootfs on a normal boot from flash (`console=null`) → no views, plain mounts, the "no test views" line.
- **C** new production rootfs + old flash → plain mounts, our logo bind-mounted over the vendor's.
- **D** new production rootfs + new data flashed → plain mounts, no bind (0 mounts on logo_3k.argb).
- **E** the base as it is (v0.7, unconditional bind) + new data flashed first → logo still ours, the missing
  `logo_960x720.argb` is skipped without error.
- Mutants, each detected: view left writable (no `remount,bind,ro`); no SHA-256 check; test views never enabled;
  failed view not unmounted; payload taken from flash; S98tuning with the old unconditional bind; views on every
  boot (no serial-console test).
The expectations adapt to the base's S98tuning; test_mount.sh was also run with a production-style base (v0.7 + this
component's two scripts): all scenarios and mutants passed.

Not covered offline: the vendor app itself running on the views (needs the media hardware), the camera's FreeType
version, the real squashfs + MTD mounts on kernel 5.10 (same syscalls: MS_BIND, MS_MOVE, MS_REMOUNT|MS_BIND|
MS_RDONLY, MNT_DETACH), the real U-Boot output of the optional sd_boot.py check (simulated from U-Boot 2020.01's
`md.l` format).

## 5. Changes for the integrator (files I do not own)

**Required: none.** build.sh copies the two overlay scripts as usual; `/etc/cctv/logo_*.argb` must stay in the rootfs
for now. Compatible with the rootfs agent's S97media with or without `xm_pm`/`xm_fb`/`xm_otp` (comments are ignored).

Optional, README.md (`assets/diffs/README.md.diff`, against the current README; applies before or after
`regdb/README-optional.diff` and `onvif/ptz/diffs/README.md.diff`, same result - run.sh checks it):
```diff
--- a/README.md
+++ b/README.md
@@ -13,9 +13,9 @@
 |---|---|---|
 | boot, bootargs, kernel | 0x0 – 0x340000 | stock U-Boot, env (only `bootarg_mtdparts` changed), stock kernel |
 | rootfs | 0x340000, 2 MiB | **ours**: stock userland minus backdoors, BusyBox **1.38.0** (static, no servers / TLS), onvifd, init scripts, Dropbear **2026.94** SSH (maintenance, off by default) |
-| app | 0x540000, 3968 KiB | **trimmed**: only `swann_2505ac`, `enable_sensor`, `program_name`, `lib/libstdc++` |
+| app | 0x540000, 3968 KiB | **trimmed**: only `swann_2505ac`, `enable_sensor`, `lib/libstdc++` |
 | swann | 0x920000, 1536 KiB | **erased** (was SwannAgent: AWS IoT + TUTK P2P cloud agent) |
-| data | 0xAA0000, 5 MiB | stock ISP tuning / NPU models / drivers / sounds **minus the Agora cloud-video SDK** |
+| data | 0xAA0000, 5 MiB | stock ISP tuning / NPU models / drivers, **minus the Agora cloud-video SDK, dead files and the voice prompts**; OSD font (Px437 IBM VGA 9x16, CC BY-SA 4.0), watermark and siren are ours (`sdimage\assets\INTEGRATION.md`) |
 | config | 0xFA0000, 384 KiB | settings (JFFS2, the only writable partition) |
 
 ## Using it
@@ -247,6 +247,13 @@
    U-Boot, **RAM-test first**: `sd_boot.py testboot --from-sd` (nothing written), then
    `sd_boot.py flash` (rootfs: write + read-back compare + save env), `sd_boot.py flashpart --part app|data --name <file>`,
    `sd_boot.py erasepart --part swann`.
+   Vendor partitions: `build_parts.sh` takes `OUT=<dir>` (default `out\`). Put `app.sq` / `data.sq` on SD
+   partition 1 under their own names, never as `rootfs.sq` (`stage` writes only `rootfs.sq`; use
+   `sd_boot.py push --file <img> --name data.sq` - afterwards only `testboot --from-sd`, the image stays in
+   RAM - or `wget` + `md5sum` in `sd_boot.py sh`) and check their md5 right before `flashpart`. RAM test
+   without flashing them (the kernel has no loop driver): `sdimage\assets\make_test_rootfs.sh <base rootfs.sq>
+   <parts dir>` makes a test rootfs that shows the new images under `/mnt/app` and `/mnt/data` in a testboot
+   (`sdimage\assets\INTEGRATION.md`); tests: `sdimage\assets\tests\run.sh`.
 
 ## Tools (`tools\`)
 
@@ -262,7 +269,7 @@
 - the whole 1.5 MiB `swann` slot (erased);
 - ~435 KiB at the end of the 2 MiB rootfs slot (v0.7 with SSH is 1.65 MB);
 - ~480 KiB in `app`;
-- ~1.6 MiB in `data`.
+- ~1.9 MiB in `data`.
 
 The rootfs deliberately stays a squashfs of at most 2 MiB at 0x340000. That is exactly what U-Boot's built-in
 default environment loads if the saved environment is ever corrupted, so cctv-sd still boots in that case. A larger
```
(If the optional sd_boot.py diff below is applied too, the README line can say `sd_boot.py stage --url ... --md5 ...
--name data.sq` instead of push / wget.)

Optional, `tools/sd_boot.py` (`assets/diffs/sd_boot.py.optional.diff`, against the current file; never run here,
checked offline by `tests/sdboot_diff_check.py`): `check_initrd()` reads the squashfs superblock in RAM
(`md.l ${bootarg_initrd_addr} 0xc`: magic `hsqs`, `bytes_used` at offset 40) and `testboot` refuses to boot anything
that is not a squashfs of 1,000,000 .. 2 MiB - on both paths, `--from-sd` and the RAM left by `push` (a pushed
data.sq is a squashfs too, so a magic check alone would not stop it); `stage` and `testboot --from-sd` take `--name`
(default `rootfs.sq`; `stage` accepts only `[A-Za-z0-9][A-Za-z0-9._-]*`), so app/data and the test rootfs can be
staged over Wi-Fi with the md5 check, under their own names.

Coupling with components in progress (verified against their current files):
- **enable_sensor** diff C (`enable_sensor/integration/C-build_parts.sh.diff`, drops the vendor binary from app.sq)
  still applies to build_parts.sh (run.sh checks it). With C, build_parts.sh's cross-check requires diff B in the
  overlay (S97media running enable_sensor from the rootfs: `/usr/libexec/cctv/enable_sensor` in B), otherwise it stops (`MISSING S97media: /mnt/app/enable_sensor`,
  build_checks O3). check_parts.py accepts B + C together. Flash order with C: section 7.
- **libs** (C++ runtime shim in app/lib): list the shim's path in `OURS_APP`; every other app file must stay
  byte-identical to stock. MANIFEST.app then marks it `test`, so the test rootfs carries it and the view shows it.
- **onvif/ptz** S98tuning diff: applies to the overlay's S98tuning independently of this component; make_test_rootfs.sh
  never copies S98tuning, so a test rootfs never combines it with an older onvifd.
- Test expectations: file counts come from MANIFEST.* (test_mount.sh, the boot lines make_test_rootfs.sh prints);
  the numbers quoted in this file (3 / 41 files, 43 mounts) are those of this change set.

STOCK_AUDIT.md (not changed here): Step 1 #6 and Step 2 #10 are done by this component, except `xm_otp.ko`
(section 2.5); its "voice prompts never played (inferred)" is now backed by the code analysis of section 2.3.

Later, once every camera runs a data partition with our logo: drop `/etc/cctv/logo_*.argb` from build.sh
(about 12 KiB of the rootfs); S98tuning's loop then does nothing and can go too.

**Before rebuilding with the default OUT:** `build_parts.sh` overwrites `sdimage/out/app.sq` and `data.sq`, today the
v0.6 images that are on the camera (sha256 `0b4eabef…` / `6badf2ec…`). Keep copies (e.g.
`sdimage/release/v0.6-parts/`) for the rollback, or build with `OUT=`.

## 6. On-camera RAM-test checklist (testboot with the test rootfs; serial console)

**For v0.8, run `sdimage/V08_RAMTEST.md` Boot B instead**, with `sdimage/out/rootfs-partstest.sq` (base: the v0.8
rootfs). This section was written for the assets component alone on the flashed v0.7 (`build/rootfs-partstest.sq`,
removed in the v0.8 review), and some of its lines no longer hold for v0.8, where enable_sensor's C and the libs
shim are in app.sq: the app view is `(2 files: 1 from the test rootfs, 1 from flash, all SHA-256 OK)`, `/mnt/app/lib`
holds only `libstdc++.so.6` (the shim) and `/mnt/app` has 3 mounts; v0.8's S97media loads no `xm_pm` / `xm_fb`, and
its S98tuning prints the watermark line. V08_RAMTEST.md B1/B2 have the v0.8 lines; this section stays the background.

For `build/rootfs-partstest.sq` (base: the flashed v0.7). With another base, take the boot lines make_test_rootfs.sh
printed (`== expected on the serial console at boot`).

Boot console (rcS prints each script):
```
[sd] PARTS RAM-TEST (RAM only, never flash this rootfs; base cf85eba26a22 cctv-sd v0.7; app.sq 5df1f7e88b35 data.sq 224f10be7de5) | cctv-sd v0.7: ...
[sd] /etc/init.d/S81mount_fs start
[sd] *** PARTS RAM-TEST ROOTFS: test views of new app/data images - RAM only, never flash this rootfs ***
[sd] app: RAM-TEST view of the new image mounted (2 files: 0 from the test rootfs, 2 from flash, all SHA-256 OK)
[sd] data: RAM-TEST view of the new image mounted (41 files: 4 from the test rootfs, 37 from flash, all SHA-256 OK)
[sd] media: ...                    v0.7's S97media still loads xm_pm/xm_fb, now without their files:
insmod: can't insert 'xm_pm.ko': No such file or directory      (BusyBox wording, inferred; before: "Unknown symbol")
[sd] media: xm_pm FAILED                (the same line as in every v0.7 boot; likewise xm_fb)
[sd] tuning applied (...)           v0.7's S98tuning binds the logo silently; a base with the new S98tuning prints
                                    "[sd] watermark: /mnt/data/logo_3k.argb is ours" before it
```
**STOP** (the RAM test is not valid, or the new images break the app) if:
- `RAM-TEST view FAILED` appears: the flash partition differs from what the manifest expects (the next lines name
  the file); the boot then runs the flash partitions as they are and tests nothing;
- `parts test rootfs without the serial console` appears, or no `RAM-TEST view ... mounted` line at all: no views
  (no `console=ttyAMA0` on the kernel command line, or another rootfs was booted - check the first `[sd] PARTS` line);
- `[sd] main app exited - restarting in 3 s` appears on the console (repeating every few seconds): the vendor app
  dies at start (section 2.6);
- `/var/log/main/current` has any `freetype2.c` or `draw_and_save` line, or `Generating font size 25` / `78` is not
  followed by `Font Size` and `Text Dimensions` lines.
A RAM test changes nothing on flash: reboot (or power-cycle) into the flashed system.

Console commands and expected output:
```
head -c 40 /etc/sd-image-version; echo     -> PARTS RAM-TEST (RAM only, never flash th
ls /mnt/app /mnt/app/lib                    -> lib  swann_2505ac / libstdc++.so.6
ls /mnt/data                                -> NOTICE.txt  PQBin_day_gc3003.bin  PQBin_day_mis4001.bin  PQBin_day_mis4001_60HZ.bin
                                               PQBin_night_gc3003.bin  PQBin_night_mis4001.bin  PQBin_night_mis4001_60HZ.bin
                                               Perfect DOS VGA 437.ttf  logo_3k.argb  models  modules  siren_sw.pcm
ls /mnt/data/modules | wc -l                -> 25   (no load, xm_dbi, xm_lsadc, xm_pm, xm_fb)
cd /mnt/data && sha256sum "Perfect DOS VGA 437.ttf" logo_3k.argb siren_sw.pcm
                                            -> 6e28fafe0d5d85a4...  82cf81dc0fc9435e...  806509cd22593f7e...
touch /mnt/data/x /mnt/app/x                -> touch: /mnt/data/x: Read-only file system (and /mnt/app/x)
grep -c ' /mnt/app' /proc/mounts            -> 3    (the view + 2 files)
grep -c ' /mnt/data' /proc/mounts           -> 43   (the view + 41 files + v0.7 S98tuning's logo bind; 42 with the
                                                     new S98tuning) - both measured in test_mount.sh A / A2
lsmod                                       -> the modules a testboot of the base rootfs alone loads (its S97media
                                               decides: v0.7 also loads xm_otp, a v0.8 S97media does not)
dmesg | grep -iE 'unknown symbol|error|fail' -> nothing new (fewer lines: no xm_pm/xm_fb symbol errors)
free                                        -> as before (the views use no RAM to speak of)
```
Vendor app log (`/var/log/main/current`; the last 40 lines also in `/api/debug` `app_log`):
```
grep -E 'Generating font size|Font Size|Text Dimensions|osd_str|Not supported char|freetype2|draw_and_save' /var/log/main/current
   -> "Generating font size 25..." and "...78...", each followed by "Font Size" and "Text Dimensions";
      "Text Dimensions : 1232 * 24" and "3872 * 74" are the values for FreeType 2.13 and identical for the stock
      font (if the camera's FreeType gives other numbers, compare with a boot of the current firmware: they must be
      the same as with the stock font); "osd_str: 2026-.. SAT ..:..:.., width: 336, height: 24" (960x720) and
      "width: 1024, height: 74" (2560x1920); the label line: width = 14 x chars (25 px) / 44 x chars (78 px),
      rounded up to 16; no "Not supported char", no freetype2 / draw_and_save line
grep -E 'rgn\[[0-9]\], width' /var/log/main/current      -> logo regions 304 x 100 (HD) and 144 x 48 (SD), as before
grep -E 'fail to read audio file|LED_SOUND Event' /var/log/main/current
   -> note them for the owner (section 2.3): each is a prompt the app would have played (now silent, harmless)
grep -ciE 'error|fail' /var/log/main/current             -> compare with a normal boot: no new kinds of errors
```
Video / audio / AI (from the PC; RTSP needs no password):
- `python tools\grab_frame.py` and `python tools\grab_frame.py --path live/HD`: the clock and the label are legible,
  same size and place as before, letters in the VGA style (M, T, W, 0 a little wider); **our watermark at the bottom
  right of both streams** (proves `logo_960x720.argb` is not needed).
- `python tools\rtsp_probe.py` (both URLs): H.264 ~20 fps and the PCMU audio track as before.
- Walk in front of the camera: `EVENT - HumanDetection` in the app log, the ONVIF PullPoint event and `/api/events`.
- `python tools\ptz_move.py` / ONVIF PTZ: pan/tilt as before (motor.ko, gpio_driver.ko from the view; with the v0.7
  base the vendor app calibrates at its start as in every v0.7 boot).
- Listen during the boot: a voice prompt the camera used to play is now missing (see the log lines above).
- Optional: day/night switch (cover the lens) still swaps the IR-cut (night PQBin files unchanged).
- `/api/debug`: `watchdog` shows the maintenance state as in any testboot; `app_log` has no new errors.

## 7. Flash order and rollback

The order statements here cover this component's change set (app.sq = v0.6 minus `program_name`, data.sq as in
section 1). After the RAM test of section 6 passed:
1. **data.sq now**: stage it (7.1), check its md5 on the camera, `sd_boot.py flashpart --part data --name data.sq`.
   Under the flashed v0.7 rootfs this is exactly the RAM-tested configuration (and scenario E): v0.7's unconditional
   logo bind binds an identical file; its S97media's xm_pm/xm_fb lines fail as before. (v0.6 has the same logo loop
   according to its feature list; its scripts were not available here to test, inferred.)
2. **app.sq: defer.** Its only change removes a 12-byte file nothing reads, while `flashpart` erases and rewrites the
   whole 3968 KiB partition (a power loss in that window leaves no video until it is re-flashed over serial). Flash
   app.sq once, later, together with a functional app change (enable_sensor diff C after diff B is flashed and proven;
   the libs C++ shim), after a RAM test of that app.sq with make_test_rootfs.sh.
3. The new production rootfs (with the new `S81mount_fs`/`S98tuning`) whenever it is ready; it works with the new
   data (scenario D) and with the old one (scenario C: binds our logo over the vendor's).
4. Normal boot (no serial output): `/api/debug` `app_log` and a frame grab of both streams.

Beyond this change set: once build_parts.sh carries enable_sensor diff C, app.sq has no `/mnt/app/enable_sensor` and
must not be flashed under a rootfs whose S97media runs it (v0.7): flash the rootfs with diff B first, then app.sq.
make_test_rootfs.sh refuses to build a test rootfs for that combination (test T3) and accepts it for a base with
diff B (T4).

### 7.1 Putting app.sq / data.sq on SD partition 1

- **Never as `rootfs.sq`.** The current `sd_boot.py stage` always writes `rootfs.sq`, and `testboot --from-sd` loads
  `rootfs.sq` without a size check: a 3.3-3.6 MB squashfs in the 2 MiB initrd window fails to mount, the kernel
  panics (panic=0 until rcS sets 10) and a testboot has no watchdog: the camera hangs until it is power-cycled (the
  flash stays intact).
- Ways to stage them, each under its own name: (a) with the optional sd_boot.py diff: `sd_boot.py stage --url
  http://<pc>:8765/data.sq --md5 1bf9053edf122f18a64c51f3916130d4 --name data.sq` (wget + md5 on the camera);
  (b) from U-Boot: `sd_boot.py push --file sdimage\assets\build\data.sq --name data.sq` (XMODEM-1K at 115200 baud,
  about 5 minutes for 3.3 MB - estimate; fatwrite + read-back compare). After a `push` the image also stays in RAM at
  the initrd address: do not run a plain `testboot` next (it would boot that RAM), only `testboot --from-sd`, which
  reloads `rootfs.sq` (with the optional diff, testboot refuses it anyway); (c) a card reader on the PC (FAT
  partition 1).
- **Right before `flashpart`**, on a maintenance/test boot: `md5sum /run/sdboot/data.sq` (and `app.sq`) must equal
  `build/MD5SUMS` (`flashpart` compares the flash read-back with RAM, not with a known md5).

Rollback: `flashpart` the previous image.
- data: the v0.6 `data.sq` (sha256 `6badf2ec…`) or the stock `data-stock.bin` on the SD card / `dump/sd/data.bin`
  (stock data works with any cctv-sd rootfs: it is a superset).
- app: **only the v0.6 `app.sq`** (sha256 `0b4eabef…`). The stock `app-stock.bin` has no `lib/libstdc++` (cctv-sd moved
  it there from the stock rootfs), so with a cctv-sd rootfs the video app would not start.
- rootfs: the previous rootfs.sq via `flash`.

## 8. Risks

| Risk | Likelihood / effect | Mitigation |
|---|---|---|
| The camera's FreeType renders the new font with other metrics than 2.13.2 | low; OSD box sizes change slightly | RAM test: compare `Text Dimensions` / `osd_str` sizes; fall back to the stock font by not flashing data |
| The font cannot be loaded by the app's FreeType | very low; the app dies at every start (section 2.6): no video until data is rolled back | pinned SHA-256 (build + boot check); STOP criteria in the RAM test |
| A prompt the owner relied on (e.g. "Connection succeeded") is silent | unknown which events fire; harmless | RAM test log; owner decision (2.3); prompts can be re-added as own recordings |
| `logo_960x720.argb` used after all | very low (never read in the code) | RAM test: watermark on the 960x720 stream; otherwise put our 960x720 file back (one line) |
| Siren triggered somehow | very low; it now sounds like ours, not louder | same format and level |
| A test rootfs mixing script and program versions (e.g. onvif/ptz's S98tuning with v0.7's onvifd) | prevented: only S81mount_fs is taken, over v0.7's only; every other file is the base's (T1, T2) | build it from the rootfs it is meant to test (section 3.2) |
| The base's scripts need a file the new images lack (enable_sensor diff C under v0.7) | refused when the test rootfs is built (T3); the same images flashed under that rootfs would boot without the sensor | flash order (section 7) |
| Test rootfs flashed by mistake | low; harmless: on a normal boot (`console=null`) S81mount_fs builds no views, the camera runs like the base rootfs (plus 0.34 MB of unused files). Not visible from the LAN: the banner only reaches the serial console, `/api/debug` `firmware` is onvifd's compile-time string | stage the test rootfs as `partstest.sq` (optional diff) so `flash` cannot take it; otherwise re-stage the production rootfs before `flash` and check the size `flash` prints (not 1,724,416) |
| app.sq / data.sq staged as `rootfs.sq` and test-booted | the kernel panics, the camera hangs until power-cycled (no flash damage) | section 7.1; optional sd_boot.py `check_initrd` |
| S81mount_fs change breaks the normal mount | none found: the normal path is the old two mounts plus one `[ -d ]` test (and the cmdline test only when that directory exists), same messages | test_mount.sh C/D/E/F |
| Data or app image corrupted while flashing | sd_boot.py flashpart compares the read-back | md5 before flashpart; rollback images above |
| v0.6 rollback images overwritten by a default build | moderate | keep copies, or build with OUT= |

## 9. Sizes and SHA-256

v0.8: the `build/` files below (this component alone, 2026-11-28; app.sq still with the vendor `enable_sensor` and the
stock libstdc++) were removed in the v0.8 review (2026-11-29), so they cannot be staged by mistake. The v0.8 images
are in `sdimage/out` (`sdimage/V08_RAMTEST.md` section 0: `app.sq` 2,973,696 B, `data.sq` the same bytes as below,
`rootfs-partstest.sq` on the v0.8 rootfs). `make_build.sh [<base>]` makes `build/` again.

| Artifact | Bytes | Partition / limit | Free | sha256 | md5 |
|---|---|---|---|---|---|
| `build/app.sq` | 3,571,712 (v0.6: 3,571,712) | 4,063,232 | 491,520 (480 KiB) | `5df1f7e88b359ce6210f393317c37c4824bbc41044ef698a957a2a58d5661097` | `8660465bcd7e62142748e3268db94c45` |
| `build/data.sq` | 3,284,992 (v0.6: 3,571,712, -286,720) | 5,242,880 | 1,957,888 (1,912 KiB) | `224f10be7de5e12959dc5b490742bc9289fc1ac877ec3555bc2f29450e8ff820` | `1bf9053edf122f18a64c51f3916130d4` |
| `build/rootfs-partstest.sq` (base: flashed v0.7, sha256 `cf85eba2…`) | 1,724,416 (base 1,650,688, +73,728) | 2,097,152 | 372,736 (364 KiB) | `1f71936e8c2b6305f7c35185883063e8a7554d975ee2963edd9f4407c472744d` | `08b646a7e1be33d7a82be907413dccf3` |
| `build/MANIFEST.app` / `.data` | 431 / 4,426 | | | `7e620b65…` / `3045e615…` | |

app.sq, data.sq and the manifests are byte-identical to the previous round's (the image content did not change);
`rootfs-partstest.sq` changed (the new S81mount_fs; v0.7's own S98tuning instead of the overlay's) and is
reproducible (fixed timestamps: two builds gave the same sha256).
Unpacked: app 3 files, 10,100,140 B (-12); data 41 files, 5,581,141 B (v0.6: 61 files, 6,508,832 B).
Production rootfs with the two new scripts: +4,096 B (v0.7 1,650,688 → 1,654,784, measured with build.sh's mksquashfs
options).
Packed alone (xz, 64 KiB blocks): prompts 212 KiB removed; siren 80 → 60 KiB; font 20 → 12 KiB; logo_3k 8 → 12 KiB
(ours has more detail); logo_960x720 4 KiB, `_other` ISP files 12 KiB (two are duplicates), 4 modules 24 KiB,
`modules/load` and `res/` under 4 KiB each removed; NOTICE.txt under 4 KiB added.
Our files in data.sq: font `6e28fafe…`, logo `82cf81dc…`, siren `806509cd…`, NOTICE.txt
`e419bac0de3d24de1f4f2647fa59da0586bfa780362b0c8da07702dbd2288748`.
`build/app.sq`, `data.sq` and `rootfs-partstest.sq` contain the vendor's files, like `sdimage/out/*.sq`: keep them
private like `dump/`.

## 10. Licences

| What | SPDX | Obligation, how it is met |
|---|---|---|
| `/mnt/data/Perfect DOS VGA 437.ttf` = Px437 IBM VGA 9x16 v2.2, (c) 2016-2020 VileR | CC-BY-SA-4.0 | Attribution + licence reference: `/mnt/data/NOTICE.txt`, the font's own name table (author, licence, URLs), `assets/font/LICENSE.TXT` + `README.TXT`. Unmodified, so no adaptation (ShareAlike) |
| `/mnt/data/siren_sw.pcm` (generated by `make_siren.py`) | LicenseRef-cctv-sd-own-work | Own work, no third-party material; licence as the owner chooses (CC0-1.0 would suit) |
| `/mnt/data/logo_3k.argb` | LicenseRef-cctv-sd-own-work | The project's own watermark (`sdimage/logo`) |
| `NOTICE.txt`, `build_parts.sh`, `S81mount_fs`, `S98tuning`, `assets/*.sh`, `assets/*.py`, tests, `diffs/*` | LicenseRef-cctv-sd-own-work | Project code |
| Kept vendor files (app, modules, ISP files, models) | LicenseRef-proprietary | Unchanged from earlier images; fewer of them |
| Build/test tools (squashfs-tools, Python, FreeType via ctypes, QEMU, GNU patch, BusyBox in the image) | GPL-2.0-or-later, PSF-2.0, FTL OR GPL-2.0-or-later, GPL-2.0, GPL-3.0-or-later, GPL-2.0 | Not linked into the images by this component (BusyBox is the rootfs's own) |

No library is linked statically, so there are no LGPL source obligations here.

## 11. Not verified / limits

- Nothing ran on the camera. The vendor app's use of the views, the camera's FreeType output and the audible effect of
  the removed prompts are for the RAM test.
- Which LED_SOUND events the app raises in cctv-sd was not traced (only what happens per event and on a missing file).
- The siren and prompt rate (8 kHz) is inferred from the files and the code path, not measured on the speaker.
- `logo_960x720.argb` being unused is from the code (no path string; only `logo_3k.argb` is read) and still needs the
  RAM-test look at the 960x720 stream.
- The app crash on an unloadable font (2.6) is read from the code, not provoked.
- Flash boots having `console=null` (so a flashed test rootfs builds no views) comes from the stock U-Boot environment
  (STOCK_AUDIT.md) and the fact that onvifd arms the watchdog on flash boots by the same test; the gate itself is tested
  with emulated command lines (scenario F, mutant M7).
- The optional sd_boot.py diff was syntax- and logic-checked against simulated U-Boot `md.l` output only.
- `build/rootfs-partstest.sq` is based on the flashed v0.7; to test the new images with the next production rootfs,
  build one from it (section 3.3).
- The analysis helpers behind section 2 are in `analysis/` (Windows Python with capstone / numpy): `xmap.py`
  (string cross-references of the app) and `pcm_probe.py` (format and pitch of the stock sounds). They are not part
  of the build or the tests; every fact taken from them is given with its address, so it can be re-checked with
  `arm-linux-gnueabihf-objdump`.

## v0.8 integration (2026-11-29)

Integrated into cctv-sd v0.8 with enable_sensor C (the vendor tool leaves app.sq) and the libs shim
(`OURS_APP=(lib/libstdc++.so.6)`): app.sq 2,973,696 B (2 files, 1 ours), data.sq 3,284,992 B (byte-identical to
`build/data.sq`), the parts RAM-test rootfs built on the **v0.8** rootfs: `out/rootfs-partstest.sq` 1,425,408 B
(app view 2 files: 1 from the test rootfs, 1 from flash; data view 41 files: 4 and 37). The optional
`diffs/sd_boot.py.optional.diff` is applied to `tools/sd_boot.py`, the README diff too (the README was then
rewritten for v0.8 around it). Test adaptations for the integrated tree: `diffs/build_parts.sh.diff`,
`diffs/S98tuning.diff` and `diffs/README.md.diff` regenerated (v0.7 -> v0.8; the first two now include
enable_sensor C, the libs shim and onvif/ptz's `/tmp/booted` switch; the README diff holds this component's three
places as they stand in the v0.8 README); `tests/run.sh` accepts the README diff and enable_sensor's C as already
applied; `tests/sdboot_diff_check.py` checks `tools/sd_boot.py` itself when the diff is in; `tests/build_checks.sh`
P1/P2 work with a non-empty OURS_APP list and an app.sq without enable_sensor; `tests/test_rootfs_check.sh` T2
requires "no /tmp/booted" only of a base whose own S98tuning has none (a v0.8 base has onvif/ptz's switch and the
onvifd that calibrates). `tests/run.sh out out/rootfs.sq`: 10 passed, 0 failed. RAM test: `sdimage/V08_RAMTEST.md`
Boot B. Two lines of the console list above were updated for v0.8's app.sq: `ls /mnt/app/lib` shows only the shim
`libstdc++.so.6`, and `/mnt/app` has 3 mounts (the view + 2 files; `tests/test_mount.sh` counts the same).
enable_sensor's `C-docs.diff` would have changed the mount count to 3 as well, but its anchor (single spaces) does
not match the aligned line, so its `make_diffs.py` reports that edit as not needed and the file as "PARTLY" applied.

After the v0.8 review (2026-11-29, documentation only): sections 6 and 9 start with a v0.8 note (section 6 is the
background for `sdimage/V08_RAMTEST.md` Boot B, whose lines differ: the app view is `2 files: 1 from the test rootfs,
1 from flash`); B's real tool path `/usr/libexec/cctv/enable_sensor` is named in section 5 and the test table. The
stale `build/` folder (base v0.7; its app.sq still had the vendor `enable_sensor` and the stock libstdc++) was
removed: v0.8's images are in `sdimage/out`. Flash order in v0.8: rootfs, then data and app in one U-Boot session
(no boot in between: V08_RAMTEST.md F2), so the camera does not boot v0.8 data next to the v0.6 app (only a power
cut between the two writes could). `diffs/README.md.diff` was made again from the v0.8 README (its rootfs row and
this component's flash-order lines changed in the review).
