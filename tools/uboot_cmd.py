"""Run U-Boot commands over UART and print their output.

usage: python uboot_cmd.py [--port COM52] [--baud 115200] [--timeout 15] "cmd1" ["cmd2" ...]

Safety: never sends an empty line -- in U-Boot an empty line repeats the
previous command, which is dangerous after anything that writes/erases.
"""
import argparse
import sys
import time

import serial

PROMPT = b"livingstyle#"


def at_prompt(buf):
    """True when U-Boot is back at its prompt.

    The prompt always comes right after a newline. md data lines always start
    with an 8-digit address, so flash contents that happen to contain the text
    'livingstyle#' (U-Boot's own binary does!) can't fake a prompt."""
    return buf.endswith(b"\n" + PROMPT) or buf.endswith(b"\n" + PROMPT + b" ")


def open_port(port="COM52", baud=115200):
    s = serial.Serial(port, baud, bytesize=8, parity="N", stopbits=1, timeout=0.05)
    if hasattr(s, "set_buffer_size"):  # Windows: big driver RX buffer, no overruns
        s.set_buffer_size(rx_size=1 << 20, tx_size=4096)
    return s


def send_line(s, command):
    if not command.strip():
        raise ValueError("refusing to send an empty line (U-Boot would repeat the last command)")
    for ch in command.encode("ascii"):
        s.write(bytes([ch]))
        time.sleep(0.002)  # don't overrun the SoC's small UART RX FIFO
    s.write(b"\r")


def resync(s, quiet=0.5):
    """Abort anything still running (e.g. an md dump from a killed script) and
    drain the line. Ctrl-C at an idle prompt is harmless: U-Boot just prints
    <INTERRUPT> and also forgets the 'repeat last command' state."""
    s.write(b"\x03")
    quiet_since = time.time()
    while time.time() - quiet_since < quiet:
        if s.read(8192):
            quiet_since = time.time()


def run(s, command, timeout=15.0):
    """Send one command, return everything printed until the prompt comes back.
    `timeout` is an idle timeout: it resets whenever new bytes arrive."""
    s.reset_input_buffer()
    send_line(s, command)
    buf = bytearray()
    deadline = time.time() + timeout
    while time.time() < deadline:
        d = s.read(8192)
        if d:
            buf += d
            deadline = time.time() + timeout
            if at_prompt(buf):
                break
    return bytes(buf)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", default="COM52")
    ap.add_argument("--baud", type=int, default=115200)
    ap.add_argument("--timeout", type=float, default=15.0)
    ap.add_argument("commands", nargs="+")
    a = ap.parse_args()
    with open_port(a.port, a.baud) as s:
        resync(s)
        for c in a.commands:
            out = run(s, c, a.timeout)
            sys.stdout.write(f"===== {c} =====\n")
            sys.stdout.write(out.decode("utf-8", errors="backslashreplace") + "\n")
            sys.stdout.flush()


if __name__ == "__main__":
    main()
