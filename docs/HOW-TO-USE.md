# How To Use — bulletproof-conductor-dev

Everything runs through the `/conduct` slash command. The Conductor owns `conductor-state.json` in your current working directory and tracks requirements in `BRD-tracker.json` at the project root.

## Core lifecycle

```bash
# Start a new workflow — classifies the request into a tier and begins the pipeline
/conduct new Build a task management API with user authentication

# Start from a PRD file in the project; it is checked section by section first
/conduct new --prd PRD.md

# Resume after a session break (reads conductor-state.json and continues)
/conduct resume

# Status: tier, phase, step, verification-gate states, Gemini stats, cost
/conduct status

# Validate completeness before release (BRD gap check + gate review)
/conduct validate

# Release candidate gate: tag the current commit vX.Y.Z-rc.N, or list what is missing
/conduct rc

# Reset — deletes conductor-state.json. IRREVERSIBLE.
/conduct reset
```

If you run `/conduct` with **no arguments**, it detects whether a workflow is active: if so it prints a brief status and asks what to do; if not it asks for a project description.

## Start from a PRD

Put the PRD in the project as Markdown and name it with `--prd`:

```bash
/conduct new --prd PRD.md
/conduct new --prd docs/prd.md Build the API described in the PRD   # optional description; --prd must come right after new
```

Before anything starts, `scripts/prd-intake.py` checks the PRD against the 66 required sections of the BRD template built into `conductor-kernel:research` (listed in `schemas/prd-v1.sections.json`; print them with `python3 scripts/prd-intake.py sections`). Headings are Markdown `#` headings. Underlined (setext) headings, headings inside block quotes, and headings inside code blocks or HTML comments do not count. A section counts when a heading has the template's number and title (or the title alone, unnumbered) and has content under it. Case, punctuation, parenthetical notes such as `(MANDATORY)` and the heading level do not matter. A subsection belongs to the section whose number it extends: a deeper numbered heading that does not (`#### 3.6` right after `### 3.5`) ends the section above it, so an empty `3.5` is still reported.

If a section other than Section 3.6 is missing or empty, the command stops before any tier classification, state file or agent, and lists each one:

```
PRD-MISSING-SECTION 4.3.2 Security Requirements: add a heading `#### 4.3.2 Security Requirements` with its content
PRD-EMPTY-SECTION 7.3 UAT Plan (line 187): the heading is there but has no content
PRD-CHECK FAIL PRD.md (prd/v1): 2 of 66 required sections missing or empty (1 missing, 1 empty). Nothing was started. Fix the PRD and run the command again.
```

A section counts as empty when it holds only comments, rules, bare list markers, placeholders (`TBD`, `TODO`, `[...]`) or table rows made of them. The check is structural: it proves every section is there and says something. It does not judge whether the content is real. A PRD that still carries the template's sample rows passes it, and the requirement and critic phases are where content gets judged. The PRD must be a `.md` or `.markdown` file inside the project directory, at most 4 MiB and 50,000 lines of UTF-8 text. A path that leaves the project (`..`, an absolute path elsewhere, or a symlink that points outside) is refused, as are missing, empty, binary, PDF and Word files. Convert a PDF or Word PRD to Markdown first, for example `pandoc prd.docx -t gfm -o PRD.md`.

A passing PRD's path and SHA-256 are recorded in `conductor-state.json` as `prd_intake`, and the PRD becomes the BRD for Phase 0 and Phase 1. To accept only the version whose hash you give, and to give the run an approved design, see [APPROVED-SOURCES.md](APPROVED-SOURCES.md).

**Headless and CI.** The check is a standalone script with exit codes a pipeline can act on: `0` pass, `1` sections missing or empty, `2` input refused or bad arguments, `3` internal error. Add `--json` for a machine-readable result.

```bash
python3 scripts/prd-intake.py check --prd PRD.md --project-root . --json
```

Under `claude -p "/conductor-dev:conduct new --prd PRD.md"` the hook blocks a failing PRD before any model turn and prints the `PRD-*` lines, but `claude -p` still exits 0, so gate the pipeline on the script's exit code. A missing or empty Section 3.6 (`3.6`, `3.6.1`–`3.6.4`) never fails the check, in either mode: each part gets a `PRD-INTENT-MISSING` warning line and the script exits `0` if nothing else is missing. A `claude -p` run is unattended ([UNATTENDED.md](UNATTENDED.md)): each part is also listed on a `PRD-INTENT-TO-DERIVE` line and the conductor derives it from the rest of the PRD for sign-off. In an interactive run (the script's default, `--mode interactive`) the parts are listed in `intent_to_ask` and the conductor asks the operator for them. Pass `--mode unattended` to the script so the pipeline's JSON matches the headless run.

## What happens on `new`

1. **Tier classification** — the 5-signal weighted matrix scores the request (scope, type, risk, ambiguity, intent_sensitivity) into TRIVIAL / MINOR / STANDARD / MAJOR. Any task touching `intent.hard_limits[]` should go to STANDARD minimum (guidance to the conductor agent; no hook enforces it).
2. **State creation** — `conductor-state.json` is written and checked against `schemas/conductor-state.schema.json` (a failure is reported as a warning).
3. **Pipeline execution** — the tier-appropriate phase pipeline runs. Dev agents (`conductor-dev:<name>`) do the work; kernel agents (`conductor-kernel:critic`, `:ciso`, `:gemini-validator`, `:completeness-validator`, …) validate it. For STANDARD/MAJOR, a phase transition written with Write/Edit is reported as a block by the PostToolUse hook unless the required verification gates pass. The write itself lands; the hook holds its phase cache, so every later state write re-blocks until the gates pass.

You do not manually drive phases — the Conductor sequences them. You can steer with free-text directives (see "Steering" below).

## Deterministic workflow sub-phases

```bash
# Code Hardener scan → fix → rescan loop (≤5 iterations)
/conduct workflow hardening

# Claude independent review + debate (≤5 rounds); the Gemini (agy) leg joins only with CONDUCTOR_AGY_REVIEW=1
/conduct workflow adversarial
```

These run as sandboxed `Workflow`-tool scripts that return validated JSON. The Conductor persists results into `conductor-state.json` (`hardening.scanHistory`, `adversarialReview`) and dispatches fix agents for any `mustFix` items.

## Agent lifecycle controls

```bash
# List every NHI (dispatched agent) with status
/conduct agent-status

# Suspend / un-suspend a specific agent by name
/conduct agent-suspend conductor-builder
/conduct agent-unsuspend conductor-builder
```

## Skill pipeline (Hermes E1/E2/E5)

These four subcommands run conductor-kernel scripts from `$CONDUCTOR_KERNEL_ROOT/scripts/`, so set `CONDUCTOR_KERNEL_ROOT` to the installed conductor-kernel plugin directory first ([CONFIGURATION.md](CONFIGURATION.md)).

```bash
# Rebuild the aggregated skill index on demand
/conduct refresh-skill-index

# Validate a skill against the agentskills.io open spec and bundle it
/conduct skill publish <slug>

# Review + promote an agent-drafted skill (asks for APPROVE or REJECT at a terminal)
/conduct promote-skill <slug>

# Apply a skill self-improvement patch (asks the same question)
/conduct promote-skill-patch <patch_path>
```

`promote-skill` and `promote-skill-patch` never auto-promote — they ask for **APPROVE** or **REJECT** at a terminal (a program can imitate one, so the answer is not proof of who typed it), and prompt-injection sanitization is fail-closed.

## Steering an active workflow

Any other free text is treated as a directive for the current workflow, for example:

```bash
/conduct override tier to MAJOR
/conduct add requirement REQ-050 rate-limit the login endpoint
```

## Reading the audit trail

- **`conductor-state.json`** — the live workflow record: tier, phase, gates, NHI registry, handoff history, validation verdicts with the reviewer's name, cost, intent block.
- **`BRD-tracker.json`** — every requirement from extraction through completion.
- **`.conductor/change-log.jsonl`** — append-only JSONL of every Write/Edit/NotebookEdit (path, sha256 at git HEAD and after the edit, lines changed, trigger classification, BRD-ref), written by the `change-tracker` hook with secret redaction. The hook runs in every project you edit, with or without an active workflow.

## Optional hookify enforcement

No hookify rules ship with this plugin. If you use the external hookify plugin you can write your own `.claude/hookify.*.local.md` rules to harden protocol compliance (for example: require an active state file for agent/schema writes, enforce phase sequence, require Gemini validation before `Stop`, require verification evidence before claiming done). See the README's Hookify section.

---

Apache-2.0 © 2026 bulletproofsoftware-ai. See [LICENSE](../LICENSE) and [NOTICE](../NOTICE).
