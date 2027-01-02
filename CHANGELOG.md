# Changelog

All notable changes to this plugin are documented here. Format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## 1.13.1 — 2027-01-01

Now requires conductor-kernel 0.7.2 or a later 0.7.x (`^0.7.2`). Upgrade the kernel first. With an older kernel no STANDARD or MAJOR run gets past Phase 2; the start of a run and the refusal say so.

### Changed

- **The texts no longer suggest that a person's approval is checked where it is not.** They say what happens: a question to the person, or a stated name and reason. A finding dropped by an answer is now listed as "dropped, by a recorded answer".
- **A spec-alignment review with only LOW or INFO findings is ALIGNED; one with a MEDIUM or higher is DRIFT.** The LOW and INFO findings wait in the review backlog until the Phase-4 exit. The gate takes ALIGNED only when the critic's last recorded review says it, so an AMBIGUOUS answer needs a second review. A run that is in Phase 2 during the upgrade may be asked for that review once; the message says how. A MEDIUM is fixed in one batch and closed by the next review, not by another round.
- **A run says at the start what it cannot verify.** From STANDARD on, `/conduct new` checks Code Hardener and the second-model reviewer once. With a person there it asks whether to go on; an unattended run goes on and records it. A reviewer that cannot run is not dispatched again until one repeat before the release gate. All gates block as before.
- **The state file can say that an unattended run ended unfinished without a reason** (`run_mode.abnormal_end`, written by conductor-kernel). A finished run sets `workflow_status` to `completed`.
- **The catalog of this repository installs conductor-kernel 0.7.2.**
- **New overview picture, technical briefing and slide deck.** They describe 1.13.0 (before: 1.2.10). The video is still the one for 1.2.10. The slide heading "Build only what was approved" means the version whose hash you give; no approval is checked.

## 1.13.0 — 2026-12-29

Now requires conductor-kernel 0.7.0 or a later 0.7.x (`^0.7.0`), which brings the budget per phase and the run report. Upgrade both plugins together.

### Added

- **The conductor writes milestones and areas into its state file.** `phases_planned` holds the phases of the run; each task gets an `area`, an `estimate_hours`, `started_at`, `completed_at` and, when it is blocked, `waiting_for`; answered questions move from `open_decisions` to `decisions`; `releases` lists the versions. A status page can then show progress. The schema knows these fields; until now it refused some of them.
- **The final report says what the run did.** It holds the gates that did not run with their reasons, the models, the largest contexts and the documents that no agent read. A gate that was not reachable is recorded with its reason at every tier; STANDARD and MAJOR still stop there.
- **A phase over its token budget is escalated**. Unattended, the run goes on and the final report names the phase.

### Changed

- **The performance phase fits the need.** `scripts/performance-size.py` looks for the words of a performance target in the PRD and in the tracker's requirements. With one, at tier MAJOR, or in doubt, the full phase runs as before. Otherwise `conductor-performance` does one concurrency check of the main write path, or of the main read path when nothing is written. The step is not left out.
- **The catalog of this repository installs conductor-kernel 0.7.0.**

### Fixed

- **A state file reached through a link is judged by the record of the real file.** With `conductor-state.json` in one folder linked to the one in another, the phase hook kept a second phase record beside the link, and looked for a second run and for uncommitted changes only there. It now keeps one record, beside the real file, and checks both folders. Of a record that an older version left beside such a link, only the evidence that phase 6 was entered still counts, so the next write through the link is judged from the first phase again. The state file that was just written through the link is no uncommitted work. Limit: this holds for a target named `conductor-state.json` or `workflow-state.json`; a target with another name still counts as uncommitted work.
- **The compliance documents name a skipped Code Hardener scan's reason only when there is one.** A version, reason or name without a letter or digit was printed as if a person had given it. `templates/conductor-prefill.py` now says that no person's reason is recorded.
- **Very many audit alerts at once are shown.** The hook then said that the text of the alert could not be read. It shows the first three.

## 1.12.0 — 2026-12-29

### Changed

- **`trivy` alone decides whether a Code Hardener scan covers the dependencies.** A `grype` that did not finish, as with Code Hardener's standard image, which does not contain it, no longer takes the category away. Without a successful `trivy` the scan does not cover the dependencies.
- **A scanner that contradicts itself in a Code Hardener scan does not count as successful**: one listed more than once, or as done with an error or a reason for skipping it.
- **The tag message and `gate-result.json` name the scanners** that each category rests on.
- **The catalog of this repository installs conductor-kernel 0.6.2.**

## 1.11.1 — 2026-12-27

### Fixed

- **Hooks and scripts no longer load Python modules from the project.** A Python call inside a shell script looked for modules in the working folder first, so a file such as `json.py` or `jsonschema.py` in the root of the project was imported and run. These calls now start with `-I` or take the working folder out of the module path; the schema check still finds a `jsonschema` installed with `pip install --user`. A `PYTHONPATH` that you set yourself is still used by the calls without `-I`: when it names the project, or has an empty entry, modules are found there as before. `tests/test-python-isolation.py` checks every such call, also in the commands and agent instructions.
- **A Code Hardener scan that shows no result no longer replaces the recorded hardening verdict.** A scan with an unknown quality level, without a valid score, without scanner results, with a scanner that has no name, or whose own count does not fit its list of findings is no usable result for `scripts/rc-gate.py` now, as it already was for `scripts/hardening-verdict.py`. The recorded verdict and the local scanners decide then, and the findings that were read still refuse the release.
- **A secret of low or info severity stays open in the hardening verdict.** `scripts/hardening-verdict.py` dropped it by its severity, although the release gate refuses every finding of a secrets scanner until a person excepts it.
- **Exceptions proposed during the hardening loop no longer stop it.** They are written after the checkpoint's first look, so the checkpoint reported `.conductor/rc-gate.json` as an unexpected change. Step 6 of the loop now puts that file on the list, and it is committed with the fixes.
- **The proof dossier names every scan report it leaves out.** Which scans count is read from `gate-result.json`, which no tag binds. A report of `semgrep`, `gitleaks` or `trivy` that the tagged manifest lists and that file does not count is now a gap.
- **A dossier can be made for a run with `workflow-state.json`, and for a release without a run's record.** `scripts/build-dossier.py` stopped without `conductor-state.json`. Of the two files it now reads the first that names a run; another tool's `workflow-state.json` is left alone. When neither names a run, it takes the newest tagged release, and it does without the gate's copy of the state only when the tagged manifest says that a person released without it.

## 1.11.0 — 2026-12-26

### Changed

- **A validation without a verdict blocks the release.** An unattended STANDARD run still finishes its build when an independent validation ends with ERROR or runs out of time, but `scripts/rc-gate.py` now refuses (new item `second_review`) until a later validation of the same agent, phase and step is a PASS or a PARTIAL of 70% or more. A verdict other than exactly `PASS`, `PARTIAL` or `FAIL`, such as `pass` or `APPROVED` in an older record, counts as no verdict, too. The rule covers every tier except TRIVIAL and MINOR, and a run whose tier is not recorded. `agents/conductor.md` and `/conduct rc` tell the run to repeat each such validation once before the gate. `phase` and `step` are to be written as text; a number with a decimal point counts as not recorded, because JSON reads 4.10 as 4.1. A `gemini_validations` that is not a list of validations is refused; a state file without one, or with an empty one, is only noted. The gate takes the level of the run (`tier`) and the list of its validations from the state file as it stands and cannot tell whether a validation took place. Lowering the level to MINOR turns this rule and the next one off, emptying the list turns this one off, and a state file that git ignores and that was deleted can leave no trace of the run. So whoever can edit the project's files can get around these rules: they guard against forgetting, not against intent.
- **A release without a Code Hardener scan needs a person's name and reason.** Until now a STANDARD or MAJOR run in which no scan took place was released with a note. `scripts/rc-gate.py` now refuses it, and also a run whose tier is not recorded, (`hardening_findings`) until the committed `.conductor/rc-gate.json` has `no_scan` with exactly this version, a reason and `confirmed_by`. The refusal prints the command that asks a person for them at a terminal: `scripts/hardening-verdict.py confirm <project> --no-scan <X.Y.Z>`. For a STANDARD or MAJOR release the tag message, `rc-manifest.json`, the gate's output, the proof dossier's list of gaps and the compliance pre-fill say that no scan took place, who skipped it and why. The entry waives no finding and no failed scan. TRIVIAL, MINOR and projects without a run keep the note. A name in a file is a statement, not proof of identity, and the limits of the rule above hold here, too.
- **An open medium finding of the local scanners blocks a release, too.** Where Code Hardener did not cover a category, `scripts/rc-gate.py` refused only critical and high findings of `semgrep` and `trivy`. It now also refuses medium ones (`critical_findings`): a `security-severity` from 4.0 to 6.9, the word MEDIUM or MODERATE, or `semgrep`'s WARNING. **A release that passed with 1.10.1 can now be refused.** Fix the finding, or have a person copy the entry that the refusal prints into `exceptions` of `.conductor/rc-gate.json`, with a reason and `confirmed_by`, and commit that file. Low and info findings do not refuse, as before. A file that `semgrep` could read only in part still refuses only when the ruleset has a CRITICAL rule; the note names it. A `security-severity` of `nan`, `true` or below 0 now counts as not stated, so a finding with nothing else that states its severity is refused as CRITICAL; before, it passed as low. More than 10 is CRITICAL, as before.
- **A release without the record of its run needs a person's name, and a decision about the scan.** The exception `run_state:missing@<id>`, for a run dropped on purpose, needed only a reason, so without the state file neither of the first two rules above applied. `scripts/rc-gate.py` now refuses it without `confirmed_by`. **An entry without a name that is already committed is refused from now on:** add the name, or copy the whole entry that the refusal prints. The run's tier is unknown then, so the release also needs a Code Hardener scan that counts or a `no_scan` entry for its version. The tag message, `rc-manifest.json` (`run_record`), the gate's output, and the proof dossier's list of gaps name the person and say that no validation record exists. The compliance pre-fill, when it runs, takes that from the manifest of the newest tagged release, unless `conductor-state.json` names a run of its own.

## 1.10.1 — 2026-12-26

### Fixed

- **The change log gets a valid entry when its hook inherits POSIX mode, `errexit`, `nounset` or `pipefail`.** With bash before 5.1, such as the one of macOS, an inherited POSIX mode gave entries in `.conductor/change-log.jsonl` that were invalid JSON and named neither the tool nor the file; an inherited `errexit` could leave the entry out. Entries already written that way are not repaired.
- A temporary file left by a stopped run could keep `scripts/hardening-verdict.py` from saving a new file, with the wrong advice to make the folder writable. The temporary file now has a random name.

## 1.10.0 — 2026-12-26

Now requires conductor-kernel 0.6.0 or a later 0.6.x (`^0.6.0`), which marks the law references an agent proposed and brings the Claude reviewer. Upgrade both plugins together.

### Added

- **A run can be tied to the PRD and design a person approved.** `/conduct new --prd <path> --expect-sha256 <hash>` and `--design <path> --expect-design-sha256 <hash>` refuse a file with another hash before anything starts, again on resume, and in the release candidate gate (new item `approved_sources`). The hashes are in the run's state, the tag and the dossier. A `/conduct` description that names one of these options with its hyphens is now blocked; write it without them. What this does not prove: `docs/APPROVED-SOURCES.md`.
- **A build with personal data shows its evidence beside the GDPR.** The architect may name the GDPR entries that a design rule's test gives evidence for, the post-architect critic checks each pair, and the dossier of the finished run (`scripts/build-dossier.py`) adds the table of every law the requirements cite. An agent proposes the references, and the dossier says so until a person confirms them; for references with no record of who chose them, the script's output says "origin not recorded". The dossier also holds a signed file, `law-references-without-a-mark.txt`, that names every reference not marked as proposed and says that no record shows whether a person confirmed it. A reference that a person confirmed gets no "confirmed" label: it is listed there as one without a mark. Whoever receives a dossier with a reference that an agent proposed needs bulletproof-compliance 0.4.0 or later to verify it. This needs conductor-kernel 0.6.0, which marks the references, and bulletproof-compliance 0.4.0, which has `bpc laws`: the conductor checks for both, and without either the run cites nothing. The table is evidence, not a legal opinion.
- **The independent validation no longer needs Google's `agy`.** With the matching conductor-kernel, a separate Claude process validates where `agy` is not installed. An installed `agy` that fails is still an ERROR; `CONDUCTOR_VALIDATOR=claude` chooses the Claude reviewer.
- **Reports name the reviewer.** The state schema has `validator` `agy` and `claude`, `validator_model` and `independence`; `scripts/rc-gate.py` notes in the release evidence who validated and what each reviewer said (a validation without a verdict is named as such), and the compliance pre-fill lists it. For Claude, however its name is written, they say "same model family as the builder".

### Fixed

- `scripts/rc-gate.py` recorded a wrong coverage figure, or none, for a Python project that measures coverage itself (`--cov` in pytest's `addopts`, or its own `coverage.Coverage`). The figure now comes from the gate's measurement or the project's, never from a mix, and `gate-result.json` says whose (`coverage_measured_by`). There is no figure when neither measured every test (pytest-xdist without `--cov`, for example), when a second `coverage.Coverage` was started during the tests or a test stopped or erased the one that was running or loaded other data into it (projects that test coverage tools do this), or when the project's code sets exclusions that its settings file does not have. The release is then not refused, but a note gives the reason; with `min_coverage` it is refused, because nothing shows that the minimum is reached. Three things are not always noticed, so the figure can be wrong: a measurement that is started or stopped in a separate program or another process (a spawned one, for example); a test that replaces Python's trace function (`sys.settrace`), which coverage.py itself cannot measure through; and a test that calls pytest-cov's own `cov_controller.pause()` and `resume()`. What `multiprocessing` children ran counts, too, when the project's coverage settings name that concurrency and the child ends by itself. A child of `with Pool(...)` is killed when the block ends, so its lines are usually missing without a note, and the figure is too low, unless the settings have `sigterm = true`, and sometimes even then; `close()` and then `join()` on the pool are the reliable way. The report uses the settings file of whoever measured. A minimum in the project's settings (`--cov-fail-under`) still fails the test run.
- The schema accepted only `gemini-cli` as `validator`, although the validator writes `agy`; now it accepts both.
- **The phase gate hook works when it inherits bash's POSIX mode.** With bash before 5.1, such as the one of macOS, it failed on every state write without giving a reason.

### Changed

- **The hardening loop passes when no real finding is open, not at score 1000.** `scripts/hardening-verdict.py` now decides, for `/conduct`, the workflow script and the release gate. An open critical, high or medium finding in the project's files stops the build. A false alarm of a scanner known for them needs a written reason, which an agent may propose and a person confirms before the release. A finding about the whole repository, such as a missing licence, does not stop the build but blocks the release. The score is only shown.
- **The release gate refuses open medium findings of Code Hardener, findings about the whole repository and reasons that nobody confirmed** (`hardening_findings`). It also refuses when the recorded scan does not count and the state file has no passed verdict for exactly the tagged code, with exceptions that the commit still has.
- **An exception in `.conductor/rc-gate.json` now needs `confirmed_by`**, the name of the person who decided it, when it is for a critical, high or medium finding or a secret. Existing entries without it waive nothing until a person adds the name; the refusal lists them and prints the way out. Its reason needs at least one letter or digit. This also holds for `sarif:` and `open_item:` entries.
- **A written reason covers only what its writer saw**: the same files, titles, lines and code. When a line moves, the reason is asked for again.
- **Uncommitted project files stop the hardening loop**, which names them, because a scan is tied to a commit. Files hidden by an index flag or `.git/info/exclude` count, too.
- **The scan before the release no longer waits for `CODEHARDENER_URL` to be set**, because the hardening loop does not either. A refusal prints the command that leads on.
- **A release without a Code Hardener scan says so** in the gate's notes and the tag message. That holds only for the two documented skips and a run without a hardening block; a scan that failed, an open verdict or any other status refuses the release, and a later start or skip keeps the scan that is recorded.
- **The release gate refuses a run whose state file lacks review rounds.** It compares the file with the kernel's own record of the rounds (`.conductor/runs/review-rounds.json`) and prints the kernel's `restore` command. Without a record of this run, the phase history or a recorded design test can still show that a run had reviews; the gate notes that nothing could be compared.
- **A resumed run that stopped in the hardening loop says at once what is missing**, without an agent or a new scan, when the code did not change. The verdict is kept in the state file that the release gate reads, also when that is `workflow-state.json`.

## 1.9.0 — 2026-12-25

Now requires conductor-kernel 0.5.0 or a later 0.5.x (`^0.5.0`), for the repair round. Upgrade both plugins together.

**An unattended run no longer ends at a HIGH security finding before the code.** Before Phase 3 the review gate gets one repair round. If the finding is still open, the run builds the app and the release stays refused until a closing review confirms the fix. A CRITICAL still stops the run, and attended runs do not change.

### Added

- **The closing review in Phase 4**, before the design gate runs on the final commit: `agents/conductor.md`, REVIEW BUDGET, "Repair round and must-fix".
- **The proof dossier lists these findings**, open or closed, with the review that closed them and its commit (`must_fixes`, and `must-fixes.json` in the signed dossier). An open one is a gap.
- The state schema knows the gate status `repaired`, `repair_round`, `closing_rounds` and the cap hits `repair_round` and `must_fix`.

### Changed

- `scripts/rc-gate.py` says what to do about such a finding: fix it, then the closing review. No exception waives it.

### Fixed

- `scripts/rc-gate.py` let an open item with status `blocks_run` pass when its gate's history called the finding resolved. Such an item is now always refused.

## 1.8.0 — 2026-12-25

Now requires conductor-kernel 0.4.0 or a later 0.4.x (`^0.4.0`), for the token cap. Upgrade both plugins together.

**A run now has a token cap by default** (a STANDARD run 120M tokens). At the cap the run saves its state and pauses; it is not failed, and no gate is skipped. `--token-cap 200M` sets another cap, `--token-cap none` turns it off, and `/conduct resume --token-cap <n>` goes on with a paused run.

### Added

- **Tokens: an estimate before the run, one question on STANDARD and MAJOR, a count per phase in the final report, and a cap at which the run pauses** (`--token-cap 60M`, conductor-kernel `docs/TOKEN-BUDGET.md`). The conductor no longer guesses tokens or money.
- **Upgrading:** `cost_tracking.budget_limit_usd` no longer stops a run, because it compared guessed money. The field is still read into the audit event; set `--token-cap` or `CONDUCTOR_TOKEN_CAP` instead.
- `scripts/rc-gate.py` refuses a run that is paused at its token cap (`token_cap`).
- The audit event `workflow.tier_classified` (add it to `events_to_emit` to get it).

### Fixed

- `templates/conductor-prefill.py` no longer reports zero tokens and $0.00 for a run nobody counted.

## 1.7.0 — 2026-12-24

Now requires conductor-kernel 0.3.0 or a later 0.3.x (`^0.3.0`), for the design step. Upgrade both plugins together.

### Added

- **The release candidate gate records what a proof dossier needs.** Test runs get a folder for JUnit XML (`CONDUCTOR_JUNIT_DIR`), and
  the gate's own pytest run writes there. `rc-manifest.json` also lists these files, the recorded runs in `.conductor/runs/` and a copy
  of the run's state with this release's outcome. Recorded runs no longer make the working tree count as changed.
- **The gate refuses when a file that the design gate judged has changed since** (item `design`), and the tag message names each finding
  the operator dropped. It also refuses when `.conductor/runs/design-summary.json` is absent although the design gate
  judges the run: `design-status.json` says so, or the commit holds `.conductor/design.json` and tier and domain are
  judged. In every other run the result and the tag message say `design: no record`.
- **The gate refuses code that the design gate has not judged** (item `design`). It compares the kernel's code fingerprint of
  the commit with the one in `design-summary.json`, and needs the kernel for that (`CONDUCTOR_KERNEL_ROOT`, else the installed
  one). What the design gate named for review, such as a test changed after its failing run, is in the result and the tag message.
- `scripts/build-dossier.py`: the proof dossier of a tagged release candidate from what the run recorded, by script,
  with every gap named (`docs/BUILD-DOSSIER.md`). Needs `bpc` with `bpc dossier build --fingerprint`. New variables:
  `BPC_DOSSIER_KEY` and `BPC_DOSSIER_PUBLIC_KEY`. A dossier needs a release tagged by the gate of
  this version; an older or refused release gets only a list per requirement.

### Changed

- **Breaking: one run per folder.** When `conductor-state.json` and `workflow-state.json` both name a run, the phase hook blocks every write of either, as the kernel does from 0.3.0 on and the release gate from 1.6.0 on. The way out: move the state file of the finished run out of the project and commit that; when both go on, finish one first and keep the other's file outside the project until then. `hooks/scripts/lib/state_runs.py` is the same file in both plugins.
- **Breaking: the last phase on record counts only for the run it belongs to, and without one a write is judged from phase 1.** As in the kernel's 0.3.0, whose changelog says what you see and what to do: the first state write of a run that is under way during the update is judged so, once, and a run of tier MINOR or TRIVIAL writes its state once in phase 1. Deleting the record no longer skips a check, and nothing replaces that; the next writes can then still declare a lower tier or an earlier phase. The record is now `.conductor-cache/conductor_run_phase`. After a failed save the hook leaves `.conductor-phase-not-saved` beside the state file; the release gate does not count it as uncommitted. The audit event `gate_cold_start` is no longer sent.
- **The release gate knows more traces of a lost run:** `.conductor-phase-not-saved`, the audit queue and its snapshot, and the marks of the phases entered. When only one of these is left and no state file names a run, it refuses instead of tagging. For audit events that wait beside the state file it says how they get sent, and no longer asks to commit them.
- The documents no longer say that a phase gate cannot be passed over: the hook sees only `Write` and `Edit`, after the write has landed. The kernel's `docs/ADMINISTRATOR.md` lists its limits.
- **CI starts every test script in `tests/`.** Two new jobs run the ones no workflow started, with the pinned kernel and `bpc`. `tests/test-ci-starts-every-test.py` fails when a script is started by no workflow and is not listed with a reason.
- **One design step for security, privacy and acceptance, before the code.** Needs the kernel's design gate (kernel `docs/DESIGN-GATE.md`, not in 0.2.17). The CISO review returns its rules, the architect writes them with its own to `.conductor/design.json`, QA writes one test each and records them failing, and the kernel's hook refuses a state write into Phase 3 before that (what this does not close: that document's last section). This takes the place of a threat register, a rule list per spec and a test-plan document.
- **The builder's plan is the readback.** A `MODE: plan-only` dispatch writes a plan file, the conductor accepts it, and the implementing dispatch names it (`PLAN: <file>`). The plan file replaces the JSON plan and its second, presented form; confidence, alternatives, approval gates and open questions stay in it.
- A closed review finding names the test that failed before the fix (`commands/conduct.md` §2.9). In Phase 3 that test goes into a new test file, because the kernel's record is per file.
- `agents/conductor.md` holds the command that finds the kernel's `review-budget.py` once instead of five times; the other four use the path it prints.

### Fixed

- **A hook whose script is gone no longer blocks a prompt.** When a plugin update removes the running version in the middle of a
  session, its hook lines still run. Now each one says what was not checked, and asks for a restart of Claude Code.
- The state schema's `events_to_emit` and `docs/AUDIT-SINK-CONFIG.md` list `optional_phase_skipped`, `review_cap_hit` and `review_cap_stop`, which the hook and the emitter already sent; listing one raised a schema warning.

## 1.6.1 — 2026-12-22

No dependency change; still requires conductor-kernel 0.2.17 or a later 0.2.x (`^0.2.17`).

### Fixed

- **A Code Hardener scan without a result is reported as no result.** `workflows/hardening-loop.js` asks for the scan's status and converges only on a completed scan with a valid score and a known quality level. Otherwise it returns the new `noResult` (`{ iteration, reason }`) with `converged: false` and `finalScore: null`. The hardening loop in `commands/conduct.md` checks the status and the level before the score.
- **The interactive hardening loop sends an agent only to files inside the target repository.** The new `scripts/findings-in-repository.py` resolves symlinks and lists every other finding for the operator. The workflow's scan agent runs the same script, and the workflow still compares the paths itself. Neither loop sends an agent to a file in a `.git` directory any more, and the interactive loop reads up to 5000 findings instead of the first page.
- **`CODEHARDENER_URL` is printed only when it is just a host, port and path.** `scripts/codehardener-curl.sh` refuses any other URL, and one with the API key in it (percent-encoded too), without repeating it, for every request, for the new `url` command that the conductor uses, and for the session-start notice; the release candidate gate does not repeat such a value either. `workflows/hardening-loop.js` no longer takes `args.codehardenerUrl`: the scripts read the environment.
- **Every open finding is accounted for before the workflow converges.** The number of findings to fix, outside the repository, left out by severity or scanner, and not shown has to equal Code Hardener's total; a finding without an id, or with one that came before, does not count. A finding with an unknown severity counts as one to fix. `history` entries have the new `leftOut`.
- **Both loops use the Code Hardener project whose name and repository agree.** The new `scripts/codehardener-project.sh` creates it when there is none, and stops when several match or the list is not complete (more than 100 projects). Project and scan ids may have only letters, digits, `-` and `_`. A name such as `my%20app` is not taken for the folder `my app`.
- **Both loops commit with a script of their own,** the new `scripts/hardening-checkpoint.py`, in place of the git commands of 1.6.0, and the adversarial review commits its fixes before the new scan. The script commits only the files the fix agents changed, in the target repository. It leaves alone what somebody else has staged, and names a file that git ignores. A file in a repository inside the target, such as a submodule, goes to the operator. When a fix cannot be committed, or a file outside a submodule changed that no agent was given, the loop stops without a result instead of scanning again; the workflow lists these files in the new `notCommitted`. The script builds the commit itself, from `HEAD` and the repaired files, so nothing the operator has staged or a commit hook adds can get into it. A repaired file that already had uncommitted changes of the operator is committed whole: the commit message and the result (`mixed`, in the workflow `alsoOperatorChanges`) name it.
- **The loops never write to the operator's files around a commit.** When the project has commit hooks, every uncommitted file is stored first; without hooks only the files the loop repaired (uncommitted: changed, staged, or new and not ignored; of a symbolic link only the link). When it cannot be told whether there are hooks, all are stored. They are stored with their exact bytes, and with what is staged of them, as git objects that one commit object holds. No branch, tag or stash refers to it, and `git log` does not show it. When a file cannot be stored, no hook runs and nothing is committed. After the hooks the script compares. Whatever differs stays as it is, and the result names the file and the command that gives its text back under a new name; a hook or a person can have made the change, the script does not guess, and a program that a hook left running can change files later. A repaired file that is not as in the commit does not count as fixed, and the loop stops, also in an unattended run.
- **git's own cleanup removes what was stored, the script never does.** It stays for at least two weeks (`gc.pruneExpire`), and goes when git cleans up after that. Earlier only with a shorter `gc.pruneExpire` or a cleanup by hand (`--prune=now`). The hash is in the result (`saved`, in the workflow `savedFiles`) and in `conductor-hardening-list` in the git folder that all worktrees share: `git cat-file commit <hash>` lists the files, `git cat-file blob <hash>:files/<path>` shows one.
- **Private files: know where these objects go.** Cloning from a local path, or copying the project folder or its `.git` (a backup, for example), takes the stored files along, including uncommitted private files that are not ignored. A push, a bundle and a clone over the network do not. Whoever can read `.git` can read them, also when the file itself was readable only by you.
- **A stopped checkpoint holds up the next one until the operator has looked.** After one was stopped (killed, no power), a commit hook of it can still be running. So every later start in that worktree is refused, attended or not (in every worktree, when that one is gone), and the release candidate gate refuses, too (`clean_tree`). The message names the files that differ and how to get them back, or says that git has cleaned them up since. When it makes up for the missing index step, it also names another version of a repaired file that you had staged, and how to get at it. The operator goes on with `hardening-checkpoint.py <repository> --seen <hash>`, which removes nothing; both loops are told never to run it. When a worktree is gone whose checkpoint had made its commit and not yet updated git's index, the message names the commit and its files, and what to check in case the folder comes back. A list that is empty, damaged or cannot be read is refused as well, and so is git's record of a worktree when it cannot be read. A list that is missing cannot be told from a new project, and one that has lost whole lines at its end cannot be told from a shorter one, so nothing is refused then.
- **What is not stored:** files that git ignores or that are marked `assume-unchanged` or `skip-worktree`, files in a submodule or another repository inside this one, the conductor's own files, and what a `post-index-change` hook changes, which git also starts for a plain `git status`, before anything is stored. The same goes for a filter from git's settings (`filter.<name>.clean`, as Git LFS uses): git runs it when a repaired file is added, before anything is stored, so what it might change in other files is not covered. By git's documentation the script needs git 2.13 or later; only 2.54 was tested.
- **What is different from `git commit` in the loops' commits.** `pre-commit`, `prepare-commit-msg`, `commit-msg` and `post-commit` run as usual and can refuse; `commit.gpgsign` is followed. But a further file that a hook adds stays out of the commit and is named (`notes`, in the workflow `checkpointNotes`). When a `post-commit` hook amends or undoes the commit, the script reports it and repairs nothing. During a merge, rebase, cherry-pick or revert it commits nothing. `commit.cleanup` is not followed (lines with `#` stay in the message), hooks have no terminal, and git's automatic maintenance does not start. Only one checkpoint runs in a worktree at a time.
- **The files of a review round no longer stop a release.** `review-budget.lock`, the texts of an escalation, the evidence of a backlog item and the kernel's `audit-events.jsonl` stay in `.conductor-cache/`; the release candidate gate did not know these names and refused (`clean_tree`) until they were deleted. `round-findings.json` is now deleted by the conductor once the round is recorded. While it is there, the gate refuses and says that a review round was not recorded or ended with a stop (after a stop the file stays). A run of an earlier version left the file behind, too: delete it if its rounds were recorded.
- **Commands that the release candidate gate prints stand alone on a line of their own**, and those for git name the repository, so they can be copied as they are and used in any folder.
- **Version 1.6.0 -> 1.6.1** in `.claude-plugin/plugin.json`, `.claude-plugin/marketplace.json`, `docs/conductor-dev.cyclonedx.json`, README, CLAUDE.md and `docs/INSTALL.md`.

## 1.6.0 — 2026-12-22

No dependency change; still requires conductor-kernel 0.2.17 or a later 0.2.x (`^0.2.17`).

### Changed

- **The release candidate gate refuses on open HIGH findings too**, not only on CRITICAL ones: `security-severity` 7.0 or more, severity HIGH, `semgrep`'s ERROR, and Code Hardener's high. An exception in `.conductor/rc-gate.json`, by key and with a reason, works as before. Open items of the review budget still refuse at CRITICAL only: an unresolved HIGH finding of a review round is named in a note, with its id, and does not refuse yet. The refusal prints the missing exception entry of each HIGH finding to copy; its reason is empty and has to be filled in.
- **The rule "a Code Hardener scan counts only for exactly the commit it scanned" is loosened in one case.** A scan also counts for a later commit when every commit since then changed nothing but `.conductor/rc-gate.json`. Before, an exception for a Code Hardener finding could never be used: committing it moved `HEAD`, and a new scan gives every finding a new id. `gitleaks` reads every new version of that file; without `gitleaks`, or when a version is not plain UTF-8 text, the scan does not count. After a refusal `commands/conduct.md` leaves `conductor-state.json` uncommitted and starts no new scan for an exception: either would void it.
- **Every HIGH finding can be excepted.** A complete key may name a path with brackets, such as `app/[id]/page.tsx`, and a key that several findings share (one CVE in two packages of a file) waives them when it is listed once for each. A secret still needs a key of its own.
- **Files that a scanner could not read in full are named in a note**, in the gate's output and in `gate-result.json`, not only in the tag message.
- **Version 1.5.0 -> 1.6.0** in `.claude-plugin/plugin.json`, `.claude-plugin/marketplace.json`, `docs/conductor-dev.cyclonedx.json`, README, CLAUDE.md and `docs/INSTALL.md`.

### Fixed

- **The release candidate gate no longer passes a run whose state file is gone.** Without `conductor-state.json` its review
  budget check found no open finding, so an open one did not stop the tag. Now the gate reads `workflow-state.json` too. When both
  files name a run it refuses until the finished run's file is moved out of the project, and it refuses when one of them cannot
  be read. When neither names a run, these projects are refused from now on:
  - a project in whose history any commit touches `conductor-state.json`, even one that never held a real run, or that has
    other records of a Conductor run (`.conductor/design.json`, the kernel's records, the review budget's `docs/OPEN-ITEMS.md`);
  - a project where the gate cannot find out whether there was a run: a shallow clone (run `git fetch --unshallow`), a damaged
    repository, a git command that fails, warns or takes over two minutes, or a record or its folder that cannot be read.

  There are two ways out. Put the state file of the run back, or, for a run dropped on purpose (`/conduct reset`) or a project that never had one, commit the
  exception that the refusal names (`run_state:missing@<id>`) with a reason in `.conductor/rc-gate.json`; the tag shows it. The
  exception has to be renewed whenever another commit touches `conductor-state.json` or the records change, and it does not help
  where the gate cannot find out. A project whose state file names a run is not asked for its history, and one that never had a
  run is judged as before, with a note. **Not found:** in a clone, the gate only sees what git holds. Commit the state file, or run
  the gate where the run took place. Also not found is a run that left only a `workflow-state.json`, removed since: the gate does not
  look for that file in earlier commits, because other tools use the name. The note says both.
- **The release candidate gate refuses when the only `git` on `PATH` is inside the project or a virtual environment**, instead of
  running that one. It also refuses when git cannot list all ignored files that can reach the compliance report.
- **The release candidate gate gives its reason when `.conductor` or a folder above the project cannot be opened.** With Python
  3.13 or older it ended with a traceback; it made no tag then either.
- **An uncommitted change to a state file passes only as progress of the same run.** The tag is on the commit, so a state file that
  was deleted, emptied, moved or replaced by another run's without a commit is refused like any other uncommitted change. The refusal
  names the way out, also for a change that is staged and for a run without an id.
- **The loop and the project setup commit only their own files.** The interactive hardening loop and the first commit of a new
  project took everything that was uncommitted, new files included. Now each names its files, and every other uncommitted file
  is listed for the operator and left as it is, staged or not. The hardening workflow's commit no longer takes what was already
  staged. A repaired file that already had changes of the operator is still committed with them; the interactive loop says so
  before. The fix agents of both loops are told not to commit on their own. The interactive loop and the setup need git 2.25 or
  later for this.
- **A CRITICAL finding of a review round counts as open until a later round resolves it.** The gate counted it only once the
  rounds of its review were used up. Its key is `open_item:<phase>:<gate>:<id>`, as for
  the other open items from now on, and the refusal prints it. An exception with the short key `open_item:<id>` keeps working
  while only one finding has that id; when several do, it waives none and the refusal names the whole keys. A note asks to replace a short key that was used, because a
  later finding with the same id would be waived, too. A whole key may name an id with brackets, `*` or `?`, too. A run whose reviews ended with
  PASS is not affected: conductor-kernel gives no PASS while a CRITICAL finding is unresolved.

### Known limits

- **The hardening loops can still count a scan that failed as a pass**, as in every release so far: neither loop checks that Code Hardener's scan completed before it reads the score and the findings. A failed scan has no findings, so it can look clean. Check the scan's status in Code Hardener before you rely on such a pass. The release candidate gate is not affected: it accepts only a completed scan of the commit that it tags, or of an earlier one when only `.conductor/rc-gate.json` changed since. The fix is a separate change and follows.

## 1.5.0 — 2026-12-22

Requires conductor-kernel 0.2.17 or a later 0.2.x (`^0.2.17`): it adds `scripts/efficiency-guard.py` (foreground agents when headless).

### Changed

- All 19 agents set `autoCompactWindow: 150000`; a builder gets one spec and, when another builder follows, leaves a handoff file (MC-2). Models are unchanged. **Start the conductor with `claude --autocompact 150k`** (`docs/UNATTENDED.md`); `/conductor-dev:conduct` says so at the start, because a plugin cannot set it.
- `commands/conduct.md`: the canonical block is synced with the kernel (§2.10, §5).
- `agents/conductor.md`: a low context level no longer ends the run. The conductor saves its state and goes on through the compaction, as the kernel's context-management skill says.
- `agents/conductor-builder.md`, `agents/conductor.md`: a spec that an interrupted builder left at `implementing` can be taken again, and the conductor sets a `blocked` spec back to `spec_created` when the cause is gone. Before, no builder could take either, so the run could not end.
- **Version 1.4.2 -> 1.5.0** in `.claude-plugin/plugin.json`, `.claude-plugin/marketplace.json`, `docs/conductor-dev.cyclonedx.json`, README, CLAUDE.md and `docs/INSTALL.md`.

### Known limits

- **The hardening loops can still count a scan that failed as a pass**, as in every release so far: neither loop checks that Code Hardener's scan completed before it reads the score and the findings. A failed scan has no findings, so it can look clean. Check the scan's status in Code Hardener before you rely on such a pass. The release candidate gate is not affected: it accepts only a completed scan of the commit that it tags. The fix is a separate change and follows.

## 1.4.2 — 2026-12-22

Patch release. No dependency change; still requires conductor-kernel 0.2.16 or a later 0.2.x (`^0.2.16`).

### Fixed

- **A time limit in the release candidate gate ends the child processes too.** Tests, build and scanners each run in a session of their own, and a time limit or a signal to the gate (SIGTERM, SIGINT, SIGHUP, now also SIGQUIT) ends the whole process group. Before, a scanner's own child processes (`semgrep-core`) ran on after the limit. A test that opens `/dev/tty` finds no terminal any more, as in CI. SIGKILL to the gate does not reach them.
- **Clearer refusals from the scans.** A scan over its time limit names the limit and `CONDUCTOR_RC_SCAN_TIMEOUT`, a file that cannot be read is named, a refusal of `trivy` gives its version, and `gate-result.json` has semgrep's limit for one rule also when the scan fails.
- **Long lists no longer stop the tag.** The tag message lists at most 50 files of a kind and gives the number of the others, which are in `gate-result.json`; git reads the message from standard input, so its length is not limited by the system.
- **A secret in a merge commit counts as a copy only when its whole text is the same.** Before, only the first 50 lines were compared. When git cannot find the file under the name that `gitleaks` reports (a name that is not UTF-8), the finding of the merge counts on its own and needs its own exception.

### Changed

- **Version 1.4.1 -> 1.4.2** in `.claude-plugin/plugin.json`, `.claude-plugin/marketplace.json`, `docs/conductor-dev.cyclonedx.json`, README, CLAUDE.md and `docs/INSTALL.md`.

## 1.4.1 — 2026-12-22

Patch release. No dependency change; still requires conductor-kernel 0.2.16 or a later 0.2.x (`^0.2.16`).

### Fixed

- **The release candidate gate counts a scan only when its output proves that it is complete.** This holds for `semgrep`, `gitleaks`, `trivy` and Code Hardener's scanners; files that were only partly read and dependency files that were not checked are listed in the report and the tag message. README "Release Candidate Gate (on by default)" has the rules and the known limits. Newly refused: a shallow or partial clone, git before 2.31, a dependency file that is not in its format (JSON, XML, and TOML with Python 3.11 or later), a secret that only a merge commit adds, and a `semgrep` rule that does not finish within `CONDUCTOR_RC_SEMGREP_RULE_TIMEOUT` (600 seconds) for one file.

### Changed

- **Version 1.4.0 -> 1.4.1** in `.claude-plugin/plugin.json`, `.claude-plugin/marketplace.json`, `docs/conductor-dev.cyclonedx.json`, README, CLAUDE.md and `docs/INSTALL.md`.

## 1.4.0 — 2026-12-21

Requires conductor-kernel 0.2.16 or a later 0.2.x (`^0.2.16`).

### Changed

- **Review escalation, review backlog and the P1-P8 orchestration rules (efficiency proposals P1-P6, P8), with conductor-kernel 0.2.16.**
  - `agents/conductor.md` (REVIEW BUDGET): every finding goes in the round's findings file with the reviewer's severity; MEDIUM, LOW and INFO findings go to the kernel's review backlog and are never re-dispatched. At the cap the kernel prints `ESCALATE:`/`OPTIONS:`/`ESCALATION-ID:`: in an attended run the conductor asks the operator with those options and records the answer with `review-budget.py answer`; in an unattended run it asks nobody and the decision line stands. Before the Phase-4 exit it batches the backlog once and waits for `backlog check` to be CLEAR (an unattended run reports what is left as open items). A budget decision is never a gate verdict. Operator words, questions and evidence reach the commands as files passed with `--option="$(cat file)"`, never as shell source. With a kernel older than 0.2.16 there is nothing to escalate or batch and every finding counts, as before.
  - `commands/conduct.md`: the canonical block is synced with conductor-kernel 0.2.16 `lib/dispatcher-core.md` (review budget and escalation, backlog, review wave, spike, scope freeze, tests as plan, Gemini reviewer allowlist, phase timeline, bounded loops).
  - `schemas/conductor-state.schema.json`: `review_budget` equals the kernel's (escalations, authorizations, backlog), plus `phase_history`, `spike`, `scope_freeze` and `review_waves`.
  - `docs/CONFIGURATION.md`: `CONDUCTOR_REVIEW_BACKLOG_SEVERITIES`.
  - Unattended registry (`data/unattended-ask-points.json`, `docs/UNATTENDED.md`): the escalation, verdict-exit, backlog-acceptance, spike-approval and scope-freeze ask points; `max-retries` re-anchored on BOUNDED LOOPS.
  - `tests/test-review-escalation-prose.py` (new CI step, run against the pinned kernel): the prose, and the `answer` and `backlog check` commands exactly as written, run against a state the kernel escalated; operator text with quotes, `$( )` and backticks is recorded verbatim (words and question) and never runs, and so is reviewer text in the findings file passed to the round command as written; an unattended run's `answer` on a fresh pending escalation is refused and writes nothing; no reviewer text is pasted into a shell command (the findings file is written with the Write tool). Negative control: the 1.3.2 conductor prose with the 0.2.15 kernel fails all 29 checks.
  - `scripts/rc-gate.py`: the open-item statuses conductor-kernel 0.2.16 writes for an authorized extra round are understood: `reopened` is still open, and `resolved` closes an item only together with its gate's resolved history in the same round (a `resolved` status without it is refused, as any other status is), once per item (a recurrence marked resolved with the round that closed an earlier occurrence stays open), and a finding reported again after that round is a new open item. Fifteen new `tests/test-rc-gate.py` checks (malformed resolution data is a refusal, never a crash); the 1.3.2 `rc-gate.py` fails five.
- **Interface-level architecture and tests as plan (efficiency proposal P7).**
  - `agents/conductor-architect.md` (3.2.1): every feature and integration spec stays at the interface level (contracts, data shapes, module and file boundaries, acceptance criteria written to become tests) and has a "Security and failure modes" section: testable security rules and one row per new field or input (writer, reader, type, behaviour when absent or malformed, trust boundaries crossed). Both spec templates carry the table; the Trivy example fills it in, and its "Implementation Specification / Service Class" headings become "Interface Specification / Service Contract".
  - `agents/conductor-builder.md`: a shared TESTS AS PLAN section, loaded in implement-only and plan-and-implement mode. Acceptance tests and a negative fail-closed test per security rule are written and run red before the implementation; an already-passing test needs the code that meets it recorded; no red state is committed. Each test is committed with the task that makes it pass. The builder never weakens, skips or deletes one: it reports `TEST CHANGE REQUESTED`, and `agents/conductor.md` has QA compare the test with the spec; only a test that contradicts the spec is changed, otherwise the feature stays incomplete and goes to the final report. A builder stopped by a test change leaves the work uncommitted and lists it for the next dispatch; negative tests take a configurable target and test credentials and run, red run included, only against disposable service state. Plan-and-implement mode (test files do not count toward its 5-file limit) derives the criteria and rules in its quick analysis, writes them into its handoff for QA, and splits back when a security-critical rule is unclear.
  - `agents/conductor-qa.md` (2a): QA reviews the test code and checks each negative test against its guard in a disposable copy of the candidate commit (a clean worktree or `git archive` export, no ignored files), never in the checkout under review, with disposable service state and test credentials only (otherwise the check is recorded as unverified), then confirms the checkout's HEAD, staged and unstaged changes are unchanged. A test that stays green while the forbidden outcome happens is a HIGH finding that blocks sign-off; a run where the outcome did not happen or the test did not reach its assertion is inconclusive; an unverified or inconclusive check is a MEDIUM open item in the QA report.
  - `tests/test-tests-as-plan-prompts.py` (new CI step) pins each obligation as a whole sentence inside its section, and checks itself: weakening any of four obligations in memory fails the case that holds it. Against the 1.3.2 prompts all 12 cases fail.

## 1.3.2 — 2026-12-19

Patch release: release candidate gate fixes (#33, #28, #29, #30) and the interactive hardening loop in `commands/conduct.md` brought in line with `workflows/hardening-loop.js`. No dependency change; still requires conductor-kernel `0.2.15` or a later 0.2.x.

### Fixed

- **The release candidate gate can count Code Hardener's scan again (#33).** `scripts/rc-gate.py` counts a Code Hardener scan only when it records the commit being tagged, and the only scan `hardening.lastScanId` named was the hardening loop's, taken before the Phase 3 CISO fixes, the review rounds and the docs and state commits. With `CODEHARDENER_URL` set, the gate refused it every time (`scan … is of commit …, not the tagged commit …`) and fell back to local semgrep, gitleaks and trivy. `commands/conduct.md` ("Release Candidate Gate") now runs a **Candidate scan** before every gate run, the first one and each re-run after a refusal: commit everything still owed, scan `HEAD` with `commitSha` set, wait for the scan to finish, record its id as `hardening.lastScanId` with Write/Edit, and commit nothing more, so the scanned commit is the commit the gate tags. The state write stays uncommitted, which the gate's `clean_tree` check already accepts. `/conduct rc` and the Phase 7 closeout in `agents/conductor.md` run it too. The gate's commit check is unchanged and stays strict. `tests/test-rc-gate.py` pins the order of the steps.
- **The release candidate gate no longer refuses a Python-only project for package-manager config above its checkout (#28).** `scripts/rc-gate.py` refused a `pnpm-workspace.yaml`, `.npmrc`, `.yarnrc` or `.yarnrc.yml` in any directory above the fresh checkout for every project, though only a package manager reads them. They now refuse only a project that runs one (the next entry narrows this to the managers that read each file): a `package.json` or a Node lockfile in the checkout, or a `test_command`, `build_command` or `extra_tools` entry naming npm, npx, pnpm, yarn, corepack or bun. A `node_modules`, `package.json` or `.pnp.cjs`/`.pnp.js` above the checkout still refuses every project, because node, which is on every project's `PATH`, reads them. `tests/test-rc-gate.py` covers both, and a Python project whose `test_command` runs `yarn`.
- **The release candidate gate no longer refuses an npm or pnpm project for a `.npmrc` above its checkout.** `scripts/rc-gate.py` refused `pnpm-workspace.yaml`, `.npmrc`, `.yarnrc` and `.yarnrc.yml` above the fresh checkout for every project that runs a package manager, but npm and pnpm read no parent `.npmrc`. Each of these files now refuses only a project whose package manager reads it from a parent directory, as checked with npm 11, pnpm 10, Yarn 1.22 and Yarn 4: npm none of them; pnpm `pnpm-workspace.yaml` (its workspace root, whose `.npmrc` it then reads); Yarn `.npmrc`, `.yarnrc` and `.yarnrc.yml` (Yarn 1 reads the first two and follows a `yarnPath` in the third, Yarn 2+ reads the third, and which one runs is decided only when it starts). The managers come from the commit: the committed lockfiles, `package.json`'s `packageManager` (npm for a `package.json` with neither), and each one a `package.json` script or dependency, `test_command`, `build_command` or `extra_tools` names. corepack, bun, another `packageManager` or a `package.json` that is not a JSON object still counts as all of them. `node_modules`, `package.json` and `.pnp.*` above the checkout still refuse every project, the walk still goes to `/`, and the choice between the temporary and the private checkout directory uses the same rules. `tests/test-rc-gate.py` covers npm and pnpm with a parent `.npmrc` (tagged, the checkout left in `TMPDIR`) and, still refused, Yarn 1 with a parent `.npmrc` or `.yarnrc`, Yarn 4 with a parent `.yarnrc.yml`, pnpm with a parent `pnpm-workspace.yaml`, and npm projects that also name yarn or bun.
- **A local user can no longer block the gate on a shared host through `/tmp` (#29).** With `TMPDIR` unset the fresh checkout was made under `/tmp`, so anyone who created `/tmp/package.json` (or `.npmrc`, `node_modules`, ...) refused every run. The temporary directory (`TMPDIR`, `TEMP` or `TMP`, else the system's) is still the first choice. When a file that would reach the run is above it (by the #28 rules), the checkout is made instead in `$XDG_CACHE_HOME/conductor-rc-gate/checkouts` or `~/.cache/conductor-rc-gate/checkouts`, created with mode 0700 and checked to belong to the user, and a note names the file. The location is chosen before the checkout is made, so no checkout is made twice. The run is refused only when both locations have such a file, naming the files above each, or when the private directory cannot be used (a note says why). The private directory is the fallback, not the default, because the operator's home is above it: a `~/.npmrc` (registry auth), `~/.yarnrc`, `~/package.json` or `~/node_modules` there would otherwise refuse every Node project. The ancestor check still walks up to `/` wherever the checkout is, because node's `require()` and Yarn's `.npmrc`/`.yarnrc` and workspace-root lookups do too. `.conductor/rc-gate.json` is now read before the checkout is made (it decides which files count).
- **A Yarn 1 project with a committed `.yarnrc` `--modules-folder` is no longer refused (#30).** Yarn 1 writes `.yarn-integrity` into that folder, not `node_modules`. The gate now reads `--modules-folder`, `--*.modules-folder` and `--install.modules-folder` (which wins) from the committed `.yarnrc`, resolved from the checkout, and checks the `.yarn-integrity` and the installed versions there. A folder outside the checkout (through `..`, an absolute path or a committed symbolic link), more than one folder, or a value the gate cannot read (Yarn silently ignores some) is refused before the install runs. `tests/test-rc-gate.py` covers these with the stand-in yarn, and with real Yarn 1 where it is installed.
- **The interactive hardening loop in `commands/conduct.md` matches `workflows/hardening-loop.js`.** It created the Code Hardener project with a `POST` on every iteration and polled a scan for at most 600 s. It now reuses the project whose name matches (`GET /api/v1/projects?limit=100`, an exact name match in `.data`) and creates one, still with `"consent": "denied"`, only when none exists. It waits up to 900 s for a scan, as the workflow does. `tests/test-hardening-loop.sh` pins the lookup before the create and the 900 s bound.

### Changed

- **Version 1.3.1 -> 1.3.2** in `.claude-plugin/plugin.json`, `.claude-plugin/marketplace.json`, `docs/conductor-dev.cyclonedx.json`, README, CLAUDE.md and `docs/INSTALL.md`.

## 1.3.1 — 2026-12-14

Patch release. Mirrors conductor-kernel 0.2.15: the review budget's finding identity is no longer reported as a secret, and
a jump over an optional Phase 6 that never ran no longer blocks. Requires conductor-kernel `0.2.15` or a later 0.2.x (was
`^0.2.14`).

### Fixed

- **gitleaks no longer reports the review budget's finding identity as an API key.** `schemas/conductor-state.schema.json` names the SHA-256 of a finding's full id `id_digest` (was `id_key`) in `review_budget.gates.*.findings` and `review_budget.open_items`, as kernel 0.2.15's `scripts/review-budget.py` now writes it. gitleaks' default `generic-api-key` rule matched every `id_key` entry (a name containing `key` followed by a 64-hex value), so a release candidate built from such a state was refused for secrets findings.
  - **Backward compatible.** `id_key` stays in the schema as a deprecated string property, so a state written by kernel 0.2.14 still validates; the kernel still reads it and rewrites each entry as `id_digest` on its next write. `tests/test-review-budget-state.py` case 6 checks the block still equals the kernel's apart from descriptions.
  - A state file already committed with `id_key` keeps those values in git history, and gitleaks scans history: a project that ran with kernel 0.2.14 and committed its `conductor-state.json` needs a gitleaks baseline or allowlist entry for those commits.
- **The post_deployment (Phase 6) gate no longer blocks a 5 -> 7 transition when Phase 6 was never entered.** `hooks/scripts/post-state-write.sh` (dual-land with the kernel's, identical apart from its `SCHEMA_FILE=` line) enforced every phase's exit gates on a multi-phase jump, so 5 -> 7 demanded `verification_status.post_deployment` even when deployment was skipped. The hook now drops an optional phase's exit gates from a jump that passes over it only when nothing shows the phase ran, and fails closed on any signal that it did: a write the hook saw at phase 6 (sticky `.conductor-cache/phase_entered_6` marker), `phase_6_completed_at`, `verification_status_phase_6`, 6 in `phases_completed` / `completed_phases`, or any recorded `post_deployment` status. 6 -> 7 is enforced as before, and 4 -> 7 still enforces the phase-4 and phase-5 gates. The skip is reported (`OPTIONAL PHASE SKIPPED` system message; `optional_phase_skipped` audit event when phase auditing is enabled). `tests/test-gate-contract.py` (byte-identical with the kernel's) adds the `OPT6/*` cases.
- **The release candidate gate accepts the hook's new phase marker.** `scripts/rc-gate.py` accepts only the conductor's own files in `.conductor-cache/`, by name, and refused any other. The hook now keeps `.conductor-cache/phase_entered_6` once it sees a write at Phase 6, and the gate runs in Phase 7, so every STANDARD or MAJOR run that went through Phase 6 would have been refused. `phase_entered_<N>` is now on the list; `tests/test-rc-gate.py` covers it.

### Changed

- **The conductor-kernel dependency is now `^0.2.15` (was `^0.2.14`)** in `.claude-plugin/plugin.json` and the root `plugin.json`. Both fixes need the kernel side too: the state hook runs from both plugins on every state write, so a 5 -> 7 skip passes only once both copies have the change. README, CLAUDE.md, `docs/INSTALL.md` and `docs/OVERVIEW.md` name the new minimum.
- **The marketplace pin moves to conductor-kernel 0.2.15.** `.claude-plugin/marketplace.json` pins `conductor-kernel--v0.2.15` at `e0966d754e8ce9920b51e6feb8e3dbd45d7c8bde` (was `conductor-kernel--v0.2.14` at `810cd487700bd1d36de3c7b3499c9ff85f4c16d7`), and the repository variable `CONDUCTOR_KERNEL_SHA` that CI's pin check compares against is set to the same commit.
- **Version 1.3.0 -> 1.3.1** in `.claude-plugin/plugin.json`, `.claude-plugin/marketplace.json`, `docs/conductor-dev.cyclonedx.json` and README.

## 1.3.0 — 2026-12-14

Minor release. A workflow can start from a PRD file, runs unattended without stalling, has capped review loops and
time-boxed validations, and a STANDARD or MAJOR build ends at a tagged release candidate (`scripts/rc-gate.py`). Requires
conductor-kernel `0.2.14` or a later 0.2.x (was `^0.2.0`): the review budget runs the kernel's `scripts/review-budget.py`,
which first shipped in 0.2.14. This plugin's own marketplace pins `conductor-kernel--v0.2.14`. The aggregate marketplace
(bulletproof-marketplace) moves its pins in its own change.

### Added

- **`/conduct new --prd <path>` starts a workflow from a PRD file, after a deterministic section check.** `scripts/prd-intake.py` compares the PRD's headings with the 66 required sections of the BRD template built into `conductor-kernel:research` (every `##` section and every numbered subsection, bracketed placeholders excluded), listed in `schemas/prd-v1.sections.json` with the SHA-256 of the template block they came from.
  - A missing or empty section is named on its own `PRD-MISSING-SECTION` / `PRD-EMPTY-SECTION` line, and nothing starts: no tier, no state file, no agent. A new `UserPromptSubmit` hook runs the check on the prompt as typed and blocks it before any model turn. If the hook cannot run (no `python3`), `commands/conduct.md` has the conductor run the same check and stop.
  - Only Markdown inside the project is read. Paths that leave the project (`..`, absolute paths elsewhere, symlinks), missing, empty, binary, non-UTF-8, PDF, Word, over-4 MiB and over-50,000-line files are refused. The parser runs in linear time. Every crafted input tried at the size limits finished in under 0.6 s on Python 3.9, far inside the hook's 15-second timeout. The file is opened one path component at a time with `O_NOFOLLOW`, so a symlink swapped in after the path was resolved is refused too.
  - Headless: `python3 scripts/prd-intake.py check --prd PRD.md [--json]` exits `0` pass, `1` sections missing or empty, `2` input refused, `3` internal error.
  - A passing PRD is recorded in `conductor-state.json` as `prd_intake` (path, SHA-256, template id and hash), and is the BRD for Phases 0 and 1. `tests/test-prd-intake.py` covers it; when a kernel checkout is available it also checks the section list against the kernel template.
- **Unattended mode: a PRD without Section 3.6 no longer stalls a headless run.** Before, a missing Intent Engineering section made the conductor ask the user, which nobody can answer under `claude -p` or CI. See `docs/UNATTENDED.md`.
  - `scripts/run-mode.sh` decides the mode: a `--unattended`/`--interactive` flag on `/conduct`, then `CONDUCTOR_UNATTENDED`, then Claude Code's `CLAUDE_CODE_SESSION_ATTENDED=0` (trusted only from `claude -p` or with no entrypoint set) or `CLAUDE_CODE_ENTRYPOINT=sdk-cli` (`claude -p`). It is recorded in the new `run_mode` state block on every `new` and `resume`. Interactive stays the default and behaves as before.
  - `scripts/intent-intake.py` reads the PRD. With Section 3.6 complete it says parse; interactive with it missing, ask (as before); unattended, derive: the intent block is built from the PRD's own goals, users and constraints, marked `derived: true` with `derived_from` sections and `sign_off_required: true`, and the final report flags it for sign-off.
  - Every ask point in the prompts is classified in `data/unattended-ask-points.json`: a documented default, or a hard stop with a reason for risky actions only (destructive, security, hard limit, human-only, spend, operator-only commands, nothing to build). `tests/test-unattended-ask-points.py` fails on any ask point the table does not classify.
  - A `PreToolUse` hook, `hooks/scripts/ask-guard.sh`, refuses AskUserQuestion in an unattended conductor workflow (only when a `conductor-state.json` exists; a `--unattended` state counts only in the session that set it). An `--interactive` flag recorded for the current session wins over the environment, so `CONDUCTOR_UNATTENDED=1` does not refuse questions in a run started with `--interactive`.
  - `/conduct new --prd` in unattended mode: a missing or empty Section 3.6 no longer fails `scripts/prd-intake.py`. Each part is named on a `PRD-INTENT-TO-DERIVE` line and recorded in `prd_intake.intent_to_derive`, and step 4b derives it. `prd-intake.py check` takes `--mode interactive|unattended` (default interactive). The intake hook removes `--unattended`/`--interactive` before matching, so `/conduct --unattended new --prd <path>` is checked like any `--prd` prompt.
- **Review loops are capped and external validations are time-boxed.** On the measured 2026-12-11 PRD-to-delivery run the 90-minute cap ended in Phase 2: review rounds had no cap, and one Gemini validation held the run for 595 s although Gemini answered in about 45 s.
  - `agents/conductor.md` gains a mandatory REVIEW BUDGET section: every review round goes through conductor-kernel's `scripts/review-budget.py round`, whose PASS / REVISE / CARRY_FORWARD / STOP decision overrides every "retry" or "escalate after N attempts" rule. At the cap, blocking findings become open items (`docs/OPEN-ITEMS.md`, the final summary) and the gate is `advisory_pass_with_findings`; any CRITICAL finding, whatever its category, or a security-critical one sets the gate to `fail` and ends the run with the reason (an unresolved CRITICAL is never carried forward as passed).
  - `scripts/gemini-review.sh` takes its limits from `CONDUCTOR_VALIDATION_BUDGET_SECONDS` (default 300 s; was 23 min), enforces them with its own watchdog when `timeout`/`gtimeout` is missing (killing agy's descendants too, without needing `pkill`), and ends a timeout with a `BUDGET:` line. `AGY_OUTER_TIMEOUT` can only shorten the budget: `0` (no limit to `timeout`), a negative, a non-numeric value or one over the budget becomes the budget. The conductor obeys a validator's `REVIEW-BUDGET: STOP` always and accepts a `CARRY_FORWARD` only when `review_budget.cap_hits` records the timeout.
  - Every documented review-budget command resolves the kernel script itself (shell variables do not survive between Bash calls), with a numeric version sort (0.10.0 over 0.9.0). A kernel without `review-budget.py` prints `REVIEW-BUDGET-UNAVAILABLE` and the conductor applies the same caps and stop rule by hand and says so in the handoff; any other runner error stops the run. The adversarial review's Gemini leg runs under `review-budget.py run`, a timeout there is exit 124 with `REVIEW-BUDGET: CARRY_FORWARD` or `STOP`, and the conductor gives that Bash call a timeout of budget + 60 s (budget at most 540 s, under Claude Code's 600 s Bash ceiling).
  - Matches the kernel's exit contract: `round` exits 0/10/11/20, and 20 even when the STOP could not be recorded; exit 2 (usage, configuration or state error) records nothing, and the conductor stops the gate instead of treating it as passed. `run` passes the validator's own exit through, 124 means a budget hit only, 125 a validator that exited 124 by itself, 128+N a validator killed by signal N from outside the runner, 2 a runner error (including a carried-forward hit it could not record); 125 also covers a validator's own 125, and 1, 126, 127 and any other code are documented too (a Python traceback from the runner stops the gate like its exit 2; anything else is the validator's own ERROR). A validation `REVIEW-BUDGET: STOP` is always obeyed, also when the runner could not write the state file ("this STOP was NOT recorded"): a forged STOP can only stop a run. Only `CARRY_FORWARD` must be matched by a new `validation_time` cap hit; an unrecorded STOP is named in the handoff, `docs/OPEN-ITEMS.md` and the final summary. Re-review findings files use `{"findings": [...], "resolved": [ids]}`: a finding is resolved only when a later round lists it, so a plain `[]` after a CRITICAL is REVISE, or STOP at the cap. A missing or unrecognised severity counts as CRITICAL. The `review_budget` schema gains per-finding history (`gates.*.findings`), `severity_raw` and `detected_by`, still equal to the kernel's apart from descriptions (now checked by `tests/test-review-budget-state.py`; the kernel 0.2.14 schema also adds `id_key`, the SHA-256 identity of a finding's full id).
  - This plugin's marketplace now pins conductor-kernel `0.2.14` by tag and commit (`conductor-kernel--v0.2.14`, `810cd487700bd1d36de3c7b3499c9ff85f4c16d7`; it pinned `0.2.11`). CI's `gate-contract` job fails unless the marketplace's tag resolves to that commit and it equals the `CONDUCTOR_KERNEL_SHA` it checks against (the kernel checkout now fetches tags), and runs `tests/test-review-budget-state.py` against the pinned kernel's `review-budget.py` with `REVIEW_BUDGET_REQUIRE_KERNEL=1`, so the kernel cases cannot skip there.
  - `review_budget` is in `schemas/conductor-state.schema.json`; `audit_emitter.py` (byte-identical with the kernel) emits each new `review_budget.cap_hits` entry as `review_cap_hit` or `review_cap_stop`.
  - New settings: `CONDUCTOR_REVIEW_MAX_ROUNDS`, `CONDUCTOR_REVIEW_MAX_ROUNDS_P<phase>`, `CONDUCTOR_VALIDATION_BUDGET_SECONDS` (`docs/CONFIGURATION.md`). Tests: `tests/test-gemini-review.sh` (budget cases), `tests/test-review-budget-state.py`.

- **A STANDARD or MAJOR build ends at a tagged release candidate with provenance.** Phase 7 now runs the Release Candidate Gate, `scripts/rc-gate.py`, which is on by default. It creates a local annotated tag `vX.Y.Z-rc.N` in the built project only when all of these are present:
  - the tests pass with coverage recorded;
  - a SAST, a secrets and a dependency scan ran and their reports are attached, from Code Hardener's recorded scan, then local `semgrep`, `gitleaks` and `trivy`;
  - a README, plus API docs for an API;
  - the `bpc report` compliance report.

  Otherwise it refuses with exit 1 and lists every missing item by id. A missing scanner or `bpc` is a listed gap, never a pass.
  - Exceptions waive exactly one finding. Keys are `sarif:<tool>:<ruleId>@<path>:<line>[:<column>][@<commit>]#<content>` (`<content>`: a hash of the flagged source lines, at most 50, so a changed finding at the same place no longer matches; an edit above a finding moves its line and needs a new exception), `codehardener:<id>` and `open_item:<id>`, and never a SARIF fingerprint value, which scanners fill with shared values such as an author or "requires login". An exception matching more than one finding is a `config` refusal.
  - semgrep's rule severity comes from its `--json-output` (its SARIF drops CRITICAL). A SAST or dependency result whose severity nothing states counts as CRITICAL. Code Hardener findings are read page by page (5000 per page, the API maximum), and pages that do not add up to the stated total refuse.
  - New item `review_budget`: a present but unreadable `conductor-state.json`, a malformed `review_budget` (not an object, `open_items`/`cap_hits` not lists, an item without id or severity), a stopped run, or a `blocks_run` item refuses. Severities are stripped and case-folded, and an unrecognised one counts as CRITICAL. The schema's `release_candidate.missing` gains `review_budget`.
  - The gate refuses on any secrets finding and any open CRITICAL finding: a CRITICAL SARIF result (`security-severity` 9.0 or more, or a CRITICAL severity or tag), a critical Code Hardener finding, or a CRITICAL open item of the review budget in `conductor-state.json`. They are named by key under `secret_findings` / `critical_findings`. The only way past one is an `exceptions` entry in the committed `.conductor/rc-gate.json` naming that exact finding with a reason. Wildcards and blank reasons are refused as bad config, an exception that matches nothing is reported and applies to nothing, and applied exceptions go into `gate-result.json` and the tag message. `release_candidate.missing` in the schema gains the two items.
  - A test run that exits 0 counts as passed only when it shows a passing test: pytest's count for a Python project, and for `npm test` or a configured `test_command` the summary of a known runner (pytest, unittest, jest, vitest, mocha, `node --test`, TAP, ava, jasmine, rspec, `cargo test`, `go test -v`). Without one it is refused under `tests`.
  - The clean-tree check accepts only the files the gate writes into `.conductor/rc/<tag>/` and `compliance-evidence/attestations/`, and the conductor's hook files in `.conductor-cache/`, each by name. Any other file there, untracked or ignored, is refused, so a planted `conftest.py` cannot replace a failing committed test.
  - Ignored files of the working tree are refused only where they can still reach the run, which uses a fresh checkout: in `.conductor/` and `compliance-evidence/` (read by `bpc report`). `.env`, `.venv/`, `node_modules/`, `__pycache__/`, `.pytest_cache/`, `.idea/` and the like are accepted. The tests and build the gate starts write no bytecode.
  - The tests, scans and build run in a fresh checkout of the commit being tagged, outside the project. Every file is written from the raw committed object and hashed against its id, so no smudge, clean or line-ending filter runs (`core.autocrlf` no longer refuses every repository; a Git LFS file stays its pointer). The checkout is removed afterwards, also on SIGTERM, SIGINT or SIGHUP. `.conductor/rc-gate.json` comes from the commit (`git show`). Index entries flagged skip-worktree or assume-unchanged are refused, because they hide local edits from `git status`. These processes get an empty `HOME` with empty npm user and global config and `PREFIX` set to it (Yarn 1 reads `<prefix>/etc/npmrc`), so `~/.npmrc` `node-options`, `~/.yarnrc` `yarn-path`, the node installation's global `npmrc` and user site-packages cannot reach them; the project's committed `.npmrc` and `.yarnrc` still apply. Files get the modes a `git checkout` gives them (the committed executable bit, less the umask).
  - npm projects run again: the gate's npm user and global config are two separate empty files (npm 11 refuses one file loaded as both, which refused every npm project). A namespace package shared with a dependency only needs its own portion in the checkout or its fresh environment.
  - Clean-room dependency install: the operator's `.venv/`, `venv/` and `node_modules/` are never used. Before the tests the dependencies are installed fresh into the checkout from the committed lockfile: `npm ci`, `pnpm install --frozen-lockfile`, `yarn install --immutable` (or `--frozen-lockfile` for Yarn 1), chosen by the lockfile or `packageManager`, with the tests run by the same tool (yarn Plug'n'Play and pnpm workspaces work); for Python a new virtualenv with `--system-site-packages` (the base interpreter's site-packages are the toolchain, the environment's own come first) and `uv sync --locked` (a stale `uv.lock` refuses), `poetry install --no-root`, `uv pip install -r pylock.toml` or pinned `requirements*.txt`, then `pip install --no-deps -e .` of the checkout. Requirements files may name `--find-links` or index locations only as http(s) URLs or relative paths in the checkout. A project that declares dependencies without a lockfile, a missing package manager, a failed install (its error quoted) or an install that changes a committed file refuses under `tests`. Caches persist in `CONDUCTOR_RC_CACHE_DIR` (default `$XDG_CACHE_HOME/conductor-rc-gate` or `~/.cache/conductor-rc-gate`, `none` for an empty cache per run); install steps are bounded by `CONDUCTOR_RC_INSTALL_TIMEOUT`.
  - Environment isolation: every process the gate starts (installs, tests, build, scanners) gets an allowlist `PATH`: the fresh virtualenv's bin and the checkout's `node_modules/.bin`, links to the tools the gate resolved, and `/usr/bin:/bin:/usr/sbin:/sbin`; `VIRTUAL_ENV`, `CONDA_PREFIX` and the like are not passed, and the fresh virtualenv gets `pytest`, `py.test` and `coverage` shims. Tools are never taken from an activated, stacked (`CONDA_PREFIX_<n>`) or PATH-only environment (any directory with `pyvenv.cfg` or `conda-meta`, judged for the `PATH` entry and the tool's real path, so a pipx-style link into a virtualenv counts) or the working tree; a tool found only there refuses, naming where. The gate's own scanners, uv and poetry may live in such an environment (as Homebrew and pipx install them): the gate runs them but does not link them onto the tests' `PATH`. A `node_modules`, `package.json`, `pnpm-workspace.yaml`, `.npmrc`, `.yarnrc`, `.yarnrc.yml` or `.pnp.cjs`/`.pnp.js` above the gate's fresh checkout refuses before the install, naming it (a parent `package.json` can be a Yarn workspace root, where Yarn 1 would install and ignore `yarn.lock`); one that the install, the tests or the build create there refuses too, and so does a Yarn 1 install that writes no `node_modules/.yarn-integrity` in the checkout. A `file:` or `link:` dependency matches its `yarn.lock` entry by pattern (Yarn writes no `resolved` line for it). The gate run by a conda environment's python refuses (`conda deactivate`, or a python3 that is not a conda environment's). Any other command a project's scripts call is named in `extra_tools` in `.conductor/rc-gate.json` (bare command names only; a path is a config error) and resolved the same way; a test or build that exits 127 or prints "command not found" refuses naming the command and pointing to `extra_tools`. A `test_command` whose executable is in the working tree or such an environment, or any of whose arguments names a path inside the operator's activated environment, refuses. A Yarn 1 install must match `yarn.lock`: every installed package version must be pinned, and every lock entry Yarn used must have the committed resolved source (URL and hash). Committed `sh -c` indirection (a built, quoted-apart, encoded or symlinked path) is committed content, documented as such. Out of scope: the operator's own wrapper scripts that start an environment's interpreter (pyenv- or asdf-style shims named in `extra_tools`), which are not detected (real binaries inside a virtualenv, conda or pipx environment are refused), and system-wide package-manager config (Yarn 1's `/etc/yarnrc`, npm's built-in `npmrc`).
  - Local git tampering the gate can see is refused: every git command runs with `GIT_NO_REPLACE_OBJECTS=1`, and replace refs, `info/grafts`, and filter or diff-textconv drivers in the repository's own config that apply to tracked files refuse under `git`. A commit with submodules refuses under `git` instead of being skipped. For a Python project the checkout's import roots (`src/`, the checkout) go first on `sys.path`, and where the project's modules resolve is checked before the tests: one that resolves outside the checkout and its fresh environment (a stale copy in the base interpreter's site-packages) refuses under `tests` with its path.
  - Committed scanner suppressions are not honoured: local `gitleaks` runs with its default rules (read from its binary) without their global allowlist, `--ignore-gitleaks-allow` and no `.gitleaks.toml` or `.gitleaksignore`; `semgrep` with `--disable-nosem`, `--x-ignore-semgrepignore-files` and `--max-target-bytes=0`; `trivy` with an empty `--config` and `--ignorefile`. The suppressions found are listed. Code Hardener's scan counts for a category only when each of its suppressions is excepted (`suppression:<path>[:<line>]`). Code Hardener findings of every status count (a disposition is not a waiver), a finding without an id refuses and one without a severity is CRITICAL. A review-budget item is closed only when its gate's findings history marks it resolved.
  - The tree is checked again after the tests and scans and after the build. A changed tracked file, a moved HEAD, a checkout file that no longer holds its committed bytes, or a new file that the commit's `.gitignore` does not ignore (other than the coverage report and the artifacts) refuses.
  - The docs state the gate's threat model: committed content, agent mistakes, environment leakage and scanner suppressions are in scope; a person who can edit the repository's git config, refs or the trusted dependency directories is not.
  - The project's tests, coverage, build and scanners get an allowlisted environment, so an inherited `PYTEST_ADDOPTS`, `PYTHONPATH` or `NODE_OPTIONS` cannot change the run. coverage.py and pytest are imported before the project directory is on `sys.path`.
  - When the output carries more than one runner summary, the smallest passed count wins, so an all-skipped run cannot pass on another runner's line.
  - A `CONDUCTOR_RC_*_TIMEOUT` that is not a whole number of seconds is refused under `config`, and `gate-result.json` is still written.
  - On success it writes SLSA v1 provenance (a DSSE envelope; signed when `CONDUCTOR_RC_SIGNING_KEY` is set) to `compliance-evidence/attestations/<tag>.intoto.jsonl`. It then runs `bpc report` so the report sees that provenance, and writes `.conductor/rc/<tag>/rc-manifest.json`, whose sha256 the tag message carries. The level stated is SLSA Build L1: L2 needs a hosted build platform's signature.
  - `/conduct rc` runs it on demand. `conductor-state.json` gains `release_candidate`. On refusal the conductor remediates for at most two rounds, then reports the list; it never asks a question.
  - `tests/test-rc-gate.py` covers the gate: a complete fixture is tagged with matching digests, a fixture missing each item in turn is refused naming that item, and Code Hardener, signing and the Node.js path are each tested. It runs in CI (`rc-gate`) and in `tests/validate-plugin.sh`.

### Changed

- **The conductor-kernel dependency is now `^0.2.14` (was `^0.2.0`)** in `.claude-plugin/plugin.json` and the root `plugin.json`. With an older kernel installed, Claude Code keeps conductor-dev disabled and `claude plugin list` names the mismatch; update the kernel with the plugin.
- **A PRD without Section 3.6 (Intent Engineering) warns, then the intent is derived or asked; the PRD is never refused for it.** In both run modes, a missing or empty `3.6` or `3.6.1`–`3.6.4` is a `PRD-INTENT-MISSING` warning line in `scripts/prd-intake.py`, counted in the `PRD-CHECK PASS` line, and the check exits `0` when nothing else is missing; the `UserPromptSubmit` hook no longer blocks the prompt for it, including `/conduct --interactive new --prd <path>`. Unattended runs are otherwise unchanged (`PRD-INTENT-TO-DERIVE`, `prd_intake.intent_to_derive`, derived at Phase 1 step 4b for sign-off). Interactive runs record the parts in the new `prd_intake.intent_to_ask`, and at step 4b `scripts/intent-intake.py` returns action `ask` and the conductor asks the operator for them. Before, interactive mode exited `1` and the hook blocked the prompt. Every other required section still fails the check when missing or empty, and input refusals (exit `2`) are unchanged.

## 1.2.15 — 2026-12-11

No behaviour change. One new CI check: every memory tool reference is tested against the pinned
bulletproof-memory MCP tool manifest (#21). This plugin's own marketplace still pins
conductor-kernel `0.2.11`. The aggregate marketplace (bulletproof-marketplace) moves its pin from
`conductor-dev--v1.2.14` to this tag in its own change.

### Added

- **Memory tool references are checked against the memory server's published manifest.** `contracts/bulletproof-memory/mcp-tools-v1.json` is a copy of bulletproof-memory's generated `contracts/mcp-tools-v1.json`. `pin.json` pins it by SHA-256 and records the source commit.
  - `tests/test-memory-mcp-manifest.py` extracts every `mcp__bulletproof-memory__<tool>` and `mcp__claude-memory__<tool>` in a tracked file. It fails if one names a tool the manifest does not list, if the copy does not match its pin, or if the manifest's server is no longer `bulletproof-memory`.
  - It runs in CI (`agent-tools`) and in `tests/validate-plugin.sh`. All 45 references found today resolve.

## 1.2.14 — 2026-12-10

One behaviour change: adopting or updating existing software defaults to tier MINOR (#18). Docs:
the docs portal needs no doc-sync hook (#16), and Companion Tools names the BPS.ai Dashboard (#19).
This plugin's own marketplace still pins conductor-kernel `0.2.11`. The aggregate marketplace
pin moves to `conductor-dev--v1.2.14`.

### Behaviour changes

- **Adopting or updating existing software defaults to tier MINOR.** A request that installs,
  deploys, upgrades or revives a third-party or existing codebase, or swaps in a maintained
  package, rather than writing new features, is tiered MINOR whatever the 5-signal score says
  (`agents/conductor.md`, "Adoption Default"). Such work scores high on scope and ambiguity
  because a whole codebase arrives at once, and rescoring the Type signal alone moves it by about
  0.4, which leaves it at STANDARD with the full phase ladder. The conductor still shows the
  weighted score, and only the operator raises the tier: one AskUserQuestion (MINOR recommended
  vs the scored tier), answer recorded as `tier_override: true` with the operator's words in
  `tier_rationale`. The conductor never raises it on its own, including through the hard-limits
  auto-escalation; it names the hard limit in the question instead. `/conduct new` applies it at
  init step 3a, outside the canonical block. Like auto-escalation, this is guidance to the
  conductor agent; no hook enforces it.
- **`conductor-state.json` may carry `tier_rationale`** (string or null). The schema forbids
  unknown properties, so the rationale an override records was reported as a schema warning.
  `tests/test-adoption-default.py` (in CI and `validate-plugin.sh`) fails without the section,
  the init step or the schema property.

### Docs

- **`CONDUCTOR_DOC_SYNC_HOOK` is not needed for the Bulletproof docs portal** (README, Other
  environment variables; `docs/CONFIGURATION.md`). The conductor writes its documents into the
  project's `docs/`, and the portal reads that folder directly once its `DOCS_HOST_ROOT` points at
  the projects folder (bulletproof-docs-portal README, "With the conductor"). Measured with this
  plugin's `templates/scaffold-compliance.sh` at `conductor-dev--v1.2.13` and the published
  docs-portal 0.2.10 image: the generated `docs/COMPLIANCE-OVERVIEW.md` is listed, opens and
  exports as PDF with the hook unset.
- **Companion Tools names the BPS.ai Dashboard** (README). The "conductor-dashboard" entry pointed at
  a repo that was never published; the run shows in the Bulletproof suite's "Current project" panel.

## 1.2.13 — 2026-11-30

One fix: the hardening gate's project create works against Code Hardener 0.2.2. One pull
request: #15. This plugin's own marketplace still pins conductor-kernel `0.2.11`. The aggregate
marketplace pin moves to `conductor-dev--v1.2.13`.

### Fixes

- **The hardening gate's project create sends `consent`.** Code Hardener 0.2.2 refuses
  `POST /api/v1/projects` without an explicit LLM egress-consent decision (`consent`: `granted`
  or `denied`, no default; REQ-SB-SEC-034), answering `400 CONSENT_REQUIRED`, so on a project
  Code Hardener did not know yet the gate's first call failed. Both create bodies
  (`commands/conduct.md`, `workflows/hardening-loop.js`) now send `"consent": "denied"`: the
  gate never lets Code Hardener send the project's code to an LLM on the operator's behalf. The
  scanners run either way (measured against Code Hardener 0.2.2: a comprehensive scan of a
  project created with `denied` completed with bandit and opengrep findings).

## 1.2.12 — 2026-11-30

One fix: the hardening gate works against a stock, production-mode Code Hardener 0.2.2. One pull
request: #14. This plugin's own marketplace still pins conductor-kernel `0.2.11`. The aggregate
marketplace pin moves to `conductor-dev--v1.2.12`.

### Behaviour changes — read before upgrading

- **New setting `CODEHARDENER_API_KEY`.** A stock Code Hardener runs `NODE_ENV=production`, where
  the `X-User-Id` header login is refused (it is honoured only with
  `CODEHARDENER_DEV_HEADER_AUTH=1` and `NODE_ENV` not `production`), so every request the gate made
  was rejected. With `CODEHARDENER_API_KEY` set, every Code Hardener request now sends
  `Authorization: ApiKey <key>` and no `X-User-Id`. Without it the gate falls back to
  `X-User-Id: $CODEHARDENER_USER` and warns, on stderr and at session start, that only a
  development-mode Code Hardener accepts it. The README's Code Hardener section lists the seven
  permissions the key needs (`projects:read`, `projects:write`, `scans:read`, `scans:write`,
  `findings:read`, `reports:read`, `reports:write`) and how to create it in the dashboard or with
  the API.
- **Default URL is `http://localhost:4000`** (was `http://localhost:7002`), the port a stock Code
  Hardener `docker-compose.yml` publishes the backend on. `CODEHARDENER_URL` still overrides it;
  if you relied on the old default, set `CODEHARDENER_URL=http://localhost:7002`.
- **Health probe asks `/health` first**, which is what Code Hardener serves; `/api/v1/health` is
  kept only as a fallback. Before, the probe asked `/api/v1/health` alone, which a stock Code
  Hardener answers with 404, so the preflight reported a running Code Hardener as unreachable.
- **The session-start preflight warns when Code Hardener answers but `CODEHARDENER_API_KEY` is
  unset.** It used to be silent in that case.

### Added

- `scripts/codehardener-curl.sh`, the one place a Code Hardener request is built
  (`health`, `GET <path>`, `POST <path> <json>`). It hands the header to curl on stdin
  (`--config -`), so the key is never on a command line, and replaces every occurrence of the key
  in curl's output with `[REDACTED]`. It refuses a key or user containing a control character and
  a path outside `/api/v1/`. `commands/conduct.md` and `workflows/hardening-loop.js` now make every
  Code Hardener request through it; the workflow takes a new optional `args.pluginRoot` and never
  receives the key.
- `tests/test-codehardener-client.sh` (in CI): key set → `Authorization: ApiKey` and no
  `X-User-Id`; key unset → `X-User-Id` with one warning line; the key never in argv, stdout or
  stderr; `/health` before `/api/v1/health`; default `http://localhost:4000`; the workflow's scan
  prompt routes through the helper. `tests/test-session-start-preflight.sh` covers the new probe
  order, the missing-key warning and that the key never reaches the hook output.

## 1.2.11 — 2026-11-29

One fix: memory tools under both server registration names. One pull request: #12. This plugin's own
marketplace now pins conductor-kernel `0.2.11`. The aggregate marketplace pin moves to
`conductor-dev--v1.2.11`.

### Fixed

- **Memory tools work under either server registration name.** `conductor`, `conductor-database`,
  `conductor-devops` and `conductor-observability` listed only `mcp__claude-memory__*` tools. The
  bulletproof-memory server's docs register it as `bulletproof-memory`, which names its tools
  `mcp__bulletproof-memory__*`, so those agents could not call it. Each memory tool is now listed
  under both prefixes (109 tool grants, `docs/agent-tool-declarations.md`); `claude-memory`
  registrations keep working. `tests/test-memory-tool-prefixes.py` (in CI) fails when a memory
  grant lacks its twin.

## 1.2.10 — 2026-11-14

Security fixes: the opt-in Gemini review leg no longer starts `agy` in the repository under review,
and two rows of the 2026-11-13 Low-findings triage (row 35, re-rated Medium, and row 40). Two pull
requests: #4, #5. This plugin's own marketplace now pins conductor-kernel `0.2.10`. The aggregate
marketplace pin moves to `conductor-dev--v1.2.10`.

### Behaviour changes — read before upgrading

- **`workflows/hardening-loop.js` requires a nonce (row 35).** It now requires `args.nonce` (32-128
  lowercase hex) and throws without it. `commands/conduct.md` tells the conductor to generate it
  with `openssl rand -hex 16`. Any caller that builds the args itself must add it.
- **The fix agent reads the file name from the fenced findings (row 35).** The fix-agent prompt no
  longer states the file path in its instruction text; the agent reads it from the `file` field of
  the fenced findings. The ratchet prompt carries its command inside the fence.
- **Some files are withheld from the hardening loop (row 35).** A file whose name contains a control
  character, or whose findings contain the nonce, is no longer fixed or staged; it is listed in the
  new `droppedUnsafe` result field for review by hand.
- **The Live Notes lock moved (row 40).** It moved from `/tmp/memory-note.lock.d` to
  `<MEMORY_FILE>.lock.d`. A lock left behind by a killed process is no longer cleared by a reboot
  and has to be removed by hand (`docs/CONFIGURATION.md`). During an upgrade, a writer on the old
  version and one on the new do not exclude each other.
- **The opt-in Gemini review leg can refuse to run.** `scripts/gemini-review.sh` starts `agy` in a
  fresh, empty directory with mode 0555. If that directory is still writable (running as root), the
  leg reports `GEMINI-STATUS: ERROR` and does not run. The review on stdout is collected as before.

### Security

- **The `agy` review leg started in the repository under review (partial fix, #4).** When the opt-in
  Gemini review leg runs, `scripts/gemini-review.sh` starts `agy` in an empty read-only directory: a
  relative write is refused by the filesystem and there is no checkout under its working directory.
  A relative `AGY_BIN` is resolved against the caller's directory first. Not closed: both driving
  agents are still `general-purpose`, `agy` has no tool allow-list flag, and this is not a sandbox
  (a command `agy` starts, or a write to an absolute path, still succeeds). Not run against a real
  `agy`: whether `agy` answers when its working directory is not writable is untested; if it does
  not, the leg reports `ERROR` (never a pass) and the review continues with one reviewer.
- **Low-findings fixes, 2026-11-13 triage rows 35 and 40 (#5).** Row 35 (re-rated Medium):
  `workflows/hardening-loop.js` appended Code Hardener findings unfenced to the prompt of a fix
  agent with Bash and edit rights, wrote the scanner-reported file name into the instruction text,
  and quoted paths in the git-ratchet command with `JSON.stringify`. Findings are now fenced with a
  conductor-supplied nonce and a data-only instruction, as `workflows/adversarial-review.js` does;
  paths are POSIX single-quoted and follow `--`. Row 40: `hooks/scripts/memory-note.sh` and
  `rewrite_capacity_header` in `hooks/scripts/lib/memory-helpers.sh` locked on the fixed name
  `/tmp/memory-note.lock.d`; the lock is now `<MEMORY_FILE>.lock.d`. Not covered: no live run
  against a model shows whether an agent honours the fence, and the control-character filter covers
  U+0000-U+001F and U+007F only.

### Tests

- `tests/test-gemini-review.sh` 44 -> 51: section A7, the working directory `agy` starts in (#4).
- New with #5: `tests/test-hardening-loop.sh` (26) and `tests/test-memory-note-lock.sh` (10). Both
  run in CI.

## 1.2.9 — 2026-11-10

Security fixes from the 2026-11-10 review. This plugin's own marketplace now pins conductor-kernel
`0.2.9`. `hooks/scripts/lib/audit_emitter.py`, `hooks/scripts/post-state-write.sh` (modulo its
`SCHEMA_FILE` line), `schemas/gate-contract.json`, `tests/test-gate-contract.py`,
`tests/test-audit-sink-trust.py`, `tests/test-audit-emitter-retry.py` and
`tests/test-audit-outbox-hook.py` are byte-identical with conductor-kernel 0.2.9. The aggregate
marketplace pin moves to `conductor-dev--v1.2.9`.

### Behaviour changes — read before upgrading

- **An audit sink configured only in `conductor-state.json` stops sending.** The destination
  (`transport`, `syslog_target`, `syslog_facility`, `syslog_app_name`, `auth`) is now read only from
  the operator-owned file named by `CONDUCTOR_AUDIT_SUBSTRATE_CONFIG` (default
  `~/.config/conductor-kernel/audit-substrate.json`), under its `audit_sink` object. Move the keys
  there, set `enabled: true` in both files, and events resume on the next state write; state changes
  made while the sink was ignored are not sent afterwards. Until then the state write is not blocked
  and one notice (`AUDIT SINK IGNORED: ...`) names the file. `"trust_state_sink": true` in that file
  restores the old behaviour and removes the control; it is for migration and tests. See
  `docs/AUDIT-SINK-CONFIG.md`.
- **`/conduct` prompts for commands outside its list.** `allowed-tools` no longer pre-approves bare
  `Bash`. Pre-approved prefixes: `git status`, `git diff`, `git log`, `git rev-parse`, `git add`,
  `git commit`, `jq`, `mktemp`, `openssl rand`. `curl` to Code Hardener, the kernel skill scripts,
  `scripts/gemini-review.sh`, `bash -c` and anything with a redirection or command substitution
  prompt unless your own `settings.json` allows them.
- **Leaving a phase from a sub-step is gated.** A workflow that went `3 -> 3.5 -> 4` was not gated at
  either write; `3.5 -> 4` now blocks until the phase 3 exit gates pass.

### Security

- **The state file could choose where the audit trail went.** Any agent that can write
  `conductor-state.json` could point the `file`, `http` or `syslog-*` sink at a file or host of its
  choosing. The emitter now takes the destination from the operator-owned config; the same keys in
  the state file are ignored. A sink sends only when both files say `enabled: true`, and
  `events_to_emit` is the union of the two lists.
- **A transition out of a fractional phase enforced nothing.** A move from a fractional phase across
  an integer boundary now enforces the exit gates of every integer phase it leaves. A move between
  sub-steps of one phase (`3.5 -> 3.7`) still enforces nothing.
- **`/conduct` pre-approved an unscoped shell.** See the behaviour change above.
- **Adversarial review handed an untrusted diff to full-tool agents (partial fix).** Claude reviewers
  and challengers now run as the new `conductor-diff-reviewer` agent (tools: Read, Grep, Glob).
  Every prompt fences the diff or finding between markers carrying a per-run nonce
  (`openssl rand -hex 16`, supplied by the conductor) with a data-only instruction;
  `workflows/adversarial-review.js` refuses to run without a well-formed nonce or when the diff
  contains it, and a finding that echoes the nonce is reported DISPUTED instead of debated. Not
  closed: the Gemini legs must run `scripts/gemini-review.sh`, so they stay `general-purpose` agents
  with full tools. They are fenced too, and exist only when the operator opted in
  (`CONDUCTOR_AGY_REVIEW=1`).

### Changed

- New agent `conductor-diff-reviewer`: 19 agent files (18 agents and the dispatcher), 104 tool
  grants (`docs/agent-tool-declarations.md`).
- CI: CodeQL runs behind a gate job that skips the analysis while the repository is private and
  code scanning is unavailable (`CODEQL_ON_PRIVATE=true` overrides). The secrets scan runs the
  gitleaks 8.30.1 command-line tool, checked against its published SHA-256, instead of
  gitleaks-action. The gate-contract job checks out the private kernel with the read-only secret
  `CONDUCTOR_KERNEL_READ_TOKEN`.
- CI: every job runs on the organization's self-hosted runner (linux/arm64, no sudo) when the
  repository variable `BP_RUNNER_LINUX` is set, and on GitHub-hosted runners when it is not. To
  work on both, the `jq` install is skipped where `jq` is already present, the secrets scan
  downloads the gitleaks build for the runner's architecture (x64 or arm64, each checked against
  its published SHA-256), the hook smoke test sets up its own Python 3.12, and the Gemini-leg job
  sets up Node 22.
- Repository links, install commands and package metadata point at the `BulletproofSoftwareAI`
  organization. Author and copyright names are unchanged.

### Tests

- New: `tests/test-audit-sink-trust.py`; runs in CI.
- `tests/test-command-refs.py`: no `/conduct` Bash entry is unscoped; runs in CI.
- `tests/test-gemini-review.sh`: the read-only reviewer's tool list, the nonce fence on every
  prompt, the refusals, and that only agents that must run the wrapper are not read-only.
- `tests/test-gate-contract.py`: S6 covers a fractional source across an integer boundary, between
  sub-steps, backward, and `5.7 -> 6`.
- `tests/test-audit-emitter-retry.py`, `tests/test-audit-outbox-hook.py` and
  `tests/test-audit-emitter.sh` build their sink in the state file, so each runs with a private
  trusted config that sets `trust_state_sink`.

## 1.2.8 — 2026-11-06

Seventh patch from the 2026-11-04 release audit, after an independent re-verify of 1.2.7. This
plugin's own marketplace now pins conductor-kernel `0.2.8`. The shared emitter, hook and tests are
byte-identical with conductor-kernel 0.2.8 (the hook modulo its `SCHEMA_FILE` line). The aggregate
marketplace pin moves to `conductor-dev--v1.2.8`.

### Known limitations

- Write order is kept in a counter inside `.conductor-cache/audit-outbox.lock`. If that file is
  deleted, torn, replaced by an older copy or cannot be opened (including a `.conductor-cache`
  directory at mode 000) while the cache outbox, `prior_state.json` or the fallback outbox cannot be
  read, gate transitions written in that period can be lost with no `audit_events_lost` record, and
  `last_error` is then cleared. The audit-sink docs now say so; no fix ships in this release.
- A record already sent can be sent again, with the same `event_id`, while the cache outbox (which
  holds the delivered list) cannot be read and a copy of that record remains in a fallback or spill
  file that could not be removed. It is now listed with the other duplicate cases.

### Fixed

- **A clock step could still lose an event, and so could the two outbox homes blocked in turn.** The
  homes were ordered by `covers`/`awaits` flags and a `seq` taken from the clock, so a clock stepped
  back an hour, or the cache and the fallback made unreadable one after the other, lost a
  `gate_block`. Order now comes from a counter kept in the lock file: each emitter that holds the lock
  takes the next value before it reads the state file, every snapshot is saved with the counter of the
  write it came from (in the same file), and the lock file names the home holding the newest one. A
  run derives events only when it can read that snapshot and has every state write taken since;
  otherwise it holds the current one with its counter, and the held writes are diffed in counter order
  once everything needed can be read. The clock is not used for ordering at all.
- **A sent event came back after 2,000 more.** `delivered` kept the last 2,000 ids, so a record still
  in a spill file that could not be read or removed, or in a fallback that could not be removed, was
  sent again once enough events followed. An older delivered id is now kept while a queue file still
  present held it when it was last read (up to 20,000 more; past that `last_error` says some may be
  sent twice). The ids of held states already diffed, and the `audit_events_lost` record of a file
  left unreadable, are kept the same way.
- **Dropped held states never reached the sink, and `last_error` cut the note.** Past 100 held states
  the oldest were dropped with a note only. Now the emitter stops waiting, diffs from the newest
  snapshot it can read through every held state, and queues an `audit_events_lost` record (`reason`,
  `count`, `first_seq`, `last_seq`); held states whose file is deleted before it is read are reported
  the same way. `audit_sink.last_error` keeps 2,000 characters instead of 200.
- **A writer that drops `emit_count`/`last_error` got one of three repeated `gate_block`s.** The event
  id came from the snapshot alone, so a state that recurred byte for byte reused the ids of its first
  occurrence. The id basis now includes the snapshot's counter (or held-state id).
- **With neither home writable a record could be sent twice.** The events were sent from memory and
  derived again, with nothing to say they had been sent. The queue and the state writes it came from
  now go to a spill file, which is sent from and read like an outbox.

### Changed

- An emitter that times out on the lock keeps the state it read in a spill file (marked with the
  counter it saw plus one half) for the lock holder to diff, rather than records derived from the
  snapshot on disk.
- `SECURITY.md` and `docs/AUDIT-SINK-CONFIG.md` state the tested guarantees and list the cases that can send an event twice
  or lose one.
- `scripts/copies-manifest.json`: the emitter note no longer carries a date.

### Tests

- `tests/test-audit-emitter-retry.py` 95 -> 125 (22 fail at 1.2.7): the lock
  header and held-state bookkeeping, the pin bound, the snapshot choice (header, no header, stale
  header, unreadable snapshot, a missing counter); homes blocked in turn with 1 and 8 emitters per
  write; the clock stepped an hour back and forward; a delivered `gate_block` past more than 2,000
  events with its spill unreadable, its spill unremovable, the fallback unremovable, and the
  fallback unremovable then unreadable; a busy emitter's state read late; a lock lost between
  load and save; an unreadable newest snapshot not written over; the held-state cap and removed held states reported to the sink;
  `last_error` past 200 characters; a recurring state, held and not; the lock header torn and
  deleted; `prior_state.json` deleted; a spill file as the home. The home-order and held-bound
  checks of 0.2.7 are replaced by these.

## 1.2.7 — 2026-11-06

Sixth patch from the 2026-11-04 release audit, after an independent re-verify of 1.2.6. This
plugin's own marketplace now pins conductor-kernel `0.2.7`. The shared emitter, hook and tests are
byte-identical with conductor-kernel 0.2.7 (the hook modulo its `SCHEMA_FILE` line). The aggregate
marketplace pin moves to `conductor-dev--v1.2.7`.

### Fixed

- **The dirty-tree ratchet let a rename onto an excluded name through.** A staged `git mv` of tracked
  code onto `.conductor-audit-outbox.lock`, the fallback outbox, a spill name, `workflow-state.json`
  or `.conductor-cache/` hid the deletion of its source, so uncommitted removal of code passed a
  phase transition. A rename or copy is now judged by its source path as well as its destination.
- **An event could still be lost when an unreadable outbox became readable again.** 0.2.6 chose the
  newer queue by the unreadable file's identity (inode, size, mtime), so a `touch`, a restore with
  `cp -p`, or a hard-link swap while it was unreadable made the older snapshot win and the second
  `gate_block` was never derived. No file identity is used now: records from both homes and spill
  files are merged by `event_id`, each save records which other home's snapshot it already includes
  (`covers`), and `seq` is max(previous + 1, the clock in ns).
- **A transition was lost while the fallback outbox was unreadable.** The cache's `prior_state.json`
  was stale (the newer snapshot was in the unreadable fallback), so a fail->pass `gate_pass` and its
  `gate_decision` were never derived. While the fallback is unreadable and the cache outbox does not
  cover it, nothing is derived from the stale snapshot: each state write is held (at most 100, the
  oldest dropped with an `AUDIT EVENTS LOST` note), including those of an emitter that could not get
  the lock, and diffed in order from the fallback's snapshot once it can be read.
- **A sink's text still reached `last_error` through errors that are not `HTTPError`.** A malformed
  status line (`BadStatusLine`), a dropped connection or a refused redirect reported the exception's
  message. Any HTTP-layer failure now reports the status code, or the exception's class name only.

### Tests

- `tests/test-audit-emitter-retry.py` 67 -> 95 (15 fail at 0.2.6): an unreadable outbox readable again
  after a touch, an mtime +1 ns, a `copy2` restore and a hard-link swap; the fallback unreadable (chmod
  only and touched; exact order pass, pass->fail, fail->pass, pass->fail); a busy emitter while the
  fallback is unreadable; a fallback created before any cache outbox, and an older fallback the
  cache outbox covers, each made unreadable; a raw-socket sink with a malformed status line, status code and version
  and a refused redirect; in-process checks that the temp file is fsynced before the rename and the
  directory after it, that a torn outbox that cannot be moved aside is not written over, of the home
  order rules, the held-state merge and bound, the clock-based `seq`, the snapshot used when the cache
  outbox is unreadable, and the `printable` caps. Runs on Python 3.9 (an f-string needed 3.12).
- `tests/test-audit-outbox-hook.py` 35 -> 49 (6 fail at 0.2.6): six `git mv` cases onto excluded names
  (one with the state directory a subdirectory), spill and temp names one character too short or
  long, the emitter's files in a subdirectory state directory, and the 300-character cut of an alert
  line.

### Changed

- Dated rulings, review names and dates, and review-round notes removed from shipped comments,
  docs, schema descriptions and tests (`agents/research.md`, `agents/retrospective.md`,
  `scripts/copies-manifest.json`, `tests/test-audit-emitter-parity.py`, `scripts/change-log-query.sh`,
  `hooks/scripts/post-state-write.sh` and others).
- `docs/adversarial-review-2026-08-13.md` removed: an internal review record of an earlier
  branch, not documentation of this plugin; nothing referred to it. Review and date notes also
  removed from `scripts/verify-agent-tools.sh`, `hooks/scripts/change-tracker.sh`,
  `hooks/scripts/lib/change-tracker-helpers.sh`, `tests/test-hermes-hooks.sh`,
  `workflows/hardening-loop.js`, `agents/conductor.md` and `schemas/conductor-state.schema.json`.

## 1.2.6 — 2026-11-06

Fifth patch from the 2026-11-04 release audit, after an independent re-verify of 1.2.5. This
plugin's own marketplace now pins conductor-kernel `0.2.6`. The shared emitter, hook and tests are
byte-identical with conductor-kernel 0.2.6 (the hook modulo its `SCHEMA_FILE` line). The aggregate
marketplace pin moves to `conductor-dev--v1.2.6`.

### Fixed

- **An event was lost when an unreadable outbox became readable again.** While the cache outbox
  could not be read, the fallback counted its `seq` from the files it could read and restarted low;
  once the old outbox was readable again its higher `seq` won and its old snapshot was used, so the
  fallback's newer snapshot was discarded and an event derived after it (a second `gate_block`) was
  never sent. A queue saved while the other home is unreadable now records that file's identity
  (inode, size, mtime); while the other file is still that file, the newer queue and its snapshot
  win whatever the `seq` numbers say. Events queued in the formerly unreadable file are sent after
  the events sent meanwhile.
- **The dirty-tree ratchet still let some paths through.** `:!workflow-state.json` and
  `:!.conductor/change-log.jsonl` matched directories of those names (`workflow-state.json/evil.py`),
  and names built to fit the outbox patterns (`.conductor-audit-outbox.json.corrupt-evil.py`,
  `.conductor-audit-outbox.spill-evil.json`, a file literally named `.conductor-audit-outbox.jso[n]`)
  passed. The ratchet now lists every changed file (`git status -z --untracked-files=all`) and
  excludes only exact names: the two state files, the change log, `.conductor-cache/`, and the
  emitter's files in the forms it writes (`spill-<32 hex>.json`, `<name>.<8 chars>.tmp`,
  `<name>.corrupt-<time>-<pid>`).
- **A hostile HTTP sink's reason phrase reached `last_error` and the operator's systemMessage.**
  HTTP errors are now reported as the status code only; every alert line and `last_error` are
  reduced to printable ASCII, and the hook drops anything else before the systemMessage.

### Tests

- `tests/test-audit-emitter-retry.py` 58 -> 67: the outbox readable again (both `gate_block`s and
  all four `gate_decision`s delivered), an unreadable fallback with a read-only cache not written
  over, a lock file swapped while an emitter waits in `flock` (the post-flock inode check), and a
  hostile HTTP sink; an unreadable spill counted as lost once. `tests/test-audit-outbox-hook.py`
  19 -> 35: `/` inside a wildcard part, built-to-match names, directories named like the state
  files, the ad-hoc (`_emit_adhoc_audit`) alert path, and a control character in a file name, in the
  emitter's text and in the hook's own filter.

### Changed

- Dated ruling and round notes removed from `scripts/agy-print.sh`, `tests/test-agy-print.sh`,
  `scripts/copies-manifest.json`, `hooks/scripts/lib/audit_emitter.py` and
  `hooks/scripts/post-state-write.sh`.
- `tests/fixtures/agent-tools/bad-shape-hash-item/agent-hash-item.md` no longer refers to a review
  round.

## 1.2.5 — 2026-11-05

Fourth patch from the 2026-11-04 release audit, after an independent re-verify of 1.2.4. This
plugin's own marketplace now pins conductor-kernel `0.2.5`. `hooks/scripts/lib/audit_emitter.py`,
`hooks/scripts/post-state-write.sh` (modulo its `SCHEMA_FILE` line),
`tests/test-audit-emitter-retry.py` and the new `tests/test-audit-outbox-hook.py` are
byte-identical with conductor-kernel 0.2.5. The aggregate marketplace pin moves to
`conductor-dev--v1.2.5`.

### Fixed

- **An outbox, fallback or spill file that could not be read was written over or deleted.** A queue
  file the emitter could not open (mode 000, or owned by another user after a `sudo` run) was
  reported as unreadable and then replaced by a new, empty outbox, or, for a spill file, deleted
  unread: its queued events were gone and the next clean write cleared the only report. Such a file
  is now left in place, never written over or deleted, and read again on every write, so its events
  are sent once it becomes readable; until then `last_error` says its events are `UNRECOVERED`, and
  the queue is kept in the other home. Each loss (an unreadable file, or a torn file whose records
  could not all be recovered) also queues one `audit_events_lost` record (severity `error`), sent
  whether or not it is listed in `events_to_emit`, so it reaches the sink and is not hidden when a
  later write clears `last_error`.
- **A deleted or replaced lock file let two emitters own the outbox.** `flock` holds an inode, not a
  path: once the lock file was removed or replaced, a second emitter locked the new file while the
  first still believed it held the lock, and the first then wrote its stale queue over the second's
  (a `gate_block` was lost). After `flock` the emitter now checks that the locked inode is still the
  file at the lock path, retrying if not, and checks again before every outbox write; a holder whose
  lock file changed writes its queue to a spill file instead and stops sending.
- **A busy emitter with nowhere to write dropped its events even with the sink up.** When the lock
  was held past the 3 s wait and no spill file could be written, the events were only reported on
  stderr. They are now sent directly (possibly ahead of older queued events).
- **Loss and not-saved reports reached nobody when the state file could not be rewritten.** The hook
  ran the emitter with `2>/dev/null`, and `last_error` lives in the state file, so with a read-only
  state directory nothing recorded the problem. The emitter now prints `audit_emitter: ALERT: ...`
  lines for lost or unsaved events, and `post-state-write.sh` shows them to the operator in its
  `systemMessage` (`AUDIT EVENTS AT RISK: ...`, at most 3 lines).
- **The dirty-tree ratchet excluded any path starting with `.conductor-audit-outbox`.** The pathspec
  `':!.conductor-audit-outbox*'` let uncommitted source files, whole directories and modified tracked
  files with that prefix through a phase transition. The hook now excludes exactly the fallback
  outbox, its lock, its spill files, their temp files and torn copies moved aside, with `glob`
  pathspecs that cannot match `/` or a leading directory. `tests/test-audit-outbox-hook.py` covers
  17 ratchet cases (8 that must pass, 9 that must still block) and the systemMessage alert.

### Changed

- Docs no longer say the fallback outbox helps on a full disk: it is on the same filesystem as the
  cache. They now say exactly what happens when the state directory is read-only (`last_error` is
  not written; the hook's `systemMessage` is the only record).
- Dated round and session narrative removed from shipped code, hooks and tests.
- `docs/AUDIT-SINK-CONFIG.md`: deleting `.conductor-cache/prior_state.json` does not force a full
  re-emit (it said it did): events whose `event_id` was already delivered are not sent again. The
  doc now says what happens. `last_error` "clears when the next emit succeeds" now says it clears on
  a write with nothing queued and nothing to report.
- `docs/agent-tool-declarations.md` no longer cites maintainers' files that are not shipped.

## 1.2.4 — 2026-11-05 (fix round 3)

Third patch from the 2026-11-04 release audit, after an independent re-verify of 1.2.3. This
plugin's own marketplace now pins conductor-kernel `0.2.4`. `hooks/scripts/lib/audit_emitter.py`,
`hooks/scripts/post-state-write.sh` (modulo its `SCHEMA_FILE` line) and
`tests/test-audit-emitter-retry.py` are byte-identical with conductor-kernel 0.2.4. The aggregate
marketplace pin moves to `conductor-dev--v1.2.4`.

### Fixed

- **An audit outbox that could not be saved lost the failed events once the state moved on.** When
  `.conductor-cache/audit-outbox.json` could not be written (read-only cache, a non-file in the way),
  the emitter kept only the old snapshot, so the next write diffed it against a state that had moved
  on: a gate that failed and then passed never sent its `gate_block`, and the repair cleared
  `last_error`. The queue and its snapshot are now saved together, in the cache or, when the cache
  cannot be written, in `.conductor-audit-outbox.json` beside the state file (a separate file, not a
  field in the state file, because the next writer of the state file need not keep unknown fields).
  When neither can be written, the snapshot does not advance and `last_error` starts with
  `AUDIT OUTBOX NOT SAVED`. `last_error` is no longer cleared while events are queued. The hook's
  dirty-tree check ignores `.conductor-audit-outbox*`.
- **Parallel emitters lost and duplicated events.** Parallel PostToolUse hooks ran emitters on one
  state file with no lock and one shared temp-file name (8 parallel emits: events lost in 5 of 6
  runs with a broken-then-repaired sink, 1 to 9 duplicates with a healthy sink). Every emitter now
  takes an exclusive `flock` on `.conductor-cache/audit-outbox.lock` around load, diff, save, send
  and the state-file writeback, waiting at most 3 s; one that times out spills its records to a
  uniquely named file that the next emitter merges and sends. Every temp file has a unique name.
  Delivered event_ids are remembered (last 2,000), so an event derived again is not re-sent.
- **An unreadable outbox's events were never re-sent.** It is still moved aside; now every complete
  record in it is queued again, and `last_error` and stderr say how many were recovered and how many
  were lost (`count` is written before the records so the header survives a torn tail).
- **Durability.** Outbox, fallback, spill, snapshot and state-file writes go through a uniquely
  named temp file that is fsynced before the atomic rename, and the directory is fsynced after it.
- Correction to the previous entry: delivery is **at least once**, not duplicate-free. A crash
  between a send and the outbox rewrite re-sends that record with the same `event_id`.

### Tests

- `tests/test-audit-emitter-retry.py`: 18 -> 40 cases (shared with conductor-kernel). At 1.2.3: 27
  passed, 12 failed.

### Docs

- SECURITY.md and docs/AUDIT-SINK-CONFIG.md describe the outbox as built: both locations,
  at-least-once delivery with a stable `event_id`, the lock, what durable means and the limit when
  nothing can be saved. `audit_events_dropped` is listed in the out-of-band event table.
- `intent.hard_limits` "auto-escalates tier" (schema description, README, OVERVIEW, HOW-TO-USE,
  media/system-overview.md) now says it is guidance to the conductor agent; no hook reads the field.
- docs/agent-tool-declarations.md states its open verification item as product facts, without the
  build-session narrative.
- `commands/conduct.md` and `workflows/hardening-loop.js` no longer cite sections of a maintainer's
  private instruction file. `agents/conductor.md` says the compliance overview runs the
  operator-supplied doc-sync hook when one is set, instead of naming a notes tool.

## 1.2.3 — 2026-11-04 (fix round 2)

Second patch from the 2026-11-04 release audit, after an independent re-verify of 1.2.2. This
plugin's own marketplace now pins conductor-kernel `0.2.3`. `hooks/scripts/lib/audit_emitter.py`,
`tests/test-audit-emitter-retry.py` and `tests/test-script-injection.py` are byte-identical with
conductor-kernel 0.2.3. The aggregate marketplace pin moves to `conductor-dev--v1.2.3`.

### Fixed

- **Failed audit sends were lost once the state moved on.** 1.2.2 kept the old prior-state snapshot
  after a failed send, but the next write diffed it against the *current* state, so an event whose
  condition changed again in between was never sent: a gate that failed and then passed lost its
  `gate_block`, a spawned-then-killed agent lost `kill_switch` and `nhi_terminate`, phase 1→2→3 lost
  the 1→2 transition, a budget flag that flipped back lost `cost_threshold`. Every computed event now
  goes into a durable outbox (`.conductor-cache/audit-outbox.json`) before the snapshot advances; the
  outbox is sent oldest first and stops at the first failure, so queued events go out in order and
  before newer ones, and nothing already delivered is re-sent (1.2.4 corrects this: delivery is at least once, and
  parallel emitters could still lose or duplicate events). Records carry an `event_id`; ad-hoc
  events use the same outbox. The outbox holds at most 1,000 records: past that the oldest are
  dropped and replaced by one `audit_events_dropped` record, and the drop is written to
  `audit_sink.last_error` and logged on stderr. Test: `tests/test-audit-emitter-retry.py` (7/18
  before, 18/18 after).

### Docs

- `schemas/conductor-state.schema.json`: `intent.prohibited_behaviors` no longer says it is "Checked
  by PostToolUse hook" (no code reads it; SECURITY.md), and `secrets_policy` no longer says it
  "enforces" anything (no code reads it either).
- `SECURITY.md` and `docs/AUDIT-SINK-CONFIG.md` describe the outbox, its bound and the drop record.

## 1.2.2 — 2026-11-04

Security and correctness patch from the 2026-11-04 release audit. Requires conductor-kernel
`^0.2.0`; this plugin's own marketplace now pins conductor-kernel `0.2.2`, which carries the same
hook fixes. `hooks/scripts/post-state-write.sh`, `hooks/scripts/lib/state-utils.sh`,
`hooks/scripts/lib/audit_emitter.py` and `tests/test-gate-contract.py` are byte-identical with
conductor-kernel 0.2.2 (the hook differs only in its `SCHEMA_FILE=` line).

### Security

- **Command injection in the state-write hook.** `post-state-write.sh` spliced the written file's path
  and the schema path into `python3 -c` source between single quotes, and `state-utils.sh` did the
  same with the state path and the field name. A directory name containing a quote ran arbitrary
  Python inside a hook that fires on every Write/Edit with no permission prompt (present since
  2026-07-24). Values now reach Python only through argv to a quoted heredoc. The old
  `validate-plugin.sh` "injection" check could never fail (its payload's basename was not a state
  file, so the hook exited first); it now runs `tests/test-hook-injection.sh` (0/7 before, 7/7 after).
- `scripts/ingest-process-knowledge.sh` and the harness's own `python3 -c` calls follow the same
  argv rule. `tests/test-script-injection.py` scans every `*.sh` for the pattern.

### Fixed

- **Gate blocks now reach Claude Code on every harness version.** The hook printed
  `{"decision":"block"}` and exited 1, a non-blocking error code that older Claude Code versions
  neither parse nor show. It now exits 2 with the reason on stderr and keeps the JSON on stdout.
- **Failed audit sends were dropped for good.** `audit_emitter.py` saved its prior-state snapshot even
  when a send failed, so those events were never re-detected. The snapshot now advances only when
  every event of the write was sent; the next write re-sends the rest (at-least-once).
  Test: `tests/test-audit-emitter-retry.py`.
- **Schema vs emitter (`schemas/conductor-state.schema.json` `audit_sink`).** The transport default
  said `file` while the emitter uses `syslog-udp` when transport is omitted; it now says `syslog-udp`.
  `substrate` was missing from the transport enum and `gate_cold_start`, `gate_shed`,
  `domain_initiator_mismatch`, `phase_unparseable`, `tier_reclassified` and `phase_rollback` from
  `events_to_emit`, so documented configurations raised a schema warning on every write. The
  `syslog_target` default (which the emitter never applied) is removed. Test: `tests/test-schema-sink.py`.
- **`/conduct` dispatch ids** named agents that do not exist (`conductor-dev:architect` …); they now
  use the frontmatter names (`conductor-dev:conductor-architect` …). The four skill subcommands
  reached the kernel through `${CLAUDE_PLUGIN_ROOT}/../conductor-kernel`, which exists only in a
  sibling checkout; they now use `CONDUCTOR_KERNEL_ROOT`. Test: `tests/test-command-refs.py`.
- **F5** `phase_unparseable` now carries the real tier; the **git ratchet** also excludes
  `workflow-state.json`.
- **CI:** removed the `yaml-lint`, `agent-consistency` and `skill-references` jobs, which scanned
  kernel-owned `skills/` paths that do not exist here and always passed; `validate-plugin.sh` now
  SKIPs the skill-reference section visibly instead of passing over nothing.

### Documentation

- Docs now match the hook and emitter: the write lands and the hook reports the block (exit 2,
  stderr + JSON) and keeps re-blocking; Bash writes of the state file are never gated; schema
  failures are warnings; failed audit sends are retried; the record `source` is `conductor-kernel`
  (the Wazuh rules and dashboard filter said `conductor-plugin` and matched nothing); `syslog-udp`
  is the default transport and `file` the recommendation.
- Kill-switch and budget enforcement, hookify rules, the `writing-skills-agentskills-extension`
  skill and unreachable commit hashes are cut or listed as not implemented. Counts corrected (17
  specialists, 15 gates, 10 s / 30 s hook timeouts, kernel `^0.2.0`), the
  change-tracker's behaviour outside workflows is documented, and 58 stale kernel agent names in the
  agent prompts now use `conductor-kernel:<name>`. Agent cards carry the qualified ids.
- Canonical block re-synced from conductor-kernel 0.2.2. Sanitized: private-plugin name-drops,
  estate-specific SIEM notes, the maintainer's checkout layout in `scripts/copies-manifest.json`.
- The `/conduct` argument-hint lists the `workflow`, `promote-skill` and `promote-skill-patch`
  subcommands; the 1.x history below drops commit hashes that are not in this repository.
- `docs/conductor-dev.cyclonedx.json` now reports 1.2.2.

## 1.2.1 — 2026-10-29

Security patch. Requires conductor-kernel `^0.2.0` (unchanged).

### Changed

- Agent-card `allowed_callers` now use the gateway's caller types (`agents/conductor-agent-gateway.md`): `conductor` (was `local`), `remote_instance` (was the old remote caller type), `telegram-bridge` (was `telegram_bot`), `n8n` (was `n8n_workflows`). Schema enum and the 10 cards are updated; custom cards using the old names fail schema validation until renamed.
- This plugin's own marketplace now pins conductor-kernel `0.2.1`.
- Removed the `tags` frontmatter key from `agents/conductor-api-docs.md` and `agents/conductor-refactor.md`. Claude Code does not recognise it and logged a WARN for each file at load; nothing in the plugin read it.

### Security

- **The Gemini (agy) leg of the adversarial review is now OPT-IN and never auto-approves
  tools.** Before, whenever `agy` was installed, `commands/conduct.md`,
  `workflows/adversarial-review.js`, `agents/conductor-qa.md` and
  `agents/conductor-code-reviewer.md` ran it with `--dangerously-skip-permissions`, with the
  diff under review (untrusted repository content) as the prompt: a prompt-injected diff could
  make agy run tools with auto-approval on the operator's machine. Now:
  - the leg runs only when `CONDUCTOR_AGY_REVIEW=1`; it is off by default;
  - every call goes through the new `scripts/gemini-review.sh`, which runs agy in plain
    headless print mode (agy auto-denies any tool that needs a permission), leads the prompt
    with a no-tools instruction, passes `--disable-slash-commands`, resolves the binary with
    `type -P` (never a shell alias) and strips `GEMINI_API_KEY`/`GOOGLE_API_KEY`;
  - its first output line is `GEMINI-STATUS: RAN | SKIPPED | UNAVAILABLE | ERROR`. Only `RAN`
    is a Gemini review. The workflow returns `geminiStatus` and `reviewers`, and `geminiRisk`
    is `null` unless Gemini ran. It used to return `"risk": "PASS"` when agy was unavailable.
  - Without Gemini, a second, independent Claude reviewer challenges each finding.
- New `tests/test-gemini-review.sh` (wrapper behaviour with a stub agy, the workflow run with
  stubbed Workflow primitives via `tests/lib/run-adversarial-workflow.mjs`, and a repo-wide grep
  that fails on any agy command line carrying `--dangerously-skip-permissions`).

### Fixed

- The Gemini review prompt in `commands/conduct.md` never contained the diff: the nested
  quoted heredoc wrote the literal text `${DIFF_PAYLOAD}`. The prompt file is now built with
  `printf`, so the diff goes in verbatim and nothing in it is expanded.
- `tests/test-session-start-preflight.sh` covers a failing status summary: the Code Hardener
  preflight warning must still appear (guards `|| STATUS=""` against a return to `|| exit 0`).
- `scripts/check-gate-contract.sh` (shared byte-for-byte with conductor-kernel 0.2.1): repos are
  identified by `plugin.json` name instead of directory name, and absent optional roots no
  longer fail `STRICT=1`. The `gate-contract` CI job sets `CONDUCTOR_REQUIRED_ROOTS: "kernel dev"`.

### Privacy

- `agents/conductor.md`: the audit-sink example no longer names a private host.
- `agents/conductor-agent-gateway.md`, `schemas/conductor-state.schema.json`: the remote Claude
  Code caller is `remote_instance` (the kernel's `auth-config.yaml` name) instead of a private
  host alias, and its IP allowlist variable is `REMOTE_ALLOWED_IP`.

### Upgrading

- To keep the dual-AI review, set `CONDUCTOR_AGY_REVIEW=1` (shell, or the `env` block of
  `.claude/settings.json`). Without it the adversarial review runs with Claude alone and
  records `geminiStatus: "SKIPPED"`.
- If a gateway registry or agent card used the old remote-caller name, rename it to
  `remote_instance`; the remote caller's IP allowlist variable is now `REMOTE_ALLOWED_IP`.

## 1.2.0 — 2026-10-29 dogfood port

First release built from the maintainers' running copy (1.1.2) merged with the
repository's own fixes. Requires **conductor-kernel 0.2.x**.

### Added
- **Least-privilege `tools:` on every agent (REQ-AIA-083)** — all 18 agents declare an explicit `tools:` list; `Task` is held only by `conductor.md`. New `scripts/verify-agent-tools.sh` plus `tests/test-verify-agent-tools.sh` (57 executed cases) and an `agent-tools` CI job reject a missing `tools:`, any `allowed-tools:`, and `skills:` / `memory:` keys.
- **Hardening loop pinned to the target repo** — `workflows/hardening-loop.js` now requires `{projectName, projectPath, hostPath}` and drops (and reports in `droppedOutOfRoot`) any finding whose file does not resolve under `hostPath`, so fix agents can no longer edit a different repository.
- **Plugin dependency** — `.claude-plugin/plugin.json` declares `conductor-kernel` (`^0.2.0`) with no `marketplace` field, so it resolves in the marketplace conductor-dev was installed from. This repository's `.claude-plugin/marketplace.json` lists `conductor-kernel` too (github source, ref `conductor-kernel--v0.2.0`), so both the umbrella `bulletproof` marketplace and the per-repo marketplace install the kernel automatically.
- `docs/CONFIGURATION.md` and `config.example` — every environment variable, its default, and what happens when it is unset.
- Tests: `tests/test-sanitize.py` (multi-word quoted secrets are redacted in full) and `tests/test-session-start-preflight.sh` (Code Hardener preflight matrix); both run from `tests/validate-plugin.sh`, which now also checks that the manifest and marketplace versions agree and runs `claude plugin validate`.

### Changed
- **Code Hardener preflight degrades to a warning when not configured.** With `CODEHARDENER_URL` unset and nothing answering at `http://localhost:7002`, the SessionStart preflight prints a `WARNING` naming the variable instead of a failure notice. A configured but unreachable URL still produces the `PREFLIGHT` notice. The gate itself is unchanged. The notice JSON is now built with `jq`, so a URL containing quotes cannot corrupt it.
- Code Hardener location is configurable everywhere it is used (`CODEHARDENER_URL`, `CODEHARDENER_USER`, new `CODEHARDENER_CODE_DIR`); the hardening workflow receives them as `args.codehardenerUrl` / `args.codehardenerUser`. Project creation uses the `repositoryUrl` field and reuses an existing project by name.
- Adversarial review calls `agy` (the CLI formerly published as `gemini`) with `--output-format text` and an explicit `--print-timeout`, so a long validation no longer times out into a silent pass.
- Git ratchet ignores only the change tracker's own `.conductor/change-log.jsonl` (M1b) and is scoped to the project directory.
- Gate-contract (Track A) instruments: copies manifest, cross-root checker and propagator; order-independent concurrent hook evaluation; loud gate shedding.
- `hooks/scripts/lib/audit_emitter.py` is now the conductor-kernel 0.2.0 file byte-for-byte (declared `identical_everywhere` in `scripts/copies-manifest.json`): a `substrate` audit sink in a dev workflow now records events instead of returning early, the substrate interpreter/cwd come only from an operator-owned config (`CONDUCTOR_AUDIT_SUBSTRATE_CONFIG`, default `~/.config/conductor-kernel/audit-substrate.json`), and emitted events carry `"source": "conductor-kernel"`.
- Hook `timeout` values are now in **seconds** (SessionStart 10, gate hook 30, change tracker 5), the unit Claude Code documents (https://code.claude.com/docs/en/hooks); the previous `5000` / `10000` were millisecond-style values that Claude Code reads as roughly 83 and 166 minutes. Hook commands quote `${CLAUDE_PLUGIN_ROOT}`.
- `.claude-plugin/plugin.json` is the single version source. It no longer carries `hooks`, `commands`, `agents`, `skills`, `requires` or `services` (the loader rejected those forms); the optional-service descriptor lives in the loader-ignored root `plugin.json`, which no longer carries a version.
- `SECURITY.md`: report vulnerabilities through GitHub Security Advisories.
- README: install ids (`conductor-dev@bulletproof` recommended, `conductor-dev@conductor-dev` per-repo), an Updates section, and reworded claims about schema validation, cost ceilings and Gemini validation to match what the code enforces.

### Fixed
- Quoted secrets in dotenv-style assignments are redacted in full by `scripts/lib/sanitize.py` (a value like `"my secret value"` previously leaked everything after the first space).
- A failure building the session status no longer skips the preflight checks that follow it.
- Dependency resolution from the umbrella `bulletproof` marketplace: the dependency previously named `marketplace: "conductor-kernel"`, so a user who installed from `bulletproof` got conductor-dev disabled with `Dependency conductor-kernel@conductor-kernel is not installed` even after installing `conductor-kernel@bulletproof`. The `marketplace` field is gone and `allowCrossMarketplaceDependenciesOn` was dropped from this repo's marketplace (no cross-marketplace dependency remains).

### Migration
- Install or upgrade `conductor-kernel` to 0.2.x **before or together with** this release; with an older kernel, Claude Code keeps conductor-dev disabled and `claude plugin list` names the unmet requirement.
- If you run Code Hardener somewhere other than `http://localhost:7002`, or want the preflight to treat it as configured, set `CODEHARDENER_URL` (see `docs/CONFIGURATION.md`). If you never run it, set `CONDUCTOR_SKIP_HARDENING=1` to silence the warning.
- If your Code Hardener mounts a directory other than `~/Code` at `/host-code`, set `CODEHARDENER_CODE_DIR`.
- Hardening workflow callers must now pass `hostPath` (absolute host path of the target repo); the script refuses to run without it.

## [1.1.0] — 2026-05-12

### Changed (BREAKING for downstream callers — see Migration)
- **Renamed plugin** `conductor` → `conductor-dev`. Plugin directory renamed from `conductor-plugin` to `conductor-dev`. Git history preserved via `mv`.
- **Split off conductor-kernel**: 19 domain-agnostic agents and all 14 skills migrated to the new sibling plugin `conductor-kernel` (v0.1.0). conductor-dev now declares `"requires": { "conductor-kernel": ">= 0.1.0" }` in `plugin.json`.
- **/conduct command**: the orchestration prose (tier classification, dispatch, validation, gates, state, context, outcomes, workflow templates, critical rules) is now a `BEGIN_CANONICAL`/`END_CANONICAL` block duplicating `conductor-kernel/lib/dispatcher-core.md` verbatim. Domain-specific argument routing, Code Hardener QA Phase, and Adversarial Code Review Phase remain in conductor-dev. Edit canonical source first, then re-run `scripts/ci-dispatcher-diff.sh` (REQ-CDV-004).
- **Kernel agent references**: all `conductor-critic`, `conductor-gemini-validator`, `conductor-completeness-validator`, etc. references in conduct.md now use the qualified form `conductor-kernel:<name>`. Dev agents remain available as `conductor-dev:<name>`.
- **Agent cards**: 4 kernel-bound cards (ciso, compliance, pentest-coordinator, research) removed from `agent-cards/`. The 11 remaining dev cards have their `agent_id` field rewritten from `conductor-<name>` to `conductor-dev:<name>`. Card hashes will be recomputed in a follow-up commit.
- **`.claude-plugin/marketplace.json`** updated to reflect new plugin name and `requires` declaration.

### Removed (moved to conductor-kernel)
- **Agents (19)**: `conductor-analyze-codebase`, `conductor-bug-find`, `conductor-checkpoint`, `conductor-ciso`, `conductor-completeness-validator`, `conductor-compliance-overview`, `conductor-compliance`, `conductor-critic`, `conductor-event-router`, `conductor-gemini-validator`, `conductor-llm-security`, `conductor-outcome-collector`, `conductor-pentest-coordinator`, `conductor-prediction-engine`, `conductor-recovery-engine`, `conductor-research`, `conductor-retrospective`, `conductor-secrets-lifecycle`, `conductor-supply-chain-security`. Dispatch as `conductor-kernel:<short-name>`.
- **Skills (14)**: `context-management`, `retry-policy`, `self-healing`, `state-management`, `event-automation`, `outcome-measurement`, `predictive-scaling`, `process-knowledge`, `sbr`, `dashboard-integration`, `brd-tracking`, `workflow-reference`, `agent-capabilities`, `agent-interop`. All now live in `conductor-kernel/skills/`. conductor-dev no longer exports any skills.

### Added
- `domains/dev/tracker.yaml` — dev-domain BRD tracker location (REQ-CDV-003).

### Compatibility
- Existing `conductor-state.json` files (schema_version "1.0" or "1.0.0") load against `conductor-kernel/schemas/workflow-state.schema.json` without modification (REQ-CDV-002, G-1).
- A live in-flight workflow's `conductor-state.json` validates against the kernel schema (verified at v1.1.0 release).
- Plugin cache at `~/.claude/plugins/cache/conductor/conductor/1.0.0/` may need refresh to pick up the rename; flagged for operator follow-up.

### Migration Notes
- Hooks (`hooks/hooks.json` + `hooks/scripts/`) retained verbatim. They reference paths inside this plugin (`${CLAUDE_PLUGIN_ROOT}/...`); no kernel-aware rewrite needed for v1.1.0. Future Phase 3+ may move hook scripts to kernel.
- Agent quality registry (`data/agent-quality-registry.json`) retained verbatim; its agent name keys are dev-domain only (kernel agents track their own quality in `conductor-kernel`).
- Schema file `schemas/conductor-state.schema.json` retained at v2.0 for legacy validation. New workflows should target `conductor-kernel/schemas/workflow-state.schema.json` v3.0.

## Pre-1.2.0 work (previously listed as Unreleased; first published in 1.2.0)

### Added
- **Least-privilege agent tool declarations (REQ-AIA-083)** — all 18 `agents/*.md` files now declare an explicit, least-privilege `tools:` frontmatter list derived from each agent's own documented behavior, closing the privilege-escalation path where every agent ran with the harness default of every tool available. `conductor-api-docs.md`'s decorative `allowed-tools: Bash(find:*)` (never honored by the harness for agent frontmatter) is replaced, not duplicated. `Task` — the tool that lets an agent dispatch another agent — is now held by exactly one agent, `conductor.md`; every other agent, including `conductor-agent-gateway`, lost it. New `scripts/verify-agent-tools.sh` (reusable against any agents directory) and a `.github/workflows/validate.yml` `agent-tools` CI job fail the build if any agent omits `tools:`, carries `allowed-tools:`, or carries `skills:`/`memory:` (a measured tool-grant-widening risk on this harness). Adversarial validation found and fixed five ways the gate could be walked past (symlinked agents, `null`/`~`/whitespace-only YAML forms, inline comments after an empty value); the fix decides emptiness by shape rather than by a literal list, and 33 executed fixture cases lock in the regression. Runtime enforcement of the declared restriction is a post-merge verification obligation, not yet observed (REQ-AIA-083-6). See `docs/agent-tool-declarations.md`.
- **Deterministic Workflow scripts** (`workflows/`): the Code Hardener hardening loop (`hardening-loop.js`) and dual-AI adversarial review (`adversarial-review.js`) run as `Workflow`-tool scripts, making their mandatory steps unskippable code. Invoked opt-in via `/conduct workflow <hardening|adversarial>`. Structural validation via `tests/test-workflow-scripts.sh`. The conductor remains the spine (state, gates, human approvals); scripts are phase-scoped muscle. Verified structurally and at the Code Hardener `/api/v1` contract level; a full live scan was deferred pending Code Hardener scan quota.
- **Hermes-inspired enhancements (E1–E6, REQ-CDV-HERMES-001–015)** — six enhancements, delivered as a single MAJOR-tier workflow (`hermes-inspired-enhancements`):
  - **E6 Change Tracker** (REQ-CDV-HERMES-001/002) — PostToolUse hook writes an append-only JSONL audit log of every Write/Edit/MultiEdit call to `.conductor/change-log.jsonl` with file path, SHA-256 before/after, lines changed, trigger classification, and BRD-ref attribution. CISO-001 denylist redacts secrets (`*.env`, credentials).
  - **E4 Bounded Memory with capacity awareness** (REQ-CDV-HERMES-003/004) — region-marker-aware Live Notes edits in `~/.claude/memory/MEMORY.md` via `memory-note.sh` (add/replace/remove). 2200-char hard cap. SessionStart hook recomputes capacity header. mkdir-atomic locking + index-block contamination check.
  - **E2 Progressive Disclosure of skills** (REQ-CDV-HERMES-005/006) — `build-skill-index.sh` aggregates 124 skills across user + kernel + domain-plugin + marketplace into `~/.claude/skill-index.json` (50KB cap with category-only fallback). New subcommand `/conduct refresh-skill-index`. Reference launchd plist for nightly rebuild.
  - **E3 Programmatic Tool Calling (code-mode)** + **E5 agentskills.io alignment** (REQ-CDV-HERMES-007/008/012-015) — code-mode dispatch via `mcp__MCP_DOCKER__code-mode` with envelope template + audit MCP; `agentskills-validator.sh` + new subcommand `/conduct skill publish` for portable agentskills.io-compliant skill bundles; companion `writing-skills-agentskills-extension` skill.
  - **E1 Agent-Authored Skills promotion pipeline** (REQ-CDV-HERMES-009/010/011) — retrospective agent drafts SKILL.md for trajectories with ≥3 successful invocations (CISO-003 prompt-injection sanitization). New subcommands `/conduct promote-skill <slug>` and `/conduct promote-skill-patch <patch_path>` with operator APPROVE/REJECT stdin gate. Schema `skill_promotion` block (candidates[] + patches[]) with strict `additionalProperties: false` on array items.
  - **Hardening (commits `2ef0a81`, `e26fdb1`)** — Code Hardener score 1000/1000 across 12 scanners (trivy, gitleaks, opengrep, checkov, grype, syft, ruff, oxlint, actionlint, jscpd, typos, package-validator). Claude adversarial review remediated 3 HIGH (grep-cF idiom causing silent marker-validation failure, macOS-missing `timeout` killing trigger classification, jq fan-out on PostToolUse hot path) + 3 MEDIUM + 2 LOW. Gemini-CLI structurally unavailable (agy is agent-mode shape, not one-shot); documented as single-reviewer degradation.
- `SECURITY.md` with vulnerability disclosure policy, supported-version matrix, scope, and trust model
- `CHANGELOG.md` (this file) for compliance-grade change history
- `.github/workflows/validate.yml` CI workflow: shellcheck on hooks, JSON schema validation, YAML lint, agent registry consistency check
- `tests/validate-plugin.sh` local validation runner for pre-commit verification
- `.gitignore` covering auto-generated artifacts (`conductor-last-status.txt`, `.conductor-cache/`)
- `agents/conductor-secrets-lifecycle.md` — credential lifecycle agent (rotation, vault enforcement, leak prevention)
- `agents/conductor-supply-chain-security.md` — SLSA provenance + artifact signing agent
- `agents/conductor-retrospective.md` — workflow retrospective + process-knowledge mining agent

### Fixed
- `hooks/scripts/post-state-write.sh`: replaced `${SESSION_DIR:-/tmp}/conductor_last_phase` with per-project `.conductor-cache/` to eliminate symlink race condition on shared hosts. Symlinks at the cache path are now rejected before write.

### Changed
- Code Hardener API calls in `conduct.md` migrated from the legacy `/api/*` routes to the redesigned `/api/v1/*` contract (`repoUrl`→`repoPath`, findings nested under scans).
- `README.md` rewritten to reflect actual plugin contents: 34 agents (was claimed 13), 13 skills (was claimed 7), full PRDs 12-17 implementation, Gemini validation, and hookify enforcement integration
- `skills/process-knowledge/SKILL.md` clarifies that the YAML-direct interface is v1 (current) and PRD-aligned MCP tools (`process_query`, `process_lookup`, `process_validate`) are tracked as v2
- `.claude-plugin/plugin.json` restored explicit `hooks`, `commands`, `agents`, `skills` declarations for clearer compliance auditing

### Documentation
- Added cross-reference to PRDs 12-17 in `README.md`
- Documented agent count source-of-truth as `skills/agent-interop/references/agent-registry.yaml`

## [1.0.0] — 2026-04-16

### Added
- Initial plugin release with 31 agents, 13 skills, schema, hooks
- `conductor-state.json` schema (v2.0.0, 1,913 lines)
- PostToolUse hook with programmatic phase-gate enforcement for STANDARD/MAJOR tiers
- Independent Gemini validation framework via `conductor-gemini-validator`
- 4 hookify enforcement rules: `require-conductor-state`, `enforce-phase-sequence`, `require-gemini-validation`, `conductor-prompt-detection`
- BRD tracking via `BRD-tracker.json` schema and extraction methodology
- Tier-based critic gate enforcement (advisory for MINOR, blocking for STANDARD/MAJOR)
- Cost tracking and denial-of-wallet protection
- Intent engineering layer (objectives, trade-offs, delegation_boundaries, hard_limits)

### Security
- All hook scripts have `chmod 700` permissions
- No hardcoded secrets in repository (verified via gitleaks)
- Audit sink for external syslog emission survives agent compromise
- Prohibited behavior monitoring with kill-switch via PostToolUse hook
- NIST SSDF + OWASP Top 10 2025 + supply chain + container + Zero Trust coverage in `conductor-ciso`

### Compliance
- Schema covers SOC 2, GDPR, HIPAA, PCI-DSS, ISO27001, FedRAMP frameworks
- C-BOM (Cryptographic Bill of Materials) generation in `conductor-ciso`
- PQC readiness assessment field in `project_characteristics`

[Unreleased]: https://github.com/BulletproofSoftwareAI/bulletproof-conductor-dev/compare/v1.1.0...HEAD
[1.1.0]: https://github.com/BulletproofSoftwareAI/bulletproof-conductor-dev/compare/v1.0.0...v1.1.0
[1.0.0]: https://github.com/BulletproofSoftwareAI/bulletproof-conductor-dev/releases/tag/v1.0.0
