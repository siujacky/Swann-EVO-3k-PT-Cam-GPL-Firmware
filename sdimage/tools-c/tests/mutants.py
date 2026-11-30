#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""mutants.py - the tests must FAIL on broken variants (mutation testing).

usage: python3 -I mutants.py [NAME...]      (WSL; default: every mutant below; ~40-60 minutes)

Each mutant is one exact edit of cctv-wpa.c, fw_printenv.c or S99network (the edit must apply
exactly once, so a stale pattern is reported instead of silently "passing"), a test that must
now fail with at least one FAIL line, and what the bug would mean on the camera. cctv-wpa
mutants are built natively (gcc), fw_printenv mutants for ARM with the pinned zig (they run in
the stock tool's chroot under qemu like the real one) and natively with ASan/UBSan/LSan (the
same mutated source), S99network mutants run in the image's BusyBox ash with the shipped
cctv-wpa. Exit status 0 = every mutant was caught.
"""
import hashlib
import os
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.dirname(HERE)
NET = os.path.join(os.path.dirname(SRC), "overlay", "etc", "init.d", "S99network")
V07 = os.path.join(os.path.dirname(SRC), "release", "v0.7", "rootfs.sq")          # the released image
V07_S99NETWORK = "6fb99f56d98335be04aba9ad14b84c2a568c01cf75b81d7876df0e13a43fecf9"  # its S99network
ZIG = [os.path.join(os.environ.get("ZIG_VENV", os.path.expanduser("~/cctv-zig")), "bin", "python"), "-m", "ziglang", "cc"]
ZFLAGS = ("-target arm-linux-musleabihf -mcpu=cortex_a7 -Os -std=c11 -Wall -Wextra -Wshadow -Wformat=2 "
          "-fno-unwind-tables -fno-asynchronous-unwind-tables -ffunction-sections -fdata-sections "
          "-static -Wl,--gc-sections -s").split()

WPA, FWP, S99 = "cctv-wpa.c", "fw_printenv.c", "S99network"
MUTANTS = [
    # name, file, old, new, test (group/test names), what it would break
    ("wpa-no-timeout", WPA, "        if (w == 0) expired = 1;\n", "        if (w == 0) continue;\n", "timeout",
     "a hung wpa_supplicant hangs S99network for ever"),
    ("wpa-events-as-reply", WPA, "if (!is_event(reply, (size_t)got)) {", "if (1) {", "replies",
     "an event message taken as the STATUS reply"),
    ("wpa-fail-exit-0", WPA, "return done(failed ? EX_FAIL_REPLY : EX_REPLY);", "return done(EX_REPLY);", "fail_replies",
     "FAIL replies look like success"),
    ("wpa-socket-left", WPA, "    if (bound) {\n        unlink(me);", "    if (bound) {\n        (void)me;", "cleanup",
     "a socket file left in /var/run per call"),
    ("wpa-not-running-generic", WPA, "if (e == ENOENT || e == ECONNREFUSED || e == ENOTDIR) {", "if (0) {", "not_running",
     "a missing wpa_supplicant reported as a generic error (exit 5)"),
    ("wpa-args-glued", WPA, "        if (k > i) cmd[len++] = ' ';\n", "", "command_line",
     "commands with arguments sent wrong"),
    ("wpa-stale-not-replaced", WPA, "if (lstat(me, &st) == 0 && S_ISSOCK(st.st_mode) && unlink(me) == 0)", "if (0)",
     "cleanup", "after a SIGKILL, the next run with that pid fails"),
    ("wpa-removes-any-file", WPA, "S_ISSOCK(st.st_mode) && unlink(me) == 0", "unlink(me) == 0", "cleanup",
     "deletes whatever file is at its path"),
    ("fw-no-crc-check", FWP, "if (crc32(img + 4, (size_t)d.size - 4) != stored) {", "if (0) {", "documented",
     "a corrupt environment printed as if valid"),
    ("fw-crc-wrong-length", FWP, "crc32(img + 4, (size_t)d.size - 4)", "crc32(img + 4, (size_t)d.size - 8)", "smoke",
     "every valid environment rejected"),
    ("fw-no-permutation", FWP, "            names[nnames++] = a;\n", "            names[nnames++] = a;\n            options = 0;\n",
     "smoke", "'fw_printenv NAME -n' differs"),
    ("fw-n-prints-name", FWP, "        if (noheader) {                 /* puts(value)", "        if (0) {                 /* puts(value)",
     "smoke", "-n prints name=value"),
    ("fw-missing-exit-0", FWP, "            rc = -1;\n            continue;", "            continue;", "smoke",
     "a missing variable exits 0"),
    ("fw-stop-at-missing", FWP, "            rc = -1;\n            continue;", "            rc = -1;\n            break;", "smoke",
     "names after a missing one are not printed"),
    ("fw-always-line-buffered", FWP, "line_buffered = isatty(1);", "line_buffered = 1;", "buffering",
     "stdout/stderr order differs from the stock tool"),
    ("fw-glibc-style-buffer", FWP, "    out_flush();\n    write_all(1, p, n);\n}", "    out_flush();\n    memcpy(obuf, p, n);\n    olen = n;\n}",
     "buffering", "stdout/stderr order differs from the stock tool (pieces > 4096 B would even overflow)"),
    ("fw-no-eq-quirk", FWP, "    const char *eq = strchr(name, '=');\n    size_t n = eq", "    const char *eq = NULL;\n    size_t n = eq",
     "smoke", "'NAME=x' arguments differ from U-Boot's envmatch()"),
    ("fw-reads-past-end", FWP, "return z ? (long)(z - (data + pos)) : -2;", "return z ? (long)(z - (data + pos)) : (long)(data_len - pos);",
     "documented", "an unterminated entry printed with bytes past the area"),
    ("fw-opens-rdwr", FWP, "int fd = open(d->name, O_RDONLY | O_CLOEXEC);", "int fd = open(d->name, O_RDWR | O_CLOEXEC);",
     "readonly", "the environment device opened writable"),
    ("fw-comments-parsed", FWP, "if (line[0] != '#' && parse_line(line, &t) >= 3) {", "if (parse_line(line, &t) >= 3) {",
     "errors", "a commented-out line in fw_env.config used"),
    ("fw-leak-on-bad-crc", FWP, "        free(img);\n        return -1;\n    }\n    data =", "        return -1;\n    }\n    data =",
     "documented", "the 64 KiB buffer not freed on a bad CRC (LeakSanitizer in the native build)"),
    ("fw-any-chr-is-mtd", FWP, "if (ioctl(fd, MEMGETINFO, &mi) < 0) {", "mi.type = MTD_NORFLASH;\n        if (0) {",
     "errors", "any character device (/dev/zero ...) read as if it were the flash"),
    ("net-no-rekey-tolerance", S99, '    4WAY_HANDSHAKE|GROUP_HANDSHAKE) [ -n "$WPA_B" ] && [ "$WPA_B" = "$WPA_LINK" ] && return 0 ;;\n',
     "", "rekey", "a key renewal (PTK rekey) restarts Wi-Fi: an outage"),
    ("net-any-state-counts", S99, '    COMPLETED) [ -n "$WPA_B" ] && { WPA_LINK=$WPA_B; return 0; } ;;',
     '    *) [ -n "$WPA_B" ] && { WPA_LINK=$WPA_B; return 0; } ;;', "associated wait_link",
     "DHCP started before the keys are in place; wrong-password message wrong"),
    ("net-unanchored-fields", S99, 'case $WPA_ST in *"$NL$1="*) WPA_V=${WPA_ST#*"$NL$1="};',
     'case $WPA_ST in *"$1="*) WPA_V=${WPA_ST#*"$1="};', "associated", "an SSID can fake the state"),
    ("net-ap-counts-as-router", S99, '  wpa_field mode; [ "$WPA_V" = AP ] && { WPA_LINK=; return 1; }      # our own hotspot: no router\n',
     "", "associated", "our own hotspot taken for a router link"),
    ("net-zero-bssid", S99, '  [ "$WPA_V" = 00:00:00:00:00:00 ] && WPA_V=\n', "", "associated",
     "an all-zero bssid counts as joined"),
    ("net-ap-up-any-state", S99, '  wpa_field wpa_state; [ "$WPA_V" = COMPLETED ]\n}', "  true\n}", "ap_up",
     "the hotspot reported up before it is"),
    ("net-no-miss-tolerance", S99, '    4|5) if [ -n "$WPA_LINK" ] && [ -z "$WPA_MISS" ]; then',
     "    4|5) if false; then", "miss station", "one late STATUS reply restarts the IP setup of a working link"),
    ("net-miss-forgiven-forever", S99, '           WPA_MISS=1; log "no reply', '           log "no reply', "miss station",
     "a hung wpa_supplicant is never restarted"),
    ("net-down-forgiven", S99, '    4|5) if [ -n "$WPA_LINK" ]', '    3|4|5) if [ -n "$WPA_LINK" ]', "miss station",
     "a dead wpa_supplicant counted as joined once more"),
    ("net-link-kept-on-restart", S99, "  WPA_LINK=; WPA_MISS=          # a new wpa_supplicant has joined nothing yet\n", "",
     "try", "a new wpa_supplicant's first late reply counted as the old link: DHCP before the keys"),
    ("net-ip-restart-with-address", S99,
     '        has_ip || { log "associated but no address - restarting the IP setup"; ip_start; }',
     '        log "associated but no address - restarting the IP setup"; ip_start', "station",
     "two late replies restart the IP setup of a link that has its address"),
    ("net-no-fallback", S99, "elif command -v iwconfig >/dev/null 2>&1; then", "elif false; then", "no_tools",
     "an image built without tools-c never joins Wi-Fi (review finding 1)"),
    ("net-no-start-warning", S99, '      iwconfig) log "cctv-wpa missing', '      iwconfig) : "cctv-wpa missing', "start",
     "an image without cctv-wpa does not say so at boot"),
    ("net-v0.7-iwconfig", S99, None, None, "associated wait_link",
     "the v0.7 S99network (iwconfig, emulated from the same STATUS): ASSOCIATED or a key handshake "
     "counts as joined, and so does our own hotspot"),
]


def mutate(path, old, new, out):
    with open(path, encoding="utf-8") as f:
        text = f.read().replace("\r\n", "\n")
    n = text.count(old)
    if n != 1:
        raise SystemExit("mutant pattern found %d times in %s: %r" % (n, path, old[:60]))
    with open(out, "w", encoding="utf-8", newline="\n") as f:
        f.write(text.replace(old, new))


def main():
    names = sys.argv[1:]
    todo = [m for m in MUTANTS if not names or m[0] in names]
    w = tempfile.mkdtemp(prefix="tools-c-mutants.", dir=os.path.expanduser("~"))
    env = dict(os.environ, ZIG_GLOBAL_CACHE_DIR=os.path.join(w, "zig-cache"), ZIG_LOCAL_CACHE_DIR=os.path.join(w, "zig-local"))
    survivors = []
    try:
        for name, fname, old, new, test, meaning in todo:
            src = NET if fname == S99 else os.path.join(SRC, fname)
            mut = os.path.join(w, name + "." + fname)
            extra_env = []
            if old is None:             # the released v0.7 script, which ran iwconfig
                subprocess.run(["unsquashfs", "-q", "-no-xattrs", "-d", os.path.join(w, "v07"), V07, "etc/init.d/S99network"],
                               check=True, stdout=subprocess.DEVNULL)
                shutil.copy(os.path.join(w, "v07", "etc", "init.d", "S99network"), mut)
                with open(mut, "rb") as f:
                    got = hashlib.sha256(f.read()).hexdigest()
                if got != V07_S99NETWORK:
                    raise SystemExit("v0.7 S99network has sha256 %s, want %s" % (got, V07_S99NETWORK))
                extra_env = ["ALLOW_IWCONFIG=1"]
            else:
                mutate(src, old, new, mut)
            print("== %s (%s): %s" % (name, fname, meaning), flush=True)
            if fname == WPA:
                binp = os.path.join(w, name)
                subprocess.run(["gcc", "-std=c11", "-O1", "-g", "-fsanitize=address,undefined", "-o", binp, mut], check=True)
                cmd = ["unshare", "-rm", "bash", "-c", 'mount -t tmpfs -o mode=755 none "$(readlink -f /var/run)" && '
                       'exec python3 -I "$0" -k "$1" -- "$2"', os.path.join(HERE, "test_cctv_wpa.py"), test, binp]
            elif fname == FWP:
                binp = os.path.join(w, name)
                subprocess.run(ZIG + ZFLAGS + ["-o", binp, mut], check=True, env=env)
                cmd = ["env", "FW_PRINTENV=" + binp, "FW_PRINTENV_SRC=" + mut, "bash", os.path.join(HERE, "test_fw_printenv.sh"),
                       "-k", test]
            else:
                cmd = ["env", "S99NETWORK=" + mut] + extra_env + ["bash", os.path.join(HERE, "test_s99network.sh")] + test.split()
            p = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=1800)
            out = p.stdout.decode("utf-8", "replace")
            fails = [l.strip() for l in out.splitlines() if l.strip().startswith(("FAIL:", "FAIL "))]
            if p.returncode != 0 and fails:
                print("   killed: %s" % fails[0][:150])
            else:
                survivors.append(name)
                print("   SURVIVED (rc %d)\n%s" % (p.returncode, out[-1500:]))
    finally:
        shutil.rmtree(w, ignore_errors=True)
    print("== %d mutants, %d caught, survived: %s" % (len(todo), len(todo) - len(survivors), " ".join(survivors) or "none"))
    sys.exit(1 if survivors else 0)


if __name__ == "__main__":
    main()
