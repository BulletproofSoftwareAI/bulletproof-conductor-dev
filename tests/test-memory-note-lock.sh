#!/usr/bin/env bash
# test-memory-note-lock.sh — the Live Notes lock lives beside MEMORY_FILE, not at
# a fixed name in /tmp.
#
# hooks/scripts/memory-note.sh and rewrite_capacity_header in
# hooks/scripts/lib/memory-helpers.sh serialised their writes with
# `mkdir /tmp/memory-note.lock.d`. /tmp is shared: any other local user (or an
# unrelated MEMORY_FILE on the same machine) holding a directory of that name
# made memory-note.sh fail with "lock timeout" (exit 7) and made the
# SessionStart capacity-header rewrite skip, for as long as the directory
# existed. The lock is now "${MEMORY_FILE}.lock.d".
#
# The one thing this test does outside its scratch directory: it makes sure
# /tmp/memory-note.lock.d exists while the cases run. If the test created it,
# the test removes it (rmdir, only if still empty); if it was already there it
# is left exactly as found.
#
# Run: bash tests/test-memory-note-lock.sh   (exit 0 = all pass)

set -uo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
MEMORY_NOTE="$ROOT/hooks/scripts/memory-note.sh"
MEMORY_HELPERS="$ROOT/hooks/scripts/lib/memory-helpers.sh"
OLD_LOCK="/tmp/memory-note.lock.d"

PASS=0
FAIL=0
ok()  { PASS=$((PASS + 1)); echo "PASS: $1"; }
bad() { FAIL=$((FAIL + 1)); echo "FAIL: $1"; }

TMP="$(mktemp -d)"
MADE_OLD_LOCK=0
cleanup() {
    [ "$MADE_OLD_LOCK" -eq 1 ] && rmdir "$OLD_LOCK" 2>/dev/null
    [ -n "${TMP:-}" ] && [ -d "$TMP" ] && find "$TMP" -depth -delete 2>/dev/null
}
trap cleanup EXIT

# new_memory <name>: a MEMORY.md with an Index line and an empty Live Notes region.
new_memory() {
    MEM="$TMP/$1/MEMORY.md"
    mkdir -p "$TMP/$1"
    printf '%s\n' '# Memory' 'index line' '<!-- LIVE_NOTES_START -->' \
        '## Live Notes (agent-curated, 2200 char cap) [0% — 0/2200 chars]' '' '<!-- LIVE_NOTES_END -->' > "$MEM"
}
header_rewrite() {  # runs rewrite_capacity_header on $MEM; sets ERR
    ERR="$(MEMORY_FILE="$MEM" bash -c 'source "$1"; rewrite_capacity_header' _ "$MEMORY_HELPERS" 2>&1 >/dev/null)"
}

# Someone else holds the old fixed name for the whole test.
if mkdir "$OLD_LOCK" 2>/dev/null; then MADE_OLD_LOCK=1; fi
[ -d "$OLD_LOCK" ] || { bad "harness: $OLD_LOCK is not a directory"; echo "memory-note-lock: $PASS passed, $FAIL failed"; exit 1; }

# --- memory-note.sh ---------------------------------------------------------------
new_memory note
OUT="$(MEMORY_FILE="$MEM" bash "$MEMORY_NOTE" add "first note" 2>&1)"; RC=$?
{ [ "$RC" -eq 0 ] && grep -qx 'first note' "$MEM"; } \
    && ok "memory-note add succeeds while another party holds $OLD_LOCK" \
    || bad "memory-note add with $OLD_LOCK held: exit=$RC ($OUT)"
[ ! -e "$MEM.lock.d" ] \
    && ok "memory-note releases its lock beside MEMORY_FILE" \
    || bad "memory-note left $MEM.lock.d behind"
[ -d "$OLD_LOCK" ] \
    && ok "memory-note does not remove a /tmp lock it does not own" \
    || bad "memory-note removed $OLD_LOCK"

# The lock still excludes a concurrent writer of the SAME file.
new_memory contended
mkdir "$MEM.lock.d"
OUT="$(MEMORY_FILE="$MEM" bash "$MEMORY_NOTE" add "blocked note" 2>&1)"; RC=$?
{ [ "$RC" -eq 7 ] && ! grep -q 'blocked note' "$MEM"; } \
    && ok "memory-note still times out (exit 7) when the lock beside MEMORY_FILE is held, and writes nothing" \
    || bad "memory-note with $MEM.lock.d held: exit=$RC ($OUT)"
[ -d "$MEM.lock.d" ] \
    && ok "memory-note does not remove a lock it failed to acquire" \
    || bad "memory-note removed a lock held by another writer"
rmdir "$MEM.lock.d" 2>/dev/null

# Two files, two locks: a held lock on one MEMORY_FILE does not block another.
new_memory other
mkdir "$TMP/contended/MEMORY.md.lock.d"
OUT="$(MEMORY_FILE="$MEM" bash "$MEMORY_NOTE" add "independent note" 2>&1)"; RC=$?
{ [ "$RC" -eq 0 ] && grep -qx 'independent note' "$MEM"; } \
    && ok "a lock held for one MEMORY_FILE does not block a different MEMORY_FILE" \
    || bad "memory-note on a second file: exit=$RC ($OUT)"
rmdir "$TMP/contended/MEMORY.md.lock.d" 2>/dev/null

# A MEMORY_FILE whose directory does not exist is still "unreadable/missing"
# (exit 3), not a lock timeout: there is no directory to put a lock in.
OUT="$(MEMORY_FILE="$TMP/no-such-dir/MEMORY.md" bash "$MEMORY_NOTE" add "x" 2>&1)"; RC=$?
[ "$RC" -eq 3 ] \
    && ok "a missing MEMORY_FILE is still reported as exit 3" \
    || bad "missing MEMORY_FILE: exit=$RC ($OUT)"

# --- rewrite_capacity_header (SessionStart) ----------------------------------------
new_memory header
printf '%s\n' '# Memory' '<!-- LIVE_NOTES_START -->' \
    '## Live Notes (agent-curated, 2200 char cap) [0% — 0/2200 chars]' '' 'twelve chars' '' '<!-- LIVE_NOTES_END -->' > "$MEM"
header_rewrite
{ ! grep -q ' 0/2200 chars' "$MEM" && grep -q '/2200 chars' "$MEM" && ! grep -q 'lock contention' <<<"$ERR"; } \
    && ok "capacity header is rewritten while another party holds $OLD_LOCK" \
    || bad "capacity header not rewritten with $OLD_LOCK held: $(grep 'Live Notes' "$MEM") / $ERR"
[ ! -e "$MEM.lock.d" ] \
    && ok "rewrite_capacity_header releases its lock beside MEMORY_FILE" \
    || bad "rewrite_capacity_header left $MEM.lock.d behind"

new_memory header-contended
printf '%s\n' '# Memory' '<!-- LIVE_NOTES_START -->' \
    '## Live Notes (agent-curated, 2200 char cap) [0% — 0/2200 chars]' '' 'twelve chars' '' '<!-- LIVE_NOTES_END -->' > "$MEM"
mkdir "$MEM.lock.d"
header_rewrite
{ grep -q ' 0/2200 chars' "$MEM" && grep -q 'lock contention' <<<"$ERR" && [ -d "$MEM.lock.d" ]; } \
    && ok "capacity header rewrite still yields to a writer holding the lock beside MEMORY_FILE" \
    || bad "capacity header rewrite ignored a held lock: $(grep 'Live Notes' "$MEM") / $ERR"
rmdir "$MEM.lock.d" 2>/dev/null

echo "memory-note-lock: $PASS passed, $FAIL failed"
[ "$FAIL" -eq 0 ]
