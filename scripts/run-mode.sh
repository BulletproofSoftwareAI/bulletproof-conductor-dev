#!/usr/bin/env bash
# run-mode.sh: decide whether this conductor session is attended (interactive)
# or unattended, and print why, as one line of JSON:
#
#   {"mode":"unattended","source":"env CLAUDE_CODE_SESSION_ATTENDED=0"}
#
# When Claude Code's CLAUDE_CODE_SESSION_ID is set (it equals the session_id
# that hooks receive), it is added as "session_id". The conductor records it in
# run_mode.session_id, so hooks/scripts/ask-guard.sh can tell this session's
# --unattended choice from a state file a past session left behind.
#
# Usage: run-mode.sh [--flag unattended|interactive]
#
# The first signal that is present decides (docs/UNATTENDED.md, "Run mode"):
#   1. --flag: the operator typed --unattended or --interactive after /conduct.
#      The conductor parses $ARGUMENTS itself and passes only the word, so no
#      argument text ever reaches a shell.
#   2. CONDUCTOR_UNATTENDED: the operator's setting (env, or the "env" block of
#      settings.json). 1/true/yes/on = unattended, 0/false/no/off = interactive.
#   3. CLAUDE_CODE_SESSION_ATTENDED: Claude Code sets 0 under `claude -p`, 1 in
#      a terminal session. A 0 counts only with entrypoint sdk-cli or none.
#   4. CLAUDE_CODE_ENTRYPOINT=sdk-cli: Claude Code's print mode (`claude -p`).
#   5. Otherwise interactive: the current behaviour stays the default.
#
# Exit 0 with the JSON line; exit 2 on a usage error (nothing printed on stdout).

set -euo pipefail

flag=""
while [ "$#" -gt 0 ]; do
    case "$1" in
        --flag)
            [ "$#" -ge 2 ] || { echo "run-mode.sh: --flag needs a value" >&2; exit 2; }
            flag="$2"
            shift 2
            ;;
        *)
            echo "run-mode.sh: unknown argument (only --flag unattended|interactive is accepted)" >&2
            exit 2
            ;;
    esac
done

session_id=""
case "${CLAUDE_CODE_SESSION_ID:-}" in
    *[!A-Za-z0-9-]*|"") ;;  # anything but a plain id is left out, never echoed
    *) session_id="$CLAUDE_CODE_SESSION_ID" ;;
esac

emit() {
    # $1 = mode, $2 = source: fixed strings chosen below. session_id is limited
    # to [A-Za-z0-9-] above. So plain printf is valid JSON.
    if [ -n "$session_id" ]; then
        printf '{"mode":"%s","source":"%s","session_id":"%s"}\n' "$1" "$2" "$session_id"
    else
        printf '{"mode":"%s","source":"%s"}\n' "$1" "$2"
    fi
}

case "$flag" in
    "") ;;
    unattended)  emit unattended "flag --unattended"; exit 0 ;;
    interactive) emit interactive "flag --interactive"; exit 0 ;;
    *) echo "run-mode.sh: --flag must be unattended or interactive" >&2; exit 2 ;;
esac

setting="${CONDUCTOR_UNATTENDED:-}"
case "$(printf '%s' "$setting" | tr '[:upper:]' '[:lower:]')" in
    "") ;;
    1|true|yes|on)  emit unattended "env CONDUCTOR_UNATTENDED=1"; exit 0 ;;
    0|false|no|off) emit interactive "env CONDUCTOR_UNATTENDED=0"; exit 0 ;;
    *) echo "run-mode.sh: CONDUCTOR_UNATTENDED must be 1/true/yes/on or 0/false/no/off; ignoring it" >&2 ;;
esac

# SESSION_ATTENDED=0 is trusted only from claude -p (entrypoint sdk-cli) or when no
# entrypoint is set. Hosts that drive Claude Code over stream-json for a person, such
# as an IDE extension, can report 0 while that person can still answer AskUserQuestion,
# so a 0 from any other entrypoint stays interactive. Such hosts run unattended only
# with CONDUCTOR_UNATTENDED=1 or --unattended.
entrypoint="${CLAUDE_CODE_ENTRYPOINT:-}"
case "${CLAUDE_CODE_SESSION_ATTENDED:-}" in
    0)
        if [ -z "$entrypoint" ] || [ "$entrypoint" = "sdk-cli" ]; then
            emit unattended "env CLAUDE_CODE_SESSION_ATTENDED=0"; exit 0
        fi
        ;;
    1) emit interactive "env CLAUDE_CODE_SESSION_ATTENDED=1"; exit 0 ;;
esac

if [ "${CLAUDE_CODE_ENTRYPOINT:-}" = "sdk-cli" ]; then
    emit unattended "env CLAUDE_CODE_ENTRYPOINT=sdk-cli"
    exit 0
fi

emit interactive "default"
