"""onvifd serves one HTTP client at a time. A client that stops reading, or sends its request a byte at a
time, must not hold the camera's main loop (it also feeds the 60 s hardware watchdog).
Run with camera-like TCP buffers (run_stall.sh sets tcp_wmem/tcp_rmem to 16 KiB)."""
import socket, sys, threading, time

R = []
def check(name, ok, info=""):
    R.append(bool(ok)); print(("PASS " if ok else "FAIL ") + name + ("" if ok else f"   -> {info}"), flush=True)

def conn(rcvbuf=None, timeout=30):
    s = socket.socket()
    if rcvbuf:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, rcvbuf)
    s.settimeout(timeout); s.connect(("127.0.0.1", 8080)); return s

def readall(s):
    data = b""
    try:
        while True:
            c = s.recv(65536)
            if not c: break
            data += c
    except (socket.timeout, ConnectionError):
        return None
    return data

def get(path, timeout=30):
    t0 = time.time(); s = conn(timeout=timeout)
    s.sendall(f"GET {path} HTTP/1.1\r\nHost: cam\r\n\r\n".encode())
    d = readall(s); s.close(); return d, time.time() - t0

d, t = get("/api/status")
check("baseline answer", d and b"200 OK" in d, d)

# 1) a reader that never reads the big page
stuck = conn(rcvbuf=1024)
stuck.sendall(b"GET / HTTP/1.1\r\nHost: cam\r\n\r\n")
time.sleep(0.3)
d, t = get("/api/status", timeout=40)
check(f"other clients are answered while one never reads the page ({t:.1f} s)", d and b"200 OK" in d and t < 12, (t, d and d[:60]))
stuck.close()

# 2) slowloris: request headers one byte every 1.5 s
stop = threading.Event()
def slow():
    s = conn(timeout=60)
    try:
        for b in b"GET /api/status HTTP/1.1\r\nHost: cam\r\nX-Pad: " + b"a" * 200:
            if stop.is_set(): break
            s.send(bytes([b])); time.sleep(1.5)
    except OSError:
        pass
    s.close()
th = threading.Thread(target=slow, daemon=True); th.start()
time.sleep(1.0)
d, t = get("/api/status", timeout=40)
check(f"other clients are answered during a byte-a-second request ({t:.1f} s)", d and b"200 OK" in d and t < 12, (t, d and d[:60]))
stop.set()

# 3) a POST whose body stops half way is not applied
s = conn(timeout=20)
body = b"name=halfwaycam"
s.sendall(b"POST /api/config HTTP/1.1\r\nHost: cam\r\nX-CCTV-Request: 1\r\nContent-Type: application/x-www-form-urlencoded\r\n"
          b"Content-Length: " + str(len(body) + 20).encode() + b"\r\n\r\n" + body)
r = readall(s); s.close()
d, _ = get("/api/config")
check("an incomplete POST body is refused, not applied", r is not None and b"200 OK" not in r and b"halfwaycam" not in (d or b""), (r and r[:80], d and d[:120]))

# 4) a normal client still gets the full page
d, t = get("/", timeout=40)
check(f"full page still served ({t:.1f} s)", d and b"cctv-sd camera" in d and d.rstrip().endswith(b"</html>"), d and d[-40:])
print(f"\n{sum(R)}/{len(R)} passed")
sys.exit(0 if all(R) else 1)
