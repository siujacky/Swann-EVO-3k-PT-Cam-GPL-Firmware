"""Static backdoor triage for an extracted IP-camera filesystem.

usage: python -E -P triage.py --out report.md <name>=<extracted_root> [<name>=<root> ...]
   e.g. python -E -P triage.py --out C:\\cctv-1\\report\\triage.md rootfs=C:\\cctv-1\\extract\\rootfs
   (-E -P rather than -I: keeps user site-packages for pyelftools, but never puts
    the script dir / cwd on sys.path, so planted .py files can't be imported)

Reads the firmware purely as data - nothing from it is ever executed.
The Markdown report contains:
  1. boot flow   - inittab / rc scripts verbatim (what starts at power-on)
  2. ELF table   - which binaries are network servers / clients / run shell commands
  3. rule hits   - grouped by category, ranked by rate() (your threat model)
"""
import argparse
import os
import re
from collections import defaultdict
from dataclasses import dataclass

try:
    from elftools.elf.dynamic import DynamicSection
    from elftools.elf.elffile import ELFFile
except ImportError:  # still useful without the ELF table
    ELFFile = None


@dataclass(frozen=True)
class Finding:
    category: str  # a key of CATEGORIES
    path: str      # file inside the firmware, e.g. "rootfs:/etc/init.d/rcS"
    detail: str    # the matching line (text files) or string (binaries)
    in_boot: bool  # True if the file is part of the boot flow (inittab/rc scripts)


CATEGORIES = {
    "remote-shell": "Services that can hand out a shell or file access (telnetd, dropbear/sshd, nc -l, ftpd ...)",
    "credential":   "Hard-coded accounts, password hashes, private keys",
    "p2p-cloud":    "P2P relay / cloud SDKs - how traffic leaves your network without port forwarding",
    "phone-home":   "URLs, hostnames and IPs baked into the firmware",
    "debug-hook":   "Debug / factory / test / 'secret' features",
    "update":       "Firmware update code paths (check: is the image signature-verified?)",
}

RULES = {
    "remote-shell": [r"\b(?:u?telnetd|dropbear|sshd|x?inetd|tftpd|v?s?ftpd)\b",
                     r"\bnc\b[^\n]*\s-l", r"-l\s*/bin/(?:a?sh|login)\b"],
    "credential":   [r"^[a-z_][a-z0-9_-]*:(?:\$[0-9a-z]+\$[^:]+|[A-Za-z0-9./]{13}):",
                     r"-----BEGIN (?:RSA |EC |DSA |OPENSSH )?PRIVATE KEY-----",
                     r"(?i)\b(?:passwd|password|pwd)\b\s*[=:]\s*['\"]?[^\s'\"]{3,}"],
    "p2p-cloud":    [r"\bIOTC_|libIOTCAPIs|libAVAPIs|iotcplatform|kalay|\btutk",
                     r"\bPPPP_|\bPPCS_|libPPCS",
                     r"(?i)\b(?:aliyun|alibaba|tencent|qcloud|huawei|baidu|amazonaws|tuya|xiaomi|danale|gwell"
                     r"|yoosee|ezviz|ucloud|agora|jpush|getui|umeng|swann)\b"],
    "phone-home":   [r"(?i)\b(?:https?|ftp|rtmps?|rtsp|mqtts?|wss?)://[^\s\"'<>]{4,}",
                     r"(?i)\b(?:[a-z0-9-]{1,63}\.)+(?:com|net|org|cn|io|cc|tv|hk|tw|me|info|xyz|top|vip|cloud"
                     r"|biz|co|us|eu|de|uk|jp|kr|ru|au)\b",
                     r"\b(?:(?:25[0-5]|2[0-4]\d|1?\d?\d)\.){3}(?:25[0-5]|2[0-4]\d|1?\d?\d)\b"],
    "debug-hook":   [r"(?i)backdoor|debug_?mode|factory_?(?:mode|test)|test_?mode|engineer_?mode|\bsecret\b"
                     r"|superpass|super_?user|hidden_?(?:cmd|menu|shell)"],
    "update":       [r"(?i)\b(?:upgrade|ota|lsupdate|fw_?update|firmware_?update)\b"],
}
COMPILED = {c: [re.compile(p) for p in ps] for c, ps in RULES.items()}

BOOT_FILES = re.compile(r"^/etc/(?:inittab|profile|rc\.local|init\.d/.*|rc\.d/.*|.*\.sh)$|\.sh$")
NET_IMPORTS = {"bind": "bind", "listen": "LISTEN", "accept": "LISTEN", "connect": "connect",
               "system": "EXEC", "popen": "EXEC", "execl": "EXEC", "execlp": "EXEC",
               "execv": "EXEC", "execve": "EXEC", "execvp": "EXEC"}
MAX_HITS_PER_FILE = 40


def rate(f: Finding) -> str:
    """Rank a finding 'HIGH' | 'MEDIUM' | 'LOW' | 'INFO' -- this is YOUR threat model.

    TODO(you): decide what a "backdoor" means for this camera. See the
    trade-offs in the chat; f.category, f.path, f.detail and f.in_boot are
    available. Until implemented, everything is reported UNRATED.
    """
    return "UNRATED"


SEVERITY_ORDER = {"HIGH": 0, "MEDIUM": 1, "LOW": 2, "INFO": 3, "UNRATED": 4}


def is_elf(data):
    return data[:4] == b"\x7fELF"


def is_text(data):
    if not data or b"\0" in data[:4096]:
        return False
    sample = data[:4096]
    printable = sum(32 <= b < 127 or b in (9, 10, 13) for b in sample)
    return printable / len(sample) > 0.95


def strings(data, min_len=5):
    for m in re.finditer(rb"[\x20-\x7e]{%d,}" % min_len, data):
        yield m.group().decode("ascii")


def elf_info(path):
    """(flags, needed_libs, static) for one ELF, from its dynamic imports."""
    if ELFFile is None:
        return set(), [], None
    try:
        with open(path, "rb") as fh:
            elf = ELFFile(fh)
            flags, needed, dynsym = set(), [], None
            for sec in elf.iter_sections():
                if sec.name == ".dynsym":
                    dynsym = sec
                if isinstance(sec, DynamicSection):
                    needed = [t.needed for t in sec.iter_tags() if t.entry.d_tag == "DT_NEEDED"]
            if dynsym is not None:
                for s in dynsym.iter_symbols():
                    if s["st_shndx"] == "SHN_UNDEF" and s.name in NET_IMPORTS:
                        flags.add(NET_IMPORTS[s.name])
            return flags, needed, dynsym is None
    except Exception as e:  # malformed / stripped oddities
        return {f"parse-error:{type(e).__name__}"}, [], None


def scan_tree(name, root):
    findings, elves, boot = [], [], []
    for dirpath, _dirs, files in os.walk(root):
        for fn in sorted(files):
            full = os.path.join(dirpath, fn)
            rel = "/" + os.path.relpath(full, root).replace(os.sep, "/")
            try:
                data = open(full, "rb").read()
            except OSError:
                continue
            in_boot = bool(BOOT_FILES.search(rel)) and is_text(data)
            if in_boot:
                boot.append((rel, data.decode("utf-8", "replace")))
            if is_elf(data):
                flags, needed, static = elf_info(full)
                elves.append((rel, len(data), flags, needed, static))
                items = strings(data)
            elif is_text(data):
                items = data.decode("utf-8", "replace").splitlines()
            else:
                items = strings(data, 8)
            seen, count = set(), 0
            for item in items:
                item = item.strip()
                for cat, regs in COMPILED.items():
                    if (cat, item) not in seen and any(r.search(item) for r in regs):
                        seen.add((cat, item))
                        count += 1
                        if count <= MAX_HITS_PER_FILE:
                            findings.append(Finding(cat, f"{name}:{rel}", item[:200], in_boot))
    return findings, elves, boot


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True)
    ap.add_argument("trees", nargs="+", help="name=path of an extracted filesystem")
    a = ap.parse_args()

    all_f, all_elves, all_boot = [], [], []
    for spec in a.trees:
        name, root = spec.split("=", 1)
        f, e, b = scan_tree(name, root)
        all_f += f
        all_elves += [(name,) + x for x in e]
        all_boot += [(name,) + x for x in b]

    out = ["# Firmware triage report", ""]
    out += ["## 1. Boot flow (scripts that run at power-on)", ""]
    for name, rel, text in all_boot:
        lines = text.splitlines()
        out += [f"### `{name}:{rel}`", "```sh", *lines[:150]]
        out += [f"... ({len(lines) - 150} more lines)"] if len(lines) > 150 else []
        out += ["```", ""]

    out += ["## 2. ELF binaries", "",
            "LISTEN = can accept inbound connections, EXEC = runs shell commands (system/popen/exec*)", "",
            "| binary | size | capabilities | linked libs |", "|---|---:|---|---|"]
    for name, rel, size, flags, needed, static in sorted(all_elves, key=lambda x: (-len(x[3]), x[1])):
        caps = ", ".join(sorted(flags)) or ("static (no import info)" if static else "-")
        out.append(f"| `{name}:{rel}` | {size} | {caps} | {', '.join(needed[:8])} |")
    out.append("")

    out += ["## 3. Findings by category", ""]
    by_cat = defaultdict(list)
    for f in all_f:
        by_cat[f.category].append((rate(f), f))
    for cat, desc in CATEGORIES.items():
        items = sorted(by_cat.get(cat, []), key=lambda x: (SEVERITY_ORDER.get(x[0], 9), x[1].path))
        out += [f"### {cat} ({len(items)})", f"_{desc}_", ""]
        out += [f"- **{sev}** `{f.path}`: `{f.detail.replace('`', chr(39))}`" for sev, f in items]
        out.append("")

    os.makedirs(os.path.dirname(os.path.abspath(a.out)), exist_ok=True)
    with open(a.out, "w", encoding="utf-8") as fh:
        fh.write("\n".join(out))
    print(f"wrote {a.out}: {len(all_boot)} boot scripts, {len(all_elves)} ELF binaries, {len(all_f)} findings")


if __name__ == "__main__":
    main()
