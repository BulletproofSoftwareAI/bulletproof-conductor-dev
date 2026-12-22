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
        PATH="$TMP/bin:$PATH" STUB_LOG="$log" STUB_KEY="$FAKE_KEY" "${envs[@]}" \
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
                     codehardenerUrl: "http://ch.example.com:4000" },
             scans: [] }' > "$TMP/wf.json"
    WOUT="$(node "$HARNESS" "$WORKFLOW" "$TMP/wf.json")"
    SCAN="$(printf '%s' "$WOUT" | jq -r '[.calls[] | select(.label == "scan:iter1") | .prompt][0] // ""')"
    case "$SCAN" in
        *"CODEHARDENER_URL='http://ch.example.com:4000' bash '/opt/plugins/conductor-dev/scripts/codehardener-curl.sh' GET <path>"*)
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
        *"Code Hardener API at http://localhost:4000."*'bash "$CLAUDE_PLUGIN_ROOT/scripts/codehardener-curl.sh"'*)
            ok "workflow: defaults to http://localhost:4000 and \$CLAUDE_PLUGIN_ROOT" ;;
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
! grep -n 'echo "\$CODEHARDENER_URL"' "$ROOT/commands/conduct.md" && grep -q 'codehardener-curl.sh" url`' "$ROOT/commands/conduct.md" \
    && ok "url: conduct.md reads the URL through the check" || bad "url: conduct.md prints CODEHARDENER_URL itself"

echo "codehardener-client: $PASS passed, $FAIL failed"
[ "$FAIL" -eq 0 ]
