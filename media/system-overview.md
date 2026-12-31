# bulletproof-conductor-dev 1.13.0: system overview

This page describes bulletproof-conductor-dev 1.13.0, released 2026-12-29. The [README](../README.md) and
[`docs/`](../docs/) are the reference; where they differ from this page, they are right.

## What it is

conductor-dev is a plugin for Claude Code. The command `/conduct` takes a request or a written PRD and runs
it as a software project: requirements, design, code, tests, review, documentation and a release candidate.
Between the phases stand gates. A hook checks them each time the run's state file is written.

It works together with `conductor-kernel` 0.7.0 or a later 0.7.x, which Claude Code installs with it.

| Plugin | Supplies |
|---|---|
| conductor-dev | `/conduct`, 18 development agents and one dispatcher, the release gate |
| conductor-kernel | 19 shared agents such as `critic`, `ciso` and `gemini-validator`, 14 skills, the design gate, the token cap |

## How big is the job?

The conductor scores each request by scope (0.25), type (0.20), risk (0.20), ambiguity (0.15) and
sensitivity of its intent (0.20).

| Tier | Score | What runs |
|---|---|---|
| TRIVIAL | 1.0-1.5 | analyze, build, verify |
| MINOR | 1.6-2.3 | adds a plan that is checked first, and advisory reviews |
| STANDARD | 2.4-3.2 | all phases, deployment optional; the critic blocks at its last two gates, and at any gate when a hard limit is broken; otherwise it advises |
| MAJOR | 3.3-4.0 | the same phases; the critic blocks at every gate |

## The phases of a STANDARD or MAJOR run

| Phase | What happens |
|---|---|
| 0 | The project is set up, or an existing one is analyzed. |
| 1 | Requirements are extracted into `BRD-tracker.json`. The CISO agent reviews them. |
| 2 | Architecture. Rules for security, privacy and acceptance each get a test that fails before the code. |
| 3 | The builder writes a plan, then the code. Reviews and the Code Hardener scan follow. |
| 4 | Every requirement is checked against the result. |
| 5 | Documentation, and the supply chain check. |
| 6 | Deployment. Optional. |
| 7 | Completeness, the compliance report, the final report and the release candidate. |

## What keeps a run honest

- **Gates that a hook checks.** At STANDARD and MAJOR the hook reports a block when a phase starts without the gates
  before it, and repeats that on every later write until they pass. The write itself has already landed.
- **An independent validator.** After every agent that produces files the orchestrator has the result checked by
  Gemini through `agy` or, where `agy` is not installed, by a separate Claude process, which is of the same model family as the
  builder. The record names who validated. Reviews are not checked again. This is an instruction to the orchestrator,
  not a hook.
- **An approved source.** `/conduct new --prd <path> --expect-sha256 <hash>` builds only from the version a
  person approved. A design can be tied in the same way. A changed file is refused at the start, on resume
  and at the release.
- **One agent may start others.** Only the dispatcher holds the `Task` tool. The agent that reads untrusted
  diffs can only read.

## Tokens

Before a run the conductor shows an estimate. A cap is on by default: 120 million tokens for STANDARD, 200 million for
MAJOR. At the cap the run saves its state and pauses; `/conduct resume --token-cap <n>` goes on with it. Each phase has a
part of the cap, and a phase that goes over it is reported. There are no amounts of money.

## The release candidate gate

`scripts/rc-gate.py` runs at the end of a STANDARD or MAJOR build. It makes a local tag `vX.Y.Z-rc.N`, which
is never pushed, only when all of this is there:

- passing tests, with coverage recorded or a note why it could not be;
- a code, a secrets and a dependency scan, from Code Hardener or from `semgrep`, `gitleaks` and `trivy`;
- no open critical, high or medium finding and no secret, unless a named person decided on an exception with a reason;
- a Code Hardener scan, or the name and reason of the person who releases without one;
- a verdict for every step that was validated;
- a README, API documentation when the project is an API, and the compliance report from `bpc report`.

## Without anyone at the keyboard

An unattended run does not ask questions: a hook refuses them and points to the documented answer. What stays open
is in `docs/OPEN-ITEMS.md` of the project. The final report names the gates that did not run, with their
reasons.

## Start it

In Claude Code:

```
/plugin marketplace add BulletproofSoftwareAI/bulletproof-marketplace
/plugin install conductor-dev@bulletproof
/conduct new Build a task management API with user authentication
```

`/conduct status` shows the tier, the phase and the gates. `/conduct resume` goes on after a break. `git` is
required, `jq` and `python3` are recommended: without `jq` no gate is checked, and a warning says so. `agy`
and Code Hardener are optional.

## Known limits

- The phase hook sees the tools `Write` and `Edit` only. It does not check a state file that is written through the shell.
- Only STANDARD and MAJOR runs are blocked. At TRIVIAL and MINOR the hook warns.
- There is no kill switch. Limits and forbidden actions in the `intent` block are instructions, and no hook
  reads them.
- The token cap saves tokens. It is not a security control.
