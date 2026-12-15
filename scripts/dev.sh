#!/bin/bash
#
# Build the working tree and run GameConqueror from it, without installing.
# Any arguments are passed on to GameConqueror, e.g.: scripts/dev.sh <pid>
#
# To run GameConqueror as root, use scripts/dev-root.sh.

set -e

ROOT=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)

# Build in a subshell, so that GameConqueror starts in the caller's directory
(
    cd "$ROOT"
    if [ ! -f Makefile ] || [ ! -f gui/consts.py ]; then
        [ -x configure ] || ./autogen.sh
        ./configure --prefix=/usr --enable-gui
    fi
    make -s -j"$(nproc)"
)

if [ -n "$DEV_AS_ROOT" ]; then
    # pkexec clears the environment, so pass on what is needed to open a window.
    # -B keeps root from writing __pycache__ files into the source tree.
    run=(pkexec env)
    [ -z "$DISPLAY" ] || run+=("DISPLAY=$DISPLAY")
    [ -z "$XAUTHORITY" ] || run+=("XAUTHORITY=$XAUTHORITY")
    run+=(python3 -B)
else
    run=(python3)
    scope=$(cat /proc/sys/kernel/yama/ptrace_scope 2>/dev/null || echo 0)
    if [ "$scope" != 0 ] && [ "$(id -u)" != 0 ]; then
        echo "warning: ptrace_scope is $scope, attaching to most processes will fail." >&2
        echo "Use scripts/dev-root.sh to run as root instead." >&2
    fi
fi

# consts.py holds the installed library path. Override it in memory only, so
# that a later `make install` does not ship a path into this source tree.
exec "${run[@]}" - "$ROOT" "$@" <<'PY'
import os
import runpy
import sys

root = sys.argv.pop(1)
gui = os.path.join(root, 'gui')
sys.path.insert(0, gui)

import consts
consts.LIBDIR = os.path.join(root, '.libs')

runpy.run_path(os.path.join(gui, 'GameConqueror.py'), run_name='__main__')
PY
