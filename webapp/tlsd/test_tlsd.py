#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""End-to-end tests for cctv-tlsd (native ASan/UBSan + ARMv7 QEMU):
  1. Generates persistent ECDSA P-256 Root CA + SAN leaf cert verified by openssl verify + SAN check
  2. Re-runs with same IP -> keeps exact same leaf cert; changes IP -> keeps same CA, re-signs leaf!
  3. Serves GET /ca.crt directly over TLS + mirrors to --pub-ca
  4. Strict verified HTTPS proxy -> mock HTTP backend (:80)
  5. Strict verified WSS (/ws/video) proxy -> separate mock WS backend (:8081) on the SAME port!
"""
import http.server, os, socket, ssl, subprocess, sys, tempfile, threading, time

BIN = sys.argv[1]
LABEL = sys.argv[2] if len(sys.argv) > 2 else "bin"
CMD = BIN.split()

def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]

class MockHttp(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        body = f"HTTP_OK:{self.path}:{self.headers.get('Host','')}".encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(body)
    def log_message(self, *a): pass

def run_mock_ws(srv_sock, stop_ev):
    srv_sock.settimeout(0.2)
    while not stop_ev.is_set():
        try:
            c, _ = srv_sock.accept()
        except socket.timeout:
            continue
        except OSError:
            break
        try:
            req = c.recv(4096)
            assert b"GET /ws/video" in req, req
            c.sendall(b"HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n\r\n")
            data = c.recv(4096)
            c.sendall(b"WS_ECHO:" + data)
        finally:
            c.close()

with tempfile.TemporaryDirectory() as td:
    cdir = os.path.join(td, "tls")
    pub_ca = os.path.join(td, "pub-ca.crt")

    # 1. Generate PKI (--gen-only)
    r = subprocess.run(CMD + ["--cert-dir", cdir, "--pub-ca", pub_ca, "--name", "cctv-7d21",
                              "--ip", "192.168.1.114", "--gen-only"], capture_output=True, text=True, check=True)
    ca_crt = os.path.join(cdir, "ca.crt")
    srv_crt = os.path.join(cdir, "server.crt")
    assert os.path.exists(ca_crt) and os.path.exists(srv_crt) and os.path.exists(pub_ca)
    assert (os.stat(os.path.join(cdir, "ca.key")).st_mode & 0o777) == 0o600
    assert (os.stat(os.path.join(cdir, "server.key")).st_mode & 0o777) == 0o600
    assert open(ca_crt, "rb").read() == open(pub_ca, "rb").read()

    # OpenSSL strict verification + SAN check
    subprocess.run(["openssl", "verify", "-CAfile", ca_crt, srv_crt], check=True, capture_output=True)
    txt = subprocess.check_output(["openssl", "x509", "-in", srv_crt, "-noout", "-text"], text=True)
    for want in ("DNS:cctv-7d21.local", "DNS:localhost", "IP Address:192.168.1.114", "IP Address:192.168.4.1", "IP Address:127.0.0.1", "TLS Web Server Authentication"):
        assert want in txt, f"missing {want} in:\n{txt}"
    ca_before = open(ca_crt, "rb").read()
    srv_before = open(srv_crt, "rb").read()

    # 2. Re-run with same IP: leaf unchanged; change IP: CA unchanged, leaf refreshed with new IP!
    subprocess.run(CMD + ["--cert-dir", cdir, "--name", "cctv-7d21", "--ip", "192.168.1.114", "--gen-only"], check=True, capture_output=True)
    assert open(srv_crt, "rb").read() == srv_before, "leaf unexpectedly regenerated"
    subprocess.run(CMD + ["--cert-dir", cdir, "--name", "cctv-7d21", "--ip", "10.0.0.55", "--gen-only"], check=True, capture_output=True)
    assert open(ca_crt, "rb").read() == ca_before, "Root CA must stay persistent across IP change!"
    assert open(srv_crt, "rb").read() != srv_before, "leaf should regenerate on IP change"
    txt2 = subprocess.check_output(["openssl", "x509", "-in", srv_crt, "-noout", "-text"], text=True)
    assert "IP Address:10.0.0.55" in txt2
    subprocess.run(["openssl", "verify", "-CAfile", ca_crt, srv_crt], check=True, capture_output=True)
    print(f"  PASS [{LABEL}] ECDSA P-256 CA + SAN leaf cert verified by OpenSSL (including IP-change re-sign)")

    # 3. Live TLS multiplexer test (HTTPS -> HTTP backend, WSS /ws/* -> WS backend, GET /ca.crt)
    p_tls, p_http, p_ws = free_port(), free_port(), free_port()
    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", p_http), MockHttp)
    t_http = threading.Thread(target=httpd.serve_forever, daemon=True); t_http.start()
    ws_sock = socket.socket(); ws_sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    ws_sock.bind(("127.0.0.1", p_ws)); ws_sock.listen(4)
    ws_stop = threading.Event()
    t_ws = threading.Thread(target=run_mock_ws, args=(ws_sock, ws_stop), daemon=True); t_ws.start()

    proc = subprocess.Popen(CMD + [
        "--cert-dir", cdir, "--pub-ca", pub_ca,
        "--listen", f"127.0.0.1:{p_tls}",
        "--http-backend", f"127.0.0.1:{p_http}",
        "--ws-backend", f"127.0.0.1:{p_ws}",
        "--name", "cctv-7d21", "--ip", "10.0.0.55",
    ], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)

    try:
        # Wait for port ready
        for _ in range(50):
            try:
                with socket.create_connection(("127.0.0.1", p_tls), timeout=0.2):
                    break
            except OSError:
                time.sleep(0.1)

        # Strict TLS verification against our generated Root CA (checking SAN IP:127.0.0.1 and DNS:localhost!)
        ctx = ssl.create_default_context(cafile=ca_crt)
        ctx.check_hostname = True
        ctx.verify_mode = ssl.CERT_REQUIRED

        # 3a. HTTPS GET /api/status (strict IP SAN check)
        with socket.create_connection(("127.0.0.1", p_tls), timeout=3) as raw:
            with ctx.wrap_socket(raw, server_hostname="127.0.0.1") as ss:
                ss.sendall(b"GET /api/status HTTP/1.1\r\nHost: 127.0.0.1\r\nConnection: close\r\n\r\n")
                resp = b""
                while True:
                    ch = ss.recv(4096)
                    if not ch: break
                    resp += ch
        assert b"200 OK" in resp and b"HTTP_OK:/api/status:127.0.0.1" in resp, resp
        print(f"  PASS [{LABEL}] Strict HTTPS GET /api/status -> HTTP backend (verified IP SAN)")

        # 3b. HTTPS GET /ca.crt (strict DNS SAN check: localhost)
        with socket.create_connection(("127.0.0.1", p_tls), timeout=3) as raw:
            with ctx.wrap_socket(raw, server_hostname="localhost") as ss:
                ss.sendall(b"GET /ca.crt HTTP/1.1\r\nHost: localhost\r\nConnection: close\r\n\r\n")
                resp = b""
                while True:
                    ch = ss.recv(4096)
                    if not ch: break
                    resp += ch
        assert b"application/x-x509-ca-cert" in resp and ca_before in resp, resp[:200]
        print(f"  PASS [{LABEL}] Strict HTTPS GET /ca.crt returns exact Root CA PEM")

        # 3c. WSS /ws/video on SAME port -> WS backend (verified DNS SAN: cctv-7d21.local!)
        with socket.create_connection(("127.0.0.1", p_tls), timeout=3) as raw:
            with ctx.wrap_socket(raw, server_hostname="cctv-7d21.local") as ss:
                ss.sendall(b"GET /ws/video?stream=sd HTTP/1.1\r\nHost: cctv-7d21.local\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n\r\n")
                hdr = ss.recv(4096)
                assert b"101 Switching Protocols" in hdr, hdr
                ss.sendall(b"HELLO_WSS_FRAME")
                echo = ss.recv(4096)
                assert echo == b"WS_ECHO:HELLO_WSS_FRAME", echo
        print(f"  PASS [{LABEL}] Strict WSS /ws/video on same port -> WS backend (verified cctv-7d21.local SAN)")
    finally:
        proc.terminate()
        try:
            _, err = proc.communicate(timeout=3)
        except subprocess.TimeoutExpired:
            proc.kill()
            _, err = proc.communicate()
        ws_stop.set(); ws_sock.close(); httpd.shutdown()
        assert proc.returncode in (0, -15), f"cctv-tlsd exit {proc.returncode}:\n{err}"

print(f"== ALL TLSD TESTS PASSED ({LABEL}) ==")
