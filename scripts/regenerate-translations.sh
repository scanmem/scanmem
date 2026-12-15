#!/bin/bash
#
# Update po/*.po with the current strings of the GUI and compile them.
# New strings are added untranslated or marked as fuzzy with a guess that is
# not used until somebody reviews it and removes the mark.
#
# The source tree must be configured. scripts/dev.sh does that then runs this.

set -e

cd "$(dirname "${BASH_SOURCE[0]}")/.."

if [ ! -f po/Makefile ]; then
    echo "Not configured yet, run scripts/dev.sh or ./autogen.sh && ./configure first." >&2
    exit 1
fi

old=$(mktemp -d)
trap 'rm -rf "$old"' EXIT
cp -p po/*.po "$old"

make -s -C po update-po

# Any change to the sources moves line numbers and updates the creation date.
# Keep the old file if nothing else is different, to not clutter `git diff`.
strings() {
    grep -v -e '^#: ' -e '^"POT-Creation-Date: ' "$1"
}
for po in po/*.po; do
    if cmp -s <(strings "$old/${po##*/}") <(strings "$po"); then
        cp -p "$old/${po##*/}" "$po"
    fi
done

make -s -C po
