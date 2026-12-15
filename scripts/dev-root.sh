#!/bin/bash
#
# Like dev.sh, but runs GameConqueror as root, asking for a password the same
# way as the installed version. The build itself still runs as the current user.

if [ "$(id -u)" = 0 ]; then
    echo "Run this as your normal user, it asks for the password itself." >&2
    exit 1
fi

DEV_AS_ROOT=1 exec "$(dirname "${BASH_SOURCE[0]}")/dev.sh" "$@"
