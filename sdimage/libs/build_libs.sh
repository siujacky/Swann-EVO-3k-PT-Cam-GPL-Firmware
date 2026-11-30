#!/bin/bash
# Build the C runtime of the vendor programs for the cctv-sd image, in WSL (no root needed):
#   lib/libuClibc-1.0.48.so (soname libc.so.0), lib/ld-uClibc-1.0.48.so (soname ld-uClibc.so.1),
#   lib/libgcc_s.so.1, and lib/libstdc++.so.6 (a 6-symbol shim for the vendor app, stdcxx-shim/).
#  - One toolchain builds the whole set: Buildroot 2024.05.3 (GCC 12.4.0, binutils 2.41, Linux
#    5.10.223 headers, uClibc-ng 1.0.48) for Cortex-A7, NEON-VFPv4, hard-float EABI, ARM mode,
#    32-bit time_t. Options: buildroot.fragment; uClibc: uclibc-ng-1.0.48.config (derived from the
#    stock library's export list; tests/abi_compare.py checks the result against the stock files).
#  - Downloads are checked before use:
#      Buildroot: pinned SHA-256 + its GPG-signed .sign file (key pinned below, keys/).
#      every other source: Buildroot's own hash files (part of the verified tarball) with
#      BR2_DOWNLOAD_FORCE_CHECK_HASHES, then our pinned list (sources.sha256: exact file set),
#      then the upstream GPG signatures of uClibc-ng, GCC, binutils and Linux (keys/).
#  - Two deliberate changes to Buildroot's uclibc.mk (each checked below), so that the result is
#    the stock build's configuration (tests/code_compare.py compares every function with stock):
#    1. its fixup turns UCLIBC_BUILD_SSP on together with UCLIBC_HAS_SSP. The stock libc exports
#       __stack_chk_fail but is not itself built with the stack protector (no relocation against
#       __stack_chk_guard): UCLIBC_BUILD_SSP stays off.
#    2. MULTILIB_DIR=lib on uClibc's make command line. uClibc's Rules.mak appends a "/" to the
#       configured value, and "lib/" != "lib" compiles an extra "/lib/:/usr/lib/" search pass into
#       ld.so (LDSO_MULTILIB_DIR); the stock ld.so has none (its _dl_load_shared_library matches
#       only without it). Install paths are the same either way.
#    and one to package/gcc/gcc.mk:
#    3. -mno-unaligned-access for GCC's target libraries (libgcc_s; libstdc++, not shipped). The
#       stock libgcc_s.so.1 has no Tag_CPU_unaligned_access attribute and e.g. its __aeabi_uread4 is
#       byte loads (what GCC 12 emits with that option); the stock libc does allow unaligned
#       access, so uClibc keeps the default (BR2_TARGET_OPTIMIZATION would reach uClibc through the
#       toolchain wrapper, and not reach libgcc: GCC builds its own libraries with xgcc).
# Run:    wsl -d Ubuntu-24.04 -- bash /mnt/c/cctv-1/sdimage/libs/build_libs.sh [rebuild]
#         (work dir: $LIBS_WORK, default ~/cctv-libs; a toolchain built from the same inputs is reused,
#         "rebuild" forces a new one; "sources DIR" collects the corresponding source, see below)
# Output: /mnt/c/cctv-1/sdimage/libs/lib/*, lib/SHA256SUMS, build-info.txt, symbols/*.syms (the
#         function/object/mapping symbols of the unstripped build: what tests/code_compare.py needs,
#         as the shipped files are stripped like the stock ones)
# Gate:   every code region must be identical to stock code or listed with its exact bytes in
#         tests/code_allowlist.txt (LIBS_ALLOW_CODE_DRIFT=1 continues anyway, e.g. after a deliberate
#         toolchain change: then review the differences and regenerate the list)
# Tests:  wsl -d Ubuntu-24.04 -- bash /mnt/c/cctv-1/sdimage/libs/tests/run_tests.sh
set -euo pipefail
BR_VER=2024.05.3
BR_SHA256=b888ed7cb22cba1b5cbd242f9dcd31e090bd9c908d404f12f1b950e0062b6969
BR_KEY=AB07D806D2CE741FB886EE50B025BA8B59C36319       # Peter Korsgaard <jacmet@uclibc.org> (Buildroot releases)
UC_KEY=0A92FDE301DBA4A79B7A0AD31C0DFF28D2C17D67       # Waldemar Brodkorb (uClibc-ng releases)
GCC_KEY=D3A93CAD751C2AF4F8C7AD516C35B99309B5FA62      # Jakub Jelinek (GCC 12.4.0)
BINUTILS_KEY=3A24BC1E8FB409FA9F14371813FCEF89DD9E3C4F # Nick Clifton (binutils 2.41)
LINUX_KEY=647F28654894E3BD457199BE38DBBDC86092693E    # Greg Kroah-Hartman (Linux stable)
HERE=/mnt/c/cctv-1/sdimage/libs
W=${LIBS_WORK:-$HOME/cctv-libs}
DL="$W/dl"                     # Buildroot download dir (one sub-directory per package)
SRC="$W/src"                   # unpacked Buildroot (fresh for every toolchain build)
O="$W/out"                     # Buildroot output (toolchain, staging sysroot)
LOG="$W/logs"
# a clean PATH: Buildroot refuses one with spaces (WSL appends the Windows PATH) and the host
# has no cpio. cpio is only used for cpio/initramfs images, which this build does not make: a
# stub that fails loudly stands in for it (the log is checked for its message afterwards).
HOSTBIN="$W/hostbin"
mkdir -p "$W" "$DL" "$LOG" "$HOSTBIN"
printf '#!/bin/sh\necho "cctv-libs: cpio stub called: $*" >&2\nexit 127\n' > "$HOSTBIN/cpio"
chmod 755 "$HOSTBIN/cpio"
export PATH="$HOSTBIN:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"
unset LD_LIBRARY_PATH PERL_MM_OPT CROSS_COMPILE ARCH CC CXX CFLAGS CXXFLAGS LDFLAGS LANG LANGUAGE 2>/dev/null || true
export LC_ALL=C TZ=UTC SOURCE_DATE_EPOCH=1725867622   # Buildroot 2024.05.3 release time
# uClibc's locale-table generators (extra/locale/gen_wctype, gen_wc8bit, gen_locale) are host
# programs that read the HOST C library's "en_US.UTF-8" locale: the wide-character classes, case
# maps and widths, and the LC_NUMERIC/LC_TIME/... strings of uClibc's built-in en_US.UTF-8 locale
# come from there (and from "en_US" = ISO-8859-1 for the 8-bit en_US locale, if the host has it).
# The stock library's tables are exactly what glibc 2.27's en_US.UTF-8 gives (the sizes the stock
# code uses, e.g. 1536+6528 bytes of wctype index tables; glibc 2.31/2.35/2.39 give larger ones), and
# its 8-bit "en_US" holds C-locale data (the vendor's host had no ISO-8859-1 en_US). So en_US.UTF-8 -
# and only that - is compiled here from the pinned glibc 2.27 locale sources (localedata/ of the
# release tarball) with the host's localedef into a private LOCPATH: the result no longer depends on
# the build host's locales (Ubuntu has only C.UTF-8 by default: the generators then silently fall
# back to C.UTF-8 / "C" data).
GLIBC_VER=2.27
GLIBC_SHA256=5172de54318ec0b7f2735e5a91d908afe1c9ca291fec16b5374d9faadfc1fc72
GLIBC_KEY=7273542B39962DF7B299931416792B4EA25340F8    # Carlos O'Donell (glibc 2.27 release)
LOCPATH="$W/hostlocale"; export LOCPATH
host_locale() {
  local t="$DL/glibc-localedata/glibc-$GLIBC_VER.tar.xz"
  [ "$(cat "$LOCPATH/.from" 2>/dev/null)" = "$GLIBC_SHA256" ] && [ -d "$LOCPATH/en_US.UTF-8" ] && return 0
  echo "$GLIBC_SHA256  $t" | sha256sum -c --quiet - || { echo "ERROR: $t is not the pinned glibc tarball"; exit 1; }
  rm -rf "$LOCPATH" "$W/glibc-localedata"; mkdir -p "$LOCPATH" "$W/glibc-localedata"
  tar -xJf "$t" -C "$W/glibc-localedata" "glibc-$GLIBC_VER/localedata/locales" "glibc-$GLIBC_VER/localedata/charmaps"
  I18NPATH="$W/glibc-localedata/glibc-$GLIBC_VER/localedata" localedef -i en_US -f UTF-8 "$LOCPATH/en_US.UTF-8" \
    || { echo "ERROR: localedef failed (host package 'locales' needed for localedef)"; exit 1; }
  python3 -I -c 'import locale as l; l.setlocale(l.LC_ALL, "en_US.UTF-8")' 2>/dev/null \
    || { echo "ERROR: en_US.UTF-8 is not usable through LOCPATH=$LOCPATH"; exit 1; }
  echo "$GLIBC_SHA256" > "$LOCPATH/.from"
  echo "   en_US.UTF-8 compiled from glibc $GLIBC_VER's locale sources into $LOCPATH (no ISO-8859-1 en_US, as on the vendor's host)"
}

gpg_verify() {  # <keyfile> <fingerprint> <signature> [<data>|-]  (data "-" = stdin)
  local G st
  G=$(mktemp -d "$W/gnupg.XXXXXX")
  gpg --homedir "$G" --batch --quiet --import "$1" 2>/dev/null
  [ "$(gpg --homedir "$G" --batch --with-colons --list-keys | sed -n 's/^fpr:\{9\}\([0-9A-F]*\):.*/\1/p' | sed -n 1p)" = "$2" ] \
    || { echo "ERROR: $1 is not key $2"; gpgconf --homedir "$G" --kill gpg-agent 2>/dev/null; rm -rf "$G"; return 1; }
  st=$(gpg --homedir "$G" --batch --status-fd 1 --verify "$3" ${4:+"$4"} 2>/dev/null || true)
  gpgconf --homedir "$G" --kill gpg-agent 2>/dev/null || true; rm -rf "$G"
  # a valid signature by the pinned primary key; an expired key (EXPKEYSIG) still proves who signed
  # an older release, so it is accepted
  echo "$st" | grep -qE '^\[GNUPG:\] (GOODSIG|EXPKEYSIG) ' && echo "$st" | grep -qE "^\[GNUPG:\] VALIDSIG .* $2\$" \
    || { echo "ERROR: $3: no good signature by $2"; echo "$st"; return 1; }
  echo "   good signature by $2 ($(echo "$st" | sed -n 's/^\[GNUPG:\] \(GOODSIG\|EXPKEYSIG\) [0-9A-F]* //p'))"
}

# "build_libs.sh sources DIR": the complete corresponding source of lib/* (for LGPL-2.1 / GPL-3.0
# source offers if images are ever given to others): the pinned tarballs exactly as verified, the
# Buildroot release, and this directory's build files. Needs a previous build (the downloads).
if [ "${1:-}" = sources ]; then
  D=${2:?usage: build_libs.sh sources DIR}
  ( cd "$DL" && sha256sum -c --quiet "$HERE/sources.sha256" ) || { echo "ERROR: run build_libs.sh first (downloads missing or changed)"; exit 1; }
  echo "$BR_SHA256  $DL/buildroot-release/buildroot-$BR_VER.tar.xz" | sha256sum -c --quiet -
  mkdir -p "$D/dl"
  cp "$DL/buildroot-release/buildroot-$BR_VER.tar.xz" "$DL/buildroot-release/buildroot-$BR_VER.tar.xz.sign" "$D/"
  ( cd "$DL" && tar -cf - $(awk '{print $2}' "$HERE/sources.sha256") ) | ( cd "$D/dl" && tar -xf - )
  mkdir -p "$D/libs"
  cp -r "$HERE/build_libs.sh" "$HERE/buildroot.fragment" "$HERE/uclibc-ng-1.0.48.config" "$HERE/sources.sha256" \
        "$HERE/stdcxx-shim" "$HERE/keys" "$HERE/tests" "$HERE/INTEGRATION.md" "$D/libs/"
  ( cd "$D" && find . -type f ! -name SHA256SUMS -print0 | sort -z | xargs -0 sha256sum > SHA256SUMS )
  echo "== corresponding source of lib/* in $D ($(du -sh "$D" | cut -f1)): Buildroot $BR_VER, dl/ (the 10 pinned"
  echo "   tarballs incl. uClibc-ng 1.0.48 and GCC 12.4.0; Buildroot's own patches are inside its tarball), libs/"
  exit 0
fi

# ---------------------------------------------------------------------------------------------
# 1. toolchain (skipped when one built from exactly these inputs exists)
# ---------------------------------------------------------------------------------------------
# inputs of the toolchain: bump TC_RECIPE when this section changes
TC_RECIPE=5
stamp() { { echo "$TC_RECIPE $BR_VER $BR_SHA256"; cat "$HERE/buildroot.fragment" "$HERE/uclibc-ng-1.0.48.config" \
            "$HERE/sources.sha256" 2>/dev/null; } | sha256sum | cut -c1-16; }
MODE=${1:-}
if [ "$MODE" = uclibc ]; then
  # development only (while deriving the uClibc configuration): rebuild just the uClibc package
  # in the existing output with the current uclibc-ng-1.0.48.config; the stamp is not renewed,
  # so the next normal run rebuilds the whole toolchain from scratch
  B="$SRC/buildroot-$BR_VER"
  echo "== uClibc only (development): make uclibc-dirclean uclibc"
  rm -f "$O/.cctv-libs-stamp"
  host_locale
  make -C "$B" O="$O" uclibc-dirclean > "$LOG/uclibc.log" 2>&1
  make -C "$B" O="$O" uclibc >> "$LOG/uclibc.log" 2>&1 || { tail -n 40 "$LOG/uclibc.log"; exit 1; }
elif [ "$(cat "$O/.cctv-libs-stamp" 2>/dev/null)" = "$(stamp)" ] && [ "$MODE" != rebuild ]; then
  echo "== toolchain: reusing $O (inputs unchanged, stamp $(stamp))"
else
  echo "== Buildroot $BR_VER: download + verify"
  mkdir -p "$DL/buildroot-release"
  cd "$DL/buildroot-release"
  [ -f "buildroot-$BR_VER.tar.xz" ] || curl -fsSLO "https://buildroot.org/downloads/buildroot-$BR_VER.tar.xz"
  curl -fsSL -o "buildroot-$BR_VER.tar.xz.sign" "https://buildroot.org/downloads/buildroot-$BR_VER.tar.xz.sign"
  echo "$BR_SHA256  buildroot-$BR_VER.tar.xz" | sha256sum -c -
  gpg_verify "$HERE/keys/buildroot-$BR_KEY.asc" "$BR_KEY" "buildroot-$BR_VER.tar.xz.sign"
  # the clear-signed text must name the same SHA-256
  grep -qx "SHA256: $BR_SHA256  buildroot-$BR_VER.tar.xz" "buildroot-$BR_VER.tar.xz.sign" \
    || { echo "ERROR: the signed .sign file does not list SHA-256 $BR_SHA256"; exit 1; }
  rm -rf "$SRC" "$O"; mkdir -p "$SRC"
  tar -xJf "buildroot-$BR_VER.tar.xz" -C "$SRC"
  B="$SRC/buildroot-$BR_VER"

  echo "== Buildroot: uclibc.mk: UCLIBC_BUILD_SSP stays off; MULTILIB_DIR=lib on the make command line"
  mk="$B/package/uclibc/uclibc.mk"
  grep -q '^	$(call KCONFIG_ENABLE_OPT,UCLIBC_BUILD_SSP)$' "$mk" || { echo "ERROR: uclibc.mk changed"; exit 1; }
  sed -i 's/^	$(call KCONFIG_ENABLE_OPT,UCLIBC_BUILD_SSP)$/	$(call KCONFIG_DISABLE_OPT,UCLIBC_BUILD_SSP)/' "$mk"
  [ "$(grep -c 'KCONFIG_ENABLE_OPT,UCLIBC_BUILD_SSP' "$mk")" = 0 ] || { echo "ERROR: uclibc.mk patch 1"; exit 1; }
  grep -qx '	CROSS_COMPILE="$(TARGET_CROSS)" \\' "$mk" || { echo "ERROR: uclibc.mk changed (UCLIBC_MAKE_FLAGS)"; exit 1; }
  sed -i 's/^	CROSS_COMPILE="$(TARGET_CROSS)" \\$/	CROSS_COMPILE="$(TARGET_CROSS)" \\\n	MULTILIB_DIR=lib \\/' "$mk"
  grep -qx '	MULTILIB_DIR=lib \\' "$mk" || { echo "ERROR: uclibc.mk patch 2"; exit 1; }
  echo "== Buildroot: gcc.mk: GCC's target libraries with -mno-unaligned-access"
  gm="$B/package/gcc/gcc.mk"
  grep -qx 'GCC_COMMON_TARGET_CFLAGS = $(TARGET_CFLAGS) $(ARCH_TOOLCHAIN_WRAPPER_OPTS)' "$gm" || { echo "ERROR: gcc.mk changed"; exit 1; }
  sed -i 's/^GCC_COMMON_TARGET_CFLAGS = $(TARGET_CFLAGS) $(ARCH_TOOLCHAIN_WRAPPER_OPTS)$/& -mno-unaligned-access/' "$gm"
  grep -qx 'GCC_COMMON_TARGET_CFLAGS = $(TARGET_CFLAGS) $(ARCH_TOOLCHAIN_WRAPPER_OPTS) -mno-unaligned-access' "$gm" \
    || { echo "ERROR: gcc.mk patch"; exit 1; }

  echo "== Buildroot: configure"
  mkdir -p "$O"
  { cat "$HERE/buildroot.fragment"
    echo "BR2_DL_DIR=\"$DL\""
    echo "BR2_UCLIBC_CONFIG=\"$HERE/uclibc-ng-1.0.48.config\""
  } > "$W/defconfig"
  make -s -C "$B" O="$O" BR2_DEFCONFIG="$W/defconfig" defconfig > "$LOG/defconfig.log" 2>&1 \
    || { tail -n 30 "$LOG/defconfig.log"; exit 1; }
  # every line of the fragment must have survived Kconfig (a typo or a missing dependency drops it)
  while IFS= read -r l; do
    case "$l" in ""|"# BR2_"*" is not set") ;; "#"*) continue ;; esac
    [ -z "$l" ] && continue
    grep -qxF "$l" "$O/.config" || { echo "ERROR: Buildroot dropped '$l'"; exit 1; }
  done < "$HERE/buildroot.fragment"

  echo "== Buildroot: download sources (hash-checked by Buildroot); glibc $GLIBC_VER for its locale sources"
  make -C "$B" O="$O" source > "$LOG/source.log" 2>&1 || { tail -n 30 "$LOG/source.log"; exit 1; }
  mkdir -p "$DL/glibc-localedata"
  [ -f "$DL/glibc-localedata/glibc-$GLIBC_VER.tar.xz" ] \
    || curl -fsSL -o "$DL/glibc-localedata/glibc-$GLIBC_VER.tar.xz" "https://ftp.gnu.org/gnu/glibc/glibc-$GLIBC_VER.tar.xz"
  # exactly the pinned set of files, with the pinned hashes
  ( cd "$DL" && find . -path ./buildroot-release -prune -o -type f -print | sed 's#^\./##' | grep -v '/\.lock$' | sort ) > "$W/dl.list"
  if [ ! -s "$HERE/sources.sha256" ] && [ "${LIBS_BOOTSTRAP_SOURCES:-0}" = 1 ]; then
    # one-time: pin what Buildroot downloaded (each file already passed Buildroot's hash check)
    ( cd "$DL" && xargs -a "$W/dl.list" sha256sum ) > "$HERE/sources.sha256"
    echo "   wrote sources.sha256 ($(wc -l < "$HERE/sources.sha256") files): review and keep it"
  fi
  awk '{print $2}' "$HERE/sources.sha256" | sort > "$W/dl.want"
  if ! diff -u "$W/dl.want" "$W/dl.list"; then echo "ERROR: downloaded files differ from sources.sha256"; exit 1; fi
  ( cd "$DL" && sha256sum -c --quiet "$HERE/sources.sha256" ) || { echo "ERROR: sources.sha256 mismatch"; exit 1; }
  echo "   $(wc -l < "$W/dl.want") source files match sources.sha256"

  echo "== upstream signatures"
  S="$W/sigs"; rm -rf "$S"; mkdir -p "$S"
  curl -fsSL -o "$S/uclibc.asc" https://downloads.uclibc-ng.org/releases/1.0.48/uClibc-ng-1.0.48.tar.xz.asc
  curl -fsSL -o "$S/gcc.sig" https://ftp.gnu.org/gnu/gcc/gcc-12.4.0/gcc-12.4.0.tar.xz.sig
  curl -fsSL -o "$S/binutils.sig" https://ftp.gnu.org/gnu/binutils/binutils-2.41.tar.xz.sig
  curl -fsSL -o "$S/linux.sign" https://cdn.kernel.org/pub/linux/kernel/v5.x/linux-5.10.223.tar.sign
  echo "   uClibc-ng-1.0.48.tar.xz:"; gpg_verify "$HERE/keys/uclibc-ng-$UC_KEY.asc" "$UC_KEY" "$S/uclibc.asc" "$DL/uclibc/uClibc-ng-1.0.48.tar.xz"
  echo "   gcc-12.4.0.tar.xz:"; gpg_verify "$HERE/keys/gcc-$GCC_KEY.asc" "$GCC_KEY" "$S/gcc.sig" "$DL/gcc/gcc-12.4.0.tar.xz"
  echo "   binutils-2.41.tar.xz:"; gpg_verify "$HERE/keys/binutils-$BINUTILS_KEY.asc" "$BINUTILS_KEY" "$S/binutils.sig" "$DL/binutils/binutils-2.41.tar.xz"
  echo "   linux-5.10.223.tar (signature covers the uncompressed tar):"
  xz -dc "$DL/linux/linux-5.10.223.tar.xz" > "$S/linux-5.10.223.tar"
  gpg_verify "$HERE/keys/linux-$LINUX_KEY.asc" "$LINUX_KEY" "$S/linux.sign" "$S/linux-5.10.223.tar"
  rm -f "$S/linux-5.10.223.tar"
  curl -fsSL -o "$S/glibc.sig" "https://ftp.gnu.org/gnu/glibc/glibc-$GLIBC_VER.tar.xz.sig"
  echo "   glibc-$GLIBC_VER.tar.xz (only its localedata/ is used):"
  gpg_verify "$HERE/keys/glibc-$GLIBC_KEY.asc" "$GLIBC_KEY" "$S/glibc.sig" "$DL/glibc-localedata/glibc-$GLIBC_VER.tar.xz"
  echo "== en_US.UTF-8 for uClibc's locale-table generators"
  host_locale

  echo "== Buildroot: make toolchain (log: $LOG/toolchain.log)"
  start=$(date +%s)
  make -C "$B" O="$O" toolchain > "$LOG/toolchain.log" 2>&1 || { tail -n 60 "$LOG/toolchain.log"; exit 1; }
  echo "   done in $(( ($(date +%s) - start) / 60 )) min"
  if grep -q "cctv-libs: cpio stub called" "$LOG/toolchain.log"; then echo "ERROR: the build needed cpio"; exit 1; fi
  stamp > "$O/.cctv-libs-stamp"
fi

B="$SRC/buildroot-$BR_VER"
UCB="$O/build/uclibc-1.0.48"
CROSS="$O/host/bin/arm-buildroot-linux-uclibcgnueabihf-"
SYSROOT="$O/host/arm-buildroot-linux-uclibcgnueabihf/sysroot"
[ -x "${CROSS}gcc" ] || { echo "ERROR: no cross compiler at ${CROSS}gcc"; exit 1; }

echo "== uClibc configuration actually built"
# Buildroot's fixups must not have changed anything: the built .config equals ours, except the
# three host-specific values Buildroot sets (kernel headers path, compiler prefix, extra CFLAGS)
norm() { grep -vE '^(KERNEL_HEADERS|CROSS_COMPILER_PREFIX|UCLIBC_EXTRA_CFLAGS)=' "$1" | grep -vE '^#( |$)|^$' | grep -v '^# Automatically' | sort; }
if ! diff -u <(norm "$HERE/uclibc-ng-1.0.48.config") <(norm "$UCB/.config") > "$W/uclibc-config.diff"; then
  echo "   NOTE: the resolved configuration differs from uclibc-ng-1.0.48.config:"; sed 's/^/   /' "$W/uclibc-config.diff" | head -n 60
  if [ "${LIBS_ALLOW_CONFIG_DRIFT:-0}" != 1 ]; then
    echo "ERROR: update uclibc-ng-1.0.48.config (or set LIBS_ALLOW_CONFIG_DRIFT=1 while deriving it)"; exit 1
  fi
fi
for o in UCLIBC_HAS_SSP=y UCLIBC_BUILD_NOW=y UCLIBC_HAS_THREADS_NATIVE=y UCLIBC_HAS_STDIO_GETC_MACRO=y \
         UCLIBC_HAS_STDIO_PUTC_MACRO=y UCLIBC_HAS_STDIO_FUTEXES=y UCLIBC_HAS_GLIBC_CUSTOM_STREAMS=y \
         UCLIBC_HAS_WCHAR=y UCLIBC_HAS_LOCALE=y UCLIBC_HAS_XLOCALE=y LDSO_PRELOAD_ENV_SUPPORT=y \
         LDSO_LD_LIBRARY_PATH=y; do
  grep -qx "$o" "$UCB/.config" || { echo "ERROR: $o missing in the built uClibc .config"; exit 1; }
done
for o in UCLIBC_BUILD_SSP UCLIBC_USE_TIME64 LDSO_CACHE_SUPPORT SUPPORT_LD_DEBUG; do
  grep -qx "# $o is not set" "$UCB/.config" || { echo "ERROR: $o must be off"; exit 1; }
done
grep -q '^	MULTILIB_DIR=lib \\$' "$B/package/uclibc/uclibc.mk" || { echo "ERROR: uclibc.mk lacks MULTILIB_DIR=lib"; exit 1; }
# (preprocess only: a bare "gcc -v" through Buildroot's wrapper tries to link and fails)
TGT=$("${CROSS}gcc" -v -E -x c -o /dev/null /dev/null 2>&1 | grep -oE -- '--with-(abi|cpu|fpu|float|mode)=[^ ]*' | tr '\n' ' ')
case "$TGT" in *--with-cpu=cortex-a7*--with-fpu=neon-vfpv4*--with-float=hard*--with-mode=arm*) ;;
  *) echo "ERROR: compiler defaults are '$TGT'"; exit 1 ;; esac
grep -q "^CFLAGS_FOR_TARGET='.*-mno-unaligned-access" "$O/build/host-gcc-final-12.4.0/build/config.log" \
  || { echo "ERROR: GCC's target libraries were not built with -mno-unaligned-access"; exit 1; }
echo "   matches uclibc-ng-1.0.48.config; SSP exported but libc built without it; 32-bit time_t"
echo "   compiler defaults: $TGT; GCC target libraries: -mno-unaligned-access"

# ---------------------------------------------------------------------------------------------
# 2. collect the runtime, strip it like the stock files (no .symtab, no .comment / .note)
# ---------------------------------------------------------------------------------------------
STAGE="$W/stage"; rm -rf "$STAGE"; mkdir -p "$STAGE/unstripped" "$STAGE/lib" "$STAGE/symbols"
echo "== collect + strip"
for f in libuClibc-1.0.48.so ld-uClibc-1.0.48.so libgcc_s.so.1; do
  install -m 755 "$SYSROOT/lib/$f" "$STAGE/unstripped/$f"
  "${CROSS}strip" --remove-section=.comment --remove-section=.note -o "$STAGE/lib/$f" "$SYSROOT/lib/$f"
  # the symbols the stripped file lost (functions, objects, ARM mapping symbols) for code_compare.py
  python3 -I "$HERE/tests/code_compare.py" syms "$STAGE/unstripped/$f" "$STAGE/lib/$f" > "$STAGE/symbols/$f.syms"
done
# the links of the sysroot must be the stock ones (build.sh keeps the stock links in /lib)
[ "$(readlink "$SYSROOT/lib/libc.so.0")" = libuClibc-1.0.48.so ] && [ "$(readlink "$SYSROOT/lib/ld-uClibc.so.1")" = ld-uClibc-1.0.48.so ] \
  && [ "$(readlink "$SYSROOT/lib/ld-uClibc.so.0")" = ld-uClibc.so.1 ] || { echo "ERROR: unexpected library links in the sysroot"; exit 1; }

# ---------------------------------------------------------------------------------------------
# 3. the libstdc++.so.6 shim
# ---------------------------------------------------------------------------------------------
echo "== libstdc++.so.6 shim"
"${CROSS}gcc" -O2 -Wall -Wextra -Werror -fPIC -shared -nostdlib -fno-stack-protector -fno-unwind-tables \
  -fno-asynchronous-unwind-tables -Wl,-soname,libstdc++.so.6 -Wl,--version-script="$HERE/stdcxx-shim/stdcxx_shim.map" \
  -Wl,--hash-style=both -Wl,--build-id=none -o "$STAGE/unstripped/libstdc++.so.6" "$HERE/stdcxx-shim/stdcxx_shim.c" -lc
"${CROSS}strip" --remove-section=.comment --remove-section=.note -o "$STAGE/lib/libstdc++.so.6" "$STAGE/unstripped/libstdc++.so.6"
readelf -dW "$STAGE/lib/libstdc++.so.6" | grep -q '(HASH)' || { echo "ERROR: the shim has no SysV hash table (the ld.so needs one)"; exit 1; }

# ---------------------------------------------------------------------------------------------
# 4. gate: compare with the stock files (stock images from dump/sd, unpacked read-only)
# ---------------------------------------------------------------------------------------------
echo "== checks against the stock runtime"
ST="$W/stock"; rm -rf "$ST"; mkdir -p "$ST"
unsquashfs -q -no-xattrs -d "$ST/rootfs" /mnt/c/cctv-1/dump/sd/rootfs.bin >/dev/null
unsquashfs -q -no-xattrs -d "$ST/app" /mnt/c/cctv-1/dump/sd/app.bin >/dev/null
export READELF=readelf OBJDUMP=arm-linux-gnueabihf-objdump
python3 -I "$HERE/tests/abi_compare.py" sets "$ST/rootfs/lib" "$STAGE/lib" | tee "$W/abi.txt" | sed 's/^/   /'
grep -q '^== all checks passed$' "$W/abi.txt" || { echo "ERROR: the export / version check failed"; exit 1; }
python3 -I "$HERE/tests/abi_compare.py" shim "$STAGE/lib/libstdc++.so.6" "$ST/app/swann_2505ac" \
  "$ST/rootfs/lib/libstdc++.so.6.0.30" | tee "$W/shim.txt" | sed 's/^/   /'
grep -q '^== all checks passed$' "$W/shim.txt" || { echo "ERROR: the shim check failed"; exit 1; }
: > "$W/code.txt"
for f in libuClibc-1.0.48.so ld-uClibc-1.0.48.so libgcc_s.so.1; do
  rc=0
  python3 -I "$HERE/tests/code_compare.py" compare "$ST/rootfs/lib/$f" "$STAGE/lib/$f" "$STAGE/symbols/$f.syms" \
    --allow "$HERE/tests/code_allowlist.txt" --lib "$f" --quiet > "$W/code-$f.txt" 2>&1 || rc=$?
  grep -E '^== |identical to stock code|differing regions|stock code not matched|unwind tables|RW segment|\.rodata|banner|\.bss|FAIL|NOT IN|ALLOW-LISTED' "$W/code-$f.txt" \
    | tee -a "$W/code.txt" | sed 's/^/   /' | cut -c1-300
  if [ "$rc" != 0 ]; then
    echo "ERROR: $f: code that differs from stock beyond tests/code_allowlist.txt (see $W/code-$f.txt)"
    [ "${LIBS_ALLOW_CODE_DRIFT:-0}" = 1 ] || exit 1
  fi
done
# the wide-character tables are generated from the build host's C library (Unicode data): record
# them, so that a build on another host that changes them is noticed
LOCALE_SHA=$(cat "$UCB/extra/locale/wctables.h" "$UCB/extra/locale/c8tables.h" "$UCB/extra/locale/locale_tables.h" \
             "$UCB/extra/locale/locale_collate.h" | sha256sum | cut -d' ' -f1)
LOCALE_PIN=$(sed -n 's/^locale-tables-sha256: //p' "$HERE/build-info.txt" 2>/dev/null || true)
if [ -n "$LOCALE_PIN" ] && [ "$LOCALE_PIN" != "$LOCALE_SHA" ]; then
  echo "   WARNING: the generated locale tables differ from the last recorded build ($LOCALE_PIN):"
  echo "   this host's C library has other Unicode data (see INTEGRATION.md, 'Known differences')"
  [ "${LIBS_ALLOW_LOCALE_DRIFT:-0}" = 1 ] || { echo "ERROR: set LIBS_ALLOW_LOCALE_DRIFT=1 to accept"; exit 1; }
fi

# ---------------------------------------------------------------------------------------------
# 5. output
# ---------------------------------------------------------------------------------------------
mkdir -p "$HERE/lib" "$HERE/symbols"
for f in libuClibc-1.0.48.so ld-uClibc-1.0.48.so libgcc_s.so.1 libstdc++.so.6; do
  install -m 755 "$STAGE/lib/$f" "$HERE/lib/$f"
done
for f in libuClibc-1.0.48.so ld-uClibc-1.0.48.so libgcc_s.so.1; do
  install -m 644 "$STAGE/symbols/$f.syms" "$HERE/symbols/$f.syms"
done
( cd "$HERE/lib" && sha256sum libuClibc-1.0.48.so ld-uClibc-1.0.48.so libgcc_s.so.1 libstdc++.so.6 > SHA256SUMS )
{
  echo "cctv-sd C runtime, built by sdimage/libs/build_libs.sh (toolchain stamp $(cat "$O/.cctv-libs-stamp" 2>/dev/null || echo dev))"
  echo "Buildroot $BR_VER (sha256 $BR_SHA256, signature by $BR_KEY)"
  echo "toolchain: $("${CROSS}gcc" --version | head -n 1); $("${CROSS}ld" --version | head -n 1); Linux 5.10.223 headers"
  echo "compiler defaults: $TGT; GCC target libraries: CFLAGS_FOR_TARGET -O2 -mno-unaligned-access"
  echo "uClibc-ng 1.0.48 (sha256 $(sed -n 's#  uclibc/uClibc-ng-1.0.48.tar.xz##p' "$HERE/sources.sha256"), signature by $UC_KEY), config uclibc-ng-1.0.48.config"
  echo "uClibc's en_US.UTF-8 tables: generated from glibc $GLIBC_VER's locale sources (sha256 $GLIBC_SHA256, signature by $GLIBC_KEY),"\
       "compiled by the host's localedef ($(ldd --version | head -n 1))"
  echo "locale-tables-sha256: $LOCALE_SHA"
  echo "files:"
  for f in libuClibc-1.0.48.so ld-uClibc-1.0.48.so libgcc_s.so.1 libstdc++.so.6; do
    echo "  $f $(stat -c %s "$HERE/lib/$f") bytes sha256 $(sha256sum < "$HERE/lib/$f" | cut -d' ' -f1)"
  done
  echo "comparison with the stock files (tests/code_compare.py: every code region - each local and global function"
  echo "of the unstripped build and the code between them - instructions, branch targets and literals resolved;"
  echo "unwind tables, RW segment, .rodata; differing regions must be in tests/code_allowlist.txt with their bytes):"
  sed 's/^/  /' "$W/code.txt"
} > "$HERE/build-info.txt"
echo "== built:"
sed 's/^/   /' "$HERE/lib/SHA256SUMS"
