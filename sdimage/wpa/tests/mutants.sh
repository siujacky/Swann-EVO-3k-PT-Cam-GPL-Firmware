#!/bin/bash
# Do the tests have teeth? Builds deliberately broken variants of the shipped binary (same verified
# source tree, same compiler and flags as build_wpa.sh, one change each) and runs the suite that
# must catch each one. Every mutant has to FAIL its suite; the script fails if one passes.
#   wsl -d Ubuntu-24.04 -- bash /mnt/c/cctv-1/sdimage/wpa/tests/mutants.sh [host|radio|all]
# Needs a finished build_wpa.sh run (its work tree) and, for the radio mutants, run_hwsim.sh's
# test kernel / qemu / peers (built on demand).
#   no-wext          CONFIG_DRIVER_WEXT removed: S99network's `-D wext` fallback     -> host_tests.sh
#   no-stdout-debug  CONFIG_NO_STDOUT_DEBUG=y (as the stock build): no diagnostics  -> host_tests.sh
#   no-ctrl-iface    CONFIG_CTRL_IFACE removed: onvifd / cctv-wpa get no answers     -> host_tests.sh
#   no-ap            CONFIG_AP removed: no setup hotspot                             -> run_hwsim.sh setup
#   no-tkip          CONFIG_NO_TKIP=y: old WPA / WPA2-with-TKIP-group routers         -> run_hwsim.sh routers
#   bad-hmac         HMAC-SHA1 inner pad 0x36 -> 0x37 (a crypto bug): the 4-way
#                    handshake against the OpenSSL access point must fail            -> run_hwsim.sh home
#   no-gtk-rekey     RSN group key handshake message 1/2 ignored: a router's group
#                    key renewal is never answered (joins still work)                -> run_hwsim.sh rekey
#   gtk-keyidx       every group key installed under key index 1: the handshakes all
#                    complete, but after a renewal the router sends with index 2      -> run_hwsim.sh rekey
#   filter-on        build_wpa.sh's source change undone (2.12's default: the
#                    hole-196 filter on for every network)                            -> run_hwsim.sh home
set -u
here=$(cd "$(dirname "$0")" && pwd)
C=$(cd "$here/.." && pwd)
WROOT=${WPA_WORK:-$HOME/cctv-wpa}
W=$WROOT/arm-2.12
NL_COMMIT=40493a655d8caa2ccf5206dde1e733abe2920432
S0=$W/src-hostap/wpa_supplicant-2.12
[ -d "$S0/wpa_supplicant" ] && [ -x "$W/tools/zcc" ] && [ -f "$W/nl/libnl-tiny.a" ] \
  || { echo "run build_wpa.sh first (work tree $W)"; exit 2; }
WHICH=${1:-all}
M=$WROOT/mutants
mkdir -p "$M"
build() {      # $1 name, $2 config edit (sed script or "+LINE"), $3 optional source patch (python)
  local d="$M/$1"
  rm -rf "$d"; mkdir -p "$d"
  cp -a "$S0" "$d/src"
  rm -rf "$d/src/build" "$d/src/wpa_supplicant/wpa_supplicant"
  cp "$C/wpa_supplicant.config" "$d/src/wpa_supplicant/.config"
  case "$2" in
    +*) echo "${2#+}" >> "$d/src/wpa_supplicant/.config" ;;
    "") ;;
    *)  sed -i "$2" "$d/src/wpa_supplicant/.config" ;;
  esac
  if [ -n "${3:-}" ]; then python3 -I -c "$3" "$d/src" || return 1; fi
  ( cd "$d/src/wpa_supplicant" &&
    CFLAGS="-MMD -Wall -Os -ffunction-sections -fdata-sections -fstack-protector-strong -ffile-prefix-map=$d=/build" \
    LDFLAGS="-static -Wl,--gc-sections -L$W/nl -s" \
    make -j"$(nproc)" V=1 CC="$W/tools/zcc" LDO="$W/tools/zcc" RANLIB="$W/tools/zranlib" PKG_CONFIG=true \
      EXTRA_CFLAGS="-I$W/src-nl/libnl-tiny-$NL_COMMIT/include" wpa_supplicant > "$d/make.log" 2>&1 ) \
    || { tail -n 20 "$d/make.log"; return 1; }
  cp "$d/src/wpa_supplicant/wpa_supplicant" "$d/wpa_supplicant"
  rm -rf "$d/src"
}
HMAC_PATCH='
import sys
p = sys.argv[1] + "/src/crypto/sha1.c"
s = open(p).read()
a = "\t\tk_pad[i] ^= 0x36;\n"
assert s.count(a) == 1, "sha1.c changed"
open(p, "w").write(s.replace(a, "\t\tk_pad[i] ^= 0x37;\n"))
'
NO_GTK_REKEY_PATCH='
import sys
p = sys.argv[1] + "/src/rsn_supp/wpa.c"
s = open(p).read()
i = s.index("static void wpa_supplicant_process_1_of_2(struct wpa_sm *sm,")
a = "\tif (!sm->msg_3_of_4_ok && !wpa_fils_is_completed(sm) &&\n"
j = s.index(a, i)
assert j - i < 600, "wpa.c changed"
open(p, "w").write(s[:j] + "\tif (sm) return; /* MUTANT: RSN group key message 1/2 ignored */\n" + s[j:])
'
GTK_KEYIDX_PATCH='
import sys
p = sys.argv[1] + "/src/rsn_supp/wpa.c"
s = open(p).read()
a = "broadcast_ether_addr,\n\t\t\t\t  gd->keyidx, gd->tx, key_rsc, gd->key_rsc_len,\n\t\t\t\t  _gtk, gd->gtk_len, KEY_FLAG_GROUP_RX)"
assert s.count(a) == 1, "wpa.c changed"
open(p, "w").write(s.replace(a, a.replace("gd->keyidx, gd->tx", "1 /* MUTANT: always key index 1 */, gd->tx")))
'
FILTER_ON_PATCH='
import sys
p = sys.argv[1] + "/wpa_supplicant/config.c"
s = open(p).read()
a = "\tssid->drop_unicast_ip_in_l2_multicast = false;\n"
assert s.count(a) == 1, "build_wpa.sh source change not in the work tree"
open(p, "w").write(s.replace(a, "\tssid->drop_unicast_ip_in_l2_multicast = true;\n"))
'
declare -A SUITE=([no-wext]=host [no-stdout-debug]=host [no-ctrl-iface]=host [no-ap]="radio setup"
                  [no-tkip]="radio routers" [bad-hmac]="radio home" [no-gtk-rekey]="radio rekey"
                  [gtk-keyidx]="radio rekey" [filter-on]="radio home")
declare -A EDIT=([no-wext]='/^CONFIG_DRIVER_WEXT=y$/d' [no-stdout-debug]='+CONFIG_NO_STDOUT_DEBUG=y'
                 [no-ctrl-iface]='/^CONFIG_CTRL_IFACE=y$/d' [no-ap]='/^CONFIG_AP=y$/d' [no-tkip]='+CONFIG_NO_TKIP=y')
declare -A PATCH=([bad-hmac]="$HMAC_PATCH" [no-gtk-rekey]="$NO_GTK_REKEY_PATCH" [gtk-keyidx]="$GTK_KEYIDX_PATCH"
                  [filter-on]="$FILTER_ON_PATCH")
order="no-wext no-stdout-debug no-ctrl-iface no-ap no-tkip bad-hmac no-gtk-rekey gtk-keyidx filter-on"
[ -z "${MUTANTS:-}" ] || order=$MUTANTS                 # e.g. MUTANTS="no-gtk-rekey gtk-keyidx"
bad=0
summary=""
for m in $order; do
  [ -n "${SUITE[$m]:-}" ] || { echo "== mutant $m: unknown"; bad=1; summary="$summary\n  $m: UNKNOWN"; continue; }
  set -- ${SUITE[$m]}
  kind=$1
  [ "$WHICH" = all ] || [ "$WHICH" = "$kind" ] || continue
  echo "== mutant $m"
  build "$m" "${EDIT[$m]:-}" "${PATCH[$m]:-}" \
    || { echo "   build failed"; bad=1; summary="$summary\n  $m: BUILD FAILED"; continue; }
  if [ "$kind" = host ]; then
    out=$(bash "$here/host_tests.sh" "$M/$m/wpa_supplicant" --not-shipped 2>&1); rc=$?
  else
    out=$(bash "$here/hwsim/run_hwsim.sh" "$M/$m/wpa_supplicant" "$2" 2>&1); rc=$?
  fi
  fails=$(printf '%s\n' "$out" | grep -E '^(HWSIM: )?FAIL ' | sed 's/^HWSIM: //' | cut -c1-110)
  nf=$(printf '%s\n' "$fails" | grep -c . || true)
  if [ "$rc" != 0 ] && [ "$nf" -gt 0 ]; then
    echo "   caught: suite failed with $nf failing check(s), e.g.:"; printf '%s\n' "$fails" | head -n 4 | sed 's/^/     /'
    summary="$summary\n  $m: caught ($nf failing checks)"
  else
    echo "   NOT CAUGHT (rc $rc)"; bad=1; summary="$summary\n  $m: NOT CAUGHT"
  fi
done
printf "== mutants:%b\n" "$summary"
[ $bad = 0 ] && echo "ALL MUTANTS CAUGHT" || echo "SOME MUTANTS NOT CAUGHT"
exit $bad
