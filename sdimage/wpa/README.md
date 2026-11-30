# sdimage/wpa — our own wpa_supplicant for cctv-sd

Static build of **wpa_supplicant 2.12** (hostap, BSD-3-Clause) with libnl-tiny (LGPL-2.1) for the
camera (ARMv7 Cortex-A7, hard-float, musl via zig cc, `-Os`). It replaces the stock
`/bin/wpa_supplicant` (vendor 2.11 build with GPL-3.0 wolfSSL) with the same name, command line,
configuration keywords and control socket. One line of the hostap source is changed at build time:
2.12's new default "hole 196" filter (`drop_unicast_ip_in_l2_multicast`) goes back to 2.11's (off),
so the camera's IP stack behaves as with the stock binary. Integration, RAM-test and post-flash
checklists, risks, sizes and licences: **INTEGRATION.md**.

| File | What |
|---|---|
| `build_wpa.sh` | the build (pinned + SHA-256 + GPG-checked sources, pinned zig 0.17.1, the one checked source change); checks the result |
| `wpa_supplicant.config` | the build options (what is in, what is deliberately out, and why) |
| `wpa_supplicant` | the ARM artifact (1,017,372 bytes, sha256 `8a959ac2…e93d209`) |
| `build-info.txt` | versions, hashes, compile flags, the source change, effective `-D` switches of the artifact |
| `LICENSES` | licence texts of everything inside the binary (installed into the image by build.sh) |
| `make_licenses.sh` | regenerates `LICENSES` from the verified sources |
| `jouni-pgp.asc` | w1.fi release signing key (fingerprint `EC4AA0A991A5F2464582D52D2B6EF432EFC895FA`) |
| `src/` | exact sources of the shipped binary: hostap 2.12 tarball + signature, libnl-tiny `40493a655d8c` (LGPL source obligation; also lets the build run offline) |
| `tests/` | offline tests (below) |

Build (WSL; the work directory defaults to `~/cctv-wpa`, override with `WPA_WORK`):

    wsl -d Ubuntu-24.04 -- bash /mnt/c/cctv-1/sdimage/wpa/build_wpa.sh            # -> wpa_supplicant, build-info.txt
    wsl -d Ubuntu-24.04 -- bash /mnt/c/cctv-1/sdimage/wpa/build_wpa.sh native     # test-only x86-64 build (wext tests)
    WPA_VER=2.11 WPA_OUT=/some/dir bash .../build_wpa.sh                          # pinned 2.11 fallback (not shipped)

Tests (WSL, no root):

    wsl -d Ubuntu-24.04 -- bash /mnt/c/cctv-1/sdimage/wpa/tests/run_all.sh [--mutants]

* `tests/host_tests.sh` — the ARM binary under qemu-user with the camera kernel's missing syscalls
  emulated: artifact, command line, the real S99network functions (exact calls, files, fallback),
  the control socket with onvifd's own client code, config parsing (good and broken files, the
  filter switch, the vendor app's own templates).
* `tests/hwsim/run_hwsim.sh` — the ARM binary on simulated radios: a User-Mode Linux 5.10 kernel
  with mac80211_hwsim (built by `build_uml.sh`, no timerfd/eventfd/IPv6 like the camera), ARM
  programs through binfmt_misc with a qemu-arm that passes generic netlink through (`build_qemu.sh`),
  OpenSSL hostapd / wpa_supplicant peers (`build_peers.sh`). Association with many router types, the
  routers' broadcasts (group key), group and pairwise key renewals by the routers, the driver-SME
  CONNECT path, scans through onvifd's parser, the wext fallback, and setup mode end to end
  (S99network + onvifd + a phone joining the hotspot). Sections can be selected:
  `run_hwsim.sh <binary> home,rekey` (home, routers, connect, rekey, scan, wext, setup).
* `tests/mutants.sh` — broken builds the suites must reject (no wext, no debug output, no control
  socket, no AP mode, no TKIP, an HMAC-SHA1 bug, group key renewals ignored, group keys under the
  wrong index, 2.12's filter default back on). `MUTANTS="a b" mutants.sh` runs a selection.

What cannot be tested offline (the vendor RTL8188FU driver, real radio) is listed in INTEGRATION.md
section 2 and must be checked in a RAM-test boot before flashing.
