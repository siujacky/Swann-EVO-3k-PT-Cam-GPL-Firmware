# On-camera test plan for the lsupdate SD flasher (for the main session), and user instructions

Target: **our own camera** first, because it has serial recovery: U-Boot prompt on COM52, `tools\sd_boot.py`, and recovery images on SD p1. It runs cctv-sd v0.7:
- stock kernel;
- rootfs v0.7 (md5 `782e7992…`);
- app and data v0.6 (sha256 `0b4eabef…` / `6badf2ec…`);
- swann erased.

Its U-Boot is the only build the tools were verified with: "U-Boot 2020.01 (Apr 22 2026 - 14:44:11 +0800)ratelvxx", boot partition sha256 `19fb74d0…` (`LSUPDATE_FORMAT.md` header).

**Rules for every step**
- The packages below never write boot, env or config (`LSUPDATE_FORMAT.md` 1, emulator T03a/T05). The one exception is U-Boot's own migration save, which runs when `migrate_done` ≠ 1. Step 2 rules that out before any firmware package runs. The canary (T0) stops before that check and writes no flash at all.
- **STOP** and do not continue if any check differs from what is written here.
- Run `lsupdate` only when you mean it. While `UPDATE.bin` sits on SD p1, every power-on runs it automatically and silently. Stage the packages as `UPDATE.tst` and `CANARY.tst`, and create `UPDATE.bin` from the U-Boot prompt right before a run.
- Between two runs, delete `ota_uboot_ok`, `ota_uboot_fail` and `ota_log.txt` (`fatrm`). U-Boot gives both markers the same FAT short name, `OTA_UB~1` (`LSUPDATE_FORMAT.md` 3).

## 1. On the PC (no camera)

```
python -I C:\cctv-1\sdflash\make_sd_update.py --out C:\cctv-1\sdflash\card-v0.7 ^
   --rootfs C:\cctv-1\sdimage\release\v0.7\rootfs.sq ^
   --app C:\cctv-1\sdimage\out\v0.6-parts\app.sq --data C:\cctv-1\sdimage\out\v0.6-parts\data.sq --erase-swann
python -I C:\cctv-1\sdflash\check_sd_update.py C:\cctv-1\sdflash\card-v0.7
python -I C:\cctv-1\sdflash\make_sd_update.py --out C:\cctv-1\sdflash\card-canary --canary
python -I C:\cctv-1\sdflash\check_sd_update.py C:\cctv-1\sdflash\card-canary --canary
wsl -d Ubuntu-24.04 -- bash /mnt/c/cctv-1/sdflash/emulate/run_tests.sh
```

Expected:
- `card-v0.7\UPDATE.bin`: 13,513,087 bytes, md5 `51f5ea7690aca9aa51b96f4b2860eef0`, sha256 `b93908930740c4816cc6ac79691a6feeb6de303c52820654bd2b9693751bfebc`. The build is deterministic.
- The manifest line "Image set: matches the known-good set".
- `VERDICT: PASS`, with "UPDATE.bin matches MANIFEST.txt". The only WARN is the CONDITIONAL env line.
- `card-canary\UPDATE.bin`: 181 bytes, md5 `cf769177a0407ebf3f6ae200caeb9104`, sha256 `7e278737d4b84f77ce3db92bdb8c058536cf3ed897f4c831a425c999f4559488`; `VERDICT: PASS` and "flash operations lsupdate can issue: none".
- Emulator: `16 tests, 0 failed`.

Do not use `sdimage\out\app.sq` / `data.sq`. They are v0.8 work in progress, without `enable_sensor`, and the v0.7 rootfs needs that file. Both tools warn about the mismatch.

## 2. Preflight on our camera

**2.1 Flash content is already the package's images.** Run this in a maintenance shell (`sd_boot.py maintboot`, then `sd_boot.py sh "…"`) or over SSH. It reads only. If all five match, T1 (section 5) writes nothing.

```
dd if=/dev/mtdblock2 bs=65536 count=48 2>/dev/null | md5sum    # kernel  5bdb7875ad4caee57ae5be8fca1797f1
dd if=/dev/mtdblock3 bs=4096 count=403 2>/dev/null | md5sum    # rootfs  782e79926f26166d36fc24441b75f581
dd if=/dev/mtdblock4 bs=4096 count=872 2>/dev/null | md5sum    # app     b13397a3b5839980e60e9b3c947c7baf
dd if=/dev/mtdblock5 bs=65536 count=24 2>/dev/null | md5sum    # swann   0cc305797ca5751fe8de793fbcc2ab62 (all 0xFF)
dd if=/dev/mtdblock6 bs=4096 count=872 2>/dev/null | md5sum    # data    721b384d63008b2dbbd52c509cfd0688
md5sum /run/sdboot/rootfs.sq                                    # recovery image on SD p1: should be 782e7992… (v0.7)
```

If one of them differs, T1 would write that partition with the package's image. Decide before going on: either accept it (the images are the proven set) or stop.

**2.2 U-Boot environment and card.** At the `livingstyle#` prompt (`sd_boot.py reboot-catch` or `catch`):

```
printenv migrate_done        # MUST be migrate_done=1. Otherwise STOP: lsupdate would save the env
                             # and replace our 'ro' bootarg_mtdparts with the stock string (emulator T07)
printenv bootarg_mtdparts    # note it (expected: the ro string of sd_boot.py MTDPARTS_FINAL)
printenv bootcmd             # note it: the stock string is
                             # run update_bootenv; run set_bootargs; sf probe 0;run read_kernel; run read_rootfs;run bootz_cmd
                             # If it starts with "run sdboot;" (sd_boot.py autoboot --persist), every power-on
                             # RAM-boots zImage + rootfs.sq from SD p1 when they are there: see T3, step 0.
fatls mmc 0:1                # note the files and the free space (needs >= 30 MB)
```

- **Leftover files:** the card must not hold `UPDATE.bin`, `ota_uboot_ok`, `ota_uboot_fail` or `ota_log.txt`.
- **An existing `dev.ini`:** look at it first: `fatload mmc 0:1 0x39000000 dev.ini; md.b 0x39000000 0x100`. Keep a copy under a name whose FAT short name cannot collide with `dev.ini`: `fatwrite mmc 0:1 0x39000000 devini.bak ${filesize}` (**not** `dev.ini.bak`: U-Boot gives that the short name `DEV.INI`). Then `fatrm mmc 0:1 dev.ini`.

## 3. Stage the files on SD p1 (no lsupdate run yet)

**Option A (PC).**
1. Unplug the camera and move the card to the PC.
2. From `C:\cctv-1\sdflash\card-v0.7`, copy `dev.ini` and `OTALOG` as they are, and copy `UPDATE.bin` **renamed to `UPDATE.tst`**. From `C:\cctv-1\sdflash\card-canary`, copy `UPDATE.bin` **renamed to `CANARY.tst`**. (The two `dev.ini` and `OTALOG` files are identical.)
3. Put the card back, then power the camera.

**Option B (network, maintenance boot).**
1. On the PC, in `C:\cctv-1\sdflash`: `python -m http.server 8765`.
2. Then run:
```
python -E -P tools\sd_boot.py stage --url http://192.168.1.92:8765/card-v0.7/UPDATE.bin --md5 51f5ea7690aca9aa51b96f4b2860eef0 --name UPDATE.tst
python -E -P tools\sd_boot.py stage --url http://192.168.1.92:8765/card-canary/UPDATE.bin --md5 cf769177a0407ebf3f6ae200caeb9104 --name CANARY.tst
python -E -P tools\sd_boot.py stage --url http://192.168.1.92:8765/card-v0.7/dev.ini --md5 d988b61ed01fe6f6705810e05baaa3c4 --name dev.ini
python -E -P tools\sd_boot.py stage --url http://192.168.1.92:8765/card-v0.7/OTALOG --md5 d41d8cd98f00b204e9800998ecf8427e --name OTALOG
```

`dev.ini` and `OTALOG` without `UPDATE.bin` are harmless at power-on. lsupdate then only prints "OTA file 'UPDATE.bin' not found!".

**Reading a result on the PC.** U-Boot writes `ota_log.txt` to SD p1, and cctv-sd mounts p1 read-only at `/run/sdboot`, so the files stay. Copy `ota_log.txt` into an empty folder on the PC (move the card, or over SSH: `ssh root@<camera> cat /run/sdboot/ota_log.txt > C:\cctv-1\sdflash\result-T1\ota_log.txt`), then:
```
python -I C:\cctv-1\sdflash\check_sd_update.py C:\cctv-1\sdflash\result-T1 --result --manifest C:\cctv-1\sdflash\card-v0.7\MANIFEST.txt
```
For the canary, use `card-canary\MANIFEST.txt`.

## 4. T0: the canary, manual run (no flash access at all, console visible)

This is the probe that other cameras get first (section 10). Here it runs on the verified U-Boot, so its log is the reference.

At the prompt:

```
fatload mmc 0:1 0x39001000 CANARY.tst
fatwrite mmc 0:1 0x39001000 UPDATE.bin ${filesize}
lsupdate
```

Expected console (colours removed): `15 bytes read …` (dev.ini), "Start to upgrade FW, OTA file 'UPDATE.bin'...", `181 bytes read …`, TYPE 1, Board ID SWANN_2505AC_V2, Primary image len 53, MD5 `dff8b7fb94afd64504f825d0c86e55ce`, "[NOTICE] Upgrading FW!", "[ERROR] Need new OTA file for new partition!", "[ERROR] Fail to settle files!", the `fatrm` output, `16 bytes written`, `NNN bytes written`, `resetting ...`.
- **No line starting with `SF:`** and no "Migrating to new partition!": the probe never reaches the flash.

**Afterwards.**
1. Catch U-Boot during the reset (`sd_boot.py catch`). `fatls mmc 0:1` must show no `UPDATE.bin`, an `ota_uboot_fail` of 16 bytes and an `ota_log.txt`.
2. `printenv migrate_done bootarg_mtdparts` must be unchanged from 2.2.
3. `boot`, copy `ota_log.txt` to `C:\cctv-1\sdflash\result-T0`, and run `--result` with `card-canary\MANIFEST.txt` (section 3): it must say `RESULT: CANARY OK`. This confirms on hardware what emulator T12 predicts, including `fatrm`/`fatwrite` on a real card.
4. Back at the prompt: `fatrm mmc 0:1 ota_uboot_fail` and `fatrm mmc 0:1 ota_log.txt`.

## 5. T1: a manual run, no flash write expected (console visible)

At the prompt:

```
fatload mmc 0:1 0x39001000 UPDATE.tst
fatwrite mmc 0:1 0x39001000 UPDATE.bin ${filesize}
lsupdate
```

**Serial note.** `lsupdate` ends with `resetting ...`, not with a prompt. The camera reboots by itself, and a real write run takes minutes. So read the console with a long timeout (15 min) instead of `sd_boot.py`'s `step()`, which stops when no prompt follows a command. Log the raw output for section 6's timing.

**What to watch for.** The emulator transcript of this exact case (T05; colours removed):

```
15 bytes read …                                    (dev.ini)
[INFO] Start to upgrade FW, OTA file 'UPDATE.bin'...
13513087 bytes read …
[INFO] TYPE                 : 1
[INFO] Board ID             : SWANN_2505AC_V2
[INFO] Primary image len    : 13512959
[INFO] Primary image MD5    : 29d868645a7a2b64977ef0b0457d2369
[NOTICE] Upgrading FW!
[WARNING] Using new partition!                     <- "Migrating to new partition!" must NOT appear
========================================
[INFO] File Name     : zImage-dtb   … MD5 5bdb7875…  OTA File Size : 3145728
SF: … ; SF: 3145728 bytes @ 0x40000 Read: OK        (one read, then the next entry)
… rootfs.squashfs (782e7992…), app.squashfs (b13397a3…), data.squashfs (721b384d…),
  swann.squashfs (0cc30579…): each one read, and NO "[INFO] MD5 sum is not the same" line
[NOTICE] OTA DONE!
(fatrm output) / 16 bytes written / NNNN bytes written
resetting ...
```

**How to read the problem lines:**

| Line | Meaning |
|---|---|
| "Board ID does not match!", "MD5 of image does not match!", "Invalid image type!", "Need new OTA file for new partition!" | the package is rejected; nothing was written |
| "[INFO] MD5 sum is not the same for the file "X"!" | partition X differs from the package and is erased and rewritten. On our camera that happens only if 2.1 showed a difference |
| "[ERROR] MD5 sum is not the same for the file "cctv-sd/X"!", "Fail to unpack ota file!" | the package on the card is damaged: nothing was written, although U-Boot then says "OTA DONE!" |
| "Migrating to new partition!" | the env was saved: restore it (section 9) |
| "File 'X' not found in the flash memory!" | must never appear with these packages |

**Afterwards.**
1. Catch U-Boot during the reset (`sd_boot.py catch`).
2. `fatls mmc 0:1` must show no `UPDATE.bin`, an `ota_uboot_ok` of 16 bytes and an `ota_log.txt`. `UPDATE.tst`, `CANARY.tst`, `dev.ini` and `OTALOG` are still there.
3. `printenv migrate_done bootarg_mtdparts` must be unchanged from 2.2.
4. Boot normally (`boot`), and check `/api/debug`.
5. `--result` on the copied `ota_log.txt` (section 3) must say `RESULT: SUCCESS`, every image "already identical: not written".
6. At the prompt before the next run: `fatrm mmc 0:1 ota_uboot_ok` and `fatrm mmc 0:1 ota_log.txt`.

## 6. T2: one real erase and write through lsupdate (rootfs), timed

This tests the write path on hardware. It uses the partition with the best recovery: the package itself, `sd_boot.py flash` with `rootfs.sq` v0.7 on SD p1, and testboot.

At the prompt:

```
sf probe 0
sf erase 0x340000 0x10000                 # deliberately destroys the first 64 KiB of rootfs
fatload mmc 0:1 0x39001000 UPDATE.tst
fatwrite mmc 0:1 0x39001000 UPDATE.bin ${filesize}
lsupdate                                  # note the time now and at "resetting ..."
```

**Expected.**
- Exactly one `[INFO] MD5 sum is not the same for the file "rootfs.squashfs"!`.
- The vendor erase progress for 0x340000 (2 MiB), then the write progress (0x193000 bytes).
- No second mismatch line, because the read-back matches.
- No mismatch line for the other four images.
- `OTA DONE!`, then `resetting ...`.
- `--result` afterwards: `RESULT: SUCCESS`, rootfs "written and verified (1 write)", the rest "already identical".

**Record the elapsed time.** This is the first measurement of erase and program speed on this camera. Scale it to a full stock-camera update, which erases 12.4 MiB and writes 9.9 MiB, and put the result into section 10 step 6 and `README.txt` (`make_sd_update.py`).

**Verify after the reset** (catch U-Boot):

```
sf probe 0
sf read 0x3A000000 0x340000 0x193000
fatload mmc 0:1 0x3B000000 rootfs.sq             # only if 2.1 showed rootfs.sq = 782e7992…
cmp.b 0x3A000000 0x3B000000 0x193000             # "Total of 1650688 byte(s) were the same"
```

Or boot, and in a shell run `dd if=/dev/mtdblock3 bs=4096 count=403 | md5sum` = `782e7992…`.

**Recovery if it differs:**
1. Recreate `UPDATE.bin` from `UPDATE.tst` and run `lsupdate` again.
2. Or `sd_boot.py flash`, with the v0.7 `rootfs.sq` on SD p1. It also saves the env with the `ro` mtdparts, as usual.

Before the next run: `fatrm` `ota_uboot_ok` and `ota_log.txt`.

## 7. T3: the real user path (power-on, unattended)

0. **Only if 2.2 showed `bootcmd` starting with `run sdboot;`:** that boot command would RAM-boot `zImage` + `rootfs.sq` from SD p1 after lsupdate's reset, and T3 would then measure an SD boot, not the flash. Hide the kernel image for this test, at the prompt: `fatload mmc 0:1 0x39001000 zImage`, `fatwrite mmc 0:1 0x39001000 zimage.bak ${filesize}`, `fatrm mmc 0:1 zImage` (`sdboot` then fails and the stock flash boot runs). Restore it after T3 the same way in reverse.
1. At the prompt, optionally `sf probe 0; sf erase 0x340000 0x10000`, so that this run writes for real.
2. Recreate `UPDATE.bin` (fatload/fatwrite as above), then `reset`, or unplug and replug the power. **Do not touch the serial port.** U-Boot is silent (`silent=1`).
3. Watch the camera. The red light should blink about once a second during the update (the IR LEDs are switched with it, on GPIO 20): this is inferred from the code and is the first time it is observed. The camera then restarts and v0.7 comes back on the network.
4. Note the time from power-on until the camera answers on the network.
5. Check, over SSH or in a maintenance shell:
   - `cat /proc/cmdline`: its `mtdparts=` must be the flash layout, ending in `5M(data)ro,384K(config)` with **no** `ro` after `config` (sd_boot.py `MTDPARTS_FINAL`). `384K(config)ro` means this was sd_boot.py's SD RAM boot (`sd_mtd`): T3 did not test the flash, repeat it after step 0. A string without any `ro` means the env migration ran (section 9).
   - `ls -l /run/sdboot/`: no `UPDATE.bin`, and `ota_uboot_ok` and `ota_log.txt` are present.
   - `--result` on `ota_log.txt`: `RESULT: SUCCESS`; rootfs "written and verified (1 write)" if step 1 was done; no "Migrating" warning.

## 8. Cleanup (mandatory: SECURITY.md C1)

At the prompt, delete every file that is present:

```
fatrm mmc 0:1 UPDATE.bin
fatrm mmc 0:1 UPDATE.tst
fatrm mmc 0:1 CANARY.tst
fatrm mmc 0:1 dev.ini
fatrm mmc 0:1 OTALOG
fatrm mmc 0:1 ota_uboot_ok
fatrm mmc 0:1 ota_uboot_fail
fatrm mmc 0:1 ota_log.txt
```

Before that, keep `ota_log.txt` on the PC if you want it. Restore `devini.bak` to `dev.ini` if 2.2 found a `dev.ini`, and `zimage.bak` to `zImage` if T3 step 0 was used. Finally, `fatls mmc 0:1` must show only the recovery images.

## 9. Recovery reference

- **U-Boot is never written** by these packages: they have no `u-boot-ratelvxx.bin` entry (checked by both tools and the emulator). The `livingstyle#` prompt always remains.
- **Package rejected** (log ends with "Fail to settle files!"): nothing was written. Read `ota_log.txt`, fix the package, and retry.
- **A partition is wrong** after a run: re-run `lsupdate`, or `sd_boot.py flash` / `flashpart --part app|data` / `erasepart --part swann` with the images on SD p1.
- **"Migrating to new partition!" appeared:** the env now has the stock `bootarg_mtdparts` and `migrate_done=1`. Restore our layout: `setenv bootarg_mtdparts 'sfc:192K(boot)ro,64K(bootargs)ro,3M(kernel)ro,2M(rootfs)ro,3968K(app)ro,1536K(swann)ro,5M(data)ro,384K(config)'; saveenv`.
- **Reset loop** with the card in (`fatrm` failed: card write-protected or FAT damaged; or a damaged package header that crashes U-Boot after flashing, emulator T13): catch U-Boot, then `fatrm mmc 0:1 UPDATE.bin`, or take the card out.
- **Power lost during a run:** power on again with the card in, and lsupdate completes. If `UPDATE.bin` had already been deleted, run it again from `UPDATE.tst`.

## 10. User instructions: flashing another SWIFI-SE3KPT (no serial cable)

These are the same instructions as the README.txt that `make_sd_update.py` puts on every card.

**Before you start.**
- **Verified with one U-Boot build only** ("U-Boot 2020.01 (Apr 22 2026 - 14:44:11 +0800)ratelvxx"). The camera's own U-Boot reads the card, and its only check is the board ID `SWANN_2505AC_V2`: on a camera with other firmware, that U-Boot decides where the images go. So every new camera gets the **canary card** first (step 3).
- This replaces the Swann firmware: the Swann app and cloud stop working. **Going back to the Swann firmware needs the serial cable** (README "Restore stock"); see `LSUPDATE_FORMAT.md` 15 item 5.
- The package only fits this model: U-Boot checks the board ID. Other models reject it (nothing written) or ignore it.
- A camera flashed this way keeps the stock flash layout in its U-Boot environment, **without the `ro` flags** a serial install sets: Linux root could write the U-Boot and environment partitions. cctv-sd never does; it is defence in depth that this install method cannot provide.
- Optional: note the camera's firmware version in the Swann app, for the record.

**Steps.**
1. **Card: two FAT32 partitions (required).** A microSD card of 32 GB or less, MBR, partition 1 = 128 MiB FAT32, partition 2 = the rest FAT32. The Swann firmware reformats every other card the moment it boots with it, and that erases the log. On Windows, in a command prompt run as administrator (this erases the card: pick it by its size in `list disk`, never another disk):
   ```
   diskpart
   list disk
   select disk N                  (N = the SD card)
   clean
   convert mbr
   create partition primary size=128
   format fs=fat32 quick label=CCTV1
   assign
   create partition primary
   format fs=fat32 quick label=CCTV2
   assign
   exit
   ```
   The files always go into the root of the 128 MB drive (partition 1), called `E:` below.
2. **Build both cards' files on the PC** (section 1): `card-canary` and the firmware folder.
3. **Canary.** Copy everything from `card-canary` to `E:\`. Eject the card, insert it again (so the PC reads the card, not its cache), and run `python -I check_sd_update.py E:\ --canary`: it must say "UPDATE.bin matches MANIFEST.txt" and `VERDICT: PASS`.
   - Unplug the camera, insert the card, plug the camera in, wait 2 minutes. Nothing is written: U-Boot rejects the probe and the Swann firmware starts as before.
   - Unplug the camera, take the card out, and on the PC run `python -I check_sd_update.py E:\ --result`. It must say **`RESULT: CANARY OK`**. Anything else: **STOP**, do not flash this camera.
   - Delete all files from `E:\`.
4. **Firmware card.** Copy everything from the firmware folder (`UPDATE.bin`, `dev.ini`, `OTALOG`, `README.txt`, `MANIFEST.txt`) to `E:\`. Eject, insert again, and run `python -I check_sd_update.py E:\`: it must say "UPDATE.bin matches MANIFEST.txt" and `VERDICT: PASS`. This check is required: no MD5 covers the package header, and a damaged copy can make U-Boot misbehave.
5. **Power on.** Unplug the camera, insert the card, plug the camera in.
6. **Wait.** Do not unplug it.
   - The red light blinks about once a second while U-Boot writes the flash (the infrared LEDs may flicker with it): about N minutes. **Fill in N from T2/T3. The estimate is 1–4 minutes.**
   - Then the camera restarts by itself. It pans and tilts to its end stops once: that is normal.
   - **It is finished when the blue light blinks.** The camera then offers the open Wi-Fi hotspot **`CCTV-Setup-XXXX`**, because it has no Wi-Fi settings yet.
   - If there is no blue blinking after 15 minutes, see "If it did not work".
7. **Remove the card.** Unplug the camera, take the card out, plug it in again.
8. **Check the result on the PC.** `python -I check_sd_update.py E:\ --result` must say **`RESULT: SUCCESS`**: every image written and verified, or already identical. `ota_uboot_ok` alone does not mean success (`LSUPDATE_FORMAT.md` 10). Keep `ota_log.txt` for the record, then **delete all files from the card**: never put a card holding `UPDATE.bin` into a camera that should not be reflashed.
9. **Factory reset.** This erases the old Swann Wi-Fi password that the Swann firmware left on the camera. Hold the reset button for **10 seconds**: the blue light flashes fast after 2 s, the red light flashes fast at 10 s. Let go when the red light flashes. The camera restarts into the setup hotspot (blue light blinking).
10. **Set up.** Join `CCTV-Setup-XXXX` with a phone. The setup page opens by itself, or browse to `http://192.168.4.1/`. Pick the home Wi-Fi, enter its password, optionally a name and a camera password, then press **Connect the camera**.

**If it did not work.** Run `python -I check_sd_update.py E:\ --result` first; it reads the log and says which case it is.

| On the card afterwards | Meaning | What to do |
|---|---|---|
| `ota_log.txt` ends with "Fail to settle files!" (and `ota_uboot_fail` may be gone: the Swann firmware deletes it when it starts) | the package was rejected, nothing was written, the Swann firmware runs on | the ERROR line above it says why (board ID? MD5?); rebuild or re-copy the package and retry |
| `--result` reports an image "NOT VERIFIED" (5 mismatch lines), although `ota_uboot_ok` is there | the flash did not take the image: a flash fault | do not use the camera; it may not boot any more (serial recovery) |
| "Fail to unpack ota file!" in the log, although `ota_uboot_ok` is there | the copy of the package was damaged; nothing was written | copy the files again, check the card, retry |
| The card is empty, or reformatted into 128 MiB + the rest | the Swann firmware booted with a card that did not have two FAT32 partitions, and reformatted it. Nothing can be said from the card; if the camera still runs the Swann firmware, nothing was written | prepare the card as in step 1 and try again |
| `UPDATE.bin` still there and no `ota_log.txt` | U-Boot did not process the card: not MBR + FAT32 partition 1, the card was inserted after power-on, or this camera's U-Boot has no lsupdate | prepare the card as in step 1, insert it before power-on |
| No `ota_log.txt` and no `UPDATE.bin`, the other files still there | `OTALOG` was not copied, or U-Boot did not process the card and the Swann firmware deleted `UPDATE.bin` (its app has such a clean-up, `LSUPDATE_FORMAT.md` 3) | if the camera still runs the Swann firmware: copy all files again, check the card, retry |
| The camera keeps restarting every few seconds, or hangs, with the card in | the card is write-protected or damaged (U-Boot cannot delete `UPDATE.bin`), or the package is damaged | take the card out: the camera then boots what its flash holds |
| The power failed during the update | – | plug it in again with the card still inserted; the update repeats, and images already written are skipped |
