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
#                              (http://localhost:7002) briefly; if nothing
#                              answers, emit a WARNING that names the variable
#                              instead of asserting a failure. Users who do not
#                              run Code Hardener get a hint, not an error.
#   CONDUCTOR_SKIP_HARDENING set -> silent (explicit operator opt-out).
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

    local url health configured max_time msg
    if [ -n "${CODEHARDENER_URL:-}" ]; then
        configured=1
        url="$CODEHARDENER_URL"
        max_time=5
    else
        configured=0
        url="http://localhost:7002"
        max_time=2
    fi
    health="${url%/}/api/v1/health"

    if command -v curl >/dev/null 2>&1 \
        && curl -sf --max-time "$max_time" "$health" >/dev/null 2>&1; then
        return 0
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
