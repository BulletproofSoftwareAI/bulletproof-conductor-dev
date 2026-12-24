#!/usr/bin/env bash
# test-codehardener-client.sh — how conductor-dev authenticates to Code Hardener.
#
# scripts/codehardener-curl.sh builds every Code Hardener request. A stock
# Code Hardener runs NODE_ENV=production and refuses the X-User-Id header, so:
#   - CODEHARDENER_API_KEY set   -> "Authorization: ApiKey <key>", no X-User-Id;
#   - CODEHARDENER_API_KEY unset -> X-User-Id, with a one-line warning;
#   - the key never appears in curl's argv or in anything the helper prints;
#   - the health probe asks /health first, /api/v1/health only as a fallback;
#   - the default base URL is http://localhost:4000.
# The workflow side (workflows/hardening-loop.js) is checked too: its scan prompt
# routes every request through the helper and carries no credential.
#
# Deterministic: a stub `curl` first on PATH records its argv and its stdin
# (the --config - stream that carries the header) and answers from env knobs.
# No network, no real Code Hardener.
#
# Run: bash tests/test-codehardener-client.sh   (exit 0 = all pass)

set -uo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
HELPER="$ROOT/scripts/codehardener-curl.sh"
WORKFLOW="$ROOT/workflows/hardening-loop.js"
HARNESS="$ROOT/tests/lib/run-hardening-workflow.mjs"

PASS=0
FAIL=0
ok()  { PASS=$((PASS + 1)); echo "PASS: $1"; }
bad() { FAIL=$((FAIL + 1)); echo "FAIL: $1"; }

TMP="$(mktemp -d "${TMPDIR:-/tmp}/cd-chclient.XXXXXX")"
cleanup() { [ -n "${TMP:-}" ] && [ -d "$TMP" ] && find "$TMP" -depth -delete 2>/dev/null; }
trap cleanup EXIT
mkdir -p "$TMP/bin"

# Stub curl. Logs: $STUB_LOG/argv (one argument per line, calls separated by
# "--CALL--") and $STUB_LOG/config (what arrived on stdin).
#   STUB_HEALTH=root|v1|none  which health path answers (exit 22 otherwise)
#   STUB_ECHO_KEY=1           echo $STUB_KEY in the body and on stderr, to prove redaction
cat > "$TMP/bin/curl" <<'STUB'
#!/usr/bin/env bash
{ echo "--CALL--"; for a in "$@"; do printf '%s\n' "$a"; done; } >> "$STUB_LOG/argv"
url="${!#}"
for a in "$@"; do
    if [ "$a" = "-" ]; then cat >> "$STUB_LOG/config"; break; fi
done
case "$url" in
    */health)
        case "${STUB_HEALTH:-none}:$url" in
            root:*/api/v1/health) exit 22 ;;
            root:*) exit 0 ;;
            v1:*/api/v1/health) exit 0 ;;
            *) exit 22 ;;
        esac ;;
esac
if [ "${STUB_ECHO_KEY:-}" = "1" ]; then
    printf '{"success":false,"echo":"%s"}' "$STUB_KEY"
    printf 'curl: (22) server said %s\n' "$STUB_KEY" >&2
    exit 22
fi
printf '{"success":true,"data":{"id":"x"}}'
STUB
chmod +x "$TMP/bin/curl"

# The fake key: low entropy and obviously not a credential, with a quote and a
# backslash so the curl-config escaping is exercised.
FAKE_KEY='test-only-key-AAAA"BBBB\CCCC'

# run <log-dir> [VAR=value ...] -- <helper args...>; stdout -> $OUT, stderr -> $ERR, rc -> $RC
run() {
    local log="$1"; shift
    local envs=()
    while [ "$#" -gt 0 ] && [ "$1" != "--" ]; do envs+=("$1"); shift; done
    shift
    mkdir -p "$log"; : > "$log/argv"; : > "$log/config"
    env -u CODEHARDENER_URL -u CODEHARDENER_API_KEY -u CODEHARDENER_USER \
        PATH="$TMP/bin:$PATH" STUB_LOG="$log" STUB_KEY="$FAKE_KEY" ${envs[@]+"${envs[@]}"} \
        bash "$HELPER" "$@" > "$log/out" 2> "$log/err"
    RC=$?
    OUT="$(cat "$log/out")"; ERR="$(cat "$log/err")"
}
has() { grep -qF -- "$2" "$1"; }

# ------------------------------------------------------------ 1. key set
L="$TMP/keyset"
run "$L" "CODEHARDENER_API_KEY=$FAKE_KEY" -- GET /api/v1/projects
[ "$RC" -eq 0 ] && ok "key set: request succeeds" || bad "key set: rc=$RC err=$ERR"
has "$L/config" 'header = "Authorization: ApiKey test-only-key-AAAA\"BBBB\\CCCC"' \
    && ok "key set: Authorization: ApiKey header (escaped for the curl config)" \
    || bad "key set: no ApiKey header in curl config: $(cat "$L/config")"
if has "$L/config" "X-User-Id" || has "$L/argv" "X-User-Id"; then
    bad "key set: X-User-Id was also sent"
else
    ok "key set: no X-User-Id header"
fi
has "$L/argv" "test-only-key" && bad "key set: the key appears in curl's argv" \
    || ok "key set: the key is not on curl's command line"
[ -z "$ERR" ] && ok "key set: no warning" || bad "key set: unexpected stderr: $ERR"
has "$L/argv" "http://localhost:4000/api/v1/projects" \
    && ok "default URL is http://localhost:4000" || bad "default URL: $(cat "$L/argv")"

# ------------------------------------------------------------ 2. key never printed
L="$TMP/echo"
run "$L" "CODEHARDENER_API_KEY=$FAKE_KEY" STUB_ECHO_KEY=1 -- POST /api/v1/scans '{"projectId":"p"}'
[ "$RC" -ne 0 ] && ok "error answer: non-zero exit is passed through" || bad "error answer: rc=0"
case "$OUT$ERR" in
    *test-only-key*) bad "redaction: the key reached the helper's output" ;;
    *) ok "redaction: the key never appears in stdout or stderr" ;;
esac
case "$OUT" in *"[REDACTED]"*) ok "redaction: body shows [REDACTED]" ;; *) bad "redaction: body was '$OUT'" ;; esac
case "$ERR" in *"[REDACTED]"*) ok "redaction: curl's stderr shows [REDACTED]" ;; *) bad "redaction: stderr was '$ERR'" ;; esac
has "$L/argv" "Content-Type: application/json" && has "$L/argv" '{"projectId":"p"}' \
    && ok "POST: JSON body and Content-Type sent" || bad "POST: $(cat "$L/argv")"

# ------------------------------------------------------------ 3. key unset
L="$TMP/nokey"
run "$L" CODEHARDENER_URL=http://ch.example.com:4000/ -- GET /api/v1/projects
[ "$RC" -eq 0 ] && ok "no key: request succeeds" || bad "no key: rc=$RC"
has "$L/config" 'header = "X-User-Id: dev@codehardener.local"' \
    && ok "no key: falls back to X-User-Id (default user)" || bad "no key: config=$(cat "$L/config")"
has "$L/config" "Authorization" && bad "no key: an Authorization header was sent" \
    || ok "no key: no Authorization header"
[ "$(printf '%s\n' "$ERR" | grep -c .)" = "1" ] && printf '%s' "$ERR" | grep -q "WARNING: CODEHARDENER_API_KEY is not set" \
    && printf '%s' "$ERR" | grep -q "development-mode" \
    && ok "no key: exactly one warning line, naming development mode" || bad "no key: stderr was '$ERR'"
has "$L/argv" "http://ch.example.com:4000/api/v1/projects" \
    && ok "CODEHARDENER_URL is honoured (trailing slash dropped)" || bad "URL: $(cat "$L/argv")"
L="$TMP/user"
run "$L" CODEHARDENER_USER=alice@example.test -- GET /api/v1/projects
has "$L/config" 'header = "X-User-Id: alice@example.test"' \
    && ok "no key: CODEHARDENER_USER is the X-User-Id" || bad "user: $(cat "$L/config")"

# ------------------------------------------------------------ 4. health
L="$TMP/h-root"
run "$L" STUB_HEALTH=root -- health
[ "$RC" -eq 0 ] && [ "$OUT" = "/health" ] && ok "health: /health answers -> exit 0, prints /health" \
    || bad "health root: rc=$RC out=$OUT"
first="$(grep -m1 -E '^http' "$L/argv")"
[ "$first" = "http://localhost:4000/health" ] && ok "health: /health is probed first" || bad "health: first probe was $first"
grep -q "api/v1/health" "$L/argv" && bad "health: probed /api/v1/health although /health answered" \
    || ok "health: no fallback probe when /health answers"
L="$TMP/h-v1"
run "$L" STUB_HEALTH=v1 -- health
[ "$RC" -eq 0 ] && [ "$OUT" = "/api/v1/health" ] && ok "health: falls back to /api/v1/health" \
    || bad "health v1: rc=$RC out=$OUT"
L="$TMP/h-none"
run "$L" "CODEHARDENER_API_KEY=$FAKE_KEY" STUB_HEALTH=none -- health
[ "$RC" -eq 1 ] && ok "health: nothing answers -> exit 1" || bad "health none: rc=$RC"
[ -s "$L/config" ] && bad "health: a credential was sent to a health route" \
    || ok "health: no credential is sent to the health routes"

# ------------------------------------------------------------ 5. input checks
L="$TMP/badpath"
run "$L" -- GET /admin
[ "$RC" -eq 2 ] && ! [ -s "$L/argv" ] && ok "a path outside /api/v1/ is refused before curl runs" || bad "bad path: rc=$RC"
L="$TMP/badkey"
run "$L" "CODEHARDENER_API_KEY=$(printf 'a\nX-Evil: 1')" -- GET /api/v1/projects
[ "$RC" -eq 2 ] && ! [ -s "$L/argv" ] && ok "a key with a newline is refused (no header injection)" || bad "newline key: rc=$RC"
case "$ERR" in *X-Evil*) bad "newline key: the key text was echoed" ;; *) ok "newline key: the refusal does not echo the key" ;; esac

# ------------------------------------------------------------ 6. workflow prompt
if command -v node >/dev/null 2>&1 && command -v jq >/dev/null 2>&1; then
    jq -n '{ args: { projectName: "p", projectPath: "/host-code/repo", hostPath: "/srv/repo",
                     nonce: "0123456789abcdef0123456789abcdef", pluginRoot: "/opt/plugins/conductor-dev",
                     codehardenerUser: "dev" },
             scans: [] }' > "$TMP/wf.json"
    WOUT="$(node "$HARNESS" "$WORKFLOW" "$TMP/wf.json")"
    SCAN="$(printf '%s' "$WOUT" | jq -r '[.calls[] | select(.label == "scan:iter1") | .prompt][0] // ""')"
    case "$SCAN" in
        *"CODEHARDENER_USER='dev' bash '/opt/plugins/conductor-dev/scripts/codehardener-curl.sh' GET <path>"*)
            ok "workflow: the scan prompt sends every request through the helper" ;;
        *) bad "workflow: scan prompt does not use the helper: $SCAN" ;;
    esac
    case "$SCAN" in
        *'"X-User-Id:'*) bad "workflow: the scan prompt still hand-builds an X-User-Id header" ;;
        *) ok "workflow: the scan prompt builds no X-User-Id header itself" ;;
    esac
    jq -n '{ args: { projectName: "p", projectPath: "/host-code/repo", hostPath: "/srv/repo",
                     nonce: "0123456789abcdef0123456789abcdef" }, scans: [] }' > "$TMP/wf2.json"
    WOUT="$(node "$HARNESS" "$WORKFLOW" "$TMP/wf2.json")"
    SCAN="$(printf '%s' "$WOUT" | jq -r '[.calls[] | select(.label == "scan:iter1") | .prompt][0] // ""')"
    case "$SCAN" in
        *http://*) bad "workflow: a URL is in the scan prompt" ;;
        *'bash "$CLAUDE_PLUGIN_ROOT/scripts/codehardener-curl.sh"'*)
            ok "workflow: defaults to \$CLAUDE_PLUGIN_ROOT, and leaves the URL to the helper" ;;
        *) bad "workflow defaults: $SCAN" ;;
    esac
    jq -n '{ args: { projectName: "p", projectPath: "/host-code/repo", hostPath: "/srv/repo",
                     nonce: "0123456789abcdef0123456789abcdef", pluginRoot: "relative/path" }, scans: [] }' > "$TMP/wf3.json"
    node "$HARNESS" "$WORKFLOW" "$TMP/wf3.json" | jq -e '(.error | test("pluginRoot")) and (.calls | length == 0)' >/dev/null 2>&1 \
        && ok "workflow: a relative pluginRoot is refused" || bad "workflow: relative pluginRoot accepted"
else
    bad "node and jq are required for the workflow checks"
fi

# ---------------------------------------------------------------- the base URL is printed only when it cannot hold a secret
url() { env -u CODEHARDENER_URL ${1+"CODEHARDENER_URL=$1"} bash "$ROOT/scripts/codehardener-curl.sh" "${@:2}" 2>&1; }
[ "$(env -u CODEHARDENER_URL bash "$ROOT/scripts/codehardener-curl.sh" url)" = "http://localhost:4000" ] \
    && ok "url: the default" || bad "url: default"
for good in http://ch_1.example.com:4000 https://ch.example.com/base/path https://ch.example.com/team%20one/a+b 'http://[::1]:4000'; do
    [ "$(url "$good/" url)" = "$good" ] && ok "url: $good is printed" || bad "url: $good: $(url "$good/" url)"
done
for secret in 'http://u:EXAMPLE-changeme@h:4000' 'https://EXAMPLE-changeme@h' 'http://h/?access=EXAMPLE-changeme' 'http://h?EXAMPLE-changeme' \
              'http://h/#EXAMPLE-changeme' $'http://h\nEXAMPLE-changeme' 'EXAMPLE-changeme'; do
    for command in url health 'GET /api/v1/projects'; do
        # shellcheck disable=SC2086
        OUT="$(url "$secret" $command)"; RC=$?
        [ "$RC" = 2 ] && [ "${OUT#*changeme}" = "$OUT" ] && ok "url: refused by '$command', not printed" || bad "url: '$command' rc $RC: $OUT"
    done
done
OUT="$(CODEHARDENER_URL=http://h/EXAMPLE-changeme CODEHARDENER_API_KEY=EXAMPLE-changeme bash "$ROOT/scripts/codehardener-curl.sh" url 2>&1)"; RC=$?
[ "$RC" = 2 ] && [ "${OUT#*changeme}" = "$OUT" ] && ok "url: refused when it contains the API key" || bad "url: API key in it: rc $RC"
for form in 'EXAMPLE%2dchangeme' 'EXAMPLE%2Dchangeme' '%45XAMPLE-changeme' 'EXAMPLE%252Dchangeme' 'EXAMPLE%25252dchangeme'; do
    for command in url health 'GET /api/v1/projects'; do
        # shellcheck disable=SC2086
        OUT="$(CODEHARDENER_URL="http://127.0.0.1:9/$form" CODEHARDENER_API_KEY=EXAMPLE-changeme bash "$ROOT/scripts/codehardener-curl.sh" $command 2>&1)"; RC=$?
        [ "$RC" = 2 ] && [ "${OUT#*"$form"}" = "$OUT" ] && [ "${OUT#*contains the value}" != "$OUT" ] \
            && ok "url: the key as $form is refused by '$command', not printed" || bad "url: the key as $form, '$command': rc $RC: $OUT"
    done
done
# An invalid UTF-8 byte must not end the decoding, whatever the locale.
UTF8="$(locale -a | grep -iE '^(en_US|C)\.utf-?8$' | head -1)"
[ -n "$UTF8" ] && ok "url: a UTF-8 locale to test with: $UTF8" || bad "url: no UTF-8 locale on this machine"
for form in '%FF/EXAMPLE%252Dchangeme' 'EXAMPLE%252Dchangeme/%FF' '%C3/EXAMPLE%2dchangeme'; do
    OUT="$(LC_ALL="$UTF8" CODEHARDENER_URL="http://127.0.0.1:9/$form" CODEHARDENER_API_KEY=EXAMPLE-changeme bash "$ROOT/scripts/codehardener-curl.sh" url 2>&1)"; RC=$?
    [ "$RC" = 2 ] && [ "${OUT#*"$form"}" = "$OUT" ] && ok "url: the key as $form is refused in $UTF8" || bad "url: the key as $form in $UTF8: rc $RC: $OUT"
done
[ "$(url 'http://h/100%25/a%zz' url)" = 'http://h/100%25/a%zz' ] && ok "url: other encoded paths are accepted" || bad "url: an encoded path is refused"
! grep -n 'echo "\$CODEHARDENER_URL"' "$ROOT/commands/conduct.md" && grep -q 'codehardener-curl.sh" url`' "$ROOT/commands/conduct.md" \
    && ok "url: conduct.md reads the URL through the check" || bad "url: conduct.md prints CODEHARDENER_URL itself"

# ---------------------------------------------------------------- the project: name and repository have to agree
mkdir -p "$TMP/project"; cp "$ROOT/scripts/codehardener-project.sh" "$TMP/project/" 2>/dev/null
cat > "$TMP/project/codehardener-curl.sh" <<'STUB'
printf '%s\n' "$*" >> "$P_LOG"
if [ "$1" = GET ]; then cat "$P_LIST"; else echo "{\"data\":{\"id\":${P_NEW:-\"new\"}}}"; fi
exit "${P_RC:-0}"
STUB
export P_LIST="$TMP/project/list" P_LOG="$TMP/project/log"
project() {  # project <expected id or ""> <expected creates> <name> <path> <list> <what>
    printf '%s' "$5" > "$P_LIST"; : > "$P_LOG"
    OUT="$(bash "$TMP/project/codehardener-project.sh" "$3" "$4" 2>/dev/null)"; RC=$?
    [ "$OUT" = "$1" ] && { [ "$RC" = 0 ] || [ -z "$1" ]; } && { [ "$RC" != 0 ] || [ -n "$1" ]; } && [ "$(grep -c '^POST' "$P_LOG")" = "$2" ] \
        && ok "project: $6" || bad "project: $6: rc $RC, id '$OUT', $(grep '^POST' "$P_LOG")"
}
A='{"id":"a","name":"app","repositoryUrl":"file:///host-code/x/app"}'; B='{"id":"b","name":"app","repositoryUrl":"file:///host-code/y/app"}'
project a 0 app /host-code/x/app "{\"data\":[$B,$A],\"meta\":{\"total\":2}}" "the one with this repository, not the first with this name"
project a 0 app /host-code/x/app/ "{\"data\":[$A],\"meta\":{\"total\":1}}" "a slash at the end makes no difference"
project new 1 app /host-code/z/app "{\"data\":[$A,$B],\"meta\":{\"total\":2}}" "the same name for other repositories: a new one is created"
grep -qF '{"name":"app","repositoryUrl":"file:///host-code/z/app","consent":"denied"}' "$P_LOG" && ok "project: created with consent denied" || bad "project: created with $(cat "$P_LOG")"
project new 1 other /host-code/x/app "{\"data\":[$A],\"meta\":{\"total\":1}}" "the same repository under another name: a new one is created"
project "" 0 app /host-code/x/app "{\"data\":[$A,$A],\"meta\":{\"total\":2}}" "two that match: it stops"
project "" 0 app /host-code/z/app "{\"data\":[$A],\"meta\":{\"total\":101}}" "none in a list that is not complete: it stops"
project "" 0 app /host-code/x/app "{\"data\":[$A],\"meta\":{\"total\":101}}" "one match in a list that is not complete: it stops"
project "" 0 app /host-code/x/app "{\"data\":[$A],\"meta\":{\"total\":0}}" "a total below the number of projects: it stops"
project "" 0 app /host-code/x/app "{\"data\":{\"k\":$A},\"meta\":{\"total\":1}}" "projects that are no list: it stops"
project "" 0 app /host-code/x/app "{\"data\":[$A,7],\"meta\":{\"total\":2}}" "an entry that is no project: it stops"
for id in null '""' 7 '"x\"; $(id) '"'"';id"' '"a b"' '"a\n"' '"a/../b"'; do
    project "" 0 app /host-code/x/app "{\"data\":[{\"id\":$id,\"name\":\"app\",\"repositoryUrl\":\"/host-code/x/app\"}],\"meta\":{\"total\":1}}" "a match with the id $id: it stops"
done
project "" 0 app /host-code/x/app '{"error":"503"}' "an answer that is no list: it stops"
project "" 0 app /host-code/x/app '{"data":[]}' "a list without its total: it stops"
project "" 0 app host-code/x/app '{"data":[],"meta":{"total":0}}' "a relative path: it stops"
for root in / // ///; do project "" 0 app "$root" '{"data":[],"meta":{"total":0}}' "$root is no repository: it stops"; done
for id in '""' null 7 '"x'"'"';id"' '"a\n"' '"a/b"'; do P_NEW="$id" project "" 1 app /host-code/new '{"data":[],"meta":{"total":0}}' "a new project with the id $id: it stops"; done
P_RC=22 project "" 0 app /host-code/x/app '{"data":[],"meta":{"total":0}}' "a failed request: it stops"
project new 1 'a "b" $(touch PWNED)' '/host-code/my app' '{"data":[],"meta":{"total":0}}' "a name with quotes and a path with a space"
grep -qF '"repositoryUrl":"file:///host-code/my%20app"' "$P_LOG" && [ ! -e PWNED ] && ok "project: the path is encoded as a URL" || bad "project: $(cat "$P_LOG")"
project a 0 app '/host-code/my app' '{"data":[{"id":"a","name":"app","repositoryUrl":"file:///host-code/my%20app"}],"meta":{"total":1}}' "an encoded URL is recognised"
project a 0 app '/host-code/my app' '{"data":[{"id":"a","name":"app","repositoryUrl":"file:///host-code/my app"}],"meta":{"total":1}}' "a URL that is not encoded is recognised"
project a 0 app '/host-code/my%20app' '{"data":[{"id":"a","name":"app","repositoryUrl":"/host-code/my%20app"}],"meta":{"total":1}}' "a bare path is taken as it is"
project new 1 app '/host-code/my%20app' '{"data":[{"id":"a","name":"app","repositoryUrl":"file:///host-code/my%20app"}],"meta":{"total":1}}' "a folder named my%20app is not the folder 'my app'"
project new 1 app '/host-code/my app' '{"data":[{"id":"a","name":"app","repositoryUrl":"/host-code/my%20app"}],"meta":{"total":1}}' "the folder 'my app' is not a bare path my%20app"
project a 0 app "/host-code/caf$(printf '\303\251')(1)" '{"data":[{"id":"a","name":"app","repositoryUrl":"file:///host-code/caf%c3%a9%281%29"}],"meta":{"total":1}}' "small letters in the encoding, and characters that need none"
project a 0 app /host-code/x/app// "{\"data\":[$A],\"meta\":{\"total\":1}}" "several slashes at the end make no difference"
[ "$(url 'http://h/team:alpha' url)" = 'http://h/team:alpha' ] && ok "url: a colon in the path is accepted" || bad "url: a colon in the path is refused"

project 0b9d_-Z 0 app /host-code/x/app '{"data":[{"id":"0b9d_-Z","name":"app","repositoryUrl":"/host-code/x/app"}],"meta":{"total":1}}' "letters, digits, - and _ are an id"
# The interactive loop takes a scan id under the same rule.
SCAN_LINE="$(awk '/^SCAN_ID=/{f=1} f{print} f&&/\|\| exit 1$/{exit} /^```$/{f=0}' "$ROOT/commands/conduct.md")"
for id in '"s-1_A"|0' "\"x';id\"|1" '"a\n"|1' 'null|1' '""|1'; do
    printf 'echo %q\n' "{\"data\":{\"id\":${id%|*}}}" > "$TMP/scan-helper"
    OUT="$(CH="$TMP/scan-helper" PROJECT_ID=p COMMIT=c bash -c "$SCAN_LINE"'; printf %s "$SCAN_ID"' 2>/dev/null)"; RC=$?
    [ "$RC" = "${id#*|}" ] && { [ "$RC" != 0 ] || [ "$OUT" = s-1_A ]; } && ok "interactive loop: the scan id ${id%|*} gives exit $RC" || bad "interactive loop: the scan id ${id%|*}: rc $RC, '$OUT'"
done

echo "codehardener-client: $PASS passed, $FAIL failed"
[ "$FAIL" -eq 0 ]
