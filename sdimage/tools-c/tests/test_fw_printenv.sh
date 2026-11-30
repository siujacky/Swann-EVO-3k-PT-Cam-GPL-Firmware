#!/bin/bash
# SPDX-License-Identifier: MIT
# fw_printenv tests (WSL, no root, nothing outside changes): ours against the stock U-Boot 2020.01
# fw_printenv, both under qemu-arm-static in a chroot (run as root of a user + mount namespace)
# that holds the stock uClibc, the stock /etc/fw_env.config, /dev/mtd1 as a regular file and
# /dev/null, /dev/zero (bind mounts of the real ones), and a native ASan + UBSan + LSan build of
# ours, run in every case too. tests/test_fw_printenv.py has the cases.
#   wsl -d Ubuntu-24.04 -- bash /mnt/c/cctv-1/sdimage/tools-c/tests/test_fw_printenv.sh [-k GROUP,...]
# Inputs (override with FW_PRINTENV=, FW_PRINTENV_SRC=, STOCK_ROOTFS=, FLASH_DUMP=):
#   build/fw_printenv and fw_printenv.c (the native build's source); the stock binaries from dump/sd/rootfs.bin (checked against the audited
#   SHA-256); the camera's real environment from dump/flash_full.bin at 0x30000 (64 KiB), only if
#   that file exists. That copy is private: it is written to a mode-700 temporary directory,
#   never printed (the tests show counts and sizes only) and deleted at the end.
set -u
here=$(cd "$(dirname "$0")" && pwd)
src=$(cd "$here/.." && pwd)
top=$(cd "$src/../.." && pwd)
ARM=${FW_PRINTENV:-$src/build/fw_printenv}
SRC=${FW_PRINTENV_SRC:-$src/fw_printenv.c}
WERROR=-Werror; [ -n "${FW_PRINTENV_SRC:-}" ] && WERROR=     # (mutants.py: a mutant may warn)
STOCK_SQ=${STOCK_ROOTFS:-$top/dump/sd/rootfs.bin}
DUMP=${FLASH_DUMP:-$top/dump/flash_full.bin}
STOCK_SHA=5bca604f8d469b412db5e0b455afcfe53d638f6cbe1903d99254e86faf9b7c3e     # /bin/fw_printenv
CONFIG_SHA=653db4f6eb19824fc06f9ae5500d1e6639fc390edb92e52e6cb9f8673859c937    # /etc/fw_env.config
T=$(mktemp -d "$HOME/tools-c-fwenv.XXXXXX")
chmod 700 "$T"
trap 'rm -rf "$T"' EXIT
R=$T/root
mkdir -p "$R/bin" "$R/etc" "$R/dev" "$R/var/lock" "$R/usr/libexec" "$R/lib" "$T/native"
unsquashfs -q -no-xattrs -d "$T/stock" "$STOCK_SQ" lib bin/fw_printenv etc/fw_env.config >/dev/null || exit 2
cp -a "$T/stock/lib/"ld-uClibc* "$T/stock/lib/libc.so.0" "$T/stock/lib/libuClibc-1.0.48.so" "$R/lib/"
install -m 755 "$T/stock/bin/fw_printenv" "$R/bin/fw_printenv.stock"
install -m 644 "$T/stock/etc/fw_env.config" "$R/etc/fw_env.config"
install -m 755 "$ARM" "$R/bin/fw_printenv.cctv"
cp /usr/bin/qemu-arm-static "$R/usr/libexec/"
echo "$STOCK_SHA  $R/bin/fw_printenv.stock" | sha256sum -c --quiet - || { echo "FAILED: not the stock fw_printenv"; exit 2; }
echo "$CONFIG_SHA  $R/etc/fw_env.config" | sha256sum -c --quiet - || { echo "FAILED: not the stock fw_env.config"; exit 2; }
printf '%s/native/mtd1 0x0 0x10000 0x10000\n' "$T" > "$T/native/fw_env.config"
gcc -std=c11 -g -O1 -Wall -Wextra $WERROR -fsanitize=address,undefined -fno-sanitize-recover=all \
    -fno-omit-frame-pointer -DFW_ENV_CONFIG="\"$T/native/fw_env.config\"" \
    -o "$T/native/fw_printenv" "$SRC" || { echo "FAILED: native build"; exit 1; }
PRIV=()
if [ -f "$DUMP" ]; then
  ( umask 077; dd if="$DUMP" of="$T/private.env" bs=65536 skip=3 count=1 status=none ) || exit 2
  PRIV=(--private-env "$T/private.env")
fi
echo "== ours $(sha256sum < "$ARM" | cut -c1-16)... vs stock $(echo $STOCK_SHA | cut -c1-16)..."
unshare -rm python3 -I "$here/test_fw_printenv.py" "$R" --native "$T/native/fw_printenv" "$T/native" "${PRIV[@]}" "$@"
rc=$?
[ $rc = 0 ] && echo "fw_printenv: ALL PASSED" || echo "fw_printenv: FAILED"
exit $rc
