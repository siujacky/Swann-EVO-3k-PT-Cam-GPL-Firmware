#!/bin/bash
# Fetch the OSD font (run in WSL; only needed to re-create or re-check sdimage/assets/font/):
#   bash /mnt/c/cctv-1/sdimage/assets/fetch_font.sh [check]
# Source: The Ultimate Oldschool PC Font Pack v2.2 (2020-11-21) by VileR, https://int10h.org/oldschool-pc-fonts/
# Licence: CC BY-SA 4.0 (LICENSE.TXT in the pack). The project publishes MD5 sums on its download page
# (no signatures); the SHA-256 below was taken from the download whose MD5 matched that page.
# We ship one file unmodified: "ttf - Px (pixel outline)/Px437_IBM_VGA_9x16.ttf", installed by
# build_parts.sh as /mnt/data/"Perfect DOS VGA 437.ttf" (the path the vendor app loads).
# The download is treated as data: it is unpacked into its own empty directory, only the three
# listed members are extracted, nothing from it is executed.
#   (no argument) download, verify, extract, compare with / install into sdimage/assets/font/
#   check         only verify the files in sdimage/assets/font/ against the pinned hashes
set -euo pipefail
URL=https://int10h.org/oldschool-pc-fonts/download/oldschool_pc_font_pack_v2.2_linux.zip
ZIP_SHA256=b30dc3ecc9931ad2dd8be7517dd01813c8834a1911b582ab7643191b41a3d759
ZIP_MD5=e4e114151d7d9d4baf7b0f69b6645043          # as published on https://int10h.org/oldschool-pc-fonts/download/
TTF_MEMBER='ttf - Px (pixel outline)/Px437_IBM_VGA_9x16.ttf'
TTF_SHA256=6e28fafe0d5d85a4697eeb34c3a408c96cda863a7350ef5d05df76878c030184
LIC_SHA256=9348ddfd44da5a127c59141981954746a860ec8e03e0412cf3af7134af0f97e2
README_SHA256=02c3ff012a36c9c220678a515998ebea8b7cbe053d7e1c45003019f01d70b83e
DEST=/mnt/c/cctv-1/sdimage/assets/font

check() {   # <dir>
  echo "$TTF_SHA256  $1/Px437_IBM_VGA_9x16.ttf
$LIC_SHA256  $1/LICENSE.TXT
$README_SHA256  $1/README.TXT" | sha256sum -c -
}

if [ "${1:-}" = check ]; then check "$DEST"; exit; fi

W=$(mktemp -d "$HOME/fontfetch.XXXXXX"); trap 'rm -rf "$W"' EXIT
mkdir "$W/dl" "$W/x"
curl -fsSL --proto '=https' --max-time 600 -o "$W/dl/pack.zip" "$URL"
echo "$ZIP_SHA256  $W/dl/pack.zip" | sha256sum -c -
echo "$ZIP_MD5  $W/dl/pack.zip" | md5sum -c -
unzip -q -j "$W/dl/pack.zip" "$TTF_MEMBER" LICENSE.TXT README.TXT -d "$W/x"
check "$W/x"
mkdir -p "$DEST"
for f in Px437_IBM_VGA_9x16.ttf LICENSE.TXT README.TXT; do
  if [ -f "$DEST/$f" ] && cmp -s "$W/x/$f" "$DEST/$f"; then echo "   = $f"; else install -m 644 "$W/x/$f" "$DEST/$f"; echo "   + $f"; fi
done
check "$DEST"
