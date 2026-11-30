#!/usr/bin/env python3
"""Generate and validate OpenAPI 3.0.3 specification (openapi.json) for cctv-sd v0.10.

Every endpoint, HTTP method, header, and form field matches sdimage/onvif/onvifd.c
and webapp/on_camera/onvifd-nonvendor-api.diff so AI agents and Swagger tools can
discover and drive the camera accurately.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Dict

HERE = Path(__file__).resolve().parent
DIFF = HERE / "onvifd-nonvendor-api.diff"
OUT = HERE / "openapi.json"


def parse_vf_rules() -> Dict[str, Any]:
    props: Dict[str, Any] = {}
    pat = re.compile(
        r'^\+\s*\{\s*"([^"]+)",\s*\'([ibes])\',\s*(-?\d+),\s*(-?\d+),\s*"([^"]*)",\s*(NULL|"[^"]+"),\s*(\d+)\s*\}'
    )
    for line in DIFF.read_text(encoding="utf-8").splitlines():
        m = pat.match(line)
        if not m:
            continue
        key, typ, lo, hi, default, choices, expert = m.groups()
        lo_i, hi_i = int(lo), int(hi)
        p: Dict[str, Any] = {"default": default}
        if typ == "i":
            p["type"] = "integer"
            p["minimum"] = lo_i
            p["maximum"] = hi_i
            p["default"] = int(default)
            p["description"] = f"Integer [{lo_i}..{hi_i}] (default {default})"
        elif typ == "b":
            p["type"] = "string"
            p["enum"] = ["0", "1"]
            p["description"] = f"Boolean flag 0|1 (default {default})"
        elif typ == "e":
            ch = choices.strip('"').split("|")
            p["type"] = "string"
            p["enum"] = ch
            p["description"] = f"Enum ({', '.join(ch)}; default {default})"
        else:
            p["type"] = "string"
            p["maxLength"] = hi_i
            p["description"] = f"Safe ASCII string up to {hi_i} chars"
        if expert == "1":
            p["description"] += " [expert]"
        props[key] = p
    assert len(props) >= 40, f"Expected >=40 VF_RULES, parsed {len(props)}"
    return props


def form_body(properties: Dict[str, Any], required: list[str] | None = None) -> Dict[str, Any]:
    schema: Dict[str, Any] = {"type": "object", "properties": properties}
    if required:
        schema["required"] = required
    return {
        "required": bool(required),
        "content": {"application/x-www-form-urlencoded": {"schema": schema}},
    }


def post_op(
    op_id: str,
    tag: str,
    summary: str,
    description: str,
    properties: Dict[str, Any] | None = None,
    required: list[str] | None = None,
    responses: Dict[str, Any] | None = None,
    security: list[Dict[str, Any]] | None = None,
) -> Dict[str, Any]:
    op: Dict[str, Any] = {
        "tags": [tag],
        "operationId": op_id,
        "summary": summary,
        "description": description,
        "parameters": [{"$ref": "#/components/parameters/CsrfHeader"}],
        "responses": responses or {
            "200": {"$ref": "#/components/responses/OkJson"},
            "400": {"$ref": "#/components/responses/ErrorJson"},
            "401": {"$ref": "#/components/responses/Unauthorized"},
            "403": {"$ref": "#/components/responses/Forbidden"},
        },
    }
    if properties is not None:
        op["requestBody"] = form_body(properties, required)
    if security is not None:
        op["security"] = security
    return op


def get_op(
    op_id: str,
    tag: str,
    summary: str,
    description: str,
    responses: Dict[str, Any] | None = None,
    security: list[Dict[str, Any]] | None = None,
) -> Dict[str, Any]:
    op: Dict[str, Any] = {
        "tags": [tag],
        "operationId": op_id,
        "summary": summary,
        "description": description,
        "responses": responses or {
            "200": {"$ref": "#/components/responses/OkJson"},
            "401": {"$ref": "#/components/responses/Unauthorized"},
            "403": {"$ref": "#/components/responses/Forbidden"},
        },
    }
    if security is not None:
        op["security"] = security
    return op


def build_spec() -> Dict[str, Any]:
    vf_props = parse_vf_rules()

    spec: Dict[str, Any] = {
        "openapi": "3.0.3",
        "info": {
            "title": "SWIFI-SE3KPT Open Camera API (cctv-sd v0.10)",
            "version": "0.10.0",
            "description": (
                "Local-only HTTP (:80) and HTTPS (:443) REST + media control API for AI agents, NVRs, and automation.\n\n"
                "AI Agent Quickstart:\n"
                "1. Every POST /api/* call MUST include header `X-CCTV-Request: 1` and `Content-Type: application/x-www-form-urlencoded` (except `/api/ota/upload`, which takes raw `application/octet-stream`).\n"
                "2. Auth: Open by default after reset; once `admin_pass` is set, use HTTP Digest or Basic auth (`admin_user` / `admin_pass`). `/api/adopt/info`, `/openapi.json`, `/docs`, and `/ca.crt` are read-only and unauthenticated.\n"
                "3. Live RTSP video/audio: `rtsp://<camera-ip>:554/live/HD` (2304x1728) and `rtsp://<camera-ip>:554/live/profile.0` (960x720).\n"
                "4. Browser/AI WebSockets (single-use HMAC tokens from `GET /api/media/token`, passed as `Sec-WebSocket-Protocol: cctv1, <token>`):\n"
                "   - `wss://<ip>/ws/video?stream=sd|hd` (fMP4 H.264)\n"
                "   - `wss://<ip>/ws/audio` (8 kHz mono G.711 PCMU)\n"
                "   - `wss://<ip>/ws/talk` (2-way speaker backchannel, 160-byte 8 kHz PCMU frames)\n"
                "5. Raw Bayer 10-bit Sensor Bypass: `POST /api/rawisp` (`action=start`) opens authenticated TCP port `9000` (`AUTH <token>\\n` -> `RAW1` 2304x1728 frames)."
            ),
        },
        "servers": [{"url": "/", "description": "This camera (HTTP :80 or HTTPS :443)"}],
        "tags": [
            {"name": "Status & Discovery", "description": "Camera telemetry, diagnostics, events, and CA certificate"},
            {"name": "Live Media & Snapshot", "description": "WebSocket media tokens (video/audio/talk) and JPEG snapshot"},
            {"name": "PTZ & Presets", "description": "Pan/tilt motor control, 8 presets, home, and calibration"},
            {"name": "Settings & Watermark", "description": "Persistent camera configuration, video watermark/label, and clock"},
            {"name": "VF Sensor & ISP", "description": "Vendor-free encoder, ISP, OSD, audio, and NPU parameters"},
            {"name": "Raw Open-ISP (Port 9000)", "description": "Hardware-exclusive MIS4001 zero-ISP raw Bayer capture toggle"},
            {"name": "NVR Adoption", "description": "Fleet adoption lifecycle and IP-locked managed mode"},
            {"name": "A/B Firmware OTA", "description": "Brick-proof dual-slot SquashFS firmware status, upload, switch, and commit"},
            {"name": "System, Wi-Fi & SSH", "description": "Wi-Fi scanning/switching, backup/restore, external events, SSH, and reboot"},
        ],
        "security": [{"DigestAuth": []}, {"BasicAuth": []}],
        "components": {
            "securitySchemes": {
                "DigestAuth": {"type": "http", "scheme": "digest", "description": "Preferred auth when admin_pass is set (required for POST /api/unadopt)."},
                "BasicAuth": {"type": "http", "scheme": "basic", "description": "Supported when admin_pass is set (use over HTTPS :443)."},
            },
            "parameters": {
                "CsrfHeader": {
                    "name": "X-CCTV-Request",
                    "in": "header",
                    "required": True,
                    "description": "Anti-CSRF header required on all POST /api/* endpoints (must equal '1').",
                    "schema": {"type": "string", "enum": ["1"], "default": "1"},
                }
            },
            "responses": {
                "OkJson": {
                    "description": "Success JSON response",
                    "content": {"application/json": {"schema": {"type": "object", "additionalProperties": True}}},
                },
                "ErrorJson": {
                    "description": "Invalid parameters or command error",
                    "content": {
                        "application/json": {
                            "schema": {
                                "type": "object",
                                "properties": {"ok": {"type": "boolean", "example": False}, "error": {"type": "string"}},
                            }
                        }
                    },
                },
                "Unauthorized": {"description": "HTTP Digest/Basic authentication required (when admin_pass is set)"},
                "Forbidden": {"description": "Blocked by CSRF header check, DNS-rebinding Host/Origin guard, or NVR managed-mode IP lock"},
            },
        },
        "paths": {
            "/api/status": {
                "get": get_op(
                    "get_camera_status",
                    "Status & Discovery",
                    "Get live camera status, RTSP URL, PTZ coordinates, Wi-Fi RSSI, and health",
                    "Returns camera identity, `rtsp` URL, uptime, Wi-Fi signal/SSID, PTZ pan/tilt/home position, active events, media stack (`vendor`|`vf`), `mediad_running`, and NVR adoption flags.",
                )
            },
            "/api/debug": {
                "get": get_op(
                    "get_camera_debug",
                    "Status & Discovery",
                    "Get detailed diagnostics (IP, MAC, firmware, memory, router ping, time)",
                    "Returns detailed system diagnostics including `ip`, `mac`, `firmware`, `time_utc`, `uptime_s`, memory stats, and network/callhome checks.",
                )
            },
            "/api/events": {
                "get": get_op(
                    "get_camera_events",
                    "Status & Discovery",
                    "Get active motion/AI/external events and last 20 event timestamps",
                    "Returns currently active event flags (`active`) and the 20 most recent timestamped events (`recent`).",
                )
            },
            "/ca.crt": {
                "get": get_op(
                    "get_root_ca_cert",
                    "Status & Discovery",
                    "Download the camera's self-generated ECDSA P-256 Root CA certificate (PEM)",
                    "Install this Root CA once on a phone/PC/NVR to trust `https://<camera-ip>/` with zero browser warnings.",
                    responses={"200": {"description": "PEM X.509 Root CA certificate", "content": {"application/x-x509-ca-cert": {"schema": {"type": "string"}}}}},
                    security=[],
                )
            },
            "/openapi.json": {
                "get": get_op(
                    "get_openapi_spec",
                    "Status & Discovery",
                    "Get this OpenAPI 3.0.3 JSON schema (also aliased at /api/openapi.json)",
                    "Machine-readable OpenAPI 3.0.3 document describing all camera endpoints for AI agents, Swagger UI, and code generators.",
                    security=[],
                )
            },
            "/api/media/token": {
                "get": get_op(
                    "get_media_tokens",
                    "Live Media & Snapshot",
                    "Mint single-use 60 s WebSocket tokens for live video, audio, and 2-way talk",
                    "Returns `ws_port`, `enabled`, `mediad_running`, `auth_required`, and one-time HMAC tokens `tokens.video`, `tokens.audio`, and `tokens.talk`. Send the token in `Sec-WebSocket-Protocol: cctv1, <token>` when opening `/ws/video?stream=sd|hd`, `/ws/audio`, or `/ws/talk` on `:443` (WSS) or `:8081` (WS).",
                )
            },
            "/api/snapshot.jpg": {
                "get": get_op(
                    "get_jpeg_snapshot",
                    "Live Media & Snapshot",
                    "Capture latest live JPEG frame (VF mode when jpeg.fps > 0)",
                    "Returns a fresh JPEG snapshot from `vf-capture` when `jpeg.fps > 0` (returns 503 if snapshots are disabled or in vendor mode where RTSP frame grab should be used).",
                    responses={
                        "200": {"description": "JPEG image", "content": {"image/jpeg": {"schema": {"type": "string", "format": "binary"}}}},
                        "503": {"description": "JPEG snapshot disabled (jpeg.fps=0) or unavailable"},
                    },
                )
            },
            "/api/ptz": {
                "post": post_op(
                    "control_ptz",
                    "PTZ & Presets",
                    "Move, stop, home, or position the pan/tilt motors",
                    "Supports continuous directional motion (`left`/`right`/`up`/`down`), `stop`, `home`, `set_home`, absolute normalized coordinates (`abs` with `pan`/`tilt` in `[-1.0, 1.0]`), and relative step (`rel` with `dx`/`dy`).",
                    properties={
                        "move": {"type": "string", "enum": ["left", "right", "up", "down", "stop", "home", "set_home", "abs", "rel"], "description": "PTZ action", "example": "home"},
                        "speed": {"type": "number", "minimum": 0.05, "maximum": 1.0, "default": 0.6, "description": "Motor speed (0.05..1.0)"},
                        "pan": {"type": "number", "minimum": -1.0, "maximum": 1.0, "description": "Target pan coordinate for move=abs (-1..1)"},
                        "tilt": {"type": "number", "minimum": -1.0, "maximum": 1.0, "description": "Target tilt coordinate for move=abs (-1..1)"},
                        "dx": {"type": "number", "minimum": -1.0, "maximum": 1.0, "description": "Relative pan delta for move=rel"},
                        "dy": {"type": "number", "minimum": -1.0, "maximum": 1.0, "description": "Relative tilt delta for move=rel"},
                    },
                    required=["move"],
                )
            },
            "/api/ptz/presets": {
                "get": get_op(
                    "list_ptz_presets",
                    "PTZ & Presets",
                    "List saved pan/tilt presets (tokens 1..8)",
                    "Returns all saved PTZ preset tokens (`1..8`) with their normalized `pan` and `tilt` coordinates.",
                ),
                "post": post_op(
                    "manage_ptz_preset",
                    "PTZ & Presets",
                    "Save, recall (goto), or delete a PTZ preset (1..8)",
                    "Use `action=set` to save current position (auto-picks next free slot if `token` omitted), `action=goto` to move to `token`, or `action=remove` to delete `token`.",
                    properties={
                        "action": {"type": "string", "enum": ["goto", "set", "remove"], "description": "Preset operation", "example": "goto"},
                        "token": {"type": "integer", "minimum": 1, "maximum": 8, "description": "Preset slot 1..8 (optional for action=set)", "example": 1},
                        "speed": {"type": "number", "minimum": 0.05, "maximum": 1.0, "default": 0.9, "description": "Move speed for action=goto"},
                    },
                    required=["action"],
                ),
            },
            "/api/ptz/calibrate": {
                "post": post_op(
                    "calibrate_ptz",
                    "PTZ & Presets",
                    "Start or abort pan/tilt end-stop calibration (~15 s)",
                    "Runs full mechanical end-stop sweep (`action=start`, rate-limited) or stops an in-progress sweep (`action=abort`).",
                    properties={"action": {"type": "string", "enum": ["start", "abort"], "default": "start", "description": "start or abort"}},
                )
            },
            "/api/config": {
                "get": get_op(
                    "get_camera_config",
                    "Settings & Watermark",
                    "Read persistent camera configuration (name, watermark label, timezone, network, auth)",
                    "Returns current settings from `/mnt/persist/cctv/camera.conf` (never exposes plaintext passwords).",
                ),
                "post": post_op(
                    "update_camera_config",
                    "Settings & Watermark",
                    "Update persistent camera settings (including video watermark label, LED, timezone, auth)",
                    "Persists one or more camera settings atomically to `/mnt/persist/cctv/camera.conf`. Send only the fields you want to change.",
                    properties={
                        "name": {"type": "string", "description": "Camera mDNS hostname (1-32 of a-z, 0-9, -)", "example": "front-door"},
                        "label": {"type": "string", "description": "On-video watermark text / OSD label (empty resets default)", "example": "Front Porch"},
                        "tz": {"type": "string", "description": "POSIX TZ string (e.g. CST6CDT,M3.2.0,M11.1.0 or UTC0)", "example": "CST6CDT,M3.2.0,M11.1.0"},
                        "led": {"type": "string", "enum": ["0", "1"], "description": "Status LED on/off"},
                        "pan_invert": {"type": "string", "enum": ["0", "1"], "description": "Invert horizontal pan direction"},
                        "tilt_invert": {"type": "string", "enum": ["0", "1"], "description": "Invert vertical tilt direction"},
                        "tracking": {"type": "string", "enum": ["0", "1"], "description": "Auto-tracking toggle (vendor app)"},
                        "highlight": {"type": "string", "enum": ["0", "1"], "description": "Motion highlight box (vendor app)"},
                        "internet": {"type": "string", "enum": ["0", "1"], "description": "Allow outbound internet routing (0 = LAN-only)"},
                        "net_mode": {"type": "string", "enum": ["dhcp", "static"], "description": "IPv4 addressing mode"},
                        "ip": {"type": "string", "description": "Static IPv4 address (when net_mode=static)"},
                        "mask": {"type": "string", "description": "Static IPv4 netmask"},
                        "gw": {"type": "string", "description": "Static IPv4 gateway"},
                        "dns": {"type": "string", "description": "Static DNS server IPv4"},
                        "ntp": {"type": "string", "description": "Custom NTP server hostname or IPv4"},
                        "mediad": {"type": "string", "enum": ["0", "1"], "description": "Enable (1) or stop (0) WebSocket browser live media daemon"},
                        "ptz_calibrate": {"type": "string", "enum": ["auto", "app", "off"], "description": "Boot-time PTZ calibration policy"},
                        "admin_user": {"type": "string", "description": "Admin username (default: admin)"},
                        "admin_pass": {"type": "string", "description": "Set/change admin password (8-64 printable ASCII, no spaces)"},
                        "clear_auth": {"type": "string", "enum": ["1"], "description": "Set to 1 to remove admin password (also disables SSH)"},
                    },
                ),
            },
            "/api/time": {
                "post": post_op(
                    "set_camera_time",
                    "Settings & Watermark",
                    "Set the camera system clock from a Unix epoch timestamp",
                    "Sets UTC system clock directly (useful on isolated offline LANs without NTP).",
                    properties={"epoch": {"type": "integer", "description": "Unix timestamp in seconds (UTC)", "example": 1795824000}},
                    required=["epoch"],
                )
            },
            "/api/vf/status": {
                "get": get_op(
                    "get_vf_status",
                    "VF Sensor & ISP",
                    "Get vendor-free media pipeline status (media mode, capture FPS, RTSP clients, health)",
                    "Reports whether the camera booted in `vf` or `vendor` mode, `vf-capture` / `vf-rtspd` health, live FPS, bitrates, and active streams.",
                )
            },
            "/api/vf/config": {
                "get": get_op(
                    "get_vf_config",
                    "VF Sensor & ISP",
                    "Read all vendor-free encoder, ISP, OSD, audio, RTSP, and NPU settings",
                    "Returns current effective values and schema metadata for all VF parameters.",
                ),
                "post": post_op(
                    "update_vf_config",
                    "VF Sensor & ISP",
                    "Update vendor-free sensor, ISP, bitrate, OSD watermark, audio, or NPU settings",
                    "Send one or more VF keys (validated strictly against compiled VF_RULES) to persist and apply live.",
                    properties=vf_props,
                ),
            },
            "/api/rawisp": {
                "get": get_op(
                    "get_rawisp_status",
                    "Raw Open-ISP (Port 9000)",
                    "Check whether Raw Open-ISP Mode (port 9000) is active and get session token",
                    "Returns `available`, `active`, `port` (9000), and the active per-session 32-hex `token` when running.",
                ),
                "post": post_op(
                    "toggle_rawisp_mode",
                    "Raw Open-ISP (Port 9000)",
                    "Start or stop zero-ISP MIS4001 10-bit Bayer RAW TCP streaming on port 9000",
                    "`action=start` cleanly stops normal H.264/RTSP (`swann_2505ac` or `vf-capture`), verifies `/dev/vi` is free, generates a fresh one-time auth token, and launches `cam-rawcap` on TCP port `9000`. `action=stop` tears down `cam-rawcap` and immediately resumes normal video + audio.",
                    properties={"action": {"type": "string", "enum": ["start", "stop"], "description": "start or stop Raw Open-ISP mode", "example": "start"}},
                    required=["action"],
                ),
            },
            "/api/adopt/info": {
                "get": get_op(
                    "get_adopt_info",
                    "NVR Adoption",
                    "Unauthenticated read-only camera discovery & adoption status",
                    "Always accessible (even when `managed=1` or password-protected). Returns `model`, `firmware`, `mac`, `name`, `managed`, `nvr_host`, `managed_since`, `password_set`, `rtsp_hd` (`/live/HD`), `rtsp_sd` (`/live/profile.0`), and `capabilities`.",
                    security=[],
                )
            },
            "/api/adopt": {
                "post": post_op(
                    "adopt_camera",
                    "NVR Adoption",
                    "Atomically adopt camera into NVR-managed mode (locks API/ONVIF to nvr_ip)",
                    "Returns `409` if already adopted. Atomically persists `managed=1`, `nvr_host`, `nvr_ip` (defaults to TCP peer IP), `managed_since`, admin credentials, and optional `name`/`ntp`/`tz`/`mediad`. Once adopted, `/` shows a static splash page and non-NVR IPs get `403` on `/api/*` and `/onvif/*` (except `/api/adopt/info`).",
                    properties={
                        "nvr_host": {"type": "string", "description": "Managing NVR hostname or label (1-64 chars)", "example": "nvr-home.local"},
                        "nvr_ip": {"type": "string", "description": "Managing NVR IPv4 (defaults to caller TCP peer IP)", "example": "192.168.1.10"},
                        "managed_since": {"type": "string", "description": "Optional UTC timestamp (defaults to camera UTC time)"},
                        "admin_user": {"type": "string", "default": "admin", "description": "Admin username"},
                        "admin_pass": {"type": "string", "description": "Admin password (8-64 chars; required if none set yet)"},
                        "name": {"type": "string", "description": "Optional camera hostname"},
                        "ntp": {"type": "string", "description": "Optional NVR NTP server"},
                        "tz": {"type": "string", "description": "Optional POSIX TZ string"},
                        "mediad": {"type": "string", "enum": ["0", "1"], "description": "Set to 0 to disable on-camera browser media daemon"},
                    },
                    required=["nvr_host"],
                )
            },
            "/api/unadopt": {
                "post": post_op(
                    "unadopt_camera",
                    "NVR Adoption",
                    "Release camera from NVR-managed mode (requires Digest auth + managing nvr_ip)",
                    "Strictly requires HTTP Digest auth (rejects Basic), `X-CCTV-Request: 1`, and TCP peer IP equal to `nvr_ip`. Clears `managed`, `nvr_host`, `nvr_ip`, and `managed_since` (and optionally clears `admin_pass` when `clear_auth=1`).",
                    properties={"clear_auth": {"type": "string", "enum": ["0", "1"], "default": "0", "description": "Set to 1 to also clear admin_pass and stop SSH"}},
                    security=[{"DigestAuth": []}],
                )
            },
            "/api/ota/status": {
                "get": get_op(
                    "get_ota_status",
                    "A/B Firmware OTA",
                    "Get A/B dual-slot SquashFS partition layout, active slot, trial state, and boot counter",
                    "Returns current A/B slot (`a`|`b`), next boot slot, trial/committed state, and partition sizes.",
                )
            },
            "/api/ota/upload": {
                "post": {
                    "tags": ["A/B Firmware OTA"],
                    "operationId": "upload_ota_firmware",
                    "summary": "Stream a SquashFS rootfs image to the inactive A/B flash slot",
                    "description": "Requires a camera password, `X-CCTV-Request: 1`, and raw SquashFS binary body (`application/octet-stream`). Verifies SquashFS magic/size and read-back hash before arming a 2-strike trial boot.",
                    "parameters": [{"$ref": "#/components/parameters/CsrfHeader"}],
                    "requestBody": {
                        "required": True,
                        "content": {"application/octet-stream": {"schema": {"type": "string", "format": "binary"}}},
                    },
                    "responses": {
                        "200": {"$ref": "#/components/responses/OkJson"},
                        "400": {"$ref": "#/components/responses/ErrorJson"},
                        "401": {"$ref": "#/components/responses/Unauthorized"},
                        "403": {"$ref": "#/components/responses/Forbidden"},
                    },
                }
            },
            "/api/ota/switch": {
                "post": post_op(
                    "switch_ota_slot",
                    "A/B Firmware OTA",
                    "Switch next boot to the other A/B slot (requires camera password)",
                    "Arms slot `a` or `b` (or toggles to the inactive slot if `slot` is omitted) for the next reboot.",
                    properties={"slot": {"type": "string", "enum": ["a", "b"], "description": "Target slot (a or b; optional to toggle)"}},
                )
            },
            "/api/ota/commit": {
                "post": post_op(
                    "commit_ota_slot",
                    "A/B Firmware OTA",
                    "Commit the currently running trial A/B slot as permanent",
                    "Marks the current A/B trial boot healthy so it will not roll back on subsequent reboots.",
                )
            },
            "/api/event": {
                "post": post_op(
                    "trigger_external_event",
                    "System, Wi-Fi & SSH",
                    "Inject an external AI/NVR event (fall or presence) into ONVIF event stream",
                    "Allows an external AI detector to assert `fall` or `presence` on the camera's ONVIF PullPoint/event API for `hold` seconds.",
                    properties={
                        "type": {"type": "string", "enum": ["fall", "presence"], "description": "External event topic", "example": "presence"},
                        "state": {"type": "string", "enum": ["0", "1", "true", "false"], "default": "1", "description": "Active (1/true) or cleared (0/false)"},
                        "hold": {"type": "integer", "minimum": 1, "maximum": 3600, "default": 60, "description": "Hold duration in seconds (1..3600)"},
                    },
                    required=["type"],
                )
            },
            "/api/wifi/scan": {
                "get": get_op(
                    "scan_wifi_networks",
                    "System, Wi-Fi & SSH",
                    "Scan nearby 2.4 GHz Wi-Fi access points",
                    "Triggers a fresh scan (rate-limited to 15 s) and returns visible SSIDs, RSSI, channel, and security mode.",
                )
            },
            "/api/wifi": {
                "post": post_op(
                    "switch_wifi_network",
                    "System, Wi-Fi & SSH",
                    "Test and switch to a new Wi-Fi network (auto-reverts on failure)",
                    "Writes candidate credentials and attempts association; automatically reverts to the previous Wi-Fi network if association fails.",
                    properties={
                        "ssid": {"type": "string", "description": "Target Wi-Fi SSID (1-32 chars)"},
                        "password": {"type": "string", "description": "WPA2 passphrase (empty for open network)"},
                    },
                    required=["ssid"],
                )
            },
            "/api/export": {
                "get": get_op(
                    "export_camera_backup",
                    "System, Wi-Fi & SSH",
                    "Export camera settings & SSH authorized keys backup text",
                    "Downloads an INI-style settings backup (suitable for `POST /api/import`).",
                    responses={"200": {"description": "Plaintext settings backup", "content": {"text/plain": {"schema": {"type": "string"}}}}},
                )
            },
            "/api/import": {
                "post": post_op(
                    "import_camera_backup",
                    "System, Wi-Fi & SSH",
                    "Restore settings from an exported backup and reboot",
                    "Restores settings from `GET /api/export` (max 20 KiB) and schedules a reboot in 2 seconds.",
                    properties={"data": {"type": "string", "description": "Full text contents from GET /api/export"}},
                    required=["data"],
                )
            },
            "/api/ssh": {
                "get": get_op(
                    "get_ssh_status",
                    "System, Wi-Fi & SSH",
                    "Get SSH server status and installed authorized public keys",
                    "Returns `enabled`, `running`, `port`, `password_set`, and installed SSH public keys.",
                ),
                "post": post_op(
                    "manage_ssh",
                    "System, Wi-Fi & SSH",
                    "Manage SSH public keys or toggle SSH (enabling requires physical button confirm)",
                    "Supports adding/removing SSH public keys and toggling SSH.",
                    properties={
                        "action": {"type": "string", "enum": ["enable", "disable", "add_key", "del_key"], "description": "SSH management action"},
                        "key": {"type": "string", "description": "OpenSSH public key line (for add_key)"},
                        "id": {"type": "string", "description": "Key index/fingerprint (for del_key)"},
                    },
                ),
            },
            "/api/reboot": {
                "post": post_op(
                    "reboot_camera",
                    "System, Wi-Fi & SSH",
                    "Reboot the camera cleanly (in 1.5 seconds)",
                    "Schedules a clean Linux reboot after returning HTTP 200.",
                )
            },
        },
    }
    return spec


def validate(spec: Dict[str, Any]) -> None:
    assert spec["openapi"] == "3.0.3"
    assert spec["info"]["title"] and spec["info"]["version"]
    seen_ops = set()
    refs = []

    def walk(obj: Any) -> None:
        if isinstance(obj, dict):
            if "$ref" in obj:
                refs.append(obj["$ref"])
            for v in obj.values():
                walk(v)
        elif isinstance(obj, list):
            for v in obj:
                walk(v)

    walk(spec)
    for ref in refs:
        assert ref.startswith("#/"), f"External ref not allowed: {ref}"
        cur: Any = spec
        for part in ref[2:].split("/"):
            assert part in cur, f"Broken $ref: {ref}"
            cur = cur[part]

    post_count = 0
    get_count = 0
    for path, item in spec["paths"].items():
        assert path.startswith("/"), f"Bad path: {path}"
        for method, op in item.items():
            assert method in ("get", "post"), f"Unexpected method {method} on {path}"
            op_id = op["operationId"]
            assert op_id not in seen_ops, f"Duplicate operationId: {op_id}"
            seen_ops.add(op_id)
            if method == "post":
                post_count += 1
                assert any(p.get("$ref") == "#/components/parameters/CsrfHeader" for p in op.get("parameters", [])), (
                    f"POST {path} missing CsrfHeader"
                )
            else:
                get_count += 1
    print(f"Validated OpenAPI 3.0.3: {len(spec['paths'])} paths, {get_count} GET + {post_count} POST = {len(seen_ops)} unique operations, {len(refs)} valid $refs")


def main() -> None:
    spec = build_spec()
    validate(spec)
    # Compact JSON (lightweight on 67 MB camera RAM and fast over Wi-Fi)
    text = json.dumps(spec, separators=(",", ":"), ensure_ascii=False) + "\n"
    OUT.write_text(text, encoding="utf-8", newline="\n")
    print(f"Wrote {OUT} ({len(text.encode('utf-8'))} bytes)")


if __name__ == "__main__":
    main()
