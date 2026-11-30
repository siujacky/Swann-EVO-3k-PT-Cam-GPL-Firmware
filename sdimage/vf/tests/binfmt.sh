#!/bin/sh
# SPDX-License-Identifier: MIT
# binfmt.sh on|off - register / remove qemu-arm in binfmt_misc (flag F: the interpreter is opened now,
# so ARM programs run inside a chroot). Needed by init_switch.sh, which runs the test rootfs' own
# ARM BusyBox with its init scripts in a chroot. Run as root in WSL:
#     wsl -d Ubuntu-24.04 -u root -- sh /mnt/c/cctv-1/sdimage/vf/tests/binfmt.sh on
# 'off' removes the entry again (run_all.sh does both).
B=/proc/sys/fs/binfmt_misc
case "$1" in
  on)
    [ -e $B/register ] || mount -t binfmt_misc binfmt_misc $B
    [ -e $B/vf-qemu-arm ] && exit 0
    Q=$(command -v qemu-arm-static) || { echo "qemu-arm-static missing"; exit 1; }
    printf ':vf-qemu-arm:M::\\x7f\\x45\\x4c\\x46\\x01\\x01\\x01\\x00\\x00\\x00\\x00\\x00\\x00\\x00\\x00\\x00\\x02\\x00\\x28\\x00:\\xff\\xff\\xff\\xff\\xff\\xff\\xff\\x00\\xff\\xff\\xff\\xff\\xff\\xff\\xff\\xff\\xfe\\xff\\xff\\xff:%s:F\n' "$Q" > $B/register
    cat $B/vf-qemu-arm | head -3
    ;;
  off)
    [ -e $B/vf-qemu-arm ] && echo -1 > $B/vf-qemu-arm
    echo "removed"
    ;;
  *) echo "usage: binfmt.sh on|off"; exit 2 ;;
esac
