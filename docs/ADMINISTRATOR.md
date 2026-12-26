# Administrator Guide — bulletproof-conductor-dev

This guide covers the operational surface: hooks, state-schema blocks, the audit sink, and validation. For end-user command usage see [HOW-TO-USE.md](HOW-TO-USE.md).

## Hooks (`hooks/hooks.json`)

**When a hook's script is gone** (a plugin update removed the running version in the middle of a session), the hook blocks nothing and prints what was not checked, with the script's name. Restart Claude Code before you go on.

### `SessionStart` → `session-start.sh`
Detects an active `conductor-state.json` and writes a status summary to `conductor-last-status.txt` for `/conduct status` to display. Silent when no workflow is active. For STANDARD/MAJOR workflows it also runs the Code Hardener preflight. 10-second timeout.

### `UserPromptSubmit` → `scripts/prd-intake.py hook`
Acts only on a prompt of the form `/conductor-dev:conduct new --prd <path> ...` (or `/conduct new --prd ...`); every other prompt exits 0 with no output. It checks the PRD inside the session's working directory against `schemas/prd-v1.sections.json`. A failing or refused PRD exits 2 with the `PRD-*` lines on stderr, which blocks the prompt before any model turn. A passing PRD exits 0 and prints its result and `prd_intake` JSON, which Claude Code adds to the context. If the checker raises an error on a `--prd` prompt, the hook still blocks (`PRD-INTERNAL-ERROR`). The hook cannot block when it does not run at all: `python3` missing (exit 127) or the 15-second timeout are non-blocking hook errors in Claude Code. In that case the `PRD-CHECK PASS` line is absent from the context, and `commands/conduct.md` makes the conductor run the check itself and stop on anything but PASS. The parser runs in linear time, and the PRD is capped at 4 MiB and 50,000 lines. Every crafted input tried at those limits finished in under 0.6 s on Python 3.9; the slowest was 49,990 table rows at about 0.5 s. The 15-second timeout is not reached. A hook input that is not valid JSON but mentions `--prd` is refused rather than passed. The `--unattended` and `--interactive` words are removed from the prompt before it is matched, as `commands/conduct.md` does, so `/conduct --unattended new --prd <path>` is checked too. A missing or empty Section 3.6 (`3.6`, `3.6.1`–`3.6.4`) never fails the check or blocks the prompt, in either run mode (`scripts/run-mode.sh`, given that word; interactive if the script cannot run): each part gets a `PRD-INTENT-MISSING` warning line. In an unattended run it is also listed on `PRD-INTENT-TO-DERIVE` lines and in `prd_intake.intent_to_derive`, and the conductor derives it at Phase 1 step 4b; in an interactive run it is listed in `prd_intake.intent_to_ask`, and the operator is asked for it at step 4b ([UNATTENDED.md](UNATTENDED.md)). Requires `python3` (standard library only). Two more forms are checked: `new --design <path> ...`, and `resume` when the state names approved versions. A `/conduct` prompt with one of their options in the wrong place is blocked ([APPROVED-SOURCES.md](APPROVED-SOURCES.md)).

### `PreToolUse` (matcher `AskUserQuestion`) → `ask-guard.sh`
Refuses AskUserQuestion in an unattended conductor workflow, and only when a `conductor-state.json` exists at or above the working directory (so `CONDUCTOR_UNATTENDED=1` never blocks questions in unrelated sessions). Inside a workflow it refuses when `scripts/run-mode.sh` reads an unattended environment (`CONDUCTOR_UNATTENDED=1`, `CLAUDE_CODE_SESSION_ATTENDED=0`, or `claude -p`), or when the state records `--unattended` given in this session (`run_mode.source` `flag --unattended` and `run_mode.session_id` equal to the hook payload's `session_id`). A state written by a headless run never blocks a question in an interactive session; `CONDUCTOR_UNATTENDED=0` always lets questions through, and so does `--interactive` given in this session (`run_mode.source` `flag --interactive` with the payload's `session_id`), whatever the environment says. The deny reason sends the agent to the ask-point table in [UNATTENDED.md](UNATTENDED.md). Fails open. 10-second timeout.

### `PostToolUse` (matcher `Write|Edit`) → `post-state-write.sh`
Runs on every write. When the written file is `conductor-state.json` or `workflow-state.json` it:

1. **Validates** the file against `schemas/conductor-state.schema.json` (Draft 2020-12) with `jsonschema` when installed, otherwise with a jq required-field check. Warning only: a schema failure or broken JSON does not block. A state that names a run and that other tools can read but `jq` cannot (a cut emoji, a very deep nesting) does.
2. **Enforces phase gates** — for STANDARD/MAJOR/CRITICAL tiers, reports a block if a forward phase transition occurred without every required gate satisfying `schemas/gate-contract.json`. The write has already landed (this is a PostToolUse hook): the hook prints `{"decision":"block","reason":...}` on stdout and the reason on stderr, exits 2, and keeps its phase cache at the previous phase, so every later state write re-blocks until the gates pass. MINOR/TRIVIAL get advisory warnings. Without a phase on record, a write after phase 1 is asked for the gates of STANDARD at these tiers too; write the state once in phase 1, then in its phase. A phase number outside 0 to 8 is blocked at every tier. The exceptions are `-0` and a number written as text with a sign or an exponent, such as `"-1"` or `"1e1"`: that write passes, and the hook says GATES NOT ENFORCED.
3. **Git ratcheting** — for STANDARD/MAJOR/CRITICAL tiers, reports a block on a phase transition when the state directory has uncommitted changes (the state files, `.conductor-cache/`, `.conductor-phase-not-saved`, `.conductor/change-log.jsonl` and the audit outbox fallback files `.conductor-audit-outbox.json`, `.conductor-audit-outbox.lock`, `.conductor-audit-outbox.spill-<32 hex>.json`, their `<name>.<8 chars>.tmp` temp files and `<name>.corrupt-<time>-<pid>` copies are excluded; each excluded name is compared whole, as a file, so a directory of that name or any other name with that prefix is not; a rename or copy is judged by its source as well, so moving a tracked file onto an excluded name still blocks).
4. **One run per folder** — when `conductor-state.json` and `workflow-state.json` both name a run, finished or not, every write of either is blocked until only one is left: move the state file of the finished run out of the project and commit that; when both go on, finish one first and keep the other's file outside the project until then. Without Python the hook cannot tell: it says `NOT CHECKED` and goes on. The last phase on record counts only for the run it belongs to; without one, or with another run's, a write is judged from phase 1 on. The kernel's `docs/ADMINISTRATOR.md` has the rule and its limits.
5. **Fails open on most internal hook errors** — the write then passes. The exception: when the phase cannot be saved, the hook says so and puts the empty file `.conductor-phase-not-saved` beside the state file (the next save removes it; do not commit it), and where it can neither do that nor delete the older record, it blocks the write.

Writes to any other file are ignored. This makes a skipped gate visible to the model on every state write, but it is not a hard barrier: a state file written through Bash is never gated (the matcher is `Write|Edit`). Deleting `.conductor-cache/conductor_run_phase` skips no gate by itself, but the next writes can then declare a lower tier or an earlier phase. Without `jq` no gate is checked (a warning says so), and when the hook is stopped at its time limit nothing is judged or said. The kernel's `docs/ADMINISTRATOR.md` lists the limits. 30-second timeout.

### `PostToolUse` (matcher `Write|Edit|NotebookEdit`) → `change-tracker.sh`
Appends a JSONL record to `.conductor/change-log.jsonl` (and creates `.conductor/change-log-archive/`) after every Write/Edit/NotebookEdit: file path, sha256 of the file at git HEAD (`before_sha256`) and after the edit, lines changed, trigger classification, and BRD-ref attribution; the enrichment fields are dropped past a 70 ms budget. It runs in every project you edit, with or without an active workflow, and logs every edited path. Denylisted paths (`*.env` and other CISO-001 patterns) are logged as `REDACTED:<reason>` with no hashes. 5-second timeout.

## State schema (`schemas/conductor-state.schema.json`)

A JSON Schema (Draft 2020-12) — the **product schema** every Write/Edit of `conductor-state.json` is checked against (warnings only). Notable blocks:

- **Tier classification** — tier, per-signal scores, override tracking.
- **NHI registry** — every agent dispatch tracked with spawn/terminate times, parent lineage, tool usage, token consumption.
- **Handoff history** — source/target, expected vs received deliverables, checkpoint IDs, rollback status.
- **Gemini validations** — verdicts, completion %, per-finding RESOLVED/UNRESOLVED/REGRESSED status, attempt counts, aggregate stats.
- **Verification gates** — the 15 gates of `schemas/gate-contract.json` (11 under `verification_status`, plus `spec_alignment`, `builder_readback`, `hardening` and `adversarialReview`), with `pass` / `fail` / `pending` / `advisory` / `skipped` states.
- **Audit sink** — external SIEM destination + emit count (see below).
- **Secrets policy** — vault enforcement, allowed credential sources, violation count.
- **Tokens** — an estimate before the run, a count per phase from Claude Code's own transcripts, and a cap (`--token-cap 60M`) at which the run saves its state and pauses. No amounts of money. conductor-kernel `docs/TOKEN-BUDGET.md`.
- **Run mode** — `run_mode`: interactive or unattended, the signal that decided it, every ask point an unattended run resolved on its own (`decisions`) and a hard stop (`stopped`). See [UNATTENDED.md](UNATTENDED.md).
- **Intent block** — objectives, trade-offs, delegation_boundaries, hard_limits, prohibited_behaviors; when an unattended run derived it from the PRD, also `users`, `derived: true`, `derived_from`, `derived_fields` and `sign_off_required`. Orchestrator instructions only: no hook reads `prohibited_behaviors` and there is no kill switch.
- **Recovery state** — last_recovery, MTTR per category, health snapshot, recovery_history.
- **Event routing** — events emitted/routed/failed, DLQ count, throughput by category.
- **Outcome metrics** — task completion rate, TTR, first-pass success rate, rework, cost per outcome, quality trend.
- **Predictive scaling** — session prediction, cost forecast, model-routing override, routing log.
- **Agent gateway** — active jobs, total external invocations, rate-limit hits.
- **Circuit breaker** — state, failure count, opens_at threshold.
- **Governance** — manifest_id/version/hash, trust_level, session_classification, audit_session_id, autonomy depth.

## Audit sink (external SIEM)

Conductor can emit audit events to an external SIEM (Wazuh, Splunk, syslog, file, or HTTP webhook) when `audit_sink.enabled = true` in `conductor-state.json` and the operator-owned file named by `CONDUCTOR_AUDIT_SUBSTRATE_CONFIG` (default `~/.config/conductor-kernel/audit-substrate.json`) names the destination; a destination written in `conductor-state.json` is ignored. The emitter (`hooks/scripts/lib/audit_emitter.py`) is standard-library-only and supports `syslog-udp` (the default), `syslog-tcp`, `syslog-tls`, `http`, `file` and `substrate` transports. Only `http` carries an integrity signature (HMAC-SHA256 in `X-Conductor-Signature`), and only when `auth.hmac_secret_env` is set; syslog and file records are unsigned. A failed send is retried on the next state write.

Full transport configuration, field mapping, and examples are in **[AUDIT-SINK-CONFIG.md](AUDIT-SINK-CONFIG.md)**.

## BRD tracker location

`domains/dev/tracker.yaml` records where the dev-domain requirement tracker lives:

```yaml
brd_tracker_path: "BRD-tracker.json"   # project root
default_format: "json"
```

No code reads this file: the change-tracker hook hardcodes `BRD-tracker.json` at the project root, and the kernel `brd-tracking` skill does not consult it. Changing the path here has no effect.

## Agent cards

`agent-cards/*.json` are the 10 dev-agent JSON identity manifests (`agent_id: conductor-dev:<name>`, where `<name>` is the agent's frontmatter name, e.g. `conductor-dev:conductor-qa`), written to `schemas/agent-card-schema.json` (no test or CI job validates them yet). Each declares the agent's `auth_scope`, `allowed_callers` and `data_classification_clearance`, which `conductor-agent-gateway` uses for A2A exposure.

## Compliance scaffolding (product templates)

- `templates/COMPLIANCE-OVERVIEW.md` — a reusable auditor-grade compliance-summary template the `conductor-kernel:compliance-overview` agent fills in at Phase 7 closeout.
- `templates/scaffold-compliance.sh` — bootstraps the compliance-evidence layout.
- `compliance-evidence/README.md` — describes the evidence directory structure (architecture, policies, pentest, sbom, attestations, etc.). These are scaffolds; populate per project.

## Validation and CI

Run `tests/validate-plugin.sh` locally before commits. Its registry-consistency and skill-reference checks always report SKIP here (the registry and the skills live in conductor-kernel). `.github/workflows/validate.yml` runs per-check equivalents in CI, not the script itself: shellcheck, JSON schema validity + state validation, agent frontmatter, the agent `tools:` gate, gitleaks secret scan, hook runtime tests (block/allow, injection, audit-send retry), the agy wrapper and preflight suites, the release candidate gate suite, and the gate-contract suite.

## Security posture

An independent Code Hardener standard scan of 2026-07-24 (83 files analysed) reported **0 critical / 0 high** findings and a clean gitleaks pass — see [scan/scan-report.md](scan/scan-report.md). It has not been re-run since, and it did not catch the state-write hook command-injection flaw fixed on 2026-11-04. Report vulnerabilities via [`SECURITY.md`](../SECURITY.md), not public issues.

---

Apache-2.0 © 2026 bulletproofsoftware-ai. See [LICENSE](../LICENSE) and [NOTICE](../NOTICE).
