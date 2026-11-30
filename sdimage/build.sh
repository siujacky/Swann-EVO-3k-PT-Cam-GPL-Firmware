#!/bin/bash
# Build the cctv-sd SD-boot image: stock rootfs + overlay, cloud/backdoor parts removed.
# Run inside WSL:   bash /mnt/c/cctv-1/sdimage/build.sh
# Output:           /mnt/c/cctv-1/sdimage/out/{zImage,rootfs.sq,SHA256SUMS}
# Test builds:      OUT=<dir> WORK=<dir> bash /mnt/c/cctv-1/sdimage/build.sh
#                   (both default to the paths above / below; only WORK/root is ever deleted)
set -euo pipefail

HERE=/mnt/c/cctv-1/sdimage
STOCK=/mnt/c/cctv-1/dump/sd
WORK="${WORK:-$HOME/cctv-sdimage}" # native ext4 keeps symlinks/modes intact
OUT="${OUT:-$HERE/out}"
R="$WORK/root"
MAX_INITRD=$((0x200000))           # stock bootarg_initrd_size (2 MiB)

for d in "$WORK" "$OUT"; do
    case "$d" in /?*) ;; *) echo "ERROR: WORK and OUT must be absolute paths (got '$d')"; exit 1 ;; esac
done
[ "$OUT" = "$HERE/out" ] && [ "$WORK" = "$HOME/cctv-sdimage" ] || echo "== test build: OUT=$OUT WORK=$WORK"
rm -rf "$R"; mkdir -p "$WORK" "$OUT"
unsquashfs -q -no-xattrs -d "$R" "$STOCK/rootfs.bin" >/dev/null

echo "== removing"
for f in etc/init.d/S03userchk etc/init.d/S08login_pwd etc/init.d/S03check_mem \
         etc/init.d/S20silent_rules etc/init.d/S80ota_handler etc/init.d/S82watchdog usr/sbin/telnetd usr/sbin/tftpd usr/sbin/udhcpd \
         usr/sbin/dhcprelay usr/bin/telnet usr/bin/tftp sbin/route \
         etc/passwd_god etc/passwd_normal etc/passwd- tmp/passwd bin/fw_setenv \
         bin/iperf3 bin/sdcard_handler.sh bin/streambypass.sh bin/line2file bin/logger.sh \
         bin/watchdog etc/udhcpc.sh usr/share/udhcpc/default.script \
         etc/udhcpd.conf etc/udhcpd_100_1.conf etc/udhcpd_1_1.conf; do
    if [ -e "$R/$f" ] || [ -L "$R/$f" ]; then rm -f "$R/$f"; echo "   - /$f"; fi
done
for f in "$R"/root/*.sh; do [ -e "$f" ] && rm -f "$f" && echo "   - /root/$(basename "$f")"; done
# dead stock files (STOCK_AUDIT.md step 1 #4 + #5): firmware for a Wi-Fi chip this camera does not
# have (rtl8192cu; nothing asks for it: the built-in 8188fu driver carries its own), a linker
# script and a C library name that nothing loads (readelf over rootfs, app and data: no NEEDED
# libc.so.1 and no libgcc_s.so, no such string either), the vendor banner (no login shows it), a
# stale static mount table, the vendor rootfs version tag and a placeholder under the /run tmpfs
# (no program or script names any of them)
for f in lib/firmware/rtlwifi/rtl8192cufw_TMSC.bin lib/libgcc_s.so lib/libc.so.1 \
         etc/motd etc/mtab etc/fs-version run/.keep; do
    if [ -e "$R/$f" ] || [ -L "$R/$f" ]; then rm -f "$R/$f"; echo "   - /$f"; fi
done
if [ -d "$R/lib/firmware/rtlwifi" ]; then rmdir "$R/lib/firmware/rtlwifi"; echo "   - /lib/firmware/rtlwifi/"; fi
# BusyBox reads /proc/mounts itself; uClibc falls back to /etc/mtab only when /proc/mounts fails
ln -s /proc/mounts "$R/etc/mtab"
echo "   ~ /etc/mtab -> /proc/mounts"
# BusyBox: replace the vendor's dynamic 1.27.2 with our static 1.38.0 (no network
# servers or logins compiled in). Old applet links are removed, new ones generated
# from the binary's own list; `route` is deliberately not linked (scripts call
# `busybox route`, so the vendor app cannot add a route through a PATH lookup).
BB="$HERE/busybox"
if grep -qE '(^|/)(telnetd|ftpd|tftpd|httpd|nc|inetd|udhcpd|dnsd|login|getty|su|passwd)$' "$BB/applets.txt"; then
    echo "ERROR: new busybox contains a server/login applet"; exit 1
fi
if grep -qvE '^(usr/)?s?bin/' "$BB/applets.txt"; then
    echo "ERROR: applets.txt must list install paths (bin/sh ...): rebuild busybox with FEATURE_INSTALLER"; exit 1
fi
find "$R" -type l | while read -r l; do
    case "$(readlink "$l")" in *busybox) rm -f "$l" ;; esac
done
install -m 755 "$BB/busybox" "$R/bin/busybox"
n=0
while read -r p; do
    [ "$p" = "sbin/route" ] && continue
    case "$p" in bin/busybox|"") continue ;; esac
    mkdir -p "$R/$(dirname "$p")"
    rel=$(dirname "$p" | sed 's#[^/]*#..#g')
    ln -sf "$rel/bin/busybox" "$R/$p"
    n=$((n + 1))
done < <(sed 's#^/##' "$BB/applets.txt")
echo "   ~ /bin/busybox: BusyBox $(qemu-arm-static "$R/bin/busybox" 2>&1 | sed -n '1s/^BusyBox \(v[0-9.]*\).*/\1/p') static, $n applet links"
# every essential path must resolve to busybox inside the tree (a missing /bin/sh or
# /sbin/init would leave the camera unbootable)
for p in bin/sh sbin/init bin/mount bin/umount sbin/mdev sbin/ifconfig sbin/insmod bin/sleep \
         bin/sed bin/grep usr/bin/awk usr/bin/killall sbin/reboot usr/sbin/svlogd sbin/udhcpc usr/bin/wget; do
    t=$(readlink -f "$R/$p" 2>/dev/null || true)
    [ "$t" = "$(readlink -f "$R/bin/busybox")" ] || { echo "ERROR: /$p does not resolve to /bin/busybox"; exit 1; }
done
stray=$(find "$R" -maxdepth 1 -type l -lname '*busybox' | wc -l)
[ "$stray" = 0 ] || { echo "ERROR: $stray applet links at / (wrong install paths)"; exit 1; }
# the vendor app's C++ runtime now lives in the app partition (/mnt/app/lib)
rm -f "$R"/lib/libstdc++.so* "$R"/lib/libthread_db* "$R/linuxrc"
echo "   - /lib/libstdc++*, /lib/libthread_db*, /linuxrc (moved / not needed)"
mkdir -p "$R/mnt/persist"

echo "== overlay"
( cd "$HERE/overlay" && find . -type f ) | sort | while read -r f; do
    f=${f#./}
    mkdir -p "$(dirname "$R/$f")"
    sed 's/\r$//' "$HERE/overlay/$f" > "$R/$f"     # CRLF-safe copy
    echo "   + /$f"
done
chmod 755 "$R"/etc/init.d/* "$R/bin/fw_setenv" "$R/sbin/maint-shell" "$R/etc/udhcpc-lan.script" \
          "$R/usr/sbin/cctv-factory-reset" "$R/usr/sbin/cctv-ssh-confirm"
chmod 644 "$R/etc/inittab" "$R/etc/sd-image-version" "$R/etc/profile"
chmod 600 "$R/etc/shadow"
chmod 644 "$R/etc/hostname" "$R/etc/hosts" "$R/etc/group" "$R/etc/mdev.conf"
# no SD hotplug handler: the stock mdev rule ran a script that re-partitions and formats cards,
# so the overlay ships an empty /etc/mdev.conf (no rules)
[ -f "$R/etc/mdev.conf" ] && [ ! -s "$R/etc/mdev.conf" ] || { echo "ERROR: /etc/mdev.conf must be empty"; exit 1; }
# the overlay's own S00devs / S01udev / S04gpio replace the stock ones (same names)
for s in S00devs S01udev S04gpio; do
    grep -q '^# cctv-sd' "$R/etc/init.d/$s" || { echo "ERROR: /etc/init.d/$s is still the stock script"; exit 1; }
done

echo "== wireless regulatory database (byte-exact copy; fetched and verified by regdb/build_regdb.sh)"
( cd "$HERE/regdb" && sha256sum --quiet -c SHA256SUMS ) || { echo "ERROR: regdb/ does not match regdb/SHA256SUMS"; exit 1; }
install -d "$R/lib/firmware"
install -m 644 "$HERE/regdb/regulatory.db" "$HERE/regdb/regulatory.db.p7s" "$HERE/regdb/LICENSE.wireless-regdb" \
        "$R/lib/firmware/"
echo "   + /lib/firmware/{regulatory.db,regulatory.db.p7s,LICENSE.wireless-regdb} ($(sed -n 1p "$HERE/regdb/build-info.txt" | cut -d' ' -f1-2), ISC)"

echo "== kernel modules (byte-exact copy; built by kmod/build_kmod.sh, loaded by S97media)"
# cctv-sd's own GPL-2.0 motor.ko + gpio_driver.ko (STOCK_AUDIT.md step 2 #6, kmod/INTEGRATION.md).
# The stock ones stay in the data partition: S97media loads them when ours cannot be loaded, when
# /mnt/persist/cctv/kmod-stock exists, and for one boot after a boot with ours that ended early.
( cd "$HERE/kmod/out" && sha256sum --quiet -c SHA256SUMS ) || { echo "ERROR: kmod/out does not match kmod/out/SHA256SUMS"; exit 1; }
install -d "$R/lib/modules/cctv"
for m in motor gpio_driver; do
    install -m 644 "$HERE/kmod/out/$m.ko" "$R/lib/modules/cctv/$m.ko"
    v=$(tr '\0' '\n' < "$R/lib/modules/cctv/$m.ko" | sed -n 's/^vermagic=//p')
    [ "$v" = "5.10.130 preempt mod_unload ARMv7 thumb2 p2v8 " ] || { echo "ERROR: $m.ko vermagic '$v'"; exit 1; }
done
grep -q '/lib/modules/cctv/' "$R/etc/init.d/S97media" && grep -q 'kmod-trying' "$R/etc/init.d/S97media" ||
    { echo "ERROR: S97media does not load /lib/modules/cctv with the crash guard (kmod/INTEGRATION.md)"; exit 1; }
echo "   + /lib/modules/cctv/{motor,gpio_driver}.ko (GPL-2.0; source and build: kmod/)"

echo "== wpa_supplicant (byte-exact copy; built by wpa/build_wpa.sh: hostap 2.12, static, replaces the stock 2.11)"
# The stock binary is a dynamic uClibc build with GPL-3.0 wolfSSL inside; ours is static musl with
# hostap's own crypto (nl80211 + wext, control socket, AP mode; no EAP / WPS / P2P / SAE). Same path
# and name: S99network, onvifd (proc_running) and bindlocal.so (protected_pid) find it as before.
want=$(sed -n 's/\r$//; s/^binary: [0-9]* bytes, static, stripped, sha256 \([0-9a-f]\{64\}\)$/\1/p' "$HERE/wpa/build-info.txt")
have=$(sha256sum < "$HERE/wpa/wpa_supplicant" | cut -d' ' -f1)
[ -n "$want" ] && [ "$have" = "$want" ] || { echo "ERROR: wpa/wpa_supplicant does not match wpa/build-info.txt"; exit 1; }
install -m 755 "$HERE/wpa/wpa_supplicant" "$R/bin/wpa_supplicant"
v=$(qemu-arm-static "$R/bin/wpa_supplicant" -v 2>&1 | sed -n '1s/^wpa_supplicant v\([0-9.]*\)$/\1/p')
[ "$v" = 2.12 ] || { echo "ERROR: /bin/wpa_supplicant does not run (got '$v')"; exit 1; }
ph=$(readelf -lW "$R/bin/wpa_supplicant")
case "$ph" in *INTERP*) echo "ERROR: /bin/wpa_supplicant is not static"; exit 1 ;; esac
install -d "$R/usr/share/licenses/wpa_supplicant"
install -m 644 "$HERE/wpa/LICENSES" "$R/usr/share/licenses/wpa_supplicant/LICENSES"
echo "   ~ /bin/wpa_supplicant (wpa_supplicant $v, static), + /usr/share/licenses/wpa_supplicant/LICENSES"

echo "== video watermark (byte-exact copy; made with tools/make_logo.py)"
install -d "$R/etc/cctv"
for f in logo_960x720.argb:13536 logo_3k.argb:60800; do
    n=${f%%:*}; want=${f##*:}
    if [ -f "$HERE/logo/$n" ]; then
        [ "$(stat -c %s "$HERE/logo/$n")" = "$want" ] || { echo "ERROR: $n must be $want bytes"; exit 1; }
        install -m 644 "$HERE/logo/$n" "$R/etc/cctv/$n" && echo "   + /etc/cctv/$n"
    fi
done

echo "== C runtime of the vendor programs (byte-exact copy; rebuilt from source by libs/build_libs.sh)"
# uClibc-ng 1.0.48 (libc + ld.so) and GCC 12.4.0's libgcc_s, built as one set (STOCK_AUDIT.md step 2
# #9, libs/INTEGRATION.md): same file names, sonames and links as the stock files they replace
( cd "$HERE/libs/lib" && sha256sum --quiet -c SHA256SUMS ) || { echo "ERROR: libs/lib does not match libs/lib/SHA256SUMS"; exit 1; }
for f in libuClibc-1.0.48.so ld-uClibc-1.0.48.so libgcc_s.so.1; do
    [ -f "$R/lib/$f" ] && [ ! -L "$R/lib/$f" ] || { echo "ERROR: /lib/$f is not a file in the stock rootfs"; exit 1; }
    install -m 755 "$HERE/libs/lib/$f" "$R/lib/$f"
done
for l in ld-uClibc.so.0:ld-uClibc-1.0.48.so ld-uClibc.so.1:ld-uClibc-1.0.48.so libc.so.0:libuClibc-1.0.48.so; do
    [ "$(readlink -f "$R/lib/${l%%:*}")" = "$(readlink -f "$R/lib/${l##*:}")" ] || { echo "ERROR: /lib/${l%%:*} does not lead to ${l##*:}"; exit 1; }
done
echo "   ~ /lib/libuClibc-1.0.48.so, /lib/ld-uClibc-1.0.48.so, /lib/libgcc_s.so.1 (libs/build-info.txt)"

echo "== binaries (byte-exact copy)"
install -m 755 "$HERE/onvif/build/onvifd" "$R/usr/sbin/onvifd" && echo "   + /usr/sbin/onvifd"
install -m 755 "$HERE/onvif/build/bindlocal.so" "$R/lib/bindlocal.so" && echo "   + /lib/bindlocal.so"

echo "== sensor clock/reset helper (byte-exact copy; built by enable_sensor/build.sh, run by S97media)"
# replaces the vendor's /mnt/app/enable_sensor (STOCK_AUDIT.md step 2 #7). Off the PATH on purpose:
# run by hand while the vendor app streams, it would stop the sensor clock under the live ISP.
ES_DIR="$HERE/enable_sensor"
es_sha=$(sed -n 's/^sha256: //p' "$ES_DIR/build-info.txt")
[ -n "$es_sha" ] && [ "$(sha256sum < "$ES_DIR/enable_sensor" | cut -d' ' -f1)" = "$es_sha" ] \
    || { echo "ERROR: enable_sensor/enable_sensor is not the binary enable_sensor/build-info.txt describes"; exit 1; }
install -D -m 755 "$ES_DIR/enable_sensor" "$R/usr/libexec/cctv/enable_sensor"
echo "   + /usr/libexec/cctv/enable_sensor ($(stat -c %s "$R/usr/libexec/cctv/enable_sensor") bytes, static, sha256 ${es_sha:0:16}...)"

echo "== SSH server (byte-exact copy; built by dropbear/build_dropbear.sh, started by S95ssh)"
# one static multi-call binary: the name it is started as picks dropbear / dropbearkey / scp
install -m 755 "$HERE/dropbear/dropbear" "$R/usr/sbin/dropbear"
ln -sf dropbear "$R/usr/sbin/dropbearkey"
ln -sf ../sbin/dropbear "$R/usr/bin/scp"
v=$(qemu-arm-static "$R/usr/sbin/dropbear" -V 2>&1 | sed -n 's/^Dropbear v\([0-9.]*\)$/\1/p')
[ -n "$v" ] || { echo "ERROR: /usr/sbin/dropbear does not run"; exit 1; }
for p in usr/sbin/dropbearkey usr/bin/scp; do
    [ "$(readlink -f "$R/$p")" = "$(readlink -f "$R/usr/sbin/dropbear")" ] || { echo "ERROR: /$p"; exit 1; }
done
echo "   + /usr/sbin/dropbear (Dropbear $v, static), /usr/sbin/dropbearkey, /usr/bin/scp"

echo "== tools (byte-exact copy; built by tools-c/build.sh): wpa_supplicant client, U-Boot env reader"
# STOCK_AUDIT.md step 2 #2 + #3. /bin/iwconfig (Wireless-Tools 29, dynamic uClibc) is dropped: its
# only user, S99network, asks wpa_supplicant's control socket instead (cctv-wpa STATUS). The stock
# /bin/fw_printenv (U-Boot 2020.01 tools, dynamic uClibc) becomes a static read-only reader with the
# same output for its callers (S04gpio and the vendor app: fw_printenv | grep wlan_mac). It reads
# the stock /etc/fw_env.config, so that file stays. LICENSES: the MIT notices (ours, musl, compiler-rt).
TC="$HERE/tools-c"
for p in cctv-wpa fw_printenv; do     # the binaries build-info.txt describes, built from today's sources
    grep -qx "$p: [0-9]* bytes, sha256 $(sha256sum < "$TC/build/$p" | cut -d' ' -f1), source sha256 $(sha256sum < "$TC/$p.c" | cut -d' ' -f1)" "$TC/build/build-info.txt" ||
        { echo "ERROR: tools-c/build/$p is not the build of tools-c/$p.c that tools-c/build/build-info.txt describes (run tools-c/build.sh)"; exit 1; }
done
grep -qx "LICENSES: [0-9]* bytes, sha256 $(sha256sum < "$TC/build/LICENSES" | cut -d' ' -f1)" "$TC/build/build-info.txt" ||
    { echo "ERROR: tools-c/build/LICENSES is not the one tools-c/build/build-info.txt describes (run tools-c/build.sh)"; exit 1; }
rm -f "$R/bin/iwconfig"
install -m 755 "$TC/build/cctv-wpa" "$R/usr/sbin/cctv-wpa"
install -m 755 "$TC/build/fw_printenv" "$R/bin/fw_printenv"
install -d "$R/usr/share/licenses/cctv-tools"
install -m 644 "$TC/build/LICENSES" "$R/usr/share/licenses/cctv-tools/LICENSES"
[ "$(qemu-arm-static "$R/bin/fw_printenv" -v 2>&1)" = "fw_printenv (cctv-sd, read-only; output as U-Boot 2020.01's fw_printenv)" ] ||
    { echo "ERROR: /bin/fw_printenv does not run"; exit 1; }
qemu-arm-static "$R/usr/sbin/cctv-wpa" -h | grep -q '^Usage: cctv-wpa ' || { echo "ERROR: /usr/sbin/cctv-wpa does not run"; exit 1; }
grep -qE '^/dev/mtd1[[:space:]]+0x0+[[:space:]]+0x10000([[:space:]]|$)' "$R/etc/fw_env.config" ||
    { echo "ERROR: /etc/fw_env.config must say /dev/mtd1 0x0 0x10000 (fw_printenv reads it)"; exit 1; }
# no init script may run iwconfig any more: only S99network's lines marked "v0.7 fallback" name
# it, and they run only in an image without cctv-wpa (installed above)
if grep -nE '^[^#]*\biwconfig\b' "$R"/etc/init.d/* | grep -v '# v0.7 fallback$'; then
    echo "ERROR: an init script above runs iwconfig"; exit 1
fi
echo "   - /bin/iwconfig; + /usr/sbin/cctv-wpa ($(stat -c %s "$TC/build/cctv-wpa") bytes), /bin/fw_printenv ($(stat -c %s "$TC/build/fw_printenv") bytes): static"
echo "   + /usr/share/licenses/cctv-tools/LICENSES"

echo "== directory permissions"
# The stock image has group/world-writable directories (/, /etc, /mnt, /root ...). Nothing can
# write to the read-only squashfs anyway, but dropbear only reads authorized_keys when every
# directory on its path (/mnt/persist/cctv/ssh -> /mnt -> /) is root's and not g/o-writable.
n=$(find "$R" -type d -perm /022 | wc -l)
find "$R" -type d -perm /022 -exec chmod go-w {} +
chmod 700 "$R/root"
for d in "$R" "$R/mnt" "$R/mnt/persist"; do
    [ -z "$(find "$d" -maxdepth 0 -perm /022)" ] || { echo "ERROR: $d is group/world-writable"; exit 1; }
done
echo "   ~ go-w on $n directories, /root 0700"

echo "== pack"
mksquashfs "$R" "$OUT/rootfs.sq" -comp xz -b 64K -all-root -noappend -no-xattrs -quiet
size=$(stat -c %s "$OUT/rootfs.sq")
if [ "$size" -gt "$MAX_INITRD" ]; then
    echo "ERROR: rootfs.sq is $size bytes, over the $MAX_INITRD-byte initrd window"; exit 1
fi
cp "$STOCK/kernel.bin" "$OUT/zImage"
# reminder while cctv-sd's own kernel modules (kmod/) have not passed their RAM test; the marker
# file goes once they have (build_kmod.sh writes it again whenever the module bytes change)
if [ -e "$HERE/kmod/RAM-TEST-PENDING" ]; then
    echo "== NOTE: this image contains cctv-sd's own motor.ko / gpio_driver.ko, NOT yet RAM-tested on the"
    echo "   camera: RAM-test it (sdimage/V08_RAMTEST.md) before any flash. Delete"
    echo "   sdimage/kmod/RAM-TEST-PENDING once the test passed."
fi
( cd "$OUT" && sha256sum zImage rootfs.sq > SHA256SUMS )
echo "== done: rootfs.sq $size bytes (limit $MAX_INITRD)"
cat "$OUT/SHA256SUMS"
# reminder while the rootfs step-1 changes (S00devs / S01udev / S04gpio, rcS, S97media, /etc files,
# regdb) have not passed their RAM test on the camera yet; the marker file goes once they have
if [ -e "$HERE/regdb/RAM-TEST-PENDING" ]; then
    echo "== NOTE: this image contains the rootfs step-1 changes, NOT yet RAM-tested on the camera:"
    echo "   RAM-test it (sdimage/V08_RAMTEST.md) before any flash. Without these changes:"
    echo "   sdimage/release/v0.7/rootfs.sq. Delete sdimage/regdb/RAM-TEST-PENDING once the test passed."
fi
