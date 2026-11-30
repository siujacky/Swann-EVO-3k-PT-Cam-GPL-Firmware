"""Grab one decoded frame of the camera's RTSP stream as PNG (rtsp_probe + VLC, no player needed).

usage:  python -I tools\\grab_frame.py <camera-ip> <out.png> [--secs 3]
"""
import argparse
import glob
import os
import shutil
import subprocess
import sys
import tempfile

VLC = r"C:\Program Files\VideoLAN\VLC\vlc.exe"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("ip")
    ap.add_argument("out")
    ap.add_argument("--secs", type=float, default=3)
    ap.add_argument("--path", default="live/profile.0", help="stream path, e.g. live/HD")
    a = ap.parse_args()
    tmp = tempfile.mkdtemp(prefix="grab_")
    clip = os.path.join(tmp, "clip.h264")
    here = os.path.dirname(os.path.abspath(__file__))
    subprocess.run([sys.executable, "-I", os.path.join(here, "rtsp_probe.py"), f"rtsp://{a.ip}:554/{a.path}",
                    "--secs", str(a.secs), "--save", clip], capture_output=True, timeout=60)
    subprocess.run([VLC, "-I", "dummy", "--dummy-quiet", "--avcodec-hw=none", "--demux=h264", "--h264-fps=20",
                    "--vout=dummy", "--video-filter=scene", "--scene-format=png", "--scene-ratio=20",
                    "--scene-prefix=f", f"--scene-path={tmp}", "--play-and-exit", clip], timeout=120)
    frames = sorted(glob.glob(os.path.join(tmp, "f*.png")))
    if not frames:
        raise SystemExit("no frame decoded")
    shutil.copy(frames[-1], a.out)
    shutil.rmtree(tmp, ignore_errors=True)
    print("saved", a.out)


if __name__ == "__main__":
    main()
