#!/bin/bash
# SPDX-License-Identifier: MIT
# build.sh's work-directory guard (WSL, no root, writes only to its scratch dir). TOOLS_WORK values
# that could make build.sh delete someone's files ($HOME, /, a relative path, a path outside $HOME
# and /tmp, one with . or ..) must be refused before it does anything: no venv created, no output
# written, nothing deleted. A good one passes the guard (the run then stops at the zig version
# check: ZIG_VENV is a fake venv that reports another version). HOME is a scratch directory.
#   wsl -d Ubuntu-24.04 -- bash /mnt/c/cctv-1/sdimage/tools-c/tests/test_build_guard.sh
set -u
here=$(cd "$(dirname "$0")" && pwd)
src=$(cd "$here/.." && pwd)
T=$(mktemp -d "$HOME/tools-c-guard.XXXXXX")
trap 'rm -rf "$T"' EXIT
H=$T/home
mkdir -p "$H/build-a" "$H/build-b" "$T/venv/bin"
touch "$H/keep" "$H/build-a/keep" "$H/build-b/keep"
printf '#!/bin/sh\necho 0.0.0\n' > "$T/venv/bin/python"; chmod 755 "$T/venv/bin/python"
FAILS=0
ok()   { echo "   ok   $*"; }
fail() { echo "   FAIL $*"; FAILS=$((FAILS + 1)); }
intact() { [ -e "$H/keep" ] && [ -e "$H/build-a/keep" ] && [ -e "$H/build-b/keep" ] && [ ! -e "$T/out" ]; }
echo "-- refused before anything happens"
for w in "$H" "$H/" / /tmp /tmp/ relative/dir "$H/x/.." "$H/x/../../.." "$H/./x" "$H//x" /etc/cctv-x "$T/../x"; do
  out=$(HOME=$H TOOLS_WORK=$w TOOLS_OUT=$T/out ZIG_VENV=$T/nosuch-venv bash "$src/build.sh" 2>&1); rc=$?
  if [ $rc != 0 ] && grep -q '^ERROR: TOOLS_WORK must' <<< "$out" && intact && [ ! -e "$T/nosuch-venv" ]; then
    ok "TOOLS_WORK='$w': $(head -1 <<< "$out")"
  else
    fail "TOOLS_WORK='$w': rc $rc: $(head -3 <<< "$out" | tr '\n' '|')"
  fi
done
echo "-- accepted: a directory of its own below HOME (default: \$HOME/cctv-tools-c)"
for w in "$H/work" "$H/work/"; do
  out=$(HOME=$H TOOLS_WORK=$w TOOLS_OUT=$T/out ZIG_VENV=$T/venv bash "$src/build.sh" 2>&1); rc=$?
  [ $rc != 0 ] && grep -q "has zig 0.0.0, want" <<< "$out" && intact && ok "TOOLS_WORK='$w': past the guard" ||
    fail "TOOLS_WORK='$w': rc $rc: $(head -3 <<< "$out" | tr '\n' '|')"
done
out=$(HOME=$H TOOLS_OUT=$T/out ZIG_VENV=$T/venv bash -c 'unset TOOLS_WORK; bash "$0"' "$src/build.sh" 2>&1); rc=$?
[ $rc != 0 ] && grep -q "has zig 0.0.0, want" <<< "$out" && intact && ok "TOOLS_WORK unset: past the guard" ||
  fail "TOOLS_WORK unset: rc $rc: $(head -3 <<< "$out" | tr '\n' '|')"
echo "== $FAILS failure(s)"
[ $FAILS = 0 ] && echo "build guard: ALL PASSED" || echo "build guard: FAILED"
[ $FAILS = 0 ]
