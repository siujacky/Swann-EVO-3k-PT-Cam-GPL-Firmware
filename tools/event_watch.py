"""Watch ONVIF events like an NVR would; on a detection, save a short RTSP clip.

usage: python -I event_watch.py http://<camera> [--minutes 10] [--stop-after 3] [--clips C:\\dir]

Subscribes with CreatePullPointSubscription, long-polls PullMessages and prints every
NotificationMessage (topic, value, camera UTC time). For each detection that turns ON
(person / pet / vehicle / motion) it records 4 s of the RTSP stream to an .h264 file,
so the frames (and the vendor's detection boxes, if enabled) can be inspected.
"""
import argparse
import os
import subprocess
import sys
import time
import urllib.request

try:
    import defusedxml.ElementTree as ET
except ImportError:
    import xml.etree.ElementTree as ET

NS = ('xmlns:s="http://www.w3.org/2003/05/soap-envelope" xmlns:tev="http://www.onvif.org/ver10/events/wsdl" '
      'xmlns:wsnt="http://docs.oasis-open.org/wsn/b-2"')


def soap(url, body, timeout=40):
    env = f'<?xml version="1.0" encoding="UTF-8"?><s:Envelope {NS}><s:Body>{body}</s:Body></s:Envelope>'
    req = urllib.request.Request(url, env.encode(), {"Content-Type": "application/soap+xml"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return ET.fromstring(r.read())


def local(tag):
    return tag.split("}")[-1]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("base")
    ap.add_argument("--minutes", type=float, default=10)
    ap.add_argument("--stop-after", type=int, default=3, help="stop after N detections turned on")
    ap.add_argument("--clips", default=r"C:\cctv-1\sdimage\tests\events")
    a = ap.parse_args()
    base = a.base.rstrip("/")
    os.makedirs(a.clips, exist_ok=True)
    host = base.split("//", 1)[1].split("/")[0].split(":")[0]

    root = soap(base + "/onvif/events_service",
                "<tev:CreatePullPointSubscription><tev:InitialTerminationTime>PT900S</tev:InitialTerminationTime>"
                "</tev:CreatePullPointSubscription>")
    addr = next(e.text for e in root.iter() if local(e.tag) == "Address")
    print("subscribed:", addr, flush=True)
    end, detections = time.time() + a.minutes * 60, 0
    while time.time() < end and detections < a.stop_after:
        root = soap(addr, "<tev:PullMessages><tev:Timeout>PT20S</tev:Timeout><tev:MessageLimit>20</tev:MessageLimit>"
                          "</tev:PullMessages>")
        for nm in (e for e in root.iter() if local(e.tag) == "NotificationMessage"):
            topic = next((e.text for e in nm.iter() if local(e.tag) == "Topic"), "?")
            msg = next((e for e in nm.iter() if local(e.tag) == "Message" and e.get("UtcTime")), None)
            data = [e for e in nm.iter() if local(e.tag) == "SimpleItem"][-1:]
            val = data[0].get("Value") if data else "?"
            op = msg.get("PropertyOperation") if msg is not None else "?"
            utc = msg.get("UtcTime") if msg is not None else "?"
            print(f"{utc}  {op:11s} {topic:48s} = {val}", flush=True)
            if op == "Changed" and val == "true":
                detections += 1
                clip = os.path.join(a.clips, f"{time.strftime('%H%M%S')}_{topic.rsplit('/', 1)[-1]}.h264")
                subprocess.run([sys.executable, "-I", os.path.join(os.path.dirname(__file__), "rtsp_probe.py"),
                                f"rtsp://{host}:554/live/profile.0", "--secs", "4", "--save", clip],
                               capture_output=True, timeout=60)
                print(f"           clip saved: {clip}", flush=True)
    soap(addr, "<wsnt:Unsubscribe/>")
    print(f"done: {detections} detection(s) turned on", flush=True)


if __name__ == "__main__":
    main()
