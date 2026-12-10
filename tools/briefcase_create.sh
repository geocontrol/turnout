#!/usr/bin/env bash
# `briefcase create`, failing if it quietly did nothing.
#
#   tools/briefcase_create.sh <platform> [format] [briefcase options...]
#
# With --no-input, Briefcase finds an existing build directory, prints
# "Aborting creation of app ..." and still exits 0, so the next `build`
# packages whatever stale code was already there (the packaging spike,
# finding 6). This removes the old build first and treats that line as a
# failure anyway, belt and braces.
set -euo pipefail

rm -rf build/turnout
log=$(mktemp)
briefcase create "$@" --no-input 2>&1 | tee "$log"
if grep -q "Aborting creation" "$log"; then
  echo "::error::briefcase create aborted: an old build directory was reused"
  exit 1
fi
