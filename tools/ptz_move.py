"""Send one ONVIF PTZ AbsoluteMove (normalized -1..1) and wait until the camera is idle.

usage: python -I ptz_move.py http://<host> <x> <y> [speed]
"""
import json
import sys
import time
import urllib.request

base, x, y = sys.argv[1].rstrip("/"), float(sys.argv[2]), float(sys.argv[3])
speed = float(sys.argv[4]) if len(sys.argv) > 4 else 1.0
env = ('<?xml version="1.0" encoding="UTF-8"?><s:Envelope xmlns:s="http://www.w3.org/2003/05/soap-envelope" '
       'xmlns:tptz="http://www.onvif.org/ver20/ptz/wsdl" xmlns:tt="http://www.onvif.org/ver10/schema"><s:Body>'
       f'<tptz:AbsoluteMove><tptz:ProfileToken>Profile_1</tptz:ProfileToken><tptz:Position>'
       f'<tt:PanTilt x="{x}" y="{y}"/></tptz:Position><tptz:Speed><tt:PanTilt x="{speed}" y="{speed}"/></tptz:Speed>'
       '</tptz:AbsoluteMove></s:Body></s:Envelope>')
req = urllib.request.Request(base + "/onvif/ptz_service", env.encode(), {"Content-Type": "application/soap+xml"})
with urllib.request.urlopen(req, timeout=10) as r:
    print("AbsoluteMove:", r.status)
for _ in range(60):
    time.sleep(0.5)
    with urllib.request.urlopen(base + "/api/status", timeout=10) as r:
        st = json.loads(r.read())
    if not st["moving"]:
        break
print(f"now pan={st['pan']:.3f} ({st['pan_steps']} steps)  tilt={st['tilt']:.3f} ({st['tilt_steps']} steps)")
