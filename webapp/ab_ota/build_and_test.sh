#!/bin/bash
# SPDX-License-Identifier: MIT
# Builds and tests A/B SquashFS Stage-1 selector (ab-init), Wi-Fi OTA writer (cctv-ota),
# S99ab-commit, and reproducible immutable stage1-ab.sq (<= 768 KiB).
set -euo pipefail

HERE=$(cd "$(dirname "$0")" && pwd)
REPO=$(cd "$HERE/../.." && pwd)
SD="$REPO/sdimage"
OUT="$HERE/out"
Z="$HOME/cctv-zig/bin/python"
TIME=1795824000
MAX_STAGE1=$((768 * 1024))
mkdir -p "$OUT" "$HOME/.cache"
W=$(mktemp -d "$HOME/.cache/cctv-abota.XXXXXX")
trap 'rm -rf "$W"' EXIT

arm() { "$Z" -m ziglang cc -target arm-linux-musleabihf -mcpu=cortex_a7 -Os -static -ffunction-sections -fdata-sections -Wl,--gc-sections -s -Wall -Wextra -Werror "$@"; }

echo "== 1. Unit tests for ab_state (ASan/UBSan)"
gcc -std=gnu11 -O1 -g -fsanitize=address,undefined -fno-sanitize-recover=all -Wall -Wextra -Werror \
  "$HERE/test_ab_ota.c" "$HERE/ab_state.c" -o "$W/test_ab_ota"
"$W/test_ab_ota"

echo "== 2. Build native (ASan/UBSan) and ARMv7 static ab-init + cctv-ota"
gcc -std=gnu11 -O1 -g -fsanitize=address,undefined -fno-sanitize-recover=all -Wall -Wextra -Werror \
  "$HERE/ab_init.c" "$HERE/ab_state.c" -o "$OUT/ab-init-native"
gcc -std=gnu11 -O1 -g -fsanitize=address,undefined -fno-sanitize-recover=all -Wall -Wextra -Werror \
  -I"$SD/onvif" "$HERE/cctv_ota.c" "$HERE/ab_state.c" "$SD/onvif/cctv_crypto.c" -o "$OUT/cctv-ota-native"

arm "$HERE/ab_init.c" "$HERE/ab_state.c" -o "$OUT/ab-init"
arm -I"$SD/onvif" "$HERE/cctv_ota.c" "$HERE/ab_state.c" "$SD/onvif/cctv_crypto.c" -o "$OUT/cctv-ota"

for b in "$OUT/ab-init" "$OUT/cctv-ota"; do
  file "$b" | grep -q "ARM.*statically linked"
  ! strings "$b" | grep -Eq '^(eventfd2?|timerfd_create)$' || { echo "FAIL: eventfd/timerfd in $b"; exit 1; }
  echo "   $(basename "$b"): $(stat -c %s "$b") bytes"
done

echo "== 3. BusyBox ash syntax check on S99ab-commit"
CACHE_REPO="${CACHE_REPO:-/mnt/c/cctv-1}"
BB_SQ="$SD/release/v0.8/rootfs.sq"
[ -f "$BB_SQ" ] || BB_SQ="$CACHE_REPO/sdimage/release/v0.8/rootfs.sq"
unsquashfs -q -no-xattrs -d "$W/bb" "$BB_SQ" bin/busybox > /dev/null
tr -d '\r' < "$HERE/S99ab-commit" > "$W/S99ab-commit"
qemu-arm-static "$W/bb/bin/busybox" sh -n "$W/S99ab-commit"

echo "== 4. End-to-end A/B OTA flash, verify, trial, rollback, commit & switch (native ASan + ARMv7 QEMU)"
mkdir -p "$W/sqsrc"
echo "slot-image-v0.10-A" > "$W/sqsrc/ver"
mksquashfs "$W/sqsrc" "$W/img_a.sq" -comp xz -b 64K -noappend -quiet -no-progress > /dev/null
echo "slot-image-v0.10-B-updated" > "$W/sqsrc/ver"
mksquashfs "$W/sqsrc" "$W/img_b.sq" -comp xz -b 64K -noappend -quiet -no-progress > /dev/null
SHA_B=$(sha256sum "$W/img_b.sq" | awk '{print $1}')

run_e2e() {
  local label=$1 ota=$2 init=$3
  local md="$W/mock_$label"
  mkdir -p "$md"
  # Prepare 3,392 KiB mock mtd4 (slot A, pre-loaded with img_a) and mtd5 (slot B, erased 0xFF)
  dd if=/dev/zero bs=1024 count=3392 2>/dev/null | tr '\0' '\377' > "$md/mtd4.bin"
  dd if=/dev/zero bs=1024 count=3392 2>/dev/null | tr '\0' '\377' > "$md/mtd5.bin"
  dd if="$W/img_a.sq" of="$md/mtd4.bin" conv=notrunc 2>/dev/null
  echo "/dev/mtdblock4 / squashfs ro 0 0" > "$md/mounts"

  # 4a. Reject garbage image before erasing slot B
  printf 'NOT_A_SQUASHFS_IMAGE_PAYLOAD_1234567890_PADDING_TO_OVER_96_BYTES_XXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXX' > "$W/bad.bin"
  ! $ota flash "$W/bad.bin" --mock-dir "$md" >/dev/null 2>&1 || { echo "FAIL [$label]: bad magic accepted"; exit 1; }
  [ "$(head -c 4 "$md/mtd5.bin" | od -An -tx1 | tr -d ' \n')" = "ffffffff" ] || { echo "FAIL [$label]: slot B touched on bad magic"; exit 1; }

  # 4a2. Standardized status metadata & --dry-run in ab_slots mode (must NOT touch flash or ab_state)
  echo "v0.10" > "$md/cctv-fw-ver"
  st0=$($ota status --json --mock-dir "$md")
  echo "$st0" | grep -q '"platform":"swann-se3kpt","ota_mode":"ab_slots","max_ota_bytes":3473408,"fw_version":"v0.10","fw_sha256":""' || { echo "FAIL [$label] status meta: $st0"; exit 1; }
  dr=$($ota flash - --dry-run --sha256 "$SHA_B" --mock-dir "$md" < "$W/img_b.sq")
  echo "$dr" | grep -q "\"dry_run\":true,\"mode\":\"ab_slots\"" || { echo "FAIL [$label] ab dry-run: $dr"; exit 1; }
  echo "$dr" | grep -q "\"sha256\":\"$SHA_B\"" || { echo "FAIL [$label] ab dry-run sha: $dr"; exit 1; }
  [ "$(head -c 4 "$md/mtd5.bin" | od -An -tx1 | tr -d ' \n')" = "ffffffff" ] || { echo "FAIL [$label]: slot B touched on dry-run"; exit 1; }
  [ ! -e "$md/ab_state" ] || { echo "FAIL [$label]: ab_state created on dry-run"; exit 1; }
  ! $ota flash - --dry-run --sha256 "0000000000000000000000000000000000000000000000000000000000000000" --mock-dir "$md" < "$W/img_b.sq" >/dev/null 2>&1 || { echo "FAIL [$label]: dry-run accepted wrong sha"; exit 1; }

  # 4b. Stream valid SquashFS image via stdin ('-') with SHA-256 check into inactive Slot B
  #     (even if --allow-legacy-mtd3 is passed, ab_mode MUST always use inactive A/B slot!)
  out=$($ota flash - --sha256 "$SHA_B" --ver "v0.10-B" --allow-legacy-mtd3 --mock-dir "$md" < "$W/img_b.sq")
  echo "$out" | grep -q "\"mode\":\"ab_slots\"" || { echo "FAIL [$label]: $out"; exit 1; }
  echo "$out" | grep -q "\"written_slot\":\"b\"" || { echo "FAIL [$label]: $out"; exit 1; }
  echo "$out" | grep -q "\"sha256\":\"$SHA_B\"" || { echo "FAIL [$label]: $out"; exit 1; }

  # 4c. Stage-1 ab-init dry-run: attempt 1 -> slot B (try_left=1), attempt 2 -> slot B (try_left=0), attempt 3 -> auto-rollback to A!
  r1=$($init --dry-run "$md/ab_state" "$md/mtd4.bin" "$md/mtd5.bin")
  r2=$($init --dry-run "$md/ab_state" "$md/mtd4.bin" "$md/mtd5.bin")
  r3=$($init --dry-run "$md/ab_state" "$md/mtd4.bin" "$md/mtd5.bin")
  [ "$r1" = "slot=b trial=1 fallback=0 try_left=1" ] || { echo "FAIL [$label] r1=$r1"; exit 1; }
  [ "$r2" = "slot=b trial=1 fallback=0 try_left=0" ] || { echo "FAIL [$label] r2=$r2"; exit 1; }
  [ "$r3" = "slot=a trial=0 fallback=0 try_left=0" ] || { echo "FAIL [$label] r3=$r3"; exit 1; }

  # 4d. Switch to B -> boot B -> commit B -> running status confirms active=b & updated fw_version/fw_sha256!
  $ota switch b --mock-dir "$md" | grep -q '"try_slot":"b"'
  r4=$($init --dry-run "$md/ab_state" "$md/mtd4.bin" "$md/mtd5.bin")
  [ "$r4" = "slot=b trial=1 fallback=0 try_left=1" ] || { echo "FAIL [$label] r4=$r4"; exit 1; }
  echo "/dev/mtdblock5 / squashfs ro 0 0" > "$md/mounts"
  $ota commit --mock-dir "$md" | grep -q '"committed_slot":"b"'
  st_b=$($ota status --json --mock-dir "$md")
  echo "$st_b" | grep -q '"running_slot":"b","active_slot":"b","inactive_slot":"a","try_slot":""' || { echo "FAIL [$label] st_b: $st_b"; exit 1; }
  echo "$st_b" | grep -q "\"fw_version\":\"v0.10-B\",\"fw_sha256\":\"$SHA_B\"" || { echo "FAIL [$label] st_b meta: $st_b"; exit 1; }

  # 4e. Legacy single-slot mtd3 OTA (detection, readonly fallback, --dry-run, rejections, flash + readback verify)
  local lg="$W/mock_leg_$label"
  mkdir -p "$lg"
  echo "/dev/ram0 / squashfs ro 0 0" > "$lg/mounts"
  echo "v0.10" > "$lg/cctv-fw-ver"
  # 4e1. Without rootfs mtd3 -> readonly
  printf 'dev:    size   erasesize  name\nmtd3: 000c0000 00010000 "stage1"\n' > "$lg/proc_mtd"
  st_ro=$($ota status --json --mock-dir "$lg")
  echo "$st_ro" | grep -q '"ota_mode":"readonly","max_ota_bytes":0' || { echo "FAIL [$label] readonly: $st_ro"; exit 1; }

  # 4e2. Writable 2 MiB mtd3 ("rootfs") -> legacy_mtd3
  printf 'dev:    size   erasesize  name\nmtd3: 00200000 00010000 "rootfs"\n' > "$lg/proc_mtd"
  dd if=/dev/zero bs=1024 count=2048 2>/dev/null | tr '\0' '\377' > "$lg/mtd3.bin"
  st_lg=$($ota status --json --mock-dir "$lg")
  echo "$st_lg" | grep -q '"ab_mode":false' || { echo "FAIL [$label] leg ab_mode: $st_lg"; exit 1; }
  echo "$st_lg" | grep -q '"platform":"swann-se3kpt","ota_mode":"legacy_mtd3","max_ota_bytes":2097152,"fw_version":"v0.10","fw_sha256":""' || { echo "FAIL [$label] leg status: $st_lg"; exit 1; }

  # 4e3. Reject without --allow-legacy-mtd3, without --sha256, with wrong --sha256, with bad magic, and oversized (> 2 MiB)
  ! $ota flash - --sha256 "$SHA_B" --mock-dir "$lg" < "$W/img_b.sq" >/dev/null 2>&1 || { echo "FAIL [$label]: legacy flashed without --allow-legacy-mtd3"; exit 1; }
  ! $ota flash - --allow-legacy-mtd3 --mock-dir "$lg" < "$W/img_b.sq" >/dev/null 2>&1 || { echo "FAIL [$label]: legacy flashed without --sha256"; exit 1; }
  ! $ota flash - --allow-legacy-mtd3 --sha256 "ffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffff" --mock-dir "$lg" < "$W/img_b.sq" >/dev/null 2>&1 || { echo "FAIL [$label]: legacy accepted wrong sha256"; exit 1; }
  ! $ota flash "$W/bad.bin" --allow-legacy-mtd3 --sha256 "$SHA_B" --mock-dir "$lg" >/dev/null 2>&1 || { echo "FAIL [$label]: legacy accepted bad magic"; exit 1; }
  # Build a > 2 MiB padded copy of img_b.sq (2,097,152 + 4,096 B) to verify hard size cap
  cp "$W/img_b.sq" "$W/oversize.sq"
  truncate -s $((2097152 + 4096)) "$W/oversize.sq"
  SHA_OV=$(sha256sum "$W/oversize.sq" | awk '{print $1}')
  ! $ota flash "$W/oversize.sq" --allow-legacy-mtd3 --sha256 "$SHA_OV" --mock-dir "$lg" >/dev/null 2>&1 || { echo "FAIL [$label]: legacy accepted >2 MiB image"; exit 1; }
  [ "$(head -c 4 "$lg/mtd3.bin" | od -An -tx1 | tr -d ' \n')" = "ffffffff" ] || { echo "FAIL [$label]: mtd3 touched on rejected legacy attempts"; exit 1; }
  [ ! -e "$lg/ota_legacy.sq" ] || { echo "FAIL [$label]: stale ota_legacy.sq left after rejection"; exit 1; }

  # 4e4. Legacy --dry-run succeeds without touching mtd3.bin or ab_state
  dr_lg=$($ota flash - --allow-legacy-mtd3 --dry-run --sha256 "$SHA_B" --mock-dir "$lg" < "$W/img_b.sq")
  echo "$dr_lg" | grep -q "\"dry_run\":true,\"mode\":\"legacy_mtd3\"" || { echo "FAIL [$label] leg dry-run: $dr_lg"; exit 1; }
  [ "$(head -c 4 "$lg/mtd3.bin" | od -An -tx1 | tr -d ' \n')" = "ffffffff" ] || { echo "FAIL [$label]: mtd3 touched on legacy dry-run"; exit 1; }
  [ ! -e "$lg/ab_state" ] || { echo "FAIL [$label]: ab_state created on legacy dry-run"; exit 1; }

  # 4e5. Full legacy_mtd3 flash + readback SHA-256 verify + ab_state persistence
  out_lg=$($ota flash - --allow-legacy-mtd3 --sha256 "$SHA_B" --ver "v1.1-legacy" --mock-dir "$lg" < "$W/img_b.sq")
  echo "$out_lg" | grep -q "\"mode\":\"legacy_mtd3\",\"written_slot\":\"mtd3\"" || { echo "FAIL [$label] leg flash: $out_lg"; exit 1; }
  echo "$out_lg" | grep -q "\"sha256\":\"$SHA_B\",\"rebooting\":true" || { echo "FAIL [$label] leg flash sha: $out_lg"; exit 1; }
  local sz_b
  sz_b=$(stat -c %s "$W/img_b.sq")
  cmp -n "$sz_b" "$W/img_b.sq" "$lg/mtd3.bin" || { echo "FAIL [$label]: mtd3.bin bytes differ from img_b.sq"; exit 1; }
  [ "$(dd if="$lg/mtd3.bin" bs=1 skip="$sz_b" count=4 2>/dev/null | od -An -tx1 | tr -d ' \n')" = "ffffffff" ] || { echo "FAIL [$label]: trailing block not 0xFF padded"; exit 1; }
  [ ! -e "$lg/ota_legacy.sq" ] || { echo "FAIL [$label]: ota_legacy.sq not cleaned up"; exit 1; }
  st_lg2=$($ota status --json --mock-dir "$lg")
  echo "$st_lg2" | grep -q "\"ota_mode\":\"legacy_mtd3\",\"max_ota_bytes\":2097152,\"fw_version\":\"v1.1-legacy\",\"fw_sha256\":\"$SHA_B\"" || { echo "FAIL [$label] leg status after flash: $st_lg2"; exit 1; }

  # 4e5b. Direct stage-2 legacy-commit rejects tampered staged image without touching mtd3.bin
  cp "$W/img_a.sq" "$lg/tampered.sq"
  ! $ota legacy-commit "$lg/tampered.sq" --sha256 "$SHA_B" --mock-dir "$lg" >/dev/null 2>&1 || { echo "FAIL [$label]: legacy-commit accepted tampered image"; exit 1; }
  cmp -n "$sz_b" "$W/img_b.sq" "$lg/mtd3.bin" || { echo "FAIL [$label]: mtd3.bin modified on tampered legacy-commit"; exit 1; }

  # 4e6. Read-only mtd3.bin file (if non-root) -> status reports readonly
  if [ "$(id -u)" != 0 ]; then
    chmod 444 "$lg/mtd3.bin"
    st_ro2=$($ota status --json --mock-dir "$lg")
    echo "$st_ro2" | grep -q '"ota_mode":"readonly","max_ota_bytes":0' || { echo "FAIL [$label] chmod 444 readonly: $st_ro2"; exit 1; }
    chmod 644 "$lg/mtd3.bin"
  fi

  echo "   PASS [$label] A/B flash + dry-run + 2-strike rollback + legacy_mtd3 flash/verify/rejections"
}

run_e2e "native-ASan" "$OUT/cctv-ota-native" "$OUT/ab-init-native"
run_e2e "ARMv7-QEMU"  "qemu-arm-static $OUT/cctv-ota" "qemu-arm-static $OUT/ab-init"

echo "== 5. Build reproducible immutable Stage-1 A/B selector image stage1-ab.sq (<= 768 KiB)"
mk_stage1() {
  local R="$W/s1_$1"
  mkdir -p "$R/bin" "$R/sbin" "$R/dev" "$R/proc" "$R/sys" "$R/tmp" "$R/mnt/persist" "$R/newroot"
  install -m 755 "$W/bb/bin/busybox" "$R/bin/busybox"
  ln -s busybox "$R/bin/sh"
  ln -s busybox "$R/bin/mount"
  ln -s busybox "$R/bin/umount"
  ln -s busybox "$R/bin/cat"
  ln -s busybox "$R/bin/ls"
  ln -s busybox "$R/bin/dd"
  install -m 755 "$OUT/ab-init" "$R/sbin/init"
  install -m 755 "$OUT/cctv-ota" "$R/sbin/cctv-ota"
  env -u SOURCE_DATE_EPOCH mksquashfs "$R" "$2" -comp xz -b 64K -all-root -noappend -no-xattrs -quiet -no-progress \
    -mkfs-time "$TIME" -all-time "$TIME" > /dev/null
}
mk_stage1 1 "$W/s1_1.sq"
mk_stage1 2 "$W/s1_2.sq"
cmp "$W/s1_1.sq" "$W/s1_2.sq" || { echo "FAIL: stage1-ab.sq not reproducible"; exit 1; }
S1SZ=$(stat -c %s "$W/s1_1.sq")
[ "$S1SZ" -le "$MAX_STAGE1" ] || { echo "FAIL: stage1-ab.sq $S1SZ > $MAX_STAGE1"; exit 1; }
cp "$W/s1_1.sq" "$OUT/stage1-ab.sq"
echo "   stage1-ab.sq: $S1SZ bytes ($(( (MAX_STAGE1 - S1SZ) / 1024 )) KiB free in 768 KiB mtd3)"

(cd "$OUT" && sha256sum ab-init cctv-ota stage1-ab.sq | tee SHA256SUMS)
echo "== ALL A/B SQUASHFS + WI-FI OTA BUILDS AND TESTS PASSED =="
