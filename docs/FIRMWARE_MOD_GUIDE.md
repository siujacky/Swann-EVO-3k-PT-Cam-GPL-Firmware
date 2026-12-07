# Firmware Modding, Building & Developer Guide (`cctv-sd v0.10`)

Complete technical guide for developers and AI agents modifying, building, testing, and RAM-booting custom firmware on the **Swann EVO 3K PT (`SWIFI-SE3KPT`)**.

---

## 1. Build Environment (WSL Ubuntu-24.04)

- **Host**: Linux or Windows 11 with WSL `Ubuntu-24.04`.
- **Cross-Compiler**: Zig `0.17.1` in a Python venv (`~/cctv-zig/bin/python -m ziglang cc`) targeting `arm-linux-musleabihf -mcpu=cortex_a7 -Os -s -static -Wall -Wextra -Werror`.
- **Tools**: `gcc` (with ASan/UBSan), `python3`, `node`, `squashfs-tools` (`mksquashfs`/`unsquashfs`), `qemu-user-static` (`qemu-arm-static`), `patch`, `diff`.

### Critical Kernel & Flash Constraints (NEVER VIOLATE)
1. **Linux `5.10.130` has NO `eventfd`, NO `timerfd_create`, NO IPv6, and NO `netfilter` (`ENOSYS`).** Always audit every ARMv7 binary:
   ```bash
   strings <binary> | grep -Eq '^(eventfd2?|timerfd_create)$' && echo "FAIL"
   ```
2. **Standard rootfs partition (`mtd3`) is `2,097,152 B` (2 MiB).** Reproducible `v0.10` rootfs is `1,826,816 B` (`264 KiB` free). For larger builds (up to `3,392 KiB` per slot), use the A/B layout in `webapp/ab_ota/`.
3. **Always strip Windows CRLF (`tr -d '\r'`)** on all shell scripts before `mksquashfs` (BusyBox `ash` fails on `#!/bin/sh\r`).
4. **Never flash untested binaries to SPI NOR.** Always pass all offline tests AND a RAM-only boot (`tools/sd_boot.py testboot`) first!

---

## 2. Two-Patch `onvifd` Architecture

`onvifd` in `v0.10` is built from **one base + two commuting diffs**:
1. Base: `sdimage/onvif/onvifd.c` (core ONVIF, WS-Discovery, PTZ, Wi-Fi, SSH, NVR adoption).
2. Diff A: `sdimage/vf/onvifd/onvifd-vf-health.diff` (VF health & watchdog integration).
3. Diff B: `webapp/on_camera/onvifd-nonvendor-api.diff` (Web API `v0.9`/`v0.10`: media tokens, PTZ presets/abs/rel, VF config, HTTPS CA `/ca.crt`, Raw Open-ISP `/api/rawisp`, A/B OTA `/api/ota/*`, offline Swagger `/openapi.json` & `/docs`, HTTPS loopback → `wlan0` IP resolution).

**Rules:**
- Always apply with `patch -p1 --fuzz=0`.
- Always verify **byte-identical commutation**: `Diff A + Diff B == Diff B + Diff A`.

---

## 3. Modifying Individual Subsystems

| What You Want to Change | Files to Edit | Offline Build & Test Command |
|---|---|---|
| **Web UI / Setup Page** | `webapp/on_camera/index_v09.html`, `setup_v09.html`, `qr_mini.js` | `node webapp/on_camera/test_ui_v09.js webapp/on_camera/index_v09.html sdimage/onvif/web/index.html` & `node webapp/on_camera/test_setup_qr.js` |
| **REST API / Swagger / OpenAPI** | `webapp/on_camera/onvifd-nonvendor-api.diff`, `gen_openapi.py`, `docs_v010.html` | `python webapp/on_camera/gen_openapi.py` then `bash webapp/on_camera/build_and_test.sh` |
| **Live Video / Audio / Talk** | `webapp/on_camera/cctv_mediad.c`, `S99mediad` | `bash webapp/on_camera/build_and_test.sh` |
| **NVR Adoption** | `sdimage/onvif/onvifd.c` (+ refresh both diffs) | `bash sdimage/onvif/tests/adopt/run.sh` |
| **HTTPS+WSS (`:443`)** | `webapp/tlsd/cctv_tlsd.c`, `S99tlsd` | `bash webapp/tlsd/fetch_mbedtls.sh && bash webapp/tlsd/build_and_test.sh` |
| **QR Scanner & Voice Prompts** | `webapp/qr_setup/{vf_qrsetup.c,cctv_speak.c,gen_voice_prompts.py,S98qrsetup}`, `sdimage/overlay/etc/init.d/S99network` | `python webapp/qr_setup/gen_voice_prompts.py && bash webapp/qr_setup/build_and_test.sh` |
| **Raw Open-ISP (Port `9000`)** | `webapp/raw_isp/cam/{cam_rawcap.c,rawisp-ctl}`, `webapp/raw_isp/pc/raw_server.py` | `bash webapp/raw_isp/cam/build_and_test.sh` & `python webapp/raw_isp/pc/tests/test_raw_pipeline.py` |
| **A/B SquashFS + Wi-Fi OTA** | `webapp/ab_ota/{ab_state.c,ab_init.c,cctv_ota.c,S99ab-commit}` | `bash webapp/ab_ota/build_and_test.sh` |

### Packing a Reproducible `v0.10` Rootfs & SD Flasher
```bash
# 1. Run ALL on-camera tests (1,400+ checks — never use QUICK=1 before hardware testing!)
bash webapp/on_camera/build_and_test.sh

# 2. Pack reproducible rootfs (built twice and byte-compared)
bash webapp/on_camera/build_v010_rootfs.sh

# 3. Pack & verify no-case-opening SD-card flasher
python3 -I sdflash/make_sd_update.py --out sdflash/card-custom \
  --rootfs stage-vf/rootfs-vfrawweb.sq \
  --app <v0.8-app.sq> --data <v0.8-data.sq> --erase-swann --force
python3 -I sdflash/check_sd_update.py sdflash/card-custom
```

---

## 4. Safe RAM-Only Testing Over UART (`tools/sd_boot.py`)

Never flash before RAM-testing! Using a 3.3V USB-UART adapter (`115200 8N1`):
```powershell
# 1. Catch U-Boot prompt (power-cycle camera while running):
python tools\sd_boot.py --port COM52 catch --secs 180

# 2. Push rootfs over XMODEM-1K into RAM + SD p1 (no Wi-Fi required):
python tools\sd_boot.py --port COM52 push --file release\v0.10\rootfs-v0.10.sq --name vfrawweb.sq

# 3. Boot purely from RAM (writes 0 bytes to SPI NOR; power cycle reverts cleanly):
python tools\sd_boot.py --port COM52 testboot --secs 70

# 4. ONLY after verifying live on hardware — flash to onboard mtd3 (rootfs) with byte read-back:
python tools\sd_boot.py --port COM52 reboot-catch
python tools\sd_boot.py --port COM52 flash --name vfrawweb.sq
```

---

## 5. Hardware Lessons Learned (Save Hours of Debugging!)

1. **Vendor-free (`cctv_media=vf`) vs Vendor (`swann_2505ac`) boot mode**: `vf-capture` currently implements H.264 video only (`vf-audio` and hardware OSD drawing are WIP). Default boot (without `cctv_media=vf`) runs `swann_2505ac` for full live audio, 2-way talk, and watermark while keeping all `v0.10` web/TLS/QR/Raw-ISP/Swagger features.
2. **Browser Hold-to-Talk (`getUserMedia`) requires HTTPS**: Solved via single-port `:443` `cctv-tlsd` (persistent ECDSA P-256 Root CA + IP/mDNS SAN leaf cert + `/ca.crt`).
3. **`S99tlsd` DHCP timing race**: `wlan0` DHCP takes ~32 s after boot; `S99tlsd` waits up to 60 s and watches `wlan0` every 5 s to re-sign the leaf SAN automatically if the IP or hostname changes.
4. **HTTPS proxy `127.0.0.1` IP leak**: Because `cctv-tlsd` proxies to `127.0.0.1:80`, `onvifd` resolves `127.0.0.1` via `iface_ip()` (`wlan0`) so RTSP URLs, `/api/debug`, and Raw Open-ISP commands report the camera's real LAN IP.
5. **`S99camera.v08` respawn loop vs `/dev/vi`**: Killing `swann_2505ac` alone lets its background `while true` loop respawn it 3 s later on top of `cam-rawcap`. `rawisp-ctl` scans `/proc/[0-9]*/cmdline` for `*S99camera*` and stops the loop first.
6. **MIS4001 real silicon RAW packing**: VI OFFLINE mode (`SYS_INIT {0,1,0}`, zero `/dev/isp`) outputs `2304×1728`, `stride=3456`, **`pack12_le`** (`5,971,968 B`). `cam-rawcap` uses `--listen 9000`; `raw_server.py` accepts both `--source tcp://<ip>:9000` and `--cam <ip>:9000`.
7. **Speaker audio playback (`/dev/ao` + `/dev/acomm` + GPIO 17)**: `cctv-speak` allocates `notify_wr_mem` (`7,460 B` uncached MMZ, `164 B` header + `7,296 B` circular S16_LE ring), registers `ACOMM_MEM_ADD` (`0x001f0200`) **before** `AO_ENABLE_CHN`, drives GPIO 17 high, streams 8 kHz PCM, drives GPIO 17 low, and performs full `AO`/`acomm`/`MMZ` teardown with 0 MMZ leaks.
8. **Zero-RAM-overhead OpenAPI/Swagger**: Serving `/openapi.json` (`34 KiB`) and offline `/docs` (`7.9 KiB`) from read-only SquashFS (`/usr/share/cctv/`) costs 0 bytes of permanent `onvifd` RAM and ~12 KiB in XZ SquashFS.
9. **Voice-prompt timing & `/dev/ao` collision avoidance**: In `S99network`, playing `connected.ulaw` synchronously **before** `mv wpa.conf.try wpa.conf` ensures `S99camera.v08` (`while [ ! -s /mnt/persist/cctv/wpa.conf ]`) stays paused until `/dev/ao` is cleanly released. `flock(/tmp/cctv-speak.lock)` serializes *"Setup mode"* → *"Looking for Q R code"* with zero overlap.
10. **Power supply during pan/tilt bring-up**: Simultaneous stepper motor sweep + Wi-Fi TX + sensor init can trigger a cold Bootrom brownout reset (`BSGL`) on a weak/loose USB cable — always use a solid 5V/1.5A+ supply when bench-testing.
11. **SD-card partition numbering on Windows**: After `diskpart` creates Partition 1 (`128 MiB` `CCTV1`) and Partition 2 (`CCTV2`), Windows may assign a higher drive letter (e.g. `E:`) to Partition 1. Always verify `PartitionNumber == 1` (`~128 MB`) via `Get-Partition` before copying `UPDATE.bin`, because U-Boot `lsupdate` reads ONLY Partition 1.
12. **Publishing sanitized ROM backups safely**: Stock `config.bin` (`0xFA0000`) is a **compressed JFFS2 filesystem** containing Wi-Fi credentials and cloud device keys (which evade raw plaintext grep!). Always blank `config` with `0xFF`, anonymize `wlan_mac=` in `bootargs.bin` with a recomputed U-Boot CRC32, and strip any `.h264`/`.log` captures before sharing backups publicly.
13. **Twice-spoken IPv4 voice prompts (`cctv-speak --ip`)**: Keep `webapp/qr_setup/voice/{ip_is,dot,d0..d9}.ulaw` synced with `S99network` `speak_station_ip()` and verify with `webapp/qr_setup/build_and_test.sh` (native ASan + ARMv7 QEMU) so freshly provisioned cameras announce their LAN IPv4 address twice out of the speaker.
