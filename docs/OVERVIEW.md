# Overview — bulletproof-conductor-dev

## What this is

`bulletproof-conductor-dev` is the **dev-domain orchestrator** plugin for [Claude Code](https://claude.com/claude-code). It is one half of a two-plugin system: the domain-agnostic orchestration engine lives in the sibling plugin [`conductor-kernel`](https://github.com/BulletproofSoftwareAI/bulletproof-conductor-kernel) (required dependency, `^0.7.2`, i.e. 0.7.2 or a later 0.7.x), and this plugin binds that engine to software-development work by supplying the dev agents, the `/conduct` command surface, the dev BRD-tracker location, and enforcement hooks.

The Conductor takes a request, classifies it into a **tier** (TRIVIAL → MAJOR), and drives the work through a **phase pipeline with verification gates that a hook checks**, not only instructions. Every requirement is tracked from extraction to completion, every agent dispatch is independently validated, and the whole run leaves an audit trail in `conductor-state.json`.

## Why it exists

Agentic development workflows tend to fail in predictable ways: an agent claims a task is done when it is not, a phase gets skipped "to go faster", a requirement quietly falls off the list, or an agent racks up unbounded cost. conductor-dev is built to catch those failures and, for the tiers that demand it, to report a block:

- **Strict sequencing** — a `PostToolUse` hook checks every Write/Edit of `conductor-state.json` that advances a phase (STANDARD/MAJOR/CRITICAL tiers). The write has already landed, so the hook reports a block (exit 2, reason on stderr) and holds its phase cache, and every later state write re-blocks until the required gates pass. A state file written through Bash is not gated; clearing `.conductor-cache` skips no gate by itself, but the next writes can then declare a lower tier or an earlier phase. The kernel's `docs/ADMINISTRATOR.md` lists the limits.
- **Independent verification** — agent self-reporting is not trusted; the kernel's `gemini-validator` runs after every dispatch.
- **No placeholders** — every requirement must be fully implemented before it advances; stubs are rejected at the critic gate.
- **Audit trail by construction** — NHI (non-human identity) tracking, handoff history, gate decisions and Gemini verdicts are recorded in state and optionally sent to an external SIEM. (Prohibited-behavior detection is not implemented; its audit event is reserved.)
- **Tokens** — an estimate before the run, a count per phase from Claude Code's own transcripts, and a cap (`--token-cap 60M`) at which the run saves its state and pauses. No amounts of money. conductor-kernel `docs/TOKEN-BUDGET.md`.

## How the pieces fit

```
User → /conduct new "<request>"
          │
          ▼
   Tier classification (5-signal weighted matrix, in conductor-kernel)
          │
          ▼
   Phase pipeline (0–7) with verification gates
          │   dispatches ↓                      validates ↓
   conductor-dev agents            conductor-kernel agents
   (architect, builder, qa, …)     (critic, ciso, gemini-validator, …)
          │
          ▼
   conductor-state.json  ←── PostToolUse hook checks every Write/Edit
   BRD-tracker.json      ←── requirement tracking (project root)
```

- **conductor-dev supplies** the 18 dev agents + the dispatcher, the `/conduct` slash command, the `domains/dev/tracker.yaml` BRD-location record (not read by any code), the `conductor-state.schema.json` product schema, and the SessionStart / UserPromptSubmit / PreToolUse / PostToolUse hooks.
- **conductor-kernel supplies** tier classification, dispatch/validation/gate-enforcement/state-persistence semantics, 19 kernel agents (`critic`, `ciso`, `gemini-validator`, `completeness-validator`, and 15 others), and 14 skills. conductor-dev references them as `conductor-kernel:<name>`.

## Tier classification

Five-signal weighted matrix: `scope` 0.25 + `type` 0.20 + `risk` 0.20 + `ambiguity` 0.15 + `intent_sensitivity` 0.20.

| Tier | Score | Workflow profile |
|------|-------|------------------|
| TRIVIAL | 1.0–1.5 | analyze → builder(plan-and-implement) → verify |
| MINOR | 1.6–2.3 | analyze → builder(plan = readback) → spec-alignment → builder(implement) → ciso(advisory) → critic(advisory) → verify |
| STANDARD | 2.4–3.2 | Full Phase 0–7, advisory critic gates, **blocking** PRE-RELEASE + POST-PENTEST + COMPLETENESS + supply-chain + adversarial review |
| MAJOR | 3.3–4.0 | Full Phase 0–7, **all** critic gates blocking, hardening loop until no real finding is open, dual-AI adversarial review |

Any task touching `intent.hard_limits[]` should go to STANDARD minimum. This is guidance to the conductor agent (`agents/conductor.md`); no hook reads the field or enforces it.

Adoption Default (guidance to the conductor agent in `agents/conductor.md`, not enforced by a hook): a request that adopts or updates existing software (installing, upgrading or reviving a third-party or existing codebase, not writing new features) is tiered MINOR whatever the score says. The conductor still shows the score, and only the operator raises the tier, through one question whose answer is recorded as `tier_override: true` with their words in `tier_rationale`.

## The dev agents (18 + dispatcher)

Dispatched as `conductor-dev:<name>`, where `<name>` is the frontmatter name (for example `conductor-dev:conductor-builder`). Models are set per agent in frontmatter (`opus[1m]` for the architect/builder/dispatcher, `sonnet` for most specialists, `haiku` for doc-gen and project-setup).

**Software development (9):** `conductor-architect` (exhaustive implementation-ready specs with BRD integration), `conductor-builder` (plan-only / implement-only / plan-and-implement modes), `conductor-code-reviewer`, `conductor-refactor`, `conductor-database` (Postgres/MySQL/MongoDB/Redis + ORMs), `conductor-api-design` (OpenAPI/GraphQL/contract testing), `conductor-api-docs`, `conductor-doc-gen`, `conductor-frontend-designer`.

**Quality and operations (6):** `conductor-qa` (final gatekeeper, BRD gap analysis, 25+ testing tools), `conductor-qa-review` (multi-model Claude+Gemini+Codex adversarial review with consensus engine), `conductor-diff-reviewer` (read-only reviewer for the adversarial review: tools `Read`, `Grep`, `Glob` only), `conductor-performance` (K6/Locust/Artillery/Lighthouse), `conductor-observability` (Prometheus/Grafana/OpenTelemetry), `conductor-devops` (CI/CD, Docker, Kubernetes).

**Workflow and interop (3):** `conductor-project-setup`, `conductor-n8n` (idea → importable n8n workflow JSON), `conductor-agent-gateway` (A2A interop — exposes agents via REST/MCP/A2A adapters).

**Dispatcher:** `conductor` — the orchestrator entry point (`agents/conductor.md`).

## The state schema

`schemas/conductor-state.schema.json` (JSON Schema Draft 2020-12) is a **product schema** that every Write/Edit of `conductor-state.json` is checked against (a failure is a warning, never a block). It defines tier classification + signals, the NHI registry, handoff history, Gemini validations, the fields of the 15 gates in `schemas/gate-contract.json`, audit sink, secrets policy, cost tracking, the `intent` block, and the recovery / event-routing / outcome / predictive-scaling / agent-gateway / circuit-breaker / governance blocks. See the [ADMINISTRATOR](ADMINISTRATOR.md) doc for the operational blocks.

## Deterministic workflows (opt-in)

Two loop-shaped phases run as `Workflow`-tool scripts under `workflows/`: `hardening-loop.js` (Code Hardener scan-fix-rescan, ≤5 iterations) and `adversarial-review.js` (parallel Claude+Gemini review, ≤5-round debate). They encode sequencing and fan-out as code so the order of the steps does not depend on the conductor's memory. Trigger with `/conduct workflow hardening` or `/conduct workflow adversarial`. The conductor retains ownership of state, gate checks, questions to the operator, and the git ratchet; the scripts return validated JSON the conductor persists.

## Related docs

- [INSTALL.md](INSTALL.md) — installation and dependency setup
- [HOW-TO-USE.md](HOW-TO-USE.md) — the `/conduct` command surface, end to end
- [CONFIGURATION.md](CONFIGURATION.md) — environment variables and optional services
- [UNATTENDED.md](UNATTENDED.md) — runs with nobody at the keyboard
- [ADMINISTRATOR.md](ADMINISTRATOR.md) — hooks, audit sink, state schema operations, validation
- [SBOM.md](SBOM.md) — dependency inventory (zero runtime deps)
- [scan/scan-report.md](scan/scan-report.md) — independent security scan of 2026-07-24 (83 files, 0 critical / 0 high; not re-run since)
- [AUDIT-SINK-CONFIG.md](AUDIT-SINK-CONFIG.md) — external SIEM configuration
- [agent-tool-declarations.md](agent-tool-declarations.md) — the tools each agent may use, and the gate that checks them

---

Apache-2.0 © 2026 bulletproofsoftware-ai. See [LICENSE](../LICENSE) and [NOTICE](../NOTICE).
