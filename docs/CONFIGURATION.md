# Configuration

conductor-dev reads its runtime configuration from **environment variables**.
Nothing machine-specific is hardcoded: every value below has a neutral default,
and every optional integration is off (or degrades with a visible notice) when
its variable is unset.

Hooks run as child processes of Claude Code, so a variable must be in Claude
Code's environment. Two ways to set one:

- **Per user or per project:** the `env` block of `~/.claude/settings.json` or
  `<project>/.claude/settings.json`:

  ```json
  { "env": { "CODEHARDENER_URL": "http://localhost:4000" } }
  ```

- **Per shell:** `export CODEHARDENER_URL=...` before starting `claude`.

[`config.example`](../config.example) lists the common variables with a placeholder
value. Copy what you need; leave the rest unset. `BPC_BIN` and the `CONDUCTOR_RC_*`
variables are in the README, [Other environment variables](../README.md#other-environment-variables).

## Code Hardener (optional service)

Code Hardener (a separate Bulletproof product, [product page](https://bulletproofsoftware.ai/projects/codehardener.html),
[repository](https://github.com/BulletproofSoftwareAI/bulletproof-codehardener)) powers the hardening gate. You do not have to run it.
Every request the gate makes goes through `scripts/codehardener-curl.sh`. The API key's permissions
and how to create one are in the README, section "Code Hardener".

| Variable | Default | Used by | Purpose |
|----------|---------|---------|---------|
| `CODEHARDENER_URL` | unset → `http://localhost:4000` | `hooks/scripts/session-start.sh`, `scripts/codehardener-curl.sh`, `scripts/codehardener-project.sh`, `commands/conduct.md` | Base URL of the backend (a stock Code Hardener `docker-compose.yml` publishes it on port 4000); API paths hang off `/api/v1`. Health: `/health`, then `/api/v1/health`. |
| `CODEHARDENER_API_KEY` | unset | `scripts/codehardener-curl.sh`, `hooks/scripts/session-start.sh` (set or not; the value is never read into a message) | Code Hardener API key, sent as `Authorization: ApiKey <key>` with no `X-User-Id`. Required for a production-mode Code Hardener. Passed to curl on stdin, never on its command line; redacted from any output; never written into `args`, state files or reports. |
| `CODEHARDENER_USER` | `dev@codehardener.local` | `scripts/codehardener-curl.sh`, `workflows/hardening-loop.js` (as `args.codehardenerUser`) | Fallback when `CODEHARDENER_API_KEY` is unset: sent as the `X-User-Id` header, with a warning. Only a development-mode Code Hardener (`CODEHARDENER_DEV_HEADER_AUTH=1`, `NODE_ENV` not `production`) accepts it. |
| `CODEHARDENER_CODE_DIR` | `$HOME/Code` | `commands/conduct.md` (hardening workflow args) | The host directory Code Hardener's Docker stack bind-mounts at `/host-code` (Code Hardener's own `LOCAL_CODE_DIR`). A repo at `$CODEHARDENER_CODE_DIR/org/repo` is scanned as `/host-code/org/repo`. |
| `CONDUCTOR_SKIP_HARDENING` | unset | `hooks/scripts/session-start.sh` | Any non-empty value silences the session-start preflight (the operator has chosen to proceed without Code Hardener). The gate override itself is `/conduct workflow hardening --allow-unavailable`, which records `status: "skipped_operator_override"`; a skipped gate is never recorded as a pass, and a STANDARD or MAJOR release without a scan needs a committed entry with a name and a reason ([README](../README.md#what-the-hardening-loop-lets-through)). |

### The service check at the start of a run

From STANDARD on, `/conduct new` runs `scripts/service-check.py` once. It asks Code Hardener for its health and the
second-model reviewer one small question (at most 90 seconds, on your subscription), and the first status message names
what this run cannot verify. With a person there, Conductor asks whether to go on; an unattended run goes on and records
it. The result is in `conductor-state.json` under `service_check`. No gate opens because of it. A health answer does not
show that Code Hardener accepts your key.

### What the session-start preflight does

The preflight runs only when the active `conductor-state.json` has tier
`STANDARD` or `MAJOR` (the tiers whose hardening gate blocks). It is advisory —
a SessionStart hook never blocks a session.

| Situation | Output |
|-----------|--------|
| `CONDUCTOR_SKIP_HARDENING` set | silent |
| `<url>/health` (or `<url>/api/v1/health`) answers and `CODEHARDENER_API_KEY` is set | silent |
| it answers and `CODEHARDENER_API_KEY` is **not** set | `WARNING:` — the gate will fall back to `X-User-Id`, which only a development-mode Code Hardener accepts |
| `CODEHARDENER_URL` set and unreachable | `PREFLIGHT:` notice — the gate will block |
| `CODEHARDENER_URL` with a user name, password, query or fragment | `PREFLIGHT:` notice — the URL is refused and not printed; the gate will block |
| `CODEHARDENER_URL` **not set**, default `http://localhost:4000` answers | as the first two rows (zero-config local install) |
| `CODEHARDENER_URL` **not set**, nothing answers | `WARNING:` — "Code Hardener is not configured", names the variable and the override |

The gate itself (in `commands/conduct.md`) is unchanged: MAJOR and STANDARD
block when Code Hardener is unreachable unless an override is recorded (the release
then still needs a committed entry with a name and a reason, `hardening-verdict.py confirm <project> --no-scan <X.Y.Z>`), MINOR
records `hardening.status = "skipped_unavailable"` and continues, TRIVIAL does
not run it.

## Other variables

| Variable | Default | Purpose |
|----------|---------|---------|
| `CONDUCTOR_UNATTENDED` | unset | `scripts/run-mode.sh`, `hooks/scripts/ask-guard.sh`: `1`/`true`/`yes`/`on` runs the conductor unattended (it never asks; each ask point takes its documented default or stops for a risky action), `0`/`false`/`no`/`off` forces interactive. Unset: `claude -p` is detected as unattended, a terminal session as interactive. A `--unattended` or `--interactive` flag on `/conduct` wins over this setting. See [UNATTENDED.md](UNATTENDED.md). |
| `CONDUCTOR_KERNEL_ROOT` | unset | Absolute path to the installed `conductor-kernel` plugin directory (or a checkout). Required by `/conduct refresh-skill-index`, `skill publish`, `promote-skill` and `promote-skill-patch` and by the code-mode dispatch path, which run kernel scripts from `$CONDUCTOR_KERNEL_ROOT/scripts/` and stop with an error naming the variable when it is unset. Also read by `scripts/check-gate-contract.sh` (cross-repo assertions). |
| `CONDUCTOR_AGY_REVIEW` | unset (off) | Set to `1` to enable the Gemini (agy) leg of the adversarial review and the third-party Gemini review steps. Off by default because the prompt is the untrusted diff. Even when enabled, every call goes through `scripts/gemini-review.sh`, which never passes `--dangerously-skip-permissions`. |
| `AGY_BIN` | `agy` on `PATH`, then `~/.local/bin/agy` | `scripts/gemini-review.sh`: path to the agy binary. |
| `CONDUCTOR_VALIDATOR` | unset: `agy` if it is installed, else `claude` | Who does the independent validation after each dispatch (conductor-kernel's `gemini-validator`): `agy` (Gemini) or `claude` (a separate Claude process with the existing sign-in, same model family as the builder). An installed `agy` that fails is an ERROR, never a silent change to Claude. It does not affect the adversarial review. |
| `CONDUCTOR_VALIDATION_BUDGET_SECONDS` | `300` | Wall-clock budget of one external (agy/Gemini) validation or review, 1-3600 s. `scripts/gemini-review.sh` kills agy at the budget (its own watchdog when `timeout`/`gtimeout` is missing) and sets agy's print timeout 10 s earlier; a timeout is `GEMINI-STATUS: ERROR` plus a `BUDGET:` line. conductor-kernel's `scripts/review-budget.py run` and `scripts/agy-print.sh` read the same variable. The default comes from measured Gemini answer times (7-50 s for 19-71 KB of evidence); see conductor-kernel `lib/budget-defaults.yaml`, section `review_budget`. **Keep it at 540 s or less.** The conductor runs a validation as a foreground Bash tool call, and Claude Code stops a Bash call at its `timeout` (default 120 s, at most 600000 ms); the conductor passes `timeout` = (budget + 60 s) in ms, 360000 for the default, and a budget over 540 s would not fit under the 600 s ceiling, so the call would be cut off before the runner records the timeout. |
| `CONDUCTOR_REVIEW_MAX_ROUNDS` | `2` (`3` in phases 3, 3.5, 4) | Review rounds per review gate, every phase, 1-20, read by conductor-kernel's `scripts/review-budget.py` (see `agents/conductor.md`, REVIEW BUDGET). At the cap the gate's blocking findings become open items in `docs/OPEN-ITEMS.md` and the phase continues (with conductor-kernel 0.2.16 or later the cap also escalates: an attended operator may accept the open items, authorize one more round, at most `max_authorized_extra_rounds` per gate, default 1, 0-5, set in the kernel's `lib/budget-defaults.yaml`, or stop; an unattended run asks nobody; a phase exit that needs the reviewer's passing verdict stays blocked); any CRITICAL finding, whatever its category, or a security-critical one (CRITICAL/HIGH with a security category, or from a security reviewer) stops the run with the reason. An unattended run gets one repair round per gate for a security-critical one before Phase 3 instead, and one that stays open then blocks the release, not the run ([UNATTENDED.md](UNATTENDED.md#a-security-finding-that-stays-open)). A missing or unrecognised severity counts as CRITICAL, and a finding stays open until a re-review lists its id under `resolved` (`agents/conductor.md`, REVIEW BUDGET). Replaces the defaults file's per-phase values. |
| `CONDUCTOR_REVIEW_MAX_ROUNDS_P<phase>` | unset | The same cap for one phase; a `.` in the phase becomes `_` (`CONDUCTOR_REVIEW_MAX_ROUNDS_P3`, `CONDUCTOR_REVIEW_MAX_ROUNDS_P2_5`). Wins over `CONDUCTOR_REVIEW_MAX_ROUNDS`. |
| `CONDUCTOR_REVIEW_BACKLOG_SEVERITIES` | `MEDIUM,LOW,INFO` | Severities whose review findings go to the review backlog instead of back to the producing agent (conductor-kernel 0.2.16 or later): a comma list from MEDIUM, LOW, INFO, or `none` for the earlier behaviour (every finding re-dispatched). At spec alignment a backlogged MEDIUM keeps Phase 3 closed until the reviewer confirms it fixed. The backlog is fixed in one batch before the Phase-4 exit, which waits until `review-budget.py backlog check` is CLEAR (`agents/conductor.md`, REVIEW BUDGET). CRITICAL and HIGH are refused. |
| `AGY_PRINT_TIMEOUT` / `AGY_OUTER_TIMEOUT` | budget - 10 s / the budget | `scripts/gemini-review.sh`: explicit overrides of agy's `--print-timeout` and the hard kill in seconds. `AGY_OUTER_TIMEOUT` can only shorten the budget: a value over it, `0`, a negative or a non-numeric value is replaced by the budget. |
| `CONDUCTOR_REQUIRED_ROOTS` | the roots set through `CONDUCTOR_<NAME>_ROOT` | `scripts/check-gate-contract.sh` (maintainer tool): space- or comma-separated copies-manifest root names that must be present. Under `STRICT=1` a missing required root fails; any other declared root that is absent is skipped with a notice. |
| `CONDUCTOR_DEV_ROOT` | unset | Absolute path to this repo, for `scripts/check-gate-contract.sh` in CI layouts. |
| `MEMORY_FILE` | `~/.claude/memory/MEMORY.md` | File the `memory-note` hook edits. It is only touched when it already exists and carries the Live Notes region markers. Writers take a lock directory beside it (`<MEMORY_FILE>.lock.d`) for the duration of a write; if one is left behind by a killed process, remove it. |
| `CONDUCTOR_DOC_SYNC_HOOK` | unset | Executable invoked with a generated document path after `templates/scaffold-compliance.sh` runs (for example, to copy it into a notes vault). Unset means no sync. The [Bulletproof docs portal](https://github.com/BulletproofSoftwareAI/bulletproof-docs-portal#with-the-conductor) needs no hook: it reads each project's `docs/` folder directly (point its `DOCS_HOST_ROOT` at the folder your projects sit in); the bulletproofsoftware stack leaves this unset too. |
| `AGENT_TOOLS_ALLOW_SKILLS_MEMORY` | unset | `scripts/verify-agent-tools.sh` only: set to `1` to allow `skills:` / `memory:` keys in agent frontmatter. |
| `CONDUCTOR_AUDIT_SUBSTRATE_CONFIG` | `~/.config/conductor-kernel/audit-substrate.json` | Audit emitter (`hooks/scripts/lib/audit_emitter.py`, shared byte-for-byte with conductor-kernel): absolute path of the operator-owned JSON file that holds the audit destination for every transport (`audit_sink.transport`, `syslog_target`, `syslog_facility`, `syslog_app_name`, `auth`) and, for the `substrate` transport, the `substrate_python` interpreter and `substrate_cwd`. The same keys in `conductor-state.json` are ignored (the state file only switches the sink on and picks events) unless this file sets `"trust_state_sink": true`. Without the file nothing is sent. See [AUDIT-SINK-CONFIG.md](AUDIT-SINK-CONFIG.md). |

## External tools

| Tool | Needed for | When absent |
|------|-----------|-------------|
| `agy` (the CLI formerly published as `gemini`) | the Gemini side of the adversarial review, only with `CONDUCTOR_AGY_REVIEW=1`; Gemini validation (conductor-kernel) | adversarial review: `GEMINI-STATUS: UNAVAILABLE` (or `SKIPPED` when not opted in), never a pass; the review continues with Claude alone. Validation: a separate Claude process does it, and the record says so |
| `jq`, `python3` | hooks, tests | hooks fail open; tests report SKIP |
| `git` | ratchet commits at phase boundaries | the git ratchet cannot run |

## Maintainer tooling (not used at runtime)

`scripts/copies-manifest.json`, `scripts/check-copies.sh` and
`scripts/a12-propagate.sh` keep the files this repo shares with
`conductor-kernel` identical across checkouts. The manifest's `.roots` are
`~`-relative paths to the maintainers' checkouts; set
`CONDUCTOR_<ROOT>_ROOT` (for example `CONDUCTOR_KERNEL_ROOT`) to point
`check-gate-contract.sh` at your own layout, or pass
`check-copies.sh --manifest <your-copy>`.
