# Security Policy

## Supported Versions

This plugin follows semantic versioning. Security fixes are backported as follows:

| Version | Status               | Receives security fixes |
|---------|----------------------|-------------------------|
| 1.x     | **Active**           | Yes                     |
| < 1.0   | End of life          | No                      |

The current version is recorded in `.claude-plugin/plugin.json`.

## Reporting a Vulnerability

**Do not open a public GitHub issue for security vulnerabilities.**

Report vulnerabilities privately via
[GitHub Security Advisories](https://github.com/BulletproofSoftwareAI/bulletproof-conductor-dev/security/advisories/new)
("Report a vulnerability" on the repository's Security tab). Include:

1. A description of the vulnerability
2. The affected component (agent, hook, schema, script, command)
3. Reproduction steps
4. Impact assessment (who is affected, what is exposed)
5. Any proposed mitigation

We commit to:

- **Acknowledgement** within 2 business days
- **Initial triage** within 5 business days, including a severity rating (CVSS 4.0)
- **Status updates** at least every 7 days until resolution
- **Patch release** for CRITICAL/HIGH within 14 days, MEDIUM within 30 days

Please give us a reasonable disclosure window before publishing details. We will credit reporters in the CHANGELOG unless they request anonymity.

## Scope

In scope:

- Hook scripts in `hooks/scripts/` — command injection, path traversal, race conditions, privilege escalation
- Agent prompts in `agents/` — prompt-injection-induced misuse, governance bypass, tool privilege escalation
- Schema in `schemas/` — validation bypass that allows malformed state to persist
- The `/conduct` slash command — argument injection, unauthorized state modification
- Plugin manifest (`plugin.json`, `marketplace.json`) — installation/distribution attack vectors

Out of scope:

- Vulnerabilities in Claude Code itself (report to Anthropic)
- Vulnerabilities in third-party tools the plugin invokes (`agy`, `git`, `jq`, gitleaks, etc.)
- Social engineering of plugin users
- DoS via resource exhaustion of LLM provider (conductor-kernel's token cap saves tokens; it is not a security control)

## Trust Model

This plugin is designed to operate inside Claude Code as a privileged workflow orchestrator. It assumes:

- **The operator is trusted.** The plugin does not defend against a malicious operator who can already invoke arbitrary Bash and edit any file.
- **Agent dispatches are authenticated by Claude Code's `Task` tool.** The plugin trusts that subagent_type maps to the named agent file.
- **External binaries on the operator's PATH are trusted.** The plugin invokes `agy` (only through `scripts/gemini-review.sh`), `git`, `jq` and `python3`, and the test suite invokes `gitleaks`. Agent prompts may also instruct the model to run scanners such as `syft` or `cosign`. Compromised versions of these can subvert the plugin.
- **The filesystem is the source of truth.** State files (`conductor-state.json`, `BRD-tracker.json`) are read/written without locking; concurrent writers can corrupt state. Single-operator use is assumed.

The plugin **does** defend against, with the limits stated:

- Untrusted agent outputs (independent validation by Gemini or a separate Claude). This is an orchestrator instruction, not a hook; an ERROR at TRIVIAL/MINOR does not stop the run.
- Phase-gate skips made by a Write/Edit of the state file. The PostToolUse hook runs after the write has landed: it reports the block (exit 2, reason on stderr) and holds its phase cache, so every later state write re-blocks until the gates pass. A state file written through Bash is never gated. Deleting `.conductor-cache/conductor_run_phase` skips no gate by itself, but the next writes can then declare a lower tier or an earlier phase. Without `jq` no gate is checked (a warning says so), and when the hook is stopped at its time limit nothing is judged or said. The kernel's `docs/ADMINISTRATOR.md` lists the limits.
- Malformed workflow state, by reporting it: schema validation runs on every Write/Edit of the state file, but a failure is a warning and invalid JSON is a warning with exit 0. One case is reported as a block: a state that names a run and that other tools can read but `jq` cannot.
- Self-erasure of audit trail (external `audit_sink`, opt-in). Every computed event is queued in an outbox together with the prior-state snapshot it was derived from (in `.conductor-cache/`, or beside the state file in `.conductor-audit-outbox.json` when the cache cannot be written), and is sent in order, before newer events, on a later state write if its send fails, even when the state has changed again in between. Delivery is at least once with a stable `event_id`; parallel emitters serialise on a lock, and a counter kept in it, not the clock, orders the writes. Limits: when neither outbox location can be written the queue goes to a spill file, and when no spill file can be written either (a full disk defeats all three, since they share a filesystem), that write's events are only in memory: they are sent if the sink is up, otherwise they are not kept, and `audit_sink.last_error` says `AUDIT OUTBOX NOT SAVED`; when the state directory is read-only, `last_error` cannot be written and the hook's `systemMessage` (`AUDIT EVENTS AT RISK: ...`) is the only record. An unreadable outbox, snapshot or spill file is left in place, never written over or deleted, and sent once readable (not in order with the events sent meanwhile; merged by `event_id`, each once, whatever happened to the file's inode or mtime); while the newest snapshot, or a file that may hold a held state write, cannot be read, state writes are held and diffed in order once it can be. As tested, with the lock file intact and the `.conductor-cache` directory readable, no event is lost under any sequence of either outbox, the snapshot or a spill file being unreadable or impossible to remove, for up to 100 distinct held state writes (past that, and for held writes whose file is deleted before it is read, an `audit_events_lost` record reports the loss; a deleted, torn, older or unopenable lock file while a queue file is unreadable can lose gate transitions with no such record, see docs/AUDIT-SINK-CONFIG.md), and a sent record is not sent again after more than 2,000 further events. Duplicates are possible: a crash between a send and the outbox rewrite re-sends that record with the same `event_id`; the other cases are listed in docs/AUDIT-SINK-CONFIG.md. A torn file is moved aside and its complete records re-sent; either loss is reported in `last_error` and as an `audit_events_lost` record. The outbox holds 1,000 records; past that the oldest are dropped and reported (an `audit_events_dropped` record, `audit_sink.last_error`, stderr). `audit_sink.last_error` records the latest failure and is not cleared while events are queued. Details: `docs/AUDIT-SINK-CONFIG.md`.

**Not implemented** (orchestrator instructions or reserved fields only; no hook or script enforces them):

- Budget enforcement. conductor-kernel's token cap pauses a run to save the user's tokens (`docs/TOKEN-BUDGET.md` there); it is not a security control, and an agent that can run shell commands could edit its record. The older `cost_tracking.budget_exceeded` flag still gives a `cost_threshold` event; nothing sets it.
- Prohibited-behavior detection and a kill switch. No code reads `intent.prohibited_behaviors[]`. The `prohibited_behavior` audit event is reserved and never emitted; `kill_switch` is only reported when an agent's NHI status becomes `killed`.

## Security Properties of the Plugin Itself

The plugin code (hooks, agents, scripts) has these security properties:

| Property | Mechanism | Verification |
|----------|-----------|--------------|
| No shell value spliced into code | Hooks and scripts pass values to Python through argv/env and quoted heredocs, never by interpolating them into Python or shell source | `tests/test-hook-injection.sh` (a quote-bearing directory name holding a real `conductor-state.json`) and `tests/test-script-injection.py` (static scan of every `*.sh` plus dynamic probes), both run in CI; shellcheck CI gate |
| No hardcoded secrets | Repository scanned with gitleaks at commit and CI | `gitleaks detect --source .` returns 0 findings |
| Hook scripts not world-writable | Tracked in git as mode 0755 (owner-writable only); nothing changes the mode at install | `git ls-files -s hooks/scripts` |
| State file integrity | Schema validation after Write/Edit (warning only; malformed JSON is a warning). An unknown or missing tier is treated as MAJOR (blocking). At STANDARD/MAJOR/CRITICAL an unsatisfied forward phase transition is reported as a block | `tests/validate-plugin.sh`, `tests/test-gate-contract.sh` |
| Audit destination is operator-owned | `transport`, `syslog_target`, `syslog_facility`, `syslog_app_name` and `auth` are read only from `audit_sink` in the operator-owned file named by `CONDUCTOR_AUDIT_SUBSTRATE_CONFIG` (outside the project, not group/world-writable). The state file can switch the sink on and add event types; a destination written there is ignored with a one-time notice. `"trust_state_sink": true` in that file restores the old behaviour and removes this control | `tests/test-audit-sink-trust.py` |
| Sub-phase exits are gated | `N.x -> N+1` enforces the exit gates of every integer phase it leaves; a move between sub-steps of one phase enforces nothing | `tests/test-gate-contract.py` (S6) |
| `/conduct` does not pre-approve a shell | `allowed-tools` lists `Bash(<prefix>)` entries for `git status/diff/log/rev-parse/add/commit`, `jq`, `mktemp` and `openssl rand` only. `curl`, the kernel scripts and `gemini-review.sh` prompt unless the operator allows them | `tests/test-command-refs.py` |
| Adversarial review treats the diff as data | Claude reviewers and challengers run as `conductor-diff-reviewer` (tools: Read, Grep, Glob). Every prompt fences the diff or finding between markers carrying a per-run random nonce supplied by the conductor, with a data-only instruction; the workflow refuses to run without a nonce or when the diff contains it | `tests/test-gemini-review.sh` |
| Cache file safety | Per-project cache dir, symlinks rejected, fail-secure | `hooks/scripts/post-state-write.sh` |

CI runs per-check equivalents of the validation script on every PR and push to `main` (`.github/workflows/validate.yml`).

## Compliance Frameworks

This plugin is designed to support workflows operating under:

- NIST SSDF (SP 800-218 v1.1)
- OWASP Top 10 2025 (Web, API, LLM)
- SOC 2 Type II
- ISO/IEC 27001:2022
- GDPR, HIPAA, PCI-DSS (when configured via `project_characteristics.compliance_requirements`)
- SLSA Levels 1–4 (via the conductor-kernel `supply-chain-security` agent)
- ISO/IEC 42001 (AI management — via governance integration)

The conductor-kernel `ciso` agent (`conductor-kernel:ciso`) maps controls to these frameworks at the BRD-extraction phase. See `agents/ciso.md` in conductor-kernel for the control catalog.

## Known Limitations

- **Single-operator state file.** Concurrent writers can corrupt `conductor-state.json`. Use git ratcheting + checkpoints to recover.
- **Hookify rules are advisory unless paired with PreToolUse implementation.** An operator's `.claude/hookify.*.local.md` rules are enforced by the hookify plugin; they are not part of conductor's own governance.
- **The opt-in Gemini review leg can run commands.** With `CONDUCTOR_AGY_REVIEW=1`, the agent that drives `scripts/gemini-review.sh` (and a Gemini-side debate challenger) must have Bash, so it is a `general-purpose` agent reading an untrusted diff. It gets the same nonce fence and data-only instruction as the read-only reviewers, but no tool restriction. Leave the leg off for diffs from untrusted contributors.
- **The nonce fence is an instruction, not a sandbox.** It stops text in a diff from closing its own delimiter; it does not make a model immune to persuasion. The tool restriction on `conductor-diff-reviewer` is what bounds the damage. In the prose (non-workflow) review path the conductor itself builds the prompts, and nothing verifies that it used the fence or the read-only agent type.
- **A name in a file is a statement, not proof of identity.** An exception and a release without a Code Hardener scan (`no_scan`) need `confirmed_by` in the committed `.conductor/rc-gate.json`. `hardening-verdict.py confirm` asks for it at a terminal and the agents are told never to write it, but a program can open a terminal of its own or write the file. Look at the file's git history before a release.
- **A missing second reviewer.** Without the `agy` CLI, the validation after each dispatch is done by a separate Claude process, which is of the same model family as the builder and can share its blind spots; the record says so. A validation without a verdict is `ERROR`, never a pass: the workflow continues at TRIVIAL/MINOR, pauses at STANDARD (an unattended run does not pause: it goes on and lists the error in its final report) and blocks at MAJOR/CRITICAL. Above MINOR the release gate then refuses until a repeat of that validation succeeds; it reads what the run recorded and cannot tell whether a validation took place. A validation that runs out of its time budget is the exception: at TRIVIAL, MINOR and STANDARD the run records the `ERROR` and an open item and goes on without a pause, attended or not; at MAJOR/CRITICAL the run stops. The Gemini leg of the adversarial review is recorded as `UNAVAILABLE` or `ERROR` and the review goes on with Claude alone.

## Audit Trail

Every workflow action is recorded in:

1. `conductor-state.json` — `agent_instances[]`, `handoff_history[]`, `gemini_validations[]`, `completed_tasks[]`, `recovery.recovery_history[]`
2. Optional external SIEM via `audit_sink` (`syslog-udp` when `transport` is omitted; also `syslog-tcp`, `syslog-tls`, `http`, `file`, `substrate`). The destination is read from the operator-owned config file, never from `conductor-state.json`; see `docs/AUDIT-SINK-CONFIG.md`
3. Git history of state file writes

For compliance audits, the relevant evidence is the git log of `conductor-state.json` plus the events your audit sink received.
