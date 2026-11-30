#!/bin/bash
# SPDX-License-Identifier: MIT
# Runs native ASan/UBSan NVR-managed adoption tests (including real AF_INET 127.0.0.1 vs 127.0.0.2 TCP checks).
set -euo pipefail
HERE=$(cd "$(dirname "$0")" && pwd)
ONVIF=$(cd "$HERE/../.." && pwd)
mkdir -p "$HOME/.cache"
W=$(mktemp -d "$HOME/.cache/cctv-adopt.XXXXXX")
trap 'rm -rf "$W"' EXIT
SRCS="cctv_crypto.c cctv_auth.c dhcpd_min.c dnscap_min.c mdns_min.c wpactl_min.c gpio_min.c"
(cd "$ONVIF" && gcc -std=gnu11 -D_GNU_SOURCE= -O1 -g -fsanitize=address,undefined -fno-sanitize-recover=all \
  -Wall -Wextra -Werror -Wno-unused-function -Wno-unused-parameter -Wno-format-truncation \
  -I. -o "$W/test_adopt" "$HERE/test_adopt.c" $SRCS -lm)
unshare -r -m -n bash -c 'ip link set lo up && mount -t tmpfs tmpfs /run && mount -t tmpfs tmpfs /tmp && mount -t tmpfs tmpfs /mnt && exec "$@"' \
  _ "$W/test_adopt"
