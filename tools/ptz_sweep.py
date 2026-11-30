"""Move the camera through a few ONVIF positions and save one frame at each (via VLC).

usage: python -I ptz_sweep.py http://<camera> x1,y1 x2,y2 ...
"""
import os
import subprocess
import sys
import time

base = sys.argv[1].rstrip("/")
host = base.split("//", 1)[1].split("/")[0]
out = r"C:\cctv-1\sdimage\tests\sweep"
os.makedirs(out, exist_ok=True)
here = os.path.dirname(os.path.abspath(__file__))
vlc = r"C:\Program Files\VideoLAN\VLC\vlc.exe"

for pos in sys.argv[2:]:
    x, y = pos.split(",")
    tag = f"p{x}_{y}".replace("-", "m").replace(".", "")
    subprocess.run([sys.executable, "-I", os.path.join(here, "ptz_move.py"), base, x, y], timeout=60)
    time.sleep(3)                                            # let auto-exposure settle
    clip = os.path.join(out, tag + ".h264")
    subprocess.run([sys.executable, "-I", os.path.join(here, "rtsp_probe.py"), f"rtsp://{host}:554/live/profile.0",
                    "--secs", "2", "--save", clip], capture_output=True, timeout=60)
    for f in os.listdir(out):
        if f.startswith(tag) and f.endswith(".png"):
            os.remove(os.path.join(out, f))
    p = subprocess.Popen([vlc, "-I", "dummy", "--dummy-quiet", "--avcodec-hw=none", "--demux=h264", "--h264-fps=20",
                          "--vout=dummy", "--video-filter=scene", "--scene-format=png", "--scene-ratio=1000",
                          f"--scene-prefix={tag}", f"--scene-path={out}", "--play-and-exit", clip])
    try:
        p.wait(30)
    except subprocess.TimeoutExpired:
        p.kill()
    print(pos, "->", [f for f in os.listdir(out) if f.startswith(tag) and f.endswith(".png")], flush=True)
