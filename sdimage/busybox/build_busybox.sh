#!/bin/bash
# Build BusyBox (static, musl, ARMv7 hard-float) for the cctv-sd image, in WSL.
#  - zig (pip, private venv) is the cross compiler: no root/apt needed
#  - source tarball verified against busybox.net's published SHA-256
#  - curated applets: what the image and maintenance need; NO network servers
#    (telnetd, ftpd, tftpd, httpd, nc, inetd, udhcpd, dnsd ...) and no login/getty
# Output: /mnt/c/cctv-1/sdimage/busybox/{busybox,busybox.config,applets.txt}
set -euo pipefail
VER=1.38.0
OUT=/mnt/c/cctv-1/sdimage/busybox
W="$HOME/cctv-bb"
Z="$HOME/cctv-zig"

if [ ! -x "$Z/bin/python" ]; then
  python3 -m venv "$Z" && "$Z/bin/pip" install -q ziglang
fi
cat > "$Z/zcc" <<EOF
#!/bin/sh
exec "$Z/bin/python" -m ziglang cc -target arm-linux-musleabihf -mcpu=cortex_a7 "\$@"
EOF
cat > "$Z/zar" <<EOF
#!/bin/sh
exec "$Z/bin/python" -m ziglang ar "\$@"
EOF
chmod +x "$Z/zcc" "$Z/zar"

rm -rf "$W"; mkdir -p "$W/dl"
cd "$W/dl"
curl -fsSLO "https://busybox.net/downloads/busybox-$VER.tar.bz2"
curl -fsSLO "https://busybox.net/downloads/busybox-$VER.tar.bz2.sha256"
echo "== published: $(cat busybox-$VER.tar.bz2.sha256)"
sha256sum -c "busybox-$VER.tar.bz2.sha256"
tar -xjf "busybox-$VER.tar.bz2" -C "$W"
cd "$W/busybox-$VER"

# Feature switches: take every FEATURE_*/ASH_* switch that BusyBox's own defconfig
# turns on (minus a deny list) on top of allnoconfig + our applet list; Kconfig
# dependencies then drop the features of applets we do not build. allnoconfig alone
# silently changes applet behaviour - e.g. without FEATURE_CMDLINE_MODULE_OPTIONS,
# insmod drops all module parameters and the vendor media drivers fail to load.
make -s defconfig >/dev/null
DENY=" FEATURE_WGET_HTTPS FEATURE_WGET_OPENSSL FEATURE_PREFER_APPLETS FEATURE_SH_STANDALONE \
FEATURE_SUID FEATURE_SUID_CONFIG FEATURE_SUID_CONFIG_BITS FEATURE_SUID_CONFIG_QUIET \
FEATURE_UTMP FEATURE_WTMP FEATURE_SYSTEMD FEATURE_HTTPD_BASIC_AUTH FEATURE_TLS_SHA1 "
DEFFEAT=$(sed -n 's/^CONFIG_\(\(FEATURE\|ASH\)_[A-Z0-9_]*\)=y$/\1/p' .config)
make -s allnoconfig >/dev/null
enable() { for o in "$@"; do sed -i "s/^# CONFIG_$o is not set$/CONFIG_$o=y/" .config; grep -q "^CONFIG_$o=" .config || echo "CONFIG_$o=y" >> .config; done; }
# FEATURE_INSTALLER: without it `--list-full` prints bare names instead of bin/sh,
# sbin/init ... (build.sh places the applet links from that list). FLOAT_DURATION:
# the stock S04gpio uses `sleep 0.5`.
enable BUSYBOX FEATURE_INSTALLER FLOAT_DURATION STATIC LFS SHOW_USAGE FEATURE_VERBOSE_USAGE LONG_OPTS FEATURE_DEVPTS FEATURE_PIDFILE \
  SH_IS_ASH ASH ASH_OPTIMIZE_FOR_SIZE ASH_INTERNAL_GLOB ASH_BASH_COMPAT ASH_JOB_CONTROL ASH_ALIAS \
  ASH_GETOPTS ASH_ECHO ASH_PRINTF ASH_TEST ASH_CMDCMD ASH_EXPAND_PRMT FEATURE_SH_MATH \
  FEATURE_EDITING FEATURE_TAB_COMPLETION FEATURE_EDITING_SAVEHISTORY \
  BASENAME CAT CHMOD CHOWN CP CUT DATE DD DF DIRNAME DU ECHO ENV EXPR FALSE HEAD ID INSTALL LN LS \
  MD5SUM SHA256SUM MKDIR MKNOD MKTEMP MV NICE PRINTENV PRINTF PWD READLINK REALPATH RM RMDIR SEQ \
  SLEEP FEATURE_FANCY_SLEEP SORT STAT SYNC TAIL FEATURE_FANCY_TAIL TEE TEST TEST1 TEST2 TIMEOUT \
  TOUCH TR TRUE UNAME UNIQ WC YES FEATURE_DATE_ISOFMT FEATURE_DATE_COMPAT FEATURE_LS_FILETYPES \
  FEATURE_LS_FOLLOWLINKS FEATURE_LS_RECURSIVE FEATURE_LS_SORTFILES FEATURE_LS_TIMESTAMPS \
  FEATURE_LS_USERNAME FEATURE_HUMAN_READABLE CMP \
  AWK SED VI FEATURE_VI_COLON FEATURE_VI_SEARCH FEATURE_VI_SETOPTS \
  FIND FEATURE_FIND_PRINT0 FEATURE_FIND_MTIME FEATURE_FIND_PERM FEATURE_FIND_TYPE FEATURE_FIND_EXEC \
  FEATURE_FIND_SIZE FEATURE_FIND_NOT FEATURE_FIND_PATHS FEATURE_FIND_MAXDEPTH GREP EGREP FGREP \
  FEATURE_GREP_CONTEXT XARGS \
  INIT FEATURE_USE_INITTAB FEATURE_KILL_REMOVED FEATURE_INIT_SCTTY HALT POWEROFF REBOOT \
  INSMOD RMMOD LSMOD \
  DMESG HEXDUMP HD MDEV FEATURE_MDEV_CONF FEATURE_MDEV_EXEC MOUNT FEATURE_MOUNT_FLAGS FEATURE_MOUNT_LOOP \
  FEATURE_MOUNT_FSTAB LOSETUP UMOUNT FEATURE_UMOUNT_ALL MOUNTPOINT MORE \
  DEVMEM LESS \
  IFCONFIG FEATURE_IFCONFIG_STATUS FEATURE_IFCONFIG_HW FEATURE_IFCONFIG_BROADCAST_PLUS ROUTE PING \
  NETSTAT FEATURE_NETSTAT_WIDE FEATURE_NETSTAT_PRG HOSTNAME UDHCPC FEATURE_UDHCP_PORT \
  WGET FEATURE_WGET_LONG_OPTIONS FEATURE_WGET_TIMEOUT \
  FREE KILL KILLALL PIDOF PS FEATURE_PS_WIDE TOP UPTIME WATCH SYSCTL LSOF SVLOGD
yes "" | make -s oldconfig >/dev/null 2>&1 || true
for f in $DEFFEAT; do case "$DENY" in *" $f "*) ;; *) enable "$f" ;; esac; done
# allnoconfig leaves numeric/string knobs at 0/"": restore the BusyBox defaults that
# matter (reverse search needs a history buffer; less with MAXLINES=0 shows nothing;
# udhcpc's slack accepts oversized replies from consumer routers) - and make udhcpc's
# default script the LAN-only one.
setval() { sed -i "s|^CONFIG_$1=.*|CONFIG_$1=$2|" .config; grep -q "^CONFIG_$1=" .config || echo "CONFIG_$1=$2" >> .config; }
setval FEATURE_EDITING_HISTORY 64
setval FEATURE_LESS_MAXLINES 9999999
setval UDHCPC_SLACK_FOR_BUGGY_SERVERS 80
setval UDHCPC_DEFAULT_SCRIPT '"/etc/udhcpc-lan.script"'
setval PID_FILE_PATH '"/var/run"'
setval INIT_TERMINAL_TYPE '"linux"'
yes "" | make -s oldconfig >/dev/null 2>&1 || true
echo "== numeric/string settings:"; grep -E '^CONFIG_[A-Z0-9_]+=[^y]' .config | grep -vE 'CROSS|SYSROOT|EXTRA_(CFLAGS|LDFLAGS|LDLIBS)|PREFIX' | sed 's/^/   /'
for f in FEATURE_CMDLINE_MODULE_OPTIONS FEATURE_IFCONFIG_STATUS FEATURE_MOUNT_FLAGS SH_IS_ASH; do
  grep -q "^CONFIG_$f=y" .config || { echo "ERROR: $f did not survive oldconfig"; exit 1; }
done
echo "== feature switches on: $(grep -cE '^CONFIG_(FEATURE|ASH)_[A-Z0-9_]*=y' .config)"
echo "== TLS / HTTPS client (must be none):"
grep -E '^CONFIG_(TLS|SSL_CLIENT|FEATURE_WGET_HTTPS|FEATURE_WGET_OPENSSL)=y' .config || echo "   none"

echo "== servers / logins compiled in (must be none):"
grep -E '^CONFIG_(TELNETD|FTPD|TFTPD|HTTPD|NC|NETCAT|INETD|UDHCPD|DNSD|DHCPRELAY|LOGIN|GETTY|SU|PASSWD|SSL_CLIENT|SENDMAIL)=y' .config || echo "   none"

make -s -j"$(nproc)" CC="$Z/zcc" AR="$Z/zar" HOSTCC=gcc STRIP=true \
     EXTRA_LDFLAGS="-static -s" busybox 2>&1 | grep -viE 'warning|note:' | tail -n 20 || true
# The link (trylink) produces busybox_unstripped, already stripped by "-s"; with
# STRIP=true the Makefile's strip-into-"busybox" step makes no file - use it directly.
test -x busybox_unstripped
cp busybox_unstripped busybox
mkdir -p "$OUT"
cp busybox "$OUT/busybox"
cp .config "$OUT/busybox.config"
echo "== built: $(stat -c %s busybox) bytes"
qemu-arm-static ./busybox --list-full > "$OUT/applets.txt"
echo "== applets: $(wc -l < "$OUT/applets.txt")"
for p in bin/sh sbin/init bin/mount sbin/mdev sbin/ifconfig; do
  grep -qx "$p" "$OUT/applets.txt" || { echo "ERROR: $p missing from --list-full"; exit 1; }
done
qemu-arm-static ./busybox 2>&1 | sed -n '1p' || true
