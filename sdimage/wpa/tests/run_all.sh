#!/bin/bash
# Every offline test of the wpa component (WSL, no root, nothing outside $HOME changes):
#   wsl -d Ubuntu-24.04 -- bash /mnt/c/cctv-1/sdimage/wpa/tests/run_all.sh [--mutants]
#  1. host_tests.sh        the ARM binary under qemu-user + the camera-kernel seccomp filter:
#                          artifact, command line, the real S99network calls, control socket with
#                          onvifd's client, config parsing (good and broken files)
#  2. hwsim/run_hwsim.sh   the ARM binary on simulated radios (UML 5.10 + mac80211_hwsim) against
#                          OpenSSL hostapd / wpa_supplicant peers: association, router types and
#                          their broadcasts, group / pairwise key renewals, the camera's driver-SME
#                          connect path, scans through onvifd's parser, the wext fallback, setup
#                          mode end to end with onvifd and a phone
#  3. mutants.sh           (--mutants) broken builds that the suites above must reject
# First run: build_wpa.sh must have run; the test kernel, qemu-arm and peers are built on demand
# (pinned + signature-checked downloads, ~15 minutes once).
set -u
here=$(cd "$(dirname "$0")" && pwd)
rc=0
echo "######## 1. host tests"
bash "$here/host_tests.sh" || rc=1
echo "######## 2. radio tests (UML + mac80211_hwsim)"
bash "$here/hwsim/run_hwsim.sh" || rc=1
if [ "${1:-}" = --mutants ]; then
  echo "######## 3. mutants"
  bash "$here/mutants.sh" all || rc=1
fi
[ $rc = 0 ] && echo "######## ALL PASSED" || echo "######## FAILED"
exit $rc
