# SPDX-License-Identifier: MIT
"""cv2_client.py URL SECONDS [FFMPEG_OPTIONS [SAVE.png]] - decode an RTSP stream with OpenCV (FFmpeg's
RTSP client, Digest login from the URL), print frames, size and the first-frame delay as JSON; with
SAVE.png also write the last decoded frame there (to look at the picture). Run on Windows (cv2 installed).
FFMPEG_OPTIONS defaults to "rtsp_transport;tcp" (use "rtsp_transport;udp" for UDP)."""
import json, sys, time, os
os.environ.setdefault("OPENCV_FFMPEG_CAPTURE_OPTIONS", sys.argv[3] if len(sys.argv) > 3 else "rtsp_transport;tcp")
import cv2
url, secs = sys.argv[1], float(sys.argv[2])
save = sys.argv[4] if len(sys.argv) > 4 else None
t0 = time.time()
c = cv2.VideoCapture(url, cv2.CAP_FFMPEG)
n, shape, first, last = 0, None, None, None
while time.time() - t0 < secs + 10 and c.isOpened():
    ok, fr = c.read()
    if not ok:
        break
    if first is None:
        first = time.time() - t0
    n += 1
    shape = fr.shape
    last = fr
    if time.time() - t0 > secs:
        break
saved = bool(save and last is not None and cv2.imwrite(save, last))
print(json.dumps({"url": url.split("@")[-1], "opened": c.isOpened(), "frames": n, "shape": shape,
                  "first_frame_s": round(first, 2) if first else None,
                  "fps": round(n / max(0.001, time.time() - t0 - (first or 0)), 1) if n else 0,
                  "saved": save if saved else None}))
sys.exit(0 if n > 20 else 1)
