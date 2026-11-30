"""Boot the cctv-sd image from the SD card through U-Boot over UART - RAM only.

usage:
  python -I sd_boot.py catch                 # power-cycle the camera now: stops it in U-Boot
  python -I sd_boot.py waitcard --secs 1800  # poll (read-only) until the SD card is inserted
  python -I sd_boot.py load                  # SD -> RAM: zImage + rootfs.sq, RAM-only boot env
  python -I sd_boot.py boot [--secs 150]     # start the kernel, record the console to a log
  python -I sd_boot.py sh "cmd" ["cmd" ...]  # run commands in the Linux serial root shell

Nothing is ever saved: there is no saveenv anywhere, and the kernel gets
mtdparts=...ro so Linux cannot write the SPI flash. Power-cycling the camera
without stopping U-Boot boots the stock firmware again.
"""
import argparse
import hashlib
import os
import re
import sys
import time
import uuid

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))  # our own tools dir
from uboot_cmd import PROMPT, at_prompt, open_port, resync, run  # noqa: E402

LOG_DIR = r"C:\cctv-1\sdimage\logs"
MTDPARTS_RO = ("sfc:192K(boot)ro,64K(bootargs)ro,3M(kernel)ro,2M(rootfs)ro,"
               "3968K(app)ro,1536K(swann)ro,5M(data)ro,384K(config)ro")
INTERESTING = re.compile(r"Linux version|\[sd\]|Kernel panic|Oops|Unable to|segfault|"
                         r"rtsp|RTSP|wlan0|udhcpc|Mount|mount|error|fail|Please press Enter",
                         re.I)


def step(s, cmd, expect, timeout=30):
    out = run(s, cmd, timeout=timeout)
    text = out.decode("utf-8", "replace")
    if not at_prompt(out) or not re.search(expect, text):
        sys.exit(f"STOP after `{cmd}` - unexpected output, nothing further sent:\n{text.strip()[-400:]}")
    return text


def cmd_catch(s, secs=90):
    """Send keys continuously while the user power-cycles the camera, until the
    U-Boot prompt shows (U-Boot's autoboot countdown is only 1 s)."""
    print(f"Power-cycle the camera now (waiting up to {secs}s)...", flush=True)
    buf, end = bytearray(), time.time() + secs
    while time.time() < end:
        s.write(b"\x03 ")             # any key stops autoboot
        buf += s.read(4096)
        if b"\n" + PROMPT in buf[-8192:]:
            resync(s)
            print("Stopped in U-Boot: livingstyle# prompt is up.")
            return
    sys.exit("No U-Boot prompt seen - is the camera powered and wired to this port?")


def cmd_waitcard(s, secs):
    """Poll U-Boot (read-only: mmc rescan + fatls) until the SD card with the image appears."""
    print(f"waiting up to {secs}s for an SD card holding zImage + rootfs.sq ...", flush=True)
    resync(s)
    end = time.time() + secs
    while time.time() < end:
        run(s, "mmc rescan", timeout=10)
        out = run(s, "fatls mmc 0:1", timeout=15).decode("utf-8", "replace").lower()
        if re.search(r"\bzimage\b", out) and "rootfs.sq" in out:
            print("SD card with the image detected.", flush=True)
            return
        time.sleep(5)
    sys.exit("timed out waiting for the SD card")


def cmd_load(s):
    resync(s)
    step(s, "mmc rescan", r"")
    listing = step(s, "fatls mmc 0:1", r"file\(s\)")
    sizes = {m.group(2).lower(): int(m.group(1))
             for m in re.finditer(r"^\s*(\d+)\s+(\S+)\s*$", listing, re.M)}
    for name in ("zimage", "rootfs.sq"):
        if name not in sizes:
            sys.exit(f"STOP: {name} is not on the SD card (fatls shows {sorted(sizes)})")
    step(s, "fatload mmc 0:1 ${bootarg_kernel_addr} zImage", rf"\b{sizes['zimage']} bytes read", 120)
    step(s, "fatload mmc 0:1 ${bootarg_initrd_addr} rootfs.sq", rf"\b{sizes['rootfs.sq']} bytes read", 120)
    step(s, "setenv bootarg_console ttyAMA0,115200", r"")
    step(s, f"setenv bootarg_mtdparts '{MTDPARTS_RO}'", r"")
    step(s, "setenv silent_linux no", r"")
    step(s, "run set_bootargs", r"")
    text = step(s, "printenv bootargs", r"console=ttyAMA0,115200.*\(config\)ro")
    print("RAM-only boot env ready (nothing saved):")
    print("  " + text.split("bootargs=", 1)[1].split("\n")[0].strip())
    print("Kernel + rootfs are in RAM. Remove the SD card now, then run:  sd_boot.py boot")


STOCK_BOOTCMD = "run update_bootenv; run set_bootargs; sf probe 0;run read_kernel; run read_rootfs;run bootz_cmd"
SD_ENV = [  # short variables: every typed line stays well under U-Boot's line limit
    ("sd_mtd", MTDPARTS_RO),
    ("sd_args", "setenv bootarg_console ttyAMA0,115200; setenv bootarg_mtdparts ${sd_mtd}; "
                "setenv silent_linux no; run set_bootargs"),
    ("sd_load", "mmc rescan; fatload mmc 0:1 ${bootarg_kernel_addr} zImage && "
                "fatload mmc 0:1 ${bootarg_initrd_addr} rootfs.sq"),
    ("sdboot", "if run sd_load; then run sd_args; run bootz_cmd; fi"),
]


def cmd_push(s, local_path, sd_name):
    """XMODEM-1K a file into RAM (U-Boot `loadx`), fatwrite it to SD p1, read back, cmp."""
    import io
    import xmodem                                   # pip --user package: run with -E -P
    from uboot_cmd import send_line
    data = open(local_path, "rb").read()
    padded = (len(data) + 1023) // 1024 * 1024
    resync(s)
    step(s, "mmc rescan", r"")
    s.reset_input_buffer()
    send_line(s, "loadx ${bootarg_initrd_addr}")
    buf, end = bytearray(), time.time() + 15        # wait for the banner, then U-Boot's first 'C'
    while time.time() < end and not (b"bps" in buf and buf.rstrip().endswith(b"C")):
        buf += s.read(256)
    if b"bps" not in buf:
        sys.exit("STOP: loadx did not start:\n" + buf.decode(errors="replace"))

    def getc(size, timeout=1):
        s.timeout = timeout
        return s.read(size) or None

    def putc(chunk, timeout=1):
        return s.write(chunk)

    t0, last = time.time(), [0]

    def progress(total, ok, err):
        if ok - last[0] >= 200 or ok * 1024 >= padded:
            last[0] = ok
            el = time.time() - t0
            print(f"  {ok * 1024 // 1024:5d}/{padded // 1024} KiB  {ok * 1024 / max(el, 0.1) / 1024:5.1f} KiB/s"
                  f"  errors {err}", flush=True)

    ok = xmodem.XMODEM(getc, putc, mode="xmodem1k", pad=b"\x00").send(
        io.BytesIO(data), retry=20, timeout=10, quiet=True, callback=progress)
    s.timeout = 0.05
    tail = run_until_prompt(s, 20)
    if not ok or f"= {padded} Bytes" not in tail:
        sys.exit(f"STOP: XMODEM transfer failed (ok={ok}):\n{tail.strip()[-300:]}")
    print(f"transferred {len(data)} bytes in {time.time() - t0:.0f}s (CRC-16 per block)")
    step(s, f"fatwrite mmc 0:1 ${{bootarg_initrd_addr}} {sd_name} {padded:#x}", rf"\b{padded} bytes written", 300)
    step(s, f"fatload mmc 0:1 0x39000000 {sd_name}", rf"\b{padded} bytes read", 300)
    step(s, f"cmp.b ${{bootarg_initrd_addr}} 0x39000000 {padded:#x}", rf"Total of {padded} byte\(s\) were the same", 120)
    print(f"{sd_name}: written to SD p1, read back and compared OK - and still in RAM at bootarg_initrd_addr")


def run_until_prompt(s, timeout):
    buf, end = bytearray(), time.time() + timeout
    while time.time() < end:
        d = s.read(4096)
        if d:
            buf += d
            end = time.time() + timeout
            if at_prompt(buf):
                break
    return buf.decode("utf-8", "replace")


MTDPARTS_FINAL = ("sfc:192K(boot)ro,64K(bootargs)ro,3M(kernel)ro,2M(rootfs)ro,"
                  "3968K(app)ro,1536K(swann)ro,5M(data)ro,384K(config)")   # config stays writable


def cmd_stage(s, url, md5, name="rootfs.sq"):
    """On a maintenance-booted system: wait for Wi-Fi, then put `url` onto SD p1 as
    `name` (default rootfs.sq; remount rw, wget, md5 check, remount ro)."""
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", name):
        sys.exit(f"stage: bad file name {name!r}")
    activate_console(s)
    for _ in range(60):                               # up to ~3 min for Wi-Fi + DHCP
        if re.search(r"inet addr:\d+", sh_exec(s, "ifconfig wlan0")):
            break
        time.sleep(3)
    else:
        sys.exit("STOP: no Wi-Fi IP on the maintenance-booted system")
    sh_exec(s, "mount -o remount,rw /run/sdboot")
    sh_exec(s, f"wget -q -O /run/sdboot/{name}.new {url} && mv /run/sdboot/{name}.new /run/sdboot/{name}; sync", 120)
    got = sh_exec(s, f"md5sum /run/sdboot/{name}")
    sh_exec(s, "mount -o remount,ro /run/sdboot")
    if md5 not in got:
        sys.exit(f"STOP: {name} on the SD card has the wrong md5:\n{got}")
    print(f"staged on SD p1: {name}  md5 {md5} verified")


def cmd_maintboot(s, secs):
    """Boot the FLASHED system once with the serial console (maintenance mode): RAM-only env."""
    resync(s)
    step(s, "setenv bootarg_console ttyAMA0,115200", r"")
    step(s, "setenv silent_linux no", r"")
    print("(RAM only - nothing saved)")
    record_console(s, "run bootcmd", secs)


def check_initrd(s, what):
    """The squashfs in RAM at bootarg_initrd_addr must fit the 2 MiB initrd window. The kernel is
    told 2 MiB: a bigger image (app.sq / data.sq, e.g. left there by `push`) fails to mount and
    the kernel panics - and a test boot has no watchdog armed, so the camera would hang until it
    is power-cycled. Reads the squashfs superblock: magic "hsqs", bytes_used (offset 40)."""
    out = step(s, "md.l ${bootarg_initrd_addr} 0xc", r":")
    words = []
    for m in re.finditer(r"^[0-9a-f]{8}:((?: [0-9a-f]{8}){1,4})", out, re.M):
        words += m.group(1).split()
    used = int(words[10], 16) | int(words[11], 16) << 32 if len(words) >= 12 else -1
    if not words or words[0] != "73717368" or not 1_000_000 < used <= 0x200000:
        sys.exit(f"STOP: {what} in RAM is not a rootfs squashfs that fits the 2 MiB initrd window "
                 f"(bytes_used {used}) - nothing booted; app.sq / data.sq go to flashpart only")
    print(f"{what}: squashfs, {used} bytes used - fits the 2 MiB initrd window")


def cmd_testboot(s, secs, from_sd=False, name="rootfs.sq"):
    """Boot the rootfs in RAM (left by `push`, or loaded now from SD p1 with --from-sd):
    kernel from flash, RAM-only env, maintenance console on, flash read-only except config.
    Refuses anything that does not fit the 2 MiB initrd window (check_initrd)."""
    resync(s)
    if from_sd:
        step(s, "mmc rescan", r"")
        print(step(s, f"fatload mmc 0:1 ${{bootarg_initrd_addr}} {name}", r"\d+ bytes read", 120).strip().splitlines()[-2])
    check_initrd(s, name if from_sd else "the image left by push")
    step(s, "setenv bootarg_console ttyAMA0,115200", r"")
    step(s, f"setenv bootarg_mtdparts '{MTDPARTS_FINAL}'", r"")
    step(s, "setenv silent_linux no", r"")
    step(s, "run set_bootargs", r"")
    print(step(s, "printenv bootargs", r"console=ttyAMA0").split("bootargs=", 1)[1].split("\n")[0].strip())
    step(s, "sf probe 0", r"")
    step(s, "sf read ${bootarg_kernel_addr} 0x40000 0x300000", r"Read: OK", 60)
    print("(RAM only - nothing saved)")
    record_console(s, "run bootz_cmd", secs)


def cmd_flash(s, image="rootfs.sq"):
    """Write `image` from SD p1 into the onboard rootfs partition (0x340000, 2 MiB),
    verify it byte for byte, then persist the read-only flash layout. Only the
    rootfs partition and one env variable change; U-Boot/kernel/bootcmd stay stock."""
    resync(s)
    step(s, "mmc rescan", r"")
    step(s, "sf probe 0", r"")
    t = step(s, f"fatload mmc 0:1 ${{bootarg_initrd_addr}} {image}", r"\d+ bytes read", 120)
    size = int(re.search(r"(\d+) bytes read", t).group(1))
    if not 1_000_000 < size <= 0x200000:
        sys.exit(f"STOP: {image} is {size} bytes - not a plausible rootfs for a 2 MiB partition")
    print(f"{image}: {size} bytes loaded")
    step(s, "sf erase 0x340000 0x200000", r"Erased: OK", 180)
    print("rootfs partition erased")
    step(s, f"sf write ${{bootarg_initrd_addr}} 0x340000 {size:#x}", r"Written: OK", 300)
    print("written")
    step(s, f"sf read 0x39000000 0x340000 {size:#x}", r"Read: OK", 120)
    step(s, f"cmp.b ${{bootarg_initrd_addr}} 0x39000000 {size:#x}", rf"Total of {size} byte\(s\) were the same", 120)
    print("read back from flash and compared: identical")
    step(s, f"setenv bootarg_mtdparts '{MTDPARTS_FINAL}'", r"")
    print(step(s, "printenv bootarg_mtdparts bootarg_console bootcmd", r"bootcmd=").strip())
    print(step(s, "saveenv", r"(?i)\bOK\b|done", 60).strip())
    print("FLASHED. Power-cycle or `reset` to boot it from onboard flash.")


PARTS = {  # name: (flash offset, size) - must match MTDPARTS_FINAL
    "rootfs": (0x340000, 0x200000),
    "app": (0x540000, 0x3E0000),
    "swann": (0x920000, 0x180000),
    "data": (0xAA0000, 0x500000),
}
LOAD_ADDR, CHECK_ADDR = 0x3A000000, 0x3B000000      # 16 MiB apart; checked against bdinfo


def check_ram_window(s, size):
    """LOAD/CHECK buffers must lie above the stock kernel load area (the stock read_kernel
    has a typo, so it reads flash 0x40000..end = 15.75 MiB to 0x38008000..0x38FC8000) and
    far below U-Boot's relocated copy + heap at the top of the 128 MiB RAM. This U-Boot has
    no bdinfo, so a fixed ceiling of RAM base + 64 MiB is used."""
    ok = (LOAD_ADDR >= 0x39000000 and LOAD_ADDR + size <= CHECK_ADDR
          and CHECK_ADDR + size <= 0x3C000000)
    if not ok:
        sys.exit(f"STOP: RAM window {LOAD_ADDR:#x}/{CHECK_ADDR:#x} + {size:#x} is not in the safe range")
    step(s, f"mw.l {CHECK_ADDR + size - 4:#x} 0x5aa5c33c 1", r"")
    if "5aa5c33c" not in step(s, f"md.l {CHECK_ADDR + size - 4:#x} 1", r":"):
        sys.exit("STOP: RAM test write at the end of the check buffer did not read back")


def cmd_flashpart(s, part, image):
    """Write `image` from SD p1 into vendor partition `part` (the whole partition is
    erased first), read it back and compare byte for byte. Never touches
    boot/bootargs/kernel/config, and never runs saveenv."""
    if part not in ("app", "data"):
        sys.exit("flashpart: only app or data (rootfs goes through `flash`)")
    off, size = PARTS[part]
    resync(s)
    check_ram_window(s, size)
    step(s, "mmc rescan", r"")
    step(s, "sf probe 0", r"")
    t = step(s, f"fatload mmc 0:1 {LOAD_ADDR:#x} {image}", r"\d+ bytes read", 180)
    n = int(re.search(r"(\d+) bytes read", t).group(1))
    head = step(s, f"md.l {LOAD_ADDR:#x} 1", r":")
    if not 100_000 < n <= size or "73717368" not in head:  # squashfs magic "hsqs"
        sys.exit(f"STOP: {image} ({n} bytes) is not a squashfs that fits {part} ({size} bytes)")
    print(f"{image}: {n} bytes loaded, squashfs magic OK")
    step(s, f"sf erase {off:#x} {size:#x}", r"Erased: OK", 300)
    print(f"{part} partition erased")
    step(s, f"sf write {LOAD_ADDR:#x} {off:#x} {n:#x}", r"Written: OK", 600)
    step(s, f"sf read {CHECK_ADDR:#x} {off:#x} {n:#x}", r"Read: OK", 180)
    step(s, f"cmp.b {LOAD_ADDR:#x} {CHECK_ADDR:#x} {n:#x}", rf"Total of {n} byte\(s\) were the same", 300)
    print(f"{part}: {image} written at {off:#x}, read back from flash and compared: identical")


def cmd_erasepart(s, part):
    """Erase a whole partition (only the unused cloud partition `swann`) and verify it reads all 0xFF."""
    if part != "swann":
        sys.exit("erasepart: only the swann (cloud agent) partition")
    off, size = PARTS[part]
    resync(s)
    check_ram_window(s, size)
    step(s, "sf probe 0", r"")
    step(s, f"sf erase {off:#x} {size:#x}", r"Erased: OK", 300)
    step(s, f"sf read {CHECK_ADDR:#x} {off:#x} {size:#x}", r"Read: OK", 180)
    step(s, f"mw.b {LOAD_ADDR:#x} 0xff {size:#x}", r"")
    step(s, f"cmp.b {LOAD_ADDR:#x} {CHECK_ADDR:#x} {size:#x}", rf"Total of {size} byte\(s\) were the same", 300)
    print(f"{part}: erased - all {size} bytes at {off:#x} read back as 0xFF")


def cmd_reboot_catch(s, secs=90):
    """Reboot Linux and stop U-Boot's 1 s autoboot, so the STOCK rootfs never
    boots with our SD card inserted (its SD handler would reformat the card)."""
    activate_console(s)
    s.reset_input_buffer()
    s.write(b"reboot\r")
    print("rebooting Linux, catching U-Boot ...", flush=True)
    time.sleep(1.5)                  # let `reboot` signal init before we type anything
    buf, end = bytearray(), time.time() + secs
    while time.time() < end:
        s.write(b" ")                # spaces only: Ctrl-C would SIGINT `reboot` itself
        buf += s.read(4096)
        if b"\n" + PROMPT in buf[-8192:]:
            resync(s)
            print("stopped in U-Boot - livingstyle# prompt is up")
            return
    sys.exit("U-Boot prompt not seen")


def cmd_autoboot(s, secs, persist=False):
    """SD-first boot: run sdboot, fall back to the untouched stock flash boot."""
    resync(s)
    cur = step(s, "printenv bootcmd", r"bootcmd=")
    if "run sdboot" not in cur and STOCK_BOOTCMD not in cur:
        sys.exit("STOP: bootcmd is not the stock one - not touching it:\n" + cur)
    for k, v in SD_ENV:
        step(s, f"setenv {k} '{v}'", r"")
    step(s, f"setenv bootcmd 'run sdboot; {STOCK_BOOTCMD}'", r"")
    print(step(s, "printenv sdboot sd_load sd_args sd_mtd bootcmd", r"sdboot=").strip())
    if persist:
        print(step(s, "saveenv", r"(?i)ok|done|writing", 60).strip())
    else:
        print("(RAM only - nothing saved)")
    record_console(s, "run bootcmd", secs)


def record_console(s, command, secs):
    os.makedirs(LOG_DIR, exist_ok=True)
    path = os.path.join(LOG_DIR, time.strftime("boot-%Y%m%d-%H%M%S.log"))
    s.reset_input_buffer()
    for ch in command.encode():
        s.write(bytes([ch]))
        time.sleep(0.002)
    s.write(b"\r")
    print(f"'{command}' - recording {secs}s of console to {path}", flush=True)
    end, pending = time.time() + secs, b""
    with open(path, "wb") as log:
        while time.time() < end:
            d = s.read(8192)
            if not d:
                continue
            log.write(d)
            log.flush()
            pending += d
            *lines, pending = pending.split(b"\n")
            for ln in lines:
                t = ln.decode("utf-8", "replace").rstrip()
                if INTERESTING.search(t):
                    print("  " + t[:200], flush=True)
    print(f"done - full log: {path}")


def cmd_boot(s, secs):
    resync(s)
    step(s, "printenv bootargs", r"console=ttyAMA0,115200.*\(config\)ro")  # refuse if load wasn't run
    record_console(s, "run bootz_cmd", secs)


def sh_exec(s, c, timeout=20):
    """Run one command in the Linux serial shell and return its output.
    The end marker is split in the typed text ("__E""ND_x__") so the shell's
    echo of the command line can never be mistaken for the real marker."""
    time.sleep(0.2)
    s.reset_input_buffer()
    tag = uuid.uuid4().hex[:8]
    want = f"__END_{tag}__"
    line = (c + f'; echo "__E""ND_{tag}__"\r').encode()
    for i in range(0, len(line), 8):          # paced: a busy SoC can overrun the UART RX FIFO
        s.write(line[i:i + 8])
        time.sleep(0.004)
    buf, end = bytearray(), time.time() + timeout
    while time.time() < end and want.encode() not in buf:
        buf += s.read(8192)
    text = buf.decode("utf-8", "replace").replace("\r", "")
    body = text.split("\n", 1)[1] if "\n" in text else ""          # drop the echoed command
    return body.split(want)[0].rstrip()


def activate_console(s):
    s.write(b"\x03")          # cancel a half-typed line at the shell prompt
    time.sleep(0.2)
    s.write(b"\x04")          # EOF ends an unterminated-quote continuation (">") without running it
    time.sleep(0.3)
    s.write(b"\r")            # activates the console if it is waiting for Enter
    time.sleep(0.5)


def cmd_sh(s, commands):
    activate_console(s)
    for c in commands:
        print(f"$ {c}\n{sh_exec(s, c)}\n")


def read_wifi_file(path):
    ssid = pw = None
    with open(path, encoding="utf-8-sig") as f:
        for line in f.read().splitlines():
            k, _, v = line.partition(":")
            k = k.strip().lower()
            if k == "ssid":
                ssid = v.strip()
            elif k in ("password", "pass", "psk", "pwd"):
                pw = v.strip()
    if not ssid or not pw:
        sys.exit(f"{path}: need 'SSID:...' and 'Password:...' lines")
    if not 8 <= len(pw) <= 63:
        sys.exit("WPA2 passphrase must be 8..63 characters")
    return ssid, pw


def cmd_wifi(s, path):
    """Join the Wi-Fi in wifi.txt with our own wpa_supplicant + udhcpc.
    Only the derived WPA2 PSK (hex) is sent - never the plaintext password -
    and none of it is printed."""
    ssid, pw = read_wifi_file(path)
    psk = hashlib.pbkdf2_hmac("sha1", pw.encode(), ssid.encode(), 4096, 32).hex()
    lines = ["ctrl_interface=/var/run/wpa_supplicant", "network={", f" ssid={ssid.encode().hex()}",
             f" psk={psk}", " key_mgmt=WPA-PSK", "}"]
    content = "\n".join(lines) + "\n"
    activate_console(s)
    sh_exec(s, ": > /tmp/wpa.conf; chmod 600 /tmp/wpa.conf")
    for ln in lines:                       # short pieces: the console never wraps them
        for i in range(0, len(ln), 40):
            nl = "\\n" if i + 40 >= len(ln) else ""
            sh_exec(s, f"printf '{ln[i:i + 40]}{nl}' >> /tmp/wpa.conf")
    if hashlib.md5(content.encode()).hexdigest() not in sh_exec(s, "md5sum /tmp/wpa.conf"):
        sys.exit("STOP: /tmp/wpa.conf on the camera does not match - not starting Wi-Fi")
    print("wpa.conf written on the camera (PSK only, nothing shown) - md5 verified")

    if "yes" in sh_exec(s, "[ -x /etc/udhcpc-lan.script ] && echo yes"):
        # v0.4+: persist on the config partition and let the image's own service run Wi-Fi
        sh_exec(s, "cp /tmp/wpa.conf /mnt/persist/cctv/wpa.conf && chmod 600 /mnt/persist/cctv/wpa.conf && sync")
        print("saved to /mnt/persist/cctv/wpa.conf (config partition) - starting S99network")
        sh_exec(s, "killall wpa_supplicant udhcpc 2>/dev/null; /etc/init.d/S99network start >/dev/null 2>&1")
        for _ in range(45):               # S99network waits 15 s, associates, then DHCP
            m = re.search(r"inet addr:(\d+\.\d+\.\d+\.\d+)", sh_exec(s, "ifconfig wlan0"))
            if m:
                print(f"camera IP: {m.group(1)}  (LAN-only: no default route, no DNS)")
                return
            time.sleep(2)
        sys.exit("STOP: no IP after ~90 s")

    sh_exec(s, "killall wpa_supplicant udhcpc 2>/dev/null; ifconfig wlan0 up")
    for drv in ("nl80211", "wext"):
        out = sh_exec(s, f"wpa_supplicant -B -D {drv} -i wlan0 -c /tmp/wpa.conf; echo rc=$?", 20)
        if "rc=0" in out:
            print(f"wpa_supplicant started (driver {drv})")
            break
    else:
        sys.exit("STOP: wpa_supplicant failed to start:\n" + out[-300:])

    for _ in range(20):                    # association, up to ~40 s
        iw = sh_exec(s, "iwconfig wlan0")
        if re.search(r"Access Point: [0-9A-F]{2}(:[0-9A-F]{2}){5}", iw, re.I):
            print("associated with the access point")
            break
        time.sleep(2)
    else:
        sys.exit("STOP: not associated after ~40 s (wrong password, 5 GHz-only or WPA3-only network?)")

    sh_exec(s, "udhcpc -i wlan0 -b -t 10 -T 2 -p /var/run/udhcpc.pid "
               "-s /usr/share/udhcpc/default.script >/dev/null 2>&1", 30)
    for _ in range(15):                    # DHCP lease, up to ~30 s
        m = re.search(r"inet addr:(\d+\.\d+\.\d+\.\d+)", sh_exec(s, "ifconfig wlan0"))
        if m:
            print(f"camera IP: {m.group(1)}")
            print(f"  HD: rtsp://{m.group(1)}:554/live/profile.0")
            print(f"  SD: rtsp://{m.group(1)}:554/live/profile.1")
            return
        time.sleep(2)
    sys.exit("STOP: associated but no DHCP lease")


def cmd_ports(s):
    """Listening TCP sockets and bound UDP sockets, decoded from /proc/net/*."""
    activate_console(s)
    for proto in ("tcp", "udp"):
        for line in sh_exec(s, f"cat /proc/net/{proto}").splitlines()[1:]:
            f = line.split()
            if len(f) < 4 or ":" not in f[1]:
                continue
            if proto == "tcp" and f[3] != "0A":       # 0A = LISTEN
                continue
            ip_hex, port_hex = f[1].split(":")
            ip = ".".join(str(int(ip_hex[i:i + 2], 16)) for i in (6, 4, 2, 0))
            print(f"{proto:3s} {ip:>15s}:{int(port_hex, 16)}")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("action", choices=["catch", "waitcard", "load", "boot", "sh", "ports", "wifi",
                                       "reboot-catch", "autoboot", "push", "testboot", "flash", "maintboot",
                                       "stage", "flashpart", "erasepart"])
    ap.add_argument("--part", help="flashpart: app|data ; erasepart: swann")
    ap.add_argument("--url", help="stage: http URL of the rootfs image")
    ap.add_argument("--md5", help="stage: expected md5 of the image")
    ap.add_argument("--from-sd", action="store_true", help="testboot: fatload rootfs.sq from SD p1 first")
    ap.add_argument("--file", help="push: local file to send")
    ap.add_argument("--name", help="push/stage: file name on SD p1; testboot --from-sd, flash: the file "
                                   "to load from SD p1 (default rootfs.sq)")
    ap.add_argument("--wifi-file", default=r"C:\cctv-1\wifi.txt")
    ap.add_argument("--cmds-file", help="sh: read commands from this file, one per line")
    ap.add_argument("--persist", action="store_true",
                    help="autoboot: also saveenv (writes the U-Boot env partition)")
    ap.add_argument("commands", nargs="*")
    ap.add_argument("--port", default="COM52")
    ap.add_argument("--secs", type=int, default=150)
    a = ap.parse_args()
    with open_port(a.port) as s:
        if a.action == "catch":
            cmd_catch(s, a.secs)
        elif a.action == "waitcard":
            cmd_waitcard(s, a.secs)
        elif a.action == "load":
            cmd_load(s)
        elif a.action == "boot":
            cmd_boot(s, a.secs)
        elif a.action == "ports":
            cmd_ports(s)
        elif a.action == "wifi":
            cmd_wifi(s, a.wifi_file)
        elif a.action == "reboot-catch":
            cmd_reboot_catch(s)
        elif a.action == "autoboot":
            cmd_autoboot(s, a.secs, a.persist)
        elif a.action == "push":
            cmd_push(s, a.file, a.name)
        elif a.action == "testboot":
            cmd_testboot(s, a.secs, a.from_sd, a.name or "rootfs.sq")
        elif a.action == "maintboot":
            cmd_maintboot(s, a.secs)
        elif a.action == "stage":
            cmd_stage(s, a.url, a.md5, a.name or "rootfs.sq")
        elif a.action == "flash":
            cmd_flash(s, a.name or "rootfs.sq")
        elif a.action == "flashpart":
            cmd_flashpart(s, a.part, a.name)
        elif a.action == "erasepart":
            cmd_erasepart(s, a.part)
        else:
            cmds = list(a.commands)
            if a.cmds_file:
                with open(a.cmds_file, encoding="utf-8") as f:
                    cmds += [ln.rstrip("\r\n") for ln in f if ln.strip() and not ln.startswith("#")]
            cmd_sh(s, cmds)


if __name__ == "__main__":
    main()
