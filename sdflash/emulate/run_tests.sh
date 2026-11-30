#!/bin/bash
# Run the sdflash emulator tests in WSL/Linux (no hardware is touched).
#   wsl -d Ubuntu-24.04 -- bash /mnt/c/cctv-1/sdflash/emulate/run_tests.sh [--only T03a,T05] [-v]
# Creates a venv with the pinned emulator dependencies on first use (VENV, default
# ~/.cache/sdflash-venv) and writes its work files to SDFLASH_WORK (default ~/sdflash-tests).
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
VENV="${VENV:-$HOME/.cache/sdflash-venv}"
if [ ! -x "$VENV/bin/python" ]; then
  python3 -m venv "$VENV"
  "$VENV/bin/pip" install -q "unicorn==2.1.4"
fi
"$VENV/bin/python" -c "import unicorn; assert unicorn.__version__.startswith('2.1')"
export SDFLASH_WORK="${SDFLASH_WORK:-$HOME/sdflash-tests}"
exec "$VENV/bin/python" -I "$HERE/run_tests.py" --work "$SDFLASH_WORK" "$@"
