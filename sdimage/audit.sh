#!/bin/bash
# Audit the built rootfs image (run in WSL): what it contains, what runs, and that no
# backdoor / remote-shell / cloud-agent pieces remain.
set -u
IMG=/mnt/c/cctv-1/sdimage/out/rootfs.sq
W=$(mktemp -d)
unsquashfs -q -no-xattrs -d "$W/r" "$IMG" >/dev/null
R="$W/r"
echo "== image: $(stat -c %s "$IMG") bytes, $(find "$R" | wc -l) entries"
echo "== setuid/setgid files:"; find "$R" -perm /6000 -type f | sed "s#$R##" | sed 's/^/   /'; echo "   (end)"
echo "== init scripts that run at boot (/etc/init.d/S??*):"
ls "$R"/etc/init.d/ | sed 's/^/   /'
echo "== inittab entries:"; grep -v '^#' "$R/etc/inittab" | grep -v '^$' | sed 's/^/   /'
echo "== applet links for network servers / shells (should be none):"
for a in telnetd tftpd ftpd httpd nc netcat udhcpd sshd inetd dhcprelay route; do
  p=$(find "$R" -name "$a" 2>/dev/null); [ -n "$p" ] && echo "   PRESENT: $p" | sed "s#$R##"
done; echo "   (end)"
echo "== SSH server (expected: Dropbear, started by S95ssh only with ssh=1 + a key; public keys only):"
for p in usr/sbin/dropbear usr/sbin/dropbearkey usr/bin/scp etc/init.d/S95ssh usr/sbin/cctv-ssh-confirm; do
  if [ -e "$R/$p" ]; then echo "   /$p -> $(readlink "$R/$p" || echo file)"; else echo "   MISSING: /$p"; fi
done
# turning SSH on needs a button press within onvifd's 2-minute window; only tests may shorten it
hits=$(grep -rlI -- CCTV_SSH_CONFIRM_MS "$R" 2>/dev/null | sed "s#$R##" | tr '\n' ' ')
echo "   text files setting the test-only CCTV_SSH_CONFIRM_MS (should be none): ${hits:-none}"
# a pause of 60 s between pan/tilt calibration runs (each grinds the end stops); only tests may shorten it
hits=$(grep -rlI -- CCTV_PTZ_CAL_GAP_MS "$R" 2>/dev/null | sed "s#$R##" | tr '\n' ' ')
echo "   text files setting the test-only CCTV_PTZ_CAL_GAP_MS (should be none): ${hits:-none}"
qemu-arm-static "$R/usr/sbin/dropbear" -V 2>&1 | sed 's/^/   /'
for a in kex sig cipher mac; do echo "   $a: $(qemu-arm-static "$R/usr/sbin/dropbear" -Q $a 2>&1 | tr '\n' ' ')"; done
echo "== backdoor / cloud markers in any file (text and binaries):"
for m in godmode passwd_god enableGodMode telnetd remote_console cmd_exe SwannAgent P2PTunnel \
         "nc -l" tftpd iperf3 8188_sta.sh "agent/config" dev.ini; do
  hits=$(grep -rlaF -- "$m" "$R" 2>/dev/null | sed "s#$R##" | tr '\n' ' ')
  printf '   %-16s %s\n' "$m" "${hits:-none}"
done
echo "== accounts:"; sed 's/^/   /' "$R/etc/shadow"
echo "== scripts referencing busybox route / resolv (containment):"
grep -rlE 'route|resolv' "$R/etc" | sed "s#$R##" | sed 's/^/   /'
rm -rf "$W"
