#!/bin/bash
# Run the image's patched BusyBox under qemu with the camera's own uClibc: the network
# servers must be gone, and every applet the boot scripts use must still resolve.
IMG=/mnt/c/cctv-1/sdimage/out/rootfs.sq
W=$(mktemp -d)
unsquashfs -q -no-xattrs -d "$W/r" "$IMG" >/dev/null
BB="qemu-arm-static -L $W/r $W/r/bin/busybox"
echo "--- servers (must be gone):"
for a in telnetd tftpd udhcpd; do printf '   %-8s %s\n' "$a" "$($BB $a 2>&1 | head -n 1)"; done
echo "--- applets used by the image (must resolve):"
bad=0
for a in sh ash cat cp mv rm ls ln mkdir chmod echo sed grep cmp md5sum sleep kill killall ps \
         mount umount mdev ifconfig udhcpc wget svlogd sync reboot hostname insmod devmem tail \
         awk cut tr date printf expr test true false head stat; do
  out=$($BB $a --nonexistent-option-xyz 2>&1 </dev/null | head -n 1)
  case "$out" in *"applet not found"*) echo "   MISSING: $a"; bad=1 ;; esac
done
[ $bad = 0 ] && echo "   all present"
rm -rf "$W"
