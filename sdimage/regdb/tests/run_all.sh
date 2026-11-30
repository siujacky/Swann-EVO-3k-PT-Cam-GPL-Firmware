#!/bin/bash
# All offline tests of the rootfs component (WSL, no root, no camera):
#   wsl -d Ubuntu-24.04 -- bash /mnt/c/cctv-1/sdimage/regdb/tests/run_all.sh [--fetch]
#   1. regdb/run.sh        the regulatory database (--fetch: also rebuild it from the pinned release)
#   2. initscripts/run.sh  stock vs ours dry run of S00devs / S01udev / S04gpio (ours started as rcS
#                          starts them), rcS, S97media, mutation tests, "#!" + sh -n (on sdimage/overlay)
#   3. image/run.sh        build.sh into a scratch folder (OUT / WORK), content checks, the scripts'
#                          "#!" lines and modes, sh -n, the dry run again on the packed scripts,
#                          comparison with out/rootfs.sq
#   4. rollback/run.sh     every rollback recipe of INTEGRATION.md section 3 (and
#                          build_without_step1.sh) built in a shadow copy and checked against v0.7
set -u
T=$(cd "$(dirname "$0")" && pwd)
rc=0
for t in "regdb/run.sh ${1:-}" "initscripts/run.sh" "image/run.sh" "rollback/run.sh"; do
  echo "################ $t"
  # shellcheck disable=SC2086
  if bash "$T"/$t; then echo "################ $t: passed"; else echo "################ $t: FAILED"; rc=1; fi
done
[ $rc = 0 ] && echo "ALL TEST SUITES PASSED" || echo "SOME TESTS FAILED"
exit $rc
