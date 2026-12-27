#!/usr/bin/env bash
# PreToolUse hook (matcher: AskUserQuestion): in an unattended conductor run, refuse
# the question and tell the agent what to do instead.
#
# It acts only inside a conductor workflow: with no conductor-state.json at or
# above the working directory it prints nothing, so CONDUCTOR_UNATTENDED=1 in
# settings never blocks questions in unrelated sessions. Inside a workflow the
# question is refused when either:
#   - scripts/run-mode.sh, reading only the environment, says unattended
#     (CONDUCTOR_UNATTENDED=1, CLAUDE_CODE_SESSION_ATTENDED=0, or claude -p); or
#   - the state says the operator passed --unattended to /conduct IN THIS
#     SESSION: run_mode.mode == "unattended", run_mode.source == "flag
#     --unattended" and run_mode.session_id == the payload's session_id, and
#     the operator has not set CONDUCTOR_UNATTENDED=0.
# The --interactive flag recorded for THIS SESSION (run_mode.mode ==
# "interactive", run_mode.source == "flag --interactive", same session_id) wins
# over every environment signal, as the flag comes first in docs/UNATTENDED.md.
# A state written by a headless run (source "env ...") never blocks a question
# in an interactive session, including a --continue/--resume of that same
# session id; nor does a state from another session.
#
# Nobody is there to answer, so a question would stall the run. The deny reason
# points the agent at the ask-point table (docs/UNATTENDED.md): apply the
# documented default and record it in run_mode.decisions, or, for a hard-stop
# point, stop with the reason. In interactive mode the hook prints nothing and
# the question goes to the operator as before.
#
# Fail-open by design, like the other conductor hooks: if the mode cannot be
# read, the question is allowed (the interactive behaviour).

set -uo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PLUGIN_ROOT="$(cd "$SCRIPT_DIR/../.." && pwd)"
# shellcheck disable=SC1091  # sourced file is sibling, not in shellcheck CWD
source "$SCRIPT_DIR/lib/state-utils.sh"

# The payload's session_id is the only field read; the question's text is not.
payload="$(cat 2>/dev/null || true)"
hook_session=""
if command -v jq >/dev/null 2>&1; then
    hook_session="$(printf '%s' "$payload" | jq -r '.session_id // empty' 2>/dev/null)" || hook_session=""
else
    hook_session="$(printf '%s' "$payload" | python3 -I -c 'import json,sys
try:
    v = json.load(sys.stdin).get("session_id")
    print(v if isinstance(v, str) else "")
except Exception:
    pass' 2>/dev/null)" || hook_session=""
fi

# Outside a conductor workflow the hook never interferes.
find_state_file >/dev/null 2>&1 || exit 0

state_mode=""; state_source=""; state_session=""
if [ -n "$hook_session" ]; then
    state_mode="$(read_state_field '.run_mode.mode' 2>/dev/null)" || state_mode=""
    state_source="$(read_state_field '.run_mode.source' 2>/dev/null)" || state_source=""
    state_session="$(read_state_field '.run_mode.session_id' 2>/dev/null)" || state_session=""
fi

# The operator passed --interactive to /conduct in this session: the flag wins.
if [ "$state_mode" = "interactive" ] && [ "$state_source" = "flag --interactive" ] \
        && [ "$state_session" = "$hook_session" ]; then
    exit 0
fi

source_desc=""
env_mode="$(bash "$PLUGIN_ROOT/scripts/run-mode.sh" 2>/dev/null)" || env_mode=""
case "$env_mode" in
    *'"mode":"unattended"'*)
        source_desc="$(printf '%s' "$env_mode" | sed -n 's/.*"source":"\([^"]*\)".*/\1/p')"
        ;;
esac

case "$env_mode" in
    *'"source":"env CONDUCTOR_UNATTENDED=0"'*) exit 0 ;;  # the operator forced interactive
esac

if [ -z "$source_desc" ] && [ -n "$hook_session" ]; then
    if [ "$state_mode" = "unattended" ] && [ "$state_source" = "flag --unattended" ] \
            && [ "$state_session" = "$hook_session" ]; then
        source_desc="/conduct --unattended in this session"
    fi
fi

[ -n "$source_desc" ] || exit 0

reason="Unattended conductor run (${source_desc}): no one can answer AskUserQuestion. Do not ask. Find this ask point in docs/UNATTENDED.md (data/unattended-ask-points.json) and apply its unattended behaviour: for a default, take the documented default and append it to conductor-state.json run_mode.decisions; for a hard stop, record run_mode.stopped with the reason and stop. Everything recorded is listed in the final report for human sign-off."

printf '{"hookSpecificOutput":{"hookEventName":"PreToolUse","permissionDecision":"deny","permissionDecisionReason":"%s"}}\n' "$reason"
exit 0
