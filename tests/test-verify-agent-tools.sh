#!/usr/bin/env bash
#
# test-verify-agent-tools.sh — executed negative- and positive-path proof for
# scripts/verify-agent-tools.sh (REQ-AIA-083-5).
#
# A code read is NOT acceptance. Every case below runs the real script and
# asserts its real exit code. Run from anywhere:
#
#   bash tests/test-verify-agent-tools.sh
#
# Exit 0 = every case behaved as specified. Exit 1 = at least one case did not.

set -uo pipefail

REPO_ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$REPO_ROOT" || exit 2

SCRIPT="scripts/verify-agent-tools.sh"
FIX="tests/fixtures/agent-tools"

pass_count=0
fail_count=0

# assert_exit <label> <expected-exit> <command...>
assert_exit() {
  label="$1"; expected="$2"; shift 2
  out="$("$@" 2>&1)"
  actual=$?
  echo "--- ${label}"
  echo "\$ $*"
  echo "$out"
  echo "exit=${actual}  (expected ${expected})"
  if [ "$actual" -eq "$expected" ]; then
    echo "OK"
    pass_count=$((pass_count + 1))
  else
    echo "MISMATCH"
    fail_count=$((fail_count + 1))
  fi
  echo
}

echo "======================================================================"
echo "verify-agent-tools.sh — executed acceptance transcript"
echo "repo: $REPO_ROOT"
echo "date: $(date -u +%Y-%m-%dT%H:%M:%SZ)"
echo "======================================================================"
echo

# --- positive path (spec 4.2) ------------------------------------------------
assert_exit "P1 — the live agents dir passes" 0 \
  bash "$SCRIPT" agents

# --- negative path (spec 4.3, N1-N9) -----------------------------------------
assert_exit "N1 — agent with no tools:" 1 \
  bash "$SCRIPT" "$FIX/bad-missing-tools"

assert_exit "N2 — agent carrying allowed-tools:" 1 \
  bash "$SCRIPT" "$FIX/bad-allowed-tools"

assert_exit "N3 — tools: [] and bare tools: (genuine non-empty check)" 1 \
  bash "$SCRIPT" "$FIX/bad-empty-tools"

assert_exit "N4 — tools: only in body prose (frontmatter scoping)" 1 \
  bash "$SCRIPT" "$FIX/bad-body-only"

assert_exit "N5 — good fixtures (flow seq + block list + CRLF)" 0 \
  bash "$SCRIPT" "$FIX/good"

assert_exit "N6 — structural: nonexistent dir" 2 \
  bash "$SCRIPT" "/tmp/definitely-not-an-agents-dir-$$"

EMPTYDIR="/tmp/empty-agents-$$"
mkdir -p "$EMPTYDIR"
assert_exit "N7 — structural: existing dir with no .md files" 2 \
  bash "$SCRIPT" "$EMPTYDIR"
rmdir "$EMPTYDIR"

assert_exit "N8a — reusability: AGENTS_DIR env form" 0 \
  env AGENTS_DIR=agents bash "$SCRIPT"

assert_exit "N8b — reusability: default <script-dir>/../agents form" 0 \
  bash "$SCRIPT"

assert_exit "N9 — shellcheck -x is clean" 0 \
  shellcheck -x "$SCRIPT"

# --- structural: too many arguments (spec 2.1) -------------------------------
assert_exit "N10 — usage error: two positional arguments" 2 \
  bash "$SCRIPT" agents agents

# --- CISO condition 4: skills:/memory: durable check -------------------------
assert_exit "C4a — agent carrying skills:" 1 \
  bash "$SCRIPT" "$FIX/bad-skills-key"

assert_exit "C4b — agent carrying memory:" 1 \
  bash "$SCRIPT" "$FIX/bad-memory-key"

assert_exit "C4c — switch off: AGENT_TOOLS_ALLOW_SKILLS_MEMORY=1 lets skills: pass" 0 \
  env AGENT_TOOLS_ALLOW_SKILLS_MEMORY=1 bash "$SCRIPT" "$FIX/bad-skills-key"

assert_exit "C4d — switch off does NOT weaken the allowed-tools: check" 1 \
  env AGENT_TOOLS_ALLOW_SKILLS_MEMORY=1 bash "$SCRIPT" "$FIX/bad-allowed-tools"

# --- FALSE-PASS REGRESSION SUITE ---------------------------------------------
#
# Every case below was an input that a previous revision of the gate reported as
# PASS while it was non-compliant. A CI gate that can be walked past is a control
# that reads as enforcement and is a no-op at runtime — the same defect class as
# the `allowed-tools:` key this phase exists to remove. Four were found by
# independent Gemini validation; the fifth (a space before the colon in
# `allowed-tools :`) was found by this builder while probing for more.
#
# The fix was structural, not a longer list of bad literals: the value now has
# its inline comment stripped, is trimmed, has internal whitespace collapsed, and
# is then tested by SHAPE. Enumerating literals is what let three of the four in.

assert_exit "FP1 — symlinked non-compliant agent is scanned, not skipped" 1 \
  bash "$SCRIPT" "$FIX/bad-symlink"

assert_exit "FP2 — empty-value shapes: [  ] {   } null NULL ~ \"   \" tab" 1 \
  bash "$SCRIPT" "$FIX/bad-empty-forms"

assert_exit "FP3/4 — inline-comment forms: 'tools: #c' and 'tools: [] #c'" 1 \
  bash "$SCRIPT" "$FIX/bad-comment-forms"

assert_exit "FP5 — 'allowed-tools :' with a space before the colon" 1 \
  bash "$SCRIPT" "$FIX/bad-spaced-allowed-tools"

# --- structural: a present-but-uninspectable agent is never a pass ------------
assert_exit "S1 — dangling symlink is structural, not a pass" 2 \
  bash "$SCRIPT" "$FIX/bad-dangling-symlink"

assert_exit "S2 — symlink loop is structural, not a pass or a hang" 2 \
  bash "$SCRIPT" "$FIX/bad-symlink-loop"

# --- further break attempts --------------------------------------------------
assert_exit "B1 — frontmatter not at line 1" 1 \
  bash "$SCRIPT" "$FIX/bad-not-top"

assert_exit "B2 — tools: nested under another key is not a declaration" 1 \
  bash "$SCRIPT" "$FIX/bad-indented-tools"

# --- legitimate inputs the hardening must NOT break --------------------------
assert_exit "L1 — quoted '#' is value, unquoted '#' is a comment (both, one parse)" 0 \
  bash "$SCRIPT" "$FIX/good-hash-in-value"

assert_exit "L2 — 'tools :' with a space before the colon is valid YAML" 0 \
  bash "$SCRIPT" "$FIX/good-spaced-colon"

assert_exit "L3 — inline comment on the key line above a block list" 0 \
  bash "$SCRIPT" "$FIX/good-comment-block-list"

assert_exit "L4 — a later '---' and key-shaped body prose are ignored" 0 \
  bash "$SCRIPT" "$FIX/good-stray-delimiter"

# --- SEMANTIC-CONTRACT SUITE -------------------------------------------------
#
# Adversarial dual-AI review defeated an earlier string-normalization gate with
# seven YAML forms that are syntactically present and semantically empty or
# wrong-typed. The gate now parses the frontmatter with a real YAML parser and
# asserts the only property that matters:
#
#     `tools` resolves to a LIST of one or more NON-EMPTY tool-name STRINGS.
#
# A bare scalar is a failure regardless of its content: `tools: everything`
# grants nothing at all.

assert_exit "Y1 — bare scalars, block scalars, aliases-to-empty, bool, null and invisible items" 1 \
  bash "$SCRIPT" "$FIX/bad-yaml-semantics"

assert_exit "Y2 — duplicate tools: key (YAML resolves last-wins, voiding the first)" 1 \
  bash "$SCRIPT" "$FIX/bad-duplicate-key"

assert_exit "Y3 — an alias resolving to a REAL list is still valid (no over-rejection)" 0 \
  bash "$SCRIPT" "$FIX/good-alias-valid"

# --- TOOL-NAME SHAPE SUITE ---------------------------------------------------
#
# The semantic gate above still decided item validity by asking whether the
# item was "blank", stripping five named zero-width code points. Pre-release
# review defeated that with five characters it did not name, each granting
# nothing. Enumerating invisibles is not a finite task; enumerating tool-name
# shapes is. The gate now asserts:
#
#     every item MATCHES  ^[A-Za-z][A-Za-z0-9_]*$  or  ^mcp__[A-Za-z0-9_-]+$
#
# and rejects everything else BY DEFAULT rather than by anticipation. Each
# character below gets its OWN fixture directory and its OWN assertion, so one
# case failing can never be masked by another case in the same run.

assert_exit "U1 — U+200E LEFT-TO-RIGHT MARK is not a tool name" 1 \
  bash "$SCRIPT" "$FIX/bad-shape-lrm"

assert_exit "U2 — U+200F RIGHT-TO-LEFT MARK is not a tool name" 1 \
  bash "$SCRIPT" "$FIX/bad-shape-rlm"

assert_exit "U3 — U+FE0F VARIATION SELECTOR-16 is not a tool name" 1 \
  bash "$SCRIPT" "$FIX/bad-shape-vs16"

assert_exit "U4 — U+180E MONGOLIAN VOWEL SEPARATOR is not a tool name" 1 \
  bash "$SCRIPT" "$FIX/bad-shape-mvs"

assert_exit "U5 — U+0300 COMBINING GRAVE ACCENT is not a tool name" 1 \
  bash "$SCRIPT" "$FIX/bad-shape-combining"

assert_exit "U6 — Cyrillic homoglyph inside an ASCII-looking name" 1 \
  bash "$SCRIPT" "$FIX/bad-shape-homoglyph"

assert_exit "U7 — fullwidth forms are confusable, not ASCII" 1 \
  bash "$SCRIPT" "$FIX/bad-shape-fullwidth"

assert_exit "U8 — U+200B hidden BETWEEN two otherwise-valid names" 1 \
  bash "$SCRIPT" "$FIX/bad-shape-zwsp-inside"

assert_exit "U9 — a trailing ASCII space: a padded name is not the name" 1 \
  bash "$SCRIPT" "$FIX/bad-shape-trailing-space"

assert_exit "U10 — U+00AD SOFT HYPHEN is not a tool name" 1 \
  bash "$SCRIPT" "$FIX/bad-shape-soft-hyphen"

assert_exit "U11 — real mcp__ names (hyphenated server segment) still pass" 0 \
  bash "$SCRIPT" "$FIX/good-mcp-names"

assert_exit "U12 — a quoted '#' survives parsing and is STILL not a tool name" 1 \
  bash "$SCRIPT" "$FIX/bad-shape-hash-item"

# --- REGEX-ANCHOR SUITE ------------------------------------------------------
#
# The tool-name allowlist above was the right direction and had the wrong
# anchor. In Python, WITHOUT re.MULTILINE, `$` does not mean end-of-string -- it
# matches at the end OR just before a single trailing newline. A YAML block
# scalar with default clip chomping appends exactly one newline, so `- |` over
# `Bash` yields 'Bash\n', which a `$`-anchored pattern accepted as the tool name
# `Bash`. Fixed by anchoring with \A and \Z, which have no such exception.
#
# The minimal pair is the point, and it is why these are separate assertions
# rather than one "does it reject junk?" case: A1 and A5 differ by exactly one
# whitespace character, and before the fix only one of the two was rejected.
# A broad negative test would have passed either way.

assert_exit "A1 — trailing SPACE is rejected (was already correct)" 1 \
  bash "$SCRIPT" "$FIX/bad-shape-trailing-space"

assert_exit "A2 — trailing TAB is rejected" 1 \
  bash "$SCRIPT" "$FIX/bad-shape-tab"

assert_exit "A3 — LEADING space is rejected" 1 \
  bash "$SCRIPT" "$FIX/bad-shape-leading-space"

assert_exit "A4 — TWO trailing newlines (rejected even by \$, which allows one)" 1 \
  bash "$SCRIPT" "$FIX/bad-shape-double-newline"

assert_exit "A5 — ONE trailing newline: the minimal pair against A1" 1 \
  bash "$SCRIPT" "$FIX/bad-shape-newline-escape"

assert_exit "A6 — YAML block literal '- |' clips to 'Bash\\n', not 'Bash'" 1 \
  bash "$SCRIPT" "$FIX/bad-shape-block-literal-newline"

assert_exit "A7 — folded scalar '- >' clips identically" 1 \
  bash "$SCRIPT" "$FIX/bad-shape-folded-newline"

assert_exit "A8 — the MCP pattern shared the defect and is fixed too" 1 \
  bash "$SCRIPT" "$FIX/bad-shape-mcp-newline"

assert_exit "A9 — plain and quoted scalars are unaffected by the tighter anchors" 0 \
  bash "$SCRIPT" "$FIX/good-plain-scalar"

# --- CRLF isolated (critic finding #1) ---------------------------------------
CRLFDIR="/tmp/crlf-agents-$$"
mkdir -p "$CRLFDIR"
cp "$FIX/good/agent-crlf.md" "$CRLFDIR/"
assert_exit "CRLF — a CRLF-only agents dir passes (no false FAIL)" 0 \
  bash "$SCRIPT" "$CRLFDIR"
rm -f "$CRLFDIR/agent-crlf.md"
rmdir "$CRLFDIR"

# --- the CI gate must be shown to actually fail (spec 4.3) -------------------
echo "======================================================================"
echo "CI-gate proof: plant a bad fixture in agents/, run the exact CI command,"
echo "then remove it and prove the repo was left clean."
echo "======================================================================"
echo
cp "$FIX/bad-missing-tools/agent-no-tools.md" agents/zz-fixture-tmp.md
assert_exit "CI1 — planted bad fixture makes the CI command fail" 1 \
  bash "$SCRIPT" agents
rm -f agents/zz-fixture-tmp.md
assert_exit "CI2 — fixture removed; repo restored to passing" 0 \
  bash "$SCRIPT" agents

# --- PRD acceptance greps (spec 4.2) -----------------------------------------
#
# The PRD acceptance is that these commands RETURN EMPTY, and emptiness is what
# is asserted here. The exit code of `grep -L` is deliberately NOT asserted: it
# is not portable across grep implementations (BSD grep and ugrep disagree on
# whether "no file listed" is 0 or 1), whereas an empty file list means the same
# thing everywhere.
assert_empty() {
  label="$1"; shift
  out="$("$@" 2>&1)"
  echo "--- ${label}"
  echo "\$ $*"
  if [ -z "$out" ]; then
    echo "(empty)"
    echo "OK"
    pass_count=$((pass_count + 1))
  else
    echo "$out"
    echo "MISMATCH — expected an empty file list"
    fail_count=$((fail_count + 1))
  fi
  echo
}

echo "--- PRD acceptance greps (assert: empty output)"
echo
# The *.md glob is expanded by the inner `sh -c`, exactly as the PRD's own
# acceptance command does.
assert_empty "AC-1 — no agent lacks tools:" \
  sh -c "grep -L '^tools:' agents/*.md"
assert_empty "AC-2 — no agent carries allowed-tools:" \
  sh -c "grep -l '^allowed-tools:' agents/*.md"

echo "======================================================================"
echo "RESULT: ${pass_count} passed, ${fail_count} failed."
echo "======================================================================"
[ "$fail_count" -eq 0 ] || exit 1
exit 0
