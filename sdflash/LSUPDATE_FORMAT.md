# Stock U-Boot `lsupdate`: the SD-card package format, and how the cctv-sd tools use it

This covers the ODM "LS protocol" SD flasher of the Swann SWIFI-SE3KPT stock U-Boot 2020.01 "ratelvxx".
- **Binary:** `dump/boot.bin` = `dump/sd/boot.bin`, sha256 `19fb74d005b6bb08b4dd2173f9619221dcec85bc1a7b05ac117a6e460ced221a`, version string "U-Boot 2020.01 (Apr 22 2026 - 14:44:11 +0800)ratelvxx" (file 0x25851). The stock kernel says "#1 PREEMPT Wed Apr 22 14:44:24 CST 2026": both came from one firmware build.
- **Scope:** this build only. A camera with another U-Boot build may behave differently: its own compiled-in header parser, name table and migration logic decide where the images go, and the only gate is the board ID. The canary card (section 16) checks another camera's lsupdate before the real package is used.
- **Sources:** two independent analyses (static disassembly, and emulation of the stock code). The builder role reconciled them and checked them again against the binary and in its own emulator runs (`emulate/`). A verifier role reviewed the result; the fixer role re-checked its findings against the binary and the emulator (section 13.1).

Evidence tags:
- **[code]** read from the disassembly at the address given;
- **[emu]** the stock machine code was run in Unicorn (`emulate/`; only U-Boot services are stubbed);
- **[hw]** observed on the camera;
- **[up]** upstream U-Boot 2020.01 behaviour, not re-checked in this binary;
- **[inf]** inferred.

Addresses are run-time addresses of U-Boot proper. A file offset in `boot.bin` is the address minus `0x387F8800`.

## 1. Safety summary (what the tools rely on)

| Property | Evidence |
|---|---|
| A package names its targets. The only way to write the **boot partition** is an entry named exactly `u-boot-ratelvxx.bin` (0x000000, 0x30000). Leaving that entry out skips U-Boot | table 0x3881E7D4, `find_part` 0x38807B94 [code]; T02 vs T03a [emu] |
| No entry exists for the **environment** (0x30000) or **config** (0xFA0000) partitions. The `data` row ends exactly at 0xFA0000 | table [code] |
| lsupdate does **not** check image sizes. An image larger than its row's erase size is written past the erased range: data 0x500100 B wrote 256 B into config. The tools refuse oversize images | 0x38808164..0x3880818E [code]; T02 `spill_cfg` [emu] |
| **The one write no package controls:** if the camera's environment has `migrate_done` ≠ 1 (or none), any type-1 package that reaches the write loop makes U-Boot save its environment once, before any image. It saves the same variables, plus `migrate_done=1`, `fileaddr`, `filesize` and the stock `bootarg_mtdparts` | 0x38808204..0x38808238 [code]; T07 [emu] |
| **No MD5 covers the 128-byte header.** The only header corruption that can reach a protected range is the type field turning from 1 into 2 with a primary length P in 0x680001..0x6E0000: U-Boot then writes P bytes raw from 0x920000 into config. Both tools refuse such a P. Every other header corruption is rejected, harmless, or fails the card check | `upgrade_agent` 0x38807D10, sf past-end checks 0x388031B2 / 0x38803268 [code]; T01, T02, T13 [emu] |
| The probe (canary) package is rejected after the header checks and before the migration check and any `sf` command: it reads, erases and writes no flash on any camera with this U-Boot | 0x388081D4..0x38808136 [code]; T12 [emu] |
| U-Boot's built-in default environment has `migrate_done=1`. No stock script or app writes it | default env at file 0x2054D [code]; emulate role's grep of the stock filesystems |
| Images already identical in flash are not erased. The stock kernel is therefore skipped on stock cameras, and re-inserting the card writes nothing | `flash_matches` 0x38807C94 [code]; T05, T06 [emu] |
| U-Boot and its environment stay intact, so an interrupted update resumes at the next power-on while the card is still inserted | T08 [emu] |

## 2. Where it is and when it runs

**Address mapping.** The pre-loader at file 0x7200 (linked at 0x38707200) copies file 0x7800..0x2F5A4 to **0x38800000** (copy 0x387072C4..0x387072D4) and jumps there (`mov r3,#0x38800000; bx r3` at 0x38707684..0x3870768C) [code]. The mapping "file X = 0x38700000 + X" holds only for that pre-loader; U-Boot proper is Thumb-2.

**When it runs.**
- `main_loop` (0x38803E7C) calls `cli_init`, then `run_command("lsupdate", 0)` at **0x38803E8C**, then `bootdelay_process` (0x3880533C) and autoboot [code].
- No reset cause, key, env variable or flag gates it. It runs at every U-Boot start, before the 1 s boot countdown [code].
- Its return value is ignored. With no package the result is "OTA file 'UPDATE.bin' not found!", then the usage line, then a normal boot [emu].

**Command.** Entry at 0x388219A4: name `lsupdate`, maxargs 2, `do_lsupdate` = 0x3880844C, usage "OTA from SDcard by LS protocol." [code]. It can also be typed at the `livingstyle#` prompt. There its console output is visible; at power-on, `silent=1` (default env file 0x206E0) hides it.

**LED.**
- `led_tick` (0x38807BF8) toggles GPIO 19 (red LED) and GPIO 20 (IR LEDs) together, at most once per 1000 ms [code].
- It is called between steps (0x38808146, 0x38808160, 0x38808192, 0x38808258), from the MD5 loop (0x38808F3A), and from the vendor `sf` write and erase progress loops (0x38803530, 0x388035E8) at every percent step [code]. So the red light blinks about once a second for the whole update [inf, not yet seen on hardware].
- `bootdelay_process` then switches GPIO 19 on (0x38805342) [code].

## 3. The SD card

- **Device and partition.** All file access is on `mmc 0:1` (`file_exists("mmc","0:1",name)` at 0x3880842C → 0x3880E478; the commands use "mmc 0:1") [code]. The card needs a **DOS/MBR partition table**, and partition 1 must be **FAT12/16/32**: there are no GPT, EFI or exFAT strings, only DOS and "** No partition table" (file 0x20106) [code]. A card formatted without a partition table ("superfloppy") does not work [up].
- **When to insert it.** lsupdate issues no `mmc rescan`. The card is set up by board init, so it must be **inserted before power-on** [code].
- **File names.** All are in the root of partition 1. The tools write exact-case names, so lsupdate's upstream case-insensitive FAT lookup is not relied on [up].
- **Card layout (required).** p1 = 128 MiB FAT32, p2 = the rest FAT32, MBR. The stock Linux card handler (`/bin/sdcard_handler.sh` `do_add`) runs `fdisk` (o, n p 1 +128M, n p 2) and `mkfs.vfat -F 32` on both partitions unless the card has p1 **and** p2 and both show "FAT32" in their first 128 bytes. That happens whenever the stock firmware boots with the card inserted: after a rejected package, after the canary, or with a card U-Boot did not process. A single-partition card then comes back empty, and `ota_log.txt` is gone. cctv-sd mounts p1 read-only (`S30sdcard`) and never formats a card.
- **What the stock app does with the card** [code, app `swann_2505ac`, text VA = file offset + 0x10000]:
  - a thread at 0x50EA4 checks `/mnt/sdcard/boot/ota_uboot_ok`, then `ota_uboot_fail`, reports the result and **unlinks** the marker (0x50F2C / 0x50F88);
  - a callback at 0x4300C unlinks `/mnt/sdcard/boot/UPDATE.bin` if it exists (its trigger was not traced);
  - it reads `/mnt/sdcard/boot/dev.ini` (developer switches; `S20silent_rules` reads `enableConsole` from it). Our dev.ini holds only `updateEnable=0`.
  - So after a stock boot the markers are not a reliable result. `ota_log.txt` (written by U-Boot before the reset) is: section 10.
- **FAT short names** [code, `set_name` 0x3880EC80..0x3880ED28, upstream 2020.01]: `fatwrite` upper-cases the name, cuts it at the **first** dot (`strchr`), and when the base is longer than 8 characters uses its first 6 plus `~1`, without checking for collisions. `ota_uboot_ok` and `ota_uboot_fail` both become `OTA_UB~1`. A name with two dots such as `dev.ini.bak` becomes `DEV.INI`, the short name of `dev.ini`, and U-Boot's lookup matches the long or the short name, whichever comes first in the directory [up]. Never create such names from U-Boot on these cards (the test plan uses `devini.bak`).

| File | What lsupdate does with it | Where |
|---|---|---|
| `dev.ini` | `file_exists`, then zeroes 4 KiB at 0x39000000, sets `filesize=0`, runs `fatload mmc 0:1 0x39000000 dev.ini` | 0x3880845C..0x3880848C |
| `UPDATE.bin` | `file_exists`; "Start to upgrade FW, OTA file '%s'..."; `filesize=0`; `fatload mmc 0:1 0x39001000 UPDATE.bin` | 0x38808546..0x3880859C |
| `UPDATE.bin` | `fatrm mmc 0:1 UPDATE.bin` after every processed attempt, even a rejected one | 0x388085E2 |
| `/ota_uboot_ok` or `/ota_uboot_fail` | `fatwrite mmc 0:1 0x39000000 /ota_uboot_… 10`: 0x10 = 16 bytes of the dev.ini buffer (`updateEnable=0\0\0` with our dev.ini) | 0x388085EC / 0x3880863A |
| `OTALOG` (file or directory) | if present: `fatwrite mmc 0:1 0x3b001014 /ota_log.txt <len>` | 0x388085F2..0x38808612 |

The stock app checks `/mnt/sdcard/boot/ota_uboot_ok` at start-up (app VA 0x50EBC). In cctv-sd that path is a RAM directory (`S98tuning` bind mount), so the marker is ignored.

## 4. dev.ini (do_lsupdate 0x38808464..0x38808544)

- **It only chooses the package file name.** It never enables an update or selects partitions.
- **Parser.**
  - `strtok(buf, "\n")`, delimiter at 0x3881B910 = `"\n"` only, so CR stays in values.
  - For each token, the first `strstr` match wins:
    - `updateEnable`: `enable = (tok[13] != '0')`. The offset is fixed from the **token start**: `strlen("updateEnable") + 1` is added to the token pointer, not to the match (0x388084D4..0x388084E2). So `# updateEnable=0` enables, `updateEnable = 0` enables, and `updateEnable=0` disables.
    - `updateFwVer`: `strcpy(sp+0 [16 bytes], tok+12)`.
    - `updateFwBin`: `strcpy(sp+0x10 [84 bytes], tok+12)`.
  - `strcpy` is unbounded: a long value overflows the stack. It is a code-execution hole and a reason to keep values short.
- **Name choice** (0x388084AE): `name = (enable && ver[0] && bin[0]) ? bin : "UPDATE.bin"`. `updateFwVer` is never compared with anything.
- **Empty dev.ini** (filesize 0): "Fail to load 'dev.ini'!", then `UPDATE.bin` [emu].
- **Missing dev.ini is undefined.** The branch at 0x38808462 skips the initialisation of `enable` (r5 = the caller's argv, non-zero) and of `ver[0]` and `bin[0]` (stack). The name then depends on stale stack bytes: the emulator gives either `UPDATE.bin` or a garbage name, depending on the stack fill. **The tools always ship a dev.ini.**
- **A name other than exactly `UPDATE.bin`** (strcmp at 0x388085D6, case-sensitive) means the package is flashed, but U-Boot never deletes it, writes no marker and does not reset. It re-runs at every boot.
- **What the tools ship:** `updateEnable=0` plus LF, 15 bytes.
- **Cross-check:** T11 compares `check_sd_update.py`'s model with the native parser on 12 variants (CRLF, comment, spaces, no value, missing keys, no final newline) [emu].

## 5. UPDATE.bin header (ota_settle 0x38807DA0; little-endian, read byte by byte)

| Offset | Size | Field | Use |
|---|---|---|---|
| 0x00 | 4 | primary length P | primary image = file[0x80 : 0x80+P]. Never checked against the file size; bytes past the file come from stale RAM |
| 0x04 | 16 | MD5 of the primary image | `md5_check` 0x38807BB8, called at 0x38807F94; mismatch prints "MD5 of image does not match!" and returns 4 |
| 0x14 | 16 | board ID | `memcmp("SWANN_2505AC_V2", hdr+0x14, 15)` at 0x38807F44 (literal 0x3881DD52, compiled in, the same on every camera with this U-Boot). Write `SWANN_2505AC_V2\0` |
| 0x24 | 4 | secondary length S | 0 = none |
| 0x28 | 16 | MD5 of the secondary image | |
| 0x38 | 4 | type | 1 = file table ("Upgrading FW!"), 2 = agent image only. Anything else prints "Invalid image type!" and returns 4 (0x38807F30) |
| 0x3C | 68 | – | never read; zero |
| 0x80 | P | primary image | |
| 0x80+P | S | secondary ("Agent") image | type 1 only; written raw to swann |

- **No signature.** Nothing covers bytes 0x00..0x7F.
- **Check order:** print the fields, then type, then board, then primary MD5, then mode (0 from lsupdate), then dispatch (0x38807FBE).
- **Type 2:** `upgrade_agent(hdr+0x80, P)` (0x38807D10). It compares once, erases 0x920000+0x180000, writes P bytes and does not verify. There is no data.squashfs or migration step. The tools never emit type 2.
- **A damaged header** (a bad copy; nothing checks bytes 0x00..0x7F) [code; emu T13]:

| Field corrupted | What the real code does | Card check |
|---|---|---|
| P, primary MD5, board ID, type ∉ {1, 2} | rejected before any flash access | FAIL (reject / stale RAM) |
| S ≠ 0, small | after the write loop, the secondary MD5 runs over stale RAM, mismatches, the agent is skipped, still "OTA DONE!" | FAIL (secondary) |
| S huge (byte 0x27 = 0x80) | flashes every image, then the secondary MD5 (0x388083AC) reads past RAM: crash before `fatrm`, so UPDATE.bin stays: reset loop or hang until the card is removed | FAIL (secondary) |
| type 1 → 2 | `upgrade_agent` erases swann and writes P bytes from 0x920000. The vendor `sf` refuses offset + length past 16 MiB (64-bit compare 0x388031B2 for read/write, 0x38803268 for erase), so: P ≤ 0x180000 stays in swann; P ≤ 0x680000 also AND-programs data; **0x680000 < P ≤ 0x6E0000 reaches config**; a longer P is refused (only swann is erased) | FAIL (type); both tools refuse any P in 0x680001..0x6E0000 even for an intact type-1 package |
| bytes 0x3C..0x7F | never read | WARN; FAIL only through the MANIFEST.txt comparison |

  `make_sd_update.py` writes size, MD5 and SHA-256 of the whole UPDATE.bin into MANIFEST.txt, and `check_sd_update.py` compares the copy on the card with it, so any changed byte, header included, fails the card check.

## 6. Type-1 file table (parse loop 0x38808008..0x38808116)

```
u8 count                                   0 -> "Fail to unpack ota file!" -> returns 0 (= OTA DONE, ok marker, nothing written)
count x {
  u8  ftype                                4 or 5 = written; anything else = listed, never written
  u32 name_len;  u8 name[name_len]         used in place as a C string: include the NUL
  u32 path_len;  u8 path[path_len]         printed only ("%s/%s" = path/name); include the NUL
  u8  md5[16]                              MD5 of data, checked while parsing, for every entry, before any flash access
  u32 size;      u8 data[size]
}
```

- **Cursor.** 32-bit, starting at 0x80+1; each entry is a 0x28-byte calloc node [code]. Bytes after the last entry are ignored.
- **Entry MD5 mismatch:** "MD5 sum is not the same for the file "path/name"!", then "Fail to unpack ota file!", then **returns 0**. That gives the ok marker with nothing written.
- **The mandatory entry:**
  - After "Upgrading FW!", the list must contain an entry whose name is exactly `data.squashfs` (0x388081F2..0x38808202). Without one: "Need new OTA file for new partition!" and **return 4**, with nothing written.
  - Its type and size do not matter: an empty type-0 `data.squashfs` placeholder satisfies the check and is never written [emu T04].

## 7. Name → flash table (0x3881E7D4, hard-coded; `find_part` 0x38807B94, exact strcmp)

| Entry name | Flash offset | Erase size | Partition |
|---|---|---|---|
| `u-boot-ratelvxx.bin` | 0x000000 | 0x030000 | boot: **never emitted by the tools** |
| `zImage-dtb` | 0x040000 | 0x300000 | kernel |
| `rootfs.squashfs` | 0x340000 | 0x200000 | rootfs |
| `app.squashfs` | 0x540000 | 0x3E0000 | app |
| `swann.squashfs` | 0x920000 | 0x180000 | swann |
| `data.squashfs` | 0xAA0000 | 0x500000 | data |

- Nothing writes this table at run time: the only other references are relocation entries at 0x38825F5C..0x38825F84 [code].
- It does not come from the env `mtdparts`.
- An unknown name prints "File '%s' not found in the flash memory!" and is skipped.

## 8. What ota_settle does after a good header (type 1)

1. "Upgrading FW!", then the `data.squashfs` check (section 6).
2. The environment migration (section 9).
3. "Using new partition!".
4. **The write loop, for each entry in package order** (0x38808254..0x38808360):
   - print its fields;
   - `find_part`: unknown name → skip;
   - type not 4 or 5 → skip silently (0x38808138);
   - otherwise up to **5 tries** (0x38808142):
     - `flash_matches(md5, off, size)` (0x38807C94): `sf probe 0`, `sf read 0x3a001000 <off> 0x<size>`, MD5, compare. If identical, stop. Otherwise print "[INFO] MD5 sum is not the same for the file "<name>"!".
     - `sf probe 0`, `sf erase <off> 0x<table erase size>` (**the whole partition**), `sf write <data> <off> 0x<size>`.
     - After the 5th write there is no verify and no error.
5. **The secondary image**, if S ≠ 0. A bad MD5 prints a message, the function still returns 0, and the agent is skipped. Otherwise `upgrade_agent`.
6. **Return 0.**

**Properties of this loop:**
- **Command results are ignored.** Every command goes through `run_cmdf` (0x38807C38): `vsnprintf` into a 0xC0-byte buffer at 0x38822C30, then `run_command`. It returns the string length, never the command status.
- **A verified image leaves exactly** image + 0xFF up to the end of its partition. A full-size image (kernel, blank swann) is therefore verified over the whole partition. A squashfs is verified only over its own length, which is enough.

## 9. The environment migration: the only env write (0x38808204..0x38808238)

```
if (env_get_ulong("migrate_done", 10, 0) != 1) {        /* missing counts as 0 */
    "Migrating to new partition!"
    env_set_ulong("migrate_done", 1);
    env_set("bootarg_mtdparts", "sfc:192K(boot),64K(bootargs),3M(kernel),2M(rootfs),3968K(app),1536K(swann),5M(data),384K(config)");
    env_save();                                          /* 0x3880D690: erase + write 0x30000, 64 KiB */
}
```

- **When it runs:** for every type-1 package that contains `data.squashfs`, before any image is written. A package cannot prevent it; only a camera whose environment holds `migrate_done=1` skips it.
- **It moves no data.**
- **What it saves (T07 [emu]):** the whole RAM environment. That is every variable (Wi-Fi MAC and P2P ID included), plus `migrate_done=1`, `fileaddr=39001000` and `filesize` (both set by the `fatload` of UPDATE.bin: `do_load` calls `env_set_hex("fileaddr")` at 0x3880E3EE and `env_set_hex("filesize")` at 0x3880E3F6 [code]).
  - `bootarg_mtdparts` is reset to the stock string. On a stock camera that is its current value.
  - **On our own camera it would drop cctv-sd's `ro` flags.** Check `printenv migrate_done` there first.
- **Power-loss risk:** a cut inside the about 1 s erase-to-write window leaves a bad CRC. U-Boot then uses its default environment: no `wlan_mac`, `first_boot=1`. The camera still boots this layout, and the update completes at the next power-on (emulate role E41).

## 10. After processing (do_lsupdate 0x388085B2..0x38808656)

- **Messages:** `ota_settle` returning 0 prints "OTA DONE!". Any other value prints "Fail to settle files!".
- **If the name is `UPDATE.bin`:** `fatrm UPDATE.bin`, the ok/fail marker, `/ota_log.txt` (if `OTALOG` exists), then **`reset`**.
- **Second power-on with the card still inserted:** dev.ini is loaded, then "OTA file 'UPDATE.bin' not found!" and a normal boot. Flash is not accessed at all, not even read [emu T03a, 3 more power-ons].
- **The log** (`/ota_log.txt`) holds lsupdate's own messages, with ANSI colour codes: every message is printed twice, by `printf` and by `otalog_printf` (0x38809098). The `sf` and `fatload` output, and the U-Boot banner, are console-only. Its buffer is "GOLR" at 0x3B001000, 3 MiB; `do_lsupdate` resets it first (`otalog_init(0x3B001000, 0x300000)` at 0x38808456), so the file shows the last run only (a resumed run after a power cut shows only the resumed run) [code].
- **`ota_uboot_ok` does not mean "written".** U-Boot writes it whenever `ota_settle` returns 0, which includes:
  - an image that still differs after its 5th write: the retry loop 0x38808142..0x3880819A falls through to 0x38808350 with no flag [code];
  - count 0 or an entry MD5 mismatch ("Fail to unpack ota file!", 0x388080DC..0x388080F4 returns `[sp+4]` = 0): nothing written [code; emu T14];
  - a write-protected chip: 5 × 4 mismatch lines, "OTA DONE!", old firmware left; a chip that erases but does not program: rootfs, app and data left **erased** [emu T14].
- **Reading it per image** (each image is one block between `====` lines, starting at "File Type"). Count only the **[INFO]** lines `MD5 sum is not the same for the file "<name>"!` (from `flash_matches` 0x38807CDC). The **[ERROR]** line `MD5 sum is not the same for the file "<path>/<name>"!` comes from the parse loop and means nothing was written.
  - 0 = already identical, not written;
  - 1 = written and verified;
  - 2–4 = rewritten, then verified;
  - 5 = **not verified** (the 5th write is never compared).
  - "Migrating to new partition!" = the environment was saved.
- **`check_sd_update.py CARD --result`** does this reading: it matches the log's header lines (type, board, primary length and MD5) and every image block (name, MD5, size) against the `[check_sd_update]` block of MANIFEST.txt and prints `RESULT: SUCCESS` only if every image is 0–4 and the run ended with "OTA DONE!" without "Fail to unpack". It does not rely on the markers, which the stock firmware deletes (section 3).

## 11. Failure modes

| Situation | U-Boot says | Result |
|---|---|---|
| No card / no dev.ini and no UPDATE.bin | – / "OTA file 'UPDATE.bin' not found!" | normal boot |
| No dev.ini, UPDATE.bin present | depends on stack contents | **undefined** (flashes or not) |
| UPDATE.bin of 0 bytes | "Fail to load OTA file!" | nothing; same at every boot |
| Wrong type / board ID / primary MD5 / no data.squashfs | ERROR … "Fail to settle files!" | nothing written; UPDATE.bin deleted; ota_uboot_fail; reset |
| count 0 / an entry MD5 wrong | "Fail to unpack ota file!" … "OTA DONE!" | nothing written; deleted; **ok** marker; reset; `--result` FAILED [emu T14] |
| Image differs 5 times (flash fault) | 5 × "MD5 sum is not the same" | partition possibly bad or erased; still "OTA DONE!"; **ok** marker; `--result` FAILED, NOT VERIFIED [emu T14] |
| Rejected or unprocessed card, then the stock firmware boots | – | the stock firmware deletes `ota_uboot_ok`/`ota_uboot_fail` (and may delete UPDATE.bin); it reformats any card that is not p1 + p2 FAT32: `ota_log.txt` survives only on a two-partition card (section 3) |
| Damaged header (bad copy) | depends on the field (section 5) | from rejection to a crash after flashing; a type 1 → 2 change reaches config only for P in 0x680001..0x6E0000, which the tools never emit [emu T13] |
| Card write-protected / FAT broken (fatrm fails) | – | **reset loop**: every boot re-checks, writes nothing, resets; remove the card [emu T09] |
| Power lost mid-update | – | next power-on with the card repeats; identical images skipped [emu T08] |
| Card removed mid-update | – | the package is already in RAM: flashing completes. Then fatrm/fatwrite fail, reset, and the next boot is normal |
| Oversize image | – | written into the next partition (not erased: AND-corrupted), still "OTA DONE!" [emu T02] |
| Package > 16 MiB | – | the read-back buffer at 0x3A001000 overwrites the package tail: later images corrupt |

## 12. Limits and RAM map

| Address | Use |
|---|---|
| 0x39000000 | dev.ini (4 KiB zeroed first; a longer file is loaded whole) |
| 0x39001000 | the package (fatload, whole file) |
| 0x3A001000 | flash read-back buffer for each compare (literal at 0x38807D00) → **package ≤ 16 MiB** |
| 0x3B001000 | OTA log, 3 MiB |
| 0x38822C30 | 0xC0-byte command buffer |

- **Size budget:** all five allowed partitions together are 0xF60000 bytes, so a package that follows the tools' policy always fits under 16 MiB.
- **Measured SD read speed in this U-Boot:** "3145728 bytes read in 156 ms (19.2 MiB/s)" (`sdimage/logs/boot-20261128-004130.log`) [hw]. Loading a 13.5 MB package therefore takes under a second.
- **Measured on this camera (2026-11-29)** [hw]: a package that rewrites rootfs (2 MiB erased, 1.6 MiB written and read back)
  and compares kernel, app, data and swann took **about 21 s** in `lsupdate` (T2: started at 5.7 s, prompt back by 26.9 s), and
  an unattended power-on with that package was **back on the network after 62 s** (T3), including the normal boot.
- **Full update of a stock camera:** it erases 12.4 MiB, writes 9.9 MiB and reads back 22.8 MiB [emu T03a], about five times
  the T2 work, so **about 1.5–2 minutes** in `lsupdate`, then the normal first boot [inf from T2]. The card README's
  "a few minutes" and its 15-minute give-up limit both hold.

## 13. What the two analyses disagreed on, and how it was settled

| Point | Static analysis | Emulation analysis | Settled |
|---|---|---|---|
| `updateEnable` offset | "tok[13] … wherever the key was found" | fixed offset from the line start | Code 0x388084D4..0x388084DC adds 13 to the token pointer: **line start**. T11 matches the native parser on 12 variants |
| LED during big erases | "long steady periods are normal" | sf progress code toggles it | The vendor `sf` erase/write loops call `led_tick` at every percent step (0x388035E8, 0x38803530): **it keeps blinking**, ≤ 1 toggle/s |
| Package size limit | not stated | ≤ 16 MiB | The read-back buffer is at package base + 16 MiB (0x3A001000, 0x38807D00): **≤ 16 MiB**. Our policy packages cannot exceed 0xF60000 + headers |
| `data.squashfs` placeholder | a type-0 dummy works [E] | required name | Both are true. An **empty** type-0 entry is accepted and never written (T04); the tools use it when no data image is given |
| Input images | – | used `sdimage/out/app.sq`, `data.sq` | At build time those are v0.8 work in progress, without `enable_sensor`. The v0.7 rootfs runs `cd /mnt/app && ./enable_sensor` (its `S97media`, line 32). The **proven set** is v0.7 rootfs + `sdimage/out/v0.6-parts` app/data (sha256 0b4eabef…/6badf2ec…, the images on our camera per `sdimage/assets/INTEGRATION.md`:408). Both tools warn on other combinations |

Everything else agreed and was re-checked: the call site, the header fields, the entry layout, the name table, the env migration, the 5-try loop, the ignored command status, the markers and reset, the reset loop on a read-only card, and resuming after power loss. The user's pointer `C:\cctv-1\rtsp replacement\src` was searched too: it holds RTSP/ONVIF/xmedia userland code and copies of our docs, with nothing on `lsupdate`. Its one relevant line (the stock app checks `ota_uboot_{ok,fail}`) agrees with section 3.

### 13.1 Verifier findings (2026-11-29) and what changed

Each finding was re-checked against the binary (fixer role, own capstone disassembly of U-Boot proper and of the stock app) and in the emulator.

| # | Finding | Checked | Change |
|---|---|---|---|
| 1 | Only one U-Boot build verified; no pre-check for other cameras | True: version 14:44:11 / kernel 14:44:24 (one build); name table compiled in; ota_settle has a migration | Scope stated in README.txt, MANIFEST.txt, the plan (section 10) and here; **canary card** (`--canary`, section 16); `--result` recognises it [emu T12] |
| 2 | The failure tables assume the card comes back unchanged | True: `sdcard_handler.sh` reformats; also the stock app unlinks the markers (app 0x50F2C/0x50F88) and has an UPDATE.bin cleanup (0x4300C) | Two FAT32 partitions **required**, with diskpart steps; the tables now go by `ota_log.txt` and list the empty/reformatted card |
| 3 | `ota_uboot_ok` ≠ written | True (0x38808142..0x3880819A; 0x388080DC..0x388080F4); emulator: write-protected chip and erase-only chip both end with the ok marker | README/plan/spec define success by the log; **`--result`** reads it per image [emu T14] |
| 4 | No MD5 over the header; the card check was optional | True; the type-2 reinterpretation also reaches config for P in 0x680001..0x6E0000 (sf past-end check confirmed at 0x388031B2/0x38803268) | Card check **required** after re-inserting the card; MANIFEST.txt carries size/MD5/SHA-256 of UPDATE.bin and the validator compares them; both tools **refuse P in that window** [emu T01, T02, T13] |
| 5 | SD-flashed cameras keep the stock mtdparts without `ro` | True: v0.7 `fw_setenv` is a 213-byte no-op script whose comment assumes the ro mtdparts; `fw_env.config` → /dev/mtd1 | Stated in README.txt, MANIFEST.txt, the plan (section 10) and section 15. SECURITY.md (C6/C8) is outside this directory: the main session should add the per-install-method status |
| 6 | No way back to stock without serial | True; technically possible (the five stock images are 0xF60000 bytes) | **Not implemented:** the task's safety rules allow the swann partition only to be blanked, and a stock restore must write the stock swann image (sha256 de920712…). Owner decision (section 15) |
| 7 | Plan step T3 may test an SD RAM boot | True if `sd_boot.py autoboot --persist` was ever run (bootcmd `run sdboot; …` + saveenv) | Plan 2.2 checks `printenv bootcmd`; after T3, `/proc/cmdline` must show the flash layout (`384K(config)` without `ro`) |
| 8 | The emulator's fatload did not set `fileaddr` | True (0x3880E3EE) | `lsemu.cmd_fatload` sets it; T07 expects `fileaddr=39001000`; sections 1 and 9 |
| 9 | Traceback on a missing/directory input | True (FileNotFoundError, PermissionError/IsADirectoryError) | `read_file` raises `Refused` ("cannot read …"); T01 cases |
| 10 | Text: reset-loop period, IR LEDs, FAT short names | True: `led_tick` drives GPIO 0x13 and 0x14 (0x38807C14/0x38807C22); `set_name` "~1" without collision check confirmed in the binary (0x3880ED18) | "every few seconds", IR LEDs mentioned, short-name rule in section 3; the plan's `dev.ini.bak` (short name DEV.INI = dev.ini's) renamed to `devini.bak` |

Also fixed while checking: the validator returned `verdict=None` in-process on early returns (the CLI printed FAIL); every path now sets PASS or FAIL. Results of an earlier run left on the card (`ota_uboot_*`, `ota_log.txt`) now FAIL the card check instead of a warning. The log holds lsupdate's messages only, not the full console (section 10).

## 14. The tools in this directory

**`make_sd_update.py`** (Python 3 standard library; Windows `python -I` or WSL):
```
python -I make_sd_update.py --out DIR --rootfs ROOTFS.sq [--app APP.sq] [--data DATA.sq] [--erase-swann]
                            [--kernel FILE --allow-kernel | --no-kernel] [--no-otalog] [--force]
python -I make_sd_update.py --out DIR --canary [--force]
```
- **Output:** `UPDATE.bin`, `dev.ini` (`updateEnable=0`), `OTALOG` (empty), `README.txt` (user instructions: card layout, required checks, reading the result) and `MANIFEST.txt`. The manifest has sizes, flash ranges, MD5 and SHA-256, plus a machine-readable `[check_sd_update]` block: package size, MD5 and SHA-256, the header's primary length and MD5, and one `entry=` line per image.
- **Safe by construction:**
  - It can emit only `zImage-dtb`, `rootfs.squashfs`, `app.squashfs`, `data.squashfs` and `swann.squashfs`. With `--canary` it emits only the one never-written probe entry.
  - Each entry is checked against 0x040000..0xFA0000 and the protected ranges before it is serialized.
  - It never emits a primary length in 0x680001..0x6E0000 (section 5: a type byte corrupted to 2 would write into config).
  - The finished bytes are re-parsed independently, with the same checks, the length window included.
  - `--image uboot|boot|env|bootargs|config=…` is refused with the reason.
- **What it refuses:**
  - images larger than their partition, and empty ones;
  - non-squashfs rootfs/app/data, and truncated squashfs;
  - a kernel not byte-identical to `dump/sd/kernel.bin` (sha256 4ab7ca89…) unless `--allow-kernel`, and even then not a non-zImage;
  - packages > 16 MiB, and primary lengths in the type-2 window;
  - unreadable inputs (a missing file, a directory): `REFUSED: cannot read …`, never a traceback;
  - `--canary` together with any image, or with `--no-otalog`.
- **Placeholder:** without `--data` it adds the empty type-0 `data.squashfs` entry.
- **Deterministic:** the same inputs give the same `UPDATE.bin` on Windows and WSL.

**`check_sd_update.py`** (standard library, independent code):
```
python -I check_sd_update.py CARD_DIR [--strict-env] [--allow-kernel] [--json OUT]   before use, firmware card
python -I check_sd_update.py CARD_DIR --canary                                      before use, canary card
python -I check_sd_update.py CARD_DIR --result [--manifest MANIFEST.txt]            after use
```
- Reads dev.ini and the package the way lsupdate does. That includes `strtok` buffer mutation, C-string names, a 32-bit cursor, and reads past the file (reported as undefined).
- Lists every flash range lsupdate can read, erase or write.
- **Fails on:**
  - any package-driven erase/write in 0x000000-0x040000 or 0xFA0000-0x1000000;
  - a write past its erased range;
  - a primary length in 0x680001..0x6E0000;
  - undefined behaviour;
  - rejection;
  - an UPDATE.bin that differs from the `[check_sd_update]` block of MANIFEST.txt on the card (a missing MANIFEST.txt is a warning);
  - results of an earlier run on the card (`ota_uboot_ok`, `ota_uboot_fail`, `ota_log.txt`);
  - a canary card checked without `--canary`, or a firmware card checked with it;
  - policy breaks (see its docstring).
- The migration save is reported as **CONDITIONAL**; `--strict-env` fails on it.
- It re-reads its table, board ID and delimiter constants from `dump/boot.bin` when present.
- Every return path sets `verdict` to PASS or FAIL, also when it is called in-process.
- **`--result`** (section 10) prints one of `SUCCESS`, `CANARY OK`, `FAILED`, `NOT PROCESSED` (UPDATE.bin still there, no log) or `NO RESULT` (an empty or reformatted card, or no log), with the state of every image. It exits 0 only for SUCCESS and CANARY OK.

**`emulate/`** (WSL; Unicorn 2.1.4; never touches hardware):
- `lsemu.py`: the harness. Its `fatload` stub sets `fileaddr` and `filesize`, like `do_load`.
- `lsrun.py`: power-cycles a virtual camera with a virtual card; `flash_cls` models flash faults.
- `fakeflash.py`: a synthetic flash:
  - stock non-private partitions from `dump/sd`, or the same ranges of `dump/flash_full.bin`;
  - a **synthesized** env (default env + fake MAC);
  - a pattern-filled config.
  - The env and config of the real dump are never read.
- `run_tests.py` / `run_tests.sh`: the suite.

```
wsl -d Ubuntu-24.04 -- bash /mnt/c/cctv-1/sdflash/emulate/run_tests.sh
```

| Test | Result (2026-11-29, 16 tests, 0 failed) |
|---|---|
| T00 | vendor MD5 = MD5 on 17 lengths; `dump/sd` = `flash_full.bin` in all 6 non-private ranges |
| T01 | 20 CLI and 5 serializer refusals: boot/env/config targets, oversize, non-squashfs, non-stock kernel, unreadable inputs (no traceback), the type-2 window, bad `--canary` use. The window edges 0x680000 / 0x680001 / 0x6E0000 / 0x6E0001 are exact, and the re-parser refuses the window too |
| T02 | 20 broken or dangerous hand-made packages all FAIL. New: a type-1 package in the type-2 window, and stale results on the card. The emulator confirms that a U-Boot entry rewrites 0x0-0x30000 and that an oversize data image writes into config |
| T03a | **main**: stock kernel + v0.7 rootfs + v0.6 app/data + blank swann on a stock camera. Package 13,513,087 B, md5 51f5ea76…, sha256 b9390893… (unchanged by the fixes). The kernel is skipped; rootfs/app/data/swann each get 1 erase and 1 write and verify on the first try; boot/env/config are byte-identical; the card ends with UPDATE.bin deleted, `ota_uboot_ok` and `ota_log.txt`; 3 more power-ons with the card: no flash access |
| T03b | the same with `sdimage/out` app/data: flash-safe, but warned as a mismatched set |
| T04 | rootfs only: only rootfs written; the placeholder is not written |
| T05 | our camera's own image set: 5 compares "same", 0 erase/write |
| T06 | the same card again on the flashed camera: 0 erase/write |
| T07 | `migrate_done`=0 or missing: env saved once, before the images, CRC valid. Only `migrate_done`, `fileaddr` (=39001000) and `filesize` change, and our camera would lose its `ro` mtdparts; `--strict-env` fails |
| T08 | power cut after write op 2 and after op 5: resumes and completes |
| T09 | read-only card: flashes once, then a reset loop without writes |
| T10 | card removed after the update: normal boot |
| T11 | dev.ini model = native parser |
| T12 | canary: validator `--canary` PASS with no flash operation. Run on a stock camera, on one without `migrate_done` and on our camera with `migrate_done=0`: no flash read/erase/write, no env save, `ota_uboot_fail` + `ota_log.txt`, reset, normal next boot. `--result` says CANARY OK, also after the marker is deleted; a log without the data.squashfs refusal FAILS |
| T13 | 7 header/data corruptions of the main package each FAIL the card check with a MANIFEST mismatch; without MANIFEST.txt all but the ignored reserved byte still FAIL. Real code: S = 0x80000000 flashes and then crashes with UPDATE.bin left; type 2 on the 13.5 MB package erases swann and `sf` refuses the write; type 2 with P = 0x6C0000 writes into config |
| T14 | `--result` on emulated runs. SUCCESS: stock camera (also without the marker), our camera (all identical), env migration (with a warning), resumed after a power cut. FAILED: write-protected chip and program failure (both leave the ok marker; NOT VERIFIED per image), board ID mismatch, entry MD5 ("Fail to unpack" with the ok marker), another package's log. NOT PROCESSED: UPDATE.bin left. NO RESULT: empty card, no OTALOG. MANIFEST.txt is required, or given with `--manifest` |

## 15. Residual risks and open items

1. **The env migration** (section 9) cannot be excluded by the package. It is harmless on cameras with `migrate_done=1`, the stock default. Elsewhere it rewrites the env once, keeping its content, with a power-cut window of about 1 s. **Owner decision.**
2. **Only this U-Boot build was verified.** The only gate on another camera is the compiled-in board ID. Without serial, the canary card (section 16) is the check.
   - It catches a U-Boot that reads the card or the header differently, that lacks the data.squashfs rule (an older layout), or that has no lsupdate.
   - It cannot catch a build with identical messages and a different name table.
   - A stronger check after the fact: cctv-sd itself could hash mtd0 on its first boot and report whether U-Boot is the verified build. That is a firmware change, outside this directory.
3. **Not yet seen on hardware:** `fatrm` and `fatwrite` of these names on a real card, erase/program duration, the LED pattern, and the canary on a camera. The on-camera plan covers them (`ONCAMERA_TEST_PLAN.md`; T0 runs the canary on our camera).
4. **Cameras flashed this way keep the stock `bootarg_mtdparts`** (no `ro` flags), because lsupdate cannot set env variables.
   - With the stock string, `/dev/mtd0` (U-Boot) and `/dev/mtd1` (env) are writable by root. v0.7's `fw_setenv` is a no-op and cctv-sd does not write them, so the flags are defence in depth only.
   - SECURITY.md C6 ("flash read-only from Linux") holds only for serial installs. SECURITY.md is outside this directory: the main session should state the status per install method there.
   - A first-boot step in cctv-sd could add the `ro` flags (a firmware change).
5. **No way back to the stock firmware without serial.**
   - lsupdate could do it: the five stock images (`dump/sd`: the kernel and four squashfs) total 0xF60000 bytes, under 16 MiB.
   - But a restore must write the stock **swann** image (the cloud agent, sha256 de920712…), and this toolkit's safety rules allow swann only to be blanked. Allowing exactly that image (a hash allow-list, the same never-boot/env/config construction, an emulator test like T03a) is an **owner decision**; it is not implemented.
   - A partial restore (stock rootfs/app/data, swann left blank) is possible with the current packer. It gives a Swann firmware without its cloud agent (`S81mount_fs` mounts mtdblock5 at /mnt/swann) and is untested.
6. **Flash faults are not reported by U-Boot.** An image that still differs after 5 writes, a write-protected chip, or a chip that erases but does not program all end with "OTA DONE!" and `ota_uboot_ok`. The last one leaves rootfs/app/data erased, so the camera then needs serial. Only `ota_log.txt` (`--result`) shows it.
7. **Upstream assumptions:**
   - FAT long-name handling and name lookup in `fatwrite`/`fatrm` [up];
   - the 64 KiB erase alignment assumed by the emulator's `sf` stub (all table offsets and sizes are 64 KiB multiples).

## 16. The canary (probe) card

`make_sd_update.py --out DIR --canary` builds a 181-byte UPDATE.bin:
- header type 1, board ID `SWANN_2505AC_V2\0`, primary length 53 and its MD5, no secondary image;
- one entry: type 0, name `cctv-sd-canary` (in no row of the name table), path `cctv-sd`, 0 bytes;
- **no `data.squashfs` entry.**

**What the verified U-Boot does with it** [code 0x388081D4..0x38808136; emu T12]:
1. The header checks pass, and the parse loop accepts the empty entry.
2. "Upgrading FW!", then "Need new OTA file for new partition!" and return 4, so "Fail to settle files!".
3. `fatrm UPDATE.bin`, `/ota_uboot_fail`, `/ota_log.txt`, `reset`. The next boot is the camera's own firmware.

All of that happens before the migration check (0x38808204) and before any `sf` command: no flash read, erase or write, and no env save, whatever `migrate_done` is.

Its `ota_log.txt`, ANSI codes removed, is exactly:
```
[INFO] Start to upgrade FW, OTA file 'UPDATE.bin'...
[INFO] TYPE                 : 1
[INFO] Board ID             : SWANN_2505AC_V2
[INFO] Primary image len    : 53
[INFO] Primary image MD5    : dff8b7fb94afd64504f825d0c86e55ce
[NOTICE] Upgrading FW!
[ERROR] Need new OTA file for new partition!
[ERROR] Fail to settle files!
```
`check_sd_update.py CARD --result` prints `RESULT: CANARY OK` only for that exact text, built from MANIFEST.txt's primary length and MD5. A U-Boot without the data.squashfs rule would go on to its write loop ("File 'cctv-sd-canary' not found in the flash memory!", "OTA DONE!"), still writing nothing, and fails the check.

- **Use it on a two-partition card.** The stock firmware boots right after the probe: it reformats any other card, and it deletes `ota_uboot_fail`. The log survives.
- **Limits:** section 15 item 2. Under a different U-Boot the probe is still the smallest possible risk: it carries no image data at all. A U-Boot that treated it as an agent image would write at most its 53 bytes into swann.
