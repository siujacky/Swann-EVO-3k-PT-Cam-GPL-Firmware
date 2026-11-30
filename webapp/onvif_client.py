"""Async ONVIF SOAP client (WS-UsernameToken + HTTP Digest) for cctv-sd cameras."""

from __future__ import annotations

import base64
import datetime
import hashlib
import os
import xml.etree.ElementTree as ET
from typing import Any, Callable, Dict, List, Optional, Tuple

import aiohttp

from rtsp_bridge import build_digest_header, parse_digest_challenge


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1] if "}" in tag else tag


def _find_text(elem: Optional[ET.Element], name: str, default: str = "") -> str:
    if elem is None:
        return default
    for node in elem.iter():
        if _local(node.tag) == name and node.text is not None:
            return node.text.strip()
    return default


def _build_wsse_header(username: str, password: str) -> str:
    nonce = os.urandom(16)
    created = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    digest_raw = hashlib.sha1(nonce + created.encode("utf-8") + password.encode("utf-8")).digest()
    digest_b64 = base64.b64encode(digest_raw).decode("ascii")
    nonce_b64 = base64.b64encode(nonce).decode("ascii")
    return (
        '<s:Header>'
        '<wsse:Security xmlns:wsse="http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-wssecurity-secext-1.0.xsd"'
        ' xmlns:wsu="http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-wssecurity-utility-1.0.xsd">'
        "<wsse:UsernameToken>"
        f"<wsse:Username>{_xml_esc(username)}</wsse:Username>"
        '<wsse:Password Type="http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-username-token-profile-1.0#PasswordDigest">'
        f"{digest_b64}</wsse:Password>"
        '<wsse:Nonce EncodingType="http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-soap-message-security-1.0#Base64Binary">'
        f"{nonce_b64}</wsse:Nonce>"
        f"<wsu:Created>{created}</wsu:Created>"
        "</wsse:UsernameToken>"
        "</wsse:Security>"
        "</s:Header>"
    )


def _xml_esc(s: str) -> str:
    return (
        s.replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
        .replace("'", "&apos;")
    )


class OnvifClient:
    """Talks to onvifd SOAP endpoints (/onvif/{device,media,ptz,events}_service)."""

    def __init__(
        self,
        session: aiohttp.ClientSession,
        get_http_target: Callable[[], Tuple[str, int, str, str]],
    ) -> None:
        self._session = session
        self._get_target = get_http_target

    async def call(self, service: str, body_xml: str, timeout: float = 5.0) -> ET.Element:
        host, port, user, password = self._get_target()
        path = f"/onvif/{service}"
        url = f"http://{host}:{port}{path}"
        hdr_xml = _build_wsse_header(user or "admin", password) if password else ""
        envelope = (
            '<?xml version="1.0" encoding="utf-8"?>'
            '<s:Envelope xmlns:s="http://www.w3.org/2003/05/soap-envelope"'
            ' xmlns:tds="http://www.onvif.org/ver10/device/wsdl"'
            ' xmlns:trt="http://www.onvif.org/ver10/media/wsdl"'
            ' xmlns:tptz="http://www.onvif.org/ver20/ptz/wsdl"'
            ' xmlns:tev="http://www.onvif.org/ver10/events/wsdl"'
            ' xmlns:tt="http://www.onvif.org/ver10/schema">'
            f"{hdr_xml}<s:Body>{body_xml}</s:Body></s:Envelope>"
        ).encode("utf-8")

        # the login goes to the configured camera only: no redirect is followed, and the reply has a size limit
        headers = {"Content-Type": "application/soap+xml; charset=utf-8"}
        for attempt in (0, 1):
            async with self._session.post(
                url, data=envelope, headers=headers, timeout=aiohttp.ClientTimeout(total=timeout), allow_redirects=False
            ) as r:
                raw = bytearray()
                async for chunk in r.content.iter_chunked(65536):
                    raw += chunk
                    if len(raw) > 262144:
                        raise RuntimeError("the camera's ONVIF reply is too large")
                text = raw.decode("utf-8", "replace")
                ch = parse_digest_challenge(r.headers.get("WWW-Authenticate", "")) if r.status == 401 else {}
                if attempt == 0 and ch and password:
                    headers["Authorization"] = build_digest_header("POST", path, user or "admin", password, ch, 1)
                    continue
                if r.status != 200:
                    raise RuntimeError(self._extract_fault(text, r.status))
                if "<!DOCTYPE" in text or "<!ENTITY" in text:
                    raise RuntimeError("unexpected ONVIF reply")
                return ET.fromstring(text)
        raise RuntimeError("unreachable")

    @staticmethod
    def _extract_fault(xml_text: str, status: int) -> str:
        try:
            root = ET.fromstring(xml_text)
            reason = _find_text(root, "Text") or _find_text(root, "faultstring")
            if reason:
                return f"ONVIF fault ({status}): {reason}"
        except Exception:
            pass
        return f"ONVIF HTTP {status}"

    async def get_device_info(self) -> Dict[str, str]:
        root = await self.call("device_service", "<tds:GetDeviceInformation/>")
        return {
            "manufacturer": _find_text(root, "Manufacturer"),
            "model": _find_text(root, "Model"),
            "firmware": _find_text(root, "FirmwareVersion"),
            "serial": _find_text(root, "SerialNumber"),
            "hardware_id": _find_text(root, "HardwareId"),
        }

    async def get_profiles(self) -> List[Dict[str, Any]]:
        root = await self.call("media_service", "<trt:GetProfiles/>")
        profiles: List[Dict[str, Any]] = []
        for elem in root.iter():
            if _local(elem.tag) == "Profiles":
                tok = elem.attrib.get("token", "")
                name = _find_text(elem, "Name")
                width = _find_text(elem, "Width")
                height = _find_text(elem, "Height")
                enc = _find_text(elem, "Encoding")
                profiles.append(
                    {
                        "token": tok,
                        "name": name,
                        "width": int(width) if width.isdigit() else 0,
                        "height": int(height) if height.isdigit() else 0,
                        "encoding": enc,
                    }
                )
        return profiles

    async def get_stream_uri(self, profile_token: str = "Profile_1") -> str:
        root = await self.call(
            "media_service",
            "<trt:GetStreamUri>"
            "<trt:StreamSetup><tt:Stream>RTP-Unicast</tt:Stream>"
            "<tt:Transport><tt:Protocol>RTSP</tt:Protocol></tt:Transport></trt:StreamSetup>"
            f"<trt:ProfileToken>{_xml_esc(profile_token)}</trt:ProfileToken>"
            "</trt:GetStreamUri>",
        )
        return _find_text(root, "Uri")

    async def get_media_capabilities(self) -> Dict[str, Any]:
        root = await self.call("media_service", "<trt:GetServiceCapabilities/>")
        caps: Dict[str, Any] = {}
        for elem in root.iter():
            if _local(elem.tag) == "Capabilities":
                for k, v in elem.attrib.items():
                    caps[k] = v == "true" if v in ("true", "false") else v
        return caps

    async def get_audio_outputs(self) -> List[Dict[str, str]]:
        try:
            root = await self.call("media_service", "<trt:GetAudioOutputs/>")
        except Exception:
            return []
        outs: List[Dict[str, str]] = []
        for elem in root.iter():
            if _local(elem.tag) == "AudioOutputs":
                outs.append({"token": elem.attrib.get("token", "")})
        return outs

    async def get_ptz_status(self, profile_token: str = "Profile_1") -> Dict[str, Any]:
        root = await self.call(
            "ptz_service",
            f"<tptz:GetStatus><tptz:ProfileToken>{_xml_esc(profile_token)}</tptz:ProfileToken></tptz:GetStatus>",
        )
        pan = tilt = 0.0
        move_status = "IDLE"
        for elem in root.iter():
            if _local(elem.tag) == "PanTilt":
                if "x" in elem.attrib:
                    pan = float(elem.attrib["x"])
                    tilt = float(elem.attrib.get("y", "0"))
                elif elem.text:
                    move_status = elem.text.strip()
        return {"pan": pan, "tilt": tilt, "move_status": move_status, "utc_time": _find_text(root, "UtcTime")}

    async def get_presets(self, profile_token: str = "Profile_1") -> List[Dict[str, Any]]:
        root = await self.call(
            "ptz_service",
            f"<tptz:GetPresets><tptz:ProfileToken>{_xml_esc(profile_token)}</tptz:ProfileToken></tptz:GetPresets>",
        )
        presets: List[Dict[str, Any]] = []
        for elem in root.iter():
            if _local(elem.tag) == "Preset":
                tok = elem.attrib.get("token", "")
                name = _find_text(elem, "Name", f"Preset {tok}")
                pan = tilt = 0.0
                for sub in elem.iter():
                    if _local(sub.tag) == "PanTilt" and "x" in sub.attrib:
                        pan = float(sub.attrib["x"])
                        tilt = float(sub.attrib.get("y", "0"))
                presets.append({"token": tok, "name": name, "pan": pan, "tilt": tilt})
        presets.sort(key=lambda p: int(p["token"]) if str(p["token"]).isdigit() else 999)
        return presets

    async def set_preset(self, token: Optional[str] = None, profile_token: str = "Profile_1") -> str:
        tok_xml = f"<tptz:PresetToken>{_xml_esc(str(token))}</tptz:PresetToken>" if token else ""
        root = await self.call(
            "ptz_service",
            f"<tptz:SetPreset><tptz:ProfileToken>{_xml_esc(profile_token)}</tptz:ProfileToken>{tok_xml}</tptz:SetPreset>",
        )
        return _find_text(root, "PresetToken")

    async def goto_preset(self, token: str, speed: float = 1.0, profile_token: str = "Profile_1") -> None:
        sp = max(0.1, min(1.0, float(speed)))
        await self.call(
            "ptz_service",
            f"<tptz:GotoPreset><tptz:ProfileToken>{_xml_esc(profile_token)}</tptz:ProfileToken>"
            f"<tptz:PresetToken>{_xml_esc(str(token))}</tptz:PresetToken>"
            f'<tptz:Speed><tt:PanTilt x="{sp:.2f}" y="{sp:.2f}"/></tptz:Speed>'
            "</tptz:GotoPreset>",
        )

    async def remove_preset(self, token: str, profile_token: str = "Profile_1") -> None:
        await self.call(
            "ptz_service",
            f"<tptz:RemovePreset><tptz:ProfileToken>{_xml_esc(profile_token)}</tptz:ProfileToken>"
            f"<tptz:PresetToken>{_xml_esc(str(token))}</tptz:PresetToken></tptz:RemovePreset>",
        )

    async def set_home_position(self, profile_token: str = "Profile_1") -> None:
        await self.call(
            "ptz_service",
            f"<tptz:SetHomePosition><tptz:ProfileToken>{_xml_esc(profile_token)}</tptz:ProfileToken></tptz:SetHomePosition>",
        )

    async def absolute_move(self, pan: float, tilt: float, speed: float = 0.8, profile_token: str = "Profile_1") -> None:
        x = max(-1.0, min(1.0, float(pan)))
        y = max(-1.0, min(1.0, float(tilt)))
        sp = max(0.1, min(1.0, float(speed)))
        await self.call(
            "ptz_service",
            f"<tptz:AbsoluteMove><tptz:ProfileToken>{_xml_esc(profile_token)}</tptz:ProfileToken>"
            f'<tptz:Position><tt:PanTilt x="{x:.3f}" y="{y:.3f}"/></tptz:Position>'
            f'<tptz:Speed><tt:PanTilt x="{sp:.2f}" y="{sp:.2f}"/></tptz:Speed>'
            "</tptz:AbsoluteMove>",
        )

    async def relative_move(self, dx: float, dy: float, speed: float = 0.8, profile_token: str = "Profile_1") -> None:
        x = max(-1.0, min(1.0, float(dx)))
        y = max(-1.0, min(1.0, float(dy)))
        sp = max(0.1, min(1.0, float(speed)))
        await self.call(
            "ptz_service",
            f"<tptz:RelativeMove><tptz:ProfileToken>{_xml_esc(profile_token)}</tptz:ProfileToken>"
            f'<tptz:Translation><tt:PanTilt x="{x:.3f}" y="{y:.3f}"/></tptz:Translation>'
            f'<tptz:Speed><tt:PanTilt x="{sp:.2f}" y="{sp:.2f}"/></tptz:Speed>'
            "</tptz:RelativeMove>",
        )

    async def send_aux(self, cmd: str, profile_token: str = "Profile_1") -> str:
        root = await self.call(
            "ptz_service",
            f"<tptz:SendAuxiliaryCommand><tptz:ProfileToken>{_xml_esc(profile_token)}</tptz:ProfileToken>"
            f"<tptz:AuxiliaryData>{_xml_esc(cmd)}</tptz:AuxiliaryData></tptz:SendAuxiliaryCommand>",
        )
        return _find_text(root, "AuxiliaryResponse")

    async def get_summary(self) -> Dict[str, Any]:
        info = await self.get_device_info()
        profiles = await self.get_profiles()
        for p in profiles:
            try:
                p["uri"] = await self.get_stream_uri(p["token"])
            except Exception as e:
                p["uri"] = f"(error: {e})"
        caps = await self.get_media_capabilities()
        ptz = await self.get_ptz_status()
        presets = await self.get_presets()
        audio_outputs = await self.get_audio_outputs()
        return {
            "device": info,
            "profiles": profiles,
            "media_capabilities": caps,
            "audio_outputs": audio_outputs,
            "ptz_status": ptz,
            "presets": presets,
        }
