#!/bin/bash
# SPDX-License-Identifier: MIT
# All tools-c tests (WSL, no root, nothing outside changes):
#   wsl -d Ubuntu-24.04 -- bash /mnt/c/cctv-1/sdimage/tools-c/tests/run_all.sh [quick]
#   1. test_cctv_wpa.sh     cctv-wpa vs fake_wpas.py (ARM under qemu + native ASan/UBSan)        ~1 min
#   2. test_s99network.sh   S99network's checks and loops in the image's BusyBox ash             ~7 min
#   3. test_fw_printenv.sh  ours vs the stock U-Boot 2020.01 fw_printenv (+ the real env)         ~10 min
#   4. test_build_guard.sh  build.sh refuses a work dir it could wrongly delete                   ~5 s
#   5. test_integration.sh  INTEGRATION.md 1a applied to a copy of sdimage/build.sh, test builds  ~3 min
#   6. mutants.py           broken variants must fail (skipped with "quick")                     ~40 min
# Uses build/cctv-wpa, build/fw_printenv and build/LICENSES as built by ../build.sh.
set -u
here=$(cd "$(dirname "$0")" && pwd)
rc=0
for t in test_cctv_wpa.sh test_s99network.sh test_fw_printenv.sh test_build_guard.sh test_integration.sh; do
  echo "######## $t"
  bash "$here/$t" || rc=1
done
if [ "${1:-}" != quick ]; then
  echo "######## mutants.py"
  python3 -I "$here/mutants.py" || rc=1
fi
[ $rc = 0 ] && echo "######## tools-c: ALL TESTS PASSED" || echo "######## tools-c: SOME TESTS FAILED"
exit $rc
