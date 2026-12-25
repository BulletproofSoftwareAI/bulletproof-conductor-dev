# Briefing Document: bulletproof-conductor-dev v1.2.10

Note: This document describes bulletproof-conductor-dev 1.2.10 in Bulletproof suite v1.0.0, released 2026-11-28, public at github.com/BulletproofSoftwareAI/bulletproof-conductor-dev, open for anyone to install.

---

## Executive Summary

**bulletproof-conductor-dev** is the software-development domain orchestrator plugin for Claude Code. Operating as part of Bulletproof suite v1.0.0 (source commit `df1b2fa`), version 1.2.10 builds upon the domain-agnostic `conductor-kernel` (version 0.2.10) to deliver a compliance-grade framework for multi-agent software engineering. The plugin enforces strict, non-advisory phase-verification gates, persistent state tracking, independent multi-model validation, and an append-only audit trail suitable for SOC 2, ISO/IEC 27001, NIST SSDF, and Zero Trust compliance.

Version 1.2.10 introduces essential security remediations, behavioral hardening, and operational protections derived from ongoing triage and release audits (specifically pull requests #4 and #5, addressing triage rows 35 and 40). Key updates include restricting the working directory of the opt-in Gemini review leg to an unwriteable directory, mandating cryptographically safe nonces (`openssl rand -hex 16`) for hardening workflows, fencing scanner findings to prevent prompt injection, withholding unsafe files containing control characters or nonce reflections, and migrating file locks to prevent process collisions.

---

## Detailed Analysis of Key Themes

### 1. What It Is & System Architecture
`bulletproof-conductor-dev` provides 18 domain-specific development agents and 1 primary dispatcher agent (`conductor.md`). It functions as the domain-specific layer of a two-plugin architecture alongside `conductor-kernel` (declared as a required dependency `^0.2.0`).

*   **Dev-Domain Responsibilities**: Supplies specialized agents for architecture, implementation, code review, quality assurance, database management, API design/documentation, DevOps, observability, and workflow integrations.
*   **Kernel Responsibilities**: All core orchestration primitives—including request tier classification, validation logic, gate contract enforcement (`schemas/gate-contract.json`), state persistence, 19 kernel agents (such as `critic`, `ciso`, `gemini-validator`, and `completeness-validator`), and 14 foundational skills—reside in `conductor-kernel`.
*   **State Persistence & Tracking**: The live workflow state is stored in `conductor-state.json` at the project root and validated against `schemas/conductor-state.schema.json`. Functional requirements are extracted and tracked across their entire lifecycle in `BRD-tracker.json`.

#### Dev-Domain Agent Distribution (18 Agents + 1 Dispatcher)

| Category | Agent Names | Primary Responsibilities |
| :--- | :--- | :--- |
| **Software Development** | `conductor-architect`, `conductor-builder`, `conductor-code-reviewer`, `conductor-refactor`, `conductor-database`, `conductor-api-design`, `conductor-api-docs`, `conductor-doc-gen`, `conductor-frontend-designer` | Technical specification, code construction, refactoring, database ORM/schema management, API specification, documentation generation, and UI component design. |
| **Quality & Operations** | `conductor-qa`, `conductor-qa-review`, `conductor-diff-reviewer`, `conductor-performance`, `conductor-observability`, `conductor-devops` | Gatekeeping, multi-model consensus testing, read-only diff reviewing, performance testing (K6/Locust), telemetry, and CI/CD/infrastructure configuration. |
| **Workflow & Interop** | `conductor-project-setup`, `conductor-n8n`, `conductor-agent-gateway` | Repository initialization, n8n workflow JSON generation, and agent-to-agent (A2A) REST/MCP gateway integration. |
| **Orchestrator** | `conductor.md` | Primary entry point and dispatcher; holds exclusive permission to spawn subagents. |

---

### 2. Core Workflow & Execution Model (How It Works)
Workflows are initiated via the `/conduct` slash command. Upon receiving a prompt, the orchestrator classifies the request using a five-signal weighted scoring matrix:

*   **Scope (0.25)**
*   **Type (0.20)**
*   **Risk (0.20)**
*   **Ambiguity (0.15)**
*   **Intent Sensitivity (0.20)**

#### Request Tier Profiles

| Tier | Score Range | Pipeline & Verification Profile |
| :--- | :--- | :--- |
| **TRIVIAL** | 1.0 – 1.5 | `analyze` -> `builder(plan-and-implement)` -> `verify`. Bypasses heavy gates. |
| **MINOR** | 1.6 – 2.3 | `analyze` -> `builder(plan = readback)` -> `spec-alignment` -> `builder(implement)` -> `ciso(advisory)` -> `critic(advisory)` -> `verify`. Advisory evaluation. |
| **STANDARD** | 2.4 – 3.2 | Full Phase 0–7 pipeline. Advisory critic gates; **blocking** PRE-RELEASE, POST-PENTEST, COMPLETENESS, supply-chain, and adversarial review gates. |
| **MAJOR** | 3.3 – 4.0 | Full Phase 0–7 pipeline. **All** critic gates blocking; Code Hardener loop mandatory to score 1000; dual-AI adversarial review required. |

---

### 3. Design, Governance, & Safety Properties

#### Programmatic Phase-Gate Enforcement
Phase enforcement is programmatic rather than advisory for STANDARD, MAJOR, and CRITICAL workflows:
*   The `PostToolUse` hook (`hooks/scripts/post-state-write.sh`) checks every `Write` or `Edit` of `conductor-state.json`, after it has landed. A state file written through `Bash` is not checked.
*   If a forward phase transition occurs without the gates that `schemas/gate-contract.json` requires for it, the hook exits with status code `2`, outputs `{"decision":"block"}` on `stdout`, and prints the specific failure reason to `stderr`.
*   The hook holds its phase cache at the prior phase, causing every subsequent state write to re-block until the missing gates pass.

#### Least-Privilege Agent Tool Grants (REQ-AIA-083)
Every agent frontmatter explicitly lists its allowed tools under the `tools:` key. Across all 19 agent files, exactly 104 tool grants are authorized:
*   **Task Grant Isolation**: Only `conductor.md` holds the `Task` tool required to dispatch subagents. All child agents are stripped of `Task`, closing privilege-escalation vectors.
*   **Read-Only Boundary**: `conductor-diff-reviewer.md` is granted strictly `Read`, `Grep`, and `Glob` to process untrusted repository diffs safely without write or execution permissions.
*   **Strict Frontmatter Validation**: Decorative or non-enforced keys such as `allowed-tools:`, `skills:`, or `memory:` are prohibited in agent files, as harness evaluation revealed these keys can trigger silent tool-grant widening.

#### Git Ratcheting
During phase transitions in STANDARD, MAJOR, and CRITICAL tiers, the hook checks git status. If uncommitted changes exist outside of authorized state paths (`conductor-state.json`, `workflow-state.json`, `.conductor-cache/`, `.conductor-phase-not-saved`, `.conductor/change-log.jsonl`, and fallback audit outbox files), the phase transition blocks. Renames and file moves (`git mv`) are evaluated against both source and destination paths to prevent staging untracked changes onto excluded paths.

#### Independent Gemini Verification
Agent self-reporting is untrusted. Following agent dispatches, the orchestrator invokes `conductor-kernel:gemini-validator` to perform secondary verification of outputs and code artifacts.

---

### 4. Installation & Requirements

#### Installation Routes
`bulletproof-conductor-dev` requires `conductor-kernel` (`^0.2.0`). Installing `conductor-dev` automatically pulls and installs `conductor-kernel`.

*   **Recommended (Umbrella Marketplace)**:
    *   `/plugin marketplace add BulletproofSoftwareAI/bulletproof-marketplace`
    *   `/plugin install conductor-dev@bulletproof`
*   **Alternative (Per-Repository Marketplace)**:
    *   `/plugin marketplace add BulletproofSoftwareAI/bulletproof-conductor-dev`
    *   `/plugin install conductor-dev@conductor-dev`

#### Prerequisites & System Dependencies
*   **Claude Code**: Required host platform.
*   **conductor-kernel**: Required (0.2.x series, pinned to 0.2.10 in 1.2.10).
*   **git**: Required for phase-boundary git ratcheting.
*   **jq & Python 3**: Recommended for hook scripts and JSON schema parsing (standard library only; `jsonschema` used if installed).
*   **agy (Gemini CLI)**: Optional. Required for dual-AI adversarial reviews (when `CONDUCTOR_AGY_REVIEW=1`) and Gemini verification legs.
*   **Code Hardener**: Optional external service (`http://localhost:4000`). Powers automated SAST/DAST scan-fix loops.

---

### 5. Command Surface & Usage Guidelines

#### Core Command Reference

| Command | Purpose & Behavior |
| :--- | :--- |
| `/conduct new <request>` | Initializes a new workflow, classifies tier, creates `conductor-state.json`, and launches execution pipeline. |
| `/conduct resume` | Resumes an active workflow from `conductor-state.json` following a session break. |
| `/conduct status` | Displays active tier, phase, step, gate fulfillment states, Gemini statistics, and accumulated costs. |
| `/conduct validate` | Evaluates requirement completeness against `BRD-tracker.json` prior to release. |
| `/conduct reset` | Irreversibly deletes `conductor-state.json` to reset workflow context. |
| `/conduct workflow hardening` | Triggers deterministic Code Hardener scan-fix-rescan loop (`workflows/hardening-loop.js`, max 5 iterations). |
| `/conduct workflow adversarial` | Launches parallel Claude + Gemini adversarial review debate (`workflows/adversarial-review.js`, max 5 rounds). |

#### Skill Promotion & Management Subcommands
*Requires `CONDUCTOR_KERNEL_ROOT` to be set to the installed kernel directory:*
*   `/conduct refresh-skill-index`: Rebuilds aggregated skill catalog at `~/.claude/skill-index.json`.
*   `/conduct skill publish <slug>`: Validates skill structure against agentskills.io specifications and packages a release archive.
*   `/conduct promote-skill <slug>`: Promotes agent-drafted skills from `~/.claude/skills/_proposed/`. Requires explicit interactive `APPROVE` / `REJECT` operator input.
*   `/conduct promote-skill-patch <patch_path>`: Applies self-improvement patches from `~/.claude/skills/_patches/` under the same operator gate.

---

### 6. Operational Configuration & Administration

#### Key Environment Variables

| Variable | Default Value | Operational Purpose |
| :--- | :--- | :--- |
| `CODEHARDENER_URL` | `http://localhost:4000` | API base endpoint for Code Hardener security analysis service. |
| `CODEHARDENER_API_KEY` | Unset | Code Hardener API key, sent as `Authorization: ApiKey <key>`; required for a production-mode Code Hardener. |
| `CODEHARDENER_USER` | `dev@codehardener.local` | Fallback identity sent via `X-User-Id` header when no API key is set (development-mode Code Hardener only). |
| `CODEHARDENER_CODE_DIR` | `$HOME/Code` | Local path mapped to container mount `/host-code` for static analysis. |
| `CONDUCTOR_SKIP_HARDENING` | Unset | Silences advisory SessionStart preflight warnings when Code Hardener is offline. |
| `CONDUCTOR_KERNEL_ROOT` | Unset | Absolute filesystem path to `conductor-kernel`. Required for skill management subcommands. |
| `CONDUCTOR_AGY_REVIEW` | Unset (Off) | Set to `1` to enable the Gemini review leg during adversarial code reviews. |
| `AGY_BIN` | `agy` on `PATH` | Custom path specification for the `agy` executable binary. |
| `CONDUCTOR_AUDIT_SUBSTRATE_CONFIG` | `~/.config/conductor-kernel/audit-substrate.json` | Operator-owned configuration file path for external SIEM and substrate audit sinks. |
| `MEMORY_FILE` | `~/.claude/memory/MEMORY.md` | Persistent Live Notes memory file managed by `memory-note.sh`. |

#### Audit Sink & SIEM Integration
The orchestrator emits audit events to external SIEM systems (Wazuh, Splunk, syslog, file, HTTP webhook) via `hooks/scripts/lib/audit_emitter.py`.

*   **Security Control**: Destination properties (`transport`, `syslog_target`, `auth`) are read **exclusively** from the operator-owned config file defined by `CONDUCTOR_AUDIT_SUBSTRATE_CONFIG`. Destination attributes declared inside project `conductor-state.json` files are ignored to prevent untrusted agents from redirecting audit logs.
*   **Transports Supported**: `syslog-udp` (default), `syslog-tcp`, `syslog-tls`, `http` (supports HMAC-SHA256 signatures via `X-Conductor-Signature`), `file` (JSONL output), and `substrate`.
*   **Durable Outbox Queue**: Computed audit records are stored in `.conductor-cache/audit-outbox.json` (or `.conductor-audit-outbox.json` if cache is unwriteable). Events are sent in order with stable `event_id` fields. The outbox holds up to 1,000 records; if overflow occurs, dropped records emit an out-of-band `audit_events_dropped` alert. Loss or unreadability of outbox files generates an `audit_events_lost` record.
*   **Concurrency Locking**: Parallel emitters acquire an exclusive file lock (`.conductor-cache/audit-outbox.lock`) using counter-based sequence tracking rather than clock time to guarantee event ordering.

---

### 7. What Is New in Version 1.2.10

Version 1.2.10 (released 2026-11-14 in Bulletproof suite v1.0.0) addresses security vulnerabilities and stability issues stemming from pull requests #4 and #5 (triage rows 35 and 40).

```
1.2.10 Security & Hardening Architecture:
├── Pull Request #4: agy Review Leg Isolation
│   ├── Executes agy in empty directory with mode 0555
│   └── Fails closed (GEMINI-STATUS: ERROR) if directory remains writeable (e.g., root)
├── Pull Request #5 (Row 35 - Re-rated Medium): Hardening Loop Prompt Isolation
│   ├── Requires mandatory cryptographically random hex nonce (args.nonce)
│   ├── Fenced scanner findings carrying nonce and data-only instructions
│   ├── Single-quoted POSIX pathing following -- delimiter
│   └── Drops unsafe files (control characters U+0000-U+001F, U+007F or nonce leakage)
└── Pull Request #5 (Row 40): Memory Lock Isolation
    └── Relocates lock directory from /tmp/memory-note.lock.d to <MEMORY_FILE>.lock.d
```

#### Detailed Breakdown of Version 1.2.10 Changes

##### 1. Hardening Loop Nonce & Prompt Isolation (Row 35 / PR #5)
*   **Mandatory Nonce Requirement**: `workflows/hardening-loop.js` requires `args.nonce` containing a 32–128 character lowercase hex string. The orchestrator generates this via `openssl rand -hex 16`. Invocations without a valid nonce throw an immediate exception.
*   **Fenced Findings & Instruction Decoupling**: Code Hardener findings are now fenced inside the prompt alongside the nonce and a data-only instruction. Fix agents read the target file path directly from the fenced findings' `file` field rather than from free-form instruction text. Git-ratchet commands are single-quoted according to POSIX standards and placed behind `--` argument boundaries.
*   **Unsafe File Withholding**: Any file containing control characters (Unicode `U+0000`–`U+001F` and `U+007F`) or any finding echoing the active nonce is withheld from automated fix/staging routines. These files are logged in `droppedUnsafe` for manual inspection.

##### 2. Isolation of the Gemini Review Leg (PR #4)
*   **Directory Isolation**: `scripts/gemini-review.sh` launches `agy` inside an empty, dedicated directory created with mode `0555` (read-only). This prevents relative file writes or git checkout access by untrusted diff prompts.
*   **Fail-Closed Execution Check**: If the review directory remains writeable (for instance, when running with root privileges), the script outputs `GEMINI-STATUS: ERROR` and refuses to run. Relative `AGY_BIN` paths are resolved against the caller's directory prior to execution.

##### 3. Relocation of Live Notes Lock Path (Row 40 / PR #5)
*   **Lock Path Migration**: The lock directory used by `hooks/scripts/memory-note.sh` and helper functions was moved from `/tmp/memory-note.lock.d` to `<MEMORY_FILE>.lock.d`.
*   **Administrative Note**: Locks abandoned by terminated processes are no longer cleared automatically upon system reboot and must be removed manually if stale.

##### 4. Dependency Pinned Versions & Marketplace Artifacts
*   `bulletproof-conductor-dev` 1.2.10 pins its internal dependency `conductor-kernel` strictly to version **0.2.10**.
*   The aggregate marketplace tag advances to `conductor-dev--v1.2.10`.

##### 5. Test Suite Expansions
*   `tests/test-gemini-review.sh`: Expanded from 44 to 51 test assertions (Section A7 verifying working directory isolation).
*   `tests/test-hardening-loop.sh`: Added 26 new automated assertions covering nonce validation, prompt fencing, POSIX path escaping, and unsafe file dropping.
*   `tests/test-memory-note-lock.sh`: Added 10 assertions covering lock file migration and contention handling. Both test suites execute in CI.

---

## Important Quotes with Context

### 1. On Gate Enforcement
> *"The Conductor classifies every request into a tier (TRIVIAL → MAJOR), then routes the work through a phase pipeline with verification gates that are checked by a hook, not only asked for in instructions. State persists in conductor-state.json ... and a phase-gate violation is reported as a block."*
> — **Source**: `bulletproof-conductor-dev__README.md`

* Context: Explains the fundamental governance distinction of `conductor-dev`. Unlike frameworks where agents self-report completion, phase transitions in STANDARD and MAJOR tiers are intercepted by `post-state-write.sh`. If required evidence gates are missing, the write triggers an exit status `2` block that prevents further phase progression.

### 2. On Operator Control Over Audit Destinations
> *"An audit sink configured only in conductor-state.json stops sending. The destination (transport, syslog_target, syslog_facility, syslog_app_name, auth) is now read only from the operator-owned file named by CONDUCTOR_AUDIT_SUBSTRATE_CONFIG ... Any agent that can write conductor-state.json could point the file, http or syslog-* sink at a file or host of its choosing."*
> — **Source**: `bulletproof-conductor-dev__CHANGELOG.md` (Version 1.2.9 / AUDIT-SINK-CONFIG)

* Context: Highlights a core security hardening measure introduced in 1.2.9 and active in 1.2.10. Unprivileged agents executing within a session can modify `conductor-state.json`. To prevent an agent from redirecting SIEM audit streams to an unauthorized server or overwriting arbitrary local files, destination routes are strictly restricted to an operator-owned configuration file (`~/.config/conductor-kernel/audit-substrate.json`).

### 3. On Least-Privilege Agent Tool Isolation
> *"Task — the tool that lets an agent dispatch another agent — is now held by exactly one agent, conductor.md. Every other agent in this plugin lost it. That is the direct fix for the PRD §2.1.7 escalation path: before this change, all 18 agents could dispatch a subagent; after it, only the orchestrator can."*
> — **Source**: `bulletproof-conductor-dev__docs_agent-tool-declarations.md`

* Context: Describes the architectural implementation of REQ-AIA-083. By removing `Task` from all specialist agents, the system eliminates subagent privilege escalation paths where a restricted agent could spawn an unrestricted subagent.

### 4. On Gemini Review Safety and Opt-In Mechanics
> *"The agy review leg started in the repository under review ... When the opt-in Gemini review leg runs, scripts/gemini-review.sh starts agy in an empty read-only directory: a relative write is refused by the filesystem and there is no checkout under its working directory."*
> — **Source**: `bulletproof-conductor-dev__CHANGELOG.md` (Version 1.2.10)

* Context: Details the security remediation implemented in Pull Request #4 for version 1.2.10. Because code under review represents untrusted content, executing `agy` inside the working directory created indirect prompt-injection vectors. Isolate-on-execution ensures no relative filesystem writes can take place.

---

## Actionable Insights

### Operational & Administrative Recommendations

1.  **Enforce Nonce Generation for Custom Hardening Loops**
    *   **Action**: Any custom automation or script calling `workflows/hardening-loop.js` directly must supply `args.nonce` containing a 32–128 character lowercase hex string.
    *   **Implementation**: Generate the nonce prior to invocation using `openssl rand -hex 16`. Workflows missing this argument will throw an exception and fail.

2.  **Configure Operator-Owned Audit Sink Destinations**
    *   **Action**: Create the directory `~/.config/conductor-kernel/` with permissions `0700` and place `audit-substrate.json` inside it with permissions `0600`.
    *   **Implementation**: Define `transport`, `syslog_target`, and authentication parameters within this operator file. In project state files (`conductor-state.json`), set `audit_sink.enabled: true` and specify desired event types in `events_to_emit`.

3.  **Inspect Dropped Unsafe Files During Hardening Scans**
    *   **Action**: Regularly monitor the `droppedUnsafe` output field returned by `workflows/hardening-loop.js`.
    *   **Implementation**: Files flagged with control characters (Unicode `U+0000`–`U+001F`, `U+007F`) or nonce reflections are automatically withheld from automatic fixing and git staging. These files must be audited manually by a human operator.

4.  **Manage Stale Live Notes Memory Locks**
    *   **Action**: If a session crashes during memory update operations, verify whether stale locks exist at `<MEMORY_FILE>.lock.d` (default `~/.claude/memory/MEMORY.md.lock.d`).
    *   **Implementation**: Because lock paths were moved out of `/tmp` in 1.2.10, leftover locks persist across system reboots and must be manually deleted to restore write access to Live Notes.

5.  **Verify Gemini Review Opt-In Environment Variables**
    *   **Action**: To enable dual-AI adversarial review legs, explicitly set `CONDUCTOR_AGY_REVIEW=1` in the shell environment or in `.claude/settings.json`.
    *   **Implementation**: Ensure the execution user is not `root`. `scripts/gemini-review.sh` enforces mode `0555` on its working directory; if run as `root`, write protections are bypassed, causing the review leg to terminate with `GEMINI-STATUS: ERROR`.