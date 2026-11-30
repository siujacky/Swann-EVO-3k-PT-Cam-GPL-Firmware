# Security Threat Audit & Hardening Guide (`cctv-sd v0.10`)

This document honestly lists **every known security threat, attack surface, and mitigation** across **every component and file** in this repository so users and developers understand the exact security boundary before deploying a camera.

---

## 1. Executive Summary — What Is Fixed vs. What Remains Open

### Eliminated Stock Firmware Threats
- **Removed cloud & P2P backdoors**: Stock `SwannAgent` (AWS IoT MQTT + TUTK P2P), `swann_clip_uploader`, `cmd_exe` (local root command server on `127.0.0.1:9958`), and `remote_console` are completely excluded from `rootfs`.
- **LAN-only network isolation**: `S99network` deletes any default route and empties `/etc/resolv.conf` unless `internet=1` is explicitly enabled in `camera.conf`.
- **Internal vendor port confinement**: `bindlocal.so` (`LD_PRELOAD`) forces `swann_2505ac`'s unauthenticated internal TCP services (`2018`, `8686` SWSW, `85`) to bind strictly to `127.0.0.1`.
- **SPI NOR flash write-hiding**: `/proc/flash/regop/spinor` is hidden at boot; serial installs (`sd_boot.py flash`) also mark `mtd0..mtd6` read-only (`ro`) in `bootarg_mtdparts`.
- **Browser CSRF, DNS-rebinding & framing defenses**: `onvifd` and `cctv-mediad` validate `Host` and `Origin` headers, reject cross-site `POST` without `X-CCTV-Request: 1`, set `X-Frame-Options: DENY` and `X-Content-Type-Options: nosniff`, and require single-use 60 s HMAC-SHA1 tokens via `Sec-WebSocket-Protocol` (never in URLs).

### Active Threats & Important Caveats in `v0.10` (MUST READ!)

| Severity | Threat | Affected Component | Mitigation |
|---|---|---|---|
| **HIGH** | **RTSP port `554` has NO authentication in vendor mode (`swann_2505ac`)** — anyone on the same Wi-Fi/VLAN can watch HD/SD video, listen to the mic, and play audio via RTSP backchannel. | `swann_2505ac` (`mtd4` app) | Place cameras on an isolated VLAN (`CCTV-CamNet`) with firewall rules allowing only your NVR to reach port `554`. (When vendor-free `vf-rtspd` reaches full audio/OSD parity, `rtsp.auth=auto` enables RTSP Digest auth.) |
| **HIGH** | **No default password after flash / factory reset** — until you set a password in **Settings → Password**, anyone on the LAN can view video, move PTZ, read `/api/config`, and change settings. | `onvifd`, `cctv-mediad` | Immediately set a strong 8–64 character password in **Settings → Password**, or adopt the camera from your NVR (`POST /api/adopt`). |
| **HIGH** | **Browser 2-way talk (`/ws/talk`) password requirement is currently disabled in `v0.10`** (requested for bench testing) — if no camera password is set, anyone on the LAN opening the camera UI can speak through the camera speaker. | `webapp/on_camera/onvifd-nonvendor-api.diff`, `webapp/on_camera/cctv_mediad.c` | Set a camera password (protects `/api/media/token` with HTTP Digest/Basic auth) **or** re-enable the `cfg_pass[0]` gate in `onvifd-nonvendor-api.diff` (`if (on && cfg_pass[0]) media_token(b, 't');`) and `cctv_mediad.c` (`if (want == CK_WS_TALK && !g_pass[0]) return 403`). |
| **MEDIUM** | **SD-card flasher (`lsupdate`) does NOT set `ro` on `mtd0..mtd6`**, and stock U-Boot accepts any unsigned `UPDATE.bin` matching board ID `SWANN_2505AC_V2` on boot. | Stock U-Boot (`mtd0`), `sdflash/make_sd_update.py` | Physical security: do not leave cameras where an untrusted person has physical SD slot access. For `ro` kernel `mtdparts`, install via serial `tools/sd_boot.py flash`. |
| **MEDIUM** | **Setup hotspot `CCTV-Setup-XXXX` is open Wi-Fi + lens QR accepts any valid `WIFI:` QR** while unconfigured. | `S99network`, `vf-qrsetup` | Only activates when `/mnt/persist/cctv/wpa.conf` is absent (fresh flash or physical 10 s Reset button). Never triggerable over the network. Complete setup promptly after reset. |
| **MEDIUM** | **Unauthenticated `GET /api/adopt/info`, `/openapi.json`, `/docs`, and `/ca.crt`** reveal camera model, MAC (in `/api/adopt/info`), firmware version, and API schema to LAN hosts. | `onvifd` | Deliberate for NVR discovery and AI/TLS onboarding; contains zero passwords or keys. When `managed=1`, `/openapi.json` and `/docs` are restricted to `nvr_ip` (`403` to others); DNS rebinding is always blocked (`403`). |
| **MEDIUM** | **NVR adoption over HTTPS (`:443`) vs HTTP (`:80`)**: `cctv-tlsd` proxies `:443` to `127.0.0.1:80`, so `onvifd` sees peer IP `127.0.0.1` over `:443`. | `cctv_tlsd.c`, `onvifd.c` | Adopt and manage via HTTP `:80` on the isolated NVR VLAN so `getpeername()` records the real NVR IP. When `managed=1`, `:443` `/api/*` requests see `127.0.0.1 != nvr_ip` and are safely rejected with `403` (no LAN bypass). |
| **LOW** | **Basic Auth over plain HTTP `:80`** sends credentials base64-encoded if a client chooses Basic instead of Digest. | `onvifd.c` | Always use **HTTPS (`https://<ip>/`)** in browsers, and **HTTP Digest Auth** in NVRs/scripts (mandatory for `POST /api/unadopt`). |
| **LOW** | **Self-generated Root CA key stored on `/mnt/persist/cctv/ca.key`** (`0600` owned by `root` / readable by `cctv-tlsd` startup before dropping to `uid 65534`). | `webapp/tlsd/cctv_tlsd.c`, `S99tlsd` | Per-device unique ECDSA P-256 CA (compromising one camera never affects any other camera). Keep `/mnt/persist` private and SSH disabled unless needed. |

---

## 2. Per-File Security Threat Matrix

### A. Core Web, ONVIF & Adoption Daemon (`sdimage/onvif/` + `webapp/on_camera/`)

| File | Role | Potential Threats / Attack Surface | Built-in Controls & Mitigations |
|---|---|---|---|
| `sdimage/onvif/onvifd.c` | Main HTTP `:80`, ONVIF SOAP, WS-Discovery (`3702`), mDNS (`5353`), PTZ, Wi-Fi/SSH config, NVR adoption, watchdog feeder | Runs as `root` (needed for `/dev/watchdog0`, `/dev/stepper0`, `camera.conf`, `reboot`, `S99network`). Risks: command injection in form inputs, buffer overflow in HTTP/SOAP parsing, auth brute force, NVR lockout. | Strict input allowlists (`valid_name`, `valid_nvr_host`, `valid_nvr_ip`, `TZ_CHARS`, `printable_ascii`), `-Wall -Wextra -Werror` + ASan/UBSan test suites (500+ checks), auth lockout rate-limiter (`429`), atomic `conf_persist_batch()` (`fchmod 0600` + `fsync` + `rename`), anti-lockout check in `conf_load()`, physical 10 s Reset recovery. |
| `sdimage/onvif/cctv_auth.c`, `cctv_crypto.c` | HTTP Digest/Basic auth, WS-Security UsernameToken, SHA-1/SHA-256/PBKDF2/MD5 | Timing attacks on digest compare, weak nonces, password exposure. | Constant-time comparisons, CSPRNG nonces (`/dev/urandom`), passwords stored `0600` and never returned by `GET /api/config` or `/api/debug`. |
| `sdimage/onvif/dhcpd_min.c`, `dnscap_min.c` | Setup-mode DHCP + captive-portal DNS (`192.168.4.1`) | Malformed UDP packets from clients on open setup AP. | Active **only** in setup mode (`in_setup()`); bounded packet sizes; stops immediately once Wi-Fi joins. |
| `sdimage/onvif/mdns_min.c`, `wpactl_min.c`, `gpio_min.c` | mDNS responder, `wpa_supplicant` ctrl socket, Reset button + LEDs | Malformed mDNS packets, Wi-Fi scan injection, accidental factory reset. | Strict length bounds; factory reset requires continuous 10 s physical button hold on GPIO 16 (never callable over HTTP). |
| `webapp/on_camera/onvifd-nonvendor-api.diff` | Patches `onvifd.c` with media tokens, PTZ presets, VF config, HTTPS CA, Raw Open-ISP, A/B OTA, Swagger `/docs` & `/openapi.json`, Host/Origin checks | CSRF/DNS-rebinding bypass; unauthenticated OTA flash; unauthenticated Raw Open-ISP; path traversal in `send_doc_file()`. | Enforces `browser_allowed()` (`Host` + `Origin`) on all endpoints; `X-CCTV-Request: 1` on all POSTs; OTA requires `cfg_pass[0]` set + Digest/Basic auth + `managed` peer-IP check; `send_doc_file()` uses hardcoded filenames (`openapi.json`, `docs.html`) with `O_NOFOLLOW` and 256 KiB cap. |
| `webapp/on_camera/cctv_mediad.c` & `S99mediad` | On-camera WebSocket media bridge (`:8081`: `/ws/video`, `/ws/audio`, `/ws/talk`) | Cross-site eavesdropping/video theft, memory exhaustion on 67 MiB RAM, talkback hijacking, RTSP credential leak. | Drops privileges to `uid 65534` (`nobody`), `nice -n 5`, `oom_score_adj 800`; strict `Host` + `Origin` validation; single-use 60 s HMAC-SHA1 purpose-bound tokens via `Sec-WebSocket-Protocol`; single-owner talk lock + 10 s idle + 5 min max cap; rotates secret on password change; `mediad=0` privacy kill switch. **Caveat**: `/ws/talk` currently allows passwordless LAN access until password is set or gate restored. |
| `webapp/on_camera/index_v09.html`, `setup_v09.html`, `docs_v010.html`, `openapi.json`, `qr_mini.js` | Embedded Web UI, setup page, offline Swagger UI, OpenAPI schema | DOM XSS via camera name/label/SSID/NVR host, external CDN tracking/exfiltration. | 100% offline / zero CDN / zero external fonts or scripts; HTML escaping (`esc()`) and `textContent` used for dynamic fields; `X-Frame-Options: DENY`. |
| `webapp/server.py`, `rtsp_bridge.py`, `onvif_client.py`, `tls_cert.py` | Optional PC companion web gateway | Exposing LAN camera beyond `localhost`, CSRF/DNS rebinding, leaking launch key. | Binds `127.0.0.1` by default; requires `--https` to bind `0.0.0.0`; random launch key in `HttpOnly; SameSite=Strict` cookie; strict CSP + Host/Origin/`Sec-Fetch-Site`; never exposes Wi-Fi/SSH/backup endpoints. |

### B. HTTPS + WSS Multiplexer (`webapp/tlsd/`)

| File | Role | Potential Threats / Attack Surface | Built-in Controls & Mitigations |
|---|---|---|---|
| `webapp/tlsd/cctv_tlsd.c`, `cctv_mbedtls_config.h`, `S99tlsd` | Single-port `:443` TLS 1.2/1.3 reverse proxy splitting HTTP → `127.0.0.1:80` and `/ws/*` → `127.0.0.1:8081`, auto-generating ECDSA P-256 CA & SAN leaf | TLS parser bugs, private key exposure, slowloris connection exhaustion, MITM before CA is installed, peer-IP masking (`127.0.0.1`). | Pinned mbedTLS 3.6.3 LTS (SHA-256 verified by `fetch_mbedtls.sh`); drops to `uid 65534` after binding `:443` and loading certs; bounded worker/connection count + timeouts; unique per-device CA (`0600`); `S99tlsd` auto-re-signs leaf SAN on IP/hostname change without regenerating CA. |

### C. Wi-Fi QR Provisioning & Voice Prompts (`webapp/qr_setup/`)

| File | Role | Potential Threats / Attack Surface | Built-in Controls & Mitigations |
|---|---|---|---|
| `webapp/qr_setup/vf_qrsetup.c`, `wifi_qr.c`, `S98qrsetup` | AP-mode camera lens QR scanner (`quirc` + `MIS4001` VI OFFLINE) | Rogue QR shown to camera lens while in setup mode; command injection via crafted SSID/passphrase; colliding with `swann_2505ac` or `vf-capture` on `/dev/vi`. | Runs **only** when `/mnt/persist/cctv/wpa.conf` is absent; refuses `/dev/vi` if `swann_2505ac` or `vf-capture` is running (`exit 79`); requires 2 consecutive identical frames; computes PBKDF2-SHA1 PSK in C and writes hex-encoded SSID + 64-hex PSK (`0600`, zero shell interpolation, zero plaintext password); tears down VI before signaling `S99network`. |
| `webapp/qr_setup/cctv_speak.c`, `gen_voice_prompts.py`, `voice/*.ulaw` | Standalone `/dev/ao` + `/dev/acomm` + GPIO 17 speaker prompt player | Colliding with `swann_2505ac` on `/dev/ao`; leaving GPIO 17 speaker amp powered on; hanging boot on stalled DMA. | Refuses `/dev/ao` while `swann_2505ac` runs (`exit 79`); serialized via `flock(/tmp/cctv-speak.lock)`; hard 15 s playback timeout + signal handlers guaranteeing GPIO 17 OFF and full MMZ/acomm/AO teardown (0 MMZ leaks verified on silicon). |
| `webapp/qr_setup/luci_camnet_qr.js` | OpenWrt LuCI widget displaying `CCTV-CamNet` Wi-Fi QR | Anyone physically viewing the LuCI screen sees the camera Wi-Fi QR/key. | Runs strictly inside authenticated OpenWrt LuCI admin session; zero external requests. |

### D. Raw Open-ISP Bypass (`webapp/raw_isp/`)

| File | Role | Potential Threats / Attack Surface | Built-in Controls & Mitigations |
|---|---|---|---|
| `webapp/raw_isp/cam/cam_rawcap.c`, `rawisp-ctl` | Hardware-exclusive `MIS4001` zero-ISP raw Bayer TCP server (port `9000`) | Unauthenticated raw video eavesdropping on port `9000`; crashing `/dev/vi` if started alongside `swann_2505ac`/`vf-capture`; I2C register tampering. | Off-PATH (`/usr/libexec/cctv/cam-rawcap`), **never auto-started**; requires explicit Web UI/API toggle (`POST /api/rawisp`); fresh per-session 32-hex `AUTH` token (`0600` `/run/cam-rawcap.token`); `/proc` conflict guard refuses start if `S99camera`/`swann_2505ac`/`vf-capture` runs; `rawisp-ctl` stops supervisor loop cleanly and restarts normal media on stop. |
| `webapp/raw_isp/pc/raw_server.py`, `isp_pipeline.py`, `bayer_codec.py` | Local PC Open-ISP decoder & control UI (port `8090`) | Exposing PC decode server to LAN; saving private frames unintentionally. | Binds `127.0.0.1:8090` by default; decodes in RAM (never saves images unless user clicks download). |

### E. Brick-Proof A/B RO SquashFS & Wi-Fi OTA (`webapp/ab_ota/`)

| File | Role | Potential Threats / Attack Surface | Built-in Controls & Mitigations |
|---|---|---|---|
| `webapp/ab_ota/ab_init.c`, `ab_state.c`, `cctv_ota.c`, `S99ab-commit` | Stage-1 `pivot_root` slot selector + streaming MTD OTA writer + 2-strike auto-rollback | Unauthorized firmware upload; corrupted/truncated image bricking device; flashing active slot or U-Boot/kernel. | `POST /api/ota/upload|switch|commit` strictly requires camera password (`cfg_pass[0]`), `X-CCTV-Request: 1`, and managing `nvr_ip` when `managed=1`; refuses writing to active slot or non-`slot_a`/`slot_b` MTDs; validates SquashFS magic/size + full SHA-256 read-back from SPI NOR; 2-strike rollback automatically reverts to last committed slot on boot failure. |

### F. Init Scripts, Kernel Modules, Vendor-Free Stack & Flash Tools (`sdimage/`, `sdflash/`, `tools/`)

| File | Role | Potential Threats / Attack Surface | Built-in Controls & Mitigations |
|---|---|---|---|
| `sdimage/overlay/etc/init.d/S95ssh` | Dropbear SSH supervisor | Remote root shell if enabled with weak password or left open. | **OFF by default**; enabling requires camera password + SSH public key + physical button press confirmation; auto-disabled immediately if password is cleared. |
| `sdimage/overlay/etc/init.d/S99network` | Wi-Fi station + setup hotspot manager | Outbound cloud leaks; rogue Wi-Fi hijack. | Strips default route & DNS unless `internet=1`; never opens setup hotspot on Wi-Fi outage (only when `wpa.conf` is absent after physical Reset); auto-reverts failed Wi-Fi switches. |
| `sdimage/overlay/etc/init.d/S97media`, `S81mount_fs`, `S98tuning`, `S99camera`, `S04gpio` | Hardware init, kernel modules, watermark, vendor app launcher | Kernel module crash loop; loading stock modules vs GPL modules; exposing `/proc/flash/regop/spinor`. | 10-minute boot crash-guard auto-falls back to stock `gpio_driver.ko`/`motor.ko` if custom module panics; skips `efuse.sh` (prevents irreversible eFuse programming); hides raw flash procfs; `bindlocal.so` confines vendor TCP ports. |
| `sdimage/kmod/src/gpio_driver.c`, `motor.c` | GPL-2.0 kernel drivers for `/dev/gpio` and `/dev/stepper0` | Kernel memory corruption via malformed ioctls or stepper writes. | Fixed slot bounds (`MAX_PINS=20`), `copy_from_user`/`copy_to_user` checks, mutex serialization, bounds-checked motor limits. |
| `sdimage/vf/*` (`vf-capture`, `vf-rtspd`) | Vendor-free capture & RTSP server | Unauthenticated RTSP if `rtsp.auth=off`; MMZ/VI faults. | Supports RTSP Digest auth (`rtsp.auth=auto`); non-root/hardened ring buffers; full ASan/UBSan offline test suites. |
| `sdflash/make_sd_update.py`, `check_sd_update.py` | Stock U-Boot `lsupdate` SD flasher packer & validator | Corrupt header (`type 1 → 2`) reaching `config`; writing U-Boot (`mtd0`) or `bootargs` (`mtd1`) and bricking the camera. | Hardcoded refusal of `boot`/`bootargs`/`config` slots; independent re-parse & MD5/SHA-256 verification; rejects primary sizes in `TYPE2_UNSAFE` range so even a bit-flip in header type cannot reach `config`; canary card verifies U-Boot build without writing flash. |
| `tools/sd_boot.py` | Serial UART U-Boot RAM-boot & flash helper | Accidental flash overwrite during testing. | `testboot` / `maintboot` are strictly RAM-only (no `saveenv`, `ro` mtdparts); `flash` verifies SquashFS size + byte-for-byte `cmp.b` read-back before `saveenv`. |
| `backup_rom/stock_rom_backup_sanitized.zip` | Sanitized stock firmware backup | Leaking personal Wi-Fi, cloud keys, or MAC; flashing stock re-enables Swann cloud. | `config_erased.bin` is 100% blank `0xFF`; `bootargs_sanitized.bin` has dummy MAC `02:00:00:00:00:01` + valid CRC32; `RESTORE_NOTE.txt` warns users to keep their own `bootargs`/`config`. |

---

## 3. Production Deployment Hardening Checklist

Before putting a flashed camera into daily use:
1. **Set a camera password** in **Settings → Password** (or adopt via your NVR `POST /api/adopt`).
2. **Isolate cameras on a dedicated VLAN** (e.g., `CCTV-CamNet` with no internet routing and firewall rules allowing only your NVR to access TCP `554`, `80`, `443`).
3. **Install `/ca.crt`** on your phone/PC and bookmark `https://<camera-ip>/` (avoid plain HTTP with Basic auth).
4. **Re-enable mandatory password for `/ws/talk`** if you ever plan to run without a camera password (see Section 1 table above).
5. **Keep SSH disabled** unless actively debugging, and remove `UPDATE.bin` from any SD card left inside the camera.
