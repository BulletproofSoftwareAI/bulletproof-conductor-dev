#!/usr/bin/env bash
# test-session-start-preflight.sh — behavioural tests for the Code Hardener
# preflight in hooks/scripts/session-start.sh.
#
# Deterministic: a stub `curl` placed first on PATH decides whether the health
# probe "answers", so the result never depends on whether a real Code Hardener
# happens to be running on this machine. HOME and MEMORY_FILE point into a temp
# dir so the hook cannot touch the caller's real files.
#
# Run: bash tests/test-session-start-preflight.sh   (exit 0 = all pass)

set -uo pipefail

PLUGIN_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
HOOK="$PLUGIN_ROOT/hooks/scripts/session-start.sh"

command -v jq >/dev/null 2>&1 || { echo "SKIP: jq not installed"; exit 0; }

TMP="$(mktemp -d "${TMPDIR:-/tmp}/cd-preflight.XXXXXX")"
trap 'rm -rf "$TMP"' EXIT

mkdir -p "$TMP/bin-down" "$TMP/bin-up" "$TMP/home" "$TMP/proj"
printf '#!/bin/sh\nexit 7\n' > "$TMP/bin-down/curl"   # 7 = could not connect
printf '#!/bin/sh\nexit 0\n' > "$TMP/bin-up/curl"
chmod +x "$TMP/bin-down/curl" "$TMP/bin-up/curl"

PASS=0
FAIL=0
ok()  { echo "PASS $*"; PASS=$((PASS + 1)); }
bad() { echo "FAIL $*"; FAIL=$((FAIL + 1)); }

write_state() {
    printf '{"project_name":"preflight-test","tier":"%s","current_phase":{"number":1,"name":"x"}}\n' "$1" \
        > "$TMP/proj/conductor-state.json"
}

# run_hook <bin-dir> [VAR=value ...] — prints the hook's stdout
run_hook() {
    local bindir="$1"; shift
    (
        cd "$TMP/proj" || exit 99
        env -u CODEHARDENER_URL -u CODEHARDENER_API_KEY -u CONDUCTOR_SKIP_HARDENING \
            HOME="$TMP/home" MEMORY_FILE="$TMP/home/MEMORY.md" \
            PATH="$bindir:$PATH" "$@" bash "$HOOK" 2>/dev/null
    )
}

# 1. Not configured + nothing answers -> WARNING naming the variable, valid JSON.
write_state STANDARD
OUT="$(run_hook "$TMP/bin-down")"
if printf '%s' "$OUT" | jq -e '.systemMessage | startswith("WARNING: Code Hardener is not configured") and contains("CODEHARDENER_URL")' >/dev/null 2>&1; then
    ok "unset CODEHARDENER_URL degrades to a WARNING"
else
    bad "unset CODEHARDENER_URL: got '$OUT'"
fi
if printf '%s' "$OUT" | jq -e '.systemMessage | contains("BLOCK this workflow") | not' >/dev/null 2>&1; then
    ok "not-configured warning does not claim a hard failure"
else
    bad "not-configured warning reads as a failure: '$OUT'"
fi

# 2. Configured + unreachable -> PREFLIGHT notice naming the configured URL.
OUT="$(run_hook "$TMP/bin-down" CODEHARDENER_URL=http://ch.example.com:7002)"
if printf '%s' "$OUT" | jq -e '.systemMessage | startswith("PREFLIGHT:") and contains("http://ch.example.com:7002")' >/dev/null 2>&1; then
    ok "configured-but-unreachable emits PREFLIGHT with the configured URL"
else
    bad "configured-but-unreachable: got '$OUT'"
fi

# 3. Configured + reachable + API key set -> silent ({}).
FAKE_KEY="test-only-key-not-a-credential"
OUT="$(run_hook "$TMP/bin-up" CODEHARDENER_URL=http://ch.example.com:7002 "CODEHARDENER_API_KEY=$FAKE_KEY")"
[ "$OUT" = "{}" ] && ok "configured, reachable and keyed is silent" || bad "configured+reachable: got '$OUT'"

# 4. Not configured but the default answers (key set) -> silent (zero-config local install).
OUT="$(run_hook "$TMP/bin-up" "CODEHARDENER_API_KEY=$FAKE_KEY")"
[ "$OUT" = "{}" ] && ok "default localhost answering is silent" || bad "default answering: got '$OUT'"

# 4b. Reachable but no API key -> WARNING that X-User-Id works only on a
#     development-mode Code Hardener (a stock install runs NODE_ENV=production).
OUT="$(run_hook "$TMP/bin-up" CODEHARDENER_URL=http://ch.example.com:4000)"
if printf '%s' "$OUT" | jq -e '.systemMessage | startswith("WARNING: CODEHARDENER_API_KEY is not set") and contains("X-User-Id") and contains("development-mode")' >/dev/null 2>&1; then
    ok "reachable without CODEHARDENER_API_KEY warns that X-User-Id is development-only"
else
    bad "reachable without key: got '$OUT'"
fi

# 4c. The key never appears in the hook's output, whatever the outcome.
for bin in bin-up bin-down; do
    OUT="$(run_hook "$TMP/$bin" CODEHARDENER_URL=http://ch.example.com:4000 "CODEHARDENER_API_KEY=$FAKE_KEY")"
    case "$OUT" in
        *"$FAKE_KEY"*) bad "the API key leaked into the hook output ($bin)" ;;
        *) ok "the API key is not in the hook output ($bin)" ;;
    esac
done

# 4d. The probe asks <default http://localhost:4000>/health first and
#     /api/v1/health only when /health does not answer.
mkdir -p "$TMP/bin-rec"
printf '#!/bin/sh\nfor a in "$@"; do last="$a"; done\necho "$last" >> "%s"\ncase "$last" in */api/v1/health) exit 0 ;; esac\nexit 22\n' \
    "$TMP/probes.log" > "$TMP/bin-rec/curl"
chmod +x "$TMP/bin-rec/curl"
: > "$TMP/probes.log"
OUT="$(run_hook "$TMP/bin-rec" "CODEHARDENER_API_KEY=$FAKE_KEY")"
PROBES="$(tr '\n' ' ' < "$TMP/probes.log")"
[ "$PROBES" = "http://localhost:4000/health http://localhost:4000/api/v1/health " ] \
    && ok "health probe: /health first, /api/v1/health as fallback, default port 4000" \
    || bad "health probe order: '$PROBES'"
[ "$OUT" = "{}" ] && ok "a deployment that serves only /api/v1/health counts as reachable" \
    || bad "fallback health path: got '$OUT'"

# 5. Explicit operator opt-out -> silent even when unreachable.
OUT="$(run_hook "$TMP/bin-down" CONDUCTOR_SKIP_HARDENING=1)"
[ "$OUT" = "{}" ] && ok "CONDUCTOR_SKIP_HARDENING silences the preflight" || bad "skip override: got '$OUT'"

# 6. Tiers that do not require the gate -> silent.
for t in MINOR TRIVIAL; do
    write_state "$t"
    OUT="$(run_hook "$TMP/bin-down")"
    [ "$OUT" = "{}" ] && ok "tier $t does not run the preflight" || bad "tier $t: got '$OUT'"
done

# 7. MAJOR behaves like STANDARD.
write_state MAJOR
OUT="$(run_hook "$TMP/bin-down")"
printf '%s' "$OUT" | jq -e '.systemMessage | startswith("WARNING:")' >/dev/null 2>&1 \
    && ok "tier MAJOR runs the preflight" || bad "tier MAJOR: got '$OUT'"

# 7b. A URL that may hold a secret is refused, and no part of it is printed.
write_state STANDARD
for secret in 'http://u:EXAMPLE-changeme@ch.example.com' 'http://ch.example.com/?access=EXAMPLE-changeme' 'http://ch.example.com/#EXAMPLE-changeme'; do
    for bin in bin-down bin-up; do
        OUT="$(run_hook "$TMP/$bin" "CODEHARDENER_URL=$secret")"
        printf '%s' "$OUT" | jq -e '.systemMessage | contains("CODEHARDENER_URL is refused")' >/dev/null 2>&1 && [ "${OUT#*changeme}" = "$OUT" ] \
            && ok "a URL that may hold a secret is refused and not printed ($bin)" || bad "secret in URL ($bin): got '$OUT'"
    done
done

# 8. A URL containing a double quote cannot corrupt the hook's JSON output.
OUT="$(run_hook "$TMP/bin-down" 'CODEHARDENER_URL=http://x"y.example.com')"
printf '%s' "$OUT" | jq -e '.systemMessage | contains("CODEHARDENER_URL is refused")' >/dev/null 2>&1 \
    && ok "quote in CODEHARDENER_URL still yields valid JSON" || bad "quoted URL: got '$OUT'"

# 10. The status summary fails (here: current_phase is a string, so the jq that
#     renders the summary errors) -> the preflight STILL runs. The hook reads the
#     summary with `|| STATUS=""`; it used to be `|| exit 0`, which silently
#     dropped the Code Hardener warning whenever the summary could not render.
printf '{"project_name":"preflight-test","tier":"STANDARD","current_phase":"three"}\n' \
    > "$TMP/proj/conductor-state.json"
OUT="$(run_hook "$TMP/bin-down")"
if printf '%s' "$OUT" | jq -e '.systemMessage | startswith("WARNING: Code Hardener is not configured")' >/dev/null 2>&1; then
    ok "a failing status summary does not suppress the preflight warning"
else
    bad "failing status summary suppressed the preflight: got '$OUT'"
fi

# 9. No state file -> hook exits 0 and prints nothing.
rm -f "$TMP/proj/conductor-state.json"
OUT="$(run_hook "$TMP/bin-down")"; RC=$?
[ "$RC" -eq 0 ] && [ -z "$OUT" ] && ok "no conductor-state.json: silent exit 0" || bad "no state: rc=$RC out='$OUT'"

echo "preflight: $PASS passed, $FAIL failed"
[ "$FAIL" -eq 0 ]
