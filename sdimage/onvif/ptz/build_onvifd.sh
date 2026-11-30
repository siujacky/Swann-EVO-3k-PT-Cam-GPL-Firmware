#!/bin/bash
# Reproducible build of onvifd (ARMv7 hard-float, static musl): the README command plus
# -Wall -Wextra, refusing any warning. Builds from a copy of sdimage/onvif; writes only to OUT.
#   wsl -d Ubuntu-24.04 -- bash /mnt/c/cctv-1/sdimage/onvif/ptz/build_onvifd.sh [OUT]
# OUT defaults to ~/s12-ptz/out (never sdimage/onvif/build unless given explicitly).
# Compiler: zig 0.17.1 (pip package "ziglang") in the ~/cctv-zig venv that build_busybox.sh and
# build_dropbear.sh use; if missing or another version, it is (re)installed from the pinned wheel
# with its SHA-256 (pip --require-hashes). The same zig on Windows (python -m ziglang cc ...)
# gives the same bytes (checked: the shipped v0.7 build/onvifd rebuilt here bit for bit).
set -euo pipefail
SRC=$(cd "$(dirname "$0")/.." && pwd)
OUT=${1:-$HOME/s12-ptz/out}
Z=$HOME/cctv-zig
ZIG_VER=0.17.1
# ziglang-0.17.1-py3-none-manylinux_2_12_x86_64.manylinux2010_x86_64.musllinux_1_1_x86_64.whl (PyPI)
ZIG_WHL_SHA256=ea6cc5d87b033cf0aedfbc8f9549a908cae6c50ac31f1698188fa48a74524b54
mkdir -p "$OUT"
if [ "$("$Z/bin/python" -m ziglang version 2>/dev/null || true)" != "$ZIG_VER" ]; then
  echo "== installing ziglang $ZIG_VER (pinned, hash-checked) into $Z"
  python3 -m venv "$Z"
  printf 'ziglang==%s --hash=sha256:%s\n' "$ZIG_VER" "$ZIG_WHL_SHA256" > "$OUT/zig-requirements.txt"
  "$Z/bin/pip" install -q --require-hashes --only-binary=:all: -r "$OUT/zig-requirements.txt"
fi
[ "$("$Z/bin/python" -m ziglang version)" = "$ZIG_VER" ] || { echo "zig is not $ZIG_VER"; exit 1; }

W=$(mktemp -d)
trap 'rm -rf "$W"' EXIT
cp "$SRC"/*.c "$SRC"/*.h "$W/"
cp -r "$SRC/web" "$W/web"
(cd "$W" && python3 -I web/embed.py > /dev/null)                 # pages -> web_assets.h
if ! cmp -s "$W/web_assets.h" "$SRC/web_assets.h"; then
  echo "sdimage/onvif/web_assets.h is stale: run  python -I web/embed.py  in sdimage/onvif first"; exit 1
fi
SRCS="onvifd.c cctv_crypto.c cctv_auth.c dhcpd_min.c dnscap_min.c mdns_min.c wpactl_min.c gpio_min.c"
(cd "$W" && "$Z/bin/python" -m ziglang cc -target arm-linux-musleabihf -mcpu=cortex_a7 -Os -static -Wall -Wextra \
   -o "$W/onvifd" $SRCS) 2> "$W/warnings.txt" || { cat "$W/warnings.txt"; exit 1; }
if [ -s "$W/warnings.txt" ]; then echo "== compiler warnings (not accepted):"; cat "$W/warnings.txt"; exit 1; fi
cp "$W/onvifd" "$OUT/onvifd"
(cd "$OUT" && sha256sum onvifd > onvifd.sha256)
echo "== built $OUT/onvifd: $(stat -c %s "$OUT/onvifd") bytes, no warnings"
cat "$OUT/onvifd.sha256"
