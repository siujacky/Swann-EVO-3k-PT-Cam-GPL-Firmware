"""Exercise an ONVIF device: SOAP calls across Device/Media/PTZ/Events + the web API.
Every reply is parsed (XML or JSON) so malformed output fails loudly.

usage: python -I onvif_test.py http://<host>:<port> [--move]   (--move also sends PTZ moves)
"""
import json
import sys
import time
import urllib.request

try:                                   # hardened parser when available
    import defusedxml.ElementTree as ET
except ImportError:                    # stdlib fallback (replies come from our own device)
    import xml.etree.ElementTree as ET

BASE = sys.argv[1].rstrip("/")
MOVE = "--move" in sys.argv
NS = {
    "tds": "http://www.onvif.org/ver10/device/wsdl",
    "trt": "http://www.onvif.org/ver10/media/wsdl",
    "tptz": "http://www.onvif.org/ver20/ptz/wsdl",
    "tev": "http://www.onvif.org/ver10/events/wsdl",
    "tt": "http://www.onvif.org/ver10/schema",
    "wsnt": "http://docs.oasis-open.org/wsn/b-2",
}


def soap(path, body, timeout=10):
    env = ('<?xml version="1.0" encoding="UTF-8"?><s:Envelope xmlns:s="http://www.w3.org/2003/05/soap-envelope" '
           + " ".join(f'xmlns:{k}="{v}"' for k, v in NS.items()) + f"><s:Body>{body}</s:Body></s:Envelope>")
    req = urllib.request.Request(BASE + path, env.encode(), {"Content-Type": "application/soap+xml"})
    t = time.time()
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            data, code = r.read(), r.status
    except urllib.error.HTTPError as e:
        data, code = e.read(), e.code
    root = ET.fromstring(data)                         # raises on malformed XML
    return code, root, time.time() - t


def first(root, tag):
    for el in root.iter():
        if el.tag.split("}")[-1] == tag:
            return el
    return None


def check(name, path, body, expect, **kw):
    code, root, dt = soap(path, body, **kw)
    el = first(root, expect)
    ok = code == 200 and el is not None
    print(f"{'OK  ' if ok else 'FAIL'} {name:30s} HTTP {code}  {dt:5.2f}s")
    return root if ok else None


r = check("GetSystemDateAndTime", "/onvif/device_service", "<tds:GetSystemDateAndTime/>", "UTCDateTime")
r = check("GetDeviceInformation", "/onvif/device_service", "<tds:GetDeviceInformation/>", "Model")
r = check("GetCapabilities", "/onvif/device_service", "<tds:GetCapabilities><tds:Category>All</tds:Category></tds:GetCapabilities>", "PTZ")
if r is not None:
    print("     XAddrs:", [x.text for x in r.iter() if x.tag.endswith("XAddr")])
check("GetServices", "/onvif/device_service", "<tds:GetServices><tds:IncludeCapability>false</tds:IncludeCapability></tds:GetServices>", "Service")
check("GetScopes", "/onvif/device_service", "<tds:GetScopes/>", "ScopeItem")
check("GetNetworkInterfaces", "/onvif/device_service", "<tds:GetNetworkInterfaces/>", "NetworkInterfaces")
r = check("GetProfiles", "/onvif/media_service", "<trt:GetProfiles/>", "Profiles")
if r is not None:
    print("     profiles:", [p.get("token") for p in r.iter() if p.tag.endswith("Profiles")],
          "| PTZ config in profile:", first(r, "PTZConfiguration") is not None)
r = check("GetStreamUri (Profile_1)", "/onvif/media_service",
          "<trt:GetStreamUri><trt:StreamSetup><tt:Stream>RTP-Unicast</tt:Stream><tt:Transport><tt:Protocol>RTSP</tt:Protocol>"
          "</tt:Transport></trt:StreamSetup><trt:ProfileToken>Profile_1</trt:ProfileToken></trt:GetStreamUri>", "Uri")
if r is not None:
    print("     uri:", first(r, "Uri").text)
check("GetVideoSources", "/onvif/media_service", "<trt:GetVideoSources/>", "VideoSources")
check("PTZ GetNodes", "/onvif/ptz_service", "<tptz:GetNodes/>", "PTZNode")
check("PTZ GetConfigurations", "/onvif/ptz_service", "<tptz:GetConfigurations/>", "PTZConfiguration")
r = check("PTZ GetStatus", "/onvif/ptz_service", "<tptz:GetStatus><tptz:ProfileToken>Profile_1</tptz:ProfileToken></tptz:GetStatus>", "PTZStatus")
if r is not None:
    pt = first(r, "PanTilt")
    print("     position:", pt.attrib if pt is not None else None, "| move:", first(r, "MoveStatus")[0].text)
check("PTZ GetPresets", "/onvif/ptz_service", "<tptz:GetPresets><tptz:ProfileToken>Profile_1</tptz:ProfileToken></tptz:GetPresets>", "GetPresetsResponse")
if MOVE:
    check("PTZ ContinuousMove right 2s", "/onvif/ptz_service",
          '<tptz:ContinuousMove><tptz:ProfileToken>Profile_1</tptz:ProfileToken><tptz:Velocity><tt:PanTilt x="0.5" y="0"/>'
          "</tptz:Velocity><tptz:Timeout>PT2S</tptz:Timeout></tptz:ContinuousMove>", "ContinuousMoveResponse")
    time.sleep(1)
    check("PTZ Stop", "/onvif/ptz_service", "<tptz:Stop><tptz:ProfileToken>Profile_1</tptz:ProfileToken><tptz:PanTilt>true</tptz:PanTilt></tptz:Stop>", "StopResponse")
check("Events GetEventProperties", "/onvif/events_service", "<tev:GetEventProperties/>", "TopicSet")
r = check("Events CreatePullPoint", "/onvif/events_service",
          "<tev:CreatePullPointSubscription><tev:InitialTerminationTime>PT120S</tev:InitialTerminationTime></tev:CreatePullPointSubscription>",
          "SubscriptionReference")
if r is not None:
    addr = first(r, "Address").text
    path = "/" + addr.split("/", 3)[3]
    print("     subscription:", path)
    r2 = check("Events PullMessages (init)", path,
               "<tev:PullMessages><tev:Timeout>PT2S</tev:Timeout><tev:MessageLimit>10</tev:MessageLimit></tev:PullMessages>",
               "PullMessagesResponse")
    if r2 is not None:
        print("     initial messages:", sum(1 for e in r2.iter() if e.tag.endswith("NotificationMessage")))
    r3 = check("Events PullMessages (long-poll 2s)", path,
               "<tev:PullMessages><tev:Timeout>PT2S</tev:Timeout><tev:MessageLimit>10</tev:MessageLimit></tev:PullMessages>",
               "PullMessagesResponse")
    check("Events Unsubscribe", path, "<wsnt:Unsubscribe/>", "UnsubscribeResponse")
code, root, _ = soap("/onvif/device_service", "<tds:GetSystemLog><tds:LogType>System</tds:LogType></tds:GetSystemLog>")
print(f"{'OK  ' if code == 500 and first(root, 'Fault') is not None else 'FAIL'} {'unsupported -> SOAP fault':30s} HTTP {code}")

for api in ("/api/status", "/api/debug"):
    with urllib.request.urlopen(BASE + api, timeout=10) as r:
        d = json.loads(r.read())
    print(f"OK   GET {api:26s} keys: {', '.join(list(d)[:9])}...")
with urllib.request.urlopen(BASE + "/", timeout=10) as r:
    page = r.read().decode()
print(f"{'OK  ' if '<script>' in page and 'Debug' in page else 'FAIL'} GET / (page)                   {len(page)} bytes")
