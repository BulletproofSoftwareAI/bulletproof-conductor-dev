#!/usr/bin/env bash
#
# verify-agent-tools.sh — least-privilege gate for agent tool declarations.
#
# Verifies that every agent markdown file under an agents directory declares a
# SEMANTICALLY VALID `tools:` grant in its YAML frontmatter, and that none
# carries `allowed-tools:` (which Claude Code does NOT read for agents).
#
# Traces to REQ-AIA-083-2 / -3 / -4 / -5.
# The `skills:` / `memory:` keys are rejected as well.
#
# Reference structure: conductor-kernel's scripts/verify-agent-tools.sh
#   — that script checks the WRONG key (`allowed-tools:`); this one checks
#   `tools:`, additionally rejects `allowed-tools:`, and validates the VALUE.
#
# ---------------------------------------------------------------------------
# WHY THIS PARSES YAML INSTEAD OF MATCHING STRINGS
# ---------------------------------------------------------------------------
# Earlier revisions decided emptiness by inspecting the raw text of the `tools:`
# line — first against a list of known-bad literals, then via a normalization
# pipeline. Both were string manipulation impersonating a YAML parser, and both
# were defeated. Adversarial review produced values that are syntactically
# present and semantically empty or wrong-typed, every one of which the string
# approach passed:
#
#     tools: everything     -> the string 'everything'  (a scalar, not a list)
#     tools: |              -> a block scalar resolving to ''
#     tools: >              -> a block scalar resolving to ''
#     tools: *empty         -> an alias to an earlier `&empty []`, resolving to []
#     tools: ["Read"]  +  a later duplicate `tools:`  -> None (last key wins)
#     tools: false          -> the boolean False
#     tools: [null]         -> a list whose only item is null
#     tools: [" "]     -> a list holding one non-breaking space
#
# The only property worth checking is the SEMANTIC one, and it can only be
# evaluated after the document is parsed:
#
#     `tools` resolves to a LIST of one or more items, each of which MATCHES
#     THE SHAPE OF A TOOL NAME.
#
# ---------------------------------------------------------------------------
# WHY THE ITEM CHECK ASSERTS A SHAPE INSTEAD OF DETECTING BLANKNESS
# ---------------------------------------------------------------------------
# A later revision still got the item-level check backwards: it asked whether an
# item was "blank", stripping a handful of named zero-width code points and
# treating whatever survived as a name. That is a denylist, and this denylist is
# not finite. U+200E (LRM), U+200F (RLM), U+FE0F (VS16), U+180E and a bare
# combining mark each passed while granting nothing; Unicode holds hundreds more
# format, control, combining and space characters, plus whole alphabets of
# homoglyphs. They cannot be enumerated.
#
# The ALLOWLIST is finite. Every tool name the harness recognizes is ASCII and
# takes one of exactly two shapes, so the check now states what a tool name IS
# and rejects, by default, anything that is not one. Anchoring to ASCII classes
# turns away LRM, RLM, VS16, U+180E, combining marks, homoglyphs and every other
# invisible in a single stroke, without naming any of them.
#
# So the per-file check is done by python3 + PyYAML. This shell file remains the
# entry point so the calling convention, the agents-dir argument, the
# AGENT_TOOLS_ALLOW_SKILLS_MEMORY switch and the 0/1/2 exit contract are
# unchanged, and another repository still reuses it unmodified.
#
# Reading the PARSED MAPPING also strengthens the banned-key checks for free: an
# `allowed-tools`, `skills` or `memory` key is caught however it is introduced —
# spaced before the colon, via an alias, or as a duplicate — because the check
# now inspects resolved keys rather than line prefixes.
#
# USAGE
#   verify-agent-tools.sh [AGENTS_DIR]
#
#   Agents directory resolution, highest precedence first:
#     1. positional argument $1, if present and non-empty
#     2. environment variable AGENTS_DIR, if set and non-empty
#     3. default: <script-dir>/../agents
#
#   Exactly one positional argument is accepted. Two or more is a usage error.
#
#   This script contains no repository-specific path or agent name:
#     /path/to/verify-agent-tools.sh /path/to/other-repo/agents
#     AGENTS_DIR=/path/to/other-repo/agents /path/to/verify-agent-tools.sh
#
# ENVIRONMENT
#   AGENTS_DIR
#       Agents directory, when no positional argument is given.
#
#   AGENT_TOOLS_ALLOW_SKILLS_MEMORY
#       Switch for the `skills:` / `memory:` check. DEFAULT: OFF, i.e. the check
#       is ENABLED and a file carrying either key FAILS. Set to 1 or true to
#       skip it (a notice is printed, so a passing run can never be mistaken for
#       a run that did not check).
#
#       WHY IT EXISTS (A-SYNTAX-1): agent files carrying `skills:` or `memory:`
#       were MEASURED to have their declared `tools:` silently WIDENED by the
#       harness, while files carrying neither were honored exactly. The mechanism
#       is unconfirmed, so a declared restriction on such a file cannot be relied
#       upon without re-measuring it against the live agent listing.
#
# REQUIREMENTS
#   python3 with PyYAML. Both are already used by the repo's CI. If either is
#   unavailable the script exits 2 (structural) and NEVER 0 — "cannot verify" is
#   not "passes".
#
# EXIT CODES
#   0  every *.md declares a semantically valid tools: list, and none carries
#      allowed-tools: (nor, unless switched off, skills: / memory:)
#   1  content failure: at least one agent file fails a check
#   2  structural error: the check could not be performed (agents dir missing or
#      not a directory, zero *.md files, an unreadable file, python3 or PyYAML
#      missing, or the wrong number of arguments)
#
#   Exit 1 and exit 2 are never conflated. A missing directory is not reported as
#   a passing repository, and is not reported as a failing agent either.
#
# NOTES
#   - Frontmatter-scoped: only the leading `---` block is parsed, so a `tools:`
#     in body prose (including inside a fenced YAML example) neither satisfies
#     nor trips any check.
#   - CRLF-tolerant: line endings are normalized before parsing, so a
#     CRLF-terminated agent file is treated identically to an LF one. This
#     matters for reuse against a foreign repository.
#   - Symlinks ARE scanned. A dangling symlink or symlink loop is a STRUCTURAL
#     error (exit 2), never a pass: a file that is present but could not be
#     inspected has not passed.
#   - Duplicate frontmatter keys are rejected outright. YAML resolves them
#     last-wins, which is a silent way to make an earlier honest declaration
#     inert.
#   - Read-only: no network, no writes, no file creation.
#   - Portable to bash 3.2 (macOS system bash) as well as bash 5.

set -euo pipefail

usage() {
  echo "usage: $(basename "$0") [AGENTS_DIR]"
  echo "       AGENTS_DIR env var and <script-dir>/../agents are the fallbacks, in that order."
}

# ---------------------------------------------------------------- arguments --

if [ "$#" -gt 1 ]; then
  echo "FAIL: expected at most one argument, got $#"
  usage
  exit 2
fi

agents_dir=""
if [ "$#" -eq 1 ] && [ -n "$1" ]; then
  agents_dir="$1"
elif [ -n "${AGENTS_DIR:-}" ]; then
  agents_dir="$AGENTS_DIR"
else
  script_dir=""
  if ! script_dir="$(cd "$(dirname "$0")/.." && pwd)"; then
    echo "FAIL: could not resolve the script's own directory"
    exit 2
  fi
  agents_dir="$script_dir/agents"
fi

if [ ! -d "$agents_dir" ]; then
  echo "FAIL: agents directory not found at $agents_dir"
  exit 2
fi

if ! command -v python3 >/dev/null 2>&1; then
  echo "FAIL: python3 not found; cannot verify agent tool declarations"
  echo "      (a check that cannot run has NOT passed)"
  exit 2
fi

# The skills:/memory: check is ON unless explicitly switched off.
allow_skills_memory=0
case "${AGENT_TOOLS_ALLOW_SKILLS_MEMORY:-}" in
  1 | true | TRUE | True | yes | YES)
    allow_skills_memory=1
    echo "NOTE: skills:/memory: check DISABLED via AGENT_TOOLS_ALLOW_SKILLS_MEMORY"
    ;;
  *) ;;
esac

# ------------------------------------------------------------------ checker --
#
# Held in a QUOTED heredoc so the shell expands nothing inside it. Fed to
# python3 on stdin; the agents dir and the switch arrive as argv.

PY_CHECK="$(cat <<'PYEOF'
import os, sys; sys.path[:] = [p for p in sys.path if p and os.path.realpath(p) != os.getcwd()]
import os
import re
import sys

try:
    import yaml
except ImportError:
    sys.stdout.write(
        "FAIL: PyYAML not available; cannot verify agent tool declarations\n"
        "      (a check that cannot run has NOT passed -- pip install pyyaml)\n"
    )
    raise SystemExit(2)

AGENTS_DIR = sys.argv[1]
ALLOW_SKILLS_MEMORY = sys.argv[2] == "1"

BANNED_KEYS = ("allowed-tools", "skills", "memory")

# The two shapes a tool name can take. Stated positively and anchored to ASCII
# character classes, so anything else -- invisible, combining, format, homoglyph
# or merely malformed -- is rejected by default rather than needing to have been
# anticipated. The hyphen in the MCP pattern is required by the live grants
# (mcp__claude-memory__memory_recall, mcp__bulletproof-memory__memory_recall,
# mcp__n8n-mcp__search_nodes): the server
# segment of a real MCP tool name may contain one.
#
# THE ANCHORS ARE \A AND \Z, NOT ^ AND $, AND THAT IS LOAD-BEARING.
# In Python, without re.MULTILINE, `$` does NOT mean end-of-string: it matches
# at the end of the string OR just before a single trailing newline. A YAML
# block-literal scalar with default clip chomping appends exactly one newline --
#
#     tools:
#       - |
#         Bash
#
# parses to 'Bash\n', which is five characters and is not the tool name 'Bash'.
# A `$`-anchored pattern matched it and the agent passed while granting nothing.
# The minimal pair is the whole lesson: 'Bash ' (trailing space) was correctly
# rejected and 'Bash\n' (trailing newline) was accepted, differing only in which
# whitespace character trailed. `\Z` means end-of-string with no exception, and
# `\A` is used for symmetry so neither anchor depends on a regex-dialect detail
# or on nobody ever adding re.MULTILINE here.
TOOL_NAME_RE = re.compile(r"\A[A-Za-z][A-Za-z0-9_]*\Z")
MCP_TOOL_NAME_RE = re.compile(r"\Amcp__[A-Za-z0-9_-]+\Z")

TOOL_NAME_SHAPES = "[A-Za-z][A-Za-z0-9_]* or mcp__[A-Za-z0-9_-]+"


def is_tool_name(text):
    """True when `text` has the shape of a tool name the harness can honor."""
    return bool(TOOL_NAME_RE.match(text) or MCP_TOOL_NAME_RE.match(text))


class DuplicateKeyError(Exception):
    pass


class StrictLoader(yaml.SafeLoader):
    """SafeLoader that refuses duplicate mapping keys.

    PyYAML resolves duplicates last-wins and says nothing. That is a silent way
    to make an earlier, honest `tools:` declaration inert, so it is rejected
    rather than resolved.
    """


def _no_duplicates(loader, node, deep=False):
    mapping = {}
    for key_node, value_node in node.value:
        key = loader.construct_object(key_node, deep=deep)
        if key in mapping:
            raise DuplicateKeyError(str(key))
        mapping[key] = loader.construct_object(value_node, deep=deep)
    return mapping


StrictLoader.add_constructor(
    yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, _no_duplicates
)


def split_frontmatter(text):
    """Return the frontmatter block, or None when there is no valid one.

    Only the leading block counts, so body prose can never satisfy a check.
    """
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    lines = text.split("\n")
    if not lines or lines[0].strip() != "---":
        return None
    for i in range(1, len(lines)):
        if lines[i].strip() == "---":
            return "\n".join(lines[1:i])
    return None


def check_tools(value):
    """Reasons why `value` is not a valid tool grant. Empty list == valid.

    THE CONTRACT: a list of one or more strings, each MATCHING THE SHAPE OF A
    TOOL NAME. A scalar is a failure regardless of its content -- `tools:
    everything` grants nothing. An item that is not shaped like a tool name is a
    failure regardless of how it fails, which is why the shape is asserted
    rather than a set of bad characters enumerated.
    """
    if isinstance(value, bool) or not isinstance(value, list):
        shown = repr(value)
        if len(shown) > 60:
            shown = shown[:57] + "..."
        return [
            "tools: must be a list of tool names, got %s (%s)"
            % (type(value).__name__, shown)
        ]
    if len(value) == 0:
        return ["tools: is an empty list -- no tool is granted"]
    reasons = []
    for index, item in enumerate(value):
        if isinstance(item, bool) or not isinstance(item, str):
            reasons.append(
                "tools: item %d is not a string (got %s)"
                % (index, type(item).__name__)
            )
        elif not is_tool_name(item):
            shown = repr(item)
            if len(shown) > 60:
                shown = shown[:57] + "..."
            reasons.append(
                "tools: item %d is not a tool name (%s) -- expected %s"
                % (index, shown, TOOL_NAME_SHAPES)
            )
    return reasons


def check_file(path):
    """Reasons this file fails. Raises OSError if it cannot be read."""
    with open(path, "r", encoding="utf-8", errors="replace") as handle:
        text = handle.read()

    block = split_frontmatter(text)
    if block is None:
        return ["no YAML frontmatter"]

    try:
        # yaml.load with an explicit SafeLoader SUBCLASS is exactly as safe as
        # yaml.safe_load: StrictLoader inherits SafeLoader's constructor set, so
        # no !!python/object tag can construct an arbitrary type. safe_load()
        # itself cannot be used here only because it hardcodes SafeLoader and
        # gives no way to install the duplicate-key check.
        meta = yaml.load(block, Loader=StrictLoader)
    except DuplicateKeyError as exc:
        return [
            "duplicate key %r in frontmatter -- YAML resolves duplicates "
            "last-wins, silently voiding the earlier declaration" % (str(exc),)
        ]
    except yaml.YAMLError as exc:
        return ["frontmatter is not valid YAML (%s)" % type(exc).__name__]

    if meta is None:
        return ["frontmatter is empty"]
    if not isinstance(meta, dict):
        return ["frontmatter is not a YAML mapping (got %s)" % type(meta).__name__]

    reasons = []
    for key in BANNED_KEYS:
        if key not in meta:
            continue
        if key == "allowed-tools":
            reasons.append(
                "carries allowed-tools: (not honored by the harness; use tools:)"
            )
        elif not ALLOW_SKILLS_MEMORY:
            reasons.append(
                "carries %s: -- the declared tool grant may be silently widened "
                "by the harness (A-SYNTAX-1); re-measure the declared set against "
                "the live agent listing before accepting this file" % key
            )

    if "tools" not in meta:
        reasons.append("missing tools: in frontmatter")
    else:
        reasons.extend(check_tools(meta["tools"]))
    return reasons


def main():
    try:
        entries = sorted(
            name for name in os.listdir(AGENTS_DIR) if name.endswith(".md")
        )
    except OSError as exc:
        sys.stdout.write(
            "FAIL: cannot list %s (%s)\n" % (AGENTS_DIR, type(exc).__name__)
        )
        return 2

    paths = []
    for name in entries:
        full = os.path.join(AGENTS_DIR, name)
        # islink() is checked first so a symlink is considered even when its
        # target is missing; isfile() follows the link.
        if os.path.isfile(full) or os.path.islink(full):
            paths.append((name, full))

    if not paths:
        sys.stdout.write("FAIL: no agent files found under %s\n" % AGENTS_DIR)
        return 2

    total = 0
    failed_names = []
    for name, full in paths:
        total += 1
        agent = name[:-3]
        try:
            reasons = check_file(full)
        except OSError as exc:
            # A dangling symlink, a symlink loop, or a permissions problem. The
            # file is present but could not be inspected, which is structural:
            # it must never be reported as a pass.
            sys.stdout.write(
                "FAIL: unreadable file %s (%s -- dangling symlink, symlink loop, "
                "or permissions)\n" % (full, type(exc).__name__)
            )
            return 2
        if reasons:
            failed_names.append(agent)
            for reason in reasons:
                sys.stdout.write("FAIL: %s — %s\n" % (agent, reason))

    if not failed_names:
        sys.stdout.write(
            "PASS: all %d agents under %s declare a tools: list whose every "
            "item is shaped like a tool name, and none carries "
            "allowed-tools:\n" % (total, AGENTS_DIR)
        )
        return 0

    sys.stdout.write("-" * 40 + "\n")
    sys.stdout.write(
        "Summary: %d/%d agents passed; %d failed.\n"
        % (total - len(failed_names), total, len(failed_names))
    )
    sys.stdout.write("Failed: %s\n" % " ".join(failed_names))
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
PYEOF
)"

exit_code=0
printf '%s' "$PY_CHECK" | python3 - "$agents_dir" "$allow_skills_memory" || exit_code=$?

exit "$exit_code"
