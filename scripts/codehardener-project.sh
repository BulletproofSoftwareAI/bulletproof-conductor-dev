#!/usr/bin/env bash
# codehardener-project.sh <name> <repository as the scanner sees it>
#
# Print the id of the Code Hardener project whose name AND repository both agree.
# None: it is created. Several, or none in a list that is longer than one answer
# (100 projects): stop with exit 1, because another repository's scan proves nothing
# here and a second project would split the history.
#
# Code Hardener requires a decision on sending code to an LLM when a project is
# created (REQ-SB-SEC-034). It is always "denied" here; an operator who wants Code
# Hardener's LLM scanners grants consent in Code Hardener.
set -euo pipefail

if [ "$#" -ne 2 ] || [ -z "$1" ] || [[ "$2" != /?* ]]; then
    echo "usage: codehardener-project.sh <name> <absolute path of the repository as the scanner sees it>" >&2
    exit 2
fi
CH="$(dirname "${BASH_SOURCE[0]}")/codehardener-curl.sh"
DIR="${2%/}"
URL="file://$(jq -rn --arg p "$DIR" '$p | split("/") | map(@uri) | join("/")')"

LIST="$(bash "$CH" GET '/api/v1/projects?limit=100')"
ID="$(printf '%s' "$LIST" | jq -er --arg n "$1" --arg p "$DIR" --arg u "$URL" '
    [.data[] | select(.name == $n and ((.repositoryUrl // "") | rtrimstr("/") | IN($u, $p, "file://" + $p))) | .id] as $ids
    | if ($ids | length) == 1 then $ids[0]
      elif ($ids | length) == 0 and (.meta.total | type) == "number" and .meta.total <= (.data | length) then "CREATE"
      else "STOP" end')"
if [ "$ID" = STOP ]; then
    echo "codehardener-project: several Code Hardener projects have this name and repository, or the list is too long to be sure that none has. Keep one project with this name and the repository URL $URL in Code Hardener." >&2
    exit 1
fi
if [ "$ID" = CREATE ]; then
    BODY="$(jq -cn --arg n "$1" --arg u "$URL" '{name: $n, repositoryUrl: $u, consent: "denied"}')"
    ID="$(bash "$CH" POST /api/v1/projects "$BODY" | jq -er '.data.id')"
fi
printf '%s\n' "$ID"
