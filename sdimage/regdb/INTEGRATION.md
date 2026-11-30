# rootfs component: integration notes (STOCK_AUDIT.md step 1 #1-#5, #7, #8 + GPL source request)

This folder (`sdimage/regdb/`) is the home of the whole "rootfs" component, not only of the
regulatory database: its build script, artifacts, tests and these notes. Appendix C lists what
changed after the adversarial review.

## 0. At a glance

| # | What | Where | State |
|---|---|---|---|
| 1 | `/proc/flash/regop/spinor` and `spinor.data` hidden: `/dev/null` bind-mounted over each, first thing in `rcS` | `overlay/etc/init.d/rcS` | applied in the live tree |
| 2, 3 | `S97media` no longer loads `xm_otp` (OTP/eFuse programming), `xm_pm`, `xm_fb` (both failed at every boot); order, parameters and MMZ maths unchanged | `overlay/etc/init.d/S97media` | applied |
| 4 | `build.sh` removes `rtl8192cufw_TMSC.bin` + `lib/firmware/rtlwifi/`, `lib/libgcc_s.so` (ld script), `lib/libc.so.1` (link) | `build.sh` | applied |
| 5 | own `/etc/hostname` (`cctv`), `/etc/hosts` (localhost + cctv), `/etc/group`, empty `/etc/mdev.conf` from the overlay (build.sh's `: > etc/mdev.conf` dropped, emptiness asserted); `motd`, `fs-version`, `run/.keep` removed; `/etc/mtab` -> `/proc/mounts` | `overlay/etc/`, `build.sh` | applied |
| 7 | our own `S00devs`, `S01udev`, `S04gpio` (same names and positions, so they replace the stock ones); proven to have the same effective actions as stock, started the way rcS starts them | `overlay/etc/init.d/` | applied |
| 8 | `/lib/firmware/regulatory.db` + `.p7s` + `LICENSE.wireless-regdb` (wireless-regdb **2023.09.01**) | `regdb/`, `build.sh` | applied; **inert on this kernel, see 7.1** |
| - | `build.sh`: `OUT=` / `WORK=` overrides (defaults unchanged); only `$WORK/root` is deleted now | `build.sh` | applied |
| - | `build.sh` ends with a `== NOTE: ... NOT yet RAM-tested` while `regdb/RAM-TEST-PENDING` exists | `build.sh`, `regdb/RAM-TEST-PENDING` | applied; **delete the marker once section 2 passed** |
| - | `regdb/build_without_step1.sh`: builds the image without these changes (for a hotfix while the RAM test is pending), live tree untouched | `regdb/` | new |
| - | GPL / LGPL source request letter (draft, not sent) | `C:\cctv-1\GPL_SOURCE_REQUEST.md` | done |

**Every build of `build.sh` from now on contains these changes**, and says so at its end while
`sdimage/regdb/RAM-TEST-PENDING` exists:

```
== NOTE: this image contains the rootfs step-1 changes, NOT yet RAM-tested on the camera:
   RAM-test it (sdimage/V08_RAMTEST.md) before any flash. Without these changes:
   sdimage/release/v0.7/rootfs.sq. Delete sdimage/regdb/RAM-TEST-PENDING once the test passed.
```
(Until the v0.8 review the NOTE named section 2 below; v0.8's merged checklist `sdimage/V08_RAMTEST.md`
carries all of section 2.)

Nothing was flashed and nothing under `sdimage/out` or `~/cctv-sdimage` was written; test images
went to WSL `~/s12-rootfs/`. RAM-test (section 2) before any `sd_boot.py flash`. For an unrelated
hotfix before that RAM test, build without these changes (section 3, first lines).

Tests (all offline, no root, all passing; about 10 minutes, every script runs under qemu):
`wsl -d Ubuntu-24.04 -- bash /mnt/c/cctv-1/sdimage/regdb/tests/run_all.sh` (add `--fetch` to also
re-download and re-verify the regdb release, which reproduces the committed files byte for byte).
Four suites: `regdb/`, `initscripts/`, `image/`, `rollback/` (section 6).

## 1. Changes to files this component does not own

**None are required.** The owned files are already changed in place (their diffs:
`regdb/owned-files-applied.diff`, also in appendix A, for merging other components' diffs that were
made against the old `build.sh`).

Merge notes for other components' `build.sh` diffs: the existing removal list (`for f in
etc/init.d/S03userchk ...`), the BusyBox, binaries and SSH sections are untouched. New lines sit in
separate blocks: the header (`OUT` / `WORK`), a second removal loop right after the `root/*.sh` loop,
the `chmod 644` / assertion / regdb block after `chmod 600 "$R/etc/shadow"`, the RAM-test note at
the very end. Two old lines are gone: `: > "$R/etc/mdev.conf"` and its echo. Hunks elsewhere should
apply with an offset. If a later change drops `S00devs` / `S01udev` / `S04gpio` from the overlay,
also drop that name from the `for s in S00devs S01udev S04gpio` check in `build.sh` (it stops a build
that would silently ship a stock script).

Notes for the other components (checked, nothing to change):
- **enable_sensor** (`sdimage/enable_sensor/integration/A-S97media.diff`, `B-S97media.diff`): both
  still apply to the current `S97media` (`patch --dry-run`); its `B-build.sh.diff` does not touch
  the lines of this component. `tests/initscripts/run.sh` applies A and B to a copy of `S97media`
  and checks them: B passes (our tool from `/usr/libexec/cctv/enable_sensor`; the harness accepts
  ours from any rootfs path that `S97media` names, the vendor tool only from `/mnt/app`), A (no
  enable_sensor at all) is flagged unless the run says it is intended:
  `S12_MEDIA_NO_ENABLE_SENSOR=1 bash .../tests/run_all.sh`. So no path change in this harness is
  needed for B (enable_sensor had generated one, `B-regdb-initscripts.diff`; it is gone from its
  integration folder since 21:04).
- **parts** (`build_parts.sh`): its module check of 19:05 read every `xm_*` word of `S97media`,
  comments included, so the comment "xm_otp: ... not loaded" would have stopped the build once
  `xm_otp.ko` leaves `data.sq` (assets/INTEGRATION.md 2.5). `S97media` now names the modules it
  does not load without their `xm_` prefix, and the dry run checks that it names no module it does
  not load. The current `build_parts.sh` (20:44, `assets/init_refs.py`) strips comments anyway;
  both versions pass.
- **SECURITY.md**: nothing stale. It lists neither the regop interface nor `xm_otp` (`grep -i -E
  'regop|\botp\b|xm_otp|regulatory'`: no hit; its eFuse item C5 is the `efuse.sh` boot script, "Not
  run"). The open "Do now" items the review cited (lines 43, 59) are STOCK_AUDIT.md's (below).

After the RAM test has passed (documentation and housekeeping only):
1. `rm sdimage/regdb/RAM-TEST-PENDING` (the build note goes away; `tests/image/run.sh` checks both
   states).
2. STOCK_AUDIT.md: mark step 1 #1-#5, #7, #8 done and correct two "Check after" criteria that cannot
   be met on this kernel (#4: the `regulatory.db` request stays; #8: see 7.1).
   **v0.8: do not apply the diff below.** The v0.8 integration already wrote the step-1 status ("v0.8,
   RAM test pending") and both corrected criteria into STOCK_AUDIT.md, so the diff (made against the
   pre-v0.8 file, sha256 `34db2146...`) no longer applies: all 6 of its hunks fail. After the v0.8 RAM
   test, `python -I sdimage\v08_mark_tested.py --date <YYYY-MM-DD>` turns every v0.8 "RAM test pending"
   in STOCK_AUDIT.md, README.md and SECURITY.md into "RAM-tested and flashed" (`sdimage/V08_RAMTEST.md`
   F3); this step's items are among them. The delivered instruction, kept as the record:
   `patch -p1 < sdimage/regdb/STOCK_AUDIT-after-ramtest.diff` from `C:\cctv-1`; checked with
   `patch --dry-run` against the then current STOCK_AUDIT.md (sha256 `34db2146...`). The diff (long
   lines shortened here, the file has them in full):

```diff
--- a/STOCK_AUDIT.md
+++ b/STOCK_AUDIT.md
@@ -42,3 +42,3 @@
-- **Quick wins** (minutes to hours): hide the raw flash interface `/proc/flash/regop`; stop loading `xm_otp` (eFuse programming), `xm_pm` and `xm_fb`; delete dead files.
+- **Quick wins** (...); delete dead files. *Done in cctv-sd* (`sdimage/regdb/INTEGRATION.md`).
@@ -58,4 +58,4 @@
-| Raw flash interface ... | trivial | Do now |
-| `xm_otp.ko` ... | trivial | Remove now from `S97media`. Check video, audio and AI events on a RAM test boot |
+| Raw flash interface ... | trivial | **Done**: `rcS` binds `/dev/null` over both files at boot |
+| `xm_otp.ko` ... | trivial | **Done**: `S97media` no longer loads it (RAM test: video, audio and AI events unchanged) |
@@ -176,3 +176,3 @@
-- Role: provides wlan0. ... (boot log "failed to load regulatory.db"; the same on stock).
+- Role: provides wlan0. ... (boot log "failed to load regulatory.db"; the same on stock). Shipping the file does not change that: this kernel asks for it before the root file system is mounted and never again (`sdimage/regdb/INTEGRATION.md` 7.1).
@@ -191,3 +191,3 @@
-- Do now: bind-mount `/dev/null` over the two proc files in an early overlay script. Minutes of work. Root can undo it, ...
+- Done: `rcS` bind-mounts `/dev/null` over the two proc files before any S-script runs (`sdimage/regdb/INTEGRATION.md`). Root can undo it, ...
@@ -495,3 +495,3 @@
-| `xm_otp` | 9,828 | ... | **Remove now** from `S97media`: it closes an irreversible fuse-programming path, like the removal of `efuse.sh` (SECURITY.md C5). Check video and AI on the next RAM test boot |
+| `xm_otp` | 9,828 | ... | **Not loaded any more** (`S97media`): that closes an irreversible fuse-programming path, like the removal of `efuse.sh` (SECURITY.md C5). The file stays in data until its removal is decided (`assets/INTEGRATION.md` 2.5) |
@@ -577,10 +577,10 @@
-| 1 | Hide the raw flash interface: ...
-| 2 | Stop loading `xm_otp` ...
-| 3 | Stop loading `xm_pm` and `xm_fb` ...
-| 4 | Delete `rtl8192cufw_TMSC.bin` ... | `build.sh` | minutes | low | No firmware request in `dmesg` |
-| 5 | Own the small `/etc` files: ...
+| 1 | **Done.** Hide the raw flash interface: ...
+| 2 | **Done.** Stop loading `xm_otp` ...
+| 3 | **Done.** Stop loading `xm_pm` and `xm_fb` ...
+| 4 | **Done.** Delete `rtl8192cufw_TMSC.bin` ... | `build.sh` | minutes | low | No request for an rtl8192cu firmware in `dmesg` (the request for `regulatory.db` stays: #8) |
+| 5 | **Done.** Own the small `/etc` files: ...
 | 6 | Delete dead app and data files: ...
-| 7 | Replace `S00devs`, `S01udev` and `S04gpio` with our own scripts ...
-| 8 | Optional: add `regulatory.db` ... | `build.sh` | minutes | low | The boot log no longer says "failed to load regulatory.db" |
+| 7 | **Done.** Replace `S00devs`, `S01udev` and `S04gpio` with our own scripts ...
+| 8 | **Done (inert).** Optional: add `regulatory.db` ... | `build.sh` | minutes | low | Cannot be seen at boot: this kernel asks for the file before the root file system is mounted and never again, so "failed to load regulatory.db" stays; only a reload (`iw reg reload`, NL80211_CMD_RELOAD_REGDB) would read it (`sdimage/regdb/INTEGRATION.md` 7.1) |
```

3. Optional (documentation only), `README.md`; `regdb/README-optional.diff`, checked with
   `patch --dry-run` against the current README:

```diff
--- a/README.md
+++ b/README.md
@@ -182,6 +182,14 @@
 - Removed: "God mode" (passwordless root telnet), telnetd/tftpd, MAC-derived root password, SD-card
   auto-format + developer hooks (dev.ini/DEBUG/app override), eFuse burning, env-rewriting scripts,
   vendor dev scripts (NFS mount, flash_*.sh), iperf3, DHCP server, `route` applet.
+- Rootfs clean-up (STOCK_AUDIT.md step 1): the flash controller's raw command interface
+  `/proc/flash/regop/spinor` (+ `.data`) is hidden at boot (`/dev/null` bound over it); `xm_otp` (OTP/eFuse
+  programming) is no longer loaded, nor `xm_pm` / `xm_fb` (they failed at every boot); dead stock files removed
+  (rtl8192cu firmware, `libgcc_s.so`, `libc.so.1`, motd, fs-version); our own `S00devs`, `S01udev`, `S04gpio`
+  (the stock GPIO sequence, minus the refused write to the button pin) and `/etc` hostname / hosts / group /
+  mdev.conf. `regulatory.db` (wireless-regdb 2023.09.01, the last release signed with the key this kernel trusts)
+  is in `/lib/firmware`, but this kernel asks for it before the root filesystem is mounted, so the boot log keeps
+  saying "failed to load regulatory.db" (`sdimage/regdb/INTEGRATION.md`).
 - BusyBox replaced: vendor 1.27.2 → 1.38.0 built from the verified busybox.net tarball
   (`sdimage\busybox\build_busybox.sh`, config in `busybox.config`): 98 applets, no telnetd/httpd/ftpd/
   tftpd/nc/udhcpd/login/su, no HTTPS/TLS client.
@@ -242,6 +250,8 @@
    same source and options: `build_dropbear.sh native`, then `test_dropbear.sh native`.
 4. `wsl -d Ubuntu-24.04 -- bash /mnt/c/cctv-1/sdimage/build.sh` → `sdimage\out\rootfs.sq` (≤ 2 MiB; the
    build fails if `/bin/sh`, `/sbin/init` or other essential applet links are missing).
+   Test builds that leave `sdimage\out` alone: `OUT=<dir> WORK=<dir> bash .../build.sh`. Tests of the rootfs
+   init scripts and the image (stock vs ours dry run, regdb checks): `sdimage\regdb\tests\run_all.sh`.
    Vendor partitions: `build_parts.sh` → `out\app.sq`, `out\data.sq`.
 5. Put the images on SD partition 1 (`sd_boot.py stage --url ... --md5 ...` from a running camera), reach
    U-Boot, **RAM-test first**: `sd_boot.py testboot --from-sd` (nothing written), then
```

The `sd-image-version` text (not owned) could mention the clean-up; not needed for anything.

## 2. On-camera RAM-test checklist

**For v0.8, run `sdimage/V08_RAMTEST.md` instead**: it carries every check below (A1.1-A1.8, A2 "rootfs
clean-up", A5, A10's reboot) with v0.8's values. This section stays the background (what each line means and
what it looked like before). Where the two differ, V08_RAMTEST.md is right: the version line says v0.8, and in
v0.8 onvifd calibrates pan/tilt once per boot, not the vendor app (C below).

Build normally (`build.sh`), stage, `sd_boot.py testboot --from-sd` with the serial console
(`maintboot` style console, so a shell is offered). Nothing is written to flash.

**A. Serial boot log** (compare with `sdimage/logs/boot-20261128-184729.log`). Read the kernel lines
in the serial log of this boot: `dmesg` is only a fallback (its ring buffer can have dropped the
first lines by the time a shell is up, e.g. after the `mmc0: sdhci:` register dumps).

| Where | Expected now | Before |
|---|---|---|
| right after `Run /sbin/init` | `[sd] raw flash interface hidden: /proc/flash/regop/spinor` and `... /proc/flash/regop/spinor.data`, then the `[sd] cctv-sd v0.8: ...` line (`v0.7` in the image this section was written for) | - |
| any `WARNING: raw flash interface NOT hidden` | must not appear | - |
| `[sd] /etc/init.d/S00devs start` | no `mknod: ... File exists` lines | 4 lines (console, ttyAMA0, ttyAMA1, null) |
| any `/etc/init.d/S..: not found` or `Permission denied` | must not appear (an init script that cannot be started) | - |
| `[sd] /etc/init.d/S04gpio start` | `[sd] gpio: Wi-Fi power (GPIO 4)`, `[sd] gpio: wlan0 MAC from the U-Boot environment: <the camera's MAC>`, the `wlan0 Link encap:Ethernet HWaddr <same MAC>` block, `[sd] gpio: speaker (17), button input (16), IR LED (20), IR-cut (23, 24), LEDs (19, 21)`; about 4 s in all, as before | `wlan is set! MAC=...`, `enable speaker` ... `enable indicator blue` |
| same | **no** `write error: Operation not permitted` | 1 line (the refused write to GPIO 16) |
| `[sd] /etc/init.d/S97media start` | `load xm_common.ko OK!` then directly `load xm_vgs.ko OK!`; `load xm_vo.ko OK!` then `load xm_cipher.ko OK!` then `load xm_acomm.ko OK!`; then `gpio driver installed!`, the stepper lines, `enable_sensor: 0x0` | 4 `xm_pm` lines, 14 `xm_fb` lines, `load xm_otp.ko OK!` |
| kernel part, before `RAMDISK: ...` | `cfg80211: Loading compiled-in X.509 certificates for regulatory database`, `cfg80211: Loaded X.509 cert 'sforshee: 00b28ddf47aef9cea7'`, `platform regulatory.0: Direct firmware load for regulatory.db failed with error -2`, `cfg80211: failed to load regulatory.db` - **unchanged and expected**, see 7.1 | same |

**B. Shell commands** (serial root shell), expected output:

```sh
ls -l /proc/flash/regop/            # spinor and spinor.data are character devices "1,   3" (the /dev/null node)
grep -c regop /proc/mounts          # 2
wc -c < /proc/flash/regop/spinor    # 0
cat /proc/mtd                       # the 8 partitions, as before (MTD access is not affected)
lsmod | grep -c '^xm_'              # 22  (before: 23 = these 22 + xm_otp; xm_pm / xm_fb never loaded)
lsmod | grep -E '^xm_(otp|pm|fb) '  # nothing
ls /dev/otp /proc/umap/otp          # "No such file or directory" twice
cat /proc/sys/kernel/hotplug        # /sbin/mdev
grep -c ' /dev/pts devpts ' /proc/mounts   # 1
ls -ld /dev/pts /dev/snd /var/lock /var/log /var/run          # all five exist
ls -l /dev/console /dev/ttyAMA0 /dev/ttyAMA1 /dev/ttyS000 /dev/null
                                    # c 5,1 / c 204,64 / c 204,65 / c 204,64 / c 1,3
ls -l /etc/init.d/S00devs /etc/init.d/S01udev /etc/init.d/S04gpio; head -qn 1 /etc/init.d/S0[014]*
                                    # -rwxr-xr-x each; "#!/bin/sh" each
fw_printenv | grep wlan_mac; cat /sys/class/net/wlan0/address  # the same MAC (sysfs prints lower case)
ls /sys/class/gpio                  # export, unexport, gpiochip*, and gpio16 gpio19 gpio21 (exported by onvifd)
cat /sys/class/gpio/gpio16/direction   # in
cat /etc/hostname /etc/hosts        # cctv / 127.0.0.1 localhost / 127.0.1.1 cctv
hostname                            # the camera name (cctv-xxxx), set later by S99network / onvifd
ls -l /etc/mtab; head -n 2 /etc/mtab   # -> /proc/mounts; live mount lines
df -h /mnt/persist; mount | head -n 3  # work as before
ls -la /lib/firmware                # LICENSE.wireless-regdb (880), regulatory.db (4896), regulatory.db.p7s (1182); no rtlwifi
sha256sum /lib/firmware/regulatory.db  # 0a4abd7ae20d07bb70642937ccb2293a72a6504730eea45a698882599f586368
ls /etc/motd /etc/fs-version /lib/libc.so.1 /lib/libgcc_s.so /lib/firmware/rtlwifi   # 5x "No such file"
dmesg | grep -i -E 'regulatory|firmware'
    # exactly 3 lines: "Loading compiled-in X.509 certificates for regulatory database",
    # "Direct firmware load for regulatory.db failed with error -2", "failed to load regulatory.db";
    # no request for any other firmware file (fewer lines only if the ring buffer dropped them:
    # then use the serial log, A above)
```

**C. Function checks (all must be unchanged):**
- Wi-Fi joins the home network (`[sd] net: ...` lines on the console and in `/tmp/net.log`,
  `/api/debug` `router_ping` answers), same MAC, same name `cctv-xxxx.local` (it is derived from
  the MAC).
- RTSP `/live/profile.0` and `/live/HD` play, with audio; ONVIF PTZ moves (`motor.ko`); the end-stop
  calibration runs at start (in v0.8 onvifd's, once per boot: V08_RAMTEST.md A1.11 and A3; the vendor
  app's own only with `ptz_calibrate=app`).
- AI events: walk in front of the camera, `grep EVENT /var/log/main/current` shows
  `EVENT - HumanDetection` (and onvifd's event list on the web page).
- `/var/log/main/current`: no new error lines compared with a previous boot (first ~200 lines);
  `grep -i -E 'otp|efuse|umap' /var/log/main/current` gives nothing new.
- Night / IR: cover the lens for a minute: IR-cut click, IR LEDs on (the app writes "6 1" to the
  motor driver; GPIO 20, 23, 24 start low as before).
- Button: a short press gives `reset button pressed` in `/var/log/onvifd/current`; the blue light
  follows the "Status light" setting.
- `/api/debug`: `firmware`, `router_ping` as before; `watchdog` armed on flash boots (not in
  maintenance boots, as before).
- `reboot` from the shell: the camera comes back (the shutdown `umount -a -r` also drops the two
  bind mounts).
- Debug only: `umount /proc/flash/regop/spinor.data /proc/flash/regop/spinor` brings the raw files
  back until the next boot (root can always undo #1; it is a guard against scripts and mistakes).

When all of A-C hold: `rm sdimage/regdb/RAM-TEST-PENDING` and apply the documentation diffs of
section 1 (v0.8: once `sdimage/V08_RAMTEST.md` has passed, its step F3 does both).

## 3. Risks and rollback

**Fastest way back** (nothing to rebuild): flash the image without these changes,
`sdimage/release/v0.7/rootfs.sq` (sha256 `cf85eba26a22...`, the `out/rootfs.sq` of 18:27 that
Appendix B compares against). **A hotfix build without these changes** while their RAM test is
pending: `wsl -d Ubuntu-24.04 -- bash /mnt/c/cctv-1/sdimage/regdb/build_without_step1.sh [OUT_DIR]`
(default `~/cctv-sdimage-nostep1/out`): it applies the full rollback below to a shadow copy of the
inputs and builds that, with every other component's current files; the live tree, `sdimage/out`
and `~/cctv-sdimage` stay untouched. The RAM test itself writes nothing to flash.

Every recipe below is built and checked by `tests/rollback/run.sh` (the shell functions there are
the exact edits): it applies the recipe to a shadow copy, runs build.sh, and compares the
rolled-back paths with `release/v0.7/rootfs.sq` and the rest with the live overlay.

| Item | Risk | Evidence / mitigation | Rollback (tested recipe name) |
|---|---|---|---|
| everything | - | - | **full**: from `C:\cctv-1`: `patch -R -p1 < sdimage/regdb/owned-files-applied.diff`, then delete the 7 new overlay files `sdimage/overlay/etc/init.d/{S00devs,S01udev,S04gpio}`, `sdimage/overlay/etc/{hostname,hosts,group,mdev.conf}`. The owned files are then byte-identical to the 19:05 copies (`4736bf05...` build.sh, `4e30b014...` rcS, `97025db6...` S97media, `c4bd88cc...` S08mdev); `build_without_step1.sh` does this in a copy |
| 7: `S04gpio` (hardware-critical: no Wi-Fi without GPIO 4 + MAC) | Real sysfs/GPIO behaving differently from the emulation | Same writes in the same order with the same values and waits as stock (dry run, 12 scenarios, 22 mutation tests; ours are started as rcS starts them, so the `#!` line and the x bit are exercised; the stock run reproduces the real boot log's EPERM). The only removed write was refused by the kernel. RAM test before flashing | **7**: delete `overlay/etc/init.d/S04gpio` and take `S04gpio` out of `for s in S00devs S01udev S04gpio; do` in build.sh: the stock S04gpio from the stock rootfs is used again. (Copying the stock file into the overlay instead would trip that check.) The same for `S00devs` / `S01udev` |
| 7: `S00devs`, `S01udev` | none found | identical effects; positions unchanged (not folded, see 8) | as above |
| 2: `xm_otp` not loaded | The app or a module needing OTP data at run time | No exports, no importer, `depends=xm_osal` only; no `/dev/otp`, `/proc/umap`, `/dev/%s` or OTP API string in the app or `enable_sensor` ("otp" there is only the SDK's module-name table); `xm_common` maps the efuse registers itself and loads before `xm_otp` anyway. Unused = inferred | add `xm_otp` back after `xm_cipher_drv` in the module list of `S97media` (the dry run's "keep-xm_otp" mutation shows that list) |
| 3: `xm_pm`, `xm_fb` | none (they never loaded) | "Unknown symbol" at every boot, stock included | re-add them to the list (`xm_pm` after `xm_common`, `xm_fb` after `xm_vo`) |
| 1: regop hidden | none known | nothing on the camera or in `tools/` uses it; U-Boot does not run Linux | **1**: delete the block in `rcS` (the comment `# Hide the flash controller's raw command interface ...` down to its `done`); or `umount` at run time |
| 4: removed files | a program needing them | readelf + strings over rootfs, app, data (current and stock): no NEEDED `libc.so.1`, no `libgcc_s.so` / `rtl8192cufw` / `rtlwifi` string, kernel has no rtl8192cu driver | **4**: in build.sh's second removal list, delete `lib/firmware/rtlwifi/rtl8192cufw_TMSC.bin lib/libgcc_s.so lib/libc.so.1` (the line becomes `for f in \`), and delete the `if [ -d "$R/lib/firmware/rtlwifi" ]; then rmdir ...` line. **Not** the whole loop: it also handles `/etc/mtab`, whose `ln -s` then fails on the stock file (and the `rmdir` of the then non-empty folder fails first) |
| 5: `motd`, `fs-version`, `run/.keep` | a program reading them | none names them | **5files**: delete `etc/motd`, `etc/fs-version` and `run/.keep` from that list (it then reads `etc/mtab; do`) |
| 5: `/etc/mtab` link | a program writing `/etc/mtab` | BusyBox reads `/proc/mounts`; uClibc only falls back to `/etc/mtab` | **5mtab**: delete `etc/mtab` from that list and the three lines after the rmdir line (the `# BusyBox reads /proc/mounts ...` comment, `ln -s /proc/mounts "$R/etc/mtab"` and its echo) |
| 5: `/etc` hostname / hosts / group | the app using its ODM host name | its only "LivingStyle" string is its RTSP session name; it resolves `localhost` (kept) through getaddrinfo / gethostbyname | **5etc**: delete `overlay/etc/{hostname,hosts,group}` (the stock files come back). **Keep `overlay/etc/mdev.conf`**: it must stay empty (the stock one runs the SD-card formatter), and build.sh stops with `ERROR: /etc/mdev.conf must be empty` without it |
| 8: regdb | none (never read at run time on this kernel) | see 7.1 | **8**: delete the regdb block in build.sh (from `echo "== wireless regulatory database ...` to its `echo "   + /lib/firmware/...` line) and add `rmdir --ignore-fail-on-non-empty "$R/lib/firmware"` after the rtlwifi `rmdir` line (the folder is then empty, unless #4 was rolled back too). Saves about 4 KB packed |
| process: the live tree now builds with these changes | an unrelated rebuild flashed without this RAM test | the build NOTE above; `build_without_step1.sh`; the RAM test is the gate anyway (a RAM boot without Wi-Fi is fixed by a power cycle) | delete `regdb/RAM-TEST-PENDING` only after section 2 |

Before the review, this table gave two recipes that do not build: #4 "delete the second removal
loop" (`rmdir: ... rtlwifi: Directory not empty`, then the `ln -s` over the stock `/etc/mtab`) and #5
"delete the overlay copies" (`ERROR: /etc/mdev.conf must be empty`). Both failed safe; both were
reproduced and are replaced by the tested recipes above.

## 4. Sizes and SHA-256

Image (xz, 64 KiB blocks, build.sh options). This component's own effect, measured by
`tests/rollback/run.sh` on two builds of today's tree that differ only in this component (full
rollback vs as is): squashfs bytes used **1,656,194 -> 1,651,206 (-4,988)**; padded `rootfs.sq`
1,658,880 -> 1,654,784 (-4,096). The live tree today builds to 1,654,784 bytes: 442,368 bytes left
of the 2 MiB window. (Before the review, measured the same way on the 19:05 inputs:
1,650,138 -> 1,645,102, -5,036.)

| Group | Bytes | Packed alone |
|---|---|---|
| removed: rtl8192cufw_TMSC.bin, libgcc_s.so, motd, mtab, fs-version, run/.keep (+ the libc.so.1 link) | 17,203 | about 9.2 KB |
| added: regulatory.db, regulatory.db.p7s, LICENSE.wireless-regdb | 6,958 | about 4.0 KB |
| our scripts + /etc files (rcS 1,439, S00devs 611, S01udev 801, S04gpio 2,432, S08mdev 540, S97media 2,235, hostname 5, hosts 35, group 10, mdev.conf 0) | 8,108 (before: 7,340) | 3,988 B (before: 3,095 B; a squashfs of just these files, build.sh options) |

| Artifact | Bytes | SHA-256 |
|---|---|---|
| `overlay/etc/init.d/rcS` | 1,439 | `cb70ba81972a4f3a6710cd2cc2e6ea31386262c3bc0e8303d6fdb6527bf5add7` |
| `overlay/etc/init.d/S00devs` | 611 | `2d1c584925aa25de4a2aaf2a097408ea22ea9cabfae80ac73e30b7e0ecbd1b80` |
| `overlay/etc/init.d/S01udev` | 801 | `9a96edc772eeb10810e968ba6ddd0e5574ed013ec0545458d51d7cf1b6a3cfed` |
| `overlay/etc/init.d/S04gpio` | 2,432 | `029143a5945656bd88acfc8c4ad0ebe023488093425d8f5f85da2194e589fe8c` |
| `overlay/etc/init.d/S08mdev` | 540 | `aab72f731f495e23623de9e52a7ddf5b8eea3253bd250c2b02a4ef33114c9d76` |
| `overlay/etc/init.d/S97media` | 2,235 | `f42b1537a5dfa133c3cb4a79264bdfbf63ff436951c7eb704eba5de9b7a82775` |
| `overlay/etc/hostname` | 5 | `8f4b01685fdc99ed8df77e428275a764134fc5a3d7a4f0acad9b4bbe4c0d41f7` |
| `overlay/etc/hosts` | 35 | `87d3142446e10af5baa0455e72f2d49e0007bc8dd51f73bb4fcbc6d0a5624fec` |
| `overlay/etc/group` | 10 | `7a696fcfba89a55a6d73fa1a03c7f071fad2141340027b17a25db249e26b9be8` |
| `overlay/etc/mdev.conf` | 0 | `e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855` |
| `regdb/regulatory.db` | 4,896 | `0a4abd7ae20d07bb70642937ccb2293a72a6504730eea45a698882599f586368` |
| `regdb/regulatory.db.p7s` | 1,182 | `bcd81aed039ea6b9b6f3726fbf26911a0caf4a5d894210e0fa2effb384d6b326` |
| `regdb/LICENSE.wireless-regdb` | 880 | `678b0df753c86198fc496d1f1033429bbd57f101472132ee7eaaf9f5e0a7fae1` |
| `wireless-regdb-2023.09.01.tar.xz` (input, pinned; not stored) | 27,676 | `26d4c2a727cc59239b84735aad856b7c7d0b04e30aa5c235c4f7f47f5f053491` |

There is no compiled ARM binary in this component: the artifacts are shell scripts (run by the
image's BusyBox 1.38.0 ash) and data files.

## 5. Licences

| What | Licence (SPDX) | Shipped in the image | Obligations and how they are met |
|---|---|---|---|
| `rcS`, `S00devs`, `S01udev`, `S08mdev`, `S97media`, `/etc` hostname / hosts / group / mdev.conf | `LicenseRef-cctv-sd-own-work` (the project's own files; the repo states no licence yet - the owner picks one, as for the other overlay files) | yes | none |
| `S04gpio` | `LicenseRef-cctv-sd-own-work`, except about 12 lines kept verbatim from the stock `S04gpio` (vendor script, no licence stated: `NOASSERTION` for those lines): the MAC pipeline `mac=$(fw_printenv \| grep wlan_mac \| awk -F '=' '{print $2}')`, `check_wlan_mac $mac`, `modify_mac=$?`, the `wifi8188` if/else, `ifconfig wlan0 $wifi8188`, `ifconfig wlan0`, and the names `check_wlan_mac`, `modify_mac`, `wifi8188` | yes | kept on purpose, for behavioural equivalence (word splitting of an empty, blank or doubled `wlan_mac`); these are the plain command sequence the hardware needs. The other lines are new text that reuses hardware facts (GPIO numbers, values, order, delays) |
| `regulatory.db`, `regulatory.db.p7s` (wireless-regdb 2023.09.01) | `ISC` | yes, `/lib/firmware` | ISC: the copyright and permission notice must appear in all copies -> `/lib/firmware/LICENSE.wireless-regdb` in the image, `regdb/LICENSE.wireless-regdb` in the repo. Permissive: no source obligation (its source `db.txt` is in the pinned tarball) |
| `sforshee.x509.pem`, `sforshee-pgp-key.asc` | public keys (no licence needed) | no | used only to verify |
| `build_regdb.sh`, `build_without_step1.sh`, `regdb_check.py`, `tests/*` | `LicenseRef-cctv-sd-own-work` | no | - |
| removed: `rtl8192cufw_TMSC.bin` | Realtek redistributable firmware (closed) | not any more | one closed blob fewer, whose licence text the stock image never carried |

Stock GPL / LGPL binaries that remain in the image (wpa_supplicant with wolfSSL, iwconfig,
fw_printenv, uClibc-ng, libgcc_s) are unchanged by this component; their vendor-side source
obligations are what `GPL_SOURCE_REQUEST.md` asks Swann for (items listed from STOCK_AUDIT.md step 4).

## 6. What was verified, and how

| Claim | How | Status |
|---|---|---|
| regop paths are `/proc/flash/regop/spinor` and `spinor.data` | kernel Image strings `flash/regop/%s`, `flash/regop/%s.data`, `mtd-regop: Create %s register operation interface`; boot log `Create spinor register operation interface` (only spinor) | verified |
| a `/dev/null` bind over the regop files hides them; `rcS` does it before any S-script; no folder = nothing, no `/dev/null` = warning | dry run (rcS started as init starts it, by exec through its `#!` line; fake procfs files, real bind mounts in a user namespace; 3 mutations caught: no bind, hiding after the S-scripts, `#!/bin/bash`) + a bind over a **real** procfs file on WSL's kernel 6.6 (reads 0 bytes, swallows writes, umount undoes it) | verified offline; on 5.10: RAM test |
| `/dev` is the kernel's devtmpfs at rcS time (so `/dev/null` exists) | boot log `devtmpfs: mounted` + the stock `mknod ... File exists` lines; BusyBox 1.38 `mount -a` skips fstab's `tmpfs /dev` because something is mounted there (mount.c, `find_mount_point`) | verified (log + source) |
| S97media = vendor loader order minus xm_pm, xm_fb, xm_otp; MMZ args `anonymous,0,0x3c300000,61M`; the sensor step once, after the last module; names only modules it loads | dry run (S97media started with `$i start`) against `insert_ko` / `insert_audio` of the stock `modules/load`; enable_sensor's diffs B (passes) and A (flagged unless intended); 10 mutations caught (xm_vo / xm_h264e dropped, xm_otp kept, MMZ size, a comment naming xm_otp, sensor step before motor / dropped / in the background / from the wrong folder, `#!/bin/bash`) | verified |
| xm_otp unused | symbol tables, `depends=`, strings of app / enable_sensor / modules | inferred (RAM test) |
| nothing needs `libc.so.1`, `libgcc_s.so`, `rtl8192cufw_TMSC.bin`, `motd`, `fs-version`, `run/.keep`, `/etc/mtab` (as a file) | readelf (NEEDED, interpreter) + strings over every ELF and text file of rootfs, app and data, current and stock; kernel strings (no rtl8192cu / rtlwifi); BusyBox config (`FEATURE_MTAB_SUPPORT` off) and strings; uClibc's statvfs opens `/proc/mounts` first | verified (static) |
| S00devs / S01udev / S04gpio: same effective actions as stock, and they start the way rcS starts them | `tests/initscripts/run.sh`: the image's ARM BusyBox under qemu in `unshare -rmpf`, fake `/sys/class/gpio` with gpiolib-sysfs semantics, fake `/dev` (devtmpfs-like and empty), stubs; ours started with `$i start` (the kernel reads their `#!` line and x bit; `sh_wrapper.sh` adds the trace prelude), stdin a terminal like rcS's console, so a command started in the background is seen (`NOTTY`); 6 U-Boot environments; every run's trace replays to its final tree; 22 mutations all caught (power value, LED order, MAC step, quoting, waits, button write, devmem, device numbers, hotplug, devpts, /var/run, `#!/bin/bash` in S04gpio and S01udev, S04gpio not executable, `mdev -s &`, `ifconfig wlan0 ... &`, `sleep 1 &`) | verified offline; hardware: RAM test |
| scripts can be started on the camera and parse | `tests/image/run.sh` on the built image: `scripts_check.py` (every script run as a program: its `#!` interpreter exists in the image and is executable, the script is executable, no CR; every init script has a `#!` line; a sourced file such as `/root/.profile` only the CR rule; its self-test flags 12 broken variants and passes the good one; on `release/v0.7/rootfs.sq` it flags the stock `S04gpio`, which has no `#!` line), then `sh -n` with the image's BusyBox on every shell script (20) | verified: 20 scripts run as programs + 1 sourced, 0 problems |
| image content and listing | `tests/image/run.sh`: real `build.sh` with `OUT`/`WORK` in scratch, compare.py entry by entry vs `out/rootfs.sq`; the build NOTE present while `RAM-TEST-PENDING` exists | verified |
| every rollback recipe of section 3 builds and gives what it promises | `tests/rollback/run.sh`: each recipe on a shadow copy (HOME, WORK, OUT in scratch), built with the real build.sh, rolled-back paths compared with `release/v0.7/rootfs.sq` | verified |
| regdb authenticity | SHA-256 pinned; GPG signature by Seth Forshee's signing subkey `909EDFAB...F431C9` (key from kernel.org pgpkeys, primary `2ABCA749...2DB9F73A`); tamper -> BADSIG | verified |
| the camera's kernel would accept the regdb signature | the kernel Image (decompressed from `dump/sd/kernel.bin` by `regdb_check.py`) embeds sforshee's certificate byte-identical to the release's `sforshee.x509.pem`; openssl verifies the p7s with that key alone; kernel PKCS#7 rules (pkcs7-data, versions, signer, sha256 + RSA built in, signingTime in validity) and `valid_regdb()` reimplemented and passing; broken variants rejected | verified offline; **cannot be observed on the camera without a reload** (7.1) |

Not verified: anything on the hardware; the vendor kernel's cfg80211 being unmodified upstream
code (only its strings and symbols were compared). The dry run emulates sysfs, so a kernel that
behaved differently from upstream gpiolib-sysfs would only show on the camera.

## 7. Findings that change the plan

### 7.1 regulatory.db is never read at run time on this kernel

1. **The boot-time request comes before the root filesystem exists.** cfg80211 asks for
   `regulatory.db` from a `late_initcall`, while the kernel is still copying the initrd: in every
   boot log, `Direct firmware load for regulatory.db failed with error -2` is printed in the middle
   of `RAMDISK: squashfs filesystem found ...` and before `VFS: Mounted root`. No file in the rootfs
   can be found at that moment.
2. **The kernel never asks again.** Upstream 5.10.130 `net/wireless/reg.c`: on that failure
   `regdb_fw_cb()` stores `regdb = ERR_PTR(-ENODATA)`, and `query_regdb_file()` returns that error
   for every later hint without requesting the file again. Only `reg_reload_regdb()` reads it again;
   it is reached through `NL80211_CMD_RELOAD_REGDB` (command 126; `iw reg reload`). The kernel has
   `nl80211_reload_regdb` (kallsyms), but nothing in the image sends that command.
3. **"loaded regulatory.db" is not a success message**: it is the start of the failure message
   `loaded regulatory.db is malformed or signature is missing/invalid`. On success this kernel
   prints nothing. So the RAM-test idea "loaded vs failed" cannot work; `failed to load regulatory.db`
   at boot stays, with or without the file.
4. **Newer databases would be rejected.** From wireless-regdb 2024.01.23 on, `regulatory.db.p7s` is
   signed by the new maintainer's key (CN=wens). This 5.10.130 kernel embeds only sforshee's
   certificate (boot log: one `Loaded X.509 cert`; wens's DER is not in the Image). Hence the pin to
   **2023.09.01**, the last sforshee-signed release (4,896-byte database, 174 countries). Do not
   "update" it without checking the signer.

So #8 as shipped is inert: harmless, licence-clean, about 4 KB packed. To make it do anything, a
reload step is needed after boot (a ~100-line static netlink tool, or a static `iw`; not part of
this component). What a reload would change: the world rules come from the database (its "00"
rules, printed by `regdb_check.py`, equal the built-in `world_regdom` of upstream 5.10.130 rule for
rule at 2.4, 5 and 60 GHz; the database only adds a 755-928 MHz rule), and country hints from the
access point's beacons would be answered from it instead of timing out. The Realtek driver uses its own
channel plans and has "country IE slave" options of its own (its module parameters), so the gain is
small (inferred), while it changes Wi-Fi behaviour that cannot be tested offline. Recommendation:
keep the files, do not add a reload to the boot path of a live fall monitor; or drop the regdb block
in `build.sh` if every KB counts (recipe 8, section 3).

### 7.2 GPIO 16 and "never write to the input pin"

The stock script did `export 16`, `direction = in`, `value = 0`, `unexport 16`. The value write is
refused by the kernel (EPERM, the `write error: Operation not permitted` line at every boot) and is
dropped: nothing writes a value to GPIO 16 any more. The direction write `in` is kept: it runs
before `gpio_driver.ko` exists (S04 < S97, so no vendor IRQ is on the pin yet), it was already in
stock, and onvifd's `button_init()` relies on it (`gpio_min.c`: "a pin that already is an input is
not written at all ... (S04gpio)"), so onvifd never has to change the direction under the vendor IRQ.

## 8. Design notes

- **Not folded.** `S00devs` and `S01udev` stay separate scripts at their stock positions, overriding
  the stock files. Folding `S01udev` into `S08mdev` would move `mdev -s`, the hotplug helper and the
  `/var` folders behind `S02fs_config`, `S03accounts` and `S04gpio` (fw_printenv's `/dev/mtd1`,
  the config partition's `/dev/mtdblock7`): safe today only because the kernel's devtmpfs already
  holds those nodes. Keeping the positions keeps every ordering guarantee independent of that.
  `S08mdev` is unchanged except a comment; its second `mdev -s` and its devpts check stay as a
  safety net. `S04gpio` stays at S04, before `S97media`.
- `S00devs` creates a node only if the name does not exist: the same result as stock (whose mknod
  failed with EEXIST for the four nodes devtmpfs already has), without the four error lines.
- `S04gpio` keeps the stock MAC pipeline and word splitting verbatim (`fw_printenv | grep wlan_mac |
  awk -F '=' '{print $2}'`, unquoted `$mac` / `$wifi8188`), so an empty, blank, missing or doubled
  `wlan_mac` behaves exactly as before (all tested). It uses the plain `fw_printenv` interface, so a
  compatible static reader can replace the vendor binary. Every command runs in the foreground, as
  in stock (tested: a `&` anywhere in the three scripts is caught).
- `rcS` hides every regular file in `/proc/flash/regop/` (on this kernel exactly `spinor` and
  `spinor.data`; a later kernel's `spinand` / `nand` files would be covered too).
- `S97media` names the vendor modules it does not load without their `xm_` prefix ("otp", "pm",
  "fb"), so a tool that collects module names from the file never asks for their `.ko` files.
- `/etc/mtab` is a link to `/proc/mounts` rather than gone: BusyBox reads `/proc/mounts` anyway,
  and uClibc's `statvfs` falls back to `/etc/mtab` only if `/proc/mounts` cannot be opened; a link
  can never be stale.
- `build.sh` deletes only `$WORK/root` (it used to delete `$WORK`), so a mistyped `WORK=` cannot
  remove a whole folder; `OUT` and `WORK` must be absolute; it prints a line when they are not the
  defaults. It also checks the regdb files against `regdb/SHA256SUMS` before installing them.

## Appendix A: diffs of the owned files (already applied)

Against the versions in the tree when this work started (snapshot 2026-11-28 19:05; sha256
`4736bf05...` build.sh, `4e30b014...` rcS, `97025db6...` S97media, `c4bd88cc...` S08mdev; they were
re-checked unchanged right before the install). `regdb/owned-files-applied.diff` holds the same
text; it was regenerated after the review fixes and checked both ways (`patch -p1` turns the
snapshot into the live files, `patch -R -p1` turns them back). New files (S00devs, S01udev,
S04gpio, hostname, hosts, group, mdev.conf) are listed in section 4.

v0.8: the text below is the delivered diff. Since 2026-11-29 the file's build.sh part is made against the
integrated v0.8 `build.sh` instead (its regdb hunks are the same lines; hunk 4 ends on kmod's block, which
follows it now, and the NOTE names `sdimage/V08_RAMTEST.md`), so `patch -R -p1` of the file - the full
rollback - applies to the v0.8 tree without fuzz. Its rcS, S97media and S08mdev parts are unchanged.

```diff
--- a/sdimage/build.sh
+++ b/sdimage/build.sh
@@ -2,16 +2,22 @@
 # Build the cctv-sd SD-boot image: stock rootfs + overlay, cloud/backdoor parts removed.
 # Run inside WSL:   bash /mnt/c/cctv-1/sdimage/build.sh
 # Output:           /mnt/c/cctv-1/sdimage/out/{zImage,rootfs.sq,SHA256SUMS}
+# Test builds:      OUT=<dir> WORK=<dir> bash /mnt/c/cctv-1/sdimage/build.sh
+#                   (both default to the paths above / below; only WORK/root is ever deleted)
 set -euo pipefail
 
 HERE=/mnt/c/cctv-1/sdimage
 STOCK=/mnt/c/cctv-1/dump/sd
-WORK="$HOME/cctv-sdimage"          # native ext4 keeps symlinks/modes intact
-OUT="$HERE/out"
+WORK="${WORK:-$HOME/cctv-sdimage}" # native ext4 keeps symlinks/modes intact
+OUT="${OUT:-$HERE/out}"
 R="$WORK/root"
 MAX_INITRD=$((0x200000))           # stock bootarg_initrd_size (2 MiB)
 
-rm -rf "$WORK"; mkdir -p "$WORK" "$OUT"
+for d in "$WORK" "$OUT"; do
+    case "$d" in /?*) ;; *) echo "ERROR: WORK and OUT must be absolute paths (got '$d')"; exit 1 ;; esac
+done
+[ "$OUT" = "$HERE/out" ] && [ "$WORK" = "$HOME/cctv-sdimage" ] || echo "== test build: OUT=$OUT WORK=$WORK"
+rm -rf "$R"; mkdir -p "$WORK" "$OUT"
 unsquashfs -q -no-xattrs -d "$R" "$STOCK/rootfs.bin" >/dev/null
 
 echo "== removing"
@@ -25,6 +31,20 @@
     if [ -e "$R/$f" ] || [ -L "$R/$f" ]; then rm -f "$R/$f"; echo "   - /$f"; fi
 done
 for f in "$R"/root/*.sh; do [ -e "$f" ] && rm -f "$f" && echo "   - /root/$(basename "$f")"; done
+# dead stock files (STOCK_AUDIT.md step 1 #4 + #5): firmware for a Wi-Fi chip this camera does not
+# have (rtl8192cu; nothing asks for it: the built-in 8188fu driver carries its own), a linker
+# script and a C library name that nothing loads (readelf over rootfs, app and data: no NEEDED
+# libc.so.1 and no libgcc_s.so, no such string either), the vendor banner (no login shows it), a
+# stale static mount table, the vendor rootfs version tag and a placeholder under the /run tmpfs
+# (no program or script names any of them)
+for f in lib/firmware/rtlwifi/rtl8192cufw_TMSC.bin lib/libgcc_s.so lib/libc.so.1 \
+         etc/motd etc/mtab etc/fs-version run/.keep; do
+    if [ -e "$R/$f" ] || [ -L "$R/$f" ]; then rm -f "$R/$f"; echo "   - /$f"; fi
+done
+if [ -d "$R/lib/firmware/rtlwifi" ]; then rmdir "$R/lib/firmware/rtlwifi"; echo "   - /lib/firmware/rtlwifi/"; fi
+# BusyBox reads /proc/mounts itself; uClibc falls back to /etc/mtab only when /proc/mounts fails
+ln -s /proc/mounts "$R/etc/mtab"
+echo "   ~ /etc/mtab -> /proc/mounts"
 # BusyBox: replace the vendor's dynamic 1.27.2 with our static 1.38.0 (no network
 # servers or logins compiled in). Old applet links are removed, new ones generated
 # from the binary's own list; `route` is deliberately not linked (scripts call
@@ -62,8 +82,6 @@
 # the vendor app's C++ runtime now lives in the app partition (/mnt/app/lib)
 rm -f "$R"/lib/libstdc++.so* "$R"/lib/libthread_db* "$R/linuxrc"
 echo "   - /lib/libstdc++*, /lib/libthread_db*, /linuxrc (moved / not needed)"
-: > "$R/etc/mdev.conf"             # no SD hotplug handler: the stock one formats cards
-echo "   - /etc/mdev.conf rule (SD-card auto-format handler)"
 mkdir -p "$R/mnt/persist"
 
 echo "== overlay"
@@ -77,6 +95,21 @@
           "$R/usr/sbin/cctv-factory-reset" "$R/usr/sbin/cctv-ssh-confirm"
 chmod 644 "$R/etc/inittab" "$R/etc/sd-image-version" "$R/etc/profile"
 chmod 600 "$R/etc/shadow"
+chmod 644 "$R/etc/hostname" "$R/etc/hosts" "$R/etc/group" "$R/etc/mdev.conf"
+# no SD hotplug handler: the stock mdev rule ran a script that re-partitions and formats cards,
+# so the overlay ships an empty /etc/mdev.conf (no rules)
+[ -f "$R/etc/mdev.conf" ] && [ ! -s "$R/etc/mdev.conf" ] || { echo "ERROR: /etc/mdev.conf must be empty"; exit 1; }
+# the overlay's own S00devs / S01udev / S04gpio replace the stock ones (same names)
+for s in S00devs S01udev S04gpio; do
+    grep -q '^# cctv-sd' "$R/etc/init.d/$s" || { echo "ERROR: /etc/init.d/$s is still the stock script"; exit 1; }
+done
+
+echo "== wireless regulatory database (byte-exact copy; fetched and verified by regdb/build_regdb.sh)"
+( cd "$HERE/regdb" && sha256sum --quiet -c SHA256SUMS ) || { echo "ERROR: regdb/ does not match regdb/SHA256SUMS"; exit 1; }
+install -d "$R/lib/firmware"
+install -m 644 "$HERE/regdb/regulatory.db" "$HERE/regdb/regulatory.db.p7s" "$HERE/regdb/LICENSE.wireless-regdb" \
+        "$R/lib/firmware/"
+echo "   + /lib/firmware/{regulatory.db,regulatory.db.p7s,LICENSE.wireless-regdb} ($(sed -n 1p "$HERE/regdb/build-info.txt" | cut -d' ' -f1-2), ISC)"
 
 echo "== video watermark (byte-exact copy; made with tools/make_logo.py)"
 install -d "$R/etc/cctv"
@@ -126,3 +159,10 @@
 ( cd "$OUT" && sha256sum zImage rootfs.sq > SHA256SUMS )
 echo "== done: rootfs.sq $size bytes (limit $MAX_INITRD)"
 cat "$OUT/SHA256SUMS"
+# reminder while the rootfs step-1 changes (S00devs / S01udev / S04gpio, rcS, S97media, /etc files,
+# regdb) have not passed their RAM test on the camera yet; the marker file goes once they have
+if [ -e "$HERE/regdb/RAM-TEST-PENDING" ]; then
+    echo "== NOTE: this image contains the rootfs step-1 changes, NOT yet RAM-tested on the camera:"
+    echo "   RAM-test it (sdimage/regdb/INTEGRATION.md section 2) before any flash. Without these changes:"
+    echo "   sdimage/release/v0.7/rootfs.sq. Delete sdimage/regdb/RAM-TEST-PENDING once the test passed."
+fi
--- a/sdimage/overlay/etc/init.d/rcS
+++ b/sdimage/overlay/etc/init.d/rcS
@@ -3,6 +3,21 @@
 # (eFuse programming + Swann cloud agent start-up) are deliberately NOT run.
 export PATH=/bin:/sbin:/usr/bin:/usr/sbin
 
+# Hide the flash controller's raw command interface before anything else runs:
+# /proc/flash/regop/spinor (+ spinor.data) takes raw SPI-NOR commands - read, erase or program
+# any flash address, past the read-only partition flags. Nothing on the camera uses it.
+# /dev/null is bind-mounted over each file there: it reads as empty, writes go nowhere.
+# Linux only: U-Boot (recovery, sd_boot.py flash) never runs Linux, so it is not affected.
+# /dev is the kernel's devtmpfs ("devtmpfs: mounted" before init), so /dev/null exists here.
+for f in /proc/flash/regop/*; do
+    [ -f "$f" ] || continue
+    if [ -c /dev/null ] && mount -o bind /dev/null "$f" && [ -c "$f" ]; then
+        echo "[sd] raw flash interface hidden: $f"
+    else
+        echo "[sd] WARNING: raw flash interface NOT hidden: $f"
+    fi
+done
+
 ifconfig lo up
 echo "[sd] $(cat /etc/sd-image-version)"
 # never stay halted: reboot 10 s after a kernel panic, and treat an oops as a panic
--- a/sdimage/overlay/etc/init.d/S97media
+++ b/sdimage/overlay/etc/init.d/S97media
@@ -1,10 +1,17 @@
 #!/bin/sh
-# cctv-sd: vendor media stack. Same module set, order and parameters as the vendor
-# loader (/mnt/data/modules/load ipro8500rv11al -i -osmem 67, run by the stock
+# cctv-sd: vendor media stack. Same order and parameters as the vendor loader
+# (/mnt/data/modules/load ipro8500rv11al -i -osmem 67, run by the stock
 # /mnt/app/scripts/S97mpp_drivers) - but efuse.sh (irreversible eFuse programming) is
 # not run, and the MMZ window is computed with shell arithmetic: the vendor loader
 # feeds "0x38000000" through awk, and BusyBox >= 1.34 awk no longer parses hex input,
 # which yields a bogus MMZ base (media drivers then fail with "Mmz malloc failed").
+# Not loaded, although the vendor loader has them. They are named here without their SDK
+# prefix on purpose: a check that looks for module names in this file (build_parts.sh's did,
+# comments included) must not ask for their files, which may leave the data partition.
+#  - otp: OTP/eFuse access with a switch that enables OTP programming. It exports nothing,
+#    no module depends on it, and the vendor programs never open its /dev/otp or /proc/umap/otp.
+#  - pm, fb: they failed at every boot (pm needs lsadc, which is never loaded; fb needs a
+#    framebuffer core this kernel does not have), so they never ran.
 
 MEM_START=$((0x38000000))   # DDR base
 MEM_TOTAL=128               # MiB of DDR
@@ -22,8 +29,8 @@
     echo "[sd] media: MMZ $MMZ_START size $MMZ_SIZE"
     insmod xm_osal.ko mmz_allocator=xmedia mmz=anonymous,0,$MMZ_START,$MMZ_SIZE \
       || echo "[sd] media: xm_osal FAILED"
-    for m in xm_common xm_pm xm_vgs xm_region xm_isp xm_vpss xm_vi xm_chnl xm_vedu xm_rc \
-             xm_jpege xm_h264e xm_venc xm_vo xm_fb xm_cipher_drv xm_otp \
+    for m in xm_common xm_vgs xm_region xm_isp xm_vpss xm_vi xm_chnl xm_vedu xm_rc \
+             xm_jpege xm_h264e xm_venc xm_vo xm_cipher_drv \
              xm_acomm xm_aio xm_ao xm_ai xm_aenc xm_adec xm_npu; do
       insmod $m.ko || echo "[sd] media: $m FAILED"
     done
--- a/sdimage/overlay/etc/init.d/S08mdev
+++ b/sdimage/overlay/etc/init.d/S08mdev
@@ -1,7 +1,7 @@
 #!/bin/sh
 # cctv-sd: populate /dev. /etc/mdev.conf is empty in this image, so the stock
 # SD-card handler (which re-partitions and formats cards) never runs.
-# /dev/pts (PTYs for SSH logins): the stock S01udev mounts devpts before us; make
+# /dev/pts (PTYs for SSH logins): S01udev mounts devpts before us; make
 # sure it is there in any case (mdev -s creates /dev/ptmx from /sys).
 
 case "$1" in
```

## Appendix B: file list vs the current `out/rootfs.sq` (unsquashfs -ll, dates ignored)

From `tests/image/run.sh` (reference: `out/rootfs.sq` of 18:27, sha256 `cf85eba2...`, the same file
as `release/v0.7/rootfs.sq`):

| Entry | Change | Why |
|---|---|---|
| `/etc/fs-version` | removed | #5: vendor version tag, nothing reads it |
| `/etc/motd` | removed | #5: vendor banner, nothing shows it (no login; Dropbear built with `DO_MOTD 0`) |
| `/etc/mtab` | file -> link `/proc/mounts` | #5: the static file was stale |
| `/lib/firmware/rtlwifi/`, `.../rtl8192cufw_TMSC.bin` | removed | #4: firmware for a chip this camera does not have |
| `/lib/libc.so.1` | removed | #4: link nothing asks for |
| `/lib/libgcc_s.so` | removed | #4: GNU ld script; only a linker reads it |
| `/run/.keep` | removed | #5: hidden by the /run tmpfs |
| `/lib/firmware/regulatory.db`, `.p7s`, `LICENSE.wireless-regdb` | added | #8 |
| `/etc/hostname`, `/etc/hosts` | content | #5: `cctv`; localhost + cctv, no ODM name |
| `/etc/init.d/rcS`, `S97media`, `S00devs`, `S01udev`, `S04gpio`, `S08mdev` | content | #1, #2/#3, #7 (S08mdev: comment) |
| `/etc/group`, `/etc/mdev.conf` | unchanged bytes | now come from the overlay (same content as before) |
| `/etc/init.d/S81mount_fs`, `S98tuning`, `S99network`, `/usr/sbin/onvifd` | content | **not this component**: the live tree changed after the reference image was built (other workers) |

Entries: 211 in the reference, 207 in the new image.

## Appendix C: review findings and what changed (2026-11-28, after the adversarial review)

| Finding | Verified | Change |
|---|---|---|
| The dry run sourced the scripts, so a wrong `#!` line (e.g. `#!/bin/bash`) or a background `mdev -s &` passed every suite | yes: the old harness passed both broken overlays ("ALL PASSED") | ours are now started as rcS starts them (`$i start`, `sh_wrapper.sh`), rcS as init starts it, S97media too; stdin is a terminal and stubs log `NOTTY` for background commands; 13 new mutations (6 on S00devs / S01udev / S04gpio, 1 on rcS, 6 on S97media); `tests/image/scripts_check.py` checks every script of the built image (interpreter, x bit, CR) with a self-test |
| Rollback for #4 ("delete the second removal loop") does not build | yes (`rmdir: ... Directory not empty`); the #5 `/etc` recipe did not build either (`/etc/mdev.conf must be empty`) | section 3 rewritten; every recipe built and checked by the new `tests/rollback/run.sh`; `build_without_step1.sh` |
| `S97media`'s comment named `xm_otp`, which build_parts.sh's module check (19:05 version) would have required | yes (simulated: `ERROR: S97media loads xm_otp.ko - missing` once xm_otp.ko is gone) | comment names the modules without the `xm_` prefix; the dry run fails if S97media names a module it does not load (mutation "comment-names-xm_otp"); the parts component's 20:44 build_parts.sh ignores comments as well |
| The S97media check failed with enable_sensor's diff B | yes (now `/usr/libexec/cctv/enable_sensor`) | the check accepts ours from any rootfs path S97media names, the vendor tool only from /mnt/app; diffs B and A are checked when they apply; `S12_MEDIA_NO_ENABLE_SENSOR=1` for A |
| Any build now silently contains the RAM-untested changes | yes | the build NOTE while `regdb/RAM-TEST-PENDING` exists (tested), `build_without_step1.sh`, section 0 / 3 |
| RAM-test dmesg expectation said "two lines" | yes: 3 lines match (boot log lines 192, 194, 196) | section 2: 3 lines named, read from the serial log, dmesg only as a fallback |
| Size table total 7,915 should be 7,905 | yes (S08mdev was counted at its old 550 B) | recomputed (8,108 B now, with the longer S97media comment) |
| Licences: no SPDX for own files; S04gpio keeps stock lines verbatim | yes | `LicenseRef-cctv-sd-own-work`; the verbatim lines named (`NOASSERTION`) |
| GPL letter asserts what the drafter could not check (box, website) | yes | a `[CONFIRM BEFORE SENDING]` block with three alternatives and a sender note; the firmware part (no licence text, no offer in its file systems) was checked |
| SECURITY.md / STOCK_AUDIT.md would keep "Do now" items | partly: the cited lines are STOCK_AUDIT.md's; SECURITY.md lists neither item | `regdb/STOCK_AUDIT-after-ramtest.diff` (section 1, after the RAM test) |

## v0.8 integration (2026-11-29)

Integrated into cctv-sd v0.8 with the seven other step-1/2 components (the merged on-camera checklist is
`sdimage/V08_RAMTEST.md`; `RAM-TEST-PENDING` stays until it has passed). What changed around this component:
- `build.sh`: kmod's block sits right **after** the regdb block (kmod's diff put it right before it), so this
  component's hunks stay contiguous and `owned-files-applied.diff` still reverse-applies (hunk 4 with fuzz 2: the
  kmod and wpa blocks now follow it, in place of its trailing context; hunk 5 at an offset - exact since the
  review, below). kmod's RAM-test NOTE is
  printed before the `== done` line instead of after this component's NOTE, so the last hunk still ends at the end
  of the file.
- The full rollback (recipe `full`, `build_without_step1.sh`) removes only this component's changes: the other
  components' build.sh blocks stay, and so do their lines in `S97media` (kmod's module block, enable_sensor's sensor
  step). The owned files are then no longer byte-identical to the 19:05 copies (section 3); `tests/rollback/run.sh`
  checks `S97media`'s own parts (the header comment up to `MEM_START=`, the module list) against v0.7 and its other
  lines against the live overlay. It and `build_without_step1.sh` link the new input folders of the integrated
  build.sh (kmod, wpa, libs, tools-c, enable_sensor).
- `tests/image/run.sh` compares with `release/v0.7/rootfs.sq` by default (`sdimage/out/rootfs.sq` is v0.8 now).
- `tests/initscripts/run.sh` carries enable_sensor's `B-regdb-initscripts.diff`.
- Section 5's sentence on the stock GPL / LGPL binaries left in the image describes v0.7: in v0.8 wpa_supplicant
  (with wolfSSL) is replaced by a static 2.12 (`sdimage/wpa`), iwconfig is gone and fw_printenv replaced
  (`sdimage/tools-c`), uClibc-ng and libgcc_s are rebuilt from source (`sdimage/libs`): no stock program is left in
  the rootfs. (tools-c's suggested edit of that sentence, its 1d, was left out: it predates the wpa and libs swaps.)
- `STOCK_AUDIT-after-ramtest.diff` is not applied (it records RAM-test results); STOCK_AUDIT.md marks step 1 as
  "v0.8, RAM test pending" and already has the two corrected "Check after" criteria (#4, #8). `README-optional.diff`
  is applied.
- `tests/run_all.sh` on the integrated tree: ALL TEST SUITES PASSED (regdb, initscripts, image, rollback: every
  recipe builds; v0.8 rootfs 1,351,680 B).

After the v0.8 review (2026-11-29; documentation and the rollback diff only, the image content is unchanged):
- The build NOTE and `RAM-TEST-PENDING` point at `sdimage/V08_RAMTEST.md` (the NOTE's first line, which
  `tests/image/run.sh` checks, is unchanged); section 2 says it is the background for that checklist, with v0.8's
  version line and calibration.
- `owned-files-applied.diff`: its build.sh part is made against the integrated build.sh (appendix A), so the full
  rollback reverse-applies with `-F0` (it needed fuzz 2 before), and a forward `patch` refuses every hunk as
  previously applied. Checked on a copy: the reversed build.sh is the v0.8 one without this component's lines.
- `STOCK_AUDIT-after-ramtest.diff` no longer applies to the v0.8 STOCK_AUDIT.md (5 of 6 hunks fail; the 6th, the
  `xm_otp` row of the module table, failed too once that row got its v0.8 note) and is superseded by
  `sdimage/v08_mark_tested.py` (section 1, item 2). Its first line says so; it stays as the record.
- `tests/run_all.sh` after the review (images rebuilt, content unchanged): ALL TEST SUITES PASSED (every rollback
  recipe and `build_without_step1.sh` build with the new diff and give what section 3 promises).
