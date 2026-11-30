#!/bin/bash
# SPDX-License-Identifier: GPL-2.0-only
# Build cctv-sd's own motor.ko and gpio_driver.ko (src/) for the camera's stock kernel, in WSL:
#     wsl -d Ubuntu-24.04 -- bash /mnt/c/cctv-1/sdimage/kmod/build_kmod.sh
#  1. linux-5.10.130 from kernel.org, checked before it is unpacked: SHA-256 pinned below, the
#     detached signature of the tarball (.tar.sign over the uncompressed tar) by the stable-release
#     key, pinned by fingerprint and kept in keys/gregkh.asc, and (when kernel.org is reachable)
#     the current sha256sums.asc, signed by kernel.org's checksum autosigner (keys/autosigner.asc,
#     pinned too), must list the same SHA-256. Both keys came from kernel.org's WKD.
#  2. Configured as the camera kernel's module ABI (config/vendor-abi.fragment on top of
#     allnoconfig; every line of the fragment is checked in the result) plus a qemu "virt"
#     test platform; zImage + modules are built (the same tree boots the offline tests).
#  3. tools/abi_probe: the layouts of every kernel structure the modules touch directly
#     (struct module, inode, file, cdev, mutex, wait queue, miscdevice, file_operations,
#     kernel_siginfo, kernel_param, thread_info) must equal the offsets the stock modules
#     were compiled with (decoded from their machine code, see INTEGRATION.md).
#  4. Our modules are built, stripped of debug info, and checked against the stock kernel
#     itself: its zImage (dump/sd/kernel.bin) is unpacked, its kallsyms and export tables are
#     read (tools/vendor_abi.py) and tools/check_modules.py checks vermagic, struct module,
#     relocation types and that every undefined symbol is exported by the stock kernel.
#  5. The module bytes depend on the compiler: the cross toolchain's Ubuntu packages are pinned
#     (TOOLCHAIN below; another version stops the build unless KMOD_OTHER_TOOLCHAIN=1). When the
#     new modules differ from the ones in out/, the build says so and (re)writes
#     RAM-TEST-PENDING: run tests/run_tests.sh and the RAM test (sdimage/V08_RAMTEST.md) again.
# Env: KMOD_WORK  work dir (default ~/cctv-kmod; ~1.4 GB), absolute
#      KMOD_OUT   output dir (default <this dir>/out): motor.ko gpio_driver.ko SHA256SUMS
#                 build-info.txt; absolute
# Tools (Ubuntu 24.04): gcc-arm-linux-gnueabihf make bc bison flex libssl-dev libelf-dev gpg
#                       xz-utils curl python3
set -euo pipefail
HERE=$(cd "$(dirname "$0")" && pwd)
REPO=$(cd "$HERE/../.." && pwd)
KVER=5.10.130
KSHA256=e144a6d851a8e2977743d45fdb9cdb1b7f4aabde09533e73c969cded4daa962c
KEY_FPR=647F28654894E3BD457199BE38DBBDC86092693E      # Greg Kroah-Hartman <gregkh@kernel.org>
SUMS_FPR=B8868C80BA62A1FFFAF5FDA9632D3A06589DA6B1     # Kernel.org checksum autosigner
URL=https://cdn.kernel.org/pub/linux/kernel/v5.x
STOCK_KERNEL=$REPO/dump/sd/kernel.bin
STOCK_IMAGE_SHA256=5f01646f3e26c39348b7568c32033f78a37950a334ff96a62b3c3f8e8ec05fcf
STOCK_MODULES=$REPO/extract/data/modules
STOCK_MOTOR_SHA256=096b2d823f1838cf4f3a7b549113342c6bffcef7f2ffd393dd02aae04e82f4b6
STOCK_GPIO_SHA256=c0ca207a94fcdc7786a6b26c70cb340eceb198a821cad566cc094c0ff1ba5da3
W=${KMOD_WORK:-$HOME/cctv-kmod}
OUT=${KMOD_OUT:-$HERE/out}
for d in "$W" "$OUT"; do
  case "$d" in /?*) ;; *) echo "ERROR: KMOD_WORK and KMOD_OUT must be absolute paths (got '$d')"; exit 1 ;; esac
done
K=$W/src/linux-$KVER
B=$W/build
MK=(make -s -j"$(nproc)" ARCH=arm CROSS_COMPILE=arm-linux-gnueabihf- LOCALVERSION=
    KBUILD_BUILD_USER=cctv KBUILD_BUILD_HOST=cctv-build KBUILD_BUILD_TIMESTAMP=2022-07-12)
# the toolchain out/*.ko were built and tested with (Ubuntu 24.04 packages)
TOOLCHAIN="binutils-arm-linux-gnueabihf 2.42-4ubuntu2.11
cpp-13-arm-linux-gnueabihf 13.3.0-6ubuntu2~24.04.1cross1
gcc-13-arm-linux-gnueabihf 13.3.0-6ubuntu2~24.04.1cross1"
GCC_VERSION="arm-linux-gnueabihf-gcc (Ubuntu 13.3.0-6ubuntu2~24.04.1) 13.3.0"

for t in arm-linux-gnueabihf-gcc arm-linux-gnueabihf-objcopy arm-linux-gnueabihf-strip make bc bison \
         flex gpg xz curl python3 sha256sum dpkg-query; do
  command -v "$t" >/dev/null || { echo "ERROR: $t missing"; exit 1; }
done
have_tc=$(dpkg-query -W -f='${Package} ${Version}\n' $(echo "$TOOLCHAIN" | cut -d' ' -f1) 2>/dev/null | sort || true)
have_gcc=$(arm-linux-gnueabihf-gcc --version | sed -n 1p)
if [ "$have_tc" != "$TOOLCHAIN" ] || [ "$have_gcc" != "$GCC_VERSION" ]; then
  echo "toolchain: want"; printf '%s\n' "$TOOLCHAIN" "$GCC_VERSION" | sed 's/^/     /'
  echo "           have"; printf '%s\n' "$have_tc" "$have_gcc" | sed 's/^/     /'
  if [ "${KMOD_OTHER_TOOLCHAIN:-}" != 1 ]; then
    echo "ERROR: another cross toolchain than out/*.ko were built with: the modules would change."
    echo "       KMOD_OTHER_TOOLCHAIN=1 builds anyway; then run tests/run_tests.sh and the RAM test again."
    exit 1
  fi
  echo "NOTE: KMOD_OTHER_TOOLCHAIN=1: building with another toolchain"
fi
echo "$STOCK_MOTOR_SHA256  $STOCK_MODULES/motor.ko" | sha256sum -c --quiet -
echo "$STOCK_GPIO_SHA256  $STOCK_MODULES/gpio_driver.ko" | sha256sum -c --quiet -
mkdir -p "$W/dl" "$OUT"

echo "== linux-$KVER"
cd "$W/dl"
if ! echo "$KSHA256  linux-$KVER.tar.xz" | sha256sum -c --quiet - 2>/dev/null; then
  rm -f "linux-$KVER.tar.xz" "linux-$KVER.tar.sign"
  curl -fsSLO "$URL/linux-$KVER.tar.xz"
fi
[ -f "linux-$KVER.tar.sign" ] || curl -fsSLO "$URL/linux-$KVER.tar.sign"
echo "$KSHA256  linux-$KVER.tar.xz" | sha256sum -c -
G="$W/gnupg"; rm -rf "$G"; mkdir -m 700 "$G"
gpg --homedir "$G" --batch --quiet --import "$HERE/keys/gregkh.asc"
have=$(gpg --homedir "$G" --batch --with-colons --list-keys | sed -n 's/^fpr:\{9\}\([0-9A-F]*\):.*/\1/p' | sed -n 1p)
[ "$have" = "$KEY_FPR" ] || { echo "ERROR: keys/gregkh.asc is key $have, not $KEY_FPR"; exit 1; }
status=$(xz -cd "linux-$KVER.tar.xz" | gpg --homedir "$G" --batch --status-fd 1 --verify "linux-$KVER.tar.sign" - 2>/dev/null || true)
echo "$status" | grep -q "^\[GNUPG:\] GOODSIG " || { echo "ERROR: bad or missing signature"; echo "$status"; exit 1; }
echo "$status" | grep -qE "^\[GNUPG:\] VALIDSIG .* $KEY_FPR\$" || { echo "ERROR: not signed by $KEY_FPR"; exit 1; }
echo "   good signature by $KEY_FPR ($(echo "$status" | sed -n 's/^\[GNUPG:\] GOODSIG [0-9A-F]* //p'))"
# third check (needs the network; skipped with a note when kernel.org cannot be reached): the
# current GPG-signed sha256sums.asc of kernel.org lists the pinned SHA-256
rm -f sha256sums.asc sha256sums.signed
if curl -fsSLO "$URL/sha256sums.asc"; then
  gpg --homedir "$G" --batch --quiet --import "$HERE/keys/autosigner.asc"
  # --decrypt prints only the signed text (lines outside the signature cannot sneak in)
  status=$(gpg --homedir "$G" --batch --status-fd 3 --output sha256sums.signed --decrypt sha256sums.asc \
           3>&1 1>/dev/null 2>/dev/null || true)
  echo "$status" | grep -qE "^\[GNUPG:\] VALIDSIG .* $SUMS_FPR\$" || { echo "ERROR: sha256sums.asc is not signed by $SUMS_FPR"; exit 1; }
  grep -qx "$KSHA256  linux-$KVER.tar.xz" sha256sums.signed || { echo "ERROR: sha256sums.asc does not list $KSHA256"; exit 1; }
  echo "   kernel.org sha256sums.asc (signed by $SUMS_FPR) lists the pinned SHA-256"
else
  echo "   NOTE: kernel.org's sha256sums.asc not reachable: checked by the pinned SHA-256 and the signature only"
fi
gpgconf --homedir "$G" --kill all 2>/dev/null || true      # gpg-agent and dirmngr of that home
rm -rf "$W/src"; mkdir -p "$W/src"
tar -xJf "linux-$KVER.tar.xz" -C "$W/src"

echo "== configure (allnoconfig + config/vendor-abi.fragment)"
rm -rf "$B"; mkdir -p "$B"
"${MK[@]}" -C "$K" O="$B" KCONFIG_ALLCONFIG="$HERE/config/vendor-abi.fragment" allnoconfig
bad=0
while IFS= read -r l; do
  case "$l" in
    CONFIG_*=*) k=${l%%=*}; v=${l#*=}; got=$(sed -n "s/^$k=//p" "$B/.config")
                [ "$got" = "$v" ] || { echo "   MISMATCH $k: want $v, got ${got:-unset}"; bad=1; } ;;
    "# CONFIG_"*" is not set") k=${l#\# }; k=${k%% *}
                if grep -q "^$k=" "$B/.config"; then echo "   MISMATCH $k: want unset, got $(grep "^$k=" "$B/.config")"; bad=1; fi ;;
  esac
done < "$HERE/config/vendor-abi.fragment"
[ "$bad" = 0 ] || { echo "ERROR: .config does not match the fragment"; exit 1; }
for k in CONFIG_TREE_SRCU CONFIG_PREEMPT_RCU CONFIG_FS_POSIX_ACL CONFIG_ARM_UNWIND CONFIG_GENERIC_BUG; do
  grep -q "^$k=y" "$B/.config" || { echo "ERROR: $k is not set"; exit 1; }
done
for k in CONFIG_MODULES_TREE_LOOKUP CONFIG_TRACEPOINTS CONFIG_TRACING CONFIG_SMP CONFIG_LOCKDEP; do
  if grep -q "^$k=y" "$B/.config"; then echo "ERROR: $k is set"; exit 1; fi
done
echo "   every fragment line holds ($(grep -c '^CONFIG_' "$B/.config") options set)"

echo "== build kernel (zImage for the qemu tests) + module infrastructure"
"${MK[@]}" -C "$K" O="$B" zImage modules > "$W/kernel-build.log" 2>&1 || { tail -n 30 "$W/kernel-build.log"; exit 1; }
[ "$(cat "$B/include/config/kernel.release")" = "$KVER" ] || { echo "ERROR: kernel release $(cat "$B/include/config/kernel.release")"; exit 1; }

echo "== ABI probe (structure layouts in this tree vs the stock modules)"
P="$W/abi_probe"; rm -rf "$P"; mkdir -p "$P"
cp "$HERE/tools/abi_probe/abi_probe.c" "$HERE/tools/abi_probe/Kbuild" "$P/"
"${MK[@]}" -C "$B" M="$P" modules > "$W/probe-build.log" 2>&1 || { cat "$W/probe-build.log"; exit 1; }
# want: values decoded from the stock motor.ko / gpio_driver.ko (INTEGRATION.md, "Vendor kernel ABI")
python3 - "$P/abi_probe.o" <<'PY'
import struct, subprocess, sys
o = sys.argv[1]
want = dict(module_size=0x1c0, module_init=0xd0, module_exit=0x194, inode_i_rdev=0x2c,
            file_private_data=0x80, cdev_size=0x3c, cdev_owner=0x24, mutex_size=0xc,
            wait_queue_head_size=0x8, wait_queue_entry_size=0x14, miscdevice_size=0x28,
            miscdevice_fops=0x8, fops_size=0x80, fops_llseek=0x4, fops_read=0x8, fops_write=0xc,
            fops_unlocked_ioctl=0x28, fops_open=0x38, siginfo_size=0x20, siginfo_si_code=0x8,
            siginfo_si_int=0x14, kernel_param_size=0x14, kparam_array_size=0x14,
            thread_info_addr_limit=0x8, thread_size=0x2000, l1_cache_bytes=0x40)
sec = subprocess.run(["arm-linux-gnueabihf-objcopy", "-O", "binary", "--only-section=.rodata.abi", o,
                      "/dev/stdout"], capture_output=True, check=True).stdout
got = {}
for l in subprocess.run(["arm-linux-gnueabihf-readelf", "-sW", o], capture_output=True, text=True,
                        check=True).stdout.splitlines():
    f = l.split()
    if len(f) >= 8 and f[3] == "OBJECT" and f[7].startswith("abi_"):
        got[f[7][4:]] = struct.unpack_from("<I", sec, int(f[1], 16))[0]
bad = [f"{k}: {got.get(k, -1):#x} (want {v:#x})" for k, v in want.items() if got.get(k) != v]
print("   " + " ".join(f"{k}={v:#x}" for k, v in sorted(got.items())))
if bad or set(got) != set(want):
    sys.exit("ERROR: layout differs from the stock modules: " + "; ".join(bad))
print(f"   all {len(want)} layouts equal the stock modules'")
PY

echo "== build motor.ko + gpio_driver.ko"
M="$W/mod"; rm -rf "$M"; mkdir -p "$M"
cp "$HERE/src/motor.c" "$HERE/src/gpio_driver.c" "$HERE/src/Kbuild" "$M/"
"${MK[@]}" -C "$B" M="$M" modules > "$W/mod-build.log" 2>&1 || { cat "$W/mod-build.log"; exit 1; }
grep -i "warning" "$W/mod-build.log" | sed 's/^/   /' || true
S="$W/stage"; rm -rf "$S"; mkdir -p "$S"          # $OUT is only written after every check passed
for m in motor gpio_driver; do
  arm-linux-gnueabihf-strip --strip-debug -o "$S/$m.ko" "$M/$m.ko"
done
if grep -aq "$W" "$S/motor.ko" "$S/gpio_driver.ko"; then echo "ERROR: build path inside a module"; exit 1; fi

echo "== stock kernel: kallsyms + export tables"
V="$W/vendor"; rm -rf "$V"; mkdir -p "$V"
python3 "$HERE/tools/vendor_abi.py" image "$STOCK_KERNEL" "$V/Image"
echo "$STOCK_IMAGE_SHA256  $V/Image" | sha256sum -c --quiet -
python3 "$HERE/tools/vendor_abi.py" ksyms "$V/Image" "$V/kallsyms.txt" "$V/exports.txt"

echo "== module checks against the stock kernel and the stock modules"
python3 "$HERE/tools/check_modules.py" "$V/exports.txt" "$STOCK_MODULES" "$S/motor.ko" "$S/gpio_driver.ko"

old_sums=$(cat "$OUT/SHA256SUMS" 2>/dev/null || true)
cp "$S/motor.ko" "$S/gpio_driver.ko" "$OUT/"
( cd "$OUT" && sha256sum motor.ko gpio_driver.ko > SHA256SUMS )
if [ "$(cat "$OUT/SHA256SUMS")" != "$old_sums" ]; then
  echo "== NOTE: the modules differ from the ones $OUT held before (or it held none):"
  sed 's/^/   /' "$OUT/SHA256SUMS"
  echo "   run tests/run_tests.sh and the RAM test (sdimage/V08_RAMTEST.md; INTEGRATION.md section 5) with these files."
  if [ "$OUT" = "$HERE/out" ]; then
    {
      echo "The kernel modules in sdimage/kmod/out have not passed their RAM test on the camera yet:"
      sed 's/^/    /' "$OUT/SHA256SUMS"
      echo "(written by build_kmod.sh on $(date -u +%Y-%m-%d), when these bytes first came out of it)."
      echo
      echo "While this file exists, build.sh ends with a NOTE saying so. Delete it once sdimage/V08_RAMTEST.md"
      echo "(the v0.8 checklist; INTEGRATION.md section 5 explains each check) has passed on the camera with"
      echo "exactly these files (tests/run_tests.sh first). build_kmod.sh writes it again whenever the module"
      echo "bytes change."
    } > "$HERE/RAM-TEST-PENDING"
    echo "   (re)wrote $HERE/RAM-TEST-PENDING"
  fi
fi
{
  echo "cctv-sd kernel modules, built $(date -u +%Y-%m-%d) by sdimage/kmod/build_kmod.sh"
  echo "kernel tree: linux-$KVER (sha256 $KSHA256, signature by $KEY_FPR) + config/vendor-abi.fragment"
  echo "compiler: $(arm-linux-gnueabihf-gcc --version | sed -n 1p)"
  echo "toolchain packages: $(echo "$have_tc" | tr '\n' ',' | sed 's/,$//; s/,/, /g')"
  echo "vermagic: $(sed -n 's/^vermagic=//p' < <(tr '\0' '\n' < "$OUT/motor.ko"))"
  for m in motor gpio_driver; do
    echo "$m.ko: $(stat -c %s "$OUT/$m.ko") bytes, sha256 $(sha256sum "$OUT/$m.ko" | cut -d' ' -f1)"
  done
} > "$OUT/build-info.txt"
cat "$OUT/build-info.txt" | sed 's/^/   /'
echo "== done: $OUT"
