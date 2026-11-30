#!/usr/bin/python3 -I
"""hwsim_tests.py - radio tests inside the User-Mode Linux kernel (started by uml_init.py; see run_hwsim.sh).

Layout (10 mac80211_hwsim radios, one simulated medium):
  wlan0  the camera: the shipped ARM wpa_supplicant, started by the real S99network functions
         (wpa_start, ap_start, scan_networks, ...) under the camera's ARM BusyBox ash, MAC 94:ba:06:aa:7d:21
  netns "ap":  wlan1 + wlan3..wlan9, eight OpenSSL hostapd 2.12 access points (WPA2-PSK, WPA/WPA2 with a
               TKIP group key, WPA1-TKIP, open, hidden, WPA3-only, WPA2/WPA3 transition, a hostile SSID)
  netns "sta": wlan2, an OpenSSL wpa_supplicant 2.12 playing the phone that joins the setup hotspot
The radios of different namespaces still share the simulated air, so every ping and HTTP request
below crosses the radio link (encrypted with the keys our binary negotiated). Broadcasts from an
access point to the camera (its ARP request after it forgot the camera's MAC) are encrypted with
the group key: they show that the camera installed the current group key under the right index.
Sections (WPASECT): home, routers, connect, rekey, scan, wext, setup.
"""
import hashlib
import itertools
import json
import os
import re
import socket
import struct
import subprocess
import time

T = os.environ["WPAT"]
PEERS = os.environ["WPAPEERS"]
SECT = os.environ.get("WPASECT", "all") or "all"          # comma list of sections, or all
BIN, BBD, LOG = T + "/bin", T + "/bb", T + "/log"
PROBE = BIN + "/wpactl_probe"
CTRL, SOCK = "/var/run/wpa_supplicant", "/var/run/wpa_supplicant/wlan0"
CAM_MAC = "94:ba:06:aa:7d:21"
HOTSPOT = "CCTV-Setup-7D21"
results = []
counter = itertools.count()


def say(msg):
    print("HWSIM: " + msg, flush=True)


def check(name, cond, info=""):
    results.append((name, bool(cond)))
    say(("PASS " if cond else "FAIL ") + name + ("" if cond else "   -> " + str(info)[:700]))
    return cond


def run(cmd, timeout=90, ns=None, env=None):
    if ns:
        cmd = ["ip", "netns", "exec", ns] + cmd
    try:
        p = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=timeout, env=env)
        return p.returncode, p.stdout.decode("utf-8", "replace")
    except subprocess.TimeoutExpired as e:
        return -9, (e.stdout or b"").decode("utf-8", "replace") + "\n[timeout]"


def rd(path):
    try:
        with open(path, "rb") as f:
            return f.read().decode("utf-8", "replace")
    except OSError:
        return ""


# ------------------------------------------------------------------------------ helpers
def pbkdf2(passphrase, ssid):
    return hashlib.pbkdf2_hmac("sha1", passphrase.encode(), ssid, 4096, 32).hex()


def onvifd_wpa_conf(ssid_b, passphrase=None, psk=None):
    """wpa.conf exactly as onvifd's write_wpa_try() writes it (S99network adds ctrl_interface)"""
    shown = bytes(b if b >= 0x20 and b != 0x7f else 0x3f for b in ssid_b)
    s = b"#ssid=" + shown + b"\nnetwork={\n\tssid=" + ssid_b.hex().encode() + b"\n\tscan_ssid=1\n"
    if passphrase or psk:
        s += b"\tkey_mgmt=WPA-PSK\n\tpsk=" + (psk or pbkdf2(passphrase, ssid_b)).encode() + b"\n"
    else:
        s += b"\tkey_mgmt=NONE\n"
    return s + b"}\n"


S99LIB = T + "/s99lib.sh"
with open(T + "/S99network") as f:
    src = f.read()
with open(S99LIB, "w") as f:
    f.write(src.split('\ncase "$1" in\n')[0] + "\n")
ASH_ENV = dict(os.environ, PATH=T + "/stub:" + BIN + ":" + BBD + ":/usr/sbin:/usr/bin:/sbin:/bin")


def ash(script, timeout=120):
    """the real S99network functions, in the camera's BusyBox ash (ARM)"""
    return run([BBD + "/sh", "-c", ". %s\n%s" % (S99LIB, script)], timeout=timeout, env=ASH_ENV)


def probe(*cmds, ctrl_dir=CTRL, ifname="wlan0", ns=None, timeout_ms=1500):
    """onvifd's control-socket client (wpactl_min.c, ARM): one JSON object per command"""
    rc, out = run([PROBE, ctrl_dir, ifname, "/tmp", str(timeout_ms)] + list(cmds), ns=ns, timeout=60)
    res = []
    for l in out.splitlines():
        if l.startswith("{"):
            try:
                res.append(json.loads(l))
            except ValueError:
                pass
    return res


def status(**kw):
    r = probe("STATUS", **kw)
    if not r or r[0]["rc"] < 0:
        return {}, ""
    reply = r[0]["reply"]
    kv = dict(l.split("=", 1) for l in reply.splitlines() if "=" in l)
    kv["_parsed"] = r[0].get("parsed", {})
    return kv, reply


def wait_state(want="COMPLETED", secs=40, **kw):
    t0 = time.monotonic()
    st = {}
    while time.monotonic() - t0 < secs:
        st, _ = status(**kw)
        if st.get("wpa_state") == want:
            return st, time.monotonic() - t0
        time.sleep(1)
    return st, None


def ctrl(path, cmd, timeout=3):
    """plain control-socket request (hostapd / the peer wpa_supplicant)"""
    local = "/tmp/pyctrl-%d-%d" % (os.getpid(), next(counter))
    s = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
    try:
        s.bind(local)
        s.settimeout(timeout)
        s.connect(path)
        s.send(cmd.encode())
        while True:
            r = s.recv(65536).decode("utf-8", "replace")
            if not r.startswith("<"):
                return r
    except OSError as e:
        return "ERROR %s" % e
    finally:
        s.close()
        try:
            os.unlink(local)
        except OSError:
            pass


def cam_pids():
    """live processes named wpa_supplicant (what S99network's killall and onvifd look for)"""
    pids = []
    for d in os.listdir("/proc"):
        if d.isdigit():
            st = rd("/proc/%s/stat" % d)
            if st and st[st.index("(") + 1:st.rindex(")")] == "wpa_supplicant" and st[st.rindex(")") + 2] != "Z":
                pids.append(int(d))
    return pids


def nl80211_family():
    s = socket.socket(socket.AF_NETLINK, socket.SOCK_RAW, 16)          # NETLINK_GENERIC
    s.bind((0, 0))
    name = b"nl80211\0"
    attr = struct.pack("=HH", 4 + len(name), 2) + name + b"\0" * ((4 - len(name) % 4) % 4)
    body = struct.pack("=BBH", 3, 1, 0) + attr                          # CTRL_CMD_GETFAMILY
    s.send(struct.pack("=IHHII", 16 + len(body), 0x10, 1, 1, 0) + body)
    data = s.recv(65536)
    s.close()
    off = 20
    while off + 4 <= len(data):
        ln, typ = struct.unpack_from("=HH", data, off)
        if ln < 4:
            break
        if typ == 1:                                                    # CTRL_ATTR_FAMILY_ID
            return struct.unpack_from("=H", data, off + 4)[0]
        off += (ln + 3) & ~3
    raise RuntimeError("nl80211 family not found")


def move_phy(ifname, netns):
    """NL80211_CMD_SET_WIPHY_NETNS (49): NL80211_ATTR_WIPHY (1) + NL80211_ATTR_NETNS_FD (219)"""
    phy = int(rd("/sys/class/net/%s/phy80211/index" % ifname))
    fd = os.open("/run/netns/" + netns, os.O_RDONLY)
    fam = nl80211_family()
    s = socket.socket(socket.AF_NETLINK, socket.SOCK_RAW, 16)
    s.bind((0, 0))
    body = struct.pack("=BBH", 49, 0, 0) + struct.pack("=HHI", 8, 1, phy) + struct.pack("=HHI", 8, 219, fd)
    s.send(struct.pack("=IHHII", 16 + len(body), fam, 1 | 4, 2, 0) + body)
    data = s.recv(65536)
    s.close()
    os.close(fd)
    if struct.unpack_from("=H", data, 4)[0] == 2 and struct.unpack_from("=i", data, 16)[0] != 0:
        raise OSError(-struct.unpack_from("=i", data, 16)[0], "SET_WIPHY_NETNS " + ifname)


def ap_broadcast_probe(ifn, net, wait=3):
    """The access point on `ifn` forgets the camera's MAC and pings it (192.168.<net>.2). Its ARP
    request is a broadcast frame, encrypted with the current group key (plain on an open network):
    only a camera that has that group key installed under the key index the AP sends with answers."""
    run(["ip", "neigh", "flush", "dev", ifn], ns="ap")
    rc, out = run(["ping", "-c", "1", "-W", str(wait), "192.168.%d.2" % net], ns="ap", timeout=wait + 15)
    return rc == 0, out


FILTER = "/proc/sys/net/ipv4/conf/wlan0/drop_unicast_in_l2_multicast"


def lo_ok():
    """loopback up and usable (the vendor app's internal services live on 127.0.0.1)"""
    link = run(["ip", "-o", "link", "show", "lo"])[1]
    srv = socket.socket()
    try:
        srv.bind(("127.0.0.1", 0))
        srv.listen(1)
        c = socket.create_connection(srv.getsockname(), 2)
        c.close()
        return ",UP" in link and "LOWER_UP" in link, link.strip()
    except OSError as e:
        return False, "%s: %s" % (link.strip(), e)
    finally:
        srv.close()


# ------------------------------------------------------------------------------- setup
say("== setup: radios, namespaces, access points")
for i in range(10):
    if not os.path.exists("/sys/class/net/wlan%d" % i):
        check("10 simulated radios present", False, os.listdir("/sys/class/net"))
        raise SystemExit(1)
run(["ip", "link", "set", "wlan0", "address", CAM_MAC])
for ns in ("ap", "sta"):
    run(["ip", "netns", "add", ns])
for i in (1, 3, 4, 5, 6, 7, 8, 9):
    move_phy("wlan%d" % i, "ap")
move_phy("wlan2", "sta")
for ns in ("ap", "sta"):
    run(["ip", "link", "set", "lo", "up"], ns=ns)
check("radios moved: wlan0 here, 8 APs in netns ap, the phone in netns sta",
      os.path.exists("/sys/class/net/wlan0") and not os.path.exists("/sys/class/net/wlan1")
      and "wlan9" in run(["ip", "-br", "link"], ns="ap")[1] and "wlan2" in run(["ip", "-br", "link"], ns="sta")[1],
      run(["ip", "-br", "link"])[1])

HOME = "Café Net".encode()
APS = [  # iface, channel, ssid bytes, hostapd security lines, subnet
    ("wlan1", 6, HOME, "wpa=2\nwpa_key_mgmt=WPA-PSK\nrsn_pairwise=CCMP\nwpa_passphrase=correct horse battery\n", 50),
    ("wlan3", 1, b"OldRouter", "wpa=3\nwpa_key_mgmt=WPA-PSK\nwpa_pairwise=TKIP\nrsn_pairwise=CCMP\n"
                               "wpa_passphrase=old router pass\n", 51),
    ("wlan4", 11, b"Open Lounge", "", 52),
    ("wlan5", 6, b"Wpa3Only", "wpa=2\nwpa_key_mgmt=SAE\nrsn_pairwise=CCMP\nieee80211w=2\nsae_password=wpa3 only pass\n"
                              "sae_pwe=2\n", 53),
    ("wlan6", 6, b"MixedWPA3", "wpa=2\nwpa_key_mgmt=WPA-PSK SAE\nrsn_pairwise=CCMP\nieee80211w=1\n"
                               "wpa_passphrase=mixed mode pass\n", 54),
    ("wlan7", 6, b"HiddenNet", "ignore_broadcast_ssid=1\nwpa=2\nwpa_key_mgmt=WPA-PSK\nrsn_pairwise=CCMP\n"
                               "wpa_passphrase=hidden net pass\n", 55),
    ("wlan8", 1, b'<i>"x\\y\tz\xff</i>', "wpa=2\nwpa_key_mgmt=WPA-PSK\nrsn_pairwise=CCMP\nwpa_passphrase=hostile pass\n", 56),
    ("wlan9", 11, b"Wpa1Tkip", "wpa=1\nwpa_key_mgmt=WPA-PSK\nwpa_pairwise=TKIP\nwpa_passphrase=wpa one pass\n", 57),
]
os.makedirs("/run/hostapd", exist_ok=True)
confs = []
for ifn, ch, ssid, sec, net in APS:
    p = "%s/hostapd-%s.conf" % (T, ifn)
    with open(p, "w") as f:
        f.write("interface=%s\ndriver=nl80211\nctrl_interface=/run/hostapd\nhw_mode=g\nchannel=%d\n"
                "ieee80211n=1\nssid2=%s\nutf8_ssid=1\n%s" % (ifn, ch, ssid.hex(), sec))
    confs.append(p)
    run(["ip", "addr", "add", "192.168.%d.1/24" % net, "dev", ifn], ns="ap")
hlog = open(LOG + "/hostapd.log", "w")
hostapd = subprocess.Popen(["ip", "netns", "exec", "ap", "stdbuf", "-oL", PEERS + "/hostapd", "-t"] + confs,
                           stdout=hlog, stderr=subprocess.STDOUT)
up = []
for _ in range(60):
    up = [ifn for ifn, *_ in APS if "state=ENABLED" in ctrl("/run/hostapd/" + ifn, "STATUS")]
    if len(up) == len(APS):
        break
    time.sleep(1)
check("all 8 OpenSSL hostapd access points enabled", len(up) == len(APS), (up, rd(LOG + "/hostapd.log")[-600:]))
AP_MAC = {ifn: run(["cat", "/sys/class/net/%s/address" % ifn], ns="ap")[1].strip() for ifn, *_ in APS}
check("cctv-wpa (tools-c, ARM) present: S99network reads STATUS with it", os.access(BIN + "/cctv-wpa", os.X_OK))

home = T + "/wpa.conf"


def want(name):
    return SECT == "all" or name in SECT.split(",")


# ------------------------------------------------------------- 1. station: the home network
def section_home():
    say("== station: home network (WPA2-PSK, OpenSSL hostapd), started by S99network's wpa_start")
    rc, out = run([BIN + "/wpa_supplicant", "-v"])
    check("the shipped ARM binary runs here (binfmt_misc + qemu-arm): v2.12", "wpa_supplicant v2.12" in out, out)
    with open(home, "wb") as f:
        f.write(onvifd_wpa_conf(HOME, "correct horse battery"))
    rc, out = ash("wpa_start %s" % home)
    st, dt = wait_state()
    check("COMPLETED (4-way handshake: our internal crypto vs OpenSSL)", dt is not None, st)
    if dt is not None:
        say("   associated after %.1f s" % dt)
    check("STATUS: ssid = 'Café Net' bytes (onvifd parser), bssid = the AP, freq 2437",
          st.get("_parsed", {}).get("ssid_hex") == HOME.hex() and st.get("bssid") == AP_MAC["wlan1"]
          and st.get("_parsed", {}).get("freq") == 2437, st)
    check("STATUS: WPA2-PSK, CCMP pairwise + group", st.get("key_mgmt") == "WPA2-PSK" and st.get("pairwise_cipher") == "CCMP"
          and st.get("group_cipher") == "CCMP", st)
    sta = ctrl("/run/hostapd/wlan1", "STA " + CAM_MAC)
    check("hostapd: the camera is associated and AUTHORIZED", "[AUTHORIZED]" in sta, sta)
    pids = cam_pids()
    check("exactly one process named wpa_supplicant (S99network killall / onvifd / bindlocal.so)", len(pids) == 1, pids)
    check("its command line contains 'wpa_supplicant'", pids and b"wpa_supplicant" in open("/proc/%d/cmdline" % pids[0], "rb").read())
    r = probe("SIGNAL_POLL")
    sp = r[0] if r else {}
    check("SIGNAL_POLL: onvifd's parser gets RSSI and link speed", sp.get("parsed", {}).get("rc") == 0
          and -100 < sp["parsed"]["rssi"] < 0 and sp["parsed"]["linkspeed"] > 0, sp)
    rc, out = ash("associated && echo ASSOC || echo NOTASSOC; cctv-wpa -i wlan0 STATUS")
    check("S99network associated(): yes (cctv-wpa STATUS: wpa_state=COMPLETED + bssid)", "ASSOC" in out.split(), out[-400:])
    rc, out = ash("ifconfig wlan0 192.168.50.2 netmask 255.255.255.0 up; echo 192.168.50.1 > /tmp/gateway; "
                  "has_ip && echo HASIP; ping_router; cat /tmp/net_ping")
    check("S99network has_ip + ping_router over the encrypted link (router answers)",
          "HASIP" in out and re.search(r"last_ms=[0-9.]+ sent=1 lost=0", out), out[-300:])
    # build_wpa.sh's one source change: 2.12's new default (the "hole 196" filter on every network)
    # goes back to 2.11's, so the camera's IP stack behaves as with the stock binary
    check("drop_unicast_in_l2_multicast stays 0 on wlan0 after joining (2.11 behaviour: build_wpa.sh's source change)",
          rd(FILTER).strip() == "0", rd(FILTER))
    ok, out = ap_broadcast_probe("wlan1", 50)
    check("the router's broadcast reaches the camera (ARP request in a group-key frame, then ping)", ok, out[-200:])
    old = cam_pids()
    rc, out = ash("wpa_start %s" % home)                       # S99network's reconnect / router_lost path
    st, dt = wait_state()
    new = cam_pids()
    check("wpa_start again: old daemon stopped, new one associated", dt is not None and len(new) == 1 and new != old,
          (old, new, st))
    # the filter is still there for a network block that asks for it (and wpa_supplicant clears it on exit)
    with open(T + "/t.conf", "wb") as f:
        f.write(onvifd_wpa_conf(HOME, "correct horse battery").replace(
            b"\tscan_ssid=1\n", b"\tscan_ssid=1\n\tdrop_unicast_ip_in_l2_multicast=1\n"))
    ash("wpa_start %s/t.conf" % T)
    st, dt = wait_state()
    on = rd(FILTER).strip()
    ash("killall wpa_supplicant; sleep 2")
    off = rd(FILTER).strip()
    check("drop_unicast_ip_in_l2_multicast=1 in the network block: filter on (1); cleared (0) when wpa_supplicant stops",
          dt is not None and on == "1" and off == "0", (st.get("wpa_state"), on, off))


# ---------------------------------------------------------------- 2. other home networks
def section_routers():
    say("== station: other router types")
    for ssid, pw, want_km, want_pw, want_gr, ifn, net in [
        (b"OldRouter", "old router pass", "WPA2-PSK", "CCMP", "TKIP", "wlan3", 51),
        (b"Wpa1Tkip", "wpa one pass", "WPA-PSK", "TKIP", "TKIP", "wlan9", 57),
        (b"MixedWPA3", "mixed mode pass", "WPA2-PSK", "CCMP", "CCMP", "wlan6", 54),
        (b"HiddenNet", "hidden net pass", "WPA2-PSK", "CCMP", "CCMP", "wlan7", 55),
        (b"Open Lounge", None, "NONE", "NONE", "NONE", "wlan4", 52),
    ]:
        with open(T + "/t.conf", "wb") as f:
            f.write(onvifd_wpa_conf(ssid, pw))
        ash("wpa_start %s/t.conf" % T)
        st, dt = wait_state()
        name = ssid.decode()
        check("%s: COMPLETED, %s %s/%s, bssid %s" % (name, want_km, want_pw, want_gr, AP_MAC[ifn]),
              dt is not None and st.get("key_mgmt") == want_km and st.get("pairwise_cipher") == want_pw
              and st.get("group_cipher") == want_gr and st.get("bssid") == AP_MAC[ifn], st)
        rc, out = ash("ifconfig wlan0 192.168.%d.2 netmask 255.255.255.0 up; ping -c 2 -W 3 192.168.%d.1 >/dev/null "
                      "&& echo PINGOK" % (net, net))
        check("%s: data path (ping the router)" % name, "PINGOK" in out, out[-200:])
        ok, out = ap_broadcast_probe(ifn, net)
        check("%s: the router's broadcast reaches the camera (%s group key from the handshake)"
              % (name, want_gr if pw else "no"), ok, out[-200:])

    with open(T + "/t.conf", "wb") as f:
        f.write(onvifd_wpa_conf(HOME, "wrong password!"))
    ash("wpa_start %s/t.conf" % T)
    st, dt = wait_state(secs=25)
    check("wrong password: never COMPLETED (S99network then reports 'Could not join')", dt is None, st)
    check("hostapd saw a PSK mismatch from the camera", "AP-STA-POSSIBLE-PSK-MISMATCH " + CAM_MAC in rd(LOG + "/hostapd.log"),
          rd(LOG + "/hostapd.log")[-400:])
    with open(T + "/t.conf", "wb") as f:
        f.write(onvifd_wpa_conf(b"Wpa3Only", "wpa3 only pass"))
    ash("wpa_start %s/t.conf" % T)
    st, dt = wait_state(secs=20)
    check("WPA3-only network: not joined (SAE not compiled in; README: WPA3-only unsupported)", dt is None, st)


# ------------------------------------------- 2b. the driver-SME CONNECT path (the RTL8188FU's)
def section_connect():
    say("== station: NL80211_CMD_CONNECT (driver SME), the path the RTL8188FU driver takes")
    ash("killall wpa_supplicant; sleep 1; ifconfig wlan0 up")
    with open("/tmp/wpa.conf", "wb") as f:                     # what S99network's wpa_start writes
        f.write(b"ctrl_interface=/var/run/wpa_supplicant\n" + onvifd_wpa_conf(HOME, "correct horse battery"))
    os.chmod("/tmp/wpa.conf", 0o600)
    if os.path.exists("/tmp/connect.log"):
        os.unlink("/tmp/connect.log")
    # the camera's driver has connect() but no auth()/assoc(): wpa_supplicant must use CONNECT there;
    # mac80211 offers both, force_connect_cmd=1 makes our binary take the CONNECT path here too
    rc, out = run([BIN + "/wpa_supplicant", "-B", "-D", "nl80211", "-i", "wlan0", "-c", "/tmp/wpa.conf",
                   "-p", "force_connect_cmd=1", "-dd", "-t", "-f", "/tmp/connect.log"])
    st, dt = wait_state()
    lg = rd("/tmp/connect.log")
    check("CONNECT path: COMPLETED, WPA2-PSK (S99network's arguments + -p force_connect_cmd=1)",
          rc == 0 and dt is not None and st.get("key_mgmt") == "WPA2-PSK", (rc, out[-200:], st))
    check("CONNECT path: the debug log shows 'nl80211: Connect', not 'nl80211: Associate'",
          "nl80211: Connect (ifindex=" in lg and "nl80211: Associate (ifindex=" not in lg, lg[-400:])
    psk = pbkdf2("correct horse battery", HOME)
    spaced = " ".join(psk[i:i + 2] for i in range(0, 64, 2))
    check("-dd -f debug file written; the PSK is not in it (no -K)", len(lg) > 2000 and psk not in lg
          and spaced not in lg and "[REMOVED]" in lg, len(lg))
    rc, out = ash("ifconfig wlan0 192.168.50.2 netmask 255.255.255.0 up; ping -c 2 -W 3 192.168.50.1 >/dev/null "
                  "&& echo PINGOK")
    check("CONNECT path: data path (ping the router)", "PINGOK" in out, out[-200:])
    ash("killall wpa_supplicant; sleep 1")


# ------------------------------------- 2c. key renewal: routers renew the group and pairwise keys
# Real routers renew the group key periodically (hostapd's default: daily, every 10 minutes with a
# TKIP group key; many home routers: hourly), some the pairwise key too. A renewal is the only time
# the camera runs the group key handshake (RSN or WPA1 format) and installs a group key under the
# second key index; none of the joins above does either. iface, SSID, passphrase, subnet, group
# renewal s, pairwise renewal s (0: none), observation window s, timers restored afterwards,
# group cipher, hostapd's name for the protocol
REKEY = [
    ("wlan1", HOME, "correct horse battery", 50, 5, 15, 40, (86400, 0), "CCMP", "RSN"),
    ("wlan3", b"OldRouter", "old router pass", 51, 4, 0, 16, (600, 0), "TKIP", "RSN"),
    ("wlan9", b"Wpa1Tkip", "wpa one pass", 57, 4, 0, 16, (600, 0), "TKIP", "WPA"),
]


def hostapd_timers(ifn, group, ptk):
    """DISABLE, SET, ENABLE: hostapd builds this access point's authenticator again with the new
    renewal timers (the other access points keep running)"""
    hp = "/run/hostapd/" + ifn
    r = [ctrl(hp, c).strip() for c in ("DISABLE", "SET wpa_group_rekey %d" % group, "SET wpa_ptk_rekey %d" % ptk,
                                       "ENABLE")]
    for _ in range(30):
        if "state=ENABLED" in ctrl(hp, "STATUS"):
            return r == ["OK"] * 4, r
        time.sleep(1)
    return False, r


def section_rekey():
    say("== key renewal: the routers renew the group key (the home router the pairwise key too); the camera stays joined")
    for ifn, ssid, pw, net, g_s, p_s, win, restore, gcipher, proto in REKEY:
        name = ssid.decode()
        ok, r = hostapd_timers(ifn, g_s, p_s)
        check("%s: router renews the group key every %d s%s" % (name, g_s, ", the pairwise key every %d s" % p_s
                                                                 if p_s else ""), ok, r)
        try:
            with open(T + "/t.conf", "wb") as f:
                f.write(onvifd_wpa_conf(ssid, pw))
            ash("wpa_start %s/t.conf" % T)
            st, dt = wait_state()
            check("%s: COMPLETED, %s group key" % (name, gcipher), dt is not None and st.get("group_cipher") == gcipher, st)
            ash("ifconfig wlan0 192.168.%d.2 netmask 255.255.255.0 up" % net)
            mark = len(rd(LOG + "/hostapd.log"))
            # S99network's view meanwhile, polled like its station loop does: one shell, so associated()
            # keeps its state (WPA_LINK) from poll to poll; a renewal must never read as "not joined"
            loop = subprocess.Popen(
                [BBD + "/sh", "-c", ". %s\nt0=$(date +%%s)\nwhile [ $(( $(date +%%s) - t0 )) -lt %d ]; do\n"
                 "  if associated; then echo 'POLL ok'; else wpa_field wpa_state; echo \"POLL no $WPA_V\"; fi\n"
                 "  sleep 1\ndone\n" % (S99LIB, win)],
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env=ASH_ENV)
            # and the router's broadcasts, all along. The probe waits 1 s, less than one renewal
            # interval: with a longer wait the router's ARP retry after the next renewal could be
            # answered and hide a group key that went in under the wrong index
            probes = []
            t0 = time.monotonic()
            while time.monotonic() - t0 < win:
                probes.append(ap_broadcast_probe(ifn, net, wait=1)[0])
                time.sleep(1)
            try:
                out = loop.communicate(timeout=90)[0].decode("utf-8", "replace")
            except subprocess.TimeoutExpired:
                loop.kill()
                out = loop.communicate()[0].decode("utf-8", "replace") + "\n[timeout]"
            lg = rd(LOG + "/hostapd.log")[mark:]
            rc, pout = ash("ping -c 2 -W 3 192.168.%d.1 >/dev/null && echo PINGOK" % net)
            n_g = lg.count("STA %s WPA: group key handshake completed (%s)" % (CAM_MAC, proto))
            n_p = lg.count("STA %s WPA: pairwise key handshake completed (%s)" % (CAM_MAC, proto))
            drops = [l for l in lg.splitlines() if CAM_MAC in l and ("AP-STA-DISCONNECTED" in l or "handshake failed" in l
                                                                    or "Retry limit" in l)]
            polls = re.findall(r"^POLL (.*)$", out, re.M)
            say("   %s, %d s: %d group key renewals, %d pairwise renewals, %d drops; S99network polls %d (not joined %d);"
                " broadcasts answered %d/%d" % (name, win, n_g, n_p, len(drops), len(polls),
                                                len([p for p in polls if p != "ok"]), sum(probes), len(probes)))
            want_g = win // g_s - 2
            check("%s: the camera completed every group key renewal (%d, want >= %d; hostapd: group key handshake "
                  "completed (%s))" % (name, n_g, want_g, proto), n_g >= want_g, lg[-700:])
            if p_s:
                want_p = win // p_s - 1
                check("%s: ... and the pairwise key renewals (4-way handshake again: %d, want >= %d)" % (name, n_p, want_p),
                      n_p >= want_p, lg[-700:])
            check("%s: the router never dropped the camera (no disconnect, failed handshake or retry limit)" % name,
                  not drops, drops[:6])
            # (the minimum counts only show that both loops really ran: one poll takes about 2 s
            #  here, one broadcast probe about 1.5 s)
            check("%s: S99network associated() said joined at every poll (%d polls)" % (name, len(polls)),
                  len(polls) >= win // 5 and all(p == "ok" for p in polls), polls)
            check("%s: the router's broadcasts reached the camera across the group key changes (%d/%d)"
                  % (name, sum(probes), len(probes)), len(probes) >= win // 4 and all(probes), probes)
            check("%s: unicast after the renewals (the camera pings the router)" % name, "PINGOK" in pout, pout[-200:])
        finally:
            ok, r = hostapd_timers(ifn, *restore)
            check("%s: router back to its usual timers (group %d s)" % (name, restore[0]), ok, r)


# --------------------------------------------------- 3. scan results through onvifd's parser
def section_scan():
    say("== scan: SCAN / SCAN_RESULTS as onvifd's scan_service() does it")
    with open(home, "wb") as f:
        f.write(onvifd_wpa_conf(HOME, "correct horse battery"))
    ash("wpa_start %s" % home)
    wait_state()
    r = probe("SCAN")
    t0 = time.monotonic()
    check("SCAN -> OK", r and r[0].get("reply") == "OK\n", r)
    res, n_seen, t_all = {}, 0, None
    while time.monotonic() - t0 < 30:                        # how long a full scan takes here
        time.sleep(0.5)
        r = probe("SCAN_RESULTS")
        res = r[0] if r else {}
        n_seen = len(res.get("parsed", []))
        if n_seen >= 7:
            t_all = time.monotonic() - t0
            break
    say("   scan: %d networks listed after %s s (onvifd reads the list 4 s after SCAN)"
        % (n_seen, "%.1f" % t_all if t_all else ">30"))
    check("full scan within onvifd's 4 s window (here: UML + qemu, 2.4 GHz + a few 5 GHz channels)",
          t_all is not None and t_all <= 4.0, t_all)
    raw = res.get("reply", "")
    with open(LOG + "/scan_results.txt", "w") as f:
        f.write(raw)
    check("SCAN_RESULTS: header line + one tab-separated line per BSS",
          raw.startswith("bssid / frequency / signal level / flags / ssid\n")
          and all(len(l.split("\t")) == 5 for l in raw.splitlines()[1:]), raw[:600])
    flags = {}
    for l in raw.splitlines()[1:]:
        b, fr, sig, fl, ss = l.split("\t")
        flags[b] = (int(fr), int(sig), fl, ss)
    for ifn, ch, ssid, sec, net in APS:
        say("   %-6s %-22r %s" % (ifn, ssid, flags.get(AP_MAC[ifn], ("-", "-", "(not listed)", ""))[2]))
    got = {bytes.fromhex(a["ssid_hex"]): a for a in res.get("parsed", [])}
    want = {  # ssid -> (security, sae_only) as onvifd classifies the flags of THIS build
        HOME: (1, 0), b"OldRouter": (1, 0), b"Open Lounge": (0, 0), b"MixedWPA3": (1, 0),
        b'<i>"x\\y\tz\xff</i>': (1, 0), b"Wpa1Tkip": (1, 0),
    }
    for s, (sec, sae) in want.items():
        a = got.get(s)
        check("parsed: %r security=%d" % (s, sec), a and a["security"] == sec and a["sae_only"] == sae, a)
    check("parsed: hidden network not listed (no SSID in its beacons)", b"HiddenNet" not in got and b"" not in got, list(got))
    a3 = got.get(b"Wpa3Only")
    check("parsed: WPA3-only network listed (flags without SAE in this build: onvifd cannot mark it wpa3_only)",
          a3 is not None, (a3, flags.get(AP_MAC["wlan5"])))
    h = got.get(b'<i>"x\\y\tz\xff</i>', {})
    check("hostile SSID JSON-escaped as onvifd serves it (no raw < > &, tab and 0xff escaped)",
          h.get("ssid_literal") == '"\\u003ci\\u003e\\"x\\\\y\\u0009z\\u00ff\\u003c/i\\u003e"', h.get("ssid_literal"))
    for ifn, ch, ssid, sec, net in APS:
        if ssid in got:
            check("parsed: %r on %d MHz, bssid %s" % (ssid, 2407 + 5 * ch, AP_MAC[ifn]),
                  got[ssid]["freq"] == 2407 + 5 * ch and got[ssid]["bssid"] == AP_MAC[ifn], got[ssid])


# ------------------------------------------------- 4. wext fallback (same source + config)
def section_wext():
    say("== wext: S99network's fallback `-D wext` (native x86-64 build of the same source + config)")
    ash("killall wpa_supplicant; sleep 1; ifconfig wlan0 up")
    with open("/tmp/wpa.conf", "wb") as f:                     # what S99network's wpa_start writes
        f.write(b"ctrl_interface=/var/run/wpa_supplicant\n" + onvifd_wpa_conf(HOME, "correct horse battery"))
    os.chmod("/tmp/wpa.conf", 0o600)
    os.makedirs(T + "/native", exist_ok=True)
    nat = T + "/native/wpa_supplicant"                         # same process name as on the camera
    subprocess.run(["cp", T + "/wpa_supplicant.native", nat], check=True)
    rc, out = run([nat, "-B", "-D", "wext", "-i", "wlan0", "-c", "/tmp/wpa.conf"])
    st, dt = wait_state()
    check("-D wext: COMPLETED with the home network", rc == 0 and dt is not None and st.get("key_mgmt") == "WPA2-PSK", (rc, out, st))
    rc, out = ash("ifconfig wlan0 192.168.50.2 netmask 255.255.255.0 up; ping -c 2 -W 3 192.168.50.1 >/dev/null && echo PINGOK")
    check("-D wext: data path", "PINGOK" in out, out[-200:])
    ash("killall wpa_supplicant; sleep 1")


# -------------------------- 5. setup mode end to end: pre-scan, onvifd, hotspot, the phone
def section_setup():
    global onvifd, phone
    say("== setup mode: S99network scan_networks + onvifd + ap_start, a phone joins the hotspot")
    for d in ("/mnt/persist/cctv", "/mnt/config", "/var/log/main", "/var/log/onvifd", T + "/ostub"):
        os.makedirs(d, exist_ok=True)
    with open("/mnt/config/swann_config.dat", "w") as f:
        f.write('{"Motion Tracking":0,"Highlight Detection":1,"Live Video Quality":2}')
    for c in ("reboot", "killall", "busybox"):                 # as onvifd's own integration test
        with open(T + "/ostub/" + c, "w") as f:
            f.write('#!/bin/sh\necho "[fake] %s $*" >&2\nexit 0\n' % c)
        os.chmod(T + "/ostub/" + c, 0o755)
    with open("/tmp/net_mode", "w") as f:
        f.write("setup\n")
    olog = open(LOG + "/onvifd.log", "w")
    onvifd = subprocess.Popen([BIN + "/onvifd", "80"], stdout=olog, stderr=subprocess.STDOUT,
                              env=dict(os.environ, ONVIF_IFACE="wlan0", PATH=T + "/ostub:/usr/bin:/bin"))
    ok = False
    for i in range(120):                                       # onvifd's HTTP socket: LISTEN on :80
        if any(l.split()[1].endswith(":0050") and l.split()[3] == "0A" for l in rd("/proc/net/tcp").splitlines()[1:]):
            ok = True
            break
        time.sleep(1)
    check("onvifd (ARM) runs and listens on :80", ok, rd(LOG + "/onvifd.log")[-300:])
    reply = b""
    try:                                                       # setup mode: onvifd is a captive portal
        c = socket.create_connection(("127.0.0.1", 80), 10)
        c.sendall(b"GET /api/status HTTP/1.1\r\nHost: 127.0.0.1\r\nConnection: close\r\n\r\n")
        c.settimeout(10)
        while len(reply) < 4096:
            d = c.recv(4096)
            if not d:
                break
            reply += d
        c.close()
    except OSError as e:
        reply = str(e).encode()
    check("onvifd in setup mode redirects other hosts to http://192.168.4.1/setup (captive portal)",
          reply.startswith(b"HTTP/1.1 302") and b"Location: http://192.168.4.1/setup\r\n" in reply, reply[:200])
    rc, out = ash("scan_networks; state setup; stop_all; ap_start; cat /tmp/net.log", timeout=200)
    check("onvifd ran the pre-scan against the scan-only daemon (/tmp/scan_done)", os.path.exists("/tmp/scan_done"),
          rd(LOG + "/onvifd.log")[-500:])
    m = re.search(r"Wi-Fi scan: (\d+) networks", rd(LOG + "/onvifd.log"))
    check("onvifd logged the scan (>= 6 networks)", m and int(m.group(1)) >= 6, rd(LOG + "/onvifd.log")[-500:])
    check("ap_start's ap_up() saw the hotspot on the air (log: mode=AP wpa_state=COMPLETED)",
          'setup hotspot "%s" mode=AP wpa_state=COMPLETED' % HOTSPOT in rd("/tmp/net.log"), rd("/tmp/net.log")[-400:])
    rc, out = ash("associated && echo ASSOC || echo NOTASSOC")
    check("S99network associated() is false on our own hotspot (mode=AP: no router)", "NOTASSOC" in out.split(), out[-200:])
    rc, ao = ash("ap_alive && echo ALIVE || echo DEAD")
    check("ap_alive: pid file names the running hotspot daemon", "ALIVE" in ao and len(cam_pids()) == 1, (ao, cam_pids()))
    st, _ = status()
    check("camera STATUS in AP mode: mode=AP, ssid %s, freq 2437" % HOTSPOT,
          st.get("mode") == "AP" and st.get("ssid") == HOTSPOT and st.get("freq") == "2437", st)
    os.makedirs("/run/wpa_peer", exist_ok=True)
    with open(T + "/phone.conf", "w") as f:
        f.write('ctrl_interface=/run/wpa_peer\nnetwork={\n\tssid="%s"\n\tkey_mgmt=NONE\n}\n' % HOTSPOT)
    plog = open(LOG + "/phone.log", "w")
    os.makedirs(T + "/phone", exist_ok=True)                   # not named wpa_supplicant: S99network's killall
    subprocess.run(["cp", PEERS + "/wpa_supplicant", T + "/phone/wpa_peer"], check=True)   # must not hit it
    phone = subprocess.Popen(["ip", "netns", "exec", "sta", "stdbuf", "-oL", T + "/phone/wpa_peer", "-t", "-D", "nl80211",
                              "-i", "wlan2",
                              "-c", T + "/phone.conf"], stdout=plog, stderr=subprocess.STDOUT)
    pst, dt = wait_state(ctrl_dir="/run/wpa_peer", ifname="wlan2", secs=40)
    check("the phone (OpenSSL wpa_supplicant) joined the open hotspot", dt is not None and pst.get("ssid") == HOTSPOT
          and pst.get("key_mgmt") == "NONE" and pst.get("freq") == "2437", pst)
    r = probe("SCAN_RESULTS", ctrl_dir="/run/wpa_peer", ifname="wlan2")
    seen = [a for a in (r[0].get("parsed", []) if r else []) if bytes.fromhex(a["ssid_hex"]) == HOTSPOT.encode()]
    check("the phone's scan shows the hotspot: open, 2437 MHz, the camera's MAC",
          seen and seen[0]["security"] == 0 and seen[0]["freq"] == 2437 and seen[0]["bssid"] == CAM_MAC, seen)
    run(["ip", "addr", "add", "192.168.4.2/24", "dev", "wlan2"], ns="sta")
    rc, out = run(["ping", "-c", "2", "-W", "3", "192.168.4.1"], ns="sta")
    check("the phone pings the camera (192.168.4.1) over the hotspot", rc == 0, out[-200:])
    rc, out = run(["python3", "-I", "-c", "import urllib.request;print(urllib.request.urlopen("
                   "'http://192.168.4.1/api/setup/info',timeout=10).read().decode())"], ns="sta", timeout=30)
    try:
        info = json.loads(out)
    except ValueError:
        info = {}
    names = [a.get("ssid") for a in info.get("aps", [])]
    check("the phone gets /api/setup/info over the hotspot: setup_ssid + the pre-scanned networks",
          info.get("setup_ssid") == HOTSPOT and "Café Net" in names and "OldRouter" in names and "Open Lounge" in names,
          out[:500])
    rc, out = ash("ap_stop; sleep 2; ap_alive && echo ALIVE || echo DEAD")
    check("ap_stop: hotspot daemon gone, socket removed", "DEAD" in out and not cam_pids() and not os.path.exists(SOCK),
          (out[-100:], cam_pids()))
    pst, dt = wait_state("DISCONNECTED", secs=30, ctrl_dir="/run/wpa_peer", ifname="wlan2")
    check("the phone lost the hotspot", pst.get("wpa_state") != "COMPLETED", pst)


onvifd = phone = None
SECTIONS = ("home", "routers", "connect", "rekey", "scan", "wext", "setup")
unknown = [s for s in SECT.split(",") if SECT != "all" and s not in SECTIONS]
check("sections to run exist (%s)" % SECT, not unknown, unknown)
ok, info = lo_ok()
check("loopback up before the tests", ok, info)
for name in SECTIONS:
    if want(name):
        globals()["section_" + name]()
        ok, info = lo_ok()
        check("loopback still up after section %s (127.0.0.1 is where the vendor app's services live)" % name, ok, info)
for p in (phone, onvifd, hostapd):
    if p:
        p.terminate()
bad = [n for n, ok in results if not ok]
say("%d/%d passed" % (len(results) - len(bad), len(results)))
raise SystemExit(1 if bad else 0)
