#!/usr/bin/env python3
"""cctv-sd onvifd v0.8 integration test - runs the real ARM binary (qemu-arm-static) in a
private user/mount/net namespace (see run.sh): dummy wlan0 = 192.168.4.1, tmpfs over
/mnt /tmp /var/log /run, fake reboot/killall/busybox. Standard library only."""
import base64, hashlib, json, os, random, re, socket, struct, sys, threading, time, urllib.parse
import xml.etree.ElementTree as ET

H, P = "127.0.0.1", 8080
PERSIST = "/mnt/persist/cctv"
results = []


def check(name, cond, info=""):
    results.append((name, bool(cond)))
    print(("PASS " if cond else "FAIL ") + name + ("" if cond else "   -> " + str(info)[:400]), flush=True)
    return cond


def http(method, path, body=None, headers=None, host=H, hosthdr=None, raw=None):
    s = socket.create_connection((host, P), timeout=15)
    if raw is not None:
        s.sendall(raw)
    else:
        hd = {"Host": hosthdr or f"{host}:{P}", "Connection": "close"}
        hd.update(headers or {})
        data = b""
        if body is not None:
            data = body.encode() if isinstance(body, str) else body
            hd.setdefault("Content-Type", "application/x-www-form-urlencoded")
            hd["Content-Length"] = str(len(data))
        s.sendall((f"{method} {path} HTTP/1.1\r\n" + "".join(f"{k}: {v}\r\n" for k, v in hd.items()) + "\r\n").encode() + data)
    resp = b""
    while True:
        try:
            d = s.recv(65536)
        except socket.timeout:
            break
        if not d:
            break
        resp += d
    s.close()
    head, _, b = resp.partition(b"\r\n\r\n")
    lines = head.decode(errors="replace").split("\r\n")
    try:
        status = int(lines[0].split()[1])
    except Exception:
        status = 0
    h = {}
    for l in lines[1:]:
        k, _, v = l.partition(":")
        h[k.strip().lower()] = v.strip()
    return status, h, b


def post(path, data, auth=None, csrf=True):
    hd = {"X-CCTV-Request": "1"} if csrf else {}
    if auth:
        hd["Authorization"] = auth
    return http("POST", path, urllib.parse.urlencode(data), hd)


def jget(path, auth=None):
    st, h, b = http("GET", path, headers={"Authorization": auth} if auth else None)
    try:
        return st, json.loads(b)
    except Exception:
        return st, None


def read(p):
    try:
        return open(p, encoding="utf-8", errors="replace").read()
    except OSError:
        return ""


def wait_file(p, want=None, secs=5.0):
    end = time.time() + secs
    while time.time() < end:
        t = read(p).strip()
        if t and (want is None or t == want):
            return t
        time.sleep(0.2)
    return read(p).strip()


def digest(method, path, user, pw, challenge, nonce_override=None, nc="00000001"):
    prm = dict(re.findall(r'(\w+)="?([^",]+)"?', challenge))
    realm, nonce = prm.get("realm", "none"), nonce_override or prm.get("nonce", "none")
    cnonce = "0a4f113b"
    ha1 = hashlib.md5(f"{user}:{realm}:{pw}".encode()).hexdigest()
    ha2 = hashlib.md5(f"{method}:{path}".encode()).hexdigest()
    r = hashlib.md5(f"{ha1}:{nonce}:{nc}:{cnonce}:auth:{ha2}".encode()).hexdigest()
    return (f'Digest username="{user}", realm="{realm}", nonce="{nonce}", uri="{path}", qop=auth, '
            f'nc={nc}, cnonce="{cnonce}", response="{r}", algorithm=MD5')


def basic(u, p):
    return "Basic " + base64.b64encode(f"{u}:{p}".encode()).decode()


def wsse(user, pw):
    nonce = os.urandom(16)
    created = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    dg = base64.b64encode(hashlib.sha1(nonce + created.encode() + pw.encode()).digest()).decode()
    return ('<s:Header><wsse:Security xmlns:wsse="http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-wssecurity-secext-1.0.xsd"'
            ' xmlns:wsu="http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-wssecurity-utility-1.0.xsd">'
            f'<wsse:UsernameToken><wsse:Username>{user}</wsse:Username><wsse:Password Type="http://docs.oasis-open.org/'
            'wss/2004/01/oasis-200401-wss-username-token-profile-1.0#PasswordDigest">' + dg + '</wsse:Password>'
            '<wsse:Nonce EncodingType="http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-soap-message-security-1.0'
            f'#Base64Binary">{base64.b64encode(nonce).decode()}</wsse:Nonce><wsu:Created>{created}</wsu:Created>'
            '</wsse:UsernameToken></wsse:Security></s:Header>')


def soap(body, header="", path="/onvif/device_service", auth=None):
    env = ('<?xml version="1.0" encoding="UTF-8"?><s:Envelope xmlns:s="http://www.w3.org/2003/05/soap-envelope"'
           ' xmlns:tds="http://www.onvif.org/ver10/device/wsdl" xmlns:tev="http://www.onvif.org/ver10/events/wsdl">'
           f'{header}<s:Body>{body}</s:Body></s:Envelope>')
    hd = {"Content-Type": "application/soap+xml; charset=utf-8"}
    if auth:
        hd["Authorization"] = auth
    return http("POST", path, env, hd)


def psk(passphrase, ssid):
    return hashlib.pbkdf2_hmac("sha1", passphrase.encode(), ssid.encode(), 4096, 32).hex()


# ======================================================================== station mode
st, h, b = http("GET", "/")
check("GET / serves the control page", st == 200 and b"cctv-sd camera" in b and "text/html" in h.get("content-type", ""), st)
check("the page has the Calibrate Pan/Tilt row and the 'not calibrated' hint", b"Calibrate Pan/Tilt" in b
      and b"' \xc2\xb7 not calibrated'" in b, st)
check("security headers present", h.get("x-frame-options") == "DENY", h)
page = b
st, s = jget("/api/status")
check("GET /api/status is JSON with v0.8 fields", st == 200 and s and s.get("firmware") == "cctv-sd v0.8"
      and s.get("name") == "cctv-7d21" and s.get("auth") is False and "fall" in s.get("events", {}), s)
st, c = jget("/api/config")
check("GET /api/config", st == 200 and c and c.get("net_mode") == "dhcp" and c.get("setup_ssid") == "CCTV-Setup-7D21", c)
st, d = jget("/api/debug")
check("GET /api/debug is valid JSON", st == 200 and d and "callhome" in d and "net_log" in d, st)

# ---- vendor app events (v0.8): StreamOn/StreamOff (RTSP clients coming and going, onvifd's own health probe
# included) stay out of the 20-entry history, so they cannot push real events out; other events still get in.
# onvifd follows /var/log/main/current from its end, so the file must exist before the lines are appended.
APPLOG = "/var/log/main/current"
os.makedirs(os.path.dirname(APPLOG), exist_ok=True)
open(APPLOG, "a").close()
time.sleep(1.5)                                           # onvifd opens the file and seeks to its end
with open(APPLOG, "a") as f:
    for _ in range(25):
        f.write("2026-11-29_00:00:00.00000 [main] EVENT - StreamOff\n")
    f.write("2026-11-29_00:00:01.00000 [main] EVENT - TestMarker xyz\n")
    f.write("2026-11-29_00:00:02.00000 [main] EVENT - StreamOn\n")
ev = []
for _ in range(20):
    time.sleep(0.5)
    st, d = jget("/api/debug")
    ev = [e.get("event") for e in ((d or {}).get("recent_events") or [])]
    if "TestMarker" in ev:
        break
check("vendor events: 25x StreamOff + StreamOn stay out of the history, a real event gets in",
      "TestMarker" in ev and not any(str(n).startswith("Stream") for n in ev), ev)


# ---- favicon (v0.8): the pages carry an inline SVG icon; /favicon.ico answers 204, not 404
def favicon_svg(html):
    """the page's <link rel="icon"> data: URI, decoded and parsed: (svg text, root element or None)"""
    m = re.search(rb'<link rel="icon" href="data:image/svg\+xml,([^"]+)">', html)
    if not m:
        return "", None
    svg = urllib.parse.unquote(m.group(1).decode("ascii", "replace"))
    if "<!" in svg:                                 # no DTD / entities: parse only a plain SVG element tree
        return svg, None
    try:
        return svg, ET.fromstring(svg)
    except ET.ParseError:
        return svg, None


svg, root = favicon_svg(page)
check("the page has an inline SVG favicon (<link rel=icon href=data:image/svg+xml,...>: valid SVG, a camera glyph)",
      root is not None and root.tag == "{http://www.w3.org/2000/svg}svg" and root.get("viewBox")
      and len(root.findall(".//{http://www.w3.org/2000/svg}rect")) == 2 and root.find(".//{http://www.w3.org/2000/svg}path") is not None
      and len(svg) < 1000, svg[:200])
check("the page has exactly one icon link, and no reference to /favicon.ico", page.count(b'rel="icon"') == 1
      and b"favicon.ico" not in page, page.count(b'rel="icon"'))
st, h, b = http("GET", "/favicon.ico")
check("GET /favicon.ico -> 204 No Content: no body, no Content-Length / Content-Type (a browser asking anyway gets no 404)",
      st == 204 and b == b"" and "content-length" not in h and "content-type" not in h
      and h.get("x-frame-options") == "DENY" and "max-age" in h.get("cache-control", ""), (st, h, b[:80]))
st, h, b = http("HEAD", "/favicon.ico")
check("HEAD /favicon.ico -> 204, no body", st == 204 and b == b"", (st, h, b[:80]))
st, h, b = http("GET", "/favicon.ico?v=2")
check("GET /favicon.ico?v=2 -> 204 (query ignored)", st == 204 and b == b"", (st, h))
st, h, b = http("GET", "/favicon.png")
check("other unknown files still 404 (only /favicon.ico is special)", st == 404, st)
st, h, b = http("POST", "/favicon.ico", body="x")
check("POST /favicon.ico is not answered 204 (goes to the SOAP handler as before)", st != 204, st)


# ---- Wi-Fi signal (v0.8): wpa_supplicant's RSSI (SIGNAL_POLL) in /api/debug "wifi_rssi_dbm";
# "wifi_level_dbm" stays: the vendor driver's 0-100 level from /proc/net/wireless (not dBm)
class FakeWpas:
    """wpa_supplicant's control socket (/var/run/wpa_supplicant/wlan0 = /run/... here): SIGNAL_POLL
    as hostap 2.12 prints it (mode "ok"), "FAIL" (not associated: "fail"), no reply ("silent"),
    an RSSI the driver did not give ("zero": RSSI=0)."""
    PATH = "/run/wpa_supplicant/wlan0"
    OK = b"RSSI=-57\nLINKSPEED=65\nNOISE=9999\nFREQUENCY=2437\nWIDTH=20 MHz\nCENTER_FRQ1=2437\nAVG_RSSI=-56\n"

    def __init__(self):
        self.mode, self.polls, self.other = "ok", 0, []
        if os.path.exists(self.PATH):
            os.unlink(self.PATH)
        self.s = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
        self.s.bind(self.PATH)
        self.s.settimeout(0.2)
        self.run = True
        self.t = threading.Thread(target=self.loop, daemon=True)
        self.t.start()

    def loop(self):
        while self.run:
            try:
                req, addr = self.s.recvfrom(4096)
            except socket.timeout:
                continue
            except OSError:
                return
            cmd = req.decode(errors="replace").strip()
            if cmd != "SIGNAL_POLL":
                self.other.append(cmd)
                rep = b"PONG\n" if cmd == "PING" else b"UNKNOWN COMMAND\n"
            else:
                self.polls += 1
                if self.mode == "silent":
                    continue
                rep = {"ok": self.OK, "fail": b"FAIL\n", "zero": b"RSSI=0\nLINKSPEED=0\nNOISE=9999\nFREQUENCY=2437\n"}[self.mode]
            try:
                self.s.sendto(rep, addr)
            except OSError:
                pass

    def stop(self):
        self.run = False
        self.t.join(2)
        self.s.close()
        if os.path.exists(self.PATH):
            os.unlink(self.PATH)


SIG_EVERY = 5.0                                     # onvifd asks wpa_supplicant at most every 5 s
check("GET /api/debug: wifi_rssi_dbm + wifi_linkspeed_mbps are null without a wpa_supplicant; wifi_level_dbm "
      "(the driver's 0-100 level) still an int", d and "wifi_rssi_dbm" in d and d["wifi_rssi_dbm"] is None
      and "wifi_linkspeed_mbps" in d and d["wifi_linkspeed_mbps"] is None and isinstance(d.get("wifi_level_dbm"), int)
      and isinstance(d.get("wifi_quality"), int), d and {k: d.get(k) for k in ("wifi_rssi_dbm", "wifi_linkspeed_mbps", "wifi_level_dbm")})
t_poll = time.time()                                # (the debug request above was the last refresh)
wpas = FakeWpas()


def debug_after_interval():
    """GET /api/debug once the 5 s refresh interval since the last poll has passed: (json, seconds taken)"""
    global t_poll
    time.sleep(max(0.0, t_poll + SIG_EVERY + 0.4 - time.time()))
    t = time.time()
    st, d = jget("/api/debug")
    t_poll = t
    return (d if st == 200 else None), time.time() - t


d, took = debug_after_interval()
check("wpa_supplicant answers SIGNAL_POLL -> /api/debug wifi_rssi_dbm -57, wifi_linkspeed_mbps 65 (one SIGNAL_POLL)",
      d and d.get("wifi_rssi_dbm") == -57 and d.get("wifi_linkspeed_mbps") == 65 and wpas.polls == 1 and not wpas.other,
      (d and {k: d.get(k) for k in ("wifi_rssi_dbm", "wifi_linkspeed_mbps")}, wpas.polls, wpas.other))
st, d = jget("/api/debug")
st2, d2 = jget("/api/debug")
check("...asked at most every 5 s: two more /api/debug right away answer from the last poll (no new SIGNAL_POLL)",
      d and d2 and d.get("wifi_rssi_dbm") == -57 and d2.get("wifi_rssi_dbm") == -57 and wpas.polls == 1, (wpas.polls, d and d.get("wifi_rssi_dbm")))
wpas.mode = "fail"
d, took = debug_after_interval()
check("SIGNAL_POLL answered FAIL (not associated) -> wifi_rssi_dbm null", d and d.get("wifi_rssi_dbm") is None
      and d.get("wifi_linkspeed_mbps") is None and wpas.polls == 2, (d and d.get("wifi_rssi_dbm"), wpas.polls))
wpas.mode = "zero"
d, took = debug_after_interval()
check("RSSI=0 (the driver gave none) -> wifi_rssi_dbm null, not 0 dBm", d and d.get("wifi_rssi_dbm") is None
      and wpas.polls == 3, (d and d.get("wifi_rssi_dbm"), wpas.polls))
wpas.mode = "silent"
d, took = debug_after_interval()
check("a wpa_supplicant that does not answer holds /api/debug at most ~0.3 s (single-threaded server, watchdog): "
      "wifi_rssi_dbm null", d and d.get("wifi_rssi_dbm") is None and wpas.polls == 4 and took < 2.0, (took, d and d.get("wifi_rssi_dbm"), wpas.polls))
t = time.time()
st, s = jget("/api/status")
check("...and the next request is answered at once", st == 200 and time.time() - t < 1.0, time.time() - t)
wpas.mode = "ok"
d, took = debug_after_interval()
check("answering again -> wifi_rssi_dbm -57 again", d and d.get("wifi_rssi_dbm") == -57 and wpas.polls == 5, (d and d.get("wifi_rssi_dbm"), wpas.polls))
wpas.stop()
d, took = debug_after_interval()
check("wpa_supplicant gone (no socket) -> wifi_rssi_dbm null at once", d and d.get("wifi_rssi_dbm") is None and took < 2.0
      and wpas.polls == 5, (took, d and d.get("wifi_rssi_dbm")))
check("the page shows the RSSI as 'Signal -NN dBm' and the driver level only as a percentage (never labelled dBm)",
      b"function wifiSig(d)" in page and b"'Signal ' + d.wifi_rssi_dbm + ' dBm'" in page
      and b"'Signal ' + d.wifi_level_dbm + ' %'" in page and b"wifi_level_dbm + ' dBm'" not in page
      and b"esc(d.wifi_level_dbm) + ' dBm'" not in page and page.count(b"wifiSig(d)") == 3, page.count(b"wifiSig(d)"))
st, _, _ = http("GET", "/api/set?tracking=1")
check("legacy GET /api/set is gone (no state change by GET)", st == 404, st)

st, _, b = post("/api/config", {"name": "testcam"}, csrf=False)
check("POST without X-CCTV-Request is refused (CSRF)", st == 403, (st, b))
st, _, b = post("/api/config", {"name": "testcam"})
check("POST /api/config name", st == 200 and json.loads(b).get("ok"), b)
check("name persisted to camera.conf", "name=testcam" in read(PERSIST + "/camera.conf"), read(PERSIST + "/camera.conf"))
st, c = jget("/api/config")
check("name visible in config", c and c.get("name") == "testcam", c)
st, _, b = post("/api/config", {"name": "Bad Name!"})
check("invalid name rejected", st == 400, b)

st, _, b = post("/api/config", {"net_mode": "static", "ip": "192.168.1.50", "mask": "255.255.255.0", "gw": "192.168.1.1", "dns": ""})
check("fixed IP accepted", st == 200, b)
check("network reload requested", wait_file("/tmp/net_request", "reload", 4) == "reload", read("/tmp/net_request"))
os.unlink("/tmp/net_request") if os.path.exists("/tmp/net_request") else None
conf = read(PERSIST + "/camera.conf")
check("fixed IP persisted (dns defaults to the router)", "net_mode=static" in conf and "ip=192.168.1.50" in conf and "dns=192.168.1.1" in conf, conf)
for bad in ({"net_mode": "static", "ip": "10.0.0.5", "mask": "255.255.255.0", "gw": "192.168.1.1"},
            {"net_mode": "static", "ip": "192.168.1.50", "mask": "255.0.255.0", "gw": "192.168.1.1"},
            {"net_mode": "static", "ip": "192.168.1.300", "mask": "255.255.255.0", "gw": "192.168.1.1"}):
    st, _, b = post("/api/config", bad)
    check(f"bad fixed IP rejected {bad['ip']}/{bad['mask']}", st == 400, b)
post("/api/config", {"net_mode": "dhcp"})
time.sleep(2)
for f in ("/tmp/net_request",):
    if os.path.exists(f):
        os.unlink(f)

st, _, b = post("/api/config", {"ntp": "pool.ntp.org"})
check("time server name accepted", st == 200 and "ntp=pool.ntp.org" in read(PERSIST + "/camera.conf"), b)
st, _, b = post("/api/config", {"ntp": "bad host!"})
check("invalid time server rejected", st == 400, b)
st, _, b = post("/api/config", {"label": "FRONT DOOR"})
st2, c = jget("/api/config")
check("video label set (vendor Name key in the app config)", st == 200 and c and c.get("label") == "FRONT DOOR"
      and '"Name":"FRONT DOOR"' in read("/mnt/config/swann_config.dat") and "label=FRONT DOOR" in read(PERSIST + "/camera.conf"),
      (b, c and c.get("label"), read("/mnt/config/swann_config.dat")))
for bad in ("Car\"Gate", "A" * 25, "x/y", " leading"):
    st, _, b = post("/api/config", {"label": bad})
    check(f"bad video label rejected ({bad[:10]!r})", st == 400, b)
st, _, b = post("/api/config", {"label": ""})
check("empty label restores the model name", st == 200 and '"Name":"SWIFI SE3KPT"' in read("/mnt/config/swann_config.dat")
      and "label=" not in read(PERSIST + "/camera.conf"), read("/mnt/config/swann_config.dat"))
post("/api/config", {"label": "Car Gate"})
st, _, b = post("/api/config", {"tz": "<+08>-8"})
check("timezone with '+' accepted (no double URL-decoding)", st == 200 and "tz=<+08>-8" in read(PERSIST + "/camera.conf"), b)

# Wi-Fi change -> wpa.conf.try with the PBKDF2 PSK, never the passphrase
st, _, b = post("/api/wifi", {"ssid": "Café Net", "password": "correct horse"})
check("POST /api/wifi", st == 200, b)
w = read(PERSIST + "/wpa.conf.try")
check("wpa.conf.try has the PBKDF2 PSK", ("psk=" + psk("correct horse", "Café Net")) in w, w)
check("wpa.conf.try has the SSID in hex + #ssid line", ("ssid=" + "Café Net".encode().hex()) in w and "#ssid=Caf" in w, w)
check("passphrase not stored anywhere", "correct horse" not in w and "correct horse" not in read(PERSIST + "/camera.conf"), w)
check("network try requested", wait_file("/tmp/net_request", "try", 4) == "try", read("/tmp/net_request"))
os.unlink("/tmp/net_request") if os.path.exists("/tmp/net_request") else None
for bad in ({"ssid": "x", "password": "short"}, {"ssid": "", "password": "longenough1"}, {"ssid": "A" * 33, "password": "longenough1"}):
    st, _, b = post("/api/wifi", bad)
    check(f"bad Wi-Fi input rejected ({len(bad['ssid'])}/{len(bad['password'])})", st == 400, b)

# external sensor events -> ONVIF digital inputs
st, _, b = post("/api/event", {"type": "fall", "state": "1", "hold": "30"})
check("POST /api/event fall=1", st == 200, b)
st, s = jget("/api/status")
check("fall event active in status", s and s["events"].get("fall") is True, s)
st, _, b = soap("<tev:GetEventProperties/>", path="/onvif/events_service")
check("GetEventProperties lists DigitalInput", st == 200 and b"DigitalInput" in b and b"LogicalState" in b, b[:300])
st, _, b = soap('<tev:CreatePullPointSubscription><tev:InitialTerminationTime>PT60S</tev:InitialTerminationTime>'
                '</tev:CreatePullPointSubscription>', path="/onvif/events_service")
m = re.search(rb"events_service/(sub_\d+)", b)
check("CreatePullPointSubscription", st == 200 and m, b[:300])
sub = "/onvif/events_service/" + (m.group(1).decode() if m else "sub_1")
st, _, b = soap("<tev:PullMessages><tev:Timeout>PT1S</tev:Timeout><tev:MessageLimit>20</tev:MessageLimit></tev:PullMessages>", path=sub)
check("PullMessages shows fall input active", st == 200 and b'Name="InputToken" Value="fall"' in b and b'LogicalState" Value="true"' in b, b[:600])
post("/api/event", {"type": "fall", "state": "0"})
st, _, b = soap("<tev:PullMessages><tev:Timeout>PT1S</tev:Timeout><tev:MessageLimit>20</tev:MessageLimit></tev:PullMessages>", path=sub)
check("PullMessages shows fall cleared", st == 200 and b'LogicalState" Value="false"' in b, b[:600])
st, _, b = post("/api/event", {"type": "nonsense", "state": "1"})
check("unknown event type rejected", st == 400, b)

# pan/tilt end-stop calibration (no motor in this namespace: tests/ptz has the fake motor.ko)
st, s = jget("/api/status")
pc = (s or {}).get("ptz_cal", {})
check("status: calibration state (none at start: no /tmp/booted, so the vendor app calibrates)",
      s and s.get("calibrating") is False and s.get("ptz_calibrated") is False and pc.get("state") == "none"
      and pc.get("mode") == "auto" and "/tmp/booted is missing" in pc.get("msg", ""), pc)
st, d = jget("/api/debug")
check("debug: calibration state", d and d.get("ptz_cal", {}).get("state") == "none", d and d.get("ptz_cal"))
st, _, b = post("/api/ptz/calibrate", {}, csrf=False)
check("POST /api/ptz/calibrate without X-CCTV-Request is refused (CSRF)", st == 403, (st, b))
st, _, b = http("GET", "/api/ptz/calibrate")
check("GET /api/ptz/calibrate does not start anything (404)", st == 404, st)
st, _, b = post("/api/ptz/calibrate", {"action": "sideways"})
check("POST /api/ptz/calibrate with a bad action -> 400", st == 400, b)
st, _, b = post("/api/ptz/calibrate", {})
j = json.loads(b) if st == 200 else {}
time.sleep(0.6)
st2, s = jget("/api/status")
pc = (s or {}).get("ptz_cal", {})
check("POST /api/ptz/calibrate without a motor: starts, then fails cleanly with the reason",
      st == 200 and j.get("ok") and pc.get("state") == "failed" and "tilt motor /dev/stepper0 not available" in pc.get("msg", "")
      and s.get("calibrating") is False, (st, j, pc))
check("the state file keeps the result of that requested run (for a respawned onvifd)",
      read("/tmp/cctv_ptz_cal").startswith("failed 0 api "), read("/tmp/cctv_ptz_cal"))
st, _, b = post("/api/ptz/calibrate", {})
m = re.search(rb"try again in (\d+) s", b)
check("a start right after a run -> 429 with the time left (60 s between runs: each grinds the end stops)",
      st == 429 and m and 50 <= int(m.group(1)) <= 60, (st, b))
st, _, b = post("/api/ptz/calibrate", {"action": "abort"})
check("abort with nothing running -> 200", st == 200 and b"No calibration running" in b, b)
st, _, b = post("/api/ptz", {"move": "left"})
check("PTZ moves are not refused once no calibration runs", st == 200, b)
post("/api/ptz", {"move": "stop"})
st, _, b = post("/api/config", {"ptz_calibrate": "vendor"})
check("ptz_calibrate: unknown value rejected", st == 400 and b"auto, app or off" in b, b)
st, _, b = post("/api/config", {"ptz_calibrate": "app"})
st2, c = jget("/api/config")
check("ptz_calibrate=app saved and shown", st == 200 and "ptz_calibrate=app" in read(PERSIST + "/camera.conf")
      and c and c.get("ptz_calibrate") == "app", (b, c and c.get("ptz_calibrate")))

st, h, b = http("GET", "/api/export")
check("GET /api/export is an attachment with both sections", st == 200 and b"[camera.conf]" in b and b"[wpa.conf]" in b
      and "attachment" in h.get("content-disposition", ""), (st, h))
check("backup holds ptz_calibrate", b"ptz_calibrate=app" in b, b[:400])
# restore without the SSH keys section (a restore then keeps the keys: none, no authorized_keys file)
st, _, _ = post("/api/import", {"data": b.decode().split("[ssh/authorized_keys]")[0]})
time.sleep(0.5)
check("restore keeps ptz_calibrate", st == 200 and "ptz_calibrate=app" in read(PERSIST + "/camera.conf"), read(PERSIST + "/camera.conf"))
time.sleep(2.5)                                         # import schedules a (fake) reboot
post("/api/config", {"ptz_calibrate": "auto"})
check("ptz_calibrate=auto (the default) leaves no line", "ptz_calibrate" not in read(PERSIST + "/camera.conf"), read(PERSIST + "/camera.conf"))

# import must only take known keys and must regenerate wpa.conf (no injected options)
evil = ("[camera.conf]\nname=restored\nevil_key=1\ntz=UTC0\n[wpa.conf]\n#ssid=Home\nnetwork={\n\tssid=486f6d65\n"
        "\tpsk=" + "ab" * 32 + "\n\tpkcs11_module_path=/tmp/evil.so\n}\nopensc_engine_path=/tmp/x.so\n")
st, _, b = post("/api/import", {"data": evil})
check("POST /api/import", st == 200, b)
time.sleep(0.5)
conf, w = read(PERSIST + "/camera.conf"), read(PERSIST + "/wpa.conf")
check("import kept known keys only", "name=restored" in conf and "evil_key" not in conf, conf)
check("import regenerated wpa.conf without injected options", "psk=" + "ab" * 32 in w and "pkcs11" not in w and "opensc" not in w, w)
time.sleep(2.5)                                         # import schedules a (fake) reboot
post("/api/config", {"name": "testcam"})

# ======================================================================== authentication
st, _, b = post("/api/config", {"admin_pass": "short"})
check("short password rejected", st == 400, b)
st, _, b = post("/api/config", {"admin_user": "admin", "admin_pass": "s3cret-pass"})
check("set password", st == 200, b)
st, h, b = http("GET", "/favicon.ico")
check("with a camera password: GET /favicon.ico still 204 without a login (it is empty; browsers ask without one)",
      st == 204 and b == b"" and "www-authenticate" not in h, (st, h))
st, h, _ = http("GET", "/")
chal = h.get("www-authenticate", "")
check("page now needs login (401 + Digest challenge)", st == 401 and chal.startswith("Digest ") and 'qop="auth"' in chal, (st, h))
st, _, b = http("GET", "/", headers={"Authorization": digest("GET", "/", "admin", "s3cret-pass", chal)})
check("Digest login works", st == 200 and b"cctv-sd camera" in b, st)
st, _, _ = http("GET", "/", headers={"Authorization": digest("GET", "/", "admin", "wrong-pass", chal)})
check("Digest with wrong password refused", st == 401, st)
forged = "%08x" % 1 + "0" * 32
st, _, _ = http("GET", "/", headers={"Authorization": digest("GET", "/", "admin", "s3cret-pass", chal, nonce_override=forged)})
check("Digest with a forged nonce refused", st == 401, st)
_, h, _ = http("GET", "/api/status")
good = digest("GET", "/api/status", "admin", "s3cret-pass", h.get("www-authenticate", ""))
st, _, _ = http("GET", "/api/status", headers={"Authorization": good})
check("Digest login for /api/status", st == 200, st)
st, _, _ = http("GET", "/api/status", headers={"Authorization": good})
check("the same Digest header replayed is refused", st == 401, st)
_, h, _ = http("GET", "/api/status")
other = digest("GET", "/api/status", "admin", "s3cret-pass", h.get("www-authenticate", ""), nc="00000002")
st, _, _ = http("GET", "/api/export", headers={"Authorization": other})
check("a valid Digest header for /api/status cannot fetch /api/export (uri check)", st == 401, st)
st, _, _ = http("GET", "/api/status", headers={"Authorization": other})
check("...while the same header works for its own uri", st == 200, st)
st, _, _ = http("GET", "/api/status", headers={"Authorization": basic("admin", "s3cret-pass")})
check("Basic login works (scripts)", st == 200, st)
st, _, _ = http("GET", "/api/status", headers={"Authorization": basic("admin", "nope")})
check("Basic with wrong password refused", st == 401, st)
st, d = jget("/api/debug", auth=basic("admin", "s3cret-pass"))
check("debug never shows the password", d and "admin_pass=(set)" in d.get("settings", "") and "s3cret-pass" not in json.dumps(d), d and d.get("settings"))
st, _, b = post("/api/config", {"name": "x"}, auth=None)
check("POST without login refused", st == 401, st)
st, _, b = post("/api/ptz/calibrate", {}, auth=None)
check("POST /api/ptz/calibrate without login refused", st == 401, st)
st, _, b = post("/api/ptz/calibrate", {}, auth=basic("admin", "s3cret-pass"), csrf=False)
check("POST /api/ptz/calibrate with login but no X-CCTV-Request refused (CSRF)", st == 403, st)
st, _, b = post("/api/ptz/calibrate", {"action": "abort"}, auth=basic("admin", "s3cret-pass"))
check("POST /api/ptz/calibrate with login + header accepted", st == 200 and b"No calibration running" in b, (st, b))

st, _, b = soap("<tds:GetSystemDateAndTime/>")
check("ONVIF GetSystemDateAndTime needs no login (PRE_AUTH)", st == 200 and b"UTCDateTime" in b, st)
st, h, b = soap("<tds:GetDeviceInformation/>")
check("ONVIF GetDeviceInformation without login -> 401 NotAuthorized", st == 401 and b"NotAuthorized" in b, (st, b[:200]))
tok = wsse("admin", "s3cret-pass")
st, _, b = soap("<tds:GetDeviceInformation/>", header=tok)
check("ONVIF WS-UsernameToken digest accepted", st == 200 and b"cctv-sd v0.8" in b, (st, b[:300]))
st, _, b = soap("<tds:SystemReboot/>", header=tok)
check("ONVIF WS-UsernameToken replayed onto another call is refused", st == 401, (st, b[:200]))
st, _, b = soap("<tds:GetDeviceInformation/>", header=wsse("admin", "wrong"))
check("ONVIF wrong WS-UsernameToken refused", st == 401, st)
_, h, _ = soap("<tds:GetDeviceInformation/>")
st, _, b = soap("<tds:GetDeviceInformation/>", auth=digest("POST", "/onvif/device_service", "admin", "s3cret-pass", h.get("www-authenticate", "")))
check("ONVIF HTTP Digest accepted", st == 200, st)
st, _, b = soap("<tds:GetServiceCapabilities/>")
check("ONVIF advertises UsernameToken + HttpDigest", st == 200 and b'UsernameToken="true"' in b and b'HttpDigest="true"' in b, b[:300])

# ======================================================================== SSH keys + switch (/api/ssh)
import subprocess
A = basic("admin", "s3cret-pass")
SSH = PERSIST + "/ssh"
KD = "/tmp/sshkeys"
os.makedirs(KD, exist_ok=True)


def keygen(name, typ, bits=None, comment=None):
    a = ["ssh-keygen", "-q", "-t", typ, "-N", "", "-C", comment or f"{name}@test", "-f", f"{KD}/{name}"]
    if bits:
        a[4:4] = ["-b", str(bits)]
    subprocess.run(a, check=True)
    return read(f"{KD}/{name}.pub").strip()


def keygen_l(line):
    """bits + fingerprint exactly as ssh-keygen -lf prints them"""
    p = f"{KD}/l.pub"
    open(p, "w").write(line + "\n")
    out = subprocess.run(["ssh-keygen", "-lf", p], capture_output=True, text=True).stdout.split()
    return (int(out[0]), out[1]) if len(out) > 1 else (None, None)


def sshstr(b):
    return struct.pack(">I", len(b)) + b


def blob_fields(line):
    raw, f = base64.b64decode(line.split()[1]), []
    while raw:
        n = struct.unpack(">I", raw[:4])[0]
        f.append(raw[4:4 + n])
        raw = raw[4 + n:]
    return f


def mk(typ, fields, comment="made@test"):
    return typ + " " + base64.b64encode(b"".join(sshstr(x) for x in [typ.encode()] + fields)).decode() + (" " + comment if comment else "")


def sshpost(data, auth=A, csrf=True):
    st, _, b = post("/api/ssh", data, auth=auth, csrf=csrf)
    try:
        return st, json.loads(b)
    except Exception:
        return st, {"raw": b[:300]}


def sshget(auth=A):
    st, j = jget("/api/ssh", auth=auth)
    return st, j or {}


# Turning SSH on needs someone at the camera: enabled=1 opens a 2-minute window that a short button
# press (tests/gpio_min) or the console flag confirms. This namespace's /tmp is onvifd's /tmp, so the
# flag cctv-ssh-confirm creates is made here directly. onvifd's stderr: onvifd.log next to this file.
FLAG = "/tmp/cctv-ssh-confirm"
HERE = os.path.dirname(os.path.abspath(__file__))
OLOG = os.path.join(HERE, "onvifd.log")
PRESS = "Press the camera's button once within 2 minutes to turn SSH on"
RESTORED_OFF = "Restored - restarting. SSH stays off until it is turned on again (button press)"


def olog():
    return read(OLOG)


def console_confirm(secs=3.0):
    """create the flag like cctv-ssh-confirm; True if onvifd took it (removed it) within secs"""
    open(FLAG, "w").close()
    end = time.time() + secs
    while time.time() < end and os.path.lexists(FLAG):
        time.sleep(0.05)
    return not os.path.lexists(FLAG)


def flag_clear():
    if os.path.isdir(FLAG) and not os.path.islink(FLAG):
        os.rmdir(FLAG)
    elif os.path.lexists(FLAG):
        os.unlink(FLAG)


st, _, _ = http("GET", "/api/ssh")
check("ssh: GET /api/ssh needs the login", st == 401, st)
st, j = sshget()
check("ssh: GET /api/ssh shape (off, no keys, no host key yet)", st == 200 and j.get("enabled") is False and j.get("running") is False
      and j.get("port") == 22 and j.get("host_fingerprint") is None and j.get("keys") == [] and j.get("max_keys") == 8
      and j.get("password_set") is True, j)
ed = keygen("ed", "ed25519", comment="mark@laptop")
st, j = sshpost({"add_key": ed}, csrf=False)
check("ssh: POST without X-CCTV-Request refused (CSRF)", st == 403, j)
st, j = sshpost({"add_key": ed}, auth=None)
check("ssh: POST without login refused", st == 401, j)
st, j = sshpost({"add_key": ed}, auth=basic("admin", "wrong-pass"))
check("ssh: POST with a wrong password refused", st == 401, j)
check("ssh: refused POSTs changed nothing", not os.path.exists(SSH + "/authorized_keys"))

# valid keys of every allowed type; fingerprints + bits exactly like ssh-keygen -lf
ec = {n: keygen(f"ec{n}", "ecdsa", n) for n in (256, 384, 521)}
rsa = keygen("rsa", "rsa", 2048)
sk_src, skec_src = keygen("sksrc", "ed25519"), keygen("skecsrc", "ecdsa", 256)
sk_ed = mk("sk-ssh-ed25519@openssh.com", [blob_fields(sk_src)[1], b"ssh:"], "yubikey")
sk_ec = mk("sk-ecdsa-sha2-nistp256@openssh.com", [b"nistp256", blob_fields(skec_src)[2], b"ssh:"], "")
valid = [("ssh-ed25519", ed), ("ecdsa-sha2-nistp256", ec[256]), ("ecdsa-sha2-nistp384", ec[384]),
         ("ecdsa-sha2-nistp521", ec[521]), ("ssh-rsa", rsa), ("sk-ssh-ed25519@openssh.com", sk_ed),
         ("sk-ecdsa-sha2-nistp256@openssh.com", sk_ec)]
for typ, line in valid:
    bits, fp = keygen_l(line)
    st, j = sshpost({"add_key": line + ("\r\n" if typ == "ssh-rsa" else "")})   # a pasted line break is trimmed
    k = [x for x in j.get("keys", []) if x.get("fingerprint") == fp]
    check(f"ssh: {typ} key accepted, fingerprint + bits = ssh-keygen -lf ({fp})", st == 200 and j.get("ok") and fp and len(k) == 1
          and k[0]["type"] == typ and k[0]["bits"] == bits and k[0]["comment"] == " ".join(line.split()[2:])
          and k[0]["options"] is False, (st, j, bits, fp))
ak = read(SSH + "/authorized_keys")
check("ssh: authorized_keys = the 7 lines, normalized (single spaces, no CR)", ak.splitlines() == [l for _, l in valid]
      and "\r" not in ak, ak[:400])
check("ssh: key folder 0700, authorized_keys 0600", oct(os.stat(SSH).st_mode & 0o777) == "0o700"
      and oct(os.stat(SSH + "/authorized_keys").st_mode & 0o777) == "0o600",
      (oct(os.stat(SSH).st_mode), oct(os.stat(SSH + "/authorized_keys").st_mode)))

# refused lines (and nothing written for any of them)
edb = ed.split()[1]
short = keygen("short", "rsa", 1024)
bad = [
    ("options prefix (command=)", 'command="/bin/sh -c id" ' + ed, "options"),
    ("options prefix (from=)", 'from="10.0.0.1",no-pty ' + ed, "options"),
    ("options prefix (restrict)", "restrict " + ed, "options"),
    ("bad base64", "ssh-ed25519 AAAA!!!!" + edb[8:], "base64"),
    ("truncated base64", "ssh-ed25519 " + edb[:-3], "base64"),
    ("type mismatch (ed25519 data as ssh-rsa)", "ssh-rsa " + edb + " x", "not ssh-rsa"),
    ("type mismatch (nistp256 data as nistp384)", "ecdsa-sha2-nistp384 " + ec[256].split()[1], "not ecdsa-sha2-nistp384"),
    ("short RSA (1024 bits)", short, "too short"),
    ("unsupported type (ssh-dss)", "ssh-dss " + edb, "unsupported"),
    ("certificate type", "ssh-ed25519-cert-v01@openssh.com " + edb, "unsupported"),
    ("damaged blob (31-byte ed25519)", mk("ssh-ed25519", [os.urandom(31)]), "damaged"),
    ("extra bytes after the key", mk("ssh-ed25519", [os.urandom(32), b"x"]), "damaged"),
    ("control character in the comment", ed + "\x01", "control"),
    ("escape sequence in the comment", ed + "\x1b[2J", "control"),
    ("second line injected", ed + "\n" + 'command="id" ' + rsa, "control"),
    ("non-ASCII comment", ed + " café", "control"),
    ("comment of 65 characters", ed.split()[0] + " " + edb + " " + "c" * 65, "comment"),
    ("tab inside the comment", ed + "\tx", "comment"),
    ("line over 2048 characters", ed.split()[0] + " " + edb + " " + "x" * 2100, "too long"),
    ("line over the form limit", "ssh-ed25519 " + "A" * 5000, "too long"),
    ("NUL byte", ed + "\x00", "NUL"),
    ("empty", "   ", "paste one"),
    ("duplicate (same key, other comment)", ed.split()[0] + " " + edb + " other-comment", "already installed"),
]
before = read(SSH + "/authorized_keys")
for name, line, why in bad:
    st, j = sshpost({"add_key": line})
    check(f"ssh: refused - {name}", st == 400 and why.lower() in j.get("error", "").lower(), (st, j))
check("ssh: refused keys changed nothing", read(SSH + "/authorized_keys") == before)

# the 8th key fits, a 9th does not
eighth = keygen("eighth", "ed25519")
st, j = sshpost({"add_key": eighth})
check("ssh: 8th key accepted", st == 200 and len(j.get("keys", [])) == 8, (st, j))
st, j = sshpost({"add_key": keygen("ninth", "ed25519")})
check("ssh: 9th key refused (at most 8)", st == 400 and "at most 8" in j.get("error", ""), (st, j))

# remove by fingerprint (also without the SHA256: prefix, and with an unencoded '+')
_, fp8 = keygen_l(eighth)
st, j = sshpost({"remove_key": fp8})
check("ssh: remove_key by fingerprint", st == 200 and fp8 not in json.dumps(j) and len(j["keys"]) == 7
      and eighth.split()[1] not in read(SSH + "/authorized_keys"), (st, j))
st, j = sshpost({"remove_key": fp8})
check("ssh: removing it again -> 404", st == 404, (st, j))
for i in range(40):
    plus = keygen(f"plus{i}", "ed25519")
    _, fpp = keygen_l(plus)
    if "+" in fpp:
        break
sshpost({"add_key": plus})
st, _, b = http("POST", "/api/ssh", "remove_key=" + fpp[7:], {"X-CCTV-Request": "1", "Authorization": A})
check(f"ssh: remove_key with an unencoded '+' and no SHA256: prefix ({fpp})", st == 200 and fpp not in b.decode()
      and plus.split()[1] not in read(SSH + "/authorized_keys"), (st, b[:200]))

# a hand-edited line with options is listed (options: true) and removable
hand = keygen("hand", "ed25519", comment="hand-edited")
_, fph = keygen_l(hand)
open(SSH + "/authorized_keys", "a").write('no-pty,command="uptime" ' + hand + "\n# a comment line\n")
st, j = sshget()
k = [x for x in j.get("keys", []) if x["fingerprint"] == fph]
check("ssh: hand-edited key with options listed (options: true)", st == 200 and len(k) == 1 and k[0]["options"] is True, j)
st, j = sshpost({"remove_key": fph})
check("ssh: ...and removable; other lines kept", st == 200 and "uptime" not in read(SSH + "/authorized_keys")
      and "# a comment line" in read(SSH + "/authorized_keys") and len(j["keys"]) == 7, (st, j))
hid = keygen("hidden", "ed25519", comment="x")
_, fphid = keygen_l(hid)
with open(SSH + "/authorized_keys", "ab") as f:       # dropbear would still accept this key
    f.write(b"junk\x00line\n" + (hid + "\x07bell").encode() + b"\n")
st, j = sshget()
k = [x for x in j.get("keys", []) if x["fingerprint"] == fphid]
check("ssh: a key after a NUL line, with a control character in its comment, is still listed", st == 200
      and len(k) == 1 and k[0]["comment"] == "x?bell", j)
st, j = sshpost({"remove_key": fphid})
check("ssh: ...and removable", st == 200 and fphid not in json.dumps(j) and len(j["keys"]) == 7, (st, j))
kept = "".join(l + "\n" for l in read(SSH + "/authorized_keys").splitlines() if not l.startswith("junk"))
open(SSH + "/authorized_keys", "w").write(kept)        # (read first: "w" truncates)

# --- more add_key rules: a CR is a line break for dropbear, blob details, boundaries
B64 = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/"


def rsa_mk(bits, e=65537):
    def mp(v):
        b = v.to_bytes((v.bit_length() + 7) // 8, "big")
        return b"\0" + b if b[0] & 0x80 else b
    return mk("ssh-rsa", [mp(e), mp(random.getrandbits(bits) | (1 << (bits - 1)) | 1)], "made")


def noncanon(line):
    """the same key with the unused low bits of its last base64 character set (needs a '=')"""
    t, b = line.split()[:2]
    s = b.rstrip("=")
    keep = 0x3C if len(b) - len(s) == 1 else 0x30
    return t + " " + s[:-1] + B64[(B64.index(s[-1]) & keep) | 1] + "=" * (len(b) - len(s))


more_bad = [
    ("CR inside the line (dropbear reads a CR as a line break)", ed + "\r" + 'command="id" ' + rsa, "control"),
    ("CR between two key lines", ed + "\r" + rsa, "control"),
    ("vertical tab", ed + "\x0b", "control"),
    ("DEL character", ed + "\x7f", "control"),
    ("RSA modulus over 8192 bits", rsa_mk(8200), "too large"),
    ("RSA with an even exponent", rsa_mk(2048, 65536), "damaged"),
    ("RSA exponent 1", rsa_mk(2048, 1), "damaged"),
    ("ECDSA blob naming another curve", mk("ecdsa-sha2-nistp256", [b"nistp384", blob_fields(ec[256])[2]]), "damaged"),
    ("ECDSA point not in uncompressed form", mk("ecdsa-sha2-nistp256", [b"nistp256", b"\x02" + blob_fields(ec[256])[2][1:]]), "damaged"),
    ("FIDO key with a control character in its application", mk("sk-ssh-ed25519@openssh.com",
                                                                 [blob_fields(sk_src)[1], b"ssh:\x01"]), "damaged"),
    ("non-canonical base64 of an installed key (= the same key)", noncanon(ec[256]) + " other", "already installed"),
]
before = read(SSH + "/authorized_keys")
for name, line, why in more_bad:
    st, j = sshpost({"add_key": line})
    check(f"ssh: refused - {name}", st == 400 and why.lower() in j.get("error", "").lower(), (st, j))
check("ssh: ...and nothing changed", read(SSH + "/authorized_keys") == before)
for name, line, bits in (("RSA-4096", keygen("r4096", "rsa", 4096), 4096),
                         ("a comment of exactly 64 characters", ed.split()[0] + " " + keygen("c64", "ed25519").split()[1]
                          + " " + "c" * 64, 256),
                         ("RSA-8192", rsa_mk(8192), 8192)):
    st, j = sshpost({"add_key": line})
    _, fpx = keygen_l(line)
    k = [x for x in j.get("keys", []) if x.get("fingerprint") == fpx]
    st2, j2 = sshpost({"remove_key": fpx})
    check(f"ssh: {name} accepted (bits {bits}) and removable", st == 200 and len(k) == 1 and k[0]["bits"] == bits
          and st2 == 200 and read(SSH + "/authorized_keys") == before, (st, j.get("error"), k, st2))
nck = keygen("nc", "ecdsa", 256)
st, j = sshpost({"add_key": noncanon(nck) + " nc@test"})
check("ssh: non-canonical base64 accepted as the same key and stored canonically (ssh-keygen's encoding)",
      st == 200 and read(SSH + "/authorized_keys").splitlines()[-1] == nck.split()[0] + " " + nck.split()[1] + " nc@test",
      (st, j.get("error"), read(SSH + "/authorized_keys").splitlines()[-1:]))
sshpost({"remove_key": keygen_l(nck)[1]})

# remove_key + add_key in one request: the removal comes first (a swap at the 8-key limit works too)
sw = keygen("swap", "ed25519")
_, fpsw = keygen_l(sw)
_, fp384 = keygen_l(ec[384])
st, j = sshpost({"remove_key": fp384, "add_key": sw})
fps_now = [x["fingerprint"] for x in j.get("keys", [])]
check("ssh: remove_key + add_key in one POST", st == 200 and fp384 not in fps_now and fpsw in fps_now and len(fps_now) == 7, (st, j))
st, j = sshpost({"remove_key": fpsw, "add_key": ec[384]})
check("ssh: ...and back", st == 200 and len(j.get("keys", [])) == 7 and fpsw not in json.dumps(j), (st, j))

# CSRF + login for the other fields too; HTTP Digest works for POST /api/ssh
for data in ({"enabled": "1"}, {"remove_key": fp384}):
    st, j = sshpost(data, csrf=False)
    st2, j2 = sshpost(data, auth=None)
    check(f"ssh: {list(data)[0]} needs X-CCTV-Request (403) and the login (401)", st == 403 and st2 == 401, (st, st2))
check("ssh: ...nothing changed", "ssh=1" not in read(PERSIST + "/camera.conf") and len(sshget()[1].get("keys", [])) == 7)
_, h, _ = http("POST", "/api/ssh", "", {"X-CCTV-Request": "1"})
dg = digest("POST", "/api/ssh", "admin", "s3cret-pass", h.get("www-authenticate", ""))
st, _, b = http("POST", "/api/ssh", "enabled=0", {"X-CCTV-Request": "1", "Authorization": dg})
check("ssh: POST /api/ssh with HTTP Digest", st == 200 and b'"enabled":false' in b, (st, b[:200]))

# the listing reads authorized_keys like dropbear: CR ends a line too; NUL lines are skipped (and
# an edit keeps them byte for byte); a file too large to edit is reported, never half-read
cr1, cr2 = keygen("cr1", "ed25519"), keygen("cr2", "ed25519")
_, fpc1 = keygen_l(cr1)
_, fpc2 = keygen_l(cr2)
open(SSH + "/authorized_keys", "ab").write((cr1 + "\r" + cr2 + "\r").encode())
st, j = sshget()
check("ssh: keys separated by a CR only (old-Mac line ends) are both listed",
      [x["fingerprint"] for x in j.get("keys", [])][-2:] == [fpc1, fpc2] and j.get("keys_error") is None, j.get("keys"))
st, j = sshpost({"remove_key": fpc1})
ak = read(SSH + "/authorized_keys")
check("ssh: ...one of them removed, the other one kept", st == 200 and cr1.split()[1] not in ak and cr2 in ak.splitlines(), ak[-300:])
nul = b"ssh-ed25519 " + keygen("nul", "ed25519").split()[1].encode() + b" n\x00ul\n"
open(SSH + "/authorized_keys", "ab").write(nul)
n_before = len(sshget()[1].get("keys", []))
st, j = sshpost({"remove_key": fpc2})
raw = open(SSH + "/authorized_keys", "rb").read()
check("ssh: a line with a NUL byte is not listed (dropbear skips it) and an edit keeps it byte for byte",
      st == 200 and n_before == 8 and nul in raw and len(j.get("keys", [])) == 7, (n_before, st, raw[-120:]))
open(SSH + "/authorized_keys", "wb").write(raw.replace(nul, b""))
big = read(SSH + "/authorized_keys")
open(SSH + "/authorized_keys", "a").write(("# padding " + "p" * 90 + "\n") * 330)
st, j = sshget()
st2, j2 = sshpost({"remove_key": fp384})
st3, _, exb = http("GET", "/api/export", headers={"Authorization": A})
check("ssh: authorized_keys of 32 KiB or more: keys_error set, edits refused (500), backup leaves the section out",
      st == 200 and j.get("keys") == [] and "32 KiB" in (j.get("keys_error") or "") and st2 == 500
      and b"[ssh/authorized_keys]" not in exb and b"SSH keys not included" in exb, (j.get("keys_error"), st2, exb[-200:]))
open(SSH + "/authorized_keys", "w").write(big)
check("ssh: back to the 7 keys", len(sshget()[1].get("keys", [])) == 7 and sshget()[1].get("keys_error") is None)

# enable / disable round trip, running = something listens on :22
st, j = sshpost({"enabled": "2"})
check("ssh: enabled=2 refused", st == 400, (st, j))
st, j = sshpost({})
check("ssh: empty POST refused", st == 400, (st, j))
off = len(olog())
st, j = sshpost({"enabled": "1"})
check("ssh: enabled=1 only opens the turn-on window: enabled stays false, confirm_s 1..120, the press message",
      st == 200 and j.get("ok") is True and j.get("enabled") is False and 1 <= (j.get("confirm_s") or 0) <= 120
      and j.get("msg") == PRESS and "ssh=1" not in read(PERSIST + "/camera.conf"), (st, j))
st, _, raw = http("GET", "/api/ssh", headers={"Authorization": A})
j = json.loads(raw) if st == 200 else {}
check("ssh: GET /api/ssh while waiting: confirm_s 1..120, placed right after running", st == 200
      and j.get("enabled") is False and 1 <= (j.get("confirm_s") or 0) <= 120
      and re.search(rb'"running":(true|false),"confirm_s":\d+,"port":22,', raw), raw[:160])
st, d = jget("/api/debug", auth=A)
m = re.fullmatch(r"off, waiting for a button press to turn on \((\d+) s left\)", (d or {}).get("ssh", ""))
check("ssh: /api/debug 'off, waiting for a button press to turn on (N s left)'", m and 1 <= int(m.group(1)) <= 120,
      d and d.get("ssh"))
time.sleep(1.0)
check("ssh: ...nothing turns it on by itself", sshget()[1].get("enabled") is False and "ssh=1" not in read(PERSIST + "/camera.conf"))
ok = console_confirm()
st, j = sshget()
check("ssh: the console flag confirms: ssh=1, enabled true, window closed (confirm_s 0), flag removed",
      ok and j.get("enabled") is True and j.get("confirm_s") == 0 and "ssh=1" in read(PERSIST + "/camera.conf"), (ok, j))
check("ssh: ...logged 'SSH turned on: confirmed from the serial console (requested N s ago)'",
      re.search(r"SSH turned on: confirmed from the serial console \(requested \d+ s ago\)", olog()[off:]), olog()[off:][-400:])
st, d = jget("/api/debug", auth=A)
check("ssh: /api/debug says enabled but not running (no dropbear here)", d and d.get("ssh") == "enabled, 7 keys, not running (starting)"
      and "ssh_log" in d, d and d.get("ssh"))
conf_on = read(PERSIST + "/camera.conf")
st, j = sshpost({"enabled": "1"})
check("ssh: enabled=1 while on: 'SSH is already on', no window, camera.conf unchanged", st == 200 and j.get("ok")
      and j.get("enabled") is True and j.get("confirm_s") == 0 and j.get("msg") == "SSH is already on"
      and read(PERSIST + "/camera.conf") == conf_on, (st, j))
lsock = socket.socket()
lsock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
lsock.bind(("0.0.0.0", 22))
lsock.listen(1)
st, j = sshget()
check("ssh: running = a listener on :22", j.get("running") is True and j.get("enabled") is True, j)
st, d = jget("/api/debug", auth=A)
check("ssh: /api/debug 'running on :22, 7 keys'", d and d.get("ssh") == "running on :22, 7 keys", d and d.get("ssh"))
open(SSH + "/hostkey_ed25519", "w").write("PRIVATE-HOST-KEY-MARKER\n")
hostpub = keygen("host", "ed25519").split()
open(SSH + "/hostkey_ed25519.pub", "w").write(hostpub[0] + " " + hostpub[1] + "\n")
_, hfp = keygen_l(hostpub[0] + " " + hostpub[1])
st, j = sshget()
check("ssh: host_fingerprint + host_key from hostkey_ed25519.pub (= ssh-keygen -lf)", j.get("host_fingerprint") == hfp
      and j.get("host_key") == hostpub[0] + " " + hostpub[1], (j.get("host_fingerprint"), hfp))
st, j = sshpost({"enabled": "0"})
check("ssh: enabled=0 (no window open: the usual message)", st == 200 and j.get("enabled") is False
      and "ssh=0" in read(PERSIST + "/camera.conf") and j.get("msg") == "SSH is off - open sessions are closed within a few seconds"
      and j.get("confirm_s") == 0, (st, j))
st, d = jget("/api/debug", auth=A)
check("ssh: /api/debug while dropbear is still stopping", d and d.get("ssh") == "running on :22, 7 keys (turned off: stopping)", d and d.get("ssh"))
lsock.close()
st, d = jget("/api/debug", auth=A)
check("ssh: /api/debug 'off'", d and d.get("ssh") == "off", d and d.get("ssh"))

# the console flag: outside a window it does nothing; one made before the request never confirms
open(FLAG, "w").close()
time.sleep(0.8)
check("ssh: a flag file outside a window does nothing (left alone, SSH stays off)", os.path.exists(FLAG)
      and sshget()[1].get("enabled") is False and "ssh=1" not in read(PERSIST + "/camera.conf"))
st, j = sshpost({"enabled": "1"})
time.sleep(0.8)
st2, j2 = sshget()
check("ssh: ...it is removed when a window opens: no confirmation", st == 200 and not os.path.lexists(FLAG)
      and j2.get("enabled") is False and (j2.get("confirm_s") or 0) > 0 and "ssh=1" not in read(PERSIST + "/camera.conf"), (j, j2))
# only a regular file confirms: a symlink there is never followed (nor its target touched), a directory is ignored
victim = KD + "/victim"
open(victim, "w").write("keep me\n")
os.symlink(victim, FLAG)
time.sleep(0.8)
check("ssh: a symlink at the flag path does not confirm, its target untouched", sshget()[1].get("enabled") is False
      and read(victim) == "keep me\n" and os.path.islink(FLAG))
st, j = sshpost({"enabled": "0"})
check("ssh: enabled=0 while waiting cancels: 'SSH stays off - the turn-on request was cancelled', confirm_s 0, ssh=0",
      st == 200 and j.get("ok") and j.get("msg") == "SSH stays off - the turn-on request was cancelled" and j.get("confirm_s") == 0
      and j.get("enabled") is False and "ssh=0" in read(PERSIST + "/camera.conf"), (st, j))
check("ssh: ...the window end removed the symlink only (target untouched)", not os.path.lexists(FLAG) and read(victim) == "keep me\n")
ok = console_confirm(1.0)
check("ssh: ...a flag after the cancel does nothing", not ok and sshget()[1].get("enabled") is False
      and "ssh=1" not in read(PERSIST + "/camera.conf"))
flag_clear()
os.mkdir(FLAG)                                          # unlink() cannot remove it when the window opens
st, j = sshpost({"enabled": "1"})
time.sleep(0.8)
check("ssh: a directory at the flag path does not confirm", st == 200 and sshget()[1].get("enabled") is False
      and os.path.isdir(FLAG) and "ssh=1" not in read(PERSIST + "/camera.conf"), (st, j))
flag_clear()

# a repeated enabled=1 starts the 2 minutes again
st, j1 = sshpost({"enabled": "1"})
time.sleep(2.2)
c2 = sshget()[1].get("confirm_s") or 0
off = len(olog())
st, j3 = sshpost({"enabled": "1"})
check("ssh: a repeated enabled=1 restarts the window", (j1.get("confirm_s") or 0) >= 119 and 0 < c2 <= j1["confirm_s"] - 2
      and (j3.get("confirm_s") or 0) >= 119 and j3.get("msg") == PRESS and "SSH turn-on requested again" in olog()[off:],
      (j1.get("confirm_s"), c2, j3.get("confirm_s"), olog()[off:][-200:]))
sshpost({"enabled": "0"})

# add_key + enabled=1 in one POST: the key is added first, then the window opens
x = keygen("x", "ed25519")
_, fpx = keygen_l(x)
st, j = sshpost({"add_key": x, "enabled": "1"})
check("ssh: add_key + enabled=1 in one POST: key added (8 keys), window open, enabled false, the press message",
      st == 200 and len(j.get("keys", [])) == 8 and fpx in json.dumps(j) and j.get("enabled") is False
      and (j.get("confirm_s") or 0) > 0 and j.get("msg") == PRESS, (st, j))
ok = console_confirm()
st, j = sshpost({"remove_key": fpx})
check("ssh: ...confirmed at the console, then that key removed again: on, with the 7 keys", ok and st == 200
      and j.get("enabled") is True and len(j.get("keys", [])) == 7 and "ssh=1" in read(PERSIST + "/camera.conf"), (ok, st, j))

# backup: ssh=1 + the keys, never the host's private key; restore checks every key like add_key
st, _, exp = http("GET", "/api/export", headers={"Authorization": A})
exp = exp.decode()
sec = exp.split("[ssh/authorized_keys]\n")[1] if "[ssh/authorized_keys]\n" in exp else ""
check("ssh: export has ssh=1 and the 7 keys (normalized), not the host key", st == 200 and "\nssh=1\n" in exp
      and [l for l in sec.splitlines() if l] == [l for l in read(SSH + "/authorized_keys").splitlines() if l and not l.startswith("#")]
      and "PRIVATE-HOST-KEY-MARKER" not in exp, exp[-600:])
conf_before, keys_before = read(PERSIST + "/camera.conf"), read(SSH + "/authorized_keys")
for name, extra in (("an options line", 'command="id" ' + ed), ("a short RSA key", short), ("a duplicate", ed),
                    ("a control character", ed + "\x07")):
    st, _, b = post("/api/import", {"data": exp + extra + "\n"}, auth=A)
    check(f"ssh: restore refused with {name} in the key section, nothing changed", st == 400 and b"SSH key line" in b
          and read(PERSIST + "/camera.conf") == conf_before and read(SSH + "/authorized_keys") == keys_before, (st, b[:200]))
two = "[ssh/authorized_keys]\n" + ec[384] + "\n" + sk_ed + "\n"
st, _, b = post("/api/import", {"data": exp.split("[ssh/authorized_keys]")[0] + two}, auth=A)
time.sleep(0.5)
check("ssh: restore replaces the keys and keeps ssh=1: SSH is on now, the backup has a password (reply unchanged)", st == 200
      and read(SSH + "/authorized_keys").splitlines() == [ec[384], sk_ed] and "ssh=1" in read(PERSIST + "/camera.conf")
      and json.loads(b).get("msg") == "Restored - restarting", (st, b[:200]))
nopass = re.sub(r"\nadmin_pass=[^\n]*", "", exp.split("[ssh/authorized_keys]")[0]) + two
st, _, b = post("/api/import", {"data": nopass}, auth=A)
time.sleep(0.5)
check("ssh: restore of ssh=1 without a password keeps SSH off (ssh=0, 'SSH stays off' reply)", st == 200
      and "ssh=0" in read(PERSIST + "/camera.conf") and "ssh=1" not in read(PERSIST + "/camera.conf")
      and json.loads(b).get("msg") == RESTORED_OFF, (read(PERSIST + "/camera.conf"), b[:200]))
# until the reboot (2 s after a restore) the old login still works: a turn-on confirmed then must not
# put ssh=1 into restored settings without a password (after the reboot: SSH on, login off)
st, j = sshpost({"enabled": "1"})
off = len(olog())
ok = console_confirm()
lg = olog()[off:]
check("ssh: right after a restore without a password, a confirmed turn-on is refused (the saved settings have none)",
      st == 200 and (j.get("confirm_s") or 0) > 0 and ok and "ssh=1" not in read(PERSIST + "/camera.conf")
      and sshget()[1].get("enabled") is False and "SSH turn-on confirmed from the serial console, but the saved "
      "settings have no camera password - SSH stays off" in lg and "SSH turned on" not in lg,
      (st, j, ok, read(PERSIST + "/camera.conf"), lg[-300:]))
# a restore never turns SSH on: a backup's ssh=1 only keeps an SSH that is on right now; it also ends
# a waiting turn-on request (the camera restarts; nothing may turn SSH on before that)
st, j = sshpost({"enabled": "1"})
off = len(olog())
st2, _, b = post("/api/import", {"data": exp.split("[ssh/authorized_keys]")[0]}, auth=A)
time.sleep(0.5)
st3, j3 = sshget()
ok = console_confirm(1.0)
lg = olog()[off:]
check("ssh: SSH off now: a restore of ssh=1 (backup with a password) writes ssh=0, says SSH stays off, logs why",
      st2 == 200 and "ssh=0" in read(PERSIST + "/camera.conf") and "ssh=1" not in read(PERSIST + "/camera.conf")
      and json.loads(b).get("msg") == RESTORED_OFF
      and "backup has ssh=1 - SSH stays off: turn it on from the web page (it needs a button press)" in lg, (b[:200], lg[-300:]))
check("ssh: ...and it ended the waiting turn-on request (confirm_s 0; a later flag does nothing)",
      (j.get("confirm_s") or 0) > 0 and j3.get("confirm_s") == 0 and j3.get("enabled") is False and not ok
      and "ssh=1" not in read(PERSIST + "/camera.conf") and "settings restored - SSH turn-on request cancelled" in lg,
      (j.get("confirm_s"), j3, ok))
flag_clear()
check("ssh: restore of an older backup (no key section) keeps the keys", st2 == 200
      and read(SSH + "/authorized_keys").splitlines() == [ec[384], sk_ed], read(SSH + "/authorized_keys"))
st, _, b = post("/api/import", {"data": exp.split("[ssh/authorized_keys]")[0] + "[ssh/authorized_keys]\n"}, auth=A)
time.sleep(0.5)
check("ssh: restore with an empty key section removes the keys", st == 200 and read(SSH + "/authorized_keys") == "", read(SSH + "/authorized_keys"))
# a hand-made authorized_keys (more keys than the API allows, a duplicate, an options line): the
# backup holds what a restore accepts - each key once, at most 8, a note for the rest - and restores
many = [keygen(f"m{i}", "ed25519") for i in range(10)]
open(SSH + "/authorized_keys", "w").write("\n".join(many[:3] + [many[0] + " dup", 'no-pty ' + many[9]] + many[3:9]) + "\n")
st, _, exm = http("GET", "/api/export", headers={"Authorization": A})
exm = exm.decode()
secm = exm.split("[ssh/authorized_keys]\n")[1] if "[ssh/authorized_keys]\n" in exm else ""
keyl = [l for l in secm.splitlines() if l and not l.startswith("#")]
check("ssh: backup of a hand-made file: 8 keys, each once, plus a note about the 2 left out",
      st == 200 and keyl == many[:8] and "# 2 more installed key lines left out" in secm, secm[-400:])
st, _, b = post("/api/import", {"data": exm}, auth=A)
time.sleep(0.5)
check("ssh: ...and that backup restores (the 8 keys)", st == 200 and read(SSH + "/authorized_keys").splitlines() == many[:8], (st, b[:200]))
open(SSH + "/authorized_keys", "w").write("")
time.sleep(2.5)                                         # each restore schedules a (fake) reboot
post("/api/config", {"admin_user": "admin", "admin_pass": "s3cret-pass"}, auth=A)    # restores rewrote camera.conf
sshpost({"add_key": ed})
# removing the password ends a waiting turn-on request
st, j = sshpost({"enabled": "1"})
off = len(olog())
st2, _, b2 = post("/api/config", {"clear_auth": "1"}, auth=A)
st3, j3 = sshget(auth=None)
ok = console_confirm(1.0)
check("ssh: clear_auth cancels a waiting turn-on request (confirm_s 0; a later flag does nothing)",
      (j.get("confirm_s") or 0) > 0 and st2 == 200 and st3 == 200 and j3.get("confirm_s") == 0 and j3.get("enabled") is False
      and not ok and "ssh=1" not in read(PERSIST + "/camera.conf")
      and "login password removed - SSH turn-on request cancelled" in olog()[off:], (j.get("confirm_s"), st2, j3, ok, olog()[off:][-300:]))
flag_clear()
post("/api/config", {"admin_user": "admin", "admin_pass": "s3cret-pass"})            # (open again: no password)
sshpost({"enabled": "1"})
check("ssh: on again (console flag) for the password-removal test", console_confirm() and sshget()[1].get("enabled") is True)

# Removing the password opens the API to the LAN with that very reply, so onvifd ends dropbear before
# it (not S95ssh, up to 5 s later): every process with /usr/sbin/dropbear as an argument, found like
# S95ssh finds them. Stand-ins (no dropbear here; run.sh gives this test its own pid namespace): a
# listener on :22, and a connection process - a process-group leader like dropbear's, with a command
# its session runs in that group (a 'sleep'), which must end with it.
fake_l = subprocess.Popen(["python3", "-c", "import socket, time\ns = socket.socket()\ns.setsockopt(socket.SOL_SOCKET, "
                           "socket.SO_REUSEADDR, 1)\ns.bind(('0.0.0.0', 22))\ns.listen(4)\nprint('up', flush=True)\n"
                           "time.sleep(120)", "/usr/sbin/dropbear"], stdout=subprocess.PIPE, text=True)
fake_c = subprocess.Popen(["sh", "-c", "sleep 120 & echo $!; wait", "/usr/sbin/dropbear"], stdout=subprocess.PIPE,
                          text=True, start_new_session=True)
fake_up = fake_l.stdout.readline().strip() == "up"
sleep_pid = int(fake_c.stdout.readline().strip() or 0)


def gone(pid):
    st = read(f"/proc/{pid}/stat")
    return not st or st.rsplit(")", 1)[-1].split()[0] == "Z"


run_before = sshget()[1].get("running")
off = len(olog())
st, _, b = post("/api/config", {"clear_auth": "1"}, auth=basic("admin", "s3cret-pass"))
st2, j2 = sshget(auth=None)
end = time.time() + 1.0
while time.time() < end and (fake_l.poll() is None or fake_c.poll() is None or not gone(sleep_pid)):
    time.sleep(0.02)
check("remove password", st == 200, b)
check("ssh: removing the password ends dropbear before the reply: the listener (:22 closed at once), a connection "
      "process and the command its session runs (SIGKILL, process group); logged", fake_up and sleep_pid
      and run_before is True and st2 == 200 and j2.get("running") is False and fake_l.poll() == -9 and fake_c.poll() == -9
      and gone(sleep_pid) and "login password removed - SSH turned off (dropbear stopped)" in olog()[off:],
      (fake_up, sleep_pid, run_before, st2, j2.get("running"), fake_l.poll(), fake_c.poll(), gone(sleep_pid), olog()[off:][-300:]))
for p in (fake_l, fake_c):
    if p.poll() is None:
        p.kill()
    p.wait()
if sleep_pid and not gone(sleep_pid):
    os.kill(sleep_pid, 9)
st, _, _ = http("GET", "/")
check("page open again", st == 200, st)
check("ssh: removing the password turns SSH off", "ssh=0" in read(PERSIST + "/camera.conf") and b"SSH was turned off" in b,
      (read(PERSIST + "/camera.conf"), b))
st, j = sshpost({"enabled": "1"}, auth=None)
check("ssh: without a camera password SSH cannot be turned on (403)", st == 403 and "password" in j.get("error", ""), (st, j))
st, j = sshpost({"add_key": rsa}, auth=None)
check("ssh: ...nor a key added (403)", st == 403, (st, j))
_, fped = keygen_l(ed)
st, j = sshpost({"remove_key": fped}, auth=None)
check("ssh: removing a key still works without a password", st == 200 and j.get("keys") == [] and j.get("password_set") is False, (st, j))

# ======================================================================== robustness
for i in range(30):
    try:
        http("GET", "/", raw=bytes(random.getrandbits(8) for _ in range(random.randint(1, 3000))))
    except Exception:
        pass
try:
    http("GET", "/", headers={"Authorization": "Digest " + "a=" * 4000, "Host": "x" * 5000})
except Exception:
    pass
st, _, _ = http("GET", "/api/status")
check("still serving after garbage / oversized headers", st == 200, st)

# ======================================================================== setup mode
SIP = "192.168.4.1"
# a waiting SSH turn-on request ends when the open setup hotspot comes up
post("/api/config", {"admin_user": "admin", "admin_pass": "setup-pass-1"})            # (no password before)
SA = basic("admin", "setup-pass-1")
st, j = sshpost({"enabled": "1"}, auth=SA)
off = len(olog())
open("/tmp/net_mode", "w").write("setup\n")
time.sleep(1.5)
st2, _, b2 = http("GET", "/api/ssh", headers={"Authorization": SA}, host=SIP, hosthdr=SIP)     # (setup: GETs by IP)
j2 = json.loads(b2) if st2 == 200 else {}
ok = console_confirm(1.0)
check("setup mode: the setup hotspot ends a waiting SSH turn-on request (confirm_s 0; a later flag does nothing)",
      st == 200 and (j.get("confirm_s") or 0) > 0 and st2 == 200 and j2.get("confirm_s") == 0 and j2.get("enabled") is False
      and not ok and "ssh=1" not in read(PERSIST + "/camera.conf")
      and "setup hotspot open - SSH turn-on request cancelled" in olog()[off:], (st, j.get("confirm_s"), st2, j2, ok))
flag_clear()
post("/api/config", {"clear_auth": "1"}, auth=SA)
st, h, _ = http("GET", "/generate_204", host=SIP, hosthdr="connectivitycheck.gstatic.com")
check("captive: Android probe redirected to the setup page", st == 302 and h.get("location") == "http://192.168.4.1/setup", (st, h))
st, h, _ = http("GET", "/hotspot-detect.html", host=SIP, hosthdr="captive.apple.com")
check("captive: Apple probe redirected", st == 302, (st, h))
st, h, _ = http("GET", "/", host=SIP, hosthdr=SIP)
check("setup: / goes to /setup", st == 302 and h.get("location") == "/setup", (st, h))
st, h, b = http("GET", "/setup", host=SIP, hosthdr=SIP)
check("setup page served", st == 200 and b"Camera setup" in b, st)
ssvg, sroot = favicon_svg(b)
check("setup page: the same inline SVG favicon as the control page", sroot is not None and ssvg == svg, ssvg[:120])
st, h, b = http("GET", "/favicon.ico", host=SIP, hosthdr=SIP)
check("setup mode: GET /favicon.ico from the hotspot -> 204", st == 204 and b == b"", (st, h))
st, h, _ = http("GET", "/favicon.ico", host=SIP, hosthdr="captive.apple.com")
check("setup mode: /favicon.ico of a foreign host name is still sent to the setup page (captive portal first)",
      st == 302 and h.get("location") == "http://192.168.4.1/setup", (st, h))
st, _, b = http("GET", "/api/setup/info", host=SIP, hosthdr=SIP)
info = json.loads(b) if st == 200 else {}
check("setup info", st == 200 and info.get("name") == "testcam" and info.get("setup_ssid") == "CCTV-Setup-7D21", b[:300])

# SSH from the open setup hotspot (anyone nearby can join it): never, not even with a password
st, _, b = post("/api/config", {"admin_user": "admin", "admin_pass": "hotspot-pass-1"}, auth=None)
HA = basic("admin", "hotspot-pass-1")
st1, j1 = sshpost({"add_key": ed}, auth=HA)
st2, j2 = sshpost({"enabled": "1"}, auth=HA)
check("setup mode: SSH cannot be turned on or a key added (403), even with a camera password",
      st == 200 and st1 == 403 and st2 == 403 and "setup hotspot" in j1.get("error", "") and
      read(SSH + "/authorized_keys") == "" and "ssh=1" not in read(PERSIST + "/camera.conf"), (st, st1, j1, st2, j2))
open(SSH + "/authorized_keys", "w").write(ed + "\n")      # as if left over from before
conf_b = read(PERSIST + "/camera.conf")
open(PERSIST + "/camera.conf", "a").write("ssh=1\n")
st4, _, b4 = http("GET", "/api/debug", headers={"Authorization": HA}, host=SIP, hosthdr=SIP)   # (setup: GETs by IP)
d2 = json.loads(b4) if st4 == 200 else {}
check("setup mode: /api/debug says SSH does not run while the hotspot is up",
      d2.get("ssh") == "enabled, not running while the setup hotspot is open", (st4, d2.get("ssh")))
open(PERSIST + "/camera.conf", "w").write(conf_b)
open(SSH + "/authorized_keys", "w").write("")
bk = "[camera.conf]\nname=testcam\nadmin_pass=hotspot-pass-1\nssh=1\n[ssh/authorized_keys]\n" + rsa + "\n"
st5, _, b5 = post("/api/import", {"data": bk}, auth=HA)
time.sleep(0.5)
check("setup mode: a restore writes ssh=0 and leaves the SSH keys alone (reply unchanged)", st5 == 200
      and read(SSH + "/authorized_keys") == "" and "ssh=0" in read(PERSIST + "/camera.conf")
      and "ssh=1" not in read(PERSIST + "/camera.conf") and json.loads(b5).get("msg") == "Restored - restarting", (st5, b5[:200]))
time.sleep(2.5)                                         # the restore scheduled a (fake) reboot
st, _, b = post("/api/config", {"clear_auth": "1"}, auth=HA)
check("setup mode: password removed again for the setup-page tests", st == 200, (st, b[:200]))

# captive DNS
q = struct.pack(">HHHHHH", 0x1234, 0x0100, 1, 0, 0, 0) + b"\x07example\x03com\x00" + struct.pack(">HH", 1, 1)
u = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
u.settimeout(3)
try:
    u.sendto(q, (SIP, 53))
    r, _ = u.recvfrom(512)
    check("captive DNS answers A with 192.168.4.1", r[:2] == b"\x12\x34" and r[-4:] == socket.inet_aton(SIP), r.hex())
    u.sendto(q[:-4] + struct.pack(">HH", 28, 1), (SIP, 53))
    r, _ = u.recvfrom(512)
    check("captive DNS: AAAA gets no answer (NODATA)", struct.unpack(">H", r[6:8])[0] == 0, r.hex())
except socket.timeout:
    check("captive DNS answers", False, "timeout")

# mDNS legacy unicast query for <name>.local
mq = struct.pack(">HHHHHH", 0x4242, 0, 1, 0, 0, 0) + b"\x07testcam\x05local\x00" + struct.pack(">HH", 1, 1)
try:
    u.sendto(mq, (SIP, 5353))
    r, _ = u.recvfrom(512)
    check("mDNS answers testcam.local (legacy unicast)", r[:2] == b"\x42\x42" and socket.inet_aton(SIP) in r, r.hex())
except socket.timeout:
    check("mDNS answers testcam.local", False, "timeout (dummy interface may lack multicast)")

# DHCP: DISCOVER -> OFFER -> REQUEST -> ACK over broadcast on wlan0
def dhcp_pkt(mt, xid, mac, extra=b""):
    p = struct.pack(">BBBBIHH4s4s4s4s16s64s128s", 1, 1, 6, 0, xid, 0, 0x8000, b"\0" * 4, b"\0" * 4, b"\0" * 4,
                    b"\0" * 4, mac + b"\0" * 10, b"\0" * 64, b"\0" * 128)
    return p + b"\x63\x82\x53\x63" + bytes([53, 1, mt]) + extra + b"\xff"

def dhcp_opts(r):
    o, i = {}, 240
    while i < len(r) and r[i] != 255:
        if r[i] == 0:
            i += 1
            continue
        o[r[i]] = r[i + 2:i + 2 + r[i + 1]]
        i += 2 + r[i + 1]
    return o

c = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
c.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
c.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
c.setsockopt(socket.SOL_SOCKET, 25, b"wlan0\0")      # SO_BINDTODEVICE
c.bind(("0.0.0.0", 68))
c.settimeout(3)
mac, xid = b"\x02\x11\x22\x33\x44\x55", 0x5a5a1234
try:
    c.sendto(dhcp_pkt(1, xid, mac, bytes([55, 4, 1, 3, 6, 114])), ("255.255.255.255", 67))
    r = None
    while True:
        r, _ = c.recvfrom(1500)
        if struct.unpack(">I", r[4:8])[0] == xid and r[0] == 2:
            break
    o = dhcp_opts(r)
    yi = socket.inet_ntoa(r[16:20])
    check("DHCP OFFER from the setup hotspot", o.get(53) == b"\x02" and yi.startswith("192.168.4.") and o.get(54) == socket.inet_aton(SIP), (yi, o))
    check("DHCP OFFER: router + DNS = camera, captive-portal option 114", o.get(3) == socket.inet_aton(SIP)
          and o.get(6) == socket.inet_aton(SIP) and o.get(114, b"").startswith(b"http://192.168.4.1/setup"), o)
    c.sendto(dhcp_pkt(3, xid, mac, bytes([50, 4]) + socket.inet_aton(yi) + bytes([54, 4]) + socket.inet_aton(SIP)),
             ("255.255.255.255", 67))
    while True:
        r, _ = c.recvfrom(1500)
        if struct.unpack(">I", r[4:8])[0] == xid and r[0] == 2:
            break
    check("DHCP ACK", dhcp_opts(r).get(53) == b"\x05" and socket.inet_ntoa(r[16:20]) == yi, dhcp_opts(r))
except socket.timeout:
    check("DHCP exchange", False, "timeout")

# the setup form
st, _, b = post("/api/setup", {"ssid": "HomeNet", "password": "short"})
check("setup: short Wi-Fi password rejected", st == 400, b)
st, _, b = post("/api/setup", {"ssid": "HomeNet", "password": "hunter2hunter2", "name": "mumcam",
                               "tz": "CST6CDT,M3.2.0,M11.1.0", "epoch": str(int(time.time()))})
j = json.loads(b) if b else {}
check("setup: save network", st == 200 and j.get("ok") and j.get("name") == "mumcam", b)
w = read(PERSIST + "/wpa.conf.try")
check("setup: wpa.conf.try with the right PSK", "psk=" + psk("hunter2hunter2", "HomeNet") in w, w)
check("setup: camera name + timezone saved", "name=mumcam" in read(PERSIST + "/camera.conf") and
      "tz=CST6CDT,M3.2.0,M11.1.0" in read(PERSIST + "/camera.conf"), read(PERSIST + "/camera.conf"))
check("setup: leaves setup mode (try requested)", wait_file("/tmp/net_request", "try", 5) == "try", read("/tmp/net_request"))

open("/tmp/net_mode", "w").write("station\n")
time.sleep(1.5)
try:
    u.sendto(q, (SIP, 53))
    u.recvfrom(512)
    check("setup services stop after setup mode", False, "DNS still answering")
except (socket.timeout, ConnectionRefusedError, OSError):
    check("setup services stop after setup mode", True)
st, h, _ = http("GET", "/setup")
check("/setup outside setup mode goes to /", st == 302 and h.get("location") == "/", (st, h))

# ======================================================================== SSH turn-on window: the deadline
# onvifd once more, with a 2 s test window (CCTV_SSH_CONFIRM_MS: honoured only within 1000..120000,
# so it can only shorten the window; no init script sets it). run.sh's instance (ONVIFD_PID) is stopped
# first; the ones started here are stopped at the end (also if this script fails).
import atexit, signal
onv = None
atexit.register(lambda: onv is not None and onv.poll() is None and onv.kill())


def port_free():
    try:
        socket.create_connection((H, P), timeout=1).close()
        return False
    except OSError:
        return True


def onvifd_restart(window):
    global onv
    if onv is not None:
        onv.terminate()
        onv.wait(10)
    elif os.environ.get("ONVIFD_PID"):
        try:
            os.kill(int(os.environ["ONVIFD_PID"]), signal.SIGTERM)
        except ProcessLookupError:
            pass
    end = time.time() + 10
    while time.time() < end and not port_free():
        time.sleep(0.1)
    log = open(OLOG, "ab")
    onv = subprocess.Popen(["qemu-arm-static", os.path.join(HERE, "onvifd"), str(P)], stdout=log, stderr=log,
                           env=dict(os.environ, ONVIF_IFACE="wlan0", CCTV_SSH_CONFIRM_MS=window))
    end = time.time() + 30
    while time.time() < end:
        try:
            if http("GET", "/api/status")[0] in (200, 401):
                return True
        except OSError:
            pass
        time.sleep(0.2)
    return False


# ======================================================================== camera.conf: read in full
# onvifd reads all of camera.conf, like S95ssh (sed): a password and ssh=1 behind more than 4 KiB of
# other lines must be seen after a restart (with a 4 KiB buffer: login off in onvifd's view while
# S95ssh still read ssh=1), and rewriting one key must keep them (it used to cut the file there).
TAIL = "admin_user=admin\nadmin_pass=s3cret-pass\nssh=1\n"
filler = "".join(f"# filler {i:03d} " + "x" * 90 + "\n" for i in range(60))             # ~6 KiB
open(PERSIST + "/camera.conf", "w").write("name=bigcam\n" + filler + TAIL)
off = len(olog())
up = onvifd_restart("2000")
st0, _ = jget("/api/status")
st, j = sshget()
check("camera.conf over 4 KiB: the password + ssh=1 behind 6 KiB of lines are read (login required, SSH enabled)",
      up and st0 == 401 and st == 200 and j.get("enabled") is True and j.get("password_set") is True
      and "login required" in olog()[off:], (up, st0, st, j, olog()[off:][-300:]))
st, _, b = post("/api/config", {"led": "1"}, auth=A)
conf = read(PERSIST + "/camera.conf")
check("...and rewriting one key keeps everything (the 6 KiB, the password, ssh=1)", st == 200
      and conf == "name=bigcam\n" + filler + TAIL + "led=1\n", (st, len(conf), conf[-160:]))
# a restore writes each key once (the value of its last line, as every reader takes it): a backup
# that repeats a key cannot grow camera.conf past 4 KiB or put the password behind filler lines
rep = ("[camera.conf]\nname=bigcam\n" + "".join(f"label=filler {i:02d} " + "y" * 80 + "\n" for i in range(45))
       + "admin_user=admin\nadmin_pass=s3cret-pass\nlabel=Kitchen\nssh=1\n")
off = len(olog())
st, _, b = post("/api/import", {"data": rep}, auth=A)
conf = read(PERSIST + "/camera.conf")
check("restore of a backup with 46 label= lines: each key once, the last value wins, < 4 KiB, ssh=1 kept (SSH on)",
      st == 200 and json.loads(b).get("msg") == "Restored - restarting" and conf.count("label=") == 1
      and "label=Kitchen\n" in conf and "admin_pass=s3cret-pass\n" in conf and conf.endswith("ssh=1\n")
      and len(conf) < 4096 and "settings restored from a backup (5 settings" in olog()[off:],
      (st, b[:200], len(conf), conf[:300], olog()[off:][-200:]))
off = len(olog())
up = onvifd_restart("2000")                             # (the reboot)
st0, _ = jget("/api/status")
st, j = sshget()
check("...after the restart: login required, SSH still on", up and st0 == 401 and j.get("enabled") is True
      and j.get("password_set") is True, (up, st0, st, j))
# start-up check: ssh=1 without a password (a hand edit, anything) is turned off before the API opens
open(PERSIST + "/camera.conf", "w").write("name=bigcam\nled=1\nssh=1\n")
off = len(olog())
up = onvifd_restart("2000")
conf = read(PERSIST + "/camera.conf")
st, j = sshget(auth=None)
check("start-up: camera.conf with ssh=1 but no password -> ssh=0 written before the API opens (logged)", up
      and conf == "name=bigcam\nled=1\nssh=0\n" and st == 200 and j.get("enabled") is False
      and "camera.conf has ssh=1 but no camera password - SSH turned off" in olog()[off:], (up, conf, st, j, olog()[off:][-300:]))

off = len(olog())
up = onvifd_restart("2000")
post("/api/config", {"admin_user": "admin", "admin_pass": "s3cret-pass"})            # (no password before)
st, j = sshpost({"enabled": "1"})
check("deadline: onvifd with CCTV_SSH_CONFIRM_MS=2000 (logged as a test setting): a 2 s window", up and st == 200
      and 1 <= (j.get("confirm_s") or 0) <= 2 and j.get("msg") == PRESS
      and "CCTV_SSH_CONFIRM_MS=2000: SSH turn-on window 2000 ms (test setting)" in olog()[off:], (up, st, j, olog()[off:][-300:]))
time.sleep(2.6)
st, j = sshget()
st2, d = jget("/api/debug", auth=A)
check("deadline: not confirmed in time -> window closed, SSH stays off, logged", st == 200 and j.get("confirm_s") == 0
      and j.get("enabled") is False and "ssh=1" not in read(PERSIST + "/camera.conf") and (d or {}).get("ssh") == "off"
      and "SSH turn-on was not confirmed within 2 minutes - SSH stays off" in olog()[off:], (j, (d or {}).get("ssh"), olog()[off:][-300:]))
ok = console_confirm(1.0)
check("deadline: ...a flag afterwards does nothing", not ok and sshget()[1].get("enabled") is False
      and "ssh=1" not in read(PERSIST + "/camera.conf"))
flag_clear()
for v in ("999999", "500"):
    off = len(olog())
    up = onvifd_restart(v)
    st, j = sshpost({"enabled": "1"})
    check(f"deadline: CCTV_SSH_CONFIRM_MS={v} is ignored (the 2-minute window stays)", up and st == 200
          and (j.get("confirm_s") or 0) >= 119
          and f"CCTV_SSH_CONFIRM_MS={v}: SSH turn-on window 120000 ms (ignored: 1000..120000 only)" in olog()[off:],
          (up, st, j, olog()[off:][-300:]))
    sshpost({"enabled": "0"})
onv.terminate()
onv.wait(10)

bad = [n for n, ok in results if not ok]
print(f"\n{len(results) - len(bad)}/{len(results)} passed")
sys.exit(1 if bad else 0)
