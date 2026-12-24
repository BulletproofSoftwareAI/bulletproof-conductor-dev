#!/usr/bin/env bash
# codehardener-curl.sh — the one place conductor-dev builds a Code Hardener request.
#
# Usage:
#   codehardener-curl.sh health
#       Probe the backend: GET <url>/health, then <url>/api/v1/health as a
#       fallback. Exit 0 and print the path that answered, or exit 1.
#   codehardener-curl.sh url
#       Print the base URL. The only way to read it: a URL that is not just
#       scheme://host[:port][/path] may hold a secret and is refused, unprinted.
#   codehardener-curl.sh GET  <path>
#   codehardener-curl.sh POST <path> <json-body>
#       <path> starts with /api/v1/ (query string allowed). Prints the response
#       body on stdout; exits non-zero when curl fails or the server answers
#       with an HTTP error (the body is still printed).
#
# Settings (environment):
#   CODEHARDENER_URL      base URL, default http://localhost:4000 (the port a
#                         stock Code Hardener docker-compose.yml publishes).
#   CODEHARDENER_API_KEY  Code Hardener API key. When set, every request sends
#                         "Authorization: ApiKey <key>" and no X-User-Id. The key
#                         is handed to curl on stdin (--config -), never on the
#                         command line, and every occurrence of it in curl's
#                         output is replaced with [REDACTED].
#   CODEHARDENER_USER     used only when CODEHARDENER_API_KEY is unset: sent as
#                         X-User-Id (default dev@codehardener.local). Only a
#                         development-mode Code Hardener honours that header
#                         (CODEHARDENER_DEV_HEADER_AUTH=1, NODE_ENV not
#                         production); a one-line warning says so on stderr.

set -euo pipefail
LC_ALL=C # compare bytes: in a UTF-8 locale a pattern stops at a byte that is no valid text

URL="${CODEHARDENER_URL:-http://localhost:4000}"
URL="${URL%/}"
KEY="${CODEHARDENER_API_KEY:-}"
USER_ID="${CODEHARDENER_USER:-dev@codehardener.local}"

die() { printf 'codehardener-curl: %s\n' "$1" >&2; exit 2; }

# Replace every occurrence of the key with [REDACTED] (literal match, not a pattern).
redact() {
    if [ -n "$KEY" ]; then
        local s="$1"
        printf '%s' "${s//"$KEY"/[REDACTED]}"
    else
        printf '%s' "$1"
    fi
}

PLAIN_URL='^https?://([A-Za-z0-9._-]+|\[[0-9A-Fa-f:.]+\])(:[0-9]{1,5})?(/[A-Za-z0-9._~%+:/-]*)?$'
[[ "$URL" =~ $PLAIN_URL ]] \
    || die "CODEHARDENER_URL must start with http:// or https:// and have only a host, port and path (no user name, password, query or fragment)"

# The key may be in it percent-encoded, more than once too: each %XX is decoded until nothing changes.
if [ -n "$KEY" ]; then
    PLAIN="$URL"
    while :; do
        [[ "$PLAIN" != *"$KEY"* ]] || die "CODEHARDENER_URL contains the value of CODEHARDENER_API_KEY"
        BEFORE="$PLAIN" PLAIN="" REST="$BEFORE"
        while [[ "$REST" =~ ^([^%]*)%([0-9A-Fa-f][0-9A-Fa-f])(.*)$ ]]; do
            printf -v CHAR '%b' "\\x${BASH_REMATCH[2]}"
            PLAIN+="${BASH_REMATCH[1]}$CHAR" REST="${BASH_REMATCH[3]}"
        done
        PLAIN+="$REST"
        [ "$PLAIN" != "$BEFORE" ] || break
    done
fi

if [ "$*" = "url" ]; then
    printf '%s\n' "$URL"
    exit 0
fi

if [ "${1:-}" = "health" ]; then
    [ "$#" -eq 1 ] || die "usage: codehardener-curl.sh health"
    # The health routes need no credential, so none is sent.
    for path in /health /api/v1/health; do
        if curl -sf --max-time "${CODEHARDENER_HEALTH_TIMEOUT:-5}" -o /dev/null "${URL}${path}" 2>/dev/null; then
            printf '%s\n' "$path"
            exit 0
        fi
    done
    exit 1
fi

[ "$#" -ge 2 ] || die "usage: codehardener-curl.sh health | GET <path> | POST <path> <json-body>"
METHOD="$1"
REQ_PATH="$2"
case "$METHOD" in
    GET)  [ "$#" -eq 2 ] || die "GET takes no body" ;;
    POST) [ "$#" -eq 3 ] || die "POST needs a JSON body" ;;
    *) die "method must be GET or POST" ;;
esac
case "$REQ_PATH" in
    /api/v1/*) ;;
    *) die "path must start with /api/v1/" ;;
esac
case "$REQ_PATH" in
    *[[:space:]]*|*[[:cntrl:]]*) die "path must not contain whitespace or control characters" ;;
esac

# Header lines go to curl on stdin as a config file, so the key never appears in
# argv (ps) or in a file on disk. Config strings are double-quoted: escape \ and ".
CONFIG=""
if [ -n "$KEY" ]; then
    case "$KEY" in
        *[[:cntrl:]]*) die "CODEHARDENER_API_KEY contains a control character" ;;
    esac
    esc="${KEY//\\/\\\\}"
    esc="${esc//\"/\\\"}"
    CONFIG="header = \"Authorization: ApiKey ${esc}\""
else
    case "$USER_ID" in
        *[[:cntrl:]]*) die "CODEHARDENER_USER contains a control character" ;;
    esac
    echo "codehardener-curl: WARNING: CODEHARDENER_API_KEY is not set; sending X-User-Id, which only a development-mode Code Hardener accepts (CODEHARDENER_DEV_HEADER_AUTH=1, NODE_ENV not production)." >&2
    esc="${USER_ID//\\/\\\\}"
    esc="${esc//\"/\\\"}"
    CONFIG="header = \"X-User-Id: ${esc}\""
fi

ARGS=(-sS --fail-with-body --max-time "${CODEHARDENER_REQUEST_TIMEOUT:-60}" --config - -X "$METHOD")
if [ "$METHOD" = "POST" ]; then
    ARGS+=(-H "Content-Type: application/json" --data-binary "$3")
fi
ARGS+=("${URL}${REQ_PATH}")

ERR_FILE="$(mktemp "${TMPDIR:-/tmp}/codehardener-curl.XXXXXX")"
trap 'rm -f "$ERR_FILE"' EXIT
set +e
OUT="$(printf '%s\n' "$CONFIG" | curl "${ARGS[@]}" 2>"$ERR_FILE")"
RC=$?
set -e
redact "$OUT"
[ -n "$OUT" ] && printf '\n'
if [ -s "$ERR_FILE" ]; then
    redact "$(cat "$ERR_FILE")" >&2
    printf '\n' >&2
fi
exit "$RC"
