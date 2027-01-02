# conductor-dev (Dev Domain Orchestrator) for Claude Code

> **v1.13.1:** This is the dev-domain plugin built on top of `conductor-kernel`. It supplies architect, builder, QA, devops, and 14 other software-development agents. All orchestration primitives (tier classification, validation, gate enforcement, state persistence) and 19 kernel agents (critic, ciso, gemini-validator, completeness-validator, etc.) live in the sibling plugin `conductor-kernel`. It requires `conductor-kernel` 0.7.2 or a later 0.7.x (declared as a plugin dependency, `^0.7.2`): the two plugins share the gate contract (`schemas/gate-contract.json`), so they must be upgraded together.

Multi-agent workflow orchestrator with **programmatic phase-gate enforcement**, **independent validation** (Gemini or a separate Claude), BRD requirement tracking, and persistent state. Built for compliance-grade software development workflows that need a verifiable audit trail.

![bulletproof-conductor-dev — overview](docs/media/infographic.png)

> **Media:** a system-overview [explainer video](media/system-overview.mp4), [technical briefing](media/system-overview.md), and [slide deck](media/bulletproof-conductor-dev-deck.pdf) accompany this README. The picture, the briefing and the deck describe 1.13.0; the video was made for 1.2.10. Full docs live in [`docs/`](docs/OVERVIEW.md).

## What It Does

The Conductor classifies every request into a tier (TRIVIAL → MAJOR), then routes the work through a phase pipeline with verification gates that are checked by a hook, not only asked for in instructions. State persists in `conductor-state.json` (checked against this plugin's `schemas/conductor-state.schema.json` on every Write/Edit; a schema failure is reported as a warning, while a phase-gate violation is reported as a block) and every requirement is tracked from extraction through completion in `BRD-tracker.json` at the project root. That path is what the hooks assume; `domains/dev/tracker.yaml` records the same convention, but no hook or skill reads it, so editing it changes nothing.

Key design properties:

- **Strict sequencing** — no phase or step skipped or reordered (for STANDARD/MAJOR/CRITICAL tiers the PostToolUse hook reports an invalid transition as a block after the write and keeps re-blocking until the gates pass; see [Hooks](#hooks-programmatic-enforcement) for what it does not cover)
- **Independent verification** — agent self-reporting is not trusted; the orchestrator dispatches an independent validator (`conductor-kernel:gemini-validator`: Gemini through `agy` or, where `agy` is not installed, a separate Claude, which is of the same model family as the builder) after every agent dispatch. This is an orchestrator instruction, not a hook
- **No placeholders** — every requirement must be fully implemented before it advances; stubs are rejected at the critic gate
- **Audit trail by construction** — NHI tracking, handoff history, gate decisions and Gemini verdicts are recorded in `conductor-state.json` and optionally sent to an external SIEM. No code detects prohibited behaviour yet: the `prohibited_behavior` audit event is reserved and never emitted
- **Tokens** — an estimate before the run, a count per phase from Claude Code's own transcripts, and a cap at which conductor-kernel's hook makes the run save its state and pause. The cap is on by default (a STANDARD run 120M tokens); `--token-cap 60M` at the end of the command sets another one, `--token-cap none` turns it off, and `/conduct resume --token-cap <n>` goes on with a paused run. No amounts of money. conductor-kernel `docs/TOKEN-BUDGET.md`
- **Intent engineering** — objectives, trade-offs, delegation boundaries, hard limits, and prohibited behaviors live in the `intent` block as instructions to the orchestrator. There is no kill switch and no hook reads `intent.prohibited_behaviors[]`; an agent whose NHI status becomes `killed` is only reported, as a `kill_switch` audit event

## Installation

`conductor-dev` is the development-workflow domain plugin. It requires
[`conductor-kernel`](https://github.com/BulletproofSoftwareAI/bulletproof-conductor-kernel),
which supplies the shared agents and orchestration primitives. `/conduct` dispatches kernel
agents and will not work without it; both install routes below pull the kernel in for you.

Recommended: install from the umbrella `bulletproof` marketplace, which lists every
Bulletproof Software plugin. Run these in Claude Code:

```
/plugin marketplace add BulletproofSoftwareAI/bulletproof-marketplace
/plugin install conductor-dev@bulletproof
```

Without an SSH key for GitHub, set `CLAUDE_CODE_PLUGIN_PREFER_HTTPS=1` before you start Claude Code: the install and its
lookup of the kernel's versions then use HTTPS.

`conductor-dev` declares `conductor-kernel` (`^0.7.2`) in the `dependencies` field of
`.claude-plugin/plugin.json` without naming a marketplace, so Claude Code resolves the kernel
in the same marketplace conductor-dev came from and installs it automatically (the install
reports `+ 1 dependency: conductor-kernel`). You do not need a separate install step for the
kernel.

Alternative: this repository is also a marketplace of its own (named `conductor-dev`) that
lists both plugins, so the per-repo route also pulls the kernel automatically:

```
/plugin marketplace add BulletproofSoftwareAI/bulletproof-conductor-dev
/plugin install conductor-dev@conductor-dev
```

The text after `@` is the marketplace name (`bulletproof` or `conductor-dev`), not the
repository name. The `^0.7.2` constraint resolves against `conductor-kernel--v<version>` git
tags on the kernel repository. If the installed kernel is older than 0.7.2 or outside 0.7.x, Claude Code keeps
conductor-dev disabled and `claude plugin list` names the mismatch. Pick one route: the
kernel id is `conductor-kernel@bulletproof` on the first and `conductor-kernel@conductor-dev`
on the second.

### Updates

`.claude-plugin/plugin.json` `version` is the single version source (semver; the marketplace
entry must match, and `tests/validate-plugin.sh` checks it). Every shipped change bumps it,
because Claude Code only refreshes an installed plugin when the version changes. Take updates
with `claude plugin update conductor-dev@bulletproof` (or `conductor-dev@conductor-dev` on the
per-repo route), then run `/reload-plugins` in any open
session. Upgrade notes, including any configuration you must change, are in
[`CHANGELOG.md`](CHANGELOG.md).

Verify both are enabled:

```
/plugin list
```

### Prerequisites

| Requirement | Status | Notes |
|-------------|--------|-------|
| `conductor-kernel` | **Required** | Supplies the agents `/conduct` dispatches. |
| `git` | **Required** | Ratchet commits at phase boundaries. The release candidate gate needs 2.31 or later. |
| `jq`, `python3` | Recommended | Used by hooks and the validation suite. |
| `agy` (the CLI formerly published as `gemini`) | Optional | Independent Gemini validation (kernel `gemini-validator`) and, only when you set `CONDUCTOR_AGY_REVIEW=1`, the Gemini side of the adversarial review in `commands/conduct.md` (off by default; see [Optional integrations](#agy-gemini)). Without it, a separate Claude process does the validation and the record says so; the Gemini side of the adversarial review is recorded as `UNAVAILABLE`/`SKIPPED`, never as a pass, and the workflow continues. |
| Code Hardener ([product page](https://bulletproofsoftware.ai/projects/codehardener.html), [repository](https://github.com/BulletproofSoftwareAI/bulletproof-codehardener)) | Optional service · gate evidence at STANDARD and MAJOR | Powers the hardening gate. At STANDARD and MAJOR the gate **blocks** when it is unreachable unless an operator override is recorded, and a release without a scan needs a committed entry with a name and a reason. At MINOR it degrades and records `hardening.status = "skipped_unavailable"`; at TRIVIAL it does not run. When `CODEHARDENER_URL` is not set and nothing answers at the default `http://localhost:4000`, the session-start preflight only **warns**. A production-mode Code Hardener (the stock install) needs an API key in `CODEHARDENER_API_KEY` ([Code Hardener](#code-hardener)). Tier rules in [`commands/conduct.md`](commands/conduct.md); configuration in [`docs/CONFIGURATION.md`](docs/CONFIGURATION.md). |
| `shellcheck`, `gitleaks` | Optional | Needed for full coverage in `tests/validate-plugin.sh`. |

`agy` and Code Hardener are not bundled. Code Hardener is an **optional service
dependency** — see `services.codehardener` in the root [`plugin.json`](plugin.json) (a
loader-ignored descriptor; Claude Code reads `.claude-plugin/plugin.json`) for the tiers that
use it, the environment variables that locate it, and the override. A session that resumes a
STANDARD or MAJOR workflow while Code Hardener is unreachable is reported at session start by
the preflight in `hooks/scripts/session-start.sh`, so the dependency surfaces before the work
rather than at the gate after it: a `PREFLIGHT` notice when `CODEHARDENER_URL` is set but
unreachable, a `WARNING` naming the variable when it is not configured.

To proceed deliberately without it, override the gate with
`/conduct workflow hardening --allow-unavailable` (recorded as
`status: "skipped_operator_override"` — a skipped gate is never recorded as a pass) and set
`CONDUCTOR_SKIP_HARDENING` to silence the session-start preflight. The release then still needs a
committed entry with a name and a reason ([below](#what-the-hardening-loop-lets-through)). See
[Optional integrations](#optional-integrations) for the full degradation matrix.

### Verify the install

From a clone of this repository:

```bash
bash tests/validate-plugin.sh
```

This runs shellcheck (matching CI severity), JSON-schema validation, agent
frontmatter checks, hook smoke tests, and a secrets scan. Checks whose tooling
is missing report SKIP rather than failing.

## Quick Start

```bash
# Initialize a new workflow
/conduct new Build a task management API with user authentication

# Initialize from a PRD; it must have every required section of the BRD template first
/conduct new --prd PRD.md

# Resume after a session break
/conduct resume

# Workflow status (tier, phase, step, verification gate states, Gemini stats, cost)
/conduct status

# Validate completeness before release
/conduct validate

# Run the release-candidate gate now (the Phase 7 closeout runs it for STANDARD and MAJOR builds)
/conduct rc

# Reset (deletes conductor-state.json — irreversible)
/conduct reset
```

### Start from a PRD

`/conduct new --prd <path> [description]` starts a workflow from a Markdown PRD inside the project. Before any tier, state or agent, `scripts/prd-intake.py` checks it against the 66 required sections of the BRD template built into `conductor-kernel:research` (`schemas/prd-v1.sections.json`). Each missing or empty section is named on its own `PRD-MISSING-SECTION` / `PRD-EMPTY-SECTION` line and nothing starts. The one exception is Section 3.6 (Intent Engineering): a missing or empty 3.6 part only warns (`PRD-INTENT-MISSING`), and the conductor derives it in an unattended run or asks the operator for it in an interactive one ([docs/UNATTENDED.md](docs/UNATTENDED.md)). Paths outside the project (including through symlinks), missing, empty, binary, PDF and Word files are refused. The same script runs headless with exit codes `0` pass, `1` sections missing or empty, `2` input refused, `3` internal error:

To build only from the version whose hash you give, add the hash: `--expect-sha256 <hash>` for the PRD, `--design <path> --expect-design-sha256 <hash>` for a design with its images. A file with another hash is refused at the start, on resume and by the release candidate gate. What this does not prove is in [docs/APPROVED-SOURCES.md](docs/APPROVED-SOURCES.md).

```bash
python3 scripts/prd-intake.py check --prd PRD.md --json
```

Details: [docs/HOW-TO-USE.md](docs/HOW-TO-USE.md#start-from-a-prd).

## Tier Classification

Five-signal weighted matrix (scope 0.25 + type 0.20 + risk 0.20 + ambiguity 0.15 + intent_sensitivity 0.20):

| Tier      | Score   | Workflow profile |
|-----------|---------|------------------|
| TRIVIAL   | 1.0–1.5 | analyze → builder(plan-and-implement) → verify |
| MINOR     | 1.6–2.3 | analyze → builder(plan = readback) → spec-alignment → builder(implement) → ciso(advisory) → critic(advisory) → verify |
| STANDARD  | 2.4–3.2 | Full Phase 0–7, advisory critic gates, **blocking** PRE-RELEASE + POST-PENTEST + COMPLETENESS + supply-chain + adversarial review |
| MAJOR     | 3.3–4.0 | Full Phase 0–7, **all** critic gates blocking, hardening loop until no real finding is open, dual-AI adversarial review |

Auto-escalation (guidance to the conductor agent in `agents/conductor.md`, not enforced by a hook; no hook reads the field): any task touching the `intent.hard_limits[]` should go to STANDARD minimum.

Adoption Default (guidance to the conductor agent in `agents/conductor.md`, not enforced by a hook): a request that adopts or updates existing software (installing, upgrading or reviving a third-party or existing codebase, not writing new features) is tiered MINOR whatever the score says. The conductor still shows the score, and only the operator raises the tier, through one question whose answer is recorded as `tier_override: true` with their words in `tier_rationale`.

## Dev-Domain Agents (18 agents + the dispatcher = 19 files)

Dispatched as `conductor-dev:<name>`, where `<name>` is the agent's frontmatter `name` (for example `conductor-dev:conductor-builder`).

### Software development (9)
`conductor-architect`, `conductor-builder`, `conductor-code-reviewer`, `conductor-refactor`, `conductor-database`, `conductor-api-design`, `conductor-api-docs`, `conductor-doc-gen`, `conductor-frontend-designer`

### Quality and operations (6)
`conductor-qa`, `conductor-qa-review`, `conductor-diff-reviewer` (read-only; adversarial review), `conductor-performance`, `conductor-observability`, `conductor-devops`

### Workflow and interop (3)
`conductor-project-setup`, `conductor-n8n`, `conductor-agent-gateway`

### Dispatcher
`conductor.md` — orchestrator entry point.

## Kernel Agents (referenced via `conductor-kernel:<name>`)

These live in the `conductor-kernel` plugin, not here. Dispatched on every workflow:

- `critic` — gate validator
- `ciso` — security reviewer
- `gemini-validator` — independent verification
- `completeness-validator` — artifact verification
- `analyze-codebase`, `bug-find`, `compliance`, `compliance-overview`, `llm-security`, `supply-chain-security`, `pentest-coordinator`, `secrets-lifecycle`, `research`, `retrospective`, `outcome-collector`, `checkpoint`, `event-router`, `prediction-engine`, `recovery-engine`

## Skills

As of v1.1.0, conductor-dev exports **no skills directly**. All 14 skills (context-management, retry-policy, self-healing, state-management, event-automation, outcome-measurement, predictive-scaling, process-knowledge, sbr, dashboard-integration, brd-tracking, workflow-reference, agent-capabilities, agent-interop) moved to `conductor-kernel/skills/`. Agents in this plugin invoke them as `conductor-kernel:<skill-name>`.

## Hooks (programmatic enforcement)

### `SessionStart`
Detects active `conductor-state.json` and writes a status summary to `conductor-last-status.txt` for `/conduct status` to display. Silent if no workflow is active. For STANDARD/MAJOR workflows it also runs the Code Hardener preflight (see [`docs/CONFIGURATION.md`](docs/CONFIGURATION.md)).

### `UserPromptSubmit`
Runs `scripts/prd-intake.py hook` on each prompt. It acts only on `/conductor-dev:conduct new --prd <path>` (or `/conduct new --prd`): a PRD that fails the section check or is refused blocks the prompt, so no model turn runs; a passing one adds its result and SHA-256 to the context. It also checks the approved versions of `new` and `resume` (`docs/APPROVED-SOURCES.md`). Every other prompt passes through unchanged.

### `PreToolUse` (AskUserQuestion)
`ask-guard.sh` refuses the question in an unattended conductor workflow and points the agent at the ask-point table in [`docs/UNATTENDED.md`](docs/UNATTENDED.md). Outside a workflow, and in interactive runs, questions pass through. It fails open.

### `PostToolUse` (Write/Edit)
On every write to `conductor-state.json` or `workflow-state.json`:

1. Validates the file against `schemas/conductor-state.schema.json` (Draft 2020-12) with `jsonschema` when it is installed, otherwise with a jq required-field check. This is a warning only: a schema failure or broken JSON does not block. A state that names a run and that other tools can read but `jq` cannot (a cut emoji, a very deep nesting) does
2. **Phase gate enforcement** — for STANDARD/MAJOR/CRITICAL tiers, reports a block if a forward phase transition occurred without every required gate satisfying `schemas/gate-contract.json`. This is a PostToolUse hook, so the write has already landed: the hook prints `{"decision":"block","reason":...}` on stdout and the reason on stderr, exits 2, and keeps its phase cache at the previous phase, so every later state write re-blocks until the gates pass. MINOR/TRIVIAL get advisory warnings. Without a phase on record, a write after phase 1 is asked for the gates of STANDARD at these tiers too; write the state once in phase 1, then in its phase. A phase number outside 0 to 8 is blocked at every tier. The exceptions are `-0` and a number written as text with a sign or an exponent, such as `"-1"` or `"1e1"`: that write passes, and the hook says GATES NOT ENFORCED
3. **Git ratcheting** — for STANDARD/MAJOR/CRITICAL tiers, reports a block on a phase transition when the state directory has uncommitted changes (the state files, `.conductor-cache/`, `.conductor-phase-not-saved`, `.conductor/change-log.jsonl` and the audit outbox fallback files `.conductor-audit-outbox.json`, `.conductor-audit-outbox.lock`, `.conductor-audit-outbox.spill-<32 hex>.json`, their `<name>.<8 chars>.tmp` temp files and `<name>.corrupt-<time>-<pid>` copies are excluded; each excluded name is compared whole, as a file, so a directory of that name or any other name with that prefix is not; a rename or copy is judged by its source as well, so moving a tracked file onto an excluded name still blocks)
4. **One run per folder** — while `conductor-state.json` and `workflow-state.json` both name a run, every write of either is blocked at every tier ([docs/ADMINISTRATOR.md](docs/ADMINISTRATOR.md)). Without Python the hook cannot tell: it says `NOT CHECKED` and goes on
5. **Fail-open on most hook errors** — an internal error lets the write pass. The exception: when the phase cannot be saved, the hook says so and puts the empty file `.conductor-phase-not-saved` beside the state file (the next save removes it; do not commit it), and where it can neither do that nor delete the older record, it blocks the write

This makes a skipped gate visible to the model on every state write. It is not a hard barrier: the hook matches `Write|Edit` only, so a state file written through Bash is never gated. Deleting `.conductor-cache/conductor_run_phase` skips no gate by itself, but the next writes can then declare a lower tier or an earlier phase. Without `jq` no gate is checked (a warning says so), and when the hook is stopped at its time limit nothing is judged or said. The kernel's `docs/ADMINISTRATOR.md` lists the limits.

## Hermes-inspired enhancements (E1–E6)

Six enhancements (E1–E6), tracked as REQ-CDV-HERMES-001–015:

**New hook-side capabilities** (change-tracker and memory-note in `hooks/scripts/`; skill-index in conductor-kernel):

- **change-tracker** (E6) — `change-tracker.sh` writes an append-only JSONL audit log to `.conductor/change-log.jsonl` (plus a `.conductor/change-log-archive/` directory) after every Write/Edit/NotebookEdit: file path, sha256 of the file at git HEAD (`before_sha256`, not the pre-edit content) and after the edit, lines changed, trigger classification, BRD-ref. The enrichment fields are dropped when the hook passes its 70 ms budget. It runs in every project you edit, whether or not a conductor workflow is active, and logs every edited path. Denylisted paths (`*.env` and other CISO-001 patterns) are logged as `REDACTED:<reason>` with no hashes.
- **memory-note** (E4) — `memory-note.sh add|replace|remove` edits the `<!-- LIVE_NOTES_START -->` ... `<!-- LIVE_NOTES_END -->` region of `~/.claude/memory/MEMORY.md` only (2200-char hard cap, mkdir-atomic lock, index-block contamination check). SessionStart hook recomputes the in-region capacity header.
- **skill-index** (E2) — conductor-kernel's `scripts/build-skill-index.sh` (not shipped in this plugin) aggregates skill frontmatter from `~/.claude/skills/`, the kernel's own skills, any directories in `$CONDUCTOR_SKILL_DIRS`, and installed marketplace/local plugins into `~/.claude/skill-index.json` (50KB cap → category-only fallback). This plugin ships only a reference launchd plist (`hooks/scripts/_proposed-launchd-skill-index.plist`) for a nightly rebuild.

**New `/conduct` subcommands**:

- `/conduct promote-skill <slug>` (E1) — review and promote an agent-drafted skill from `~/.claude/skills/_proposed/`. It asks for APPROVE or REJECT at a terminal; never auto-promotes. CISO-003 prompt-injection sanitization is fail-closed.
- `/conduct promote-skill-patch <patch_path>` (E1) — apply a skill self-improvement patch from `~/.claude/skills/_patches/`. Same question at a terminal + writing-skills shape-check + sanitization.
- `/conduct refresh-skill-index` (E2) — regenerate the skill index on demand.
- `/conduct skill publish <slug>` (E5) — validate a skill against the agentskills.io open spec and bundle it into a portable archive at `~/.claude/skills/<slug>/.publish/`.

These four subcommands run conductor-kernel scripts from `$CONDUCTOR_KERNEL_ROOT/scripts/`. Set `CONDUCTOR_KERNEL_ROOT` to the installed conductor-kernel plugin directory first (see [Other environment variables](#other-environment-variables)); when it is unset the command stops with an error naming the variable.

**E3 Programmatic Tool Calling (code-mode)** ships as conductor-kernel scripts (`scripts/code-mode-dispatch.sh`, `scripts/lib/code-mode-template.js`, `scripts/code-mode-audit-mcp.py`) plus envelope-template additions in this plugin's `agents/conductor.md` and the kernel's `agents/critic.md`. It is off unless `feature_flags.code_mode_enabled` is true. The kernel's audit MCP server needs the `mcp` Python package, and its `conductor_audit_emit` tool always fails closed (`audit_emit_unavailable`): there is no direct audit-emit path yet.

**E5 agentskills.io standard alignment** also adds conductor-kernel's `scripts/lib/agentskills-validator.sh`, which checks against the local snapshot at `scripts/references/agentskills-spec-v1.json` in the kernel. No companion authoring skill ships.

**Verification**: The Hermes enhancements passed a Code Hardener standard scan (2026-07-24, 83 files analysed, 0 critical / 0 high) and a Claude adversarial review with all HIGH findings remediated. That scan has not been re-run since: it predates later changes and did not catch the command-injection flaw in the state-write hook that was fixed on 2026-11-04. Its artifacts live in [`docs/scan/`](docs/scan/scan-report.md).

## Deterministic Workflows (opt-in)

Two self-contained, loop-shaped phases run as `Workflow`-tool scripts under `workflows/`:
`hardening-loop.js` (Code Hardener scan-fix-rescan, ≤5 iterations) and `adversarial-review.js`
(parallel Claude+Gemini review, ≤5-round debate). They encode sequencing and fan-out as code so
the order of the steps does not depend on the conductor's memory. Trigger with `/conduct workflow hardening` or
`/conduct workflow adversarial`. The conductor keeps ownership of `conductor-state.json`, gate
checks, questions to the operator, and the git ratchet; the scripts return validated JSON the
conductor persists. Verified structurally and at the Code Hardener `/api/v1` contract level.
See `workflows/README.md` for authoring rules.

## Release Candidate Gate (on by default)

A STANDARD or MAJOR build ends at a release candidate. In Phase 7 the conductor runs
`scripts/rc-gate.py` in the built project. The script creates a local annotated tag
`vX.Y.Z-rc.N` (never pushed) only when all of these are present:

- the tests pass with coverage recorded (or a note why a Python run's could not be measured);
- a SAST, a secrets and a dependency scan ran and their reports are attached. The sources are
  Code Hardener's recorded scan when `CODEHARDENER_URL` is set, then local `semgrep`,
  `gitleaks` and `trivy`. The gate counts a Code Hardener scan only when it is of the commit
  being tagged, so before every gate run, when Code Hardener answers (with `CODEHARDENER_URL` unset, at
  `http://localhost:4000`) or a scan is recorded, the conductor commits what it still owes, scans `HEAD`,
  waits for the scan and records it as `hardening.lastScanId` without another commit.
  **One exception:** a scan of an earlier commit still counts when every commit since then,
  merges included, changed nothing but `.conductor/rc-gate.json` (compared by content; it must
  be a regular file). Without this, an exception for a Code Hardener finding could never be
  used, because committing it moves `HEAD` and a new scan gives every finding a new id.
  `gitleaks` reads every new version of that file; without `gitleaks`, or when a version is not plain UTF-8 text, the scan does not count;
- a README, plus API docs when the project is an API;
- the compliance report from `bpc report` (bulletproof-compliance);
- no secrets finding, no open CRITICAL, HIGH or MEDIUM finding (from the attached scans and every page of Code
  Hardener's findings; `semgrep`'s ERROR counts as HIGH and its WARNING as MEDIUM; a MEDIUM one of Code Hardener is refused under `hardening_findings`) and no CRITICAL open item of the review budget
  in the run's state file, a CRITICAL finding of any review round that no later round resolved included
  (an unresolved HIGH one of a review round is only noted, with its id), unless the
  committed `.conductor/rc-gate.json` lists an exception for that exact finding with a reason and `confirmed_by`, the
  name stated for the decision. An entry without the name waives nothing, also one from an earlier version;
  the refusal names it.
  A scan result's key ends with a hash of the flagged source lines, so an exception stops
  matching when different code is flagged at the same place. The hash covers only the flagged
  lines (at most 50) and the key holds the line number: a change elsewhere (a taint source above a
  flagged sink) keeps the exception, and an edit above the finding moves it, so the exception stops
  matching and must be renewed (it fails closed). An exception that would match more
  than one finding is refused; when none of them is a secret, list its key once for each (one CVE in two packages of a
  file; the key does not name the package, so look at such entries again when the packages change). A refusal for a HIGH or MEDIUM finding of a scan prints the entry to copy, with an empty reason and name to fill in: fixing it comes first. A scan result whose severity nothing states counts as CRITICAL;
- no open MEDIUM finding of Code Hardener, and none about the whole repository, such as a missing licence. A
  reason that an agent proposed for a false alarm is listed and refused until an entry with a name and a reason is committed
  ([the hardening rule](#what-the-hardening-loop-lets-through));
- a Code Hardener scan of a STANDARD or MAJOR run, or a stated name and reason for exactly this version
  without one (`no_scan`, same section). A run whose record is missing counts as one, because its tier is unknown;
- a verdict for every validated step (STANDARD and MAJOR): a validation that ended with ERROR or ran out of time does not
  stop an unattended STANDARD build, but the release waits until a repeat of it succeeds. The run repeats it once before
  the gate, `/conduct rc` does too. No exception waives a single step; only the exception for a missing record of the whole
  run (below) releases without its verdicts, and the release then says that no validation record exists, and who decided it;
- a review budget that is readable and did not stop the run (no `stopped`, no `blocks_run` item). One that is
  missing although the run had reviews is refused, too. A
  `blocks_run` item of a run that went on is a must-fix: only a closing review closes it
  ([docs/UNATTENDED.md](docs/UNATTENDED.md#a-security-finding-that-stays-open));
- one state file that names the run (`conductor-state.json` or `workflow-state.json`; with two, move the
  finished run's file out of the project and commit that; one that cannot be read is refused), when the
  project shows a
  Conductor run: any commit in its history that touches `conductor-state.json`, `.conductor/design.json`,
  the kernel's records or the review budget's `docs/OPEN-ITEMS.md`. Without it nobody knows which
  findings are open, so the gate says where to get it back. A run dropped on purpose needs the
  exception that the refusal prints, with a reason and `confirmed_by`, the name stated for the decision, and a
  scan that counts or `no_scan`. The tag message, `rc-manifest.json`, the notes and the proof dossier's list of gaps
  name that person. Another commit that touches the file ends the exception.
  Without a state file that names a run the gate also refuses when it cannot tell whether there was
  one: git cannot show the whole history, as in a shallow clone (`git fetch --unshallow`), or a record
  cannot be read. It does not look for a `workflow-state.json` that an earlier commit had, because
  other tools use that name: a run that left only that file is not found when it is gone. In a clone,
  this gate only sees what git holds: commit the state file, or run the gate where the run took place.

Otherwise it refuses and lists each missing item by name. A scanner or `bpc` that is not
installed is a listed gap, never a pass. A test run that exits 0 counts only when its output
shows at least one passing test. The tests, scans and build run in a fresh checkout of the
commit being tagged, outside the project, removed afterwards (also when the gate is stopped by
SIGTERM, SIGINT, SIGHUP or SIGQUIT). Every file is written from the raw committed object and hashed
against its id, so no smudge, clean or line-ending filter runs: the files are the committed bytes
with the modes a `git checkout` gives them (the committed executable bit, less the umask) and
their links, `core.autocrlf` changes nothing, and a Git LFS file stays its pointer. A commit with submodules is refused, because their content is not in the commit.
The operator's `.venv/`, `venv/` and `node_modules/` are never used: the dependencies are installed
fresh into the checkout from the committed lockfile, so the tests and the build get exactly what the
commit pins and nothing of the working tree.

- Node: the committed lockfile picks the package manager (package.json's `packageManager` decides
  when there are several): `package-lock.json` or `npm-shrinkwrap.json` runs `npm ci`,
  `pnpm-lock.yaml` runs `pnpm install --frozen-lockfile`, `yarn.lock` runs `yarn install
  --immutable` (Yarn 2 and later, Plug'n'Play included) or `yarn install --frozen-lockfile`
  (Yarn 1, which does not check a workspace's package.json against the lock, so a package it
  installs at a version `yarn.lock` does not pin, or from a source the lock does not name, is
  refused; a `file:` or `link:` dependency, which has no `resolved` line, matches by its pattern). The tests then run with the same tool (`npm test`, `pnpm test`, `yarn test`).
  Workspace packages are linked inside the checkout, so build them in the `test` script (or
  before it in the same run). A package.json with dependencies but no such lockfile is refused.
- Python: a new virtualenv outside the checkout, made by the interpreter running the gate with
  `--system-site-packages`, then the lock: `uv.lock` (`uv sync --locked`, which refuses a
  `uv.lock` that no longer matches `pyproject.toml`, as `npm ci` does), `poetry.lock`
  (`poetry install --no-root`), `pylock.toml` (`uv pip install`), or `requirements*.txt` files
  that pin every requirement with `==` (or a hashed URL, or a relative path in the checkout; a
  `--find-links` or index location must be an http(s) URL or a relative path in the checkout,
  never an absolute path or one outside it); then the
  checkout itself with `pip install --no-deps -e .` when it declares a build system (uv installs
  it itself). A lock is required only when the project declares dependencies (`[project]`
  dependencies or optional dependencies, `[dependency-groups]`, Poetry's tables, requirements
  files, `install_requires`); one that declares none just gets the checkout installed. The
  base interpreter's site-packages are the toolchain (pytest, coverage, build backends), not part
  of the clean room: the environment's own site-packages come first (checked on every run), and
  an import of an undeclared package that the base interpreter happens to provide is the
  project's own choice. Run the gate with the Python the project targets. The fresh
  environment's bin gets `pytest`, `py.test` and `coverage` shims (`python -m pytest`, ...)
  when the lock installs none, so a bare `pytest` in a `test_command` runs the fresh interpreter.
- An activated environment of the operator is never used: `VIRTUAL_ENV`, `CONDA_PREFIX` (and
  the stacked `CONDA_PREFIX_1`, ...), `CONDA_DEFAULT_ENV`, `PYENV_VIRTUAL_ENV`, `POETRY_ACTIVE`,
  `PIPENV_ACTIVE` and the like are not passed (`VIRTUAL_ENV` is the fresh virtualenv), and `PATH`
  for every install, test and build is an allowlist, nothing else of the operator's `PATH`:
  the fresh virtualenv's bin, the checkout's `node_modules/.bin`, a directory of the gate's own
  with a link to each tool it resolved (git, node, the package manager, uv, poetry and the
  scanners unless they live in a virtualenv, see below, the `test_command`'s and
  `build_command`'s executable, and `python3` for the interpreter running the gate), then `/usr/bin:/bin:/usr/sbin:/sbin`. Each tool is looked up on
  the operator's `PATH` skipping every directory inside the working tree, an activated
  environment, or any other virtualenv or conda environment (a `pyvenv.cfg` or `conda-meta` at or
  above it, for the `PATH` entry and for the tool's real path, so a pipx-style link into a
  virtualenv is skipped too); a tool found only there is refused, naming where it was found. The
  gate's own scanners, uv and poetry may live in such an environment (Homebrew and pipx install
  them so): the gate runs them, but does not link them onto the tests' `PATH`. A `node_modules`, `package.json`, `pnpm-workspace.yaml`, `.npmrc`, `.yarnrc`, `.yarnrc.yml` or `.pnp.cjs`/`.pnp.js` in
  any directory above the gate's fresh checkout is refused before the install, naming it: node's
  `require()` and npm's script `PATH` look in every parent's `node_modules`, a parent `package.json`
  can be a Yarn workspace root (Yarn 1 would install there and ignore the committed `yarn.lock`),
  pnpm takes a parent `pnpm-workspace.yaml` as its workspace, and Yarn reads `.yarnrc` (`yarn-path`),
  `.yarnrc.yml` and `.npmrc` from every parent (set `TMPDIR` elsewhere if one is there). The
  package-manager config among them (`pnpm-workspace.yaml`, `.npmrc`, `.yarnrc`, `.yarnrc.yml`) refuses
  only a project whose package manager reads it from a parent directory: npm reads none of them (only
  the project's own `.npmrc` and the user and global ones), pnpm only `pnpm-workspace.yaml` (its
  workspace root, whose `.npmrc` it then reads), and Yarn `.npmrc`, `.yarnrc` and `.yarnrc.yml` (Yarn 1
  reads the first two and follows a `yarnPath` in the third, Yarn 2+ reads the third; which one runs is
  decided only when it starts, so a Yarn project is refused all three). The managers are read from the
  commit: the committed lockfiles, `package.json`'s `packageManager` (npm for a `package.json` with
  neither), and every manager a `package.json` script or dependency, `test_command`, `build_command` or
  `extra_tools` names. corepack, bun, another `packageManager` or a `package.json` that is not a JSON
  object counts as all of them. The
  checkout is made in the temporary directory (`TMPDIR`, `TEMP` or `TMP`, else the system's) when
  none of these that would reach the run is above it; else in
  `$XDG_CACHE_HOME/conductor-rc-gate/checkouts` or `~/.cache/conductor-rc-gate/checkouts` (mode 0700,
  owned by the user), with a note naming the file, so a file another local user puts in a shared
  `/tmp` does not refuse every run. The run is refused only when both have one, naming the files above
  each (or when the private directory cannot be used, noted). The check looks up to `/` wherever the
  checkout is. One that the
  install, the tests or the build create there is refused too, and a Yarn 1 install must write
  `.yarn-integrity` in the checkout: in `node_modules`, or in the folder a committed `.yarnrc`'s
  `--modules-folder` names, which must be inside the checkout (no `..` or symbolic link out of it). A script that calls
  another tool by name gets only these: list such tools (bare names, e.g. `jq`, `make`,
  `docker`) in `.conductor/rc-gate.json`'s `extra_tools`, and each is resolved and linked the
  same way (a name with a path is a config error). A test or build that exits 127 or prints
  "command not found" is refused naming the missing command and this key. A `test_command` whose executable resolves
  inside the working tree or such an environment, or any of whose arguments (a `sh -c` string
  included) names a path inside an activated environment, is refused. The gate run by a conda
  environment's python (its prefix has `conda-meta`, or is `$CONDA_PREFIX`) is refused: a
  virtualenv made from that full installation would inherit its site-packages. Run `conda
  deactivate` first, or run the gate with a python3 that is not a conda environment's.

The installs run with the tests' environment (allowlisted variables, the empty `HOME`), may use
the network, and run the lifecycle and build scripts the commit declares (committed content, the
project's choice). A missing package manager, a failed install (its error is quoted) or an install
that changes a committed file is refused under `tests`; the gate never falls back to the
operator's directories. The package managers' caches are kept between runs in
`$CONDUCTOR_RC_CACHE_DIR`, else `$XDG_CACHE_HOME/conductor-rc-gate` or
`~/.cache/conductor-rc-gate`; `CONDUCTOR_RC_CACHE_DIR=none` gives each run an empty cache.
npm checks every package against the lockfile's integrity hash (a corrupted cache entry is
fetched again, never installed; `pnpm-lock.yaml` and `yarn.lock` carry integrity hashes too); pip checks downloads against the requirements file's
`--hash` values, or the index's hash when there are none; uv checks downloads against `uv.lock`
but trusts what is already unpacked in its cache. Whoever can write the cache directory is
therefore trusted like the base interpreter. `CONDUCTOR_RC_INSTALL_TIMEOUT` (default 1800
seconds) bounds each install step. The cost: each run installs the dependencies once (fast
from a warm cache, slower on the first run or with `none`), and needs the package manager the
lockfile names.

For a Python project the checkout's import roots (`src/`, then the checkout) go first on
`sys.path`, and before the tests run the gate checks where the project's modules resolve, in
the same environment: one that resolves outside the checkout and its fresh environment (a stale
copy in the base interpreter's site-packages) is refused with its path. For a namespace package
only the project's own portion must be there; a dependency's portion of the same namespace
elsewhere is fine, and the modules of the project's portion, and those its installed
distribution lists, are checked in its place. The gate's own pytest run also drops every
working-tree entry from `sys.path`. The run gets an empty `HOME`, empty npm user and global config, and
`PREFIX` set to that home (Yarn 1 ignores npm's `globalconfig` and reads `<prefix>/etc/npmrc`), so
neither `~/.npmrc` (`node-options`), `~/.yarnrc` (`yarn-path`) nor the node installation's global
`npmrc` reaches the install or the tests; the project's committed `.npmrc` and `.yarnrc` still apply. `.conductor/rc-gate.json` is read from the commit, never from the working
tree. Every git command runs with `GIT_NO_REPLACE_OBJECTS=1`, and the gate refuses replace refs,
an `info/grafts` file, and filter or diff-textconv drivers in the repository's own git config
that apply to tracked files. It also refuses index entries flagged skip-worktree or
assume-unchanged, which hide local edits from `git status`. It also refuses uncommitted changes; only a state file may differ, when it is new, or when it is not staged and still names the run of the committed one. To compare state files, to look for an earlier run and to list ignored files, the gate ignores git settings from the environment (`GIT_*`, also `GIT_CONFIG_*`): put a setting that git needs there, such as `safe.directory`, into a git config file. An ignored file of the working tree is refused only where it
can still reach the run: in `.conductor/` and `compliance-evidence/` (which `bpc report` reads)
other than the files the gate writes and the kernel's records in `.conductor/runs/`, by name. It refuses
when the code or the design records the kernel's design gate judged have changed since (what that gate named
for review, such as a test changed after its failing run, is in the notes and the tag message), or when a run it judges has no record of
that (`design`). Other ignored files (`.env`, `.venv/`, `node_modules/`,
`__pycache__/`, `.pytest_cache/`, `.idea/`, `*.egg-info/`) cannot reach the checkout and are
accepted. It checks the tree again after the tests and the build,
and refuses if they changed a tracked file or left a file it does not accept, in the project or in
the checkout (there, a new file is accepted only when the commit's `.gitignore` ignores it, the
dependency install wrote it, or it is the coverage report or an artifact the gate reads; the
installed `node_modules/` directories are not checked). The project's tests,
coverage, build and scanners get an allowlisted environment (`PATH`, the locale, proxies,
toolchain homes; never `PYTEST_*`, `PYTHON*`, `NODE_OPTIONS` or the gate's own credentials).
coverage.py and pytest are imported before the project directory is on `sys.path`, so no project
file can stand in for them.

Committed scanner suppressions are not honoured. The local scans run with the gate's own settings:
`gitleaks` with its default rules but without their global allowlist (which skips `*.gitleaks.toml`,
lock files and `node_modules/`; the gate reads the default config from the gitleaks binary and
drops that table, and the exceptions of single rules that go by a file's path alone), `--ignore-gitleaks-allow`, and no `.gitleaks.toml` or `.gitleaksignore` (it
scans the history from an empty directory); `semgrep` with `--disable-nosem`,
`--x-ignore-semgrepignore-files` and `--max-target-bytes=0` (files over 1 MB are scanned too);
`trivy` with an empty `--config` and `--ignorefile`. `gitleaks` reads the history through a git directory of the gate's own,
so the settings, attributes and commit graph in the repository's `.git` do not change what it sees. The
gate and its scanners use the operator's `git`, never a program in the project.

These scanners exit 0 after giving up on a file, so a local scan counts only when its output proves that it is complete:

- `semgrep` says that it succeeded, its two reports name the same findings, and it scanned a file when the commit has source
  code. A rule that does not finish within `CONDUCTOR_RC_SEMGREP_RULE_TIMEOUT` (600 seconds) for one file refuses, and so
  does a skipped file, unless no rule is for its language. A file it could only partly parse is listed with the share of unread lines, in `gate-result.json` and the tag message (at most 50 files of a list there); it refuses
  when more than 10% is unread and the ruleset has a CRITICAL rule, or its rules cannot be listed. A HIGH or MEDIUM finding in an unread part is not seen; a note of the gate names these files (the ten with the largest unread share; `gate-result.json` has them all).
- `gitleaks` logged no error and scanned every commit that holds text, merges included, and its log and report agree. A
  shallow clone refuses (run `git fetch --unshallow`), and so does a partial clone with missing files (run `git fetch
  --refetch --no-filter`). A finding of a merge is not counted when a commit that the merge brought in has it too; the
  report has a note.
- `trivy` reported no file that it could not parse. A dependency file that it does not name (no pinned version in it, for
  example) refuses when it is not valid JSON, XML or (with Python 3.11 or later) TOML, and is listed as "dependencies not
  checked" otherwise. The gate knows these names, in upper or lower case: `package-lock.json`, `npm-shrinkwrap.json`, `yarn.lock`, `pnpm-lock.yaml`,
  `bun.lock`, `requirements*.txt` (`trivy` reads only `requirements.txt`), files in `requirements/`, `Pipfile.lock`,
  `poetry.lock`, `uv.lock`, `pylock.toml`, `pylock.<name>.toml`, `environment.yml`, `environment.yaml`, `go.mod`,
  `Cargo.lock`, `composer.lock`, `Gemfile.lock`, `pom.xml`, `*gradle.lockfile`, `build.sbt.lock`, `packages.lock.json`,
  `packages.config`, `Packages.props`, `Directory.Packages.props`, `*.deps.json`, `pubspec.lock`, `mix.lock`,
  `Podfile.lock`, `Package.resolved`, `conan.lock`, `Manifest.toml`.
- Code Hardener covers a category only when its scan has a known quality level, one scanner of the category succeeded and
  none gave up. For the dependencies its `trivy` must have succeeded, and that alone is enough: another dependency scanner
  that did not finish (`grype` is not in Code Hardener's standard image) is named in a note and does not stand in for `trivy`,
  and what it found still counts. A scanner that the scan lists more than once, or as done with an error or a reason for
  skipping it, counts as one that gave up. The tag message names the scanners that each category rests on. One that had nothing to scan does not count against it; one that the profile left out is listed as "not run".

Tested with `semgrep` 1.174.0, 1.187.0 and 1.189.0, `gitleaks` 8.18.4, 8.24.0 and 8.30.1, and `trivy` 0.69.1 and 0.77.0. `gitleaks`
8.16.4 and 8.19.0 do not run with the gate's options.

Known limits: files with a NUL byte, UTF-16 text, commit and tag messages, and tags that point to a file or folder instead
of a commit are not searched for secrets. `trivy` leaves development packages out, which is listed (or that it is unknown, when
`trivy` does not say so), and does not mention lines of `requirements.txt` without an exact version. The logic of shell
scripts is not checked. Findings below HIGH do not refuse a release, apart from secrets and findings whose severity nothing states.

The suppressions found in the commit are listed in a note and in
`checks.suppressions`. Code Hardener's scanners run elsewhere and may honour them, so its scan
counts for a category only when every suppression of that category (`suppression:<path>` or
`suppression:<path>:<line>`) is listed as an exception; otherwise the local scanner runs for it.
Code Hardener findings of every status count: `ignored`, `false_positive`, `deferred` and `fixed`
are dispositions kept outside the tracked config, so only an exception waives one. A finding
without an id refuses, and one without a severity counts as CRITICAL. A review-budget open item is
closed only when its gate's findings history marks it resolved, which is what the review budget
writes; any status other than `open` or `blocks_run` is refused. Code Hardener's findings are read
5000 per page (its maximum). Its API has no stable order, so with more findings than that, rows can
move between pages; the pages then do not add up and the gate refuses until a re-run reads them
consistently.

The empty `HOME` means tools find none of the operator's per-user state. rustup's `cargo` needs
`RUSTUP_HOME` and `CARGO_HOME` exported (both are passed through), as Go needs `GOPATH`,
`GOMODCACHE` and `GOCACHE` for its caches (`GOPROXY` and `GOPRIVATE` are not passed). A semgrep
login is not visible, so Pro rules are not used: `CONDUCTOR_RC_SEMGREP_CONFIG` (default
`p/default`) names the rules that run. trivy keeps its database in `$XDG_CACHE_HOME/trivy` or
`~/.cache/trivy` of the operator, through `--cache-dir`. Tests that need the working tree's own
`.git` metadata get the fresh checkout's, which is a detached worktree of the commit.

**Threat model.** In scope: what is committed (the gate tests and scans exactly the tagged
commit's bytes and refuses on its findings, its suppressions included), agent mistakes (stray,
ignored or uncommitted files, edits hidden by index flags, whatever the operator's `.venv/`,
`venv/` or `node_modules/` hold: the dependencies are installed fresh from the committed lockfile,
and the import-origin check refuses a project module that resolves elsewhere), environment leakage
(inherited variables, `HOME` config, user site-packages) and scanner suppressions. The lifecycle
scripts an install runs are committed content, as is a `test_command` that reaches an
environment indirectly (a `sh -c` string that builds the path, quotes it apart, encodes it or goes
through a symlink): it needs the operator's absolute path committed, and only the literal path is checked. Out of scope: the operator's own wrapper scripts that start an environment's interpreter (pyenv- or asdf-style shims named in `extra_tools`), which are not detected (real binaries inside a virtualenv, conda or pipx environment are refused); system-wide package-manager config (Yarn 1's `/etc/yarnrc`, npm's built-in `npmrc` in its install directory); and a person who can edit `.git/config`,
the refs, the base interpreter's site-packages or the package managers' cache directory locally,
who can run `git tag` directly anyway. The cheap mitigations that still apply to them are the
replace-ref, graft and filter-driver refusals, `GIT_NO_REPLACE_OBJECTS=1`, the raw-object
checkout, the integrity checks of npm and pip, the import-origin check and the
recheck after the run.

On success it writes SLSA v1 provenance for the commit, the build inputs and every artifact
digest to `compliance-evidence/attestations/<tag>.intoto.jsonl`. It writes the evidence and an
`rc-manifest.json` of their digests to `.conductor/rc/<tag>/`. The level reached is **SLSA Build
L1**: Build L2 needs provenance signed by a hosted build platform, so the gate does not claim it.
`/conduct rc` runs the same gate on demand. Rules and the remediation loop are in
[`commands/conduct.md`](commands/conduct.md), "Release Candidate Gate". Optional per-project
settings (`test_command`, `coverage_report`, `min_coverage`, `api`, `build_command`, `artifacts`, `extra_tools`)
go in `.conductor/rc-gate.json`.

## Hookify Enforcement (operator-authored, not shipped)

This repository ships **no** hookify rules, and nothing in the plugin depends on them. If you run the external hookify plugin, you can write your own `.claude/hookify.*.local.md` rules to tighten conductor-protocol compliance. Rules worth writing:

- `conductor-prompt-detection` — flag conductor-protocol prompts in user messages
- `require-conductor-state` — block writes to `agents/`, `skills/`, `hooks/`, `schemas/` unless an active `conductor-state.json` exists
- `enforce-phase-sequence` — block implementation writes until BRD extraction + spec alignment + correct phase
- `require-gemini-validation` — block the `Stop` event until every agent dispatch has a corresponding Gemini validation
- `verify-before-claiming-done` — block `Stop` until verification evidence is shown

Such rules need the hookify plugin; disable them per rule via `/hookify configure`.

## Schema (`schemas/conductor-state.schema.json`)

Covers:

- Tier classification + signals + override tracking
- PRD intake: the PRD path, SHA-256 and template a `--prd` workflow started from (`prd_intake`)
- Approved versions: the paths and hashes of the approved PRD and design a workflow was started from, when they were given (`approved_sources`)
- NHI (Non-Human Identity) registry — every agent dispatch tracked with spawn/terminate times, parent lineage, tool usage, token consumption
- Handoff history — source/target/expected/received deliverables/checkpoint IDs/rollback status
- Gemini validations — verdicts, completion %, per-finding RESOLVED/UNRESOLVED/REGRESSED status, attempt counts, aggregate stats
- Verification gates — the 15 gates of `schemas/gate-contract.json` (11 under `verification_status`, plus `spec_alignment`, `builder_readback`, `hardening` and `adversarialReview`), with pass/fail/pending/advisory/skipped states
- Audit sink — external SIEM destination + emit count
- Secrets policy — vault enforcement, allowed credential sources, violation count
- Cost tracking — kept so that older state files stay valid; the conductor writes no token or money figures here since 1.8.0 (`token-budget.py report` counts them)
- Intent block — objectives, trade-offs, delegation_boundaries, hard_limits, prohibited_behaviors
- Recovery state (PRD 12) — last_recovery, MTTR per category, health snapshot, recovery_history
- Event routing (PRD 13) — events emitted/routed/failed, DLQ count, throughput by category
- Outcome metrics (PRD 15) — task completion rate, TTR, first-pass success rate, rework, cost per outcome, quality trend, recovery rate, context efficiency
- Predictive scaling (PRD 16) — session prediction, cost forecast, model routing override, routing log
- Agent gateway (PRD 17) — active jobs, total external invocations, rate limit hits
- Circuit breaker — state, failure count, opens_at threshold
- Governance — manifest_id/version/hash, trust_level, session_classification, audit_session_id, autonomy depth

## PRD Coverage

This plugin implements or integrates with 16 of the 17 BulletproofSoftware PRDs, the product requirement documents the suite was built from (they are not published; PRD 9 is not part of this release):

| # | PRD | Conductor responsibility |
|---|-----|--------------------------|
| 1 | Plugin Ecosystem | Reference implementation |
| 2 | **Multi-Agent Orchestration** | **Owner** — see `agents/conductor.md` |
| 3 | Context Management | `context-management` skill |
| 4 | Persistent Vector Memory | Sister plugin (bulletproof-memory) — conductor uses it |
| 5 | Agent Governance | Sister plugin (governance-plugin) — `governance` schema block integrates |
| 6 | Memory Dashboard | External — schema supports event emission |
| 7 | Markdown for Agents | External |
| 8 | Code Assurance Platform | Integrated via `/conduct` Code Hardener phase |
| 9 | Agentic Data Plane | Not part of this release |
| 10 | Agent Economics | `cost_tracking` schema field |
| 11 | Runtime Security | Integrated via `audit_sink` (prohibited-behavior detection is not implemented; its event is reserved) |
| 12 | Self-Healing Workflows | `conductor-kernel:recovery-engine` + `self-healing` skill |
| 13 | Event-Driven Automation | `conductor-kernel:event-router` + `event-automation` skill |
| 14 | Process Knowledge Base | `process-knowledge` skill (YAML-direct interface); the MCP server ships separately as [bulletproof-process-knowledge-mcp](https://github.com/BulletproofSoftwareAI/bulletproof-process-knowledge-mcp) |
| 15 | Outcome Measurement | `conductor-kernel:outcome-collector` + `outcome-measurement` skill |
| 16 | Predictive Scaling | `conductor-kernel:prediction-engine` + `predictive-scaling` skill |
| 17 | A2A Interoperability | `conductor-agent-gateway` + `agent-interop` skill |

## Compliance Frameworks Supported

The conductor-kernel `ciso` agent (`conductor-kernel:ciso`) maps controls to:

- **NIST SSDF** (SP 800-218 v1.1/1.2) — full PO/PS/PW/RV practice areas
- **OWASP Top 10 2025** — Web, API, and LLM versions
- **CISA SBOM Requirements** — supply chain
- **SOC 2** Type II, **ISO/IEC 27001:2022**, **ISO/IEC 42001** (AI management)
- **GDPR, HIPAA, PCI-DSS, FedRAMP** (when configured via `project_characteristics.compliance_requirements`)
- **SLSA Levels 1–4** — via `conductor-kernel:supply-chain-security`
- **EU AI Act** — via governance plugin integration
- **Zero Trust Architecture** — default-deny, continuous verification
- **PQC readiness** — Cryptographic Bill of Materials (C-BOM) generation

## Validation

Run `tests/validate-plugin.sh` to verify locally before commits:

- `shellcheck` on every hook
- JSON Schema Draft 2020-12 validity + state-against-schema validation
- Agent frontmatter completeness (name + description + model)
- Agent registry consistency — always reports SKIP in this repo: the agent registry lives in conductor-kernel
- Skill reference file existence — always reports SKIP in this repo: conductor-dev ships no `skills/`
- Hook runtime smoke tests, including `tests/test-hook-injection.sh` (a quote-bearing directory name holding a real `conductor-state.json`)
- Secrets scan (gitleaks)
- Hermes E1–E6 hook regression tests (`tests/test-hermes-hooks.sh`)
- Plugin manifest sanity
- Unit suites: quoted-secret redaction, the Code Hardener preflight and API-key requests, the agy wrapper, and the agent `tools:` gate

CI (`.github/workflows/validate.yml`) does not run `validate-plugin.sh` itself. Its jobs are per-check equivalents: shellcheck, schema validity, agent frontmatter, the agent `tools:` gate, gitleaks, hook runtime tests (block/allow, injection, audit-send retry), the agy wrapper and preflight suites, the release candidate gate suite, and the gate-contract suite.

## Architecture

```
.claude-plugin/
  plugin.json                Plugin manifest: version (single source) + dependency on conductor-kernel ^0.7.2
  marketplace.json           Marketplace entry (version must match)
plugin.json                  Loader-ignored descriptor: repo-root marker for the copy checkers + optional services
commands/
  conduct.md                 /conduct slash command (BEGIN_CANONICAL block duplicates conductor-kernel/lib/dispatcher-core.md verbatim)
agents/                      19 agent definitions (18 agents + dispatcher) (.md with YAML frontmatter)
hooks/
  hooks.json                 Hook trigger manifest
  scripts/
    session-start.sh         SessionStart hook
    ask-guard.sh             PreToolUse hook (AskUserQuestion): no questions in an unattended workflow
    post-state-write.sh      PostToolUse hook (validate + enforce phase gates)
    change-tracker.sh        PostToolUse hook (Write/Edit/NotebookEdit): append-only change log
    memory-note.sh           Live Notes editor (add/replace/remove)
    lib/                     Shared helpers (state-utils.sh, memory-helpers.sh, change-tracker-helpers.sh, audit_emitter.py)
schemas/
  conductor-state.schema.json    Legacy v2.0 schema (kernel v3.0 schema lives in conductor-kernel/schemas/)
domains/dev/
  tracker.yaml               Records the BRD tracker path convention (no code reads it)
agent-cards/                 10 dev-agent JSON identity manifests (agent_id: conductor-dev:<name>, e.g. conductor-dev:conductor-qa)
scripts/                     prd-intake.py (also the UserPromptSubmit hook), rc-gate.py (release candidate gate), run-mode.sh, intent-intake.py, Code Hardener and hardening-loop helpers, gemini-review.sh (agy wrapper), verify-agent-tools.sh, ingest helpers, maintainer copy/gate-contract checkers
workflows/                   hardening-loop.js, adversarial-review.js (Workflow-tool scripts)
templates/                   Compliance-overview template and scaffolder
tests/
  validate-plugin.sh         Local CI mirror
.github/workflows/
  validate.yml               CI: shellcheck, schema, agent frontmatter + tools gate, secrets, hook tests, release candidate gate, agy wrapper, gate contract
docs/                        Operator guides (install, use, administration, configuration, unattended runs, audit sink, SBOM, agent tools) and the security scan
```

## Place in the Bulletproof suite

[bulletproofsoftware](https://github.com/BulletproofSoftwareAI/bulletproofsoftware) runs
the Bulletproof tools as one Docker Compose stack.
[Bulletproof suite v1.1.0](https://github.com/BulletproofSoftwareAI/bulletproofsoftware/releases/tag/v1.1.0)
records:

- **Pinned release.** `components.lock` pins this repo at tag `conductor-dev--v1.13.0`, commit
  `45104c21fbb8c1606e24b6912c9b67a22cd676da`, for the `workspace` image.
- **What goes into the image.** `build/components/conductor-dev.files` lists the paths copied in:
  the plugin as Claude Code loads it, with its README, `CLAUDE.md`, changelog, `SECURITY.md`,
  licence files and the documents in `docs/`. `tests/`, `media/`, `docs/media/` and
  `.github/` are left out.
- **How it is installed there.** In the workspace container, `bp-claude-plugins` installs
  the seven suite plugins from the image's own `bulletproof` marketplace, with no network,
  `conductor-kernel` first because conductor-dev depends on it. The managed settings allow only the
  image's two local marketplaces (`strictKnownMarketplaces`): `bulletproof`, and
  `bulletproof-policy`, which supplies the managed `recheck` plugin.

The install steps above are for using conductor-dev on its own, outside the suite.

## Optional integrations

Two external tools sharpen the workflow. Neither is bundled, and the plugin
states plainly when one is missing rather than pretending the gate ran.

### `agy` (Gemini)

Used for the Gemini side of the adversarial review (and, through
conductor-kernel's `gemini-validator`, to validate agent output after a
dispatch). `agy` is the CLI formerly published as `gemini`.

**The validation works without `agy`.** Where it is not installed, a separate
Claude process validates with your existing Claude sign-in, and the report says
"same model family as the builder". If `agy` is installed but fails, that is an
ERROR; start Claude Code with `CONDUCTOR_VALIDATOR=claude` to choose the Claude
reviewer. See conductor-kernel's `docs/ADMINISTRATOR.md`.

**The adversarial-review Gemini leg is off by default.** Its prompt is the diff
under review, which is untrusted repository content, so it runs only when you
opt in:

```bash
export CONDUCTOR_AGY_REVIEW=1   # or put it in the env block of .claude/settings.json
```

Even then conductor-dev never passes `--dangerously-skip-permissions`. Every
call goes through `scripts/gemini-review.sh`, which runs agy in plain headless
print mode (agy auto-denies any tool that needs a permission), leads the prompt
with a no-tools instruction and disables slash-command expansion. Its first
output line is `GEMINI-STATUS: RAN | SKIPPED | UNAVAILABLE | ERROR`. Only `RAN`
is a Gemini review; `SKIPPED` (not opted in), `UNAVAILABLE` (no agy binary; set
`AGY_BIN`) and `ERROR` are recorded as such and are never a pass. Without
Gemini, the review runs with Claude alone and a second, independent Claude
reviewer challenges each finding.

### Code Hardener

Powers the hardening gate (scan → fix → rescan, up to 5 iterations). Code Hardener is a
separate Bulletproof product ([product page](https://bulletproofsoftware.ai/projects/codehardener.html),
[repository](https://github.com/BulletproofSoftwareAI/bulletproof-codehardener)); install it as its own
README says. A stock install runs the backend in production mode on `http://localhost:4000` and
the dashboard on `http://localhost:3001`.

| Variable | Default | Purpose |
|----------|---------|---------|
| `CODEHARDENER_URL` | `http://localhost:4000` | Base URL of the backend (the port a stock Code Hardener `docker-compose.yml` publishes). API paths hang off `/api/v1`; the health probe tries `/health`, then `/api/v1/health`. Set it when you publish the backend elsewhere. |
| `CODEHARDENER_API_KEY` | — | Code Hardener API key. When set, every request sends `Authorization: ApiKey <key>` and no `X-User-Id`. Required for a production-mode Code Hardener (the stock install). Never logged, never written into state files or reports, redacted from any output. |
| `CODEHARDENER_USER` | `dev@codehardener.local` | Fallback only, when `CODEHARDENER_API_KEY` is unset: sent as the `X-User-Id` header, with a warning. Only a development-mode Code Hardener accepts it (`CODEHARDENER_DEV_HEADER_AUTH=1` and `NODE_ENV` not `production`). |
| `CODEHARDENER_CODE_DIR` | `$HOME/Code` | Host directory Code Hardener bind-mounts at `/host-code` (its own `LOCAL_CODE_DIR`); used to map a repo's host path to the path the scanner sees. |
| `CONDUCTOR_SKIP_HARDENING` | — | Any non-empty value silences the session-start preflight. The gate override is `--allow-unavailable` (above). |

The gate is **mandatory by default** and degrades by tier when the service is
unreachable — MAJOR blocks, STANDARD blocks with an explicit override, MINOR
records `hardening.status = "skipped_unavailable"` and continues. The full
rules live in [`commands/conduct.md`](commands/conduct.md).

Fix agents get only files inside the target repository and outside its `.git` directories. That check protects
against file names from the scanned repository, not against something that changes the folder at the same
time: the agents run with your own user rights. `CODEHARDENER_URL` may have only a scheme, host, port and
path; any other value is refused and not printed. In `/conduct workflow hardening`, the scan's status, score
and findings reach the script through an agent's answer, because a workflow script cannot run commands; the
script checks their form and that every open finding is accounted for, but cannot prove that they were copied
correctly.

#### What the hardening loop lets through

`scripts/hardening-verdict.py` decides, for both loops and for the release gate. No agent decides, and the score is
shown but is no pass mark. The rule covers findings of critical, high, medium or unknown severity:

| Finding | Build | Release |
|---------|-------|---------|
| In a file of the project | stops until fixed, or excepted with a stated name and reason | the same |
| From `deepeval`, `keploy`, `threatmodel`, `typos` or `selenium-gen`, which often raise false alarms | stops until fixed or a reason is written down; an agent may propose it | stops until the reason is committed with a stated name |
| About the whole repository, without a file | goes on | stops until fixed, or excepted with a stated name and reason |

A scan that failed, whose scanners all failed, that is of other code or whose findings do not add up to the stated
total is never a pass, and it ends an older pass. The loop needs a git repository, because a scan is tied to a commit
(it always did). An uncommitted file of the project is no pass either, and is named; only the run's own records may
differ. The release gate counts a recorded pass only for exactly the commit it tags, with the same rule.

A secret always needs an exception of its own, whichever scanner names it. For a scanner that does not only look for
secrets, the script goes by the finding's CWE and words, so an unusual wording can be missed.

A file that an index flag or `.git/info/exclude` hides from `git status` counts as uncommitted. Not checked are files
that the project's `.gitignore` or only your own exclude file names, and those in `.conductor/rc/<tag>/artifacts/`, where the
gate copies the build's artifacts.

The release is refused when a scan failed, had no result or left something open, whatever was overridden later. When none took place, because Code Hardener was not there or
you overrode the gate, a STANDARD or MAJOR release is refused until that decision is recorded, with name and reason, for exactly this version. Run this in a terminal, answer the two
questions (your name, and why no scan takes place) and commit `.conductor/rc-gate.json`:

```bash
python3 <plugin>/scripts/hardening-verdict.py confirm <project> --no-scan <X.Y.Z>
```

It writes one entry, `"no_scan": {"version": "X.Y.Z", "reason": "...", "confirmed_by": "<name>"}`, which holds for every candidate of that version and for no other
version. The tag message, `rc-manifest.json`, the gate's output, the proof dossier's list of gaps and the compliance pre-fill then say that no Code Hardener scan
took place, who skipped it and why. The entry waives no finding: `semgrep`, `gitleaks` and `trivy` still run. For TRIVIAL and MINOR, and without a Conductor run, no entry is
needed; the notes and the tag message say that no scan took place.

One reason covers all findings of one scanner, rule and severity, as they were in that scan. One more finding, or one in
another file, on another line or with other code, needs a new reason. That can also happen when an edit above only moved
the line: the gate then asks again instead of guessing. Reasons are in the project's `.conductor/rc-gate.json`: `proposed_exceptions` from an
agent, `exceptions` with a name and a reason, and only once they are committed. The gate checks the entry, not who wrote it. To confirm the proposed ones, run this in a terminal and commit that file:

```bash
python3 <plugin>/scripts/hardening-verdict.py confirm <project>
```

Both forms of `confirm` refuse to run without a terminal and record the name you type. A name in a file is a statement and no proof of a person: a program can open a
terminal of its own, or write the file directly. So look at the file's history before a release. Likewise, whoever replaces the `hardening` block of the state file by hand hides an earlier scan from the gate; if the state file is committed, the git history still shows it.

The rules about a verdict for every validated step and about a release without a scan have the same limit. The gate takes the level of the run (`tier`) and the list of its validations from the state file as it stands.
Lowering the level to MINOR turns both rules off, emptying the list turns the first one off, and a state file that git ignores and that was deleted can leave no trace of the
run. So whoever can edit the project's files can get around these rules. They guard against forgetting, not against intent.

When a run stopped here, `/conduct resume` first judges the recorded scan again. If the code did not change, it says at
once what is missing, without an agent or a new scan.

A scan counts only when Code Hardener gives it a quality level other than `unknown`. The loops do not check the
result of each scanner: a scan in which one scanner did nothing, or Code Hardener could not list the files, can
still have a normal level.

#### The API key the hardening gate needs

Every Code Hardener request the conductor makes goes through
[`scripts/codehardener-curl.sh`](scripts/codehardener-curl.sh). These are the routes it calls and
the permission each needs (Code Hardener `backend/src/middleware/api-key-permissions.ts`). An API key
can reach every one of them; a key without the listed permission gets `403`.

| Route | Used for | Permission |
|-------|----------|------------|
| `GET /api/v1/projects` | find the project by name and repository | `projects:read` |
| `POST /api/v1/projects` | create it when missing | `projects:write` |
| `POST /api/v1/scans` | start a scan | `scans:write` |
| `GET /api/v1/scans/:id` | poll the scan | `scans:read` |
| `GET /api/v1/scans/:id/findings` | list open findings | `findings:read` |
| `POST /api/v1/reports` | generate the final report | `reports:write` |
| `GET /api/v1/reports/:id/download` | download it | `reports:read` |
| `GET /health` (fallback `/api/v1/health`) | reachability probe | none (no credential is sent) |

So create the key with exactly: `projects:read`, `projects:write`, `scans:read`, `scans:write`,
`findings:read`, `reports:read`, `reports:write`. The key acts as the user who created it, so that
user needs scan quota (`POST /api/v1/scans` is limited by the user's plan). A key can never manage
keys, so create it while signed in, in either of two ways:

- **Dashboard:** open `http://localhost:3001` (a stock install), sign in, go to
  **Settings → API Keys**, click **Create New Key**, name it (e.g. `conductor-dev`), tick the seven
  permissions above, and create it. The full key is shown once; copy it then.
- **API:** sign in for a session token, then create the key with it:

  ```bash
  CH=http://localhost:4000
  read -r -p 'Code Hardener email: ' CH_EMAIL
  read -r -s -p 'Code Hardener password: ' CH_PW; echo
  TOKEN=$(jq -n --arg e "$CH_EMAIL" --arg p "$CH_PW" '{email: $e, password: $p}' \
    | curl -sS -X POST "$CH/api/v1/auth/login" -H 'Content-Type: application/json' --data-binary @- \
    | jq -r '.data.tokens.accessToken')
  unset CH_PW
  curl -sS -X POST "$CH/api/v1/api-keys" \
    -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
    -d '{"name":"conductor-dev","permissions":["projects:read","projects:write","scans:read","scans:write","findings:read","reports:read","reports:write"]}' \
    | jq -r '.data.key'
  ```

  The last command prints the key once (`data.key`); Code Hardener stores only its hash.

Then set the two variables where Claude Code can see them (your shell profile, a secret manager
that exports them, or the `env` block of `~/.claude/settings.json`, which is a plain-text file):

```bash
export CODEHARDENER_URL=http://localhost:4000
export CODEHARDENER_API_KEY='<the key>'
```

With the key unset the conductor falls back to `X-User-Id: $CODEHARDENER_USER` and warns (at
session start and on every request) that only a development-mode Code Hardener accepts it.

### Other environment variables

| Variable | Default | Purpose |
|----------|---------|---------|
| `CONDUCTOR_KERNEL_ROOT` | — | Absolute path to the installed `conductor-kernel` plugin directory. Required by `/conduct refresh-skill-index`, `skill publish`, `promote-skill` and `promote-skill-patch` and by the code-mode dispatch path, which run kernel scripts from `$CONDUCTOR_KERNEL_ROOT/scripts/`; they stop with an error naming the variable when it is unset. |
| `CONDUCTOR_RC_SIGNING_KEY` | — | Path to an Ed25519 or ECDSA private key (PEM). When set, the release-candidate gate signs its provenance with it and publishes the public half beside the evidence; a key it cannot use refuses the tag. `CONDUCTOR_RC_SIGNING_KEY_PASSPHRASE` unlocks an encrypted key. Unset means unsigned provenance. |
| `BPC_BIN` | `bpc` on `PATH` | The `bpc` executable the release-candidate gate runs for the compliance report, and `scripts/build-dossier.py` for the proof dossier. |
| `BPC_DOSSIER_KEY`, `BPC_DOSSIER_PUBLIC_KEY` | — | The Ed25519 key file that `scripts/build-dossier.py` signs the proof dossier with, and its public key, both from `bpc dossier keygen`. Unset means a dossier marked UNSIGNED. A dossier needs a release tagged by a gate that records its test results, runs and state in the manifest; an older or refused release gets none. Build it in the folder in which the release was made and keep `.conductor/rc/<tag>/` and `.conductor/runs/`: the second is usually not in git, so a fresh clone is not enough. See [docs/BUILD-DOSSIER.md](docs/BUILD-DOSSIER.md). |
| `CONDUCTOR_RC_SEMGREP_CONFIG` | `p/default` | The semgrep ruleset the release-candidate gate's SAST scan uses when Code Hardener does not cover SAST. |
| `CONDUCTOR_RC_TEST_TIMEOUT`, `CONDUCTOR_RC_SCAN_TIMEOUT`, `CONDUCTOR_RC_BUILD_TIMEOUT`, `CONDUCTOR_RC_BPC_TIMEOUT` | 1800, 1800, 1800, 900 s | Time limits for the gate's test run, each scanner, the optional build and `bpc report`, in whole seconds. Any other value refuses the tag under `config`. |
| `CONDUCTOR_RC_SEMGREP_RULE_TIMEOUT` | 600 s | How long `semgrep` may take for one rule in one file, in whole seconds from 1 to 9999999; any other value, 0 included, refuses the tag under `config`. A rule that takes longer refuses the release. The whole scan stays within `CONDUCTOR_RC_SCAN_TIMEOUT`. |
| `MEMORY_FILE` | `~/.claude/memory/MEMORY.md` | File the `memory_note` hook edits. Must already exist with the Live Notes markers. |
| `CONDUCTOR_DOC_SYNC_HOOK` | — | Executable invoked with a generated document path after `templates/scaffold-compliance.sh` runs. Unset means no sync. The [Bulletproof docs portal](https://github.com/BulletproofSoftwareAI/bulletproof-docs-portal#with-the-conductor) needs no hook: it reads each project's `docs/` folder directly (point its `DOCS_HOST_ROOT` at the folder your projects sit in); the bulletproofsoftware stack leaves this unset too. |

## Companion Tools

- **[conductor-kernel](https://github.com/BulletproofSoftwareAI/bulletproof-conductor-kernel)** — required dependency (0.7.2 or a later 0.7.x). Supplies orchestration primitives, 19 kernel agents, and 14 skills.
- **[BPS.ai Dashboard](https://github.com/BulletproofSoftwareAI/bulletproofsoftware)** (in the Bulletproof suite): its "Current project" panel shows the run in the suite's workspace from its `conductor-state.json` (milestones, current step, task counts, gates, last update), and its Project page adds the open decisions. Outside the suite, read `conductor-state.json` directly: it is plain JSON (kernel skill `dashboard-integration`).
- **[bulletproof-memory](https://github.com/BulletproofSoftwareAI/bulletproof-memory)** — self-hosted, Qdrant-backed memory MCP server used by `conductor-kernel:retrospective` and by the dev agents that list `memory_recall` / `memory_store` in their `tools:`. Each memory tool is listed under both registration names, `mcp__claude-memory__*` and `mcp__bulletproof-memory__*`, so the agents can call the server whether it is registered in Claude Code as `claude-memory` or as `bulletproof-memory` (the name bulletproof-memory's own README uses). Under any other name those agents cannot call it
- **[governance-plugin](https://github.com/BulletproofSoftwareAI/bulletproof-governance-plugin)** — identity manifests, constitutional contracts, audit bus integration
- **hookify-plugin *(external)*** — needed only if you write your own `.claude/hookify.*.local.md` rules (none ship here)

## Reporting Issues / Vulnerabilities

Functional bugs: open an issue on GitHub.
Security vulnerabilities: see [`SECURITY.md`](SECURITY.md) — do not open public issues.

## License

Apache-2.0 © 2026 bulletproofsoftware-ai. See [LICENSE](LICENSE) and [NOTICE](NOTICE).
