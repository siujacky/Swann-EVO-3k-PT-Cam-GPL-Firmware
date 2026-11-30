#!/bin/bash
# Build the vendor partitions app.sq and data.sq (run in WSL):
#   bash /mnt/c/cctv-1/sdimage/build_parts.sh
#   OUT=<dir> WORK=<dir> bash .../build_parts.sh      (other output / scratch directories)
# app.sq  : only the video app (swann_2505ac) + its C++ runtime: the 6-symbol libstdc++.so.6
#           shim (libs/, STOCK_AUDIT.md step 2 #8) in place of GCC's 1.8 MB libstdc++. Removed from stock: cmd_exe, remote_console, swann_clip_uploader (cloud upload),
#           npcnntdb, efuse.sh, main_app_monitor.sh, scripts/, program_name (read only by the
#           removed main_app_monitor.sh), enable_sensor (the rootfs has its own: sdimage/enable_sensor).
# data.sq : the stock media drivers, AI models and ISP tuning, minus the Agora cloud video SDK and
#           dead files, with our own files at the vendor's paths (reasons: assets/INTEGRATION.md):
#           - removed: lib/libagora-rtc-sdk.so; PQBin_{day,night}_{50,60}HZ_other.bin (no reference);
#             res/ (SDK demo settings); modules/load (vendor loader, replaced by S97media);
#             modules/xm_{dbi,lsadc,pm,fb}.ko (never load); the 8 vendor voice prompts (a missing
#             prompt is logged as "fail to read audio file" and skipped); logo_960x720.argb (never read)
#           - ours: "Perfect DOS VGA 437.ttf" = Px437 IBM VGA 9x16 (CC BY-SA 4.0, assets/font),
#             logo_3k.argb = sdimage/logo/logo_3k.argb (tools/make_logo.py), siren_sw.pcm =
#             assets/make_siren.py, NOTICE.txt (licences)
# Output: $OUT/{app.sq,data.sq,MANIFEST.app,MANIFEST.data,SHA256SUMS.parts}
#   OUT  default /mnt/c/cctv-1/sdimage/out;  WORK default ~/cctv-parts (deleted and re-created)
#   MANIFEST.* list every entry of the images; assets/make_test_rootfs.sh uses them for the RAM test.
#   Same inputs give byte-identical images (fixed timestamps: SOURCE_DATE_EPOCH, default below).
#   OVERLAY default /mnt/c/cctv-1/sdimage/overlay: the rootfs overlay of the same integration state;
#   its init scripts must find everything they use from /mnt/app and /mnt/data (programs, paths,
#   the modules S97media loads; comments do not count) in the new images (assets/init_refs.py).
# Files of ours (not byte-identical to stock): OURS (data) and OURS_APP (app: the shim) below; any
# other file that differs from stock stops the build.
set -euo pipefail
HERE=/mnt/c/cctv-1/sdimage
STOCK=/mnt/c/cctv-1/dump/sd
A=$HERE/assets
OUT=${OUT-$HERE/out}             # unset: the default; set but empty: refused below
W=${WORK-$HOME/cctv-parts}
OVERLAY=${OVERLAY-$HERE/overlay}
[ -n "$OUT" ] || { echo "ERROR: OUT is set but empty"; exit 1; }
[ -d "$OVERLAY/etc/init.d" ] || { echo "ERROR: $OVERLAY/etc/init.d not found (OVERLAY)"; exit 1; }
APP_MAX=4063232                  # app partition  (3968 KiB)
DATA_MAX=5242880                 # data partition (5 MiB)
TIME=${SOURCE_DATE_EPOCH:-1795824000}                 # 2026-11-28 00:00 UTC
FONT_SHA256=6e28fafe0d5d85a4697eeb34c3a408c96cda863a7350ef5d05df76878c030184   # assets/fetch_font.sh
SIREN_SHA256=806509cd22593f7e4ec8441373750aeeb839d1a4710d599156e534c8366100b9  # assets/make_siren.py
# WORK is deleted: only a directory strictly below $HOME or /tmp, judged after resolving "..",
# "." and symlinks (WORK=$HOME/a/../.. is $HOME's parent and refused)
W=$(realpath -m -- "$W"); H=$(realpath -m -- "$HOME")
case "$W" in "$H"/?*|/tmp/?*) ;; *) echo "ERROR: WORK must be a directory below \$HOME or /tmp (resolved: $W)"; exit 1 ;; esac
rm -rf "$W"; mkdir -p "$W" "$OUT"
MKSQ=(-comp xz -b 64K -all-root -noappend -no-xattrs -quiet -no-progress -mkfs-time "$TIME" -all-time "$TIME")

unsquashfs -q -no-xattrs -d "$W/app_stock" "$STOCK/app.bin" >/dev/null
unsquashfs -q -no-xattrs -d "$W/root_stock" "$STOCK/rootfs.bin" >/dev/null
unsquashfs -q -no-xattrs -d "$W/data" "$STOCK/data.bin" >/dev/null
D=$W/data
( cd "$W/app_stock" && find . -type f -printf '%P\n' | LC_ALL=C sort | xargs -d '\n' sha256sum ) > "$W/stock_app.sha"
( cd "$W/root_stock" && sha256sum lib/libstdc++.so.6.0.30 ) >> "$W/stock_app.sha"
( cd "$D" && find . -type f -printf '%P\n' | LC_ALL=C sort | xargs -d '\n' sha256sum ) > "$W/stock_data.sha"
cut -c67- "$W/stock_data.sha" > "$W/stock_data.list"                   # paths only

echo "== app"
mkdir -p "$W/app/lib"
for f in swann_2505ac; do cp -a "$W/app_stock/$f" "$W/app/"; done
# the app imports 6 symbols from libstdc++: the shim exports exactly those (libs/INTEGRATION.md);
# no libstdc++.so link (only a linker reads it)
( cd "$HERE/libs/lib" && sha256sum --quiet -c SHA256SUMS ) || { echo "ERROR: libs/lib does not match libs/lib/SHA256SUMS"; exit 1; }
install -m 755 "$HERE/libs/lib/libstdc++.so.6" "$W/app/lib/libstdc++.so.6"
(cd "$W/app" && find . -mindepth 1 | LC_ALL=C sort | sed 's/^\./   /')
OURS_APP=(lib/libstdc++.so.6)    # app files of ours: the libstdc++ shim (libs/)

echo "== data: removed"
REMOVE=(lib/libagora-rtc-sdk.so
        PQBin_day_50HZ_other.bin PQBin_day_60HZ_other.bin PQBin_night_50HZ_other.bin PQBin_night_60HZ_other.bin
        res/ai_config.json res/face.json res/face_feature_data.txt
        modules/load modules/xm_dbi.ko modules/xm_lsadc.ko modules/xm_pm.ko modules/xm_fb.ko
        ready4pairing.pcm Setup_is_in_progress.pcm Connection_succeeded.pcm Connection_failed.pcm
        update_start.pcm update_successed.pcm update_failed.pcm success.pcm
        logo_960x720.argb)
for f in "${REMOVE[@]}"; do
    [ -f "$D/$f" ] || { echo "ERROR: $f is not in the stock data image"; exit 1; }
    rm -f "$D/$f"; echo "   - /mnt/data/$f"
done
rmdir "$D/lib" "$D/res"

echo "== data: ours (the stock file's name and mode, new content)"
put() {   # <path in the image> <new content> [<label>]
    [ -f "$D/$1" ] || { echo "ERROR: $1 is not in the stock data image"; exit 1; }
    cat "$2" > "$D/$1"
    echo "   ~ /mnt/data/$1: $(stat -c %s "$D/$1") bytes <- ${3:-${2#"$HERE"/}}"
}
echo "$FONT_SHA256  $A/font/Px437_IBM_VGA_9x16.ttf" | sha256sum -c --quiet - \
    || { echo "ERROR: assets/font/Px437_IBM_VGA_9x16.ttf is not the pinned file (assets/fetch_font.sh)"; exit 1; }
put "Perfect DOS VGA 437.ttf" "$A/font/Px437_IBM_VGA_9x16.ttf"
[ "$(stat -c %s "$HERE/logo/logo_3k.argb")" = 60800 ] || { echo "ERROR: logo/logo_3k.argb must be 60800 bytes"; exit 1; }
if cmp -s "$HERE/logo/logo_3k.argb" "$D/logo_3k.argb"; then echo "ERROR: logo/logo_3k.argb is the vendor logo"; exit 1; fi
put logo_3k.argb "$HERE/logo/logo_3k.argb"
python3 -I "$A/make_siren.py" "$W/siren_sw.pcm" >/dev/null
echo "$SIREN_SHA256  $W/siren_sw.pcm" | sha256sum -c --quiet - \
    || { echo "ERROR: make_siren.py output differs from the pinned siren"; exit 1; }
put siren_sw.pcm "$W/siren_sw.pcm" "assets/make_siren.py"
sed 's/\r$//' "$A/NOTICE.data.txt" > "$D/NOTICE.txt"; chmod 644 "$D/NOTICE.txt"
echo "   + /mnt/data/NOTICE.txt"
OURS=("Perfect DOS VGA 437.ttf" logo_3k.argb siren_sw.pcm NOTICE.txt)

echo "== checks"
# every /mnt/data path the vendor app names and stock had is still there, except the prompts
strings -a "$W/app_stock/swann_2505ac" | grep -E '^/mnt/data/[^%]+$' | LC_ALL=C sort -u > "$W/app_paths"
n=0
while IFS= read -r p; do
    f=${p#/mnt/data/}
    grep -qxF "$f" "$W/stock_data.list" || continue          # not in stock either (err.pcm, other models)
    case "$f" in ready4pairing.pcm|Setup_is_in_progress.pcm|Connection_succeeded.pcm|Connection_failed.pcm|\
                 update_start.pcm|update_successed.pcm|update_failed.pcm|success.pcm) continue ;; esac
    [ -f "$D/$f" ] || { echo "ERROR: the vendor app uses $p - missing"; exit 1; }
    n=$((n + 1))
done < "$W/app_paths"
echo "   $n files the vendor app names are present (the 8 removed prompts are the only exceptions)"
# everything the overlay's init scripts use is there: programs (cd /mnt/app && ./enable_sensor, ...),
# literal paths, the modules S97media loads (code only, not comments; xm_pm/xm_fb may be absent:
# they fail at every boot either way; xm_dbi/xm_lsadc are loaded by no cctv-sd script)
[ -f "$OVERLAY/etc/init.d/S97media" ] || { echo "ERROR: $OVERLAY/etc/init.d/S97media not found"; exit 1; }
python3 -I "$A/init_refs.py" "$OVERLAY/etc/init.d" --app "$W/app" --data "$D" --label "overlay init scripts" --quiet \
    || { echo "ERROR: an init script of $OVERLAY uses a file the new images do not have (MISSING above)"; exit 1; }

manifest() {   # <tree> <stock sha list> <our files...>  -> type mode size sha256 source path
    local t=$1 ref=$2; shift 2
    printf 'd %s - - - .\n' "$(stat -c %a "$t")"
    ( cd "$t" && find . -mindepth 1 -printf '%P\n' | LC_ALL=C sort ) | while IFS= read -r p; do
        if [ -L "$t/$p" ]; then
            printf 'l 777 - - %s %s\n' "$(readlink "$t/$p")" "$p"
        elif [ -d "$t/$p" ]; then
            printf 'd %s - - - %s\n' "$(stat -c %a "$t/$p")" "$p"
        else
            sha=$(sha256sum < "$t/$p"); sha=${sha%% *}; src=flash
            for o in "$@"; do [ "$o" = "$p" ] && src=test; done
            # "flash" = byte-identical to the stock file every cctv-sd app/data partition carries
            [ $src = test ] || grep -qxF "$sha  $p" "$ref" \
                || { echo "ERROR: $p differs from stock (a file of ours goes into OURS / OURS_APP)" >&2; exit 1; }
            printf 'f %s %s %s %s %s\n' "$(stat -c %a "$t/$p")" "$(stat -c %s "$t/$p")" "$sha" $src "$p"
        fi
    done
}
manifest "$W/app" "$W/stock_app.sha" "${OURS_APP[@]}" > "$OUT/MANIFEST.app"
manifest "$D" "$W/stock_data.sha" "${OURS[@]}" > "$OUT/MANIFEST.data"
ours() { awk '$1 == "f" && $5 == "test"' "$1" | wc -l; }
echo "   MANIFEST.app: $(grep -c '^f' "$OUT/MANIFEST.app") files ($(ours "$OUT/MANIFEST.app") ours)," \
     "MANIFEST.data: $(grep -c '^f' "$OUT/MANIFEST.data") files ($(ours "$OUT/MANIFEST.data") ours); the rest byte-identical to stock"

echo "== pack"
env -u SOURCE_DATE_EPOCH mksquashfs "$W/app" "$OUT/app.sq" "${MKSQ[@]}"
env -u SOURCE_DATE_EPOCH mksquashfs "$D" "$OUT/data.sq" "${MKSQ[@]}"
a=$(stat -c %s "$OUT/app.sq"); d=$(stat -c %s "$OUT/data.sq")
echo "   app.sq:  $a bytes (partition $APP_MAX, $(( (APP_MAX - a) / 1024 )) KiB free)"
echo "   data.sq: $d bytes (partition $DATA_MAX, $(( (DATA_MAX - d) / 1024 )) KiB free)"
[ "$a" -le $APP_MAX ] && [ "$d" -le $DATA_MAX ] || { echo "ERROR: an image does not fit its partition"; exit 1; }
( cd "$OUT" && sha256sum app.sq data.sq MANIFEST.app MANIFEST.data > SHA256SUMS.parts && cat SHA256SUMS.parts && md5sum app.sq data.sq )
