# tools-c: `cctv-wpa` and `fw_printenv` (STOCK_AUDIT.md step 2 #2 and #3)

| Path in the rootfs | v0.7 | With this component |
|---|---|---|
| `/bin/iwconfig` | Wireless-Tools 29, 50,704 B, dynamic (vendor uClibc), GPL-2.0 | **removed** (by 1a) |
| `/usr/sbin/cctv-wpa` | - | **new**: wpa_supplicant control-socket client, 17,092 B, static, MIT |
| `/bin/fw_printenv` | U-Boot 2020.01 tools/env, 27,568 B, dynamic (vendor uClibc), GPL-2.0+ | **ours**: read-only reader, 19,148 B, static, MIT, same output |
| `/usr/share/licenses/cctv-tools/LICENSES` | - | **new**: the MIT notices of both binaries (ours, musl 1.2.5, zig compiler-rt), 9,514 B |
| `/etc/fw_env.config` | stock, `/dev/mtd1 0x0 0x10000 0x10000` | unchanged (ours reads it) |
| `/etc/init.d/S99network` | Wi-Fi checks with iwconfig | checks with `cctv-wpa STATUS`; the v0.7 iwconfig checks only in an image without cctv-wpa (**already in the overlay**, see 1b) |

**The order of integration no longer matters.** The overlay's S99network (owned here, 1b, already
applied) picks its Wi-Fi checks when it starts: `cctv-wpa` if the image has it, else the v0.7
`iwconfig` checks (marked `# v0.7 fallback` in the script), else none (an error line). So an image
built from the current tree *without* the build.sh hunk 1a behaves like v0.7 on Wi-Fi and logs
once at boot (console and `/tmp/net.log`): `cctv-wpa missing (image built without tools-c): Wi-Fi
checks use iwconfig, as in v0.7`. With 1a it uses cctv-wpa and logs nothing. Both verified offline
(`tests/test_s99network.sh no_tools start`; `tests/test_integration.sh` builds both images and
checks which checks each one's S99network picks).

**Warning for images built earlier:** between the first tools-c delivery and this one, the overlay
had an S99network (sha256 `92b1bf85…`) *without* that fallback. A scratch or RAM-test image built
from the tree in that window without 1a (wpa, regdb, enable_sensor ... test images) has no
cctv-wpa and that S99network: it never starts DHCP and restarts Wi-Fi about every 45 s. Do not use
such an image for anything that needs the network; rebuild it from the current tree. Check:
`sha256sum /etc/init.d/S99network` on it (`92b1bf85…` = affected) or `ls /usr/sbin/cctv-wpa`.

## Contents

| File | What |
|---|---|
| `cctv-wpa.c` | `cctv-wpa [-i IFACE] [-p CTRL_DIR] [-t MS] COMMAND [ARG]...`: one command to `/var/run/wpa_supplicant/wlan0`, client socket `/var/run/cctv-wpa-<pid>`, reply verbatim on stdout. Exit 0 reply, 1 reply is `FAIL...`/`UNKNOWN COMMAND`, 2 usage, 3 wpa_supplicant not running (no socket, or nobody listening: at once), 4 no reply within `-t` (default 3000 ms), 5 other error |
| `fw_printenv.c` | `fw_printenv`, `fw_printenv NAME...`, `fw_printenv -n NAME`: U-Boot 2020.01 output, messages and exit codes; read-only; CRC-32 checked; a character device must be an MTD (MEMGETINFO, as U-Boot) |
| `build.sh` | the reproducible build (below); `TOOLS_OUT=`/`TOOLS_WORK=` move output / work dir (the work dir must be below `$HOME` or `/tmp`; only its `build-a/`, `build-b/` are deleted) |
| `zig_tree.py` | fingerprint of the zig toolchain tree, checked by build.sh |
| `build/cctv-wpa`, `build/fw_printenv`, `build/LICENSES`, `build/build-info.txt` | the ARM artifacts, the licence notices the image ships, their hashes (and the sources' hashes) |
| `tests/run_all.sh` | every test below (`quick`: without the mutants) |
| `tests/test_cctv_wpa.sh` + `.py`, `tests/fake_wpas.py` | the client against a fake wpa_supplicant |
| `tests/test_s99network.sh`, `tests/s99network_harness.sh`, `tests/iwconfig_emu.sh` | S99network's checks, loops and start-up in the image's BusyBox ash (also as an image without cctv-wpa) |
| `tests/test_fw_printenv.sh` + `.py`, `tests/mkenv.py` | ours against the stock fw_printenv, byte for byte (+ a native ASan/UBSan/LSan build in every case) |
| `tests/test_build_guard.sh` | build.sh refuses a work dir whose deletion could hurt |
| `tests/test_integration.sh` | 1a from this file applied to a copy of `sdimage/build.sh`, test builds with and without it, the hunk's own checks |
| `tests/mutants.py` | broken variants must fail (36 mutants, incl. the released v0.7 S99network) |

Build (WSL): `bash /mnt/c/cctv-1/sdimage/tools-c/build.sh` (about 2.5 min). zig 0.17.1 from the
venv `ZIG_VENV` (default `~/cctv-zig`, the one BusyBox/Dropbear use; created from the
SHA-256-pinned PyPI wheel `ziglang==0.17.1`, uploaded 2026-11-05, if missing). Before compiling,
the venv's ziglang tree (19,520 files) is checked against the genuine wheel's content (pinned
fingerprint); zig's caches are private and new, so musl 1.2.5 is compiled from those checked
sources. Both programs are built twice in separate directories and must be byte-identical; then:
static ARM EABI5 hard-float, no INTERP/NEEDED, no timerfd/eventfd/signalfd/epoll/inotify symbols,
fw_printenv links no rename/unlink/truncate/fsync/flock/mkstemp/creat/pwrite (symbols read from a
`-g` twin whose .text/.rodata/.data are checked identical to the shipped binary), and both run
under qemu-arm-static. `build/LICENSES` is written from the same checked tree (musl's `COPYRIGHT`,
zig's `LICENSE`). Tests (WSL, no root, nothing outside changes, about 1 h with the mutants):
`bash /mnt/c/cctv-1/sdimage/tools-c/tests/run_all.sh`.

## Callers (searched in the stock rootfs, app, data and swann trees, the overlay, onvifd and the build scripts)

| Caller | Call | In cctv-sd? |
|---|---|---|
| `S04gpio` (now the rootfs component's own, same pipeline as stock) | `fw_printenv \| grep wlan_mac \| awk -F '=' '{print $2}'` | **yes**: sets wlan0's MAC at boot |
| vendor app `/mnt/app/swann_2505ac` (string in the binary) | the same pipeline | **yes** |
| stock `S02fs_config` | `fw_printenv $2` | no (our S02fs_config does not call it) |
| stock `S03check_mem` | `fw_printenv bootarg_mem` | no (removed by build.sh) |
| stock `S20silent_rules` | `fw_printenv -n "$key"` | no (removed by build.sh) |
| app `scripts/S97mpp_drivers`, `main_app_monitor.sh` | `fw_printenv bootarg_mem` | no (not in the app partition) |
| `SwannAgent` | `fw_printenv P2P_Id` | no (swann partition erased) |
| `iwconfig` | `S99network` only (`associated()`, the hotspot wait and its log line) | replaced by `cctv-wpa STATUS` (v0.7 lines kept as the fallback of an image without cctv-wpa) |

So the image's callers use only the no-argument form; `NAME...` and `-n NAME` (the removed scripts'
forms, and what a person types) are supported and verified too. The vendor app's three
`fw_setenv` calls go to the overlay's no-op `/bin/fw_setenv` as before. The vendor app does not
call iwconfig (no such string; it does its own wireless ioctls); onvifd reads `/proc/net/wireless`
and asks wpa_supplicant's control socket itself (`wpactl_min.c`, unchanged; in station mode only
for a web-page network scan: SCAN, then SCAN_RESULTS 4 s later).

## What was verified offline, and how

- **cctv-wpa** (`test_cctv_wpa.sh`): the shipped ARM binary under qemu-arm-static **and** a native
  ASan+UBSan build of the same source, at the camera's real paths (private user+mount namespace,
  `/run` = `/var/run` a fresh tmpfs), against `fake_wpas.py`, which answers STATUS exactly as
  hostap 2.11's `wpa_supplicant_ctrl_iface_status()` prints it for the vendor's build (CONFIG_AP,
  no P2P/WPS): 26 canned replies (station joined, joined before DHCP, SAE, roamed, ASSOCIATED, first and
  renewal key handshakes, ASSOCIATING, SCANNING, DISCONNECTED, INACTIVE, AP up / half up, and
  hostile replies). Checked: replies byte for byte; exit codes for FAIL/UNKNOWN COMMAND; no control
  dir / no socket / a socket left by a killed wpa_supplicant = exit 3 in < 1.5 s; a silent
  wpa_supplicant = exit 4 after the timeout, not before (700 ms, default 3000 ms); a late reply
  cannot be mistaken for the next one; events before the reply skipped; empty, 4 KiB and 64 KiB
  replies exact, larger = exit 5; argument joining; 15 usage errors send nothing; the client socket
  file never outlives the client (normal exit, timeout, SIGTERM/SIGINT/SIGHUP, closed stdout); a
  socket file left with our pid is replaced, any other file at that path is not touched; a
  wpa_supplicant that does not read (full queue) = exit 4; 20 clients in parallel get their own
  replies. 9 groups, 0 failures, for both builds.
- **S99network** (`test_s99network.sh`): the definitions of the real S99network (everything before
  its final `case`) - and for the start-up test the whole script - run in the image's own BusyBox
  1.38.0 ash (ARM, qemu) with the image's applets in PATH (and nothing else from the host but
  python3 and qemu), against fake_wpas.py, in a private user+mount+network+PID namespace (dummy
  `wlan0` with a test MAC, fresh `/run`, `/tmp`, `/dev/console` a scratch file). Radio/DHCP
  commands (ifconfig, killall, wpa_supplicant, ip_start, hostname, sync) are stubbed and logged;
  the fake can answer by STATUS request number, drop replies, exit between two requests (socket
  removed, or left behind as after SIGKILL). 134 checks, 0 failures:
  - `associated` in all 25 states, with no wpa_supplicant (at once), a stale socket (at once) and a
    silent one (after 3 s); key renewals on the joined link stay "joined" while a handshake with
    another AP, a fresh handshake, our own hotspot or a restarted wpa_supplicant do not;
  - **no-reply tolerance**: one unanswered STATUS (exit 4) or a reply over 64 KiB (exit 5) right
    after a joined check counts as joined and is logged; a second one in a row does not; "not
    running" (exit 3) never does; it resets on every reply;
  - **`station_mode` decisions** (the loop in the background, its 10 s pauses shortened, until the
    fake has answered N requests; counted: wpa_supplicant starts, DHCP starts and the wpa_state
    each one started in, the log lines, `/tmp/net_mode`): joined; a PTK renewal in a check; one
    late reply (no reconnect); late replies with answers in between; two late replies in a row (no
    reconnect, no DHCP restart); three in a row (Wi-Fi restarted once); wpa_supplicant killed,
    also with its socket left behind (Wi-Fi restarted once, at the next check); link lost (Wi-Fi
    restarted); address lost (only the IP setup restarted);
  - **`try_network`**: joins (saved, the old network replaced, DHCP only in COMPLETED); wrong
    password ("Could not join ... check the password", old network kept, no DHCP); no address
    ("Joined ... but got no IP address"); a newer request (try file kept); and the first STATUS
    of the new network's wpa_supplicant unanswered right after a joined link (not counted as
    joined: wpa_start forgets the old link);
  - **`main`**: a saved network -> station mode; a "try" request -> try_network, saved, station
    mode; no saved network -> the scan-only wpa_supplicant, then the setup hotspot;
  - `ap_up`/`ap_state`; `ap_start` end to end (hotspot up after 2 s / 6 s, station mode instead,
    never up, wpa_supplicant not started: the log line, the 15-poll limit, the command order, the
    hotspot config); `wait_link` (DHCP only once wpa_state=COMPLETED; wrong password and a stuck
    handshake never start it; wpa_supplicant 3 s late; none at all; one that never answers: 5
    polls take about 20 s; a new request);
  - **an image without cctv-wpa** (PATH without it, iwconfig emulated from the same STATUS by
    `iwconfig_emu.sh`): `WIFI_CHECK=iwconfig`, the v0.7 `associated` (the 802.11 association
    counts), `wait_link` starts DHCP, the hotspot log says `Mode:Master` as in v0.7; with neither
    tool: `WIFI_CHECK=none`, never joined;
  - **start-up line**: `S99network start` with cctv-wpa (no line), without it (the fallback line,
    on the console and in `/tmp/net.log`), with neither (the error line).

  The pre-review S99network (`92b1bf85…`) fails 24 of these checks (one late reply restarts DHCP,
  two restart Wi-Fi; no fallback).
- **fw_printenv** (`test_fw_printenv.sh`): ours (ARM) and the stock binary (sha256 `5bca604f…`,
  with the stock uClibc) side by side under qemu-arm-static in a chroot that has the stock
  `/etc/fw_env.config`, `/dev/mtd1` as a regular file and the real `/dev/null`, `/dev/zero` (bind
  mounts), both started as `fw_printenv` with the same argv; plus a native ASan+UBSan+LSan build
  of ours **in every case** (its config file and device paths mapped back before comparing).
  **541 exact comparisons** (same exit status, stdout, stderr, and the same bytes with stdout and
  stderr into one pipe): every form the callers use and U-Boot documents (no args, each name,
  `-n` each name, missing names alone and between others, duplicates, `-n` without or with two
  names, `--noheader` and its abbreviations, options after names, `--`, `-`, `NAME=x`, empty and
  prefix names) on 8 synthetic environments (camera-like, special characters, binary bytes, an
  entry without `=`, empty, 1 entry, 220 entries / 11 KiB, 5 and 9 KiB entries), option errors,
  21 config/device error cases (missing/empty/directory config, 3-5 fields, blanks, CRLF, hex
  without 0x, junk, commented-out device line, offset 0x10000 and octal, unaligned, too big,
  negative offset, missing device, directory, and `/dev/zero` / `/dev/null` as the device: both
  tools `Cannot get MTD information for /dev/zero`), and stdout/stderr ordering across uClibc's
  4 KiB stdio buffer (which writes a piece that does not fit *directly* after flushing; puts'
  newline is buffered: emulated exactly). **The camera's real environment** (64 KiB at 0x30000 of
  `dump/flash_full.bin`, CRC valid, 34 variables; extracted at test time into a mode-700 temp
  dir, never printed, deleted afterwards): all 96 forms identical, and the S04gpio / vendor-app
  pipeline `fw_printenv | grep wlan_mac | awk -F '=' '{print $2}'` gives the same MAC from both.
  Two corrupted copies (a padding byte, the CRC field): stock prints its built-in default
  environment (exit 0), ours an error (exit 1); S04gpio gets no MAC from either. 32 checks of the
  documented differences (ARM and native). `qemu-arm-static -strace`: ours makes only these
  syscalls: `open` (always O_RDONLY), `read`, `write` (fds 1 and 2 only), `_llseek`, `statx`,
  `close`, `ioctl(1, TIOCGWINSZ)` (isatty) and `ioctl(3, MEMGETINFO)` (a character device only;
  _IOR: the kernel fills in a struct), `fcntl64(F_SETFD)` (musl's O_CLOEXEC), `mmap2`,
  `set_tid_address`, `exit_group`; the stock one creates and flock()s `/var/lock/fw_printenv.lock`.
  Also checked there: `tests/mkenv.py`'s camera-like environment shares no value with the real one
  beyond the generic U-Boot and repo-documented settings it lists (20 of 34), and its device
  identity differs (compared, never printed).
- **build.sh guard** (`test_build_guard.sh`): 12 dangerous `TOOLS_WORK` values (`$HOME`, `/`,
  `/tmp`, relative, `..`, `.`, `//`, outside `$HOME` and `/tmp`) are refused before anything
  happens (no venv, no output, nothing deleted); a directory of its own below `$HOME` passes.
- **Integration** (`test_integration.sh`): section 1a below, taken out of this file, applies to a
  copy of the current `sdimage/build.sh` (sha256 `e8883506…`) exactly (no offset, no fuzz); the
  patched and the unchanged copy run as test builds (`OUT`/`WORK` in a scratch dir, `HERE` a
  scratch view of `sdimage/`): with 1a the image has no `/bin/iwconfig`, its `/usr/sbin/cctv-wpa`,
  `/bin/fw_printenv` (755) and `/usr/share/licenses/cctv-tools/LICENSES` (644) are byte-identical
  to `build/`, its S99network is the overlay's and picks cctv-wpa (run in the image's own BusyBox),
  `/etc/fw_env.config` is the stock file (sha256 `653db4f6…`), and nothing else in the file list
  differs; without 1a its S99network picks the iwconfig fallback. The hunk's checks stop the build
  before the image is packed when: a source was edited after the build, a binary or LICENSES is
  not the one build-info.txt describes, an init script runs iwconfig (also one that misuses the
  fallback mark), `/etc/fw_env.config` changed.
- **Mutation tests** (`mutants.py`): 36 deliberate bugs, each one exact edit (or the released v0.7
  S99network), all caught: cctv-wpa (no timeout, events taken as the reply, FAIL exit 0, socket
  file left, "not running" as exit 5, arguments glued, stale socket not replaced, any file at the
  path removed), fw_printenv (no CRC check, CRC over the wrong length, no option permutation, `-n`
  printing `name=value`, missing name exit 0, stop at the first missing name, always
  line-buffered, glibc-style buffering, no `NAME=x` quirk, reading past the area, the device
  opened O_RDWR, commented-out config lines used, the buffer leaked on a bad CRC, any character
  device read as the flash), S99network (no key-renewal tolerance, any state with a bssid counts,
  unanchored field match, own hotspot counted, all-zero bssid counted, `ap_up` ignoring
  wpa_state, no no-reply tolerance, the tolerance never ending, a dead wpa_supplicant forgiven,
  the old link kept across a wpa_supplicant restart, the IP setup restarted although the address
  is there, no iwconfig fallback, no start-up line) and **the v0.7 S99network** with iwconfig
  emulated from the same STATUS (`tests/iwconfig_emu.sh`): it counts ASSOCIATED, the key handshake
  and our own hotspot as joined and starts DHCP during the 4-way handshake (the emulated DHCP
  answers at once, so v0.7's wait_link even "succeeds" there; on the camera DHCP simply cannot
  complete before the keys exist). It never dropped on key renewals, and neither does the new check.

**Not verified offline** (needs the camera, see section 2): the stock wpa_supplicant 2.11's real
replies on this driver (fake_wpas.py follows the hostap 2.11 source, not a capture from the
camera); how long it takes to answer STATUS while it works on the vendor driver, also during a
scan and with HD streaming (the 3 s timeout and the one-miss tolerance assume milliseconds,
rarely more); AP mode reaching COMPLETED with the RTL8188FU driver; a real PTK/GTK key renewal;
reading the real `/dev/mtd1` MTD character device (MEMGETINFO and the read; the tests read a
regular file with the same content - the stock tool does the same MEMGETINFO on the camera, so the
ioctl and the flash type it accepts are known to work there); the "Unsupported flash type" path
(no MTD device offline); run time of the binaries on the camera.

## 1. Changes to files this component does not own

### 1a. `sdimage/build.sh` (unified diff against its current content, sha256 `e888350658ae447e…`)

Installs both binaries and the licence notices (each checked against `build-info.txt`, the
binaries also against today's sources, and smoke-run under qemu), removes `/bin/iwconfig`, and
stops the build if `/etc/fw_env.config` no longer describes the environment or if an init script
runs iwconfig (S99network's lines marked `# v0.7 fallback` excepted: they run only without
cctv-wpa). No other build file changes: `build_parts.sh` untouched; the overlay's S04gpio (rootfs
component) needs nothing: it keeps the stock pipeline `fw_printenv | grep wlan_mac | awk -F '='
'{print $2}'`, which is verified byte-identical above.

```diff
--- a/sdimage/build.sh
+++ b/sdimage/build.sh
@@ -137,6 +137,37 @@
 done
 echo "   + /usr/sbin/dropbear (Dropbear $v, static), /usr/sbin/dropbearkey, /usr/bin/scp"
 
+echo "== tools (byte-exact copy; built by tools-c/build.sh): wpa_supplicant client, U-Boot env reader"
+# STOCK_AUDIT.md step 2 #2 + #3. /bin/iwconfig (Wireless-Tools 29, dynamic uClibc) is dropped: its
+# only user, S99network, asks wpa_supplicant's control socket instead (cctv-wpa STATUS). The stock
+# /bin/fw_printenv (U-Boot 2020.01 tools, dynamic uClibc) becomes a static read-only reader with the
+# same output for its callers (S04gpio and the vendor app: fw_printenv | grep wlan_mac). It reads
+# the stock /etc/fw_env.config, so that file stays. LICENSES: the MIT notices (ours, musl, compiler-rt).
+TC="$HERE/tools-c"
+for p in cctv-wpa fw_printenv; do     # the binaries build-info.txt describes, built from today's sources
+    grep -qx "$p: [0-9]* bytes, sha256 $(sha256sum < "$TC/build/$p" | cut -d' ' -f1), source sha256 $(sha256sum < "$TC/$p.c" | cut -d' ' -f1)" "$TC/build/build-info.txt" ||
+        { echo "ERROR: tools-c/build/$p is not the build of tools-c/$p.c that tools-c/build/build-info.txt describes (run tools-c/build.sh)"; exit 1; }
+done
+grep -qx "LICENSES: [0-9]* bytes, sha256 $(sha256sum < "$TC/build/LICENSES" | cut -d' ' -f1)" "$TC/build/build-info.txt" ||
+    { echo "ERROR: tools-c/build/LICENSES is not the one tools-c/build/build-info.txt describes (run tools-c/build.sh)"; exit 1; }
+rm -f "$R/bin/iwconfig"
+install -m 755 "$TC/build/cctv-wpa" "$R/usr/sbin/cctv-wpa"
+install -m 755 "$TC/build/fw_printenv" "$R/bin/fw_printenv"
+install -d "$R/usr/share/licenses/cctv-tools"
+install -m 644 "$TC/build/LICENSES" "$R/usr/share/licenses/cctv-tools/LICENSES"
+[ "$(qemu-arm-static "$R/bin/fw_printenv" -v 2>&1)" = "fw_printenv (cctv-sd, read-only; output as U-Boot 2020.01's fw_printenv)" ] ||
+    { echo "ERROR: /bin/fw_printenv does not run"; exit 1; }
+qemu-arm-static "$R/usr/sbin/cctv-wpa" -h | grep -q '^Usage: cctv-wpa ' || { echo "ERROR: /usr/sbin/cctv-wpa does not run"; exit 1; }
+grep -qE '^/dev/mtd1[[:space:]]+0x0+[[:space:]]+0x10000([[:space:]]|$)' "$R/etc/fw_env.config" ||
+    { echo "ERROR: /etc/fw_env.config must say /dev/mtd1 0x0 0x10000 (fw_printenv reads it)"; exit 1; }
+# no init script may run iwconfig any more: only S99network's lines marked "v0.7 fallback" name
+# it, and they run only in an image without cctv-wpa (installed above)
+if grep -nE '^[^#]*\biwconfig\b' "$R"/etc/init.d/* | grep -v '# v0.7 fallback$'; then
+    echo "ERROR: an init script above runs iwconfig"; exit 1
+fi
+echo "   - /bin/iwconfig; + /usr/sbin/cctv-wpa ($(stat -c %s "$TC/build/cctv-wpa") bytes), /bin/fw_printenv ($(stat -c %s "$TC/build/fw_printenv") bytes): static"
+echo "   + /usr/share/licenses/cctv-tools/LICENSES"
+
 echo "== directory permissions"
 # The stock image has group/world-writable directories (/, /etc, /mnt, /root ...). Nothing can
 # write to the read-only squashfs anyway, but dropbear only reads authorized_keys when every
```

Its anchor is the end of the SSH-server block, which no other component's hunk touches: it applies
on its own, before or after the others. (The enable_sensor and wpa hunks both anchor on the
`bindlocal.so` line and must be merged by hand with each other; their content is independent of
this one.) If build.sh changes again: only the anchor matters, and the hunk must run after the
overlay copy (it checks the init scripts). `tests/test_integration.sh` re-checks all of this
against the build.sh of the day.

### 1b. `sdimage/overlay/etc/init.d/S99network` - owned by this component, **already applied**

For review: the diff against v0.7 (sha256 `6fb99f56…`, as in `release/v0.7/rootfs.sq`). It changes
the two iwconfig checks (`associated()`, the hotspot wait + its log line in `ap_start`); after the
review, also: one unanswered STATUS right after a joined check still counts as joined (logged),
`wpa_start` forgets the old link, the station loop restarts the IP setup only when the interface
has no address, and the v0.7 checks stay as the fallback of an image without cctv-wpa, with one
start-up line about it. Everything else is byte-identical. New file: 15,020 bytes, sha256
`4d155e3c1fee1696cd02d5823692cf400f3bb18a355b0624a339ea1eccd17b60` (the pre-review one:
12,853 bytes, `92b1bf85…`).

```diff
--- a/sdimage/overlay/etc/init.d/S99network
+++ b/sdimage/overlay/etc/init.d/S99network
@@ -37,7 +37,45 @@
 error()   { echo "$*" > /tmp/net_last_error; log "$*"; }
 request() { cat "$REQ" 2>/dev/null; }
 
-associated() { iwconfig $IF 2>/dev/null | grep -q "Access Point: [0-9A-Fa-f][0-9A-Fa-f]:"; }
+# Wi-Fi state from wpa_supplicant's control socket (/var/run/wpa_supplicant/wlan0), read with
+# cctv-wpa (one command, the reply on stdout). It fails at once (exit 3) while wpa_supplicant is
+# not running (yet): "not connected", like a radio that iwconfig showed as not associated. If it
+# does not answer within 3 s (exit 4), see associated().
+NL='
+'
+HX='[0-9A-Fa-f][0-9A-Fa-f]'
+WPA_LINK=           # bssid of the last COMPLETED station link ("" = not joined at the last check)
+WPA_MISS=           # 1 = the last check got no reply and still counted as joined
+wpa_status() { WPA_ST=$NL$(cctv-wpa -i $IF STATUS 2>/dev/null)$NL; }   # reply -> WPA_ST; status = cctv-wpa's
+wpa_field() {       # field $1 of that reply -> WPA_V ("" if it has none)
+  case $WPA_ST in *"$NL$1="*) WPA_V=${WPA_ST#*"$NL$1="}; WPA_V=${WPA_V%%"$NL"*} ;; *) WPA_V= ;; esac
+}
+associated() {      # joined to the router: wpa_state=COMPLETED with its bssid (keys installed)
+  wpa_status; WPA_RC=$?
+  # No reply (4: none within 3 s, 5: another error) just after a joined check: still joined, once
+  # (iwconfig asked the driver and never depended on wpa_supplicant answering); a second one in a
+  # row is "not joined". "Not running" (3) never counts as joined.
+  case $WPA_RC in
+    4|5) if [ -n "$WPA_LINK" ] && [ -z "$WPA_MISS" ]; then
+           WPA_MISS=1; log "no reply from wpa_supplicant (cctv-wpa exit $WPA_RC) - still counted as joined"
+           return 0
+         fi ;;
+  esac
+  WPA_MISS=
+  [ $WPA_RC = 0 ] || { WPA_LINK=; return 1; }
+  wpa_field mode; [ "$WPA_V" = AP ] && { WPA_LINK=; return 1; }      # our own hotspot: no router
+  wpa_field bssid
+  case $WPA_V in $HX:$HX:$HX:$HX:$HX:$HX) ;; *) WPA_V= ;; esac
+  [ "$WPA_V" = 00:00:00:00:00:00 ] && WPA_V=
+  WPA_B=$WPA_V; wpa_field wpa_state
+  case $WPA_V in
+    COMPLETED) [ -n "$WPA_B" ] && { WPA_LINK=$WPA_B; return 0; } ;;
+    # that link's keys being renewed (shown for a moment between two COMPLETED; iwconfig saw the
+    # association all along): still joined - no reconnect for it
+    4WAY_HANDSHAKE|GROUP_HANDSHAKE) [ -n "$WPA_B" ] && [ "$WPA_B" = "$WPA_LINK" ] && return 0 ;;
+  esac
+  WPA_LINK=; return 1
+}
 has_ip()     { ifconfig $IF 2>/dev/null | grep -q "inet addr"; }
 gw_reachable() {   # ARP-level check: routers that ignore ping still answer ARP
   g=$(cat /tmp/gateway 2>/dev/null); [ -n "$g" ] || return 1
@@ -88,6 +126,7 @@
 
 # ------------------------------------------------------------------ station mode
 wpa_start() {      # $1 = wpa.conf to use
+  WPA_LINK=; WPA_MISS=          # a new wpa_supplicant has joined nothing yet
   killall wpa_supplicant 2>/dev/null; sleep 1
   { echo "ctrl_interface=/var/run/wpa_supplicant"; grep -v '^ctrl_interface=' "$1"; } > /tmp/wpa.conf
   chmod 600 /tmp/wpa.conf
@@ -179,8 +218,8 @@
       fi
     else
       state connecting         # never a hotspot here: keep trying the home network
-      if associated; then
-        log "associated but no address - restarting the IP setup"; ip_start
+      if associated; then      # with an address, the check above failed in passing: nothing to do
+        has_ip || { log "associated but no address - restarting the IP setup"; ip_start; }
       else
         log "not associated - restarting Wi-Fi"; wpa_start "$WPA"; ip_started=; wait_link 30
       fi
@@ -197,6 +236,12 @@
 # Open like the stock pairing AP: it only exists after a factory reset at the camera.
 AP_PID=/var/run/wpa_ap.pid
 ap_ssid() { echo "CCTV-Setup-$(tr -d ':\n' < /sys/class/net/$IF/address | tail -c 4 | tr 'a-f' 'A-F')"; }
+ap_up() {           # the hotspot is on the air: mode=AP and wpa_state=COMPLETED
+  wpa_status || return 1
+  wpa_field mode; [ "$WPA_V" = AP ] || return 1
+  wpa_field wpa_state; [ "$WPA_V" = COMPLETED ]
+}
+ap_state() { wpa_status; wpa_field mode; WPA_B=$WPA_V; wpa_field wpa_state; echo "mode=${WPA_B:-none} wpa_state=${WPA_V:-none}"; }
 ap_start() {
   ssid=$(ap_ssid)
   printf 'ctrl_interface=/var/run/wpa_supplicant\nnetwork={\n\tssid="%s"\n\tmode=2\n\tfrequency=2437\n\tkey_mgmt=NONE\n}\n' \
@@ -205,9 +250,9 @@
   ifconfig $IF 0.0.0.0 up
   wpa_supplicant -B -D nl80211 -i $IF -c /tmp/wpa-ap.conf -P $AP_PID >/dev/null 2>&1
   i=0
-  until iwconfig $IF 2>/dev/null | grep -q 'Mode:Master' || [ $i -ge 15 ]; do sleep 1; i=$((i + 1)); done
+  until ap_up || [ $i -ge 15 ]; do sleep 1; i=$((i + 1)); done
   ifconfig $IF 192.168.4.1 netmask 255.255.255.0 up
-  log "setup hotspot \"$ssid\" $(iwconfig $IF 2>/dev/null | grep -o 'Mode:[A-Za-z-]*')"
+  log "setup hotspot \"$ssid\" $(ap_state)"
 }
 ap_alive() { [ -f $AP_PID ] && kill -0 "$(cat $AP_PID)" 2>/dev/null; }
 ap_stop() {
@@ -242,6 +287,23 @@
   done
 }
 
+# ------------------------------------------------------------------ image without cctv-wpa
+# An image built from this overlay but without tools-c's sdimage/build.sh hunk has no
+# /usr/sbin/cctv-wpa and still has the stock /bin/iwconfig: then the v0.7 checks (iwconfig asks
+# the driver), so that such an image still joins Wi-Fi. An image built with the hunk has cctv-wpa
+# and no iwconfig, and never uses them. Remove this block (and the lines marked "v0.7 fallback" in
+# the start-up code) once v0.8 is accepted.
+if command -v cctv-wpa >/dev/null 2>&1; then
+  WIFI_CHECK=cctv-wpa
+elif command -v iwconfig >/dev/null 2>&1; then                                                    # v0.7 fallback
+  WIFI_CHECK=iwconfig                                                                             # v0.7 fallback
+  associated() { iwconfig $IF 2>/dev/null | grep -q "Access Point: [0-9A-Fa-f][0-9A-Fa-f]:"; }   # v0.7 fallback
+  ap_up() { iwconfig $IF 2>/dev/null | grep -q 'Mode:Master'; }                                 # v0.7 fallback
+  ap_state() { iwconfig $IF 2>/dev/null | grep -o 'Mode:[A-Za-z-]*'; }                          # v0.7 fallback
+else
+  WIFI_CHECK=none
+fi
+
 # ------------------------------------------------------------------ main loop
 main() {
   sleep 12   # let the vendor app finish probing wlan0 at start-up
@@ -260,6 +322,10 @@
   start)
     rm -f $REQ /tmp/net_last_error
     hostname "$(name)"
+    case $WIFI_CHECK in
+      iwconfig) log "cctv-wpa missing (image built without tools-c): Wi-Fi checks use iwconfig, as in v0.7" ;;  # v0.7 fallback
+      none) log "ERROR: neither cctv-wpa nor iwconfig - the Wi-Fi state cannot be read" ;;                      # v0.7 fallback
+    esac
     ( while true; do main; log "manager loop exited - restarting"; sleep 5; done ) &
     echo "[sd] network manager started"
     ;;
```

Why the key-renewal clause: wpa_supplicant shows `wpa_state=4WAY_HANDSHAKE` between message 1/4
and 3/4 of a pairwise key renewal (milliseconds; about a second if a frame is lost). A check
that wanted COMPLETED only could land in that window, and the station loop would then restart the
IP setup or Wi-Fi: an outage v0.7 never had (iwconfig shows the association throughout). A
group-key renewal is processed within one wpa_supplicant event and is never visible to STATUS.
Why the no-reply tolerance and the `has_ip` guard: see section 3 (review finding: one late STATUS
reply restarted DHCP on a healthy link, two restarted Wi-Fi).

### 1c. `README.md` (optional, documentation only; against sha256 `caba571a2b0a19f0…`)

```diff
--- a/README.md
+++ b/README.md
@@ -206,6 +206,9 @@
 - **Serial root shell** (UART COM52 115200): from U-Boot, `python -E -P tools\sd_boot.py maintboot`
   (= `setenv bootarg_console ttyAMA0,115200; run bootcmd`, RAM only, one boot).
 - **SSH root shell** over the LAN (when turned on with a key, see "SSH"): `ssh root@<camera-ip>`, files with `scp -O`.
+- **Wi-Fi state from a shell**: `cctv-wpa STATUS` (wpa_supplicant's own view: `wpa_state`, `bssid`, `ssid`,
+  `freq`, `ip_address`), `cctv-wpa SIGNAL_POLL` (RSSI, link speed); `cctv-wpa -h` for the rest. There is no
+  iwconfig or wpa_cli. `fw_printenv [-n] [NAME]` reads the U-Boot environment (read-only; refuses a bad CRC).
 - **Restore stock** — the SD card (FAT partition 1) holds `rootfs-stock.bin`, `app-stock.bin`,
   `data-stock.bin`, `swann-stock.bin`. At the U-Boot prompt, for each `<part> <offset> <size>` of
   `rootfs 0x340000 0x200000`, `app 0x540000 0x3E0000`, `swann 0x920000 0x180000`, `data 0xAA0000 0x500000`:
```

### 1d. Other components' documents after integration (documentation only)

- `sdimage/regdb/INTEGRATION.md` section 5 lists iwconfig and fw_printenv among the stock GPL
  binaries that remain in the image; after 1a they do not. Against its current content (sha256
  `58114219562ed765…`):

  ```diff
  --- a/sdimage/regdb/INTEGRATION.md
  +++ b/sdimage/regdb/INTEGRATION.md
  @@ -311,8 +311,8 @@
   | `build_regdb.sh`, `build_without_step1.sh`, `regdb_check.py`, `tests/*` | `LicenseRef-cctv-sd-own-work` | no | - |
   | removed: `rtl8192cufw_TMSC.bin` | Realtek redistributable firmware (closed) | not any more | one closed blob fewer, whose licence text the stock image never carried |
   
  -Stock GPL / LGPL binaries that remain in the image (wpa_supplicant with wolfSSL, iwconfig,
  -fw_printenv, uClibc-ng, libgcc_s) are unchanged by this component; their vendor-side source
  +Stock GPL / LGPL binaries that remain in the image (wpa_supplicant with wolfSSL, uClibc-ng,
  +libgcc_s; tools-c replaced iwconfig and fw_printenv) are unchanged by this component; their vendor-side source
   obligations are what `GPL_SOURCE_REQUEST.md` asks Swann for (items listed from STOCK_AUDIT.md step 4).
   
   ## 6. What was verified, and how
  ```
- `sdimage/wpa/INTEGRATION.md` names the pre-review S99network (`92b1bf85…`) and says S99network
  "would never see a connection" without cctv-wpa: now it is `4d155e3c…`, which falls back to
  iwconfig (only an image that has neither tool cannot see a connection). Its optional S99network
  comment fix (the "stock wpa_supplicant 2.11" line in the setup-mode header) still applies (that
  text is unchanged; patch reports an offset of 13 lines).
- No change needed: `GPL_SOURCE_REQUEST.md` (it lists what Swann's firmware contains, which still
  includes iwconfig and the U-Boot env tools); `sdimage/libs/tests/run_tests.sh` (its
  `/bin/iwconfig` and `/bin/fw_printenv` are those of the stock `dump/sd/rootfs.bin` it unpacks,
  not of our image); `STOCK_AUDIT.md` (a dated audit; its "three stock programs are left" becomes
  one - wpa_supplicant - when the main session updates it).

## 2. On-camera RAM-test checklist

**Baseline first**, on the camera as it is now (stock fw_printenv), over SSH or the maintenance
console - the environment on flash does not change between the two boots:

```
fw_printenv | md5sum                  # note the hash
fw_printenv | wc -l                   # note the count (34 in the flash dump)
cat /sys/class/net/wlan0/address      # note the MAC
md5sum /mnt/persist/cctv/wpa.conf     # note it (step 7d must leave it unchanged)
```

**RAM test** of an image built with 1a (`sd_boot.py stage ...`, `testboot --from-sd`: serial
console; the watchdog is not armed in a testboot). Steps 1-6 are passive; step 7 takes the camera
off the LAN for up to about 2 minutes at a time (RAM test only, never on the flashed camera).

1. Boot log on the console: S04gpio prints `[sd] gpio: wlan0 MAC from the U-Boot environment: <MAC>`
   (the baseline MAC); no `Bad CRC`, `Cannot open`, `Cannot get MTD information` or `Error` line
   from fw_printenv; no `cctv-wpa missing` and no `neither cctv-wpa nor iwconfig` from S99network.
2. Files:
   ```
   ls -l /bin/fw_printenv /usr/sbin/cctv-wpa /bin/iwconfig
       -> 19148 and 17092 bytes; "/bin/iwconfig: No such file or directory"
   sha256sum /bin/fw_printenv /usr/sbin/cctv-wpa /usr/share/licenses/cctv-tools/LICENSES
       -> the values in section 4
   ```
3. fw_printenv:
   ```
   fw_printenv | md5sum        -> the baseline hash (byte-identical output)
   fw_printenv | wc -l         -> the baseline count
   fw_printenv bootdelay       -> bootdelay=1
   fw_printenv -n bootdelay    -> 1
   fw_printenv bootarg_mtdparts            -> the partition list with "ro" (as sd_boot.py flash wrote it)
   fw_printenv no_such; echo $?            -> ## Error: "no_such" not defined   then 1
   fw_printenv -v              -> fw_printenv (cctv-sd, read-only; output as U-Boot 2020.01's fw_printenv)
   fw_printenv | grep wlan_mac | awk -F '=' '{print $2}'     -> the baseline MAC
   ifconfig wlan0 | grep HWaddr                              -> the same MAC (S04gpio set it)
   ls /var/lock                -> no fw_printenv.lock (the stock tool created one)
   ```
   `dmesg`: nothing new about mtd (ours opens `/dev/mtd1` read-only, asks MEMGETINFO - the stock
   tool asked the same - and reads 64 KiB).
4. cctv-wpa and the network manager:
   ```
   cctv-wpa STATUS; echo $?    -> bssid=<router>, freq=..., ssid=<home network>, id=0, mode=station,
                                  ..., wpa_state=COMPLETED, ip_address=<camera>, address=<MAC>;  0
   cctv-wpa PING               -> PONG
   cctv-wpa SIGNAL_POLL        -> RSSI=..., LINKSPEED=..., ...
   cctv-wpa -i nosuch STATUS; echo $?
       -> cctv-wpa: wpa_supplicant is not running: /var/run/wpa_supplicant/nosuch: No such file or directory
          then 3, at once
   ls /var/run/cctv-wpa-* 2>/dev/null; sleep 5; ls /var/run/cctv-wpa-* 2>/dev/null
       -> nothing, or a name that is not in both lists (S99network's own check holds one for a
          moment every 10 s; a file that stays is a leak)
   cat /tmp/net_mode           -> station (within about a minute of boot)
   cat /tmp/net.log            -> the usual start-up lines; no "not associated - restarting Wi-Fi" after
                                  the first join, no "cctv-wpa missing", no "not found"
   ```
   `/api/debug` from the LAN: Wi-Fi connected, `router_ping` with no losses, the net log tail as
   above.
5. **STATUS latency**, measured for the whole soak (step 6). Paste on the console (it adds a few
   short processes per second; `touch /tmp/lat.stop` ends it):
   ```
   ( n=0; max=0; while [ ! -e /tmp/lat.stop ]; do a=$(cut -d' ' -f1 /proc/uptime);
     cctv-wpa STATUS >/dev/null; rc=$?; b=$(cut -d' ' -f1 /proc/uptime); n=$((n + 1));
     d=$(awk -v a=$a -v b=$b 'BEGIN { printf "%.2f", b - a }'); max=$(awk -v m=$max -v d=$d 'BEGIN { print (d > m) ? d : m }');
     echo "calls=$n max_s=$max" > /tmp/lat.now;
     awk -v d=$d -v rc=$rc 'BEGIN { exit !(d >= 1 || rc != 0) }' && echo "$a rc=$rc took=${d}s" >> /tmp/lat.log;
     sleep 1; done ) &
   ```
   While it runs: stream `/live/HD` for at least 10 minutes, and start a network scan on the web
   page's Wi-Fi settings a few times (onvifd: SCAN, then SCAN_RESULTS 4 s later). Then
   `cat /tmp/lat.now /tmp/lat.log` -> about one call per second, `max_s` well under 1 (the
   /proc/uptime resolution is 0.01 s), no `/tmp/lat.log` lines. Any line (a call of 1 s or more, or
   rc 4 = no reply in 3 s): report it with the time; one unanswered check is tolerated by design,
   a habit of them is not.
6. **Soak** at least 2 h (group-key renewals are typically hourly; some routers also renew the
   pairwise key): `grep -c -e 'restarting Wi-Fi' -e 'restarting the IP setup' /tmp/net.log` must
   stay 0, `grep -c 'still counted as joined' /tmp/net.log` should stay 0 (each line is one STATUS
   without a reply in 3 s: tolerated once, but report it), `/tmp/net_ping` must show no losses
   beyond the usual.
7. **The reconnect decisions** (active; note the time of each and watch `/tmp/net.log`):
   - a. wpa_supplicant answers late once (stopped for 14 s, then continued: the 3 s timeout of one
     check passes, the next check gets its reply):
     ```
     p=$(pidof wpa_supplicant); kill -STOP $p; sleep 14; kill -CONT $p; sleep 12; tail -n 3 /tmp/net.log
         -> exactly one new "no reply from wpa_supplicant (cctv-wpa exit 4) - still counted as joined",
            no "restarting"; cat /tmp/net_mode -> station; the video did not stop
     ```
     (Do not leave it stopped: a stopped wpa_supplicant ignores the SIGTERM of S99network's
     restart, so the restart could not replace it until it is continued. If the router happens
     to renew the group key in those 14 s, it may drop the camera once: a normal reconnect
     follows, `not associated - restarting Wi-Fi`.)
   - b. wpa_supplicant killed: `killall wpa_supplicant` -> within about 10 s `not associated -
     restarting Wi-Fi`; within about 45 s `cat /tmp/net_mode` -> station, `ifconfig wlan0` -> the
     same address (DHCP renews the lease), `cctv-wpa STATUS` -> COMPLETED.
   - c. optional, if the router can be switched: its Wi-Fi off for about a minute, then on -> one
     or more `not associated - restarting Wi-Fi`, then station with the same address within about
     a minute of the router's return.
   - d. a join with a wrong password (`try_network`): on the web page's Wi-Fi settings, join the
     home network (or another one) with a wrong password. The page loses the camera for about
     80 s + 15 s; then `/tmp/net.log` -> `trying network "<ssid>"`, then `Could not join "<ssid>" -
     check the password, or move the camera closer to the router` (the page shows it too), and the
     camera is back on its old network: `cat /tmp/net_mode` -> station, the same address,
     `md5sum /mnt/persist/cctv/wpa.conf` -> the baseline value, `ls /mnt/persist/cctv/wpa.conf.try`
     -> No such file.
8. Vendor app: it reads the MAC with the same `fw_printenv | grep wlan_mac` pipeline;
   `grep -i -e mac -e wlan /var/log/main/current | head` should show the same values as on a
   previous boot and no new errors (which lines it prints there was not checked offline).
9. Optional, only when the camera may be off the LAN for a few minutes (console only; nothing is
   written to flash): the hotspot path without a factory reset.
   ```
   for p in $(ps | grep '[S]99network start' | awk '{print $1}'); do kill $p; done
   sed '/^case "\$1" in$/,$d' /etc/init.d/S99network > /tmp/netf.sh && . /tmp/netf.sh
   echo $WIFI_CHECK            -> cctv-wpa
   stop_all; ap_start; tail -n 1 /tmp/net.log
       -> ... setup hotspot "CCTV-Setup-XXXX" mode=AP wpa_state=COMPLETED     (v0.7 logged "Mode:Master")
   cctv-wpa STATUS     -> bssid=<camera MAC>, ssid=CCTV-Setup-XXXX, mode=AP, wpa_state=COMPLETED
   (a phone lists the open network CCTV-Setup-XXXX)
   ap_stop
   ```
   If the log says `mode=none wpa_state=...` after ~16 s instead, the AP never reached COMPLETED on
   this driver: the v0.7 check (interface in AP mode) would have passed earlier - report it. Then
   end the RAM test the usual way (the main session's `sd_boot.py reboot-catch`), not with a bare
   `reboot` typed here: the watchdog is not armed in a testboot, and a reboot that hangs stays hung
   (2026-11-28: about 8 minutes, until `reset` was typed on COM52) - be ready to send `reset`.

## 3. Behaviour changes, risks, rollback

**Network checks (cctv-wpa + S99network)**
- "Joined" now means `wpa_state=COMPLETED` with the router's bssid (keys installed), not just the
  802.11 association that iwconfig showed. DHCP therefore starts after the 4-way handshake
  (milliseconds later; before, its first packets could not pass anyway). With a wrong password the
  error is reliably "Could not join ... check the password" (v0.7 could say "Joined but got no IP
  address" when its last look fell into a handshake). Our own hotspot and a handshake with another
  AP no longer count as joined. A key renewal on the joined link still does (see 1b).
- New dependency on wpa_supplicant answering STATUS within 3 s - softened after the review:
  - one unanswered check (cctv-wpa exit 4, or 5 = another error) right after a joined check still
    counts as joined, and logs `no reply from wpa_supplicant (cctv-wpa exit 4) - still counted as
    joined`; nothing is restarted;
  - two in a row (the station loop checks every ~10 s): the second counts as "not joined", the
    loop asks once more at once; if that one is answered (COMPLETED) and the interface still has
    its address, nothing is restarted either (before the review, this path restarted DHCP: udhcpc's
    deconfig removed the working address until the new lease);
  - three in a row (about 20-30 s without an answer): `not associated - restarting Wi-Fi`, as for a
    dead wpa_supplicant (no socket, or its stale socket: noticed at once, exit 3, never tolerated).
    v0.7 asked the driver and noticed neither (a dead supplicant only showed when the next key
    renewal failed).
  - Remaining risk: a stock wpa_supplicant that regularly stalls for over 3 s on this driver (not
    measured yet: section 2 steps 5-6). Levers if needed: S99network can pass `-t` to cctv-wpa
    (e.g. `-t 8000`), or tolerate more misses.
- A wpa_supplicant that hangs and does not die from S99network's SIGTERM (`killall`): hostap's own
  eloop ends itself 2 s after SIGTERM when its loop is stuck (inferred from the hostap source:
  `eloop_handle_alarm`); one stuck inside a kernel call cannot be killed by anyone - then the
  restarts repeat (each new instance fails: its control socket is still taken) while the driver
  keeps the existing link, as with v0.7 (inferred; not testable offline).
- Polling loops are longer while wpa_supplicant runs but does not answer: each poll then waits 3 s
  for the reply plus its 1 s pause. `wait_link N` takes about 4N s (station start 40 -> ~160 s
  before Wi-Fi is restarted, the restart's 30 -> ~120 s, a join from the web page 75 -> ~5 min),
  the hotspot wait 15 polls -> ~60 s (measured offline: `wait_link 5` against a silent
  wpa_supplicant ~20 s). With a responsive or a dead wpa_supplicant (exit 3 is immediate) the
  timing is v0.7's. v0.7 never noticed a silent wpa_supplicant at all.
- The hotspot wait now ends when the AP is enabled (`mode=AP`, `COMPLETED`), not when the interface
  type changed; it may end a little later, still within 15 polls (see the line above for a silent
  wpa_supplicant). Its log line reads `mode=AP wpa_state=COMPLETED` instead of `Mode:Master`;
  nothing parses it (only the `/api/debug` net log shows it).
- An image without cctv-wpa uses the v0.7 checks unchanged (plus the `has_ip` guard and the
  start-up line); an image with neither tool logs an error at boot and cannot see a connection.
- Works unchanged with the planned own wpa_supplicant build (step 2 #1): STATUS is upstream code,
  the socket path stays `/var/run/wpa_supplicant/wlan0`.
- Client socket `/var/run/cctv-wpa-<pid>` (tmpfs): removed on every exit and on HUP/INT/QUIT/TERM;
  after a SIGKILL the file stays until a later run gets the same pid (then it is replaced).

**fw_printenv**
- Bad CRC: an error (`## Error: bad CRC in the U-Boot environment on /dev/mtd1 - not printed
  (U-Boot itself boots with its built-in default environment then)`, exit 1) instead of the
  compiled-in default environment (stock: warning + default, exit 0). Never silently wrong data.
  For S04gpio and the vendor app the result is the same: the stock default has no `wlan_mac`, so
  both leave wlan0 with the dongle's own MAC (verified with two corrupted copies of the real env).
- A character device must be an MTD of a type U-Boot's tool accepts (NOR, NAND, DataFlash, UBI
  volume), checked with MEMGETINFO as the stock tool does, with its messages; it is then read in
  one piece (no NAND bad-block skipping: a bad block in the area gives a bad CRC; the camera's
  flash is NOR). `/dev/ubiX_Y` volumes are not supported (the stock tool has a UBI mode).
- No `/var/lock/fw_printenv.lock` (nothing else uses it; `/bin/fw_setenv` is our no-op script).
- Refused (exit 1, message + usage): `-c`, `-l`, `-a`, `-s` (no caller uses them); a config with two
  device lines (redundant environment; the camera has one copy). `-h` prints the help (stock: error,
  a U-Boot bug). An area whose last entry has no NUL: error (stock reads past its buffer). A short
  read says `short read (N of 65536 bytes)` (stock: `Success`). `-v` prints our own version line.
  Everything else - output, messages, exit codes, buffering - is the stock tool's (section above).

**Rollback**: everything is RAM-tested first; if anything is off, reboot (the flashed image is
untouched). After flashing: revert 1a and rebuild - the overlay's S99network then uses its v0.7
fallback (an image without cctv-wpa, tested offline) - RAM-test, flash; or restore S99network from
`release/v0.7/rootfs.sq` (sha256 `6fb99f56…`) as well; or flash the v0.7 `rootfs.sq` (sha256
`cf85eba2…`). The two parts can be reverted separately: to keep the stock fw_printenv, drop the
`install ... fw_printenv` line and its `-v` check from 1a and `fw_printenv` from its hash loop;
to keep iwconfig, drop the `rm -f "$R/bin/iwconfig"` line (S99network then still uses cctv-wpa).

## 4. Sizes and SHA-256

| Artifact | Bytes | Packed alone (xz -9e / squashfs 64K blocks) | SHA-256 |
|---|---|---|---|
| `build/cctv-wpa` | 17,092 | 8,612 B / +8 KiB | `6d7326478222dd53984f8aab855e4b30b534711d38c4c76fb597f670e158e153` |
| `build/fw_printenv` | 19,148 | 9,600 B / +8 KiB | `677063d3aa600ecd8081840a36195f51b4e2acd1785f0486e7b477aefc50365f` |
| `build/LICENSES` | 9,514 | 3,400 B / within the padding | `6862d3e71f52909ac0b52b5bb3fb70db3f8c4418c1288180c54a6f5c20314e16` |
| `cctv-wpa.c` (source) | | | `301b3cb81b1b4c808e33a64bed6fa7a435321ef3cacb48dc04428beb01b68d62` |
| `fw_printenv.c` (source) | | | `6f61c9ecd6cbef3d370823bf9749535132916b4de365b8e681409d0feb627955` |
| removed: `/bin/iwconfig` | 50,704 | 16 KiB | `18b444b535542f7b…` (stock) |
| replaced: stock `/bin/fw_printenv` | 27,568 | 16 KiB | `5bca604f8d469b41…` (stock) |
| `S99network` | 11,085 (v0.7) -> 15,020 | 5,340 B | `6fb99f56…` -> `4d155e3c1fee1696cd02d5823692cf400f3bb18a355b0624a339ea1eccd17b60` |

Net: -32,518 bytes unpacked (binaries -42,032, LICENSES +9,514; S99network as in the tree in both).
Measured with `tests/test_integration.sh` on the current tree (both images built from the same
inputs, the final S99network in both): image file (4 KiB padded) **1,654,784 -> 1,646,592 bytes
(-8,192)**, limit 2,097,152. The saving is small because xz packs the dynamic stock binaries well
and ours carry their own (small) libc parts; the real gain is two fewer uClibc users (only the
stock wpa_supplicant and the app partition remain). RAM: each cctv-wpa or fw_printenv run is a
short-lived static process (64 KiB reply buffer, 4 KiB stdout buffer; fw_printenv allocates the
64 KiB environment).

## 5. Licences

| Part | Licence (SPDX) | Shipped? | Obligation, and how it is met |
|---|---|---|---|
| `cctv-wpa.c`, `fw_printenv.c`, `build.sh`, `zig_tree.py`, `tests/*` | MIT (our code, SPDX header in each file) | the two binaries | the MIT notice: section 1 of `/usr/share/licenses/cctv-tools/LICENSES` |
| musl libc 1.2.5, as bundled in zig 0.17.1 | MIT (plus the compatible notices in its COPYRIGHT) | statically linked into both | its `COPYRIGHT`, copied verbatim from the checked zig tree by build.sh: section 2 of the same file (in the image by 1a) |
| zig compiler-rt (`__aeabi_uldivmod`, `__udivmoddi4`: 64-bit division, in fw_printenv only) | MIT (Zig contributors) | statically linked | zig's `LICENSE`, verbatim: section 3 of the same file |
| zig 0.17.1 (compiler, `ziglang` wheel) | MIT | build tool only | none |
| Removed: Wireless-Tools 29 `iwconfig` | GPL-2.0 | no longer (by 1a) | one GPL binary less without source |
| Replaced: U-Boot 2020.01 `fw_printenv` | GPL-2.0-or-later | no longer | one GPL binary less without source |

onvifd, BusyBox and Dropbear in the image are static musl builds from the same zig 0.17.1 and ship
no musl notice of their own yet; `/usr/share/licenses/cctv-tools/LICENSES` carries the same musl
1.2.5 COPYRIGHT, so the integrator may point to it for them too, or move it to a shared
`/usr/share/licenses/musl/` (their components' files, not changed here).

No code was copied: fw_printenv is written from scratch against U-Boot 2020.01's documented
behaviour and checked against the stock binary as a black box (its messages are reproduced for
compatibility); cctv-wpa implements the wpa_supplicant control-socket protocol (hostap 2.11,
BSD-3-Clause, read as a reference). Test-only inputs, never shipped by this component: the stock
fw_printenv and uClibc (LGPL-2.1) from `dump/sd/rootfs.bin`, the camera's environment from
`dump/flash_full.bin` (private, extracted per run and deleted), the image's BusyBox (GPL-2.0),
qemu-user (GPL-2.0), Python (PSF-2.0).

## v0.8 integration (2026-11-29)

Integrated into cctv-sd v0.8: 1a applied to `sdimage/build.sh` with `-F0` (an offset, no fuzz: other components'
blocks sit above it); S99network as delivered, plus the wpa component's comment fix (its 1b); 1c (README) applied.
1d: the regdb sentence was not edited (in v0.8 wpa_supplicant is replaced too and the C runtime is rebuilt;
regdb's v0.8 note says so), the wpa document is unchanged. `tests/test_integration.sh` handles the integrated tree:
when 1a reverse-applies to `sdimage/build.sh` (no fuzz; an offset is fine) the "current tree" build is that
build.sh without 1a and the "with 1a" build is `sdimage/build.sh` itself; its scratch view links every input folder
the integrated build.sh reads; the expected file-list difference names `/usr/share/licenses` itself only when no
other component puts a licence there (the wpa component does, in both images). `tests/run_all.sh`: ALL TESTS PASSED
(36 mutants, 36 caught). RAM test: `sdimage/V08_RAMTEST.md` (A1, A2, A6).
