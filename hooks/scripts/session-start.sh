#!/usr/bin/env bash
# SessionStart hook: detect conductor-state.json and report status
# Writes the status summary to conductor-last-status.txt next to the state file
# and prints only the Code Hardener preflight systemMessage (or {}) on stdout

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck disable=SC1091  # sourced file is sibling, not in shellcheck CWD
source "$SCRIPT_DIR/lib/state-utils.sh"
# shellcheck disable=SC1091  # sourced file is sibling, not in shellcheck CWD
source "$SCRIPT_DIR/lib/memory-helpers.sh"

# Recompute Live Notes capacity header (E4 Bounded Memory — REQ-CDV-HERMES-003)
# Runs unconditionally — must precede any early exit so every session start
# keeps the capacity header current regardless of workflow state.
rewrite_capacity_header 2>/dev/null || true

# Try to find conductor-state.json
STATE_FILE="$(find_state_file 2>/dev/null)" || exit 0

# State file exists — read status.
# NOTE: a failure to build the status string must NOT skip the dependency
# preflight below. Previously this was `|| exit 0`, which meant an unrelated
# formatting failure silently disabled every check that followed it.
STATUS="$(get_status_summary 2>/dev/null)" || STATUS=""

if [ -n "$STATUS" ]; then
    # Write status to state file for /conduct status — don't print to stdout
    echo "$STATUS" > "$(dirname "$STATE_FILE")/conductor-last-status.txt" 2>/dev/null
fi

# ============================================================================
# DEPENDENCY PREFLIGHT (Phase P / P1)
#
# Code Hardener is an OPTIONAL service dependency (recorded under "services"
# in the root plugin.json; see docs/CONFIGURATION.md). At STANDARD and MAJOR
# tiers the hardening gate BLOCKS when Code Hardener is unreachable — but
# historically that was only discovered at the gate, after several phases of
# expensive work had already run.
#
# This reports the missing dependency at session start instead. It is advisory
# by design (a SessionStart hook must not block a session); the authoritative
# block remains at the gate.
#
#   CODEHARDENER_URL set    -> probe it; unreachable => PREFLIGHT notice.
#   CODEHARDENER_URL unset  -> "not configured": probe the service's default
#                              (http://localhost:4000) briefly; if nothing
#                              answers, emit a WARNING that names the variable
#                              instead of asserting a failure. Users who do not
#                              run Code Hardener get a hint, not an error.
#   CONDUCTOR_SKIP_HARDENING set -> silent (explicit operator opt-out).
#   Reachable, CODEHARDENER_API_KEY unset -> WARNING: the gate falls back to
#                              the X-User-Id header, which only a
#                              development-mode Code Hardener accepts. The key
#                              itself is never put into a message.
#
# Health: GET <url>/health (what Code Hardener serves), then <url>/api/v1/health
# as a fallback for a deployment that serves it there. Neither needs a credential.
#
# Fail-open: any error here is silent and never disrupts session start.
# ============================================================================
_preflight_services() {
    command -v jq >/dev/null 2>&1 || return 0

    local tier
    # Read the canonical tier. Accept either location during the REQ-E-02
    # migration, but never default to a permissive value — an unknown tier
    # simply skips the advisory rather than assuming it is safe.
    tier="$(jq -r '.tier // .governance.conductor_tier // empty' "$STATE_FILE" 2>/dev/null)" || return 0
    [ -n "$tier" ] || return 0

    case "$tier" in
        STANDARD|MAJOR) ;;
        *) return 0 ;;
    esac

    # Operator has explicitly opted out for this run
    [ -n "${CONDUCTOR_SKIP_HARDENING:-}" ] && return 0

    local url configured max_time msg
    if [ -n "${CODEHARDENER_URL:-}" ]; then
        configured=1
        max_time=5
        # The helper refuses a URL that may hold a secret; such a URL is neither requested nor repeated.
        if ! url="$(bash "$SCRIPT_DIR/../../scripts/codehardener-curl.sh" url 2>/dev/null)"; then
            msg="PREFLIGHT: CODEHARDENER_URL is refused: it must have only http(s)://, a host, port and path (no user name, password, query or fragment), and not contain the API key. The hardening gate will BLOCK this workflow until it is corrected."
            jq -cn --arg m "$msg" '{systemMessage: $m}' 2>/dev/null || return 0
            return 1
        fi
    else
        configured=0
        url="http://localhost:4000"
        max_time=2
    fi

    local path
    if command -v curl >/dev/null 2>&1; then
        for path in /health /api/v1/health; do
            if curl -sf --max-time "$max_time" "${url%/}${path}" >/dev/null 2>&1; then
                [ -n "${CODEHARDENER_API_KEY:-}" ] && return 0
                msg="WARNING: CODEHARDENER_API_KEY is not set, so the hardening gate will send the X-User-Id header to Code Hardener at ${url}, which only a development-mode Code Hardener accepts (CODEHARDENER_DEV_HEADER_AUTH=1, NODE_ENV not production). Create a Code Hardener API key and set CODEHARDENER_API_KEY; see the README's Code Hardener section."
                jq -cn --arg m "$msg" '{systemMessage: $m}' 2>/dev/null || return 0
                return 1
            fi
        done
    fi

    if [ "$configured" -eq 1 ]; then
        msg="PREFLIGHT: tier ${tier} requires Code Hardener, which is unreachable at ${url} (CODEHARDENER_URL). The hardening gate will BLOCK this workflow. Start the service, correct CODEHARDENER_URL, or set CONDUCTOR_SKIP_HARDENING to record an explicit override."
    else
        msg="WARNING: Code Hardener is not configured (CODEHARDENER_URL is unset) and nothing answered at the default ${url}. It is an optional service, but tier ${tier} workflows stop at the hardening gate without it unless an operator override is recorded. Set CODEHARDENER_URL if you run it elsewhere, or set CONDUCTOR_SKIP_HARDENING=1 to silence this warning. See docs/CONFIGURATION.md."
    fi
    # jq builds the JSON so a URL containing quotes or backslashes cannot
    # corrupt the hook output.
    jq -cn --arg m "$msg" '{systemMessage: $m}' 2>/dev/null || return 0
    return 1
}

if _preflight_services; then
    # Silent — no stdout output
    echo "{}"
fi

exit 0
