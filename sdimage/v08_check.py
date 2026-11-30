#!/usr/bin/env python3
"""cctv-sd v0.8 check from the PC: network checks only, read-only (no settings changed, no PTZ move).

(The only POSTs are ONVIF SOAP queries, and onvif_test.py's PullPoint subscription, which it removes again.)

usage (Windows, in C:\\cctv-1):  python -I sdimage\\v08_check.py [--host 192.168.1.114] [options]

Prints one PASS / FAIL line per check (INFO lines carry numbers), and exits with the number of
failures (0 = all passed). Run it in each state of sdimage/V08_RAMTEST.md (Boot A, Boot B, after
each flash step). Checks:
  page      GET /: the v0.8 control page (inline SVG favicon, the RSSI code), security headers
  favicon   GET /favicon.ico -> 204 No Content (no body)
  status    GET /api/status: firmware "cctv-sd v0.8"; pan/tilt calibration done (ptz_cal state ok)
  debug     GET /api/debug: wifi_rssi_dbm (wpa_supplicant's RSSI, -127..-1 dBm; null only at a driver level of 90 % or
            more, see check_debug), wifi_level_dbm (the driver's 0-100
            level), net_mode, watchdog (--boot), processes, router ping, no route / DNS to the internet,
            no outside connections; app / onvifd log tails without known error lines
  ssh       GET /api/ssh: state consistent with port 22
  streams   RTSP /live/profile.0 and /live/HD via tools/rtsp_probe.py: video packets + keyframe
  onvif     tools/onvif_test.py (no --move): no FAIL line; GetDeviceInformation FirmwareVersion v0.8
  discovery WS-Discovery Probe (unicast UDP 3702) -> ProbeMatches naming the device service
  mdns      legacy unicast mDNS query (UDP 5353) for <name>.local -> the camera's address
  ports     TCP connect scan: only 80 and 554 answer (22 too while SSH runs)
Options:
  --boot flash|test   expected watchdog state: flash boot "armed, ..."; testboot "not armed (maintenance
                      boot)" (default: either is accepted, the state is printed)
  --user/--password   web login, if a camera password is set (onvif_test.py has no login: skipped then)
  --full-ports        scan 1-65535 (default: 1-1024 + the vendor app's known ports)
  --no-streams --no-onvif --no-ports    skip those checks
Standard library only; the camera's replies are treated as untrusted data."""
import argparse
import concurrent.futures
import json
import os
import random
import re
import socket
import struct
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

try:                                   # hardened XML parser when available (the replies are untrusted)
    import defusedxml.ElementTree as ET
except ImportError:
    import xml.etree.ElementTree as ET

HERE = os.path.dirname(os.path.abspath(__file__))
TOOLS = os.path.join(os.path.dirname(HERE), "tools")
FIRMWARE = "cctv-sd v0.8"
# TCP ports the vendor app or stock services used (all must be closed from the LAN): REST 85, 2018,
# npcnnt 8686, cmd_exe 9958, telnet 23, ftp 21, the stock web 8080/443 ...
VENDOR_PORTS = [21, 23, 53, 85, 443, 1935, 2018, 3000, 5000, 6668, 7070, 8000, 8080, 8443, 8554, 8686, 8888,
                9000, 9527, 9954, 9958, 10080, 34567, 49152]

fails = 0


def report(ok, name, detail=""):
    global fails
    if ok is None:
        print(f"INFO {name}" + (f": {detail}" if detail else ""), flush=True)
        return
    print(("PASS " if ok else "FAIL ") + name + (f"  ({detail})" if detail else ""), flush=True)
    fails += not ok


class Web:
    def __init__(self, host, port, user, password, timeout=10):
        self.base = f"http://{host}:{port}" if port != 80 else f"http://{host}"
        handlers = []
        if user:
            pm = urllib.request.HTTPPasswordMgrWithDefaultRealm()
            pm.add_password(None, self.base + "/", user, password or "")
            handlers += [urllib.request.HTTPDigestAuthHandler(pm), urllib.request.HTTPBasicAuthHandler(pm)]
        self.opener = urllib.request.build_opener(*handlers)
        self.timeout = timeout

    def get(self, path):
        """(status, headers dict lower-case, body bytes); status 0 = no connection"""
        req = urllib.request.Request(self.base + path, headers={"Connection": "close"})
        try:
            with self.opener.open(req, timeout=self.timeout) as r:
                return r.status, {k.lower(): v for k, v in r.headers.items()}, r.read(2_000_000)
        except urllib.error.HTTPError as e:
            return e.code, {k.lower(): v for k, v in e.headers.items()}, e.read(2_000_000)
        except (OSError, ValueError) as e:
            return 0, {}, str(e).encode()

    def json(self, path):
        st, h, b = self.get(path)
        try:
            return st, json.loads(b)
        except ValueError:
            return st, None


def raw_get(host, port, path, timeout=10):
    """a GET over a plain socket (to see the exact header lines of a 204): (status, header lines, body)"""
    try:
        s = socket.create_connection((host, port), timeout=timeout)
    except OSError as e:
        return 0, [], str(e).encode()
    s.sendall(f"GET {path} HTTP/1.1\r\nHost: {host}\r\nConnection: close\r\n\r\n".encode())
    data = b""
    try:
        while len(data) < 1_000_000:
            d = s.recv(65536)
            if not d:
                break
            data += d
    except socket.timeout:
        pass
    s.close()
    head, _, body = data.partition(b"\r\n\r\n")
    lines = head.decode("latin-1").split("\r\n")
    m = re.match(r"HTTP/1\.[01] (\d{3})", lines[0]) if lines else None
    return (int(m.group(1)) if m else 0), lines[1:], body


def check_page(web, a):
    st, h, b = web.get("/")
    report(st == 200 and b"cctv-sd camera" in b and "text/html" in h.get("content-type", ""), "page: GET / serves the control page",
           f"HTTP {st}" + (" - a camera password is set: pass --user / --password" if st == 401 else ""))
    if st != 200:
        return
    m = re.search(rb'<link rel="icon" href="data:image/svg\+xml,([^"]+)">', b)
    svg = urllib.parse.unquote(m.group(1).decode("ascii", "replace")) if m else ""
    report(bool(m) and svg.startswith("<svg") and svg.endswith("</svg>") and "viewBox" in svg,
           "page: inline SVG favicon (<link rel=icon href=data:image/svg+xml,...>)", f"{len(svg)} chars" if m else "no icon link")
    report(b"function wifiSig(d)" in b and b"wifi_rssi_dbm" in b, "page: v0.8 Wi-Fi signal code (RSSI in dBm, driver level as %)")
    report(h.get("x-frame-options") == "DENY" and h.get("referrer-policy") == "no-referrer", "page: security headers",
           f"X-Frame-Options {h.get('x-frame-options')}, Referrer-Policy {h.get('referrer-policy')}")


def check_favicon(a):
    st, lines, body = raw_get(a.host, a.port, "/favicon.ico")
    names = [ln.split(":", 1)[0].strip().lower() for ln in lines]
    report(st == 204 and body == b"" and "content-length" not in names, "favicon: GET /favicon.ico -> 204 No Content",
           f"HTTP {st}, {len(body)} body bytes" + (", has Content-Length" if "content-length" in names else ""))


def check_status(web, a):
    st, s = web.json("/api/status")
    if not s:
        report(False, "status: GET /api/status", f"HTTP {st}")
        return None
    report(s.get("firmware") == FIRMWARE, f"status: firmware {FIRMWARE}", s.get("firmware"))
    pc = s.get("ptz_cal") or {}
    t_end = time.time() + 40
    while pc.get("state") == "running" and time.time() < t_end:       # a run in progress: wait for its end
        time.sleep(2)
        st, s2 = web.json("/api/status")
        if s2:
            s, pc = s2, s2.get("ptz_cal") or {}
    report(pc.get("state") == "ok" and s.get("ptz_calibrated") is True and s.get("calibrating") is False,
           "ptz: pan/tilt calibrated by onvifd (ptz_cal state ok, both axes with limits)",
           f"state {pc.get('state')}, mode {pc.get('mode')}, auto_runs {pc.get('auto_runs')}, msg: {str(pc.get('msg', ''))[:110]}")
    report(pc.get("mode") == "auto", "ptz: ptz_calibrate=auto (onvifd calibrates at boot, not the vendor app)", pc.get("mode"))
    report(None, "ptz position", f"pan {s.get('pan')} tilt {s.get('tilt')} (steps {s.get('pan_steps')} / {s.get('tilt_steps')})")
    return s


BAD_APP = ("can't resolve", "can't load library", "libstdc++ shim", "terminate called", "Segmentation", "Aborted",
           "freetype2.c", "draw_and_save", "Failed to open vertical motor device", "Failed to open horizontal motor device",
           "invalid motor direction", "sensor init failed at", "isp init failed at")


def check_debug(web, a):
    st, d = web.json("/api/debug")
    if not d:
        report(False, "debug: GET /api/debug", f"HTTP {st}")
        return None
    r = d.get("wifi_rssi_dbm")
    lv = d.get("wifi_level_dbm")
    num = lambda v: isinstance(v, int) and not isinstance(v, bool)
    # onvifd passes on -127..-1 (wpa_supplicant's 0 means "no value": null). The Realtek driver's RSSI may be its
    # 0-100 level minus 100 (one of the two mappings in its public source, inferred), so a camera close to its
    # router can report -9..-1, and 0 = null at 100 %: neither is a fault.
    if num(r) and -127 <= r <= -1:
        report(True, "wifi: RSSI from wpa_supplicant (wifi_rssi_dbm, dBm)", f"{r} dBm, link {d.get('wifi_linkspeed_mbps')} Mbit/s")
        if r > -10:
            report(None, "wifi: RSSI above -10 dBm", "a very strong signal (with this driver's level - 100 mapping: level 91-99 %)")
    elif r is None and num(lv) and lv >= 90:
        report(None, "wifi: no RSSI from wpa_supplicant (wifi_rssi_dbm null) at a driver level of %d %%" % lv,
               "expected at 100 %% if the driver's RSSI is its level - 100 (0 = no value); the page shows 'Signal %d %%'" % lv)
    else:
        report(False, "wifi: RSSI from wpa_supplicant (wifi_rssi_dbm, dBm)", f"{r} dBm, link {d.get('wifi_linkspeed_mbps')} Mbit/s")
    report(num(lv) and 0 <= lv <= 100, "wifi: driver level wifi_level_dbm is the 0-100 value (shown as %, not dBm)",
           f"level {lv}, quality {d.get('wifi_quality')}")
    report(d.get("net_mode") == "station", "wifi: station mode", d.get("net_mode"))
    wd = d.get("watchdog") or ""
    if a.boot == "flash":
        ok = wd == "armed, 60 s timeout, fed every 5 s"
    elif a.boot == "test":
        ok = wd.startswith("not armed")
    else:
        ok = wd == "armed, 60 s timeout, fed every 5 s" or wd.startswith("not armed")
    report(ok, f"watchdog ({a.boot or 'flash or test'} boot)", wd)
    pr = d.get("processes") or {}
    report(all(pr.get(k) is True for k in ("vendor_app", "wpa_supplicant", "udhcpc")), "processes: vendor app, wpa_supplicant, udhcpc running", pr)
    rp = d.get("router_ping") or {}
    report(rp.get("sent", 0) > 0 and rp.get("lost", 99) <= 1 and rp.get("last_ms") is not None,
           "router ping answers (at most 1 of the last 30 lost)", f"{rp.get('gateway')}: last {rp.get('last_ms')} ms, {rp.get('lost')} of {rp.get('sent')} lost")
    report(d.get("default_route") is False and d.get("dns_servers") == 0 and not d.get("external_tcp"),
           "LAN only: no default route, no DNS, no outside TCP connections",
           f"route {d.get('default_route')}, dns {d.get('dns_servers')}, outside {d.get('external_tcp')}")
    ch = d.get("callhome") or {}
    report(None, "call-home blocked so far", f"{ch.get('blocked_connects')} connections, {ch.get('blocked_dns')} lookups")
    report(d.get("firmware") == FIRMWARE, f"debug: firmware {FIRMWARE}", d.get("firmware"))
    report(None, "uptime / memory", f"{d.get('uptime_s')} s, {d.get('mem_avail_kb')} kB available, load {d.get('load')}")
    app = d.get("app_log") or []
    bad = [ln for ln in app if any(m in ln for m in BAD_APP)]
    report(not bad, "vendor app log (last 40 lines): no loader / C++ shim / font / motor / sensor error lines", "; ".join(bad)[:300])
    olog = d.get("onvifd_log") or []
    bad = [ln for ln in olog if re.search(r"ptz: .*FAILED|ERROR|watchdog .*(fail|FAIL)", ln)]
    report(not bad, "onvifd log (last 25 lines): no ptz FAILED / ERROR lines", "; ".join(bad)[:300])
    nlog = d.get("net_log") or []
    bad = [ln for ln in nlog if re.search(r"not associated - restarting|restarting the IP setup|cctv-wpa missing|neither cctv-wpa", ln)]
    report(not bad, "network log (last 15 lines): no Wi-Fi restarts, cctv-wpa present", "; ".join(bad)[:300])
    return d


def check_ssh(web):
    st, j = web.json("/api/ssh")
    if not j:
        report(False, "ssh: GET /api/ssh", f"HTTP {st}")
        return None
    report(None, "ssh", f"enabled {j.get('enabled')}, running {j.get('running')}, keys {len(j.get('keys') or [])}")
    return j


def check_streams(a):
    for path in ("live/profile.0", "live/HD"):
        url = f"rtsp://{a.host}:{a.rtsp_port}/{path}"
        try:
            p = subprocess.run([sys.executable, "-I", os.path.join(TOOLS, "rtsp_probe.py"), url, "--secs", str(a.secs)],
                               capture_output=True, text=True, timeout=a.secs + 40)
            out = p.stdout + p.stderr
        except (OSError, subprocess.TimeoutExpired) as e:
            out = str(e)
        m = re.search(r"--- (H26[45]): (\d+) RTP packets, (\d+) kbit/s", out)
        res = re.search(r"RESULT: (.*)", out)
        report("STREAM OK" in out, f"stream {path}: video packets + keyframe",
               (f"{m.group(1)}, {m.group(2)} packets, {m.group(3)} kbit/s" if m else out.strip().splitlines()[-1][:160] if out.strip() else "no output")
               + (f" - {res.group(1)}" if res else ""))


def soap(a, path, body):
    env = ('<?xml version="1.0" encoding="UTF-8"?><s:Envelope xmlns:s="http://www.w3.org/2003/05/soap-envelope" '
           'xmlns:tds="http://www.onvif.org/ver10/device/wsdl"><s:Body>' + body + "</s:Body></s:Envelope>")
    req = urllib.request.Request(f"http://{a.host}:{a.port}{path}", env.encode(), {"Content-Type": "application/soap+xml"})
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, r.read(500_000)
    except urllib.error.HTTPError as e:
        return e.code, e.read(500_000)
    except OSError as e:
        return 0, str(e).encode()


def check_onvif(a):
    st, b = soap(a, "/onvif/device_service", "<tds:GetDeviceInformation/>")
    fw = ""
    if b"<!" not in b:                 # no DTD / entities: a plain element tree only (stdlib fallback parser)
        try:
            fw = next((e.text or "" for e in ET.fromstring(b).iter() if e.tag.endswith("FirmwareVersion")), "")
        except ET.ParseError:
            pass
    report(st == 200 and fw == FIRMWARE, f"onvif: GetDeviceInformation FirmwareVersion {FIRMWARE}",
           f"HTTP {st}, {fw!r}" + (" - a camera password is set: ONVIF needs a login" if st in (400, 401) else ""))
    if a.user:
        report(None, "onvif: tools/onvif_test.py skipped (it has no login; a camera password is set)")
        return
    try:
        p = subprocess.run([sys.executable, "-I", os.path.join(TOOLS, "onvif_test.py"), f"http://{a.host}:{a.port}"],
                           capture_output=True, text=True, timeout=180)
        out = p.stdout + p.stderr
    except (OSError, subprocess.TimeoutExpired) as e:
        out = str(e)
    oks = len(re.findall(r"(?m)^OK", out))
    bad = re.findall(r"(?m)^FAIL.*$", out)
    tb = "Traceback" in out
    report(oks >= 20 and not bad and not tb, "onvif: tools/onvif_test.py (Device, Media, PTZ status, Events, API)",
           f"{oks} OK, {len(bad)} FAIL" + (": " + "; ".join(bad)[:200] if bad else "") + (" - it crashed" if tb else ""))


def check_discovery(a):
    mid = "urn:uuid:%08x-%04x-4%03x-8%03x-%012x" % (random.getrandbits(32), random.getrandbits(16), random.getrandbits(12),
                                                    random.getrandbits(12), random.getrandbits(48))
    probe = ('<?xml version="1.0" encoding="UTF-8"?><e:Envelope xmlns:e="http://www.w3.org/2003/05/soap-envelope" '
             'xmlns:w="http://schemas.xmlsoap.org/ws/2004/08/addressing" xmlns:d="http://schemas.xmlsoap.org/ws/2005/04/discovery" '
             'xmlns:dn="http://www.onvif.org/ver10/network/wsdl"><e:Header><w:MessageID>' + mid + '</w:MessageID>'
             '<w:To e:mustUnderstand="true">urn:schemas-xmlsoap-org:ws:2005:04:discovery</w:To>'
             '<w:Action e:mustUnderstand="true">http://schemas.xmlsoap.org/ws/2005/04/discovery/Probe</w:Action></e:Header>'
             '<e:Body><d:Probe><d:Types>dn:NetworkVideoTransmitter</d:Types></d:Probe></e:Body></e:Envelope>')
    u = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    u.settimeout(3)
    data = b""
    try:
        u.sendto(probe.encode(), (a.host, 3702))
        data, _ = u.recvfrom(16384)
    except OSError:
        pass
    finally:
        u.close()
    txt = data.decode("utf-8", "replace")
    report("ProbeMatches" in txt and f"http://{a.host}" in txt and mid in txt,
           "ws-discovery: a unicast Probe gets ProbeMatches with the device service address",
           (re.search(r"<[^>]*XAddrs>([^<]*)<", txt).group(1) if re.search(r"<[^>]*XAddrs>([^<]*)<", txt) else f"{len(data)} bytes"))


def check_mdns(a, name):
    if not name:
        report(False, "mdns: no camera name from /api/status")
        return
    qid = random.getrandbits(16)
    q = struct.pack(">HHHHHH", qid, 0, 1, 0, 0, 0)
    for label in (name, "local"):
        q += bytes([len(label)]) + label.encode()
    q += b"\x00" + struct.pack(">HH", 1, 1)
    u = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    u.settimeout(3)
    r = b""
    try:
        u.sendto(q, (a.host, 5353))
        r, _ = u.recvfrom(4096)
    except OSError:
        pass
    finally:
        u.close()
    ok = len(r) >= 12 and r[:2] == q[:2] and struct.unpack(">H", r[6:8])[0] >= 1 and socket.inet_aton(a.host) in r
    report(ok, f"mdns: {name}.local resolves to {a.host} (legacy unicast query, UDP 5353)", f"{len(r)} bytes")


def check_ports(a, ssh_running):
    ports = list(range(1, 65536)) if a.full_ports else sorted(set(range(1, 1025)) | set(VENDOR_PORTS))

    def probe(p):
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        s.settimeout(1.5)
        try:
            return p if s.connect_ex((a.host, p)) == 0 else None
        except OSError:
            return None
        finally:
            s.close()
    with concurrent.futures.ThreadPoolExecutor(max_workers=32) as ex:
        found = sorted(p for p in ex.map(probe, ports) if p)
    want = {a.port, a.rtsp_port} | ({22} if ssh_running else set())
    report(set(found) == want, f"ports: only {sorted(want)} answer over TCP ({len(ports)} ports scanned)",
           f"open: {found}")


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--host", default="192.168.1.114")
    ap.add_argument("--port", type=int, default=80)
    ap.add_argument("--rtsp-port", type=int, default=554)
    ap.add_argument("--boot", choices=["flash", "test"])
    ap.add_argument("--user")
    ap.add_argument("--password")
    ap.add_argument("--secs", type=float, default=4.0, help="seconds per RTSP stream probe")
    ap.add_argument("--full-ports", action="store_true")
    ap.add_argument("--no-streams", action="store_true")
    ap.add_argument("--no-onvif", action="store_true")
    ap.add_argument("--no-ports", action="store_true")
    a = ap.parse_args()
    if a.user and a.password is None:
        sys.exit("--password is needed with --user")
    try:                               # a name (cctv-7d21.local) is fine too: the probes below need the address
        a.host = socket.gethostbyname(a.host)
    except OSError as e:
        sys.exit(f"cannot resolve {a.host}: {e}")
    print(f"== cctv-sd v0.8 check of {a.host} (HTTP :{a.port}, RTSP :{a.rtsp_port}) - read-only", flush=True)
    web = Web(a.host, a.port, a.user, a.password)
    check_page(web, a)
    check_favicon(a)
    s = check_status(web, a) or {}
    check_debug(web, a)
    j = check_ssh(web) or {}
    if not a.no_streams:
        check_streams(a)
    if not a.no_onvif:
        check_onvif(a)
        check_discovery(a)
    check_mdns(a, s.get("name"))
    if not a.no_ports:
        check_ports(a, j.get("running") is True)
    print(f"== {fails} failure(s)" if fails else "== ALL PASSED", flush=True)
    sys.exit(min(fails, 100))


if __name__ == "__main__":
    main()
