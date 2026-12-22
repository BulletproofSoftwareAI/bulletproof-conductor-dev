#!/usr/bin/env bash
# Launcher for scripts/scope-guard.py hook: the performance phase sized to the requirements, small
# builder chunks, and a phase exit that needs the performance check.
#
# Exit code: always 0. Fails open: with no Python 3.9+ it says so once per call and allows it.

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
GUARD="$(cd "$SCRIPT_DIR/../.." && pwd)/scripts/scope-guard.py"

for c in python3 /usr/bin/python3 /usr/local/bin/python3 /opt/homebrew/bin/python3; do
    if command -v "$c" >/dev/null 2>&1 && \
       "$c" -I -c 'import sys; sys.exit(0 if sys.version_info >= (3, 9) else 1)' 2>/dev/null; then
        "$c" -I "$GUARD" hook
        exit 0
    fi
done
echo "scope-guard: not checked: no Python 3.9+" >&2
exit 0
