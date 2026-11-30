"""Report a BusyBox binary's version, compiled-in applets and shadow-password support.

usage: python -I busybox_info.py <path/to/busybox>
"""
import re
import sys

data = open(sys.argv[1], "rb").read()
ver = re.search(rb"BusyBox v[0-9][^\x00\n]*", data)
print("version :", ver.group().decode() if ver else "?")

# Applet names are stored as one NUL-separated, alphabetically sorted list
# (applet_names[] in applets.h). Find the longest run of short applet-like names.
best = []
for m in re.finditer(rb"(?:[a-z0-9\[][a-z0-9_.\[\-]{0,24}\x00){40,}", data):
    names = m.group().rstrip(b"\x00").split(b"\x00")
    if names == sorted(names) and len(names) > len(best):
        best = names
applets = [n.decode() for n in best]
print(f"applets : {len(applets)}")
print("  " + " ".join(applets))

NET = ["telnetd", "httpd", "ftpd", "tftpd", "nc", "netcat", "inetd", "dropbear", "sshd", "udhcpd",
       "dnsd", "fakeidentd", "ntpd", "httpd", "nc_bloaty", "socat"]
print("network servers / shells compiled in:", [a for a in NET if a in applets] or "none")
print("shadow support   :", "YES" if b"/etc/shadow" in data else "no",
      "(getspnam import present)" if b"getspnam" in data else "")
print("/etc/securetty   :", "referenced" if b"/etc/securetty" in data else "not referenced (root may log in on any tty)")
