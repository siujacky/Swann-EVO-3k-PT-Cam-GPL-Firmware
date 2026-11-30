# wpa_supplicant 2.12 (static, our build) for cctv-sd — integration notes

STOCK_AUDIT.md section 3, step 2 #1: replace the stock `/bin/wpa_supplicant` (vendor build of 2.11,
1,799,672 bytes, dynamic uClibc, wolfSSL 5.9.1 — GPL-3.0 — linked in) with our own static build.

| | stock `/bin/wpa_supplicant` | ours (`sdimage/wpa/wpa_supplicant`) |
|---|---|---|
| version | 2.11 (vendor build, `.config` unknown) | **hostap 2.12** (w1.fi release, signed) + one default set back to 2.11's (below) |
| linkage | dynamic, uClibc-ng 1.0.48 | **static**, musl (zig 0.17.1), ARMv7 Cortex-A7 hard-float, `-Os`, stack protector |
| crypto | wolfSSL 5.9.1 (GPL-3.0) | hostap's own (no OpenSSL / wolfSSL; libtommath not linked) |
| netlink | libnl-tiny (vendor copy) | libnl-tiny `40493a655d8c` (= OpenWrt's pin), LGPL-2.1 |
| drivers | nl80211, wext | nl80211, wext |
| features | + SAE, OWE, FILS, FT, EHT-MLO, EAP-TLS | control socket, AP mode, PSK/open, WPA/WPA2, TKIP + CCMP, PMF-capable; **no** EAP, WPS, P2P, DPP, mesh, SAE, OWE, FILS, FT, D-Bus |
| diagnostics | none (`CONFIG_NO_STDOUT_DEBUG`) | messages on `-d`/`-dd`, `-f <file>` (silent under `-B`, as S99network runs it) |
| size / packed alone | 1,799,672 B / 753,664 B | **1,017,372 B / 434,176 B** |
| SHA-256 | `e3ad2108d96ae924164ac91cf7146829dcb958d3e1766076ca3e8b144ba148b9` | `8a959ac280b0e73ec25705b4bbf5d1ea337ed6a5c44cb7768b24867c4e93d209` |

Nothing else changes for the rest of the system: same path (`/bin/wpa_supplicant`), same process name
(S99network's `killall`, onvifd's `proc_running()` and `bindlocal.so`'s `protected_pid()` match it),
same command line, same configuration keywords, same control socket and reply formats, and the same
IP-level behaviour as the stock binary (2.12's new multicast filter stays off, see below). The
current S99network (sha256 `4d155e3c1fee1696cd02d5823692cf400f3bb18a355b0624a339ea1eccd17b60`) needs
**no change**.

## Why 2.12 (and not 2.11)

* It is the current upstream release (2026-08-07, 16 weeks old), signed by the w1.fi release key;
  Buildroot's package hash file lists the same tarball SHA-256. Future upstream fixes are made
  against it.
* Fixes since 2.11 that matter for a device that parses every beacon in range: EHT element
  validation fixes ("could enable DoS attacks"), PMKSA-cache context enforcement. (2.12's SAE and mesh
  fixes do not apply: neither is compiled in.)
* On this camera's driver both versions drive the same nl80211 commands. The RTL8188FU driver
  declares `WIPHY_FLAG_HAVE_AP_SME` (checked in the kernel image: `rtw_wiphy_alloc` sets
  wiphy->flags |= 0xe24000, bit 17), so 2.11 never used the monitor-interface AP path that 2.12
  removed; it implements `connect` (no `auth`/`assoc`), so both versions use `NL80211_CMD_CONNECT`
  (tested offline with `force_connect_cmd=1`, see section 6). The function bodies did change
  (`nl80211_connect_common`, `wpa_driver_nl80211_set_key`, `_set_ap`, `_scan`: mostly MLO /
  proximity-ranging / vendor-gated additions and refactoring). The one functional change found in
  the key path — 2.12 adds `NL80211_KEY_TYPE=GROUP` when a group key is deleted *together with a
  station address* — is not reached in this build: every compiled group-key deletion passes no
  address (checked in the compiled sources). Control-socket reply size (4096) and the STATUS /
  SCAN_RESULTS / SIGNAL_POLL formats are unchanged.
* **2.12's new multicast filter is set back to 2.11's behaviour at build time.** 2.12 turns the
  "hole 196" filter on for every network: after association it writes `1` to
  `/proc/sys/net/ipv4/conf/wlan0/drop_unicast_in_l2_multicast`, and the kernel then drops
  IP-*unicast* packets that arrive in Wi-Fi broadcast/multicast frames. It guards against another
  station that knows the network key forging such frames; on a home network such a station can
  reach the camera directly anyway, so the gain is small. The cost is a behaviour change that cannot
  be tested offline: a DHCP server that answered a renewal in an L2-broadcast frame with the camera's
  unicast IP (not RFC 2131 behaviour; whether the owner's router does anything like it cannot be
  known offline) would see its answers dropped — BusyBox 1.38's udhcpc receives renewals on the
  kernel's UDP socket (`LISTEN_KERNEL`, dhcpc.c) and would then only renew in REBINDING (raw socket)
  in the last 30 s of each lease. So `build_wpa.sh` changes one line of the hostap source:
  the default of `drop_unicast_ip_in_l2_multicast` in `wpa_config_set_network_defaults()` goes back
  from true to false (checked and recorded in `build-info.txt`; 2.11 set the filter only for
  Passpoint networks, i.e. never here). Tested offline: the sysctl stays `0` after joining; with
  2.12's default (`filter-on` mutant) that check fails. The filter still exists per network:
  `drop_unicast_ip_in_l2_multicast=1` in a network block turns it on (tested: `1` while joined, `0`
  once wpa_supplicant stops). onvifd regenerates `wpa.conf` from fixed keys (setup page, web UI,
  restore), so turning it on for good would need an S99network change (`wpa_start` adding the line to
  `/tmp/wpa.conf`) or a build without the source change.
* 2.12 adds a configuration check mode (`wpa_supplicant -c FILE` without `-i`), used by the tests.
* Fallback: `WPA_VER=2.11 WPA_OUT=<dir> build_wpa.sh` builds the pinned, signed 2.11 release with the
  same configuration (no source change: 2.11's default is already off; built offline: 956,596 bytes,
  sha256 `51e98746…980f`, the same binary again after this round's build-script change; it passes
  build_wpa.sh's checks — configuration, static, drivers, options,
  `-v`; **not** run through the test suites: 2.11 has no config check mode, and the radio tests were
  run on 2.12 only).

## 1. Changes to files this component does not own

### 1a. `sdimage/build.sh` — required

**v0.8: applied** (section "v0.8 integration" at the end); do not apply it again. In v0.8 kmod's module block
sits between the regdb block and this one, so the delivered diff further below no longer finds its context in a
row, and with `patch`'s default fuzz (2) it would apply a **second** time. The integrated state, made against the
v0.8 build.sh (a forward `patch` refuses it as previously applied; `patch -R -p1` takes the block out exactly,
`-F0`; the added lines are the delivered ones):

```diff
--- a/sdimage/build.sh
+++ b/sdimage/build.sh
@@ -126,6 +126,22 @@
     { echo "ERROR: S97media does not load /lib/modules/cctv with the crash guard (kmod/INTEGRATION.md)"; exit 1; }
 echo "   + /lib/modules/cctv/{motor,gpio_driver}.ko (GPL-2.0; source and build: kmod/)"
 
+echo "== wpa_supplicant (byte-exact copy; built by wpa/build_wpa.sh: hostap 2.12, static, replaces the stock 2.11)"
+# The stock binary is a dynamic uClibc build with GPL-3.0 wolfSSL inside; ours is static musl with
+# hostap's own crypto (nl80211 + wext, control socket, AP mode; no EAP / WPS / P2P / SAE). Same path
+# and name: S99network, onvifd (proc_running) and bindlocal.so (protected_pid) find it as before.
+want=$(sed -n 's/\r$//; s/^binary: [0-9]* bytes, static, stripped, sha256 \([0-9a-f]\{64\}\)$/\1/p' "$HERE/wpa/build-info.txt")
+have=$(sha256sum < "$HERE/wpa/wpa_supplicant" | cut -d' ' -f1)
+[ -n "$want" ] && [ "$have" = "$want" ] || { echo "ERROR: wpa/wpa_supplicant does not match wpa/build-info.txt"; exit 1; }
+install -m 755 "$HERE/wpa/wpa_supplicant" "$R/bin/wpa_supplicant"
+v=$(qemu-arm-static "$R/bin/wpa_supplicant" -v 2>&1 | sed -n '1s/^wpa_supplicant v\([0-9.]*\)$/\1/p')
+[ "$v" = 2.12 ] || { echo "ERROR: /bin/wpa_supplicant does not run (got '$v')"; exit 1; }
+ph=$(readelf -lW "$R/bin/wpa_supplicant")
+case "$ph" in *INTERP*) echo "ERROR: /bin/wpa_supplicant is not static"; exit 1 ;; esac
+install -d "$R/usr/share/licenses/wpa_supplicant"
+install -m 644 "$HERE/wpa/LICENSES" "$R/usr/share/licenses/wpa_supplicant/LICENSES"
+echo "   ~ /bin/wpa_supplicant (wpa_supplicant $v, static), + /usr/share/licenses/wpa_supplicant/LICENSES"
+
 echo "== video watermark (byte-exact copy; made with tools/make_logo.py)"
 install -d "$R/etc/cctv"
 for f in logo_960x720.argb:13536 logo_3k.argb:60800; do
```

The delivered diff, against the then current file (sha256 `e888350658ae447e50d5eb2f2c5b9001ea1c9bf2c2086c541903767b26c929f2`).
It installs the binary over the stock one (after checking it against `build-info.txt`), checks that
it runs and is static, and installs the licence file (LGPL-2.1 / BSD / MIT notices travel with the
image).

```diff
--- a/sdimage/build.sh
+++ b/sdimage/build.sh
@@ -111,6 +111,22 @@
         "$R/lib/firmware/"
 echo "   + /lib/firmware/{regulatory.db,regulatory.db.p7s,LICENSE.wireless-regdb} ($(sed -n 1p "$HERE/regdb/build-info.txt" | cut -d' ' -f1-2), ISC)"
 
+echo "== wpa_supplicant (byte-exact copy; built by wpa/build_wpa.sh: hostap 2.12, static, replaces the stock 2.11)"
+# The stock binary is a dynamic uClibc build with GPL-3.0 wolfSSL inside; ours is static musl with
+# hostap's own crypto (nl80211 + wext, control socket, AP mode; no EAP / WPS / P2P / SAE). Same path
+# and name: S99network, onvifd (proc_running) and bindlocal.so (protected_pid) find it as before.
+want=$(sed -n 's/\r$//; s/^binary: [0-9]* bytes, static, stripped, sha256 \([0-9a-f]\{64\}\)$/\1/p' "$HERE/wpa/build-info.txt")
+have=$(sha256sum < "$HERE/wpa/wpa_supplicant" | cut -d' ' -f1)
+[ -n "$want" ] && [ "$have" = "$want" ] || { echo "ERROR: wpa/wpa_supplicant does not match wpa/build-info.txt"; exit 1; }
+install -m 755 "$HERE/wpa/wpa_supplicant" "$R/bin/wpa_supplicant"
+v=$(qemu-arm-static "$R/bin/wpa_supplicant" -v 2>&1 | sed -n '1s/^wpa_supplicant v\([0-9.]*\)$/\1/p')
+[ "$v" = 2.12 ] || { echo "ERROR: /bin/wpa_supplicant does not run (got '$v')"; exit 1; }
+ph=$(readelf -lW "$R/bin/wpa_supplicant")
+case "$ph" in *INTERP*) echo "ERROR: /bin/wpa_supplicant is not static"; exit 1 ;; esac
+install -d "$R/usr/share/licenses/wpa_supplicant"
+install -m 644 "$HERE/wpa/LICENSES" "$R/usr/share/licenses/wpa_supplicant/LICENSES"
+echo "   ~ /bin/wpa_supplicant (wpa_supplicant $v, static), + /usr/share/licenses/wpa_supplicant/LICENSES"
+
 echo "== video watermark (byte-exact copy; made with tools/make_logo.py)"
 install -d "$R/etc/cctv"
 for f in logo_960x720.argb:13536 logo_3k.argb:60800; do
```

Placement: right after the (Wi-Fi) regulatory-database block, an anchor no other pending hunk uses.
Checked with `patch` on copies of the current file: alone it applies with no fuzz and no offset;
stacked in four orders with the current pending `build.sh` hunks of tools-c and libs (1, then 2)
from their INTEGRATION.md and of kmod (`kmod/integration/build.sh.diff`) and enable_sensor
(`enable_sensor/integration/B-build.sh.diff`), every hunk applies **without fuzz** (ours only moves
by kmod's 15 lines when kmod's hunk, which sits above it, goes in first), `bash -n` clean each time.
(The fuzz the review saw came from the old shared anchor, the `== SSH server` line.) It also puts the
static binary in place before libs' "C runtime" block, whose step-2 hunk scans the tree for
programs that still need uClibc and expects wpa_supplicant to be static by then.

Verified: applied to a copy of the current build.sh and run as a test build (`OUT`/`WORK` under
`~/s12-wpa/`, never `sdimage/out/`): it passes all of build.sh's own checks; the image's
`/bin/wpa_supplicant` and `/usr/share/licenses/wpa_supplicant/LICENSES` are byte-identical to the
artifacts, and the only new paths in the image are `/usr/share/licenses/wpa_supplicant/LICENSES` and
its two directories; **rootfs.sq 1,654,784 → 1,347,584 bytes** (−307,200; limit 2,097,152) with
today's tree (build.sh `e8883506…`, regdb included). After this hunk the rootfs programs that still
need uClibc are `/bin/iwconfig` and `/bin/fw_printenv` (tools-c replaces both).

### 1b. `sdimage/overlay/etc/init.d/S99network` — no change required (optional comment fix)

Every invocation and keyword it uses is supported and was exercised with the real script functions
(see section 6) — against the current file (sha256 `4d155e3c1fee1696cd02d5823692cf400f3bb18a355b0624a339ea1eccd17b60`,
15,020 bytes: STATUS through `cctv-wpa`, one missed reply tolerated, iwconfig fallback). Its comment
still credits the stock binary; optional:

```diff
--- a/sdimage/overlay/etc/init.d/S99network
+++ b/sdimage/overlay/etc/init.d/S99network
@@ -231,7 +231,7 @@
 # ------------------------------------------------------------------ setup mode
 # ap_start / ap_stop: the camera's own open hotspot "CCTV-Setup-XXXX" on $IF at
 # 192.168.4.1/24. The RTL8188FU driver does AP mode itself (cfg80211, AP SME) and the
-# stock wpa_supplicant 2.11 has AP support (mode=2) - the same way the stock firmware ran
+# wpa_supplicant (2.12, sdimage/wpa) has AP support (mode=2) - the same way the stock firmware ran
 # its pairing hotspot. The radio is either a hotspot or a client, never both at once.
 # Open like the stock pairing AP: it only exists after a factory reset at the camera.
 AP_PID=/var/run/wpa_ap.pid
```

S99network reads every link state (`associated`, `ap_up`) with tools-c's `cctv-wpa`; the tests used
its current ARM build (sha256 `6d7326478222dd53984f8aab855e4b30b534711d38c4c76fb597f670e158e153`).
In an image without tools-c's hunk, S99network falls back to the stock `/bin/iwconfig` (the v0.7
checks: they ask the driver, not wpa_supplicant); that path was not tested offline (qemu-user cannot
pass wext ioctls). Integrate tools-c together with (or before) this component.

### 1c. `sdimage/onvif/wpactl_min.c` — optional (onvifd's owner decides): restore the `wpa3_only` flag

This build has no SAE, so `rsn_key_mgmt_to_bitfield()` does not know the SAE AKM and a WPA3-only
network shows up in SCAN_RESULTS as `[WPA2--CCMP][SAE-H2E][ESS]` (seen in the hwsim run) instead of
the stock build's `[WPA2-SAE-CCMP]`. onvifd then classifies it as ordinary WPA2 (`security=1`,
`wpa3_only=false`) in `/api/wifi/scan` and `/api/setup/info`. Nobody sees the difference today: no web
page reads `wpa3_only` (`setup.html` and `index.html` use only `security`, for the lock icon). The
setup page offers such a network like any other and the join fails with the usual "Could not join …"
error (no safety issue: cctv-sd never could join WPA3-only networks; README "Known limits"). WPA2/WPA3
transition networks are unaffected (`[WPA2-PSK-CCMP]`, joined with WPA2-PSK; tested). To get the flag
back (a page would also have to show it), an empty AKM list can count as "not joinable":

Against the current file (sha256 `a82c3ff5a98d4c3768d22f3c9746a834ad382934ec45abe24df9338c2a4dde30`;
`patch --dry-run` applies it cleanly):

```diff
--- a/sdimage/onvif/wpactl_min.c
+++ b/sdimage/onvif/wpactl_min.c
@@ -375,7 +375,12 @@
         for (size_t i = 0; i < sizeof protos / sizeof *protos; i++) {
             size_t pl = strlen(protos[i]);
             if (n >= pl && !memcmp(t, protos[i], pl)) {
-                f |= F_RSN | akm_flags(t + pl, t + n);
+                int a = akm_flags(t + pl, t + n);
+                /* "[WPA2--CCMP]": no AKM this wpa_supplicant knows (cctv-sd's build has no SAE,
+                 * OWE, FILS or FT - a WPA3-only network looks like this): the camera cannot
+                 * join it, so mark it like the "[WPA2-SAE-CCMP]" of a build with SAE */
+                if (!a && n > pl && t[pl] == '-') a = F_SAE;
+                f |= F_RSN | a;
                 break;
             }
         }
```

Checked offline on a copy (the real file was not touched): with the real SCAN_RESULTS reply of this
binary from the hwsim run, the patched parser marks only `Wpa3Only` as `wpa3_only=1` (all other
networks unchanged), and onvifd's own `tests/wpactl_min` unit + fuzz tests pass on the patched copy
under ASan/UBSan (204 checks, 88,121 fuzz inputs, 0 violations). If it is applied, onvifd's owner
should add the `[WPA2--CCMP][SAE-H2E][ESS]` case to `test_wpactl.c`.

### 1d. Documentation — optional

* `README.md`, partition table row "rootfs": add "wpa_supplicant **2.12** (static, own build:
  `sdimage\wpa\build_wpa.sh`)"; "Building / re-flashing" step 3: "wpa_supplicant (only when changing
  it): `wsl -d Ubuntu-24.04 -- bash /mnt/c/cctv-1/sdimage/wpa/build_wpa.sh`, tests:
  `sdimage/wpa/tests/run_all.sh`".
* `STOCK_AUDIT.md` 2.4: the stock wpa_supplicant row becomes "replaced".

No change to `build_parts.sh`, `audit.sh` (its marker list finds nothing in the new binary: checked)
or any other overlay file.

## 2. On-camera checklists

### 2a. RAM test (before flashing)

Order: RAM-test boot of the new rootfs (`sd_boot.py testboot --from-sd`, serial console; nothing is
written to flash), then the steps below. Expected values are for a WPA2-PSK home network; `<…>` marks
values only the camera knows. **`/mnt/persist` is the real config partition in a RAM test: never use
the reset button (factory reset), and never submit the setup page (step 10).** The watchdog is not
armed in a RAM-test boot: a hung `reboot` stays hung (it happened once, ~8 min, 2026-11-28) — if the
camera is not back within 2 minutes, type `reset` on the serial console (U-Boot) or power-cycle it.

1. Binary: `wpa_supplicant -v` → `wpa_supplicant v2.12`; `sha256sum /bin/wpa_supplicant` →
   `8a959ac280b0e73ec25705b4bbf5d1ea337ed6a5c44cb7768b24867c4e93d209`; `ls -l /bin/wpa_supplicant` →
   1017372 bytes.
2. It runs, on nl80211 (not the wext fallback): `ps | grep '[w]pa_supplicant'` → exactly one
   `wpa_supplicant -B -D nl80211 -i wlan0 -c /tmp/wpa.conf` (≈12–20 s after "network manager
   started"; S99network waits 12 s first). If the line says `-D wext`, nl80211 failed: see step 12.
3. Association: `cctv-wpa -i wlan0 STATUS` → `bssid=<router>`, `freq=<MHz>`, `ssid=<home>`,
   `mode=station`, `pairwise_cipher=CCMP` (or TKIP on an old router), `group_cipher=…`,
   `key_mgmt=WPA2-PSK`, `wpa_state=COMPLETED`, `ip_address=<dhcp address>`, `address=<camera MAC>`.
   `cat /tmp/net_mode` → `station`; `tail /tmp/net.log` shows no "not associated - restarting
   Wi-Fi" loop.
4. Signal: `cctv-wpa -i wlan0 SIGNAL_POLL` → `RSSI=<-30..-90>`, `LINKSPEED=<n>`. Web page Debug / `GET
   /api/debug` → Wi-Fi level, `processes.wpa_supplicant: true`, `router_ping` with `lost=0` after a minute
   (`cat /tmp/net_ping`).
5. Randomness: `dmesg | grep -e 'crng init done' -e 'uninitialized urandom'` → `random: crng init
   done` is there, and no `uninitialized urandom read` line names `wpa_supplicant` (the early
   `fw_printenv` one is old news). This build takes the station's handshake nonce (SNonce) straight
   from `/dev/urandom` (`CONFIG_NO_RANDOM_POOL`). The nonces travel in clear, so this is about never
   repeating one, not about secrecy, and every later handshake (renewal, reconnect) reads fresh
   bytes. In the boot log of 2026-11-28 the crng was ready right after `[sd] init done`, probably
   before S99network's first start (it waits 12 s; not measured).
6. DHCP and 2.12's filter: `cat /proc/sys/net/ipv4/conf/wlan0/drop_unicast_in_l2_multicast` → `0`
   (2.11 behaviour, build_wpa.sh's source change). Force a renewal instead of waiting half a lease:
   `kill -USR1 $(cat /var/run/udhcpc.pid); sleep 5; date; stat -c %y /tmp/gateway` → the file time is
   from the last few seconds (udhcpc's `renew` hook rewrites `/tmp/gateway`); `ifconfig wlan0` keeps
   its address; `tail -n 3 /tmp/net.log` has no "restarting the IP setup". A forced renewal is
   udhcpc's RENEWING path: a unicast request whose answer comes through the kernel's UDP socket, the
   path an IP-level filter would touch.
7. Traffic: RTSP from the tablet/NVR; the web page; `<name>.local` resolves (mDNS); an ONVIF client's
   discovery finds the camera (WS-Discovery multicast).
8. Reconnect path (what S99network does on `router_lost` / a new network): `killall wpa_supplicant`;
   within ~40 s S99network logs "not associated - restarting Wi-Fi" and step 3 is COMPLETED again.
9. Group key renewal (offline it passes for CCMP and TKIP group keys and WPA1, section 6; the vendor
   driver's side only the camera can show: the first renewal is the first time it installs a group
   key under the second key index). Find the router's group key interval (admin page: "group key
   update interval" / "GTK rekey", often 3600 s, sometimes 86400 s or off) and keep the RAM test
   running past one renewal (2 h if unknown; skip if the router never renews) — this can be the
   hour of video of step 13. Then: no "not associated - restarting Wi-Fi" in `/tmp/net.log`,
   `router_ping` lost still 0, and broadcasts and multicast still reach the camera: from a PC on the
   LAN, at least 2 minutes after its last lookup (mDNS TTL 120 s), `ping <name>.local` resolves (the
   query is multicast), and from an elevated prompt `arp -d <camera-ip>` then `ping <camera-ip>`
   answers (the ARP request is a broadcast).
10. Setup hotspot **without** a factory reset (exactly what `setup_mode` does) — last: it ends the
    RAM test. While it is up, onvifd is in setup mode: anyone in range can join the open hotspot, and
    `POST /api/setup` needs no login and writes `camera.conf` and `wpa.conf.try` on the real config
    partition. So keep it short (a few minutes), watched, with only the test phone joining, and never
    submit the form. First a RAM copy of the settings (gone at the reboot), then the hotspot:
    ```
    md5sum /mnt/persist/cctv/* > /tmp/persist.md5; cp -a /mnt/persist/cctv /tmp/cctv-before
    ps | grep '[S]99network start' | awk '{print $1}' | xargs kill      # stop the manager loop
    sed '/^case "$1" in/,$d' /etc/init.d/S99network > /tmp/s99lib.sh
    . /tmp/s99lib.sh; scan_networks; state setup; stop_all; ap_start; tail -n 2 /tmp/net.log
    ```
    Expect `setup hotspot "CCTV-Setup-XXXX" mode=AP wpa_state=COMPLETED` (XXXX = the last 4 hex
    digits of the MAC; if it says `mode=none` or a `wpa_state` other than COMPLETED after 15 s, the
    vendor driver's AP start failed — check `dmesg`). `ap_alive && echo up` → `up`. A phone sees the
    open network `CCTV-Setup-XXXX`, joins it, gets an address from onvifd (192.168.4.2…), and
    `http://192.168.4.1/` shows the setup page **with the network list from the pre-scan**. Then end
    it at once: `ap_stop`, and check that nothing was written: `md5sum -c /tmp/persist.md5` → every
    file `OK`; `ls /mnt/persist/cctv/wpa.conf.try` → no such file; `grep 'setup page: network
    entered' /var/log/onvifd/current` → nothing. If anything changed, put the copy back before the
    reboot: `rm -f /mnt/persist/cctv/wpa.conf.try; cp -a /tmp/cctv-before/. /mnt/persist/cctv/; sync`,
    and check `md5sum -c` again. Then `reboot` (the RAM test ends; the flash firmware boots
    unchanged).
11. Logs to watch the whole time: `dmesg` (RTW / cfg80211 errors, "failed to load regulatory.db" is
    old news), `/var/log/main/current` (the vendor app must not complain about wlan0; it must not kill
    wpa_supplicant — bindlocal.so blocks that), `/tmp/net.log`, `/api/debug`.
12. Only if something fails — a debug run (the manager loop would restart Wi-Fi, so stop it first):
    ```
    ps | grep '[S]99network start' | awk '{print $1}' | xargs kill
    killall wpa_supplicant; sleep 1
    wpa_supplicant -dd -t -f /tmp/wpa-debug.log -B -D nl80211 -i wlan0 -c /tmp/wpa.conf
    sleep 30; tail -n 80 /tmp/wpa-debug.log
    ```
    Never add `-K` (it writes the PSK into the log). Look for `nl80211: Connect (ifindex=…)`,
    `CTRL-EVENT-CONNECTED`, `WPA: Key negotiation completed`, `Group rekeying completed`, or the
    failure reason (`CTRL-EVENT-SSID-TEMP-DISABLED … reason=WRONG_KEY`, `Association request to the
    driver failed`). `reboot` afterwards.
13. Pass criteria before flashing: steps 1–11 as expected, no Wi-Fi drop over the whole run
    (at least one hour of video, `router_ping` lost stays 0), and the vendor app's video/RTSP
    unchanged.

What only the camera can show (not testable offline, see section 6): association and key installation
through the vendor RTL8188FU cfg80211 driver (driver-SME CONNECT, firmware scan, its key handling,
group key renewals under the second key index), AP mode on that driver (`HAVE_AP_SME`: the driver
handles auth/assoc itself), real scan results and scan duration within onvifd's 4 s window, radio
behaviour (power save, roaming, regulatory), long-run stability, and memory use on the 128 MB camera
(not measured offline; compare the RSS in `top` with the stock binary's).

### 2b. After flashing (flash boots have a silent UART: check from the LAN)

1. `GET /api/debug` (web page → Debug): `firmware` = the new image, `net_mode` `station`,
   `processes.wpa_supplicant: true`, `watchdog` `armed, 60 s timeout, fed every 5 s`, `router_ping`
   with `lost` 0 after 5 minutes, `net_log` without "not associated - restarting Wi-Fi".
2. RTSP streams play on the tablet / NVR; the web page loads; `<name>.local` resolves; ONVIF
   discovery finds the camera.
3. A day later: `router_ping` lost still 0 and `net_log` quiet (a group key renewal has almost
   certainly happened by then).

If the camera does not come back on the LAN after flashing, the only way back is the serial path
(section 3, rollback).

## 3. Risks and rollback

| Risk | Likelihood / impact | Mitigation |
|---|---|---|
| The vendor driver behaves differently with our build (association, keys, AP start) | low (same nl80211 commands as stock 2.11 on this driver: CONNECT, NEW_KEY, START_AP via the driver's AP SME) / high: camera offline | RAM test first (section 2a); rollback below; the 2.11 fallback build |
| Group key renewals on the vendor driver (second key index) | unknown until the camera has seen one; offline the RSN (CCMP and TKIP group) and WPA1 renewals and PTK renewals pass, and the tests catch both an ignored renewal and a key under the wrong index (mutants) / a drop and rejoin at every renewal (video gap), or lost broadcasts / multicast (ARP, mDNS, ONVIF discovery) | RAM-test step 9 (soak past the router's interval); 2b step 3 |
| A feature the stock build had is missing | WPA3-only (SAE), OWE, FT, FILS, EAP networks cannot be joined — cctv-sd could not use them anyway (wpa.conf holds a PBKDF2 PSK; onvifd writes `key_mgmt=WPA-PSK` or `NONE`). WEP is not supported (2.10+ default; onvifd never wrote WEP configs either) | documented; `wpa3_only` flag: 1c |
| The vendor app starts its own wpa_supplicant | its strings contain `%s -Dnl80211 -i%s -c%s -B` and network templates; cctv-sd keeps Wi-Fi in S99network's hands (audit 2.4: the app only looks for wpa_supplicant in order to kill it; bindlocal.so blocks that). If it ever did start one: this build parses its WPA/WPA2 (`key_mgmt=WPA-PSK`) and open-AP (`mode=2`, `key_mgmt=NONE`) files, **rejects the whole file** for its WPA3 (`key_mgmt=SAE`, `ieee80211w=2`) and "WPA" (`key_mgmt=WPA-PSK SAE`, `ieee80211w=1`) templates (no SAE), and accepts a WEP file (`wep_key0`) but disables that network ("unsupported WEP parameter"); the stock build accepted all of them (which template goes with which setting is inferred from the order of the app's strings; the parser results are host tests) | RAM-test step 11: no vendor Wi-Fi activity in `/var/log/main/current`, exactly one wpa_supplicant (step 2) |
| 2.12's hole-196 filter (`drop_unicast_in_l2_multicast`) | none: off in this build, as with 2.11 (build_wpa.sh's source change; hwsim checks `0`) | RAM-test step 6 reads `0` and forces a DHCP renewal |
| No message output in normal operation | none (as stock); `-dd` / `-f` available for diagnosis (step 12) | — |
| Upstream security fixes after 2.12 | ongoing | rebuild with a newer pinned release (re-check the source change: build_wpa.sh stops if its line moved); tests re-run in ~21 min with the mutants (`run_all.sh --mutants`) |
| Licence | LGPL-2.1 libnl-tiny statically linked | its exact source + the relinkable work's source + build script are in `sdimage/wpa/` (see 5) |

Rollback:
* During the RAM test nothing is written: `reboot` (see the note on hangs in 2a).
* After flashing, camera reachable: flash the previous `rootfs.sq` the usual way (`sd_boot.py stage`,
  then `flash`), or rebuild without hunk 1a (the stock binary is still in `dump/sd/rootfs.bin` and
  build.sh copies it unless 1a overwrites it).
* After flashing, Wi-Fi down (no LAN, silent UART): start `python -E -P tools\sd_boot.py catch --secs
  300`, power-cycle the camera (it stops in U-Boot), then `python -E -P tools\sd_boot.py flash --name
  <file>` with the last accepted image on SD partition 1 (today `sdimage\release\v0.7\rootfs.sq`).
  Prepare that before flashing: SD p1 should hold the previous image under another name too (e.g.
  `sd_boot.py push --file sdimage\release\v0.7\rootfs.sq --name rootfs-v07.sq` at the U-Boot prompt,
  XMODEM, a few minutes), so the rollback needs neither the network nor a long transfer.

## 4. Sizes and hashes

| File | Bytes | SHA-256 |
|---|---|---|
| `wpa_supplicant` (ARM, static, stripped) | 1,017,372 | `8a959ac280b0e73ec25705b4bbf5d1ea337ed6a5c44cb7768b24867c4e93d209` |
| `build-info.txt` | 1,258 | `9d49819a929ac53eb4e4f7876da576d08a168eff6bee06d53bbff05e1d359ea6` |
| `LICENSES` (installed as `/usr/share/licenses/wpa_supplicant/LICENSES`) | 39,850 | `01b474dbab414c58d8a2f5a13cfbd36e040197cb2b6692218ee8023a8cb2cabd` |
| `wpa_supplicant.config` | 2,897 | `7371ba27ff06bfb81605924c1bc247512ed406ebba4ab94abbbf322c68ab0048` |
| `src/wpa_supplicant-2.12.tar.gz` (+ `.asc`) | 4,247,413 | `08e23937e16d0155e55cab2b51f51fbe10d80a1aa91c4e15442645059b737ef6` |
| `src/libnl-tiny-40493a655d8c.tar.gz` | 53,835 | `cc6b159a9563691ce995bb3d62a5f13ebf1958acee6e0ce22fe3978795d026cc` (its tar: `baf2ff24…21d2af1`) |

Packed (xz, 64 KiB blocks, as build.sh): the binary alone 434,176 B, the same as the previous build
(stock: 753,664 B); in the whole image the rootfs shrinks by 307,200 B incl. the licence file
(measured with today's tree, 1a). Measured trade-offs of two deliberate choices (same packing,
measured on the previous build, which differs from this one in 33 bytes): keeping wpa_supplicant's
messages (`-d`/`-f`; the stock build had none) costs 102,400 B packed — `CONFIG_NO_STDOUT_DEBUG=y`
would give 331,776 B, at the price of a blind RAM test; the stack protector costs 8,192 B
(425,984 B without).
STOCK_AUDIT.md's "about 450 KB less" estimate assumed a build without messages.
Memory: not measured on the camera (the static binary maps its own ~1 MB of code; the stock one
mapped 1.8 MB plus the uClibc pages it shares with the vendor app) — see RAM-test step 4 / `top`.

Reproducibility: two builds of this version — one in the existing work directory, one in a fresh
one — gave the same SHA-256 and the same `build-info.txt` (build paths are mapped away with
`-ffile-prefix-map`; `build-info.txt` records `<work>`). Toolchain pinned: ziglang wheel 0.17.1
(sha256 `ea6cc5d87b033cf0aedfbc8f9549a908cae6c50ac31f1698188fa48a74524b54`; `build_wpa.sh` refuses
another zig version). The previous artifact (`063cc482…`, the build with 2.12's filter default)
differs from this one in 33 bytes, all inside `wpa_config_set_network_defaults()` (the changed
line); the section layout is identical.

## 5. Licences

* hostap / wpa_supplicant 2.12: **BSD-3-Clause** — notice + conditions + disclaimer in `LICENSES`
  (and in the image, hunk 1a). The licence allows modified redistribution; the one changed line
  (`wpa_supplicant/config.c`, see "Why 2.12") is named in `LICENSES` and `build-info.txt`.
* libnl-tiny (Thomas Graf's files, as packaged by OpenWrt): **LGPL-2.1-only**, linked statically,
  unmodified. Exact source: `src/libnl-tiny-40493a655d8c.tar.gz` (the pinned commit). LGPL 2.1 §6(a)
  relinking: the source of the work that uses it (`src/wpa_supplicant-2.12.tar.gz`), the
  configuration and the build script (which applies the one-line change) are next to it — replace
  the libnl-tiny tarball and its pinned hash and rebuild. Keep `sdimage/wpa/src/` with every image you
  give away. The full LGPL-2.1 text is in `LICENSES`.
* musl libc (bundled with zig 0.17.1): **MIT**; zig's compiler-rt: **MIT** — notices in `LICENSES`.
* Not in the binary: wolfSSL, OpenSSL, libtommath, unl.c. Test-only downloads (Linux 5.10.274
  GPL-2.0, QEMU 10.2.4 GPL-2.0, hostapd 2.12 BSD-3-Clause, Ubuntu's libglib2.0-dev) are never shipped.

## 6. What was verified offline, and how

Everything runs in WSL without root; downloads are pinned by SHA-256 and GPG-checked (w1.fi key
`EC4AA0A9…EFC895FA`, same fingerprint on keyserver.ubuntu.com and in Debian; kernel.org key
`647F2865…6092693E`; QEMU key `CEACC9E1…F108B584`).

* `build_wpa.sh`: the one source change is applied only if its line is found exactly once, checked
  afterwards and recorded; the effective compile-time configuration is read back from the real
  compile command (required `-D` switches present, every unwanted one absent), static ARM EABI5
  hard-float Cortex-A7, no interpreter, no timerfd/eventfd/signalfd/epoll/inotify functions linked,
  `-v`/`-h` under qemu.
* `tests/host_tests.sh` (85 checks; qemu-arm-static + seccomp filter emulating the camera kernel: no
  IPv6, no timerfd/eventfd): artifact facts; `-v`/`-h`/`-L`, unknown option (upstream prints usage and
  exits 0 — same as stock); **the real S99network functions** under the camera's BusyBox ash: exact
  argv of all four invocations, `/tmp/wpa.conf` byte for byte and mode 600, the nl80211 → wext
  fallback; a running daemon (wext on a dummy netdev) answers **onvifd's own client** (`wpactl_min.c`,
  ARM) for PING/STATUS/SCAN/SCAN_RESULTS/SIGNAL_POLL, onvifd's parsers on the real replies, no
  socket files left; `killall` stops it and the socket is removed; `-B -P` pid file = the daemon;
  config check mode on S99network's files and onvifd's network blocks (UTF-8, 32×0xff, braces/quotes,
  control bytes, open, 64-hex) with exact parsed SSID bytes and PSK (= Python's PBKDF2); the filter
  switch `drop_unicast_ip_in_l2_multicast=1` accepted; the vendor app's templates (WPA-PSK and open
  AP parse, the two SAE templates rejected, WEP accepted with the network disabled); ten broken files
  and a missing one rejected.
* `tests/hwsim/run_hwsim.sh` (108 checks; UML Linux 5.10.274 with mac80211_hwsim, no
  timerfd/eventfd/IPv6 like the camera; the **shipped ARM binary** via binfmt_misc and a qemu-arm
  patched only to pass generic netlink through; peers are OpenSSL hostapd/wpa_supplicant 2.12 in other
  network namespaces so every packet crosses the simulated air):
  WPA2-PSK home network started by S99network's `wpa_start` with onvifd's exact `wpa.conf` → COMPLETED
  (internal crypto vs OpenSSL), hostapd reports the camera AUTHORIZED, STATUS/SIGNAL_POLL through
  onvifd's parser, S99network `associated()` via cctv-wpa, `ping_router` over the encrypted link,
  `drop_unicast_in_l2_multicast` stays 0, the router's broadcast reaches the camera, reconnect, the
  per-network filter switch (1 while joined, 0 after stop); WPA/WPA2 with TKIP group, WPA1-TKIP,
  WPA2/WPA3 transition, hidden SSID (scan_ssid=1), open → all COMPLETED + ping + the router's
  broadcast answered (its ARP request after it forgot the camera's MAC: a group-key frame); wrong
  password and WPA3-only → never COMPLETED; the driver-SME **CONNECT path** the RTL8188FU uses
  (`-p force_connect_cmd=1`) → COMPLETED + ping; **key renewals** (hostapd re-armed through
  DISABLE/SET/ENABLE): the home router renews the group key every 5 s and the pairwise key every
  15 s for 40 s (8 group and 2 pairwise renewals in the final run), the TKIP-group WPA2 router and
  the WPA1 router every 4 s for 16 s (5 and 4) → every renewal completed, no drop, S99network's
  `associated()` (one shell, polled like its station loop) said joined at every poll, every broadcast
  probe (1 s wait, shorter than a renewal interval) answered across the key changes (30/30, 13/13,
  12/12), unicast afterwards; scans through onvifd's parser (8 BSS types, flags recorded, hostile
  SSID escaping, hidden not listed, full scan in 0.6 s); `-D wext` fallback (native x86-64 build of
  the same source + config + source change: qemu cannot translate wext ioctls); **setup mode end
  to end**: S99network `scan_networks` + the real
  onvifd pre-scan (`/tmp/scan_done`, "Wi-Fi scan: 7 networks") + `ap_start` (`mode=AP
  wpa_state=COMPLETED`), onvifd's captive-portal redirect, a phone joins the hotspot (test MAC
  `94:ba:06:aa:7d:21` → `CCTV-Setup-7D21`), pings 192.168.4.1 and gets `/api/setup/info` with the
  scanned networks over the hotspot; `ap_stop` ends it. After every section: the loopback interface
  is still up and usable (the vendor app's internal services live on 127.0.0.1).
* `tests/mutants.sh`: nine broken builds (same source tree, compiler and flags), each rejected by the
  suite that should catch it (failing checks in the final run): no wext driver (5), `CONFIG_NO_STDOUT_DEBUG`
  like stock (45), no control socket (5 — it even breaks parsing of `ctrl_interface=`), no AP mode (6:
  hotspot never on the air, phone cannot join), `CONFIG_NO_TKIP` (6: the TKIP-group and WPA1
  routers), HMAC-SHA1 inner pad 0x36→0x37 (10: the 4-way handshake against the OpenSSL AP fails);
  new: RSN group key message 1/2 ignored (10: no renewal completed, the router drops the camera,
  S99network sees "not joined", broadcasts lost; the review's own mutant binary, which passes the
  home, routers and connect sections (36/36 in the review), fails 8 checks of this section, at the
  two RSN routers), every group key under key index 1 (3: only the broadcast probes see it — the
  handshakes all complete — e.g. 12/21, 5/9, 5/9 answered), 2.12's filter default (1: the sysctl
  reads 1; this mutant is bit-identical to the previous artifact `063cc482…`).
* Final run (2026-11-28 22:18–22:39) of the final test code, against the current S99network
  (`4d155e3c…`), onvifd build (`fa92fb90…`), cctv-wpa (`6d732647…`) and BusyBox (`7dd9f21e…`):
  `tests/run_all.sh --mutants` → host 85/85, radio 108/108, 9/9 mutants caught, ALL PASSED. The
  shipped binary was rebuilt bit-identical in a fresh work directory; the test kernel, qemu-arm and
  peers are the ones built (from their pinned, verified sources) for the previous round. Before the
  final run the new renewal section also passed twice on its own (31/31 each).

Differences between the offline tests and the camera: hwsim is a mac80211 (SoftMAC) driver, the
RTL8188FU is a vendor cfg80211 driver with its own SME/AP-SME and firmware scan; the test kernel is
mainline 5.10.274, not the vendor 5.10.130; qemu-user, not a Cortex-A7. Hence the RAM test.

## v0.8 integration (2026-11-29)

Integrated into cctv-sd v0.8: 1a applied to `sdimage/build.sh` with `-F0` (after the regdb block, as its context
says; kmod's block, placed afterwards, now sits between the two), 1b (the S99network comment) applied, 1d done
(README rows and build lines; STOCK_AUDIT.md 2.4 "replaced"). 1c (the `wpa3_only` flag in `wpactl_min.c`) is
**not** applied: optional, and no page reads the flag yet. `tests/run_all.sh` on the integrated tree
(`WPA_WORK=~/s12-wpa/final`): host 85/85, radio 108/108, ALL PASSED; `tests/mutants.sh all`: 9 of 9 broken builds
caught. (Since kmod's block sits between them, the delivered 1a reverse-applies only with fuzz 2, and with the
default fuzz a forward `patch` would apply it a second time: since the v0.8 review, 1a starts with the integrated
form, which refuses a second application and reverse-applies with `-F0`.) onvifd v0.8 also sends SIGNAL_POLL (at most
every 5 s, 300 ms timeout, station mode only) for `/api/debug` `wifi_rssi_dbm`. RAM test: `sdimage/V08_RAMTEST.md`
(A1.10, A2, A6, A10).
