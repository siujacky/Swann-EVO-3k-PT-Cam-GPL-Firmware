#!/bin/bash
# Runtime test of S81mount_fs (RAM-test views) and S98tuning (watermark bind), no root needed:
#   bash test_mount.sh <parts dir> <test rootfs.sq> <base rootfs.sq>
#   parts dir: build_parts.sh output (app.sq, data.sq, MANIFEST.*); test rootfs: make_test_rootfs.sh
#   of <base>; base: the rootfs flashed now (sdimage/release/v0.7/rootfs.sq = sdimage/out/rootfs.sq).
# The real scripts run under the real ARM BusyBox (qemu-arm-static) in a chroot of the unpacked
# rootfs, inside a private user + mount + pid namespace (unshare -rmpf), as at boot (/tmp, /run, /var
# are tmpfs). Test-only differences from the camera:
#  - a user namespace cannot mount squashfs: the chroot's /bin/mount is a wrapper that turns
#    "mount -t squashfs -o ro /dev/mtdblock4|6 <dir>" into a read-only bind mount of an unpacked
#    image ("flash"); every other mount call goes to BusyBox mount unchanged
#  - /bin/busybox is a "#!qemu-arm-static" script (no binfmt_misc for ARM without root)
#  - /proc/cmdline is a file bound over the real one: the testboot command line (console=ttyAMA0,
#    from sdimage/logs) or the normal flash boot's (console=null: the stock env, STOCK_AUDIT.md)
# Rootfs variants:
#  rt   the given test rootfs: the base + views; S98tuning = the base's own (v0.7: unconditional bind)
#  rp   a production rootfs with this component's scripts: the base + the overlay's S81mount_fs and
#       S98tuning (what build.sh puts there), packed
#  rt2  make_test_rootfs.sh of rp (its S98tuning is the new one)
#  ro   the base as it is (v0.7 scripts)
# Scenarios (flash = what the camera's app/data partitions hold; boot = kernel command line):
#  A  rt,  testboot, flash = v0.6/v0.7 app+data   -> views equal the new images, read-only
#  A2 rt2, testboot, same flash                   -> views; S98tuning: logo "is ours", no extra bind
#  B  rt,  testboot, one flash file corrupted     -> data view refused, flash used as it is
#  F  rt,  normal boot (no console), old flash    -> no views: plain mounts (flashed by mistake = its base)
#  C  rp,  normal boot, old flash                 -> plain mounts, our logo bind-mounted
#  D  rp,  normal boot, new data flashed          -> plain mounts, no bind (logo is ours)
#  E  ro,  normal boot, new data flashed first    -> logo still ours (flash order data first)
# Then each mutation of the scripts must make its scenario fail (the checks catch broken variants).
# Expected file counts come from the manifests (they change when another component changes the images).
set -u
PARTS=$1 TESTSQ=$2 BASESQ=$3
here=$(cd "$(dirname "$0")" && pwd)
SD=$(cd "$here/../.." && pwd)                       # sdimage
STOCK=/mnt/c/cctv-1/dump/sd
T=$(mktemp -d "$HOME/partsmount.XXXXXX")          # not under /tmp: the namespace mounts over paths
trap 'chmod -R u+rwX "$T" 2>/dev/null; rm -rf "$T"' EXIT
fail=0
say() { printf '%s\n' "$*"; }

say "== preparing"
unsquashfs -q -no-xattrs -d "$T/new_app" "$PARTS/app.sq" >/dev/null || exit 2
unsquashfs -q -no-xattrs -d "$T/new_data" "$PARTS/data.sq" >/dev/null || exit 2
# the camera's current partitions (v0.5 .. v0.7 build_parts.sh): stock files + libstdc++ in app, no Agora in data
unsquashfs -q -no-xattrs -d "$T/st_app" "$STOCK/app.bin" >/dev/null || exit 2
unsquashfs -q -no-xattrs -d "$T/st_root" "$STOCK/rootfs.bin" >/dev/null || exit 2
mkdir -p "$T/old_app/lib"
for f in swann_2505ac enable_sensor program_name; do cp -a "$T/st_app/$f" "$T/old_app/"; done
cp -a "$T/st_root/lib/libstdc++.so.6.0.30" "$T/old_app/lib/"
ln -s libstdc++.so.6.0.30 "$T/old_app/lib/libstdc++.so.6"; ln -s libstdc++.so.6.0.30 "$T/old_app/lib/libstdc++.so"
rm -rf "$T/st_app" "$T/st_root"
unsquashfs -q -no-xattrs -d "$T/old_data" "$STOCK/data.bin" >/dev/null || exit 2
rm -f "$T/old_data/lib/libagora-rtc-sdk.so"; rmdir "$T/old_data/lib"
# the same as the images built at v0.6 and flashed (sdimage/out/{app,data}.sq), if they are still there
for p in app:0b4eabef90859c906a235520ab0396737ce9c2b302fae4cc99f71a41f79dd2fb data:6badf2ec1af4b724bc32fdbcf011f6b9c8fd3c401dc1263df49e976ce9d74a11; do
  n=${p%%:*}; img=$SD/out/$n.sq
  if [ -f "$img" ] && [ "$(sha256sum < "$img" | cut -d' ' -f1)" = "${p#*:}" ]; then
    unsquashfs -q -no-xattrs -d "$T/flashed_$n" "$img" >/dev/null
    a=$(cd "$T/old_$n" && find . -printf '%P %y %l\n' | sort; find . -type f -printf '%P\n' | sort | xargs -d '\n' sha256sum)
    b=$(cd "$T/flashed_$n" && find . -printf '%P %y %l\n' | sort; find . -type f -printf '%P\n' | sort | xargs -d '\n' sha256sum)
    [ "$a" = "$b" ] && say "   flash $n = sdimage/out/$n.sq of v0.6 (the flashed image): identical" \
                    || { say "   FAIL: the emulated flash $n differs from sdimage/out/$n.sq"; fail=1; }
    rm -rf "$T/flashed_$n"
  else
    say "   (sdimage/out/$n.sq is not the v0.6 image any more: flash $n built from the stock dump only)"
  fi
done
cp -a "$T/old_data" "$T/bad_data"
printf 'x' >> "$T/bad_data/PQBin_day_mis4001.bin"          # a camera whose data partition is not what we expect
mkdir -p "$T/ours"; cp "$SD/logo/logo_3k.argb" "$SD/logo/logo_960x720.argb" "$T/ours/"
# kernel command lines: testboot (sdimage/logs/boot-*.log) and the normal boot from flash (console=null)
MTD='mtdparts=sfc:192K(boot)ro,64K(bootargs)ro,3M(kernel)ro,2M(rootfs)ro,3968K(app)ro,1536K(swann)ro,5M(data)ro,384K(config)'
echo "mem=67M console=ttyAMA0,115200 no_console_suspend loglevel=7 root=/dev/ram0 rootfstype=squashfs rw initrd=0x38A08000,0x200000 init=/sbin/init $MTD lpj=9838592 earlyprintk" > "$T/cmdline.testboot"
echo "mem=67M console=null loglevel=7 root=/dev/ram0 rootfstype=squashfs rw initrd=0x38A08000,0x200000 init=/sbin/init $MTD lpj=9838592 earlyprintk" > "$T/cmdline.flash"
# expected view sizes, from the manifests
cnt() { awk -v s="${2:-}" '$1 == "f" && (s == "" || $5 == s)' "$1" | wc -l; }
NA=$(cnt "$PARTS/MANIFEST.app"); NAT=$(cnt "$PARTS/MANIFEST.app" test)
ND=$(cnt "$PARTS/MANIFEST.data"); NDT=$(cnt "$PARTS/MANIFEST.data" test)
say "   manifests: app $NA files ($NAT from the test rootfs), data $ND files ($NDT from the test rootfs)"
VIEW_APP="^\[sd\] app: RAM-TEST view of the new image mounted \($NA files: $NAT from the test rootfs, $((NA - NAT)) from flash, all SHA-256 OK\)$"
VIEW_DATA="^\[sd\] data: RAM-TEST view of the new image mounted \($ND files: $NDT from the test rootfs, $((ND - NDT)) from flash, all SHA-256 OK\)$"
# rp: a production rootfs with this component's two scripts; rt2: its test rootfs
unsquashfs -q -no-xattrs -d "$T/prod" "$BASESQ" >/dev/null || exit 2
for s in S81mount_fs S98tuning; do sed 's/\r$//' "$SD/overlay/etc/init.d/$s" > "$T/prod/etc/init.d/$s"; chmod 755 "$T/prod/etc/init.d/$s"; done
mksquashfs "$T/prod" "$T/prod.sq" -comp xz -b 64K -all-root -noappend -no-xattrs -quiet -no-progress >/dev/null || exit 2
chmod -R u+rwX "$T/prod"; rm -rf "$T/prod"
if bash "$SD/assets/make_test_rootfs.sh" "$T/prod.sq" "$PARTS" "$T/rt2.sq" > "$T/rt2.log" 2>&1; then
  say "   rt2 = make_test_rootfs.sh of the production-style rootfs: $(grep -m1 'S81mount_fs' "$T/rt2.log" | sed 's/^ *//')"
else
  say "   FAIL: make_test_rootfs.sh of the production-style rootfs:"; sed 's/^/     /' "$T/rt2.log"; exit 2
fi

prep_root() {   # <dir> <rootfs.sq>: unpack + make it runnable under qemu
  unsquashfs -q -no-xattrs -d "$1" "$2" >/dev/null || exit 2
  mkdir -p "$1/usr/libexec" "$1/.flash/mtdblock4" "$1/.flash/mtdblock6" && cp /usr/bin/qemu-arm-static "$1/usr/libexec/"
  mv "$1/bin/busybox" "$1/bin/busybox.arm"
  printf '#!/usr/libexec/qemu-arm-static /bin/busybox.arm\n' > "$1/bin/busybox"; chmod 755 "$1/bin/busybox"
  rm -f "$1/bin/mount"
  cat > "$1/bin/mount" <<'EOF'
#!/bin/sh
# TEST DOUBLE (test_mount.sh): a user namespace cannot mount squashfs; the "flash partition" is an
# unpacked image at /.flash/mtdblockN, bind-mounted read-only. Everything else: BusyBox mount.
if [ "$1" = -t ] && [ "$2" = squashfs ] && [ "$3" = -o ] && [ "$4" = ro ] && [ $# = 6 ]; then
  src=/.flash/${5##*/}
  [ -d "$src" ] && [ -n "$(ls -A "$src")" ] || { echo "mount: mounting $5 on $6 failed: No such device or address" >&2; exit 255; }
  /bin/busybox mount -o bind "$src" "$6" && exec /bin/busybox mount -o remount,bind,ro "$6"
  exit 255
fi
exec /bin/busybox mount "$@"
EOF
  chmod 755 "$1/bin/mount"
}
prep_root "$T/rt" "$TESTSQ"                 # parts RAM-test rootfs of the base (the base's own S98tuning)
prep_root "$T/rt2" "$T/rt2.sq"              # parts RAM-test rootfs of rp (the new S98tuning)
prep_root "$T/rp" "$T/prod.sq"              # new production rootfs: base + this component's scripts
prep_root "$T/ro" "$BASESQ"                 # old production rootfs: the base as it is (v0.7 scripts)
cp "$here/check_view.py" "$T/"
# what the base's own S98tuning (in rt and ro) does with a data image that has our logo already
if grep -q 'cmp -s /etc/cctv/\$f /mnt/data/\$f' "$T/rt/etc/init.d/S98tuning"; then
  BL=1; say "   the base's S98tuning binds our logo only where the file differs: 1 mount on the view's logo_3k.argb"
else
  BL=2; say "   the base's S98tuning binds /etc/cctv/logo_3k.argb unconditionally (v0.7): 2 mounts on the view's logo_3k.argb"
fi

# run <name> <root> <flash app> <flash data> <boot: testboot|flash> <check_view.py args...>
run() {
  local name=$1 root=$2 fa=$3 fd=$4 boot=$5; shift 5
  unshare -rmpf --mount-proc bash -c '
    T=$1 R=$2 FA=$3 FD=$4 NAME=$5 BOOT=$6; shift 6
    set -e
    mount --bind "$R" "$R"; mount -o remount,bind,ro "$R"      # read-only root, like the camera'"'"'s squashfs
    mount --bind "$FA" "$R/.flash/mtdblock4"; mount --bind "$FD" "$R/.flash/mtdblock6"
    for d in tmp run var; do mount -t tmpfs none "$R/$d"; done
    mount --rbind /proc "$R/proc"
    mount --bind "$T/cmdline.$BOOT" "$R/proc/cmdline"
    mount -t tmpfs -o mode=755 none "$R/dev"; touch "$R/dev/null"; mount --bind /dev/null "$R/dev/null"
    mount -t tmpfs none "$R/mnt/config"
    printf "{\"Live Video Quality\":1,\"Motion Tracking\":0,\"Highlight Detection\":0,\"Name\":\"SWIFI SE3KPT\"}\n" > "$R/mnt/config/swann_config.dat"
    mkdir -p "$R/mnt/persist" && mount -t tmpfs none "$R/mnt/persist" && mkdir -p "$R/mnt/persist/cctv"
    set +e
    { env -i PATH=/bin:/sbin:/usr/bin:/usr/sbin chroot "$R" /etc/init.d/S81mount_fs start
      env -i PATH=/bin:/sbin:/usr/bin:/usr/sbin chroot "$R" /etc/init.d/S98tuning start
      # what a process in the chroot reads through the views (ARM BusyBox): font, siren, logo, C++ runtime
      env -i PATH=/bin:/sbin:/usr/bin:/usr/sbin chroot "$R" /bin/sh -c "cd /mnt/data && sha256sum \"Perfect DOS VGA 437.ttf\" siren_sw.pcm logo_3k.argb modules/xm_osal.ko; ls /mnt/app /mnt/app/lib | tr \"\\n\" \" \"; echo"
    } > "$T/$NAME.log" 2>&1
    sed "s/^/   | /" "$T/$NAME.log"
    python3 -I "$T/check_view.py" "$R" "$T/$NAME.log" "$@"
  ' run "$T" "$root" "$fa" "$fd" "$name" "$boot" "$@"
}

# mounts in a view: the view itself + one bind per file (+ S98tuning's logo bind on top, v0.7)
A_ARGS=(--app "$T/new_app" --data "$T/new_data" --readonly --logo-mounts "$BL" --no-leftover
        --mounts /mnt/app=$((NA + 1)) --mounts /mnt/data=$((ND + BL))
        --log "$VIEW_APP" --log "$VIEW_DATA" --not-log 'FAILED|bad manifest|missing|no test views')
A2_ARGS=(--app "$T/new_app" --data "$T/new_data" --readonly --logo-mounts 1 --no-leftover
         --mounts /mnt/app=$((NA + 1)) --mounts /mnt/data=$((ND + 1))
         --log "$VIEW_APP" --log "$VIEW_DATA"
         --log '^\[sd\] watermark: /mnt/data/logo_3k.argb is ours$' --not-log 'FAILED|bad manifest|missing|bind-mounted')
B_ARGS=(--app "$T/new_app" --data "$T/bad_data" --override /mnt/data/logo_3k.argb="$T/ours/logo_3k.argb"
        --override /mnt/data/logo_960x720.argb="$T/ours/logo_960x720.argb" --readonly --no-leftover
        --log '^\[sd\] data: RAM-TEST view FAILED - using the flash partition as it is$' --log '^\[sd\] data mounted$'
        --log 'PQBin_day_mis4001.bin: FAILED' --log "$VIEW_APP")
F_ARGS=(--app "$T/old_app" --data "$T/old_data" --override /mnt/data/logo_3k.argb="$T/ours/logo_3k.argb"
        --override /mnt/data/logo_960x720.argb="$T/ours/logo_960x720.argb" --readonly --logo-mounts 1 --no-leftover
        --log '^\[sd\] parts test rootfs without the serial console: no test views, flash partitions as they are$'
        --log '^\[sd\] app mounted$' --log '^\[sd\] data mounted$' --not-log 'RAM-TEST|FAILED')
C_ARGS=(--app "$T/old_app" --data "$T/old_data" --override /mnt/data/logo_3k.argb="$T/ours/logo_3k.argb"
        --override /mnt/data/logo_960x720.argb="$T/ours/logo_960x720.argb" --readonly --logo-mounts 1
        --log '^\[sd\] app mounted$' --log '^\[sd\] data mounted$'
        --log '^\[sd\] watermark: /etc/cctv/logo_3k.argb bind-mounted over /mnt/data/logo_3k.argb$' --not-log 'RAM-TEST|FAILED|test views')
D_ARGS=(--app "$T/new_app" --data "$T/new_data" --readonly --logo-mounts 0
        --log '^\[sd\] app mounted$' --log '^\[sd\] data mounted$'
        --log '^\[sd\] watermark: /mnt/data/logo_3k.argb is ours$' --not-log 'RAM-TEST|FAILED|bind-mounted|test views')
E_ARGS=(--app "$T/new_app" --data "$T/new_data" --readonly --logo-mounts $((BL - 1)) --not-log 'FAILED|RAM-TEST')

scenario() {   # <label> <run args...>
  say "== scenario $1"; shift
  run "$@" || { say "   => FAILED"; fail=1; return; }
  say "   => passed"
}
scenario "A: test rootfs (the base's own scripts), testboot, v0.6/v0.7 flash: views = new images" \
         A  "$T/rt"  "$T/old_app" "$T/old_data" testboot "${A_ARGS[@]}"
scenario "A2: test rootfs of a production rootfs with the new S98tuning, testboot: views, logo is ours" \
         A2 "$T/rt2" "$T/old_app" "$T/old_data" testboot "${A2_ARGS[@]}"
scenario "B: test rootfs, testboot, unexpected flash content: fall back" \
         B  "$T/rt"  "$T/old_app" "$T/bad_data" testboot "${B_ARGS[@]}"
scenario "F: test rootfs on a normal boot from flash (no console): no views, boots like its base" \
         F  "$T/rt"  "$T/old_app" "$T/old_data" flash "${F_ARGS[@]}"
scenario "C: new rootfs, old flash: plain mounts + logo bind" \
         C  "$T/rp"  "$T/old_app" "$T/old_data" flash "${C_ARGS[@]}"
scenario "D: new rootfs, new flash: plain mounts, no bind" \
         D  "$T/rp"  "$T/new_app" "$T/new_data" flash "${D_ARGS[@]}"
scenario "E: old rootfs (the base's S98tuning), new data flashed first" \
         E  "$T/ro"  "$T/new_app" "$T/new_data" flash "${E_ARGS[@]}"

say "== broken variants (each must fail its scenario)"
mutant() {   # <label> <root> <script> <sed expression> <run args...>
  local label=$1 root=$2 script=$3 expr=$4; shift 4
  cp "$root/etc/init.d/$script" "$T/orig.$script"
  sed -i "$expr" "$root/etc/init.d/$script"
  if cmp -s "$root/etc/init.d/$script" "$T/orig.$script"; then
    say "   FAIL: mutation '$label' did not change $script"; fail=1
  elif run "$@" > "$T/mutant.out" 2>&1; then
    say "   FAIL: '$label' was not detected"; sed 's/^/     /' "$T/mutant.out"; fail=1
  else
    say "   ok   '$label' detected: $(grep -m1 'FAIL ' "$T/mutant.out" | sed 's/^ *FAIL //')"
  fi
  cp "$T/orig.$script" "$root/etc/init.d/$script"
}
mutant "view left writable (no remount,bind,ro)" "$T/rt" S81mount_fs 's/mount -o remount,bind,ro "\$v" &&//' \
       M1 "$T/rt" "$T/old_app" "$T/old_data" testboot "${A_ARGS[@]}"
mutant "no SHA-256 check" "$T/rt" S81mount_fs 's/sha256sum -c -s "\$5" ||/true ||/' \
       M2 "$T/rt" "$T/old_app" "$T/bad_data" testboot "${B_ARGS[@]}"
mutant "test views never enabled" "$T/rt" S81mount_fs 's/if \[ -d "\$PT" \] && console_on; then/if [ -d "$PT.off" ] \&\& console_on; then/' \
       M3 "$T/rt" "$T/old_app" "$T/old_data" testboot "${A_ARGS[@]}"
mutant "failed view not unmounted" "$T/rt" S81mount_fs 's/umount -l "\$v" 2>\/dev\/null/:/' \
       M4 "$T/rt" "$T/old_app" "$T/bad_data" testboot "${B_ARGS[@]}"
mutant "payload file swapped (logo from flash)" "$T/rt" S81mount_fs 's/test) s="\$3\/\$path"/test) s="$2\/$path"/' \
       M5 "$T/rt" "$T/old_app" "$T/old_data" testboot "${A_ARGS[@]}"
mutant "unconditional logo bind (v0.7 loop)" "$T/rp" S98tuning \
       's/^      if cmp -s \/etc\/cctv\/\$f \/mnt\/data\/\$f; then$/      if false; then/' \
       M6 "$T/rp" "$T/new_app" "$T/new_data" flash "${D_ARGS[@]}"
mutant "views on every boot (no serial-console test)" "$T/rt" S81mount_fs 's/if \[ -d "\$PT" \] && console_on; then/if [ -d "$PT" ]; then/' \
       M7 "$T/rt" "$T/old_app" "$T/old_data" flash "${F_ARGS[@]}"

if [ $fail = 0 ]; then say "== test_mount: ALL PASSED"; else say "== test_mount: FAILED"; fi
exit $fail
