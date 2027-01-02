# Unattended runs

The conductor can run with nobody at the keyboard: `claude -p "/conductor-dev:conduct new ..."`, CI, or a scheduled driver that loops `/conduct resume`. In that mode a question cannot be answered, so the conductor never asks one. It takes a documented default at each point where it would have asked, and it stops only before a risky action. A human signs off the result at the end.

Interactive runs (a person in a terminal session) behave exactly as before.

**Start it with a context cap:** `claude --autocompact 150k -p "/conductor-dev:conduct new ..."`. The flag is what keeps the conductor under about 150,000 tokens; without it the run works, but costs more.

## Run mode

`/conduct new` and `/conduct resume` decide the mode first and record it in `conductor-state.json` under `run_mode`. `scripts/run-mode.sh` prints the decision as one line of JSON, for example `{"mode":"unattended","source":"env CLAUDE_CODE_SESSION_ATTENDED=0"}`. The first signal present wins:

| Order | Signal | Mode |
|---|---|---|
| 1 | `--unattended` or `--interactive` on the command, for example `/conduct --unattended new ...` | as given |
| 2 | `CONDUCTOR_UNATTENDED` in the environment or the `env` block of `settings.json`: `1`/`true`/`yes`/`on` or `0`/`false`/`no`/`off` | as given |
| 3 | `CLAUDE_CODE_SESSION_ATTENDED`, which Claude Code sets to `0` under `claude -p` and `1` in a terminal session. A `0` counts only when `CLAUDE_CODE_ENTRYPOINT` is `sdk-cli` or unset: a host that drives Claude Code over stream-json for a person (an IDE extension, for example) can report `0` while that person can still answer, so it stays interactive unless `CONDUCTOR_UNATTENDED=1` or `--unattended` says otherwise | `0` unattended, `1` interactive |
| 4 | `CLAUDE_CODE_ENTRYPOINT=sdk-cli` (Claude Code's print mode) | unattended |
| 5 | nothing set | interactive |

If the script cannot run (for example, the operator's permissions refuse it), the conductor uses the flag if one was given. Otherwise it treats a session without the AskUserQuestion tool as unattended, because Claude Code does not offer that tool under `claude -p`.

When Claude Code sets `CLAUDE_CODE_SESSION_ID` (it equals the session id hooks receive), the script adds it as `session_id`, and the conductor records it in `run_mode.session_id`.

The mode is decided again on every `resume`, so a workflow started in a terminal can be finished headless. `run_mode.decisions` is kept across resumes.

To let an unattended run execute the two scripts without a permission prompt, allow them in your own `settings.json`, as with the other conductor scripts (`commands/conduct.md`, Tool Pre-Approval).

## Missing Section 3.6 (Intent Engineering)

Phase 1 step 4b runs `scripts/intent-intake.py --prd <BRD> --mode <mode>`:

| Section 3.6 | Interactive | Unattended |
|---|---|---|
| present and complete | `parse`: read it | `parse`: read it |
| missing, or some of objectives, trade-offs, delegation boundaries and hard limits not filled | `ask`: ask the operator for the missing parts (unchanged behaviour) | `derive`: never ask; use `derived_intent` |

The derived block comes from the PRD itself, and the same PRD always gives the same block:

- `objectives` come from the sections headed objectives or goals, then success criteria or KPIs, then the purpose or overview. Each is ranked in document order, and a table's metric or target column becomes its `signals`.
- `users` come from the personas, users and stakeholders sections.
- `hard_limits` come from the constraints, security, compliance and privacy sections, plus three baseline limits: no hardcoded secrets, no force push to main, and no placeholder implementations.
- `prohibited_behaviors` come from the out-of-scope section ("Building out-of-scope item: ...").
- `trade_offs` and `delegation_boundaries` are conservative defaults: security beats speed, thoroughness beats velocity on authentication, authorization and data handling, and nothing is added beyond the PRD's scope. These defaults are listed in `derived_from`.

The block is marked `derived: true` and carries `derived_from` (the PRD headings used), `derived_fields`, `sign_off_required: true` and `derivation_notes` (for example, that the PRD names no users). When Section 3.6 is only partly filled, the parts it does fill are kept, and only the missing parts are derived. The same holds for `users` and `prohibited_behaviors`: when Section 3.6 fills them under their own heading (listed in `section_3_6.also_filled`), they are kept as written and not derived. The PRD is read as text only: nothing from it is executed or put on a command line, and each copied item is cut to 300 characters.

### Starting from a PRD file (`/conduct new --prd`)

`scripts/prd-intake.py` checks a `--prd` file's sections before anything starts (`commands/conduct.md`). A missing or empty `3.6`, `3.6.1`, `3.6.2`, `3.6.3` or `3.6.4` never fails that check, in either mode: those five parts are the one exception. Each is reported on a `PRD-INTENT-MISSING` warning line, and the check passes if every other section is there. In unattended mode each part is also reported on a `PRD-INTENT-TO-DERIVE` line and `prd_intake.intent_to_derive` lists them; step 4b then derives them as described above. In interactive mode `prd_intake.intent_to_ask` lists them; step 4b's `intent-intake.py` returns `ask` and the operator is asked for the missing parts. Every other missing or empty section still fails the check in both modes. The intake hook decides the mode with `scripts/run-mode.sh`, using the `--unattended` or `--interactive` word wherever it appears in the arguments (both given counts as interactive); if the script cannot run, the hook treats the run as interactive. For a CI gate, pass `--mode unattended` to `prd-intake.py check`.

## A security finding that stays open

A HIGH security finding that is still open when a review gate reaches its cap before Phase 3 does not end an unattended run (conductor-kernel 0.5.0, `docs/UNATTENDED.md` there):

1. The gate gets one repair round, once per run. A CRITICAL finding still stops the run.
2. Still open, the finding is a **must-fix**: the run goes on and builds the app, and the release stays refused. The gate `spec_alignment` stops the run instead.
3. A design rule with a failing test has to name each must-fix before Phase 3 starts. If no test can show it, the run ends there.
4. In Phase 4 the gate's own reviewer checks the finished code: the closing review, at most 2 per gate and 6 per run. Only that closes a must-fix; no exception waives it.
5. If it is still open after that, the run ends with the release refused, and the final report names it. The proof dossier lists every must-fix, open or closed.

Attended runs do not change.

## A false alarm in the hardening loop

A finding of critical, high or medium severity in the project's files has to be fixed; no reason of an agent replaces the fix. For a scanner that often raises false alarms, an agent may propose a written reason (`hardening-verdict.py propose`), and the run goes on. Findings about the whole repository, such as a missing licence, do not stop the run either. The release gate lists all of them and stays refused until they are fixed or the reasons are committed as exceptions with a name (`hardening-verdict.py confirm <project>` asks for it at a terminal). The gate checks the entry, not who wrote it. README, "What the hardening loop lets through", has the whole rule.

A STANDARD or MAJOR release for which no Code Hardener scan took place is refused, too, until an entry with a name and a reason for exactly that version is committed (`hardening-verdict.py confirm <project> --no-scan <X.Y.Z>` asks for them at a terminal). Agents are told never to write that entry; the gate does not check who wrote it.

Where Code Hardener did not cover a category, the release gate's own scanners (`semgrep`, `gitleaks`, `trivy`) decide by the same severities: an open critical, high or medium finding refuses the release until it is fixed or an exception with a reason and a name is committed.

## Ask points

Each place in the prompts where the conductor or an agent would ask, confirm with, escalate to or wait for a person is listed in a table. For conductor-dev the table is `data/unattended-ask-points.json`; the kernel's own points are in conductor-kernel `lib/unattended-ask-points.json`. Each entry has one of three behaviours:

- **default**: the run continues with the documented default. The conductor appends `{ask_point, behaviour, decision, at, phase}` to `run_mode.decisions`.
- **hard_stop**: used only for a risky action. Allowed risks are `destructive`, `security`, `hard_limit`, `human_only`, `spend`, `operator_only_command`, and `no_input` (nothing to build). The action is not taken. The conductor sets `run_mode.stopped` to `{ask_point, reason, at}`, commits the state (not after a refused release candidate gate), writes the final report and stops.
- **not_an_ask**: the wording matched, but nothing waits on a person. Examples are a tool grant, a rule that restates the unattended behaviour, and a prompt sent to a model.

If the conductor meets an ask point the table does not list, it takes the most conservative option that stays inside the PRD's scope and hard limits, records it as `unclassified`, and continues.

Failure is never turned into success. A step that runs out of remediation attempts, a validation error and a scan that could not run all leave their gate unsatisfied, and the final report names them, each as `gate skipped: <gate>: <status>: <reason>`.

Two mechanisms enforce this:

- `tests/test-unattended-ask-points.py` scans `agents/`, `commands/`, `lib/`, `skills/` and `workflows/` with a list of the phrasings these prompts use to ask, confirm with, escalate to or wait on a person. It fails on any matching line that no entry covers, so a new ask point written in one of those phrasings fails CI until someone classifies it. It also fails on a stale entry, on a hard stop without an allowed risk and a reason, and on an id missing from this page. The phrase list is a heuristic: an ask worded in a way it does not know passes the test, and at run time the conductor's `unclassified` rule (most conservative option, recorded) covers it. Extend the list when you find one.
- `hooks/scripts/ask-guard.sh`, a `PreToolUse` hook on AskUserQuestion, refuses the tool in an unattended conductor workflow and points the agent at this table. It acts only when a `conductor-state.json` exists at or above the working directory, so `CONDUCTOR_UNATTENDED=1` in your settings never blocks questions in unrelated sessions. Inside a workflow it refuses when the environment says unattended, or when the state records `--unattended` given in this session (`run_mode.source` `flag --unattended` and `run_mode.session_id` equal to the current session). A state written by a headless run never blocks a question in an interactive session, including a `--continue` or `--resume` of that same session; `CONDUCTOR_UNATTENDED=0` always lets questions through, and so does `--interactive` given in this session (`run_mode.source` `flag --interactive` with the current session id), whatever the environment says.

## Final report and sign-off

An unattended run always ends with a report that lists, for human sign-off:

- a derived intent block, with its `derived_from` sections and `derived_fields`;
- every entry in `run_mode.decisions`;
- `run_mode.stopped`, if the run stopped.

This sign-off happens after the work. It is the only human step an unattended run expects.

An unattended headless run that ends unfinished without `run_mode.stopped` is no success: the kernel's `Stop` hook asks the conductor once to go on or to say why not, and then records `run_mode.abnormal_end` (time, session, phase). If the run simply goes on, the dated record stays; the first stop after the run is finished or explained (`run_mode.stopped`) removes it. A finished run has `workflow_status` `completed`.

## The table

| Ask point | Where | What it waits for | Unattended | What happens |
|---|---|---|---|---|
| `conductor-tool-grant` | `agents/conductor.md` | Grants the AskUserQuestion tool to the conductor. | not_an_ask | A tool grant. Each use is governed by the other entries; hooks/scripts/ask-guard.sh refuses the tool in unattended mode. |
| `run-mode-rules` | `agents/conductor.md` | Nothing: the RUN MODE section uses the tool's absence as a signal. | not_an_ask | Describes run-mode detection; it waits on nobody. |
| `run-mode-never-ask` | `agents/conductor.md` | Nothing: the rule that forbids asking in unattended mode. | not_an_ask | Restates the unattended rule; it waits on nobody. |
| `run-mode-dispatch-banner` | `agents/conductor.md` | Nothing: the dispatch banner and the hook backstop. | not_an_ask | Restates the unattended rule; it waits on nobody. |
| `delegation-human-in-loop` | `agents/conductor.md` | Confirmation before dispatching a task the intent lists as human_in_loop (for example dependency additions, API contract changes, database migrations). | default | Proceed. The task still passes every gate and review; record it in run_mode.decisions so the final report lists it for sign-off. |
| `delegation-human-only` | `agents/conductor.md` | A person to do a task the intent reserves as human_only (for example production deployments, security policy changes, license decisions). | hard_stop (human_only) | Never dispatched. Mark the task blocked, finish the work that does not depend on it, then stop with the reason and list the task in the final report. Reason: `UNATTENDED-HUMAN-ONLY`. |
| `delegation-hard-limit` | `agents/conductor.md` | Explicit approval for a task that touches an intent hard limit. | hard_stop (hard_limit) | Not executed. Mark the task blocked with the hard limit it touches, finish independent work, then stop with the reason. Reason: `UNATTENDED-HARD-LIMIT`. |
| `adoption-tier-raise` | `agents/conductor.md` | Whether to raise an adoption request above the MINOR default. | default | Keep MINOR, the documented adoption default, with tier_override false; record the scored tier it would have had. |
| `confidence-clarify` | `agents/conductor.md` | Clarification when decision confidence is 0.50-0.69 (below 0.50 the rule is to gather more information). | default | Do not pause. Gather what is missing from the PRD, the codebase or a research/analysis agent, then take the most conservative reading inside the PRD's scope and record it as an assumption. |
| `review-budget-overrides-escalation` | `agents/conductor.md` | Nothing: it names the old escalate-to-the-operator wording only to override it with the review budget. | not_an_ask | The review budget decides (PASS, REVISE, CARRY_FORWARD or STOP) in every run mode and waits on nobody. A step out of review rounds carries its findings forward as open items, or stops the run for a CRITICAL or security-critical one. Before Phase 3 an unattended run gives a security-critical one that is not CRITICAL a repair round instead; still open, it blocks the release, not the run. |
| `intent-missing` | `agents/conductor.md` | Objectives, trade-offs, delegation boundaries and hard limits when BRD Section 3.6 is missing or incomplete, including a --prd PRD the intake only warned about (prd_intake.intent_to_ask). Interactive: intent-intake.py returns action ask and the operator is asked. | default | Derive the intent with scripts/intent-intake.py (action derive) from the PRD's own goals, users and constraints; record it with derived: true, derived_from, derived_fields and sign_off_required: true; flag it in the final report for human sign-off. |
| `hard-limit-violation` | `agents/conductor.md` | A person after the critic finds a hard-limit violation. | hard_stop (hard_limit) | Halt the workflow with the evidence; nothing further runs until a person resumes it. Reason: `UNATTENDED-HARD-LIMIT-VIOLATION`. |
| `prohibited-behaviour-violation` | `agents/conductor.md` | A person after the critic finds a prohibited behaviour. | hard_stop (security) | Revert the changes, halt the workflow with the evidence, and stop. Reason: `UNATTENDED-PROHIBITED-BEHAVIOUR`. |
| `suspended-agent` | `agents/conductor.md` | Whether to reassign or unsuspend an agent the operator suspended. | default | Never unsuspend. Route the task to another agent the capability matrix lists for it; if none, mark the task blocked, continue independent work, and report it. |
| `prohibited-behaviour-kill` | `agents/conductor.md` | A person after an agent is killed for a prohibited behaviour. | hard_stop (security) | Kill the agent, log the event, halt the workflow and stop. Reason: `UNATTENDED-PROHIBITED-BEHAVIOUR`. |
| `phase-budget-exceeded` | `agents/conductor.md` | Whether to go on after a phase used more than its part of the token cap. | default | Go on. The hook refuses nothing, the cap of the run still holds, and the final report names the phase. |
| `budget-exceeded` | `agents/conductor.md` | A higher token cap after the run reached its cap. | hard_stop (spend) | Never raise the cap. Save the state, say that the run is paused and how to resume it, and stop. Reason: `UNATTENDED-BUDGET`. |
| `brd-or-description` | `agents/conductor.md` | The BRD path or a project description at the start of an orchestration. | default | Take the PRD path or the description from $ARGUMENTS. With neither, the empty-arguments hard stop (conduct-no-input) applies. |
| `conduct-tool-grant` | `commands/conduct.md` | Pre-approves the AskUserQuestion tool for /conduct. | not_an_ask | A tool grant. Each use is governed by the other entries; hooks/scripts/ask-guard.sh refuses the tool in unattended mode. |
| `conduct-empty-with-state` | `commands/conduct.md` | What to do when /conduct runs with no arguments and a workflow exists. | default | Resume the workflow (never reset). |
| `conduct-no-input` | `commands/conduct.md` | A project description when /conduct runs with no arguments and no workflow exists. | hard_stop (no_input) | Nothing to build: stop with the reason before any state is written. Reason: `UNATTENDED-NO-INPUT`. |
| `conduct-new-no-description` | `commands/conduct.md` | A description after `/conduct new`. | hard_stop (no_input) | Nothing to build: stop with the reason before any state is written. Reason: `UNATTENDED-NO-INPUT`. |
| `conduct-reset-confirm` | `commands/conduct.md` | Confirmation before deleting conductor-state.json. | hard_stop (destructive) | Do not delete anything; stop with the reason. Reason: `UNATTENDED-DESTRUCTIVE`. |
| `skill-publish-slug` | `commands/conduct.md` | A slug for `/conduct skill publish`. | hard_stop (operator_only_command) | Do not publish; stop with the reason. Reason: `UNATTENDED-OPERATOR-COMMAND`. |
| `promote-skill-patch-approve` | `commands/conduct.md` | The operator's APPROVE or REJECT for a skill patch, typed at a terminal. | hard_stop (operator_only_command) | Never applied unattended. Without a terminal on stdin the kernel script exits 1 without deciding; report that and stop. Reason: `UNATTENDED-OPERATOR-COMMAND`. |
| `promote-skill-patch-never-auto` | `commands/conduct.md` | Same decision as promote-skill-patch-approve. | hard_stop (operator_only_command) | Never applied unattended; stop with the reason. Reason: `UNATTENDED-OPERATOR-COMMAND`. |
| `promote-skill-patch-background` | `commands/conduct.md` | The operator's approval of a skill patch (background paragraph). | hard_stop (operator_only_command) | Never applied unattended; stop with the reason. Reason: `UNATTENDED-OPERATOR-COMMAND`. |
| `promote-skill-slug` | `commands/conduct.md` | A slug for `/conduct promote-skill`. | hard_stop (operator_only_command) | Do not promote; stop with the reason. Reason: `UNATTENDED-OPERATOR-COMMAND`. |
| `promote-skill-approve` | `commands/conduct.md` | The operator's APPROVE or REJECT for a skill promotion, typed at a terminal. | hard_stop (operator_only_command) | Never promoted unattended. Without a terminal on stdin the kernel script exits 1 without deciding; report that and stop. Reason: `UNATTENDED-OPERATOR-COMMAND`. |
| `promote-skill-never-auto` | `commands/conduct.md` | Same decision as promote-skill-approve. | hard_stop (operator_only_command) | Never promoted unattended; stop with the reason. Reason: `UNATTENDED-OPERATOR-COMMAND`. |
| `promote-skill-background` | `commands/conduct.md` | The operator's approval of a skill promotion (background paragraph). | hard_stop (operator_only_command) | Never promoted unattended; stop with the reason. Reason: `UNATTENDED-OPERATOR-COMMAND`. |
| `token-cap-question` | `commands/conduct.md` | Whether to go on with the default token cap, a lower cap or a smaller tier. | default | Ask nobody (the script prints ASK-TOKEN-CAP: no): the default cap holds, and the run's first output says so. |
| `service-check-question` | `commands/conduct.md` | Whether to go on when Code Hardener or the second-model reviewer cannot be used in this run. | default | Ask nobody (the script prints ASK-SERVICES: no): go on, record it in run_mode.decisions, and name what will be not verified in the first output and the final report. Every gate still blocks. |
| `spec-alignment-ambiguous` | `commands/conduct.md` | Answers to the spec-alignment reviewer's AMBIGUOUS items (canonical kernel block). | default | Re-dispatch the architect once with the ambiguous items and the instruction to resolve each from the BRD, or else take the most conservative reading inside the PRD's scope; record the resolutions in spec_alignment.issues and run_mode.decisions. Then the reviewer reviews again: only its recorded ALIGNED opens Phase 3. |
| `readback-questions` | `commands/conduct.md` | Answers to the implementer's readback questions (canonical kernel block). | default | Answer each question from the BRD, architecture and specs; where they are silent, give the most conservative answer inside the PRD's scope and record it in builder_readback and run_mode.decisions. |
| `gemini-verdict-escalate` | `commands/conduct.md` | A decision after a second Gemini FAIL (canonical kernel block). | default | Mark the step failed with all findings, continue independent work and report it. The failed validation keeps the gate unsatisfied; it is never recorded as a pass. |
| `gemini-error-pause` | `commands/conduct.md` | A decision when Gemini validation errors (STANDARD pauses, MAJOR/CRITICAL blocks). | default | Do not pause. Record the verdict as ERROR (never a pass). STANDARD continues with the error listed in the final report, and the release waits: before the release gate the run repeats each such validation once, and the gate refuses (`second_review`) while one has no verdict; at MAJOR/CRITICAL the step stays blocked and is reported like a failed gate. |
| `remediation-attempt-3` | `commands/conduct.md` | A decision after a third failed remediation attempt (canonical kernel block). | default | Mark the step failed with the full finding history, continue independent work and report it; the gate stays unsatisfied. |
| `remediation-loops-exhausted` | `commands/conduct.md` | A decision after two remediation loops leave findings open (canonical kernel block). | default | Mark the step failed with the unresolved findings, continue independent work and report it; the gate stays unsatisfied. |
| `max-retries` | `commands/conduct.md` | A decision after two retries of a failed dispatch or a Gemini remediation loop. | default | Move the task to failed_tasks with its history (the retry policy's dead-letter path), continue independent work and report it. |
| `adversarial-review-prompt` | `workflows/adversarial-review.js` | Nothing: text of a prompt sent to a review model. | not_an_ask | Asks a model, not a person; it waits on nobody. |
| `builder-tool-grant` | `agents/conductor-builder.md` | Grants the AskUserQuestion tool to the builder. | not_an_ask | A tool grant. Each use is governed by the builder entries; hooks/scripts/ask-guard.sh refuses the tool in unattended mode. |
| `builder-low-confidence` | `agents/conductor-builder.md` | Clarification for a low-confidence plan step. | default | Resolve it from the BRD, architecture and specs, else take the most conservative option inside the PRD's scope and list it under Assumptions. |
| `builder-uncertain` | `agents/conductor-builder.md` | Clarification before an uncertain plan step can run. | default | Resolve it from the BRD, architecture and specs; if it still cannot be resolved, the step is not implemented and is reported as blocked, and the plan continues with the steps that do not depend on it. |
| `builder-plan-approval` | `agents/conductor-builder.md` | Approve, modify, reject or clarify the builder's plan (plan-only mode), including approval gates on security-critical steps. | default | The plan counts as approved after the builder resolves its questions as assumptions; approval gates on security-critical steps are listed for the final sign-off instead of waiting. |
| `builder-plan-clarify-action` | `agents/conductor-builder.md` | The clarify action offered with the builder's plan. | default | Not offered: the builder resolves its questions as assumptions (builder-plan-approval) and the plan counts as approved. |
| `frontend-style-choice` | `agents/conductor-frontend-designer.md` | The choice of visual direction (options A-C). | default | Pick the option that best fits the PRD's users, brand and UI/UX sections, say which cues decided it, and proceed; the choice is listed for sign-off. |
| `architect-clarifying-questions` | `agents/conductor-architect.md` | Purpose, users, pages, flows, data, interactions and edge cases of a feature. | default | Answer each from the BRD/PRD; list every answer the BRD does not give under Assumptions. |
| `architect-scope-confirm` | `agents/conductor-architect.md` | Confirmation of the feature scope. | default | Scope counts as confirmed exactly as the BRD states it; nothing the BRD does not ask for is added. |
| `architect-scope-add-remove` | `agents/conductor-architect.md` | Additions or removals to the confirmed scope. | default | None: the scope stays as the BRD states it. |
| `architect-unattended-rule` | `agents/conductor-architect.md` | Nothing: the architect's unattended rule. | not_an_ask | Restates the unattended behaviour; it waits on nobody. |
| `code-reviewer-template-injection` | `agents/conductor-code-reviewer.md` | Nothing: a security check on user-controlled data. | not_an_ask | A review checklist item; it waits on nobody. |
| `doc-gen-api-handoff` | `agents/conductor-doc-gen.md` | Whether to hand API documentation to conductor-api-docs. | default | Yes: report the recommendation; the conductor dispatches conductor-api-docs for the API endpoints. |
| `refactor-what-to-refactor` | `agents/conductor-refactor.md` | What code to refactor. | default | Refactor exactly the scope the dispatch prompt names; with no scope named, report that and change nothing. |
| `setup-tool-grant` | `agents/conductor-project-setup.md` | Grants the AskUserQuestion tool to project setup. | not_an_ask | A tool grant. Each use is governed by the setup entries; hooks/scripts/ask-guard.sh refuses the tool in unattended mode. |
| `setup-checklist` | `agents/conductor-project-setup.md` | Project name, type, stack, UI, compliance needs and BRD location. | default | Take each answer from the PRD or the description; record every answer it does not give as an assumption. |
| `setup-intent-questionnaire` | `agents/conductor-project-setup.md` | The intent questionnaire (objectives, trade-offs, delegation boundaries, hard limits). | default | Same as intent-missing: scripts/intent-intake.py derives the block from the PRD (derived: true, derived_from, sign_off_required: true); without a BRD file the 3.5.3 defaults are used and marked derived. |
| `qa-review-critical-single` | `agents/conductor-qa-review.md` | Whether a CRITICAL finding raised by one of three reviewers is real. | default | Treat it as MUST FIX. If it cannot be fixed within the remediation limits, the gate stays unsatisfied and the finding is listed for sign-off. |
| `qa-review-high-security-single` | `agents/conductor-qa-review.md` | Whether a HIGH security finding raised by one of three reviewers is real. | default | Treat it as MUST FIX. If it cannot be fixed within the remediation limits, the gate stays unsatisfied and the finding is listed for sign-off. |
| `qa-review-escalated-section` | `agents/conductor-qa-review.md` | A decision on escalated single-reviewer CRITICAL findings (report section). | default | Same as qa-review-critical-single: MUST FIX; if unfixed within the limits the gate stays unsatisfied and the finding is listed for sign-off. |
| `qa-scan-auth-missing` | `agents/conductor-qa.md` | Scanner authentication config when none is found. | default | Do not scan without identity and do not ask. Report the scan as NOT RUN (reason: no scanner auth config), never as a pass, so the gate it feeds stays unsatisfied and the final report names it. |
| `review-cap-escalation` | `agents/conductor.md` | The operator's answer to a review-budget escalation at a gate's cap (accept the open items, authorize one more round, or stop). | default | Ask nobody and do not run review-budget.py answer (it refuses in an unattended run): the decision line stands, CARRY_FORWARD continues with the findings as open items (unless a phase exit needs the reviewer's passing verdict, where the run ends) and STOP ends the run. Before Phase 3 a stop-level finding that is not CRITICAL gets one repair round first; still open, it is a must-fix: the run goes on and the release stays refused until a closing review confirms the fix. |
| `conduct-budget-verdict-exit` | `commands/conduct.md` | Whether to accept open items as a gate's verdict when a phase exit needs the reviewer's passing verdict and the review loop ended without it. | default | Ask nobody: the exit stays blocked and the run ends at that exit with the open items in its report. |
| `conduct-review-budget-escalation` | `commands/conduct.md` | The operator's answer to a review-budget escalation (accept the open items, authorize one more round, or stop). | default | Ask nobody: the review-budget decision line stands (CARRY_FORWARD continues with the findings as open items unless a phase exit needs the reviewer's passing verdict, where the run ends; STOP ends the run), and review-budget.py answer refuses. Before Phase 3 a stop-level finding that is not CRITICAL gets one repair round first; still open, it blocks the release, not the run, until a closing review confirms the fix. |
| `conduct-review-backlog-acceptance` | `commands/conduct.md` | The operator's acceptance of a review-backlog item instead of a fix. | default | No acceptance (review-budget.py backlog close refuses it): the item is fixed in the one batch; an item still open after it is an open item in the final report and the exit proceeds. |
| `conduct-spike-approval` | `commands/conduct.md` | Approval for a spike probe that is remote or risky. | default | The probe is not run: the spike evidence records it as not run with its reason, and the assumption stays unverified. |
| `conduct-scope-freeze-classification` | `commands/conduct.md` | Whether a CRITICAL or HIGH finding found after the scope freeze is new scope. | default | Ask nobody: the finding is admitted and handled in this run; a finding below HIGH that is new scope becomes a follow-up. |
| `conductor-finding-drop` | `agents/conductor.md` | The operator's choice to drop a HIGH review finding that was wrong, instead of closing it with a test. | default | Ask nobody: the kernel keeps no such answer in an unattended run. The gate stays unsatisfied, the finding is listed as open in docs/OPEN-ITEMS.md and the final report, and the run ends at that exit. |
| `conductor-budget-verdict-exit` | `agents/conductor.md` | Whether to stop the run or, when the escalation offers it, authorize one more review round, when a phase exit needs the reviewer's passing verdict and the review loop ended without it (an operator's answer never stands in for that verdict). | default | Ask nobody: when the verdict was withheld for backlogged findings, that gate's backlog batch and re-review run first; if the verdict is still missing, the exit stays blocked and the run ends at that exit with the open items in its report. |
