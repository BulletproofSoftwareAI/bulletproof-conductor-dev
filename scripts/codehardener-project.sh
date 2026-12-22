#!/usr/bin/env bash
# codehardener-project.sh <name> <repository as the scanner sees it>
#
# Print the id of the Code Hardener project whose name AND repository both agree.
# None: it is created. Several, or a list that is not complete (one answer holds 100
# projects): stop with exit 1, because another repository's scan proves nothing here
# and a second project would split the history.
#
# Code Hardener requires a decision on sending code to an LLM when a project is
# created (REQ-SB-SEC-034). It is always "denied" here; an operator who wants Code
# Hardener's LLM scanners grants consent in Code Hardener.
set -euo pipefail

DIR="${2:-}"
while [[ "$DIR" == */ ]]; do DIR="${DIR%/}"; done
if [ "$#" -ne 2 ] || [ -z "$1" ] || [[ "$DIR" != /?* ]]; then
    echo "usage: codehardener-project.sh <name> <absolute path of the repository as the scanner sees it>" >&2
    exit 2
fi
CH="$(dirname "${BASH_SOURCE[0]}")/codehardener-curl.sh"
URL="file://$(jq -rn --arg p "$DIR" '$p | split("/") | map(@uri) | join("/")')"

LIST="$(bash "$CH" GET '/api/v1/projects?limit=100')"
ID="$(printf '%s' "$LIST" | jq -er --arg n "$1" --arg p "$DIR" --arg u "$URL" '
    # One form for every way to encode a URL. A path without file:// is no URL and is compared as it is.
    def hex: ascii_downcase | explode | map(if . > 96 then . - 87 else . - 48 end) | .[0] * 16 + .[1];
    def one_form: [scan("%[0-9A-Fa-f]{2}|[\\s\\S]") | if length < 3 then @uri else (.[1:] | hex) as $c
        | if $c < 128 then [$c] | implode | @uri else ascii_upcase end end] | join("");
    def bare: sub("/+$"; "");
    if (.data | type) != "array" or .meta.total != (.data | length) or any(.data[]; type != "object") then "STOP" else
      [.data[] | select(.name == $n and ((.repositoryUrl // "") | tostring
        | if startswith("file://") then (.[7:] | bare | one_form) == ($u[7:] | one_form) else bare == $p end)) | .id]
      | if length == 0 then "CREATE" elif length == 1 and (.[0] | type) == "string" and (.[0] | test("\\A[A-Za-z0-9_-]+\\z")) then .[0] else "STOP" end
    end')"
if [ "$ID" = STOP ]; then
    echo "codehardener-project: cannot tell which Code Hardener project is this repository's: several have this name and repository, or its id has other characters than letters, digits, - and _, or the list of projects is not complete (one answer holds 100) or not readable. Keep one project with this name and the repository URL $URL, and at most 100 projects, in Code Hardener." >&2
    exit 1
fi
if [ "$ID" = CREATE ]; then
    BODY="$(jq -cn --arg n "$1" --arg u "$URL" '{name: $n, repositoryUrl: $u, consent: "denied"}')"
    ID="$(bash "$CH" POST /api/v1/projects "$BODY" | jq -er '.data.id | select(type == "string" and test("\\A[A-Za-z0-9_-]+\\z"))')"
fi
printf '%s\n' "$ID"
