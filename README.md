# Swann EVO 3K PT (`SWIFI-SE3KPT`) Open Local Firmware (`cctv-sd v0.10`)

Local-only, cloud-free firmware, tools, and open-source media/ISP stack for the **Swann EVO 3K Pan & Tilt (`SWIFI-SE3KPT`)** Wi-Fi IP camera.

- **Zero Swann Cloud / AWS IoT / TUTK P2P / Telemetry**: `SwannAgent`, `swann_clip_uploader`, `cmd_exe`, and `remote_console` are completely removed. Outbound internet routing and DNS are disabled by default (`internet=0`).
- **No Case Opening Required**: Flash using a standard microSD card (`release/v0.10/sdflash-card-v0.10.zip`) via the stock U-Boot `lsupdate` flasher.
- **Full Local Control**: Web UI `v0.10`, ONVIF + WS-Discovery, RTSP HD (`2304×1728` / 3K) + SD (`960×720`) with audio, 2-way Hold-to-Talk over self-generated HTTPS+WSS (`:443`), PTZ + 8 presets, watermark/OSD, AP-mode lens Wi-Fi QR scanner with spoken voice prompts, NVR-managed adoption, offline Swagger/OpenAPI 3.0.3 (`/docs` & `/openapi.json`) for AI agents, 1-click zero-ISP raw 10-bit Bayer streaming (port `9000`), and brick-proof A/B read-only SquashFS OTA tooling.

> **IMPORTANT — Read [`SECURITY_AUDIT.md`](SECURITY_AUDIT.md) before deploying on a live network!**
> After flashing, there is **no default password**, RTSP port `554` in vendor mode is unauthenticated on the LAN, and `/ws/talk` talkback is currently enabled without a password for easy bench testing. Always set a camera password in **Settings → Password** and place cameras on an isolated VLAN (`CCTV-CamNet`).

---

## 1. Hardware Platform

| Component | Details |
|---|---|
| **Model** | Swann EVO 3K Pan & Tilt (`SWIFI-SE3KPT`, board ID `SWANN_2505AC_V2`) |
| **SoC** | XMSilicon `iPRO8500RV11AL` (ARMv7 Cortex-A7, 128 MiB DDR3: `67 MiB` Linux + `61 MiB` MMZ) |
| **Sensor** | `MIS4001` (`2304×1728` @ 20 fps, 10-bit linear Bayer, MIPI CSI-2 2-lane 678 Mbit/s) |
| **Wi-Fi** | Realtek `RTL8188FU` (2.4 GHz, station + AP mode via `wpa_supplicant`) |
| **SPI NOR Flash** | `16 MiB` (`mtd0` boot `192K`, `mtd1` bootargs `64K`, `mtd2` kernel `3M`, `mtd3` rootfs `2M`, `mtd4` app `3968K`, `mtd5` swann `1536K`, `mtd6` data `5M`, `mtd7` config `384K` JFFS2) |
| **Kernel** | Stock Linux `5.10.130` (note: **no `eventfd`, no `timerfd`, no IPv6, no netfilter**) |
| **UART Console** | `115200 8N1` (`ttyAMA0`, 3.3V TTL), U-Boot 2020.01 prompt `livingstyle#` |

---

## 2. Repository Map

| Path | What's Inside |
|---|---|
| `release/v0.10/` | Ready-to-use `sdflash-card-v0.10.zip` (no-case-opening SD flasher), `rootfs-v0.10.sq`, `stage1-ab.sq`, `SHA256SUMS.txt` |
| `backup_rom/` | `stock_rom_backup_sanitized.zip` — stock partitions with **erased blank `config_erased.bin` (`0xFF`)** and **anonymized `bootargs_sanitized.bin` (dummy MAC + valid CRC32)** |
| `sdimage/` | Core firmware: `onvif/` (`onvifd.c` ONVIF + REST + NVR adoption + PTZ), `vf/` (vendor-free `vf-capture` + `vf-rtspd`), `kmod/` (GPL `gpio_driver.ko` + `motor.ko`), `overlay/` (init scripts), `tools-c/`, `enable_sensor/`, `libs/`, `wpa/` |
| `webapp/on_camera/` | Web UI `v0.10` (`index_v09.html`, `setup_v09.html`), `cctv_mediad.c` (MSE fMP4 video / PCMU audio / 2-way talk), `onvifd-nonvendor-api.diff`, offline Swagger/OpenAPI (`openapi.json`, `docs_v010.html`, `gen_openapi.py`), `build_v010_rootfs.sh`, full test suite |
| `webapp/tlsd/` | `cctv-tlsd` — self-generated ECDSA P-256 Root CA + IP/mDNS SAN leaf HTTPS+WSS multiplexer (`:443`, `/ca.crt`, mbedTLS 3.6.3 LTS) |
| `webapp/qr_setup/` | `vf-qrsetup` (AP-mode camera-lens Wi-Fi QR scanner), `cctv-speak` (`--ip <ipv4> --repeat 2`) + 15 spoken voice prompts (`voice/*.ulaw`, including twice-spoken IPv4 digits `ip_is`, `dot`, `d0..d9`), `S98qrsetup`, OpenWrt LuCI Direction B Wi-Fi QR widget (`luci_camnet_qr.js`) |
| `webapp/raw_isp/` | 1-click zero-ISP MIS4001 raw Bayer capture (`cam/cam_rawcap.c`, `cam/rawisp-ctl`) + PC Open-ISP decode web server (`pc/raw_server.py`, port `8090`) |
| `webapp/ab_ota/` | Brick-proof `7,552 KiB` A/B read-only SquashFS `stage1-ab.sq` (`ab_init.c`) + Wi-Fi OTA writer (`cctv_ota.c`, `S99ab-commit`) |
| `sdflash/` | Stock U-Boot `lsupdate` SD-card flasher builder (`make_sd_update.py`), verifier (`check_sd_update.py`), U-Boot ARM emulator (`emulate/`), format spec (`LSUPDATE_FORMAT.md`) |
| `tools/` | PC serial/U-Boot/RAM-boot/RTSP/ONVIF utilities (`sd_boot.py`, `rtsp_probe.py`, `uboot_cmd.py`, etc.) |
| `SECURITY_AUDIT.md` | **Complete per-file security threat matrix & hardening checklist** |
| `docs/FIRMWARE_MOD_GUIDE.md` | **Step-by-step developer & AI guide to modifying, building, testing, and RAM-booting the firmware** |

---

## 3. Quick Start: Flash Without Opening the Case (SD Card)

> Verified with U-Boot `2020.01 (Apr 22 2026 - 14:44:11 +0800)ratelvxx` (`SWANN_2505AC_V2`). Always run the read-only canary probe first on an unknown camera batch!

### Step 1: Partition a microSD Card (≤ 32 GB, MBR, 2 FAT32 Partitions)
The stock firmware reformats any single-partition SD card. Format with **two FAT32 partitions** (on Windows Admin Command Prompt — pick the SD card by size in `list disk`!):
```text
diskpart
list disk
select disk N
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

### Step 2: Optional Safety Canary Check (First Time on a New Batch)
```powershell
python -I sdflash\make_sd_update.py --out sdflash\card-canary --canary --force
# Copy sdflash\card-canary\* to the 128 MiB partition (e.g. E:\), safely eject
# Unplug camera -> insert card -> power on -> wait 30 s -> unplug -> move card to PC:
python -I sdflash\check_sd_update.py E:\ --result
# Expect: RESULT: CANARY OK (writes 0 bytes to flash!)
```

### Step 3: Copy `v0.10` SD Flasher & Verify
1. Extract **`release/v0.10/sdflash-card-v0.10.zip`** (`UPDATE.bin`, `dev.ini`, `OTALOG`, `MANIFEST.txt`, `README.txt`) directly into the root of Partition 1 (the `128 MiB` `CCTV1` partition, e.g. `E:\`).
2. Eject and re-insert the SD card on your PC, then verify:
   ```powershell
   python -I sdflash\check_sd_update.py E:\
   ```
   Confirm **`UPDATE.bin matches MANIFEST.txt`** and **`VERDICT: PASS`**.
3. Safely eject the card.

### Step 4: Flash the Camera
1. **Unplug** the camera, insert the microSD card, and **plug power in**.
2. **Do not unplug** while flashing (~2–4 minutes; red LED blinks about once per second).
3. The camera automatically deletes `UPDATE.bin`, writes `ota_log.txt` + `ota_uboot_ok`, reboots, and pans/tilts to its end stops.
4. Once the **blue LED blinks**, unplug power, **remove the SD card**, and plug power back in.
5. **Factory reset once** to erase old stock Swann Wi-Fi credentials: **hold the physical Reset button for 10 seconds** until the red LED flashes fast, then release.
6. *(Optional)* Put the card back in your PC and run `python -I sdflash\check_sd_update.py E:\ --result` to confirm **`RESULT: SUCCESS`**.

---

## 4. Connecting to Wi-Fi & Your NVR (QR Code + Voice Prompts!)

After factory reset (blue LED blinking), the camera speaks out of its built-in speaker:
1. **"Setup mode."** — hotspot `CCTV-Setup-XXXX` (`http://192.168.4.1/setup`) is up.
2. **"Looking for Q R code."** — the lens QR scanner (`vf-qrsetup`) is active.
3. Hold a standard Wi-Fi QR code (`WIFI:T:WPA;S:<SSID>;P:<PASSWORD>;;`) **15–40 cm** in front of the lens (for example from Android/iPhone Wi-Fi Share, or from an OpenWrt router LuCI screen using `webapp/qr_setup/luci_camnet_qr.js`).
4. Within 2–5 seconds, the camera joins your Wi-Fi, speaks **"Connected. Setup success."**, speaks its assigned IPv4 address **twice** via `cctv-speak --ip <ipv4> --repeat 2` (so you can immediately reach the Web UI without checking your router DHCP table), and starts video, audio, talkback, ONVIF, RTSP, Web UI, HTTPS, and Swagger!
   *(Prefer phone setup? Join Wi-Fi `CCTV-Setup-XXXX` and open `http://192.168.4.1/setup`.)*

### Using the Camera
- **Web UI (HTTPS — enables browser Hold-to-Talk mic!)**: `https://<camera-ip>/`
  - Install the per-device Root CA once from **System → Download Camera Root CA** (`http://<camera-ip>/ca.crt`) for a trusted green padlock on phones/PCs.
- **RTSP Streams**:
  - HD (`2304×1728` + audio): `rtsp://<camera-ip>:554/live/HD`
  - SD (`960×720` + audio): `rtsp://<camera-ip>:554/live/profile.0`
- **ONVIF**: `http://<camera-ip>/onvif/device_service` (WS-Discovery on UDP `3702`, PTZ + 8 presets + backchannel audio + events)
- **Interactive Swagger / OpenAPI 3.0.3 (for AI Agents & Automation)**:
  - Interactive offline UI: `https://<camera-ip>/docs` (or `/swagger`)
  - OpenAPI 3.0.3 JSON: `https://<camera-ip>/openapi.json` (29 paths, 34 unique `operationId`s)
  - Note for AI/scripts: Every `POST /api/*` requires header `X-CCTV-Request: 1`.
- **NVR-Managed Adoption & Local DVR Event Integration**:
  - Pairs cleanly with **Linksys E8350/E8400 OpenWrt CCTV NVR** (`linksys-e8350-NVR`) on an air-gapped Camera LAN (`10.10.20.0/24`) for MediaMTX recording, single-stream deduplication, Fleet OTA, and OpenAPI/ONVIF event capture.
  - Unauthenticated discovery: `GET http://<camera-ip>/api/adopt/info`
  - Adopt & IP-lock to NVR:
    ```bash
    curl -X POST http://<camera-ip>/api/adopt -H "X-CCTV-Request: 1" \
      -d "nvr_host=my-nvr.local&admin_user=admin&admin_pass=YourStrongPass99"
    ```
  - Release from NVR: `POST /api/unadopt` (Digest auth + `X-CCTV-Request: 1` from managing NVR IP), or hold physical Reset button 10 s.
- **1-Click Raw Open-ISP Mode (Zero-ISP 10-bit MIS4001 Bayer on Port `9000`)**:
  1. Open `https://<camera-ip>/` → **VF** tab → toggle **Raw Open-ISP Mode (port 9000)** ON.
  2. On your PC:
     ```powershell
     cd webapp\raw_isp\pc
     python raw_server.py --source tcp://<camera-ip>:9000 --auth-token <token-from-UI> --port 8090
     ```
  3. Open **`http://127.0.0.1:8090`** for live open-source demosaic/AWB/CCM/filmic ISP, closed-loop sensor AE, lossless 16-bit PNG, and raw `RAW1` dumps. Toggle OFF in the Web UI to resume normal H.264 + audio instantly.

---

## 5. Restoring Stock Firmware (`backup_rom/stock_rom_backup_sanitized.zip`)

`backup_rom/stock_rom_backup_sanitized.zip` contains the factory stock read-only partitions (`boot.bin`, `kernel.bin`, `rootfs.bin`, `app.bin`, `swann.bin`, `data.bin`), an anonymized `bootargs_sanitized.bin`, and an erased blank `config_erased.bin` (`0xFF`, zero personal data).
- Going back to stock requires a 3.3V USB-UART adapter (`115200 8N1`) and `tools/sd_boot.py`.
- **Never overwrite your own camera's `bootargs` (`0x030000`) or `boot` (`0x000000`)** unless recovering from a corrupted SPI flash with a hardware programmer — your camera's unique Wi-Fi MAC lives in `bootargs`!

---

## 6. Building & Modding From Source

See **[`docs/FIRMWARE_MOD_GUIDE.md`](docs/FIRMWARE_MOD_GUIDE.md)** for the full WSL Ubuntu-24.04 + Zig `0.17.1` build, offline test suites (1,400+ ASan/UBSan + ARMv7 QEMU checks), RAM-only testing via `tools/sd_boot.py`, and hardware lessons learned.

---

## 7. License & GPL Compliance

- Original code in `sdimage/onvif/`, `sdimage/vf/`, `webapp/`, `sdflash/`, and `tools/` is **MIT-licensed** unless marked otherwise (`SPDX-License-Identifier` headers in each file).
- Kernel modules in `sdimage/kmod/` (`gpio_driver.c`, `motor.c`) are **GPL-2.0-only**.
- Third-party components retain their respective licenses (`quirc`: ISC; `mbedTLS 3.6.3 LTS`: Apache-2.0 via `webapp/tlsd/fetch_mbedtls.sh`; `IBM VGA 9x16` font: CC-BY-SA 4.0).
- See [`GPL_SOURCE_REQUEST.md`](GPL_SOURCE_REQUEST.md) regarding the vendor Linux 5.10.130 kernel / U-Boot GPL compliance request.
