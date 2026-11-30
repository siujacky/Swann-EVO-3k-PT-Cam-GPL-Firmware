#!/bin/sh
# SPDX-License-Identifier: GPL-2.0-only
# The module-loading lines of overlay/etc/init.d/S97media with INTEGRATION.md's diff applied,
# verbatim (between the markers): ours first, with the two stock insmod lines kept unchanged as
# the fallback (other components' tests anchor on them). run_tests.sh runs this file with the
# camera's BusyBox inside the qemu guest to test the fallback and the crash guard;
# integration/make_diffs.sh makes INTEGRATION.md's diff from it.
# --- begin S97media block
    # pan/tilt + IR-cut (motor) and the vendor app's /dev/gpio (gpio_driver): cctv-sd's own GPL
    # modules with the same interface (/lib/modules/cctv, built by sdimage/kmod) come first. The
    # stock ones (the two insmod lines at the end) are loaded instead when ours cannot be loaded,
    # when /mnt/persist/cctv/kmod-stock exists (back to the stock modules without a new image:
    # touch it and reboot; a factory reset removes it), and for one boot after a boot with ours
    # that ended within 10 minutes (crash guard: an oops reboots the camera 10 s later, so a crash
    # at every start would be a reboot loop). kmod-trying exists from here until 10 minutes of
    # uptime, so any shorter boot (a crash, a power cut, but also a reboot: inittab unmounts
    # /mnt/persist before anything could remove the file) makes the next boot use the stock ones;
    # the boot after that tries ours again. A RAM-test or maintenance boot (console=ttyAMA0) has
    # no guard: someone is watching it, and the boot after it is a normal one again.
    kmod_why=
    kmod_try=/mnt/persist/cctv/kmod-trying
    if [ -e /mnt/persist/cctv/kmod-stock ]; then
      kmod_why="/mnt/persist/cctv/kmod-stock exists"
    else
      case " $(cat /proc/cmdline) " in
        *" console=ttyAMA0"*) ;;
        *) if [ -e $kmod_try ]; then
             rm -f $kmod_try; sync -f /mnt/persist
             kmod_why="crash guard: the last boot with ours ended within 10 minutes"
             echo "cctv-sd: kmod: $kmod_why, stock modules for this boot" > /dev/kmsg
           elif : > $kmod_try; then
             sync -f /mnt/persist
             ( sleep 600; rm -f $kmod_try; sync -f /mnt/persist ) < /dev/null > /dev/null 2>&1 &
           fi ;;
      esac
    fi
    kmod_ours() {   # <module>: 0 when ours is loaded, else 1 and the stock one (next line) loads
      [ -z "$kmod_why" ] && [ -f /lib/modules/cctv/$1.ko ] && insmod /lib/modules/cctv/$1.ko && return 0
      echo "[sd] media: $1: using the stock module${kmod_why:+ ($kmod_why)}"
      return 1
    }
    kmod_ours gpio_driver ||
    insmod /mnt/data/modules/gpio_driver.ko
    kmod_ours motor ||
    insmod /mnt/data/modules/motor.ko
# --- end S97media block
