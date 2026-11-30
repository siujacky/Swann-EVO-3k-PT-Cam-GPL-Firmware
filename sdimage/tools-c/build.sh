#!/bin/bash
# SPDX-License-Identifier: MIT
# Build cctv-wpa and fw_printenv for the cctv-sd image: static, musl, ARMv7 hard-float, Cortex-A7.
# Run in WSL:   wsl -d Ubuntu-24.04 -- bash /mnt/c/cctv-1/sdimage/tools-c/build.sh
# Output:       sdimage/tools-c/build/{cctv-wpa,fw_printenv,LICENSES,build-info.txt}
#               (TOOLS_OUT=<dir> writes them elsewhere; TOOLS_WORK=<dir> moves the work dir: a
#               directory below $HOME or /tmp, of which only build-a/ and build-b/ are deleted)
#
# Inputs: cctv-wpa.c and fw_printenv.c from this directory (our code, MIT) and zig's bundled
# musl. The compiler is zig 0.17.1 from a python venv (ZIG_VENV, default ~/cctv-zig: the one
# build_busybox.sh and build_dropbear.sh use). If that venv does not exist, it is created from
# the SHA-256-pinned PyPI wheel (ziglang 0.17.1, uploaded 2026-11-05). Either way, before it
# compiles anything, the venv's ziglang tree is checked file by file against the genuine
# wheel's content (zig_tree.py; its fingerprint is pinned below), and zig's caches are private
# and new, so musl is compiled from those checked sources and nothing comes from an old cache.
# Every binary is built twice in separate directories and both builds must be byte-identical.
# LICENSES: the MIT notices of what the binaries contain (ours, musl's COPYRIGHT and zig's
# LICENSE for compiler-rt, both copied from the checked tree); the image ships it.
set -euo pipefail
HERE=$(cd "$(dirname "$0")" && pwd)
OUT=${TOOLS_OUT:-$HERE/build}
W=${TOOLS_WORK:-$HOME/cctv-tools-c}
W=${W%/}
# the work dir: only its build-a/ and build-b/ are ever deleted, and it must be a directory of
# its own below $HOME or /tmp (never $HOME itself, /, or a path with . or .. in it)
case "$W" in
  "$HOME"/?*|/tmp/?*) ;;
  *) echo "ERROR: TOOLS_WORK must be a directory below \$HOME or /tmp (got '${TOOLS_WORK:-}')"; exit 1 ;;
esac
case "$W/" in
  */./*|*/../*|*//*) echo "ERROR: TOOLS_WORK must not contain '.', '..' or '//' (got '${TOOLS_WORK:-}')"; exit 1 ;;
esac
Z=${ZIG_VENV:-$HOME/cctv-zig}
ZIG_VERSION=0.17.1
ZIG_WHEEL_SHA256=ea6cc5d87b033cf0aedfbc8f9549a908cae6c50ac31f1698188fa48a74524b54
ZIG_TREE="19520 6e7db1cd18e7ac8f4acb3fdfd287a1751a90ae401ce10f5b3afb6a9d555ef24b"   # zig_tree.py of that wheel
TARGET="-target arm-linux-musleabihf -mcpu=cortex_a7"
CFLAGS="-Os -std=c11 -Wall -Wextra -Werror -Wshadow -Wformat=2 -fno-unwind-tables -fno-asynchronous-unwind-tables -ffunction-sections -fdata-sections"
LDFLAGS="-static -Wl,--gc-sections -Wl,--build-id=none"
PROGS="cctv-wpa fw_printenv"

echo "== zig $ZIG_VERSION ($Z)"
if [ ! -x "$Z/bin/python" ]; then
  python3 -m venv "$Z"
  printf 'ziglang==%s --hash=sha256:%s\n' "$ZIG_VERSION" "$ZIG_WHEEL_SHA256" > "$Z/ziglang-requirements.txt"
  "$Z/bin/pip" install -q --only-binary=:all: --require-hashes -r "$Z/ziglang-requirements.txt"
fi
v=$("$Z/bin/python" -m ziglang version)
[ "$v" = "$ZIG_VERSION" ] || { echo "ERROR: $Z has zig $v, want $ZIG_VERSION"; exit 1; }
ZL=$("$Z/bin/python" -c 'import os, ziglang; print(os.path.dirname(ziglang.__file__))')
tree=$(python3 -I "$HERE/zig_tree.py" dir "$ZL")
[ "$tree" = "$ZIG_TREE" ] || { echo "ERROR: ziglang tree in $Z is '$tree', want '$ZIG_TREE' (the wheel's)"; exit 1; }
echo "   ziglang tree = the pinned wheel's ($tree)"
MUSL=$(sed -n 's/^#define VERSION "\([0-9.]*\)"$/\1/p' "$ZL/lib/libc/musl/src/internal/version.h" 2>/dev/null || true)
[ -n "$MUSL" ] && [ -s "$ZL/lib/libc/musl/COPYRIGHT" ] && [ -s "$ZL/LICENSE" ] ||
  { echo "ERROR: no musl version / COPYRIGHT / zig LICENSE in $ZL"; exit 1; }
echo "   bundled musl $MUSL"

rm -rf "$W/build-a" "$W/build-b"; mkdir -p "$W" "$OUT"
build() {   # $1 = build dir (fresh private zig caches), $2 = variants: "-s:" the shipped binary
            # (stripped), "-g:.debug" a twin with symbols for the checks below
  local d=$1 p v
  mkdir -p "$d/src"
  cp "$HERE/cctv-wpa.c" "$HERE/fw_printenv.c" "$d/src/"
  for p in $PROGS; do
    for v in $2; do
      ( cd "$d/src" &&
        ZIG_GLOBAL_CACHE_DIR="$d/zig-cache" ZIG_LOCAL_CACHE_DIR="$d/zig-cache-local" \
          "$Z/bin/python" -m ziglang cc $TARGET $CFLAGS $LDFLAGS "${v%%:*}" -o "$d/$p${v#*:}" "$p.c" )
    done
  done
}
echo "== build (twice, separate directories and caches)"
build "$W/build-a" "-s: -g:.debug"
build "$W/build-b" "-s:"
for p in $PROGS; do
  cmp -s "$W/build-a/$p" "$W/build-b/$p" || { echo "ERROR: $p: the two builds differ"; exit 1; }
done
echo "   both builds identical"

echo "== checks"
for p in $PROGS; do
  f=$W/build-a/$p
  file "$f" | grep -q "ELF 32-bit LSB executable, ARM, EABI5.*statically linked, stripped" ||
    { echo "ERROR: $p: $(file "$f")"; exit 1; }
  readelf -h "$f" | grep -q "hard-float ABI" || { echo "ERROR: $p is not hard-float"; exit 1; }
  ! readelf -lW "$f" | grep -q INTERP || { echo "ERROR: $p has a program interpreter"; exit 1; }
  ! readelf -dW "$f" 2>/dev/null | grep -q NEEDED || { echo "ERROR: $p needs shared libraries"; exit 1; }
  # the symbol checks below read the -g twin: its code and data must be the shipped binary's
  for sec in .text .rodata .data; do
    arm-linux-gnueabihf-objcopy -O binary --only-section=$sec "$f" "$W/build-a/$p$sec"
    arm-linux-gnueabihf-objcopy -O binary --only-section=$sec "$W/build-a/$p.debug" "$W/build-a/$p.debug$sec"
    cmp -s "$W/build-a/$p$sec" "$W/build-a/$p.debug$sec" || { echo "ERROR: $p: $sec of the -g twin differs"; exit 1; }
  done
  # the camera kernel has no timerfd / eventfd / signalfd / epoll / inotify
  syms=$(readelf -sW "$W/build-a/$p.debug" | awk '$4 == "FUNC" {print $8}')
  [ "$(echo "$syms" | wc -l)" -gt 20 ] || { echo "ERROR: no symbols in $p.debug"; exit 1; }
  bad=$(echo "$syms" | grep -xE '(timerfd_create|timerfd_settime|eventfd|eventfd_read|eventfd_write|signalfd|epoll_create1?|epoll_ctl|epoll_p?wait|inotify_init1?|inotify_add_watch)' || true)
  [ -z "$bad" ] || { echo "ERROR: $p links $bad"; exit 1; }
  # read-only: fw_printenv must not contain any call that writes files or the flash
  if [ "$p" = fw_printenv ]; then
    w=$(echo "$syms" | grep -xE '(rename|renameat|unlink|unlinkat|ftruncate|truncate|fsync|flock|mkstemp|creat|pwrite|pwrite64)' || true)
    [ -z "$w" ] || { echo "ERROR: fw_printenv links $w"; exit 1; }
  fi
  rt=$(echo "$syms" | grep -E '^__(aeabi_|udiv|div|mod|umod)' | sort -u | tr '\n' ' ' || true)
  echo "   $p: $(stat -c %s "$f") bytes, static ARM EABI5 hard-float, no NEEDED/INTERP, no timerfd/eventfd/epoll; ARM EABI helpers: ${rt:-none}"
done
v=$(qemu-arm-static "$W/build-a/fw_printenv" -v 2>&1 || true)
[ "$v" = "fw_printenv (cctv-sd, read-only; output as U-Boot 2020.01's fw_printenv)" ] ||
  { echo "ERROR: fw_printenv -v: $v"; exit 1; }
qemu-arm-static "$W/build-a/cctv-wpa" -h | grep -q "^Usage: cctv-wpa " || { echo "ERROR: cctv-wpa -h"; exit 1; }
echo "   both run under qemu-arm-static"

for p in $PROGS; do install -m 755 "$W/build-a/$p" "$OUT/$p"; done
rule() { printf '%s\n' "$1" | sed 's/./=/g'; }
{
  t="Licences of /usr/sbin/cctv-wpa and /bin/fw_printenv as built by sdimage/tools-c/build.sh"
  echo "$t"; rule "$t"
  echo
  echo "Each is one static ARM executable. They contain:"
  echo
  echo "  component                    version / source                                    SPDX"
  echo "  ---------------------------  --------------------------------------------------  ----"
  echo "  cctv-wpa.c, fw_printenv.c    cctv-sd, sdimage/tools-c                            MIT"
  printf '  musl libc (bundled with zig) %-50s  MIT\n' "$MUSL, zig $ZIG_VERSION (wheel sha256 ${ZIG_WHEEL_SHA256:0:8}...)"
  printf "  compiler-rt (zig's)          %-50s  MIT\n" "zig $ZIG_VERSION (helpers such as 64-bit division)"
  echo
  echo "MIT: the copyright and permission notices are reproduced below. The source code and the"
  echo "build script of both programs are in sdimage/tools-c."
  echo
  t="1. cctv-wpa, fw_printenv (sdimage/tools-c) -- MIT"; echo "$t"; rule "$t"
  cat <<'MIT'
Copyright (c) 2026 cctv-sd contributors

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in
all copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
MIT
  echo
  t="2. musl libc $MUSL -- MIT (its COPYRIGHT file, as bundled in zig $ZIG_VERSION)"; echo "$t"; rule "$t"
  cat "$ZL/lib/libc/musl/COPYRIGHT"
  echo
  t="3. zig $ZIG_VERSION compiler-rt -- MIT (zig's LICENSE file)"; echo "$t"; rule "$t"
  cat "$ZL/LICENSE"
} > "$OUT/LICENSES"
chmod 644 "$OUT/LICENSES"
{
  echo "cctv-sd tools-c (sdimage/tools-c/build.sh)"
  echo "compiler: zig $ZIG_VERSION (ziglang wheel sha256 $ZIG_WHEEL_SHA256, tree $ZIG_TREE), bundled musl $MUSL, static"
  echo "flags: $TARGET $CFLAGS $LDFLAGS -s"
  for p in $PROGS; do
    echo "$p: $(stat -c %s "$OUT/$p") bytes, sha256 $(sha256sum "$OUT/$p" | cut -d' ' -f1), source sha256 $(sha256sum "$HERE/$p.c" | cut -d' ' -f1)"
  done
  echo "LICENSES: $(stat -c %s "$OUT/LICENSES") bytes, sha256 $(sha256sum "$OUT/LICENSES" | cut -d' ' -f1)"
} > "$OUT/build-info.txt"
echo "== built:"
sed 's/^/   /' "$OUT/build-info.txt"
