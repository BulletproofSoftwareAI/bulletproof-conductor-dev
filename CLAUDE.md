# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What This Is

**conductor-dev** is the dev-domain orchestrator plugin, built on top of `conductor-kernel`. It has no build step and no compilation: the shipped files are markdown agents, YAML/JSON config, JSON schemas, bash hook scripts, Python helpers and `Workflow`-tool scripts. Tests live in `tests/`; `bash tests/validate-plugin.sh` runs the local suite.

conductor-dev 1.4.0 REQUIRES `conductor-kernel` 0.2.16 or a later 0.2.x, declared in `.claude-plugin/plugin.json` `dependencies` (`^0.2.16`, no `marketplace` field, so it resolves in whichever marketplace conductor-dev was installed from). The kernel supplies the orchestration primitives (tier classification, agent dispatch, validation, gate enforcement, state persistence, context management, outcome emission, and 19 kernel-side agents — critic, ciso, completeness-validator, gemini-validator, analyze-codebase, bug-find, compliance, compliance-overview, llm-security, supply-chain-security, pentest-coordinator, secrets-lifecycle, research, retrospective, outcome-collector, checkpoint, event-router, prediction-engine, recovery-engine — plus 14 skills). conductor-dev binds those primitives to dev-specific concerns (BRD-tracker.json at project root, software-development agents, Code Hardener loop, dual-AI adversarial review).

## Plugin Structure

```
commands/conduct.md        Slash command — wraps kernel dispatcher-core via BEGIN_CANONICAL block
agents/conductor*.md       19 dev-domain agent definitions (18 specialists + conductor.md orchestrator)
hooks/hooks.json           Hook manifest (SessionStart + UserPromptSubmit + PreToolUse AskUserQuestion and dispatch guards + SubagentStop + PostToolUse)
hooks/scripts/             Bash scripts for hook execution
schemas/                   conductor-state.schema.json (legacy v2.0 — kernel v3.0 schema lives in conductor-kernel/schemas/)
agent-cards/               JSON identity manifests for gateway-exposed dev agents
domains/dev/tracker.yaml   Records the dev BRD tracker path (BRD-tracker.json at project root); no code reads it
.claude-plugin/plugin.json Plugin manifest — single version source + conductor-kernel dependency
plugin.json                Loader-ignored descriptor: repo-root marker for the copy checkers + optional services (Code Hardener)
```

## Architecture

### Tier System
Inherited from `conductor-kernel/lib/dispatcher-core.md §1` (canonical block duplicated in `commands/conduct.md`). Five signals — scope, type, risk, ambiguity, intent_sensitivity — weighted to a 1.0–4.0 score mapped to TRIVIAL/MINOR/STANDARD/MAJOR. The dev tier-matrix weights are inline in `commands/conduct.md` §1; there is no `domains/dev/tier-matrix.yaml`. The dev-domain Adoption Default (`agents/conductor.md`, applied at `/conduct new` step 3a) tiers adopting or updating existing software MINOR whatever the score; only the operator raises it (`tier_override: true`, their words in `tier_rationale`).

### Workflow Flow
`/conduct new <desc>` (or `/conduct new --prd <path>`, which first runs the deterministic PRD section check in `scripts/prd-intake.py`) → kernel `workflow.tier_classify` → phase sequencing → agent dispatch via Task tool → **Gemini validation (every agent)** → quality gates via `conductor-kernel:critic` → state persistence in `conductor-state.json`. Additional subcommands: `/conduct promote-skill`, `/conduct promote-skill-patch`, `/conduct refresh-skill-index`, `/conduct skill publish` (Hermes E1–E5, REQ-CDV-HERMES-005/009-015).

### Gemini Validation (Agent Accountability)
Every agent dispatch is followed by an independent `conductor-kernel:gemini-validator` run. Gemini receives the agent's task, expected deliverables, and actual file changes, then returns a structured PASS/FAIL/PARTIAL verdict. Results are recorded in `conductor-state.json.gemini_validations[]` with aggregate stats in `gemini_validation_stats`. The orchestrator is instructed to treat FAIL/PARTIAL(<70%) as blocking and to re-dispatch; no hook enforces this. Gemini unavailability degrades gracefully (non-blocking; the verdict is recorded as an error, never a pass).

### Dev-Domain Agents (18 specialists + conductor.md)

**Dispatcher**: `conductor.md` (orchestrator entry)

**Software development**: conductor-architect, conductor-builder, conductor-code-reviewer, conductor-refactor, conductor-database, conductor-api-design, conductor-api-docs, conductor-doc-gen, conductor-frontend-designer

**Quality / ops**: conductor-qa, conductor-qa-review, conductor-diff-reviewer (read-only; adversarial review), conductor-performance, conductor-observability, conductor-devops

**Workflow / interop**: conductor-project-setup, conductor-n8n, conductor-agent-gateway

### Kernel Agents (referenced as `conductor-kernel:<name>`)

`critic`, `ciso`, `completeness-validator`, `gemini-validator`, `analyze-codebase`, `bug-find`, `compliance`, `compliance-overview`, `llm-security`, `supply-chain-security`, `pentest-coordinator`, `secrets-lifecycle`, `research`, `retrospective`, `outcome-collector`, `checkpoint`, `event-router`, `prediction-engine`, `recovery-engine` — all live in the installed `conductor-kernel` plugin under `agents/`.

### State Files (generated at runtime in target projects)
- `conductor-state.json` — workflow state. Backward compatible: schema_version "1.0" / "1.0.0" loads against `conductor-kernel/schemas/workflow-state.schema.json` (REQ-CDV-002).
- `BRD-tracker.json` — requirement tracking from extraction through completion, at the project root (the hooks hardcode that path; `domains/dev/tracker.yaml` is not read).

### Skills
Skills moved to `conductor-kernel` (14 skills: context-management, retry-policy, self-healing, state-management, event-automation, outcome-measurement, predictive-scaling, process-knowledge, sbr, dashboard-integration, brd-tracking, workflow-reference, agent-capabilities, agent-interop). conductor-dev no longer exports skills directly.

### Hooks
- **SessionStart**: recomputes the Live Notes capacity header, writes a status summary to `conductor-last-status.txt` when a `conductor-state.json` is active (it does not print the status), and runs the Code Hardener preflight for STANDARD/MAJOR workflows, whose notice is its only output
- **UserPromptSubmit**: `scripts/prd-intake.py hook` checks the PRD of `/conduct new --prd <path>` against `schemas/prd-v1.sections.json` and blocks the prompt (exit 2) when a required section is missing or empty or the path is refused (a missing or empty Section 3.6 only warns, in both run modes); other prompts pass through
- **PreToolUse** (AskUserQuestion): `ask-guard.sh` refuses the question in an unattended run and points at the ask-point table (`docs/UNATTENDED.md`)
- **PreToolUse**, **PostToolUse** and **SubagentStop**: `scripts/scope-guard.py hook` refuses `conductor-performance` when no requirement states a performance target (the short `scripts/concurrency-check.py` runs instead), refuses a code-writing builder dispatch without `SPECS:` (at most 2) and `HANDOFF:` lines, sends a builder back while its handoff file is missing, and blocks state writes past phase 3 (STANDARD and above) until the performance check has passed on the current code. The no-polling and context-cap hook is the kernel's `efficiency-guard.sh`
- **PostToolUse** (Write/Edit): `post-state-write.sh` validates the state file against the schema (warning only), enforces phase gates and the git ratchet (a block exits 2 with the reason on stderr; the write has already landed), and runs the audit emitter
- **PostToolUse** (Write/Edit/NotebookEdit): `change-tracker.sh` appends to `.conductor/change-log.jsonl` in the project, with or without an active workflow

## Key Design Constraints

- **No placeholders** — every function fully implemented, every integration actually connects
- **BRD traceability** — every requirement tracked from extraction to completion
- **Independent verification** — agent self-reporting is not trusted; conductor verifies via `conductor-kernel:critic` and `:gemini-validator`
- **Strict sequencing** — no phase/step skipped or reordered
- **Max 2 retries** — then escalate to user
- **Context budget** — about 150K tokens per agent (`autoCompactWindow: 150000` in every agent), 60% rule below it, max 3 specs per planning session, fresh context per TODO spec
- **Git ratcheting** — commit after every logical change for rollback

## Working on This Codebase

When editing agents: each `.md` file in `agents/` is a self-contained agent prompt with YAML frontmatter. The agent name must match the filename (e.g., `conductor-builder.md` defines the `conductor-builder` agent — dispatched as `conductor-dev:conductor-builder`).

When editing kernel agents/skills: edit them in your `conductor-kernel` checkout, NOT here.

When editing the canonical orchestration prose: edit `conductor-kernel/lib/dispatcher-core.md` FIRST, then copy the block into `commands/conduct.md` and update its `sync_hash`. The kernel's `scripts/ci-dispatcher-diff.sh` (a drift detector, run from a kernel checkout; this repo does not ship it) reports any mismatch. No CI job and no pre-commit hook runs it, so a block edited here in isolation drifts without any automatic failure.

When editing the schema: `conductor-state.schema.json` here is the legacy v2.0 schema; the kernel v3.0 schema is at `conductor-kernel/schemas/workflow-state.schema.json` and accepts v1.0/v2.0 files for backward compatibility (REQ-CDV-002).

When editing hooks: `hooks.json` defines hook triggers; actual logic lives in `hooks/scripts/`. The `CLAUDE_PLUGIN_ROOT` variable resolves to the plugin root at runtime.

## Dual-Land Procedure (gate contract files)

These files are shipped by BOTH `conductor-kernel` and `conductor-dev` and must not drift. Land them in the kernel FIRST, then copy — never edit the two copies independently.

| File | Relationship |
|------|--------------|
| `schemas/gate-contract.json` | byte-identical |
| `scripts/check-gate-contract.sh` | byte-identical |
| `tests/test-gate-contract.py` + `tests/test-gate-contract.sh` | byte-identical |
| `hooks/scripts/lib/audit_emitter.py` | byte-identical |
| `hooks/scripts/lib/state-utils.sh` | byte-identical |
| `hooks/scripts/post-state-write.sh` | identical except the `SCHEMA_FILE=` line, which names each repo's own schema (`workflow-state.schema.json` in the kernel, `conductor-state.schema.json` here) |

Procedure:

1. Edit in `conductor-kernel`, commit there.
2. Copy into this repo **from the kernel checkout**, not from a scratch copy — that is what guarantees byte identity. Re-apply the one `SCHEMA_FILE=` line in `post-state-write.sh`.
3. If a gate was added, removed or moved: update `schemas/gate-contract.json` (the manifest is the single source of truth), the hook's `PHASE_GATES` table, this repo's `schemas/conductor-state.schema.json`, and the canonical fenced list in `commands/conduct.md` / kernel `lib/dispatcher-core.md` / kernel `API.md`.
4. Verify before committing:

   ```bash
   shellcheck -x -S error -e SC1091 hooks/scripts/*.sh scripts/check-gate-contract.sh
   python3 tests/test-gate-contract.py            # all cases must pass; the suite prints its count
   CONDUCTOR_KERNEL_ROOT=../bulletproof-conductor-kernel \
   CONDUCTOR_DEV_ROOT=. scripts/check-gate-contract.sh   # must exit 0 with no SKIPs
   ```

   A `SKIP:` line means that assertion was NOT made (usually a missing sibling checkout) — treat skips as unverified, not as passes.

**Migration note — in-flight workflows on the legacy vocabulary.** A workflow whose `conductor-state.json` still uses the schema_version 1.0 `verification_status` vocabulary (`extraction_complete`, `specs_complete`, …) will hard-BLOCK its next phase transition at STANDARD/MAJOR/CRITICAL once this hook is deployed: the old keys share no ids with the gate contract, so every gate reads `null` and fails closed. Reproduce with `tests/fixtures/conductor-state.v1.0.json` at a 3 → 4 transition — the block names `builder_readback is null`.
Recover by completing the gates under the new vocabulary, or — for a one-write override — delete `<state-dir>/.conductor-cache/conductor_last_phase` to force the cold-start path, which skips enforcement for exactly one write and records it as a `COLD START` notice plus a `gate_cold_start` audit event. Prefer finishing a legacy workflow before upgrading: the override leaves one transition unverified.

Path resolution: All paths in `plugin.json` and `hooks.json` are relative to the repository root (the directory containing `plugin.json`). At runtime, `${CLAUDE_PLUGIN_ROOT}` expands to this absolute path.

Agent dispatch uses Task tool with qualified names: `conductor-dev:<name>` for agents in this plugin (`<name>` is the frontmatter name, e.g. `conductor-dev:conductor-qa`), `conductor-kernel:<name>` for kernel agents. The capability matrix in `conductor-kernel/skills/agent-capabilities/references/capabilities.yaml` defines which agents handle which task types, their trust levels, and required permissions.
