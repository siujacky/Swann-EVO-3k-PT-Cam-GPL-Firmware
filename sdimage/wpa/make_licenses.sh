#!/bin/bash
# Regenerates sdimage/wpa/LICENSES from the verified sources of the last shipped build
# (build_wpa.sh's work tree), the pinned zig toolchain (musl's COPYRIGHT, zig's LICENSE) and the
# FSF LGPL-2.1 text from Debian/Ubuntu base-files (/usr/share/common-licenses/LGPL-2.1).
#   wsl -d Ubuntu-24.04 -- bash /mnt/c/cctv-1/sdimage/wpa/make_licenses.sh
set -euo pipefail
B=${WPA_WORK:-$HOME/cctv-wpa}/arm-2.12
[ -f "$B/wpa_supplicant.unstripped" ] || { echo "run build_wpa.sh first ($B)"; exit 2; }
N=$B/src-nl/libnl-tiny-40493a655d8caa2ccf5206dde1e733abe2920432
ZL=$(ls -d "${ZIG_VENV:-$HOME/cctv-zig}"/lib/python3*/site-packages/ziglang)
syms=$(readelf -sW $B/wpa_supplicant.unstripped | awk '$4=="FUNC"{print $8}')
echo "unl_ functions linked: $(grep -c '^unl_' <<< "$syms" || true); nl_/genl_ functions linked: $(grep -cE '^(nl_|nla_|nlmsg_|genl_)' <<< "$syms")"
O=$(cd "$(dirname "$0")" && pwd)/LICENSES
{
cat <<'HDR'
Licences of /bin/wpa_supplicant as built by sdimage/wpa/build_wpa.sh
=====================================================================

The binary is one static ARM executable. It contains:

  component                     version / source                                  SPDX
  ----------------------------  ------------------------------------------------  ----------------
  wpa_supplicant (hostap)       2.12, w1.fi release tarball (sha256 08e23937...)  BSD-3-Clause
  libnl-tiny (OpenWrt)          git 40493a655d8c (tar sha256 baf2ff24...)          LGPL-2.1-only
  musl libc (bundled with zig)  zig 0.17.1 (ziglang wheel sha256 ea6cc5d8...)      MIT
  compiler-rt (zig's)           zig 0.17.1                                        MIT

Modified source: build_wpa.sh changes one line of the hostap release before it builds it
(wpa_supplicant/config.c, wpa_config_set_network_defaults(): drop_unicast_ip_in_l2_multicast
true -> false, i.e. 2.11's default; recorded in build-info.txt). libnl-tiny is not modified.

hostap's internal crypto (SHA-1/SHA-256/MD5/AES/RC4 code) is part of the hostap release and
covered by its BSD licence. libtommath (CONFIG_INTERNAL_LIBTOMMATH) is NOT linked: no bignum code
is used without EAP / WPS / SAE (checked: no mp_* functions in the unstripped binary). Of
libnl-tiny only Thomas Graf's LGPL-2.1 files are linked (attr, msg, nl, socket, genl*, cache*,
handlers, object, error); unl.c (OpenWrt's addition, no licence header) is not linked.

How the obligations are met
  * BSD-3-Clause (hostap): the copyright notice, conditions and disclaimer are reproduced below
    (condition 2: "in the documentation and/or other materials provided with the distribution").
    Optional: ship this file in the image too (see INTEGRATION.md, "Licences").
  * LGPL-2.1 (libnl-tiny, linked statically): the complete corresponding source of the library
    is kept next to the binary: sdimage/wpa/src/libnl-tiny-40493a655d8c.tar.gz (the pinned
    commit as `git archive`, gzip -n; its uncompressed tar has the sha256 pinned in
    build_wpa.sh). The "work that uses the library" is available as source too, so a user can
    relink with a modified libnl-tiny (LGPL-2.1 section 6(a)): hostap's source
    (sdimage/wpa/src/wpa_supplicant-2.12.tar.gz + its .asc signature), the build configuration
    (wpa_supplicant.config) and the build script (build_wpa.sh: replace src/libnl-tiny-*.tar.gz
    and its pinned hash, run it again). Keep sdimage/wpa/src/ with every image you hand out.
  * MIT (musl, compiler-rt): the copyright and permission notices are reproduced below.
  * No third-party TLS / crypto library is linked: all crypto is hostap's own code.

HDR
echo
echo "=============================================================================="
echo "1. wpa_supplicant / hostap 2.12 -- BSD-3-Clause (from the release's README)"
echo "=============================================================================="
sed -n '1,8p' $B/src-hostap/wpa_supplicant-2.12/README
echo
sed -n '/^License$/,/^OF THIS SOFTWARE, EVEN IF ADVISED OF THE POSSIBILITY OF SUCH DAMAGE\.$/p' $B/src-hostap/wpa_supplicant-2.12/README
echo
echo "=============================================================================="
echo "2. libnl-tiny -- LGPL-2.1-only"
echo "=============================================================================="
echo "Copyright notices in the linked source files:"
grep -rhoE "Copyright \(c\) [0-9-]+ [^<*]+<[^>]+>" $N/*.c $N/include | sort -u | sed 's/^/  /'
echo "File header (e.g. attr.c):"
sed -n '2,10p' $N/attr.c
echo
echo "GNU LESSER GENERAL PUBLIC LICENSE, version 2.1 (full text):"
echo
cat /usr/share/common-licenses/LGPL-2.1
echo
echo "=============================================================================="
echo "3. musl libc (as bundled with zig 0.17.1) -- MIT (its COPYRIGHT file)"
echo "=============================================================================="
cat $ZL/lib/libc/musl/COPYRIGHT
echo
echo "=============================================================================="
echo "4. zig 0.17.1 (compiler-rt linked into the binary) -- MIT (zig's LICENSE)"
echo "=============================================================================="
cat $ZL/LICENSE
} > $O
sed -i 's/\r$//' $O
wc -c $O; sha256sum $O
