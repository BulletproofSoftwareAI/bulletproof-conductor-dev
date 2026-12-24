# Agent Tool Declarations

Reference for REQ-AIA-083 (PRD-AIA-0001 v0.5.1 §3.7 WS-8). Covers what changed, why, the resulting
19-agent tool matrix, the rule for adding a new agent, how to run the gate, and its known limitation.

## Why `tools:` and not `allowed-tools:`

Claude Code restricts a subagent's tool access via exactly one YAML frontmatter key: `tools:`. Before
this change, all 18 `agents/*.md` files in this plugin declared no `tools:` key at all and therefore ran
with the harness default of every tool available. One file, `conductor-api-docs.md`, additionally carried
`allowed-tools: Bash(find:*)` — but the harness does not read `allowed-tools:` for agent frontmatter. That
declaration enforced nothing: the agent's actual runtime grant was still "all tools," identical to every
other agent in the directory. PRD §2.1.7 names this as a live privilege-escalation path — a restricted
parent can dispatch a child that runs unrestricted.

`allowed-tools:` is not a syntax variant or a deprecated alias of `tools:`. It is a decorative key with no
runtime effect on an agent file. Any conductor-dev agent that carries it and not `tools:` is reporting a
grant it is not actually enforcing.

## The 19-agent tool matrix

Every agent below now declares an explicit `tools:` list, derived from that agent's own body prose (what
it actually instructs the agent to do), not granted by analogy to a sibling agent. This table is the
current, as-shipped state, verified directly against the frontmatter in `agents/*.md`.

| Agent file | `tools:` | Count |
|---|---|---|
| `conductor-agent-gateway.md` | Read, Write, Edit, Glob, Bash | 5 |
| `conductor-api-design.md` | Read, Write, Edit, Bash | 4 |
| `conductor-api-docs.md` | Read, Write, Edit, Bash | 4 |
| `conductor-architect.md` | Read, Write, Edit, Grep, Glob | 5 |
| `conductor-builder.md` | Read, Write, Edit, Grep, Glob, Bash, AskUserQuestion | 7 |
| `conductor-code-reviewer.md` | Read, Write, Edit, Grep, Glob, Bash, Skill | 7 |
| `conductor-database.md` | Read, Write, Edit, Bash, `mcp__claude-memory__memory_recall`, `mcp__bulletproof-memory__memory_recall` | 6 |
| `conductor-devops.md` | Read, Write, Edit, Bash, `mcp__claude-memory__memory_recall`, `mcp__bulletproof-memory__memory_recall` | 6 |
| `conductor-diff-reviewer.md` | Read, Grep, Glob | 3 |
| `conductor-doc-gen.md` | Read, Write, Edit, Grep, Glob, Bash | 6 |
| `conductor-frontend-designer.md` | Read, Write, Edit, Skill | 4 |
| `conductor-n8n.md` | Read, Write, Skill, `mcp__n8n-mcp__search_nodes`, `mcp__n8n-mcp__get_node`, `mcp__n8n-mcp__search_templates`, `mcp__n8n-mcp__validate_workflow`, `mcp__n8n-mcp__n8n_validate_workflow`, `mcp__n8n-mcp__n8n_autofix_workflow` | 9 |
| `conductor-observability.md` | Read, Write, Edit, Bash, `mcp__claude-memory__memory_recall`, `mcp__bulletproof-memory__memory_recall` | 6 |
| `conductor-performance.md` | Read, Write, Edit, Bash | 4 |
| `conductor-project-setup.md` | Read, Write, Edit, Bash, AskUserQuestion | 5 |
| `conductor-qa-review.md` | Read, Write, Edit, Bash, Skill | 5 |
| `conductor-qa.md` | Read, Write, Edit, Grep, Glob, Bash | 6 |
| `conductor-refactor.md` | Read, Write, Edit, Bash | 4 |
| `conductor.md` | Task, Read, Write, Edit, Grep, Glob, Bash, Skill, AskUserQuestion, `mcp__claude-memory__memory_recall`, `mcp__bulletproof-memory__memory_recall`, `mcp__claude-memory__memory_store`, `mcp__bulletproof-memory__memory_store` | 13 |

**Total: 109 tool grants across 19 agents.** `conductor-diff-reviewer.md` was added after the original 18-agent change described on this page; it is the one agent with no tool that writes, executes or dispatches, because the adversarial review hands it an untrusted diff.

Each memory tool is granted under both MCP server registration names, `mcp__claude-memory__<tool>` and
`mcp__bulletproof-memory__<tool>`: Claude Code names an MCP tool after the name the server is registered
under, and the bulletproof-memory docs register it as `bulletproof-memory` while older installs use
`claude-memory`. The pair counts as two grants; only the one matching the operator's registration
names a tool that exists. `tests/test-memory-tool-prefixes.py` fails the build when a memory grant lacks
its twin.

`Task` — the tool that lets an agent dispatch another agent — is now held by exactly one agent,
`conductor.md`. Every other agent in this plugin lost it. That is the direct fix for the PRD §2.1.7
escalation path: before this change, all 18 agents could dispatch a subagent; after it, only the
orchestrator can. `conductor-agent-gateway.md` does not hold `Task` either, despite its body describing a
gateway-initiated dispatch path — that withholding was a deliberate CISO-reviewed security decision (it
sits at the one externally-reachable trust boundary in the set), not an evidence reading, and it
remains an open item.

## Adding a new conductor-dev agent

Any new agent file placed under `agents/*.md` must declare a `tools:` frontmatter key resolving to a
non-empty list whose every item matches `\A[A-Za-z][A-Za-z0-9_]*\Z` or `\Amcp__[A-Za-z0-9_-]+\Z`, or
the CI gate described below fails the build.

- **Derive the list from the agent's own documented behavior** — what its body prose actually instructs
  it to do (read a file, write a file, run a shell command, invoke another skill or MCP tool) — not from
  what a similar agent happens to hold. Where the body is ambiguous about whether a tool is needed, prefer
  the narrower list; if withholding a tool would make the agent unable to produce its own documented
  deliverable, that is a functional defect, not a least-privilege win, and the tool should be granted with
  the ambiguity recorded rather than silently narrowed.
- **Do not add `skills:` or `memory:` frontmatter keys to any conductor-dev agent.** In a
  comparison of four agent files from other plugins, the agent files carrying either key (`orchestrator-plugin`'s
  `scout.md`, `verifier.md`, `worker.md`) had their declared `tools:` set silently widened by the harness
  — two of the three gained `Write` and `Edit` they never declared — while a file carrying neither key
  (`hookify`'s `conversation-analyzer.md`) was honored exactly. All 19 conductor-dev agent files currently
  match the exact-honor shape (only `name`, `description`, `model`, `autoCompactWindow` and `tools`). The
  mechanism behind the widening is unconfirmed; the correlation is the only evidence available. Because of
  this, `scripts/verify-agent-tools.sh` treats `skills:` or `memory:` on any agent file as a failure by
  default (see below) — this is not a style preference, it is a standing regression control against a
  measured tool-grant-widening effect.

## Running the gate locally

```
scripts/verify-agent-tools.sh [AGENTS_DIR]
```

Agents directory resolution, highest precedence first: (1) the positional argument, if given; (2) the
`AGENTS_DIR` environment variable, if set; (3) `<script-dir>/../agents` as the default.

**Exit codes:**

| Code | Meaning |
|---|---|
| `0` | Every `*.md` under the agents directory declares a semantically valid `tools:` list, and none carries `allowed-tools:` (nor, unless explicitly disabled, `skills:`/`memory:`). |
| `1` | Content failure — at least one agent file fails a check (frontmatter absent, unparseable, or not a mapping; a duplicate key; `tools:` missing; `tools:` not resolving to a list whose every item matches a tool-name pattern; `allowed-tools:` present; or `skills:`/`memory:` present). |
| `2` | Structural error — the check could not be performed at all (agents directory missing or not a directory, zero `*.md` files found, an unreadable file such as a dangling symlink or symlink loop, `python3` or PyYAML unavailable, or the wrong number of arguments). |

Exit 1 and exit 2 are never conflated: a missing directory is reported as a structural error, not as a
passing or failing repository. Likewise, a missing `python3` or PyYAML is a structural error and never a
pass — a check that cannot run has not passed.

## How the check works, and why it parses YAML

The gate parses each file's frontmatter with a **real YAML parser** (`python3` + PyYAML) and asserts a
semantic contract:

1. The frontmatter parses as a YAML **mapping**.
2. A `tools` key is present.
3. `tools` resolves to a **list** — a bare scalar is a failure regardless of its content.
4. That list is **non-empty**, and every item is a string **matching the shape of a tool name**:

   | Shape | Pattern | Examples |
   |---|---|---|
   | Plain | `\A[A-Za-z][A-Za-z0-9_]*\Z` | `Read`, `Write`, `Bash`, `AskUserQuestion` |
   | MCP | `\Amcp__[A-Za-z0-9_-]+\Z` | `mcp__claude-memory__memory_recall`, `mcp__bulletproof-memory__memory_store`, `mcp__n8n-mcp__search_nodes` |

   The gate does not detect, strip, normalize or classify anything. It matches each item against those
   two patterns and **rejects every item that does not match** — a `null` item, a number, a boolean, an
   empty string, a name padded with any whitespace, and any name carrying a non-ASCII character, whatever
   that character is.

   **The anchors are `\A` and `\Z`, not `^` and `$`, and the difference is not cosmetic.** In Python,
   without `re.MULTILINE`, `$` matches at the end of the string *or just before a single trailing
   newline*. A YAML block scalar with default clip chomping appends exactly one newline, so

   ```yaml
   tools:
     - |
       Bash
   model: sonnet
   ```

   parses to `'Bash\n'` — five characters, not the tool name `Bash` — and a `$`-anchored pattern matched
   it. The minimal pair is the clearest statement of the bug: `'Bash '` with a trailing space was
   rejected and `'Bash\n'` with a trailing newline was accepted, differing only in which whitespace
   character trailed. `\Z` means end-of-string with no exception; `\A` is used for symmetry so that
   neither anchor depends on a regex-dialect detail, or on nobody later adding `re.MULTILINE`.

   **This is an allowlist, and that is the point.** The previous revision asked the opposite question —
   is this item *blank*? — and answered it by stripping five named zero-width code points. Pre-release
   review defeated it with five it had not named (U+200E, U+200F, U+FE0F, U+180E and a bare combining
   mark), each granting nothing while passing. Unicode holds hundreds more format, control, combining and
   space characters plus whole alphabets of homoglyphs; that denylist could never be finished. The set of
   tool-name shapes is finite and knowable, so the check states what a tool name **is**.

   **Consequences worth knowing before reusing this gate elsewhere.** Because the patterns are ASCII-only
   and are not checked against any tool registry, the gate rejects two forms that a foreign repository
   might consider legitimate.

   The first is **a name carrying any surrounding whitespace** — `"Read "`, `"Read\t"`, `" Read"`,
   `"Read\n"`. All four are rejected, and that is deliberate: a padded name is not the name, and
   trimming it before accepting it would be exactly the silent coercion this gate exists to prevent.

   The second is **a scope-qualified grant** such as `Bash(find:*)`. This one is an open question rather
   than a settled rejection, and it has been reviewed. The `allowed-tools: Bash(find:*)` line that this
   change deleted from `conductor-api-docs.md` is evidence that someone once wanted that syntax — it is
   **not** evidence that the harness's `tools:` parser honors it, since that line sat on the key the
   harness does not read. Widening the pattern on that basis would be guessing at a behavior nobody has
   measured. Pre-release review accepted the disclosure as adequate for the reuse promise in
   REQ-AIA-083-3 and recommended leaving the pattern as it stands, deferring the question to the
   live-harness-listing operator check under REQ-AIA-083-6 (see the known limitation below).

   No conductor-dev agent uses either form and none of the 109 live grants is affected. If a repository
   does need one, **widen the pattern rather than adding an exception** — an exception is a denylist
   growing back.
5. `allowed-tools`, `skills` and `memory` are rejected as **resolved keys**, so they are caught however
   they are introduced — spaced before the colon, via an alias, or as a duplicate.
6. Duplicate frontmatter keys are rejected outright, because YAML resolves them last-wins and would
   silently void an earlier honest declaration.

**Why not string matching.** Earlier revisions inspected the raw text of the `tools:` line — first against
a list of known-bad literals, then via a normalization pipeline. Both were string manipulation
impersonating a YAML parser, and adversarial review defeated both. Every one of these is syntactically
present, grants no tool, and passed the string-based gate:

| Value | Resolves to |
|---|---|
| `tools: everything` | the string `'everything'` — a scalar, not a list |
| `tools: \|` / `tools: >` | a block scalar resolving to `''` |
| `tools: *empty` (with an earlier `&empty []`) | `[]` |
| a duplicate `tools:` key | `None` — the last key wins |
| `tools: false` | the boolean `False` |
| `tools: [null]` | a list whose only item is `null` |
| `tools: ["\u00a0"]` | a list holding one non-breaking space |

The lesson is recorded here rather than only in a commit message: the only property worth checking is the
semantic one, and it can only be evaluated after the document is parsed.

**Safety note.** The checker uses `yaml.load` with an explicit `SafeLoader` **subclass**, which is exactly
as safe as `yaml.safe_load` — no `!!python/object` tag can construct an arbitrary type. `safe_load` itself
cannot be used only because it hardcodes `SafeLoader` and leaves no way to install the duplicate-key
check. A frontmatter carrying `!!python/object/apply:os.system` is refused with a `ConstructorError` and
executes nothing.

The `skills:`/`memory:` check can be switched off with `AGENT_TOOLS_ALLOW_SKILLS_MEMORY=1` (or `true`),
which prints a notice so a passing run can never be mistaken for a run that checked. Switching it off does
not weaken the `allowed-tools:` or missing-`tools:` checks.

## Reuse from another repository

The script contains no repository-specific path or agent name, so another repository — the intended
first case being `conductor-kernel`'s 19 agents, which are out of scope for this phase — reuses it
unmodified:

```
/path/to/verify-agent-tools.sh /path/to/other-repo/agents
# or
AGENTS_DIR=/path/to/other-repo/agents /path/to/verify-agent-tools.sh
```

## Known limitation: this proves syntax, not runtime enforcement

`verify-agent-tools.sh` is a file-level check. It proves that every agent file's frontmatter parses and
declares a non-empty `tools:` list whose every item matches a tool-name pattern, and does not carry
`allowed-tools:`. It does **not** and cannot prove
that the Claude Code harness actually restricts that agent to the declared list at runtime — the same
class of gap this whole change exists to close, since `allowed-tools:` was previously present in the
repository and enforced nothing.

This is an open verification obligation, not a hypothetical one. REQ-AIA-083-6 is `partially_implemented`,
split into two halves: the *mechanism* half, that a `tools:`-restricted agent is honored exactly by the
harness, has been observed against an unrelated positive control (an agent declared with two tools was
listed with exactly those two); the *delivery* half, that these 19 agent files reach the harness with
their declared restriction intact, has not been observed.

**Operator check:** after installing the plugin, run the harness's agent listing
and confirm each of the 19 conductor-dev agents shows its declared tool set (not "All tools"), including
element-by-element confirmation that the 16 `mcp__*`-named grants (`conductor.md`'s 4,
`conductor-n8n.md`'s 6, and two each on `conductor-database.md`, `conductor-devops.md` and
`conductor-observability.md`) parse correctly rather than silently invalidating the whole `tools:` list for that
agent — an unrecognized token in the list should not cause the harness to fall back to its unrestricted
default. This does not require re-running `verify-agent-tools.sh`; it requires inspecting the live agent
listing itself. Until that observation is recorded, REQ-AIA-083-6 stays `partially_implemented`.
