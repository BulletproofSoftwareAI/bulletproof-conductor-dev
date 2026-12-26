# The proof dossier of a finished run

One command turns what a run recorded into one folder that shows, for every requirement, the test that checks
it, the recorded result of that test, the scans, and the commit that was released:

```bash
python3 "$CLAUDE_PLUGIN_ROOT/scripts/build-dossier.py" --project .
```

It is a script: no agent and no model call. It uses `bpc dossier` from
[bulletproof-compliance](https://github.com/BulletproofSoftwareAI/bulletproof-compliance) to build, sign and
check the dossier. The first line of its output is the result, for example `12 of 36 requirements proven`.
After that it names every gap, and the command that closes it where there is one. A missing proof is always
listed as missing.

## What it needs

| Need | How | Without it |
|---|---|---|
| `bpc` with `bpc dossier build --fingerprint` | the bulletproof-compliance plugin, or `BPC_BIN` | no dossier; it says how to get it |
| A release candidate tagged by a release gate that records these inputs | `/conduct rc` | no dossier, only the list described below |
| A result per test | JUnit XML in the folder the gate names in `$CONDUCTOR_JUNIT_DIR`, one file per run (the gate's own pytest run writes it; a configured `test_command` has to), or a green design run (`record-run.py design --green`, in a conductor-kernel that has `design`) recorded before the gate | no dossier |
| A signing key | `bpc dossier keygen FILE` outside the project, then `BPC_DOSSIER_KEY=FILE` and `BPC_DOSSIER_PUBLIC_KEY=<the public key it prints>` | a dossier marked UNSIGNED; the script never makes a key |
| `CONDUCTOR_KERNEL_ROOT` | the installed conductor-kernel | recorded checks and design rules are left out, each by name |

## Not from a fresh clone

Build the dossier in the folder in which the release was made. A fresh clone is usually not enough: the kernel keeps
`.conductor/runs/` out of git, and without a listed design record there is no dossier, only the reason and the next
step. A recorded check that is missing is a gap. So keep these two together, unchanged, for as long as you may have
to build the dossier:

- `.conductor/rc/<tag>/`, the evidence folder of the release: `rc-manifest.json`, `junit/`, `scans/` and the gate's
  copy of `conductor-state.json`. `/conduct rc` has it committed.
- `.conductor/runs/`, the recorded checks and design rules. Copy it to where you keep release evidence, and put it back
  at the same path in the clone, with the tag fetched, before you build.

An auditor needs neither. Hand over the finished dossier folder and your public key: `bpc dossier verify` checks it
offline, without the repository.

## How a test counts for a requirement

- its name carries the requirement's id: `test_FR_2_rejects_bad_urls`, or `FR-2: rejects bad urls` in JavaScript;
- or it is in a file that `BRD-tracker.json` lists under the requirement's `test_files`. A JavaScript file is
  matched when the runner writes the file's path as the JUnit `classname`, as vitest does;
- or a design rule names both the requirement and the test.

A requirement is proven when every such test passed on the released commit, and every listed file had a test that
ran. That a test names a requirement is the builder's claim: the dossier does not show that the test really checks what
the requirement asks. A test that passed in one result file and was skipped in another counts as passed.

A green design run counts as a whole or not at all. When it cannot be tied to the release, or is of an earlier workflow,
and holds a rule that did not plainly pass, there is no dossier; when all its rules passed, it is left out and each rule
is a gap.

The rule behind this: damaged evidence never makes a dossier say more than the undamaged one. So a result file that the
release lists stops the dossier when it cannot be read, holds no test, or is not what its name says.

## What ties it to the release

The tag. Its message names the hash of `rc-manifest.json`, and that file lists the hash of every other piece of
evidence: the JUnit files, the scan reports, the recorded checks and design rules, and the gate's copy of
`conductor-state.json`. The requirements are read from the released commit itself. Only a file whose hash matches is
used. A listed test result, design record or summary that is gone, changed, unreadable or of another kind stops the
dossier, because what it showed is not known. Everything else is a gap by name: a file that changed or was added later, evidence of a release that was
refused, and the build's own output in `artifacts/`. A moved tag, a changed manifest or a changed copy of the state
stops the dossier.

**A dossier needs a release made by a gate that records these inputs** (JUnit files, the recorded runs and its copy
of the state in `rc-manifest.json`). An older release has none of them, so it can get no dossier; run `/conduct rc`
again with the newer gate. The release gate of this version records them.

The project has to be the top folder of its repository, because the release gate takes no other. Integrations
(`INT-...`) of the tracker are not joined to tests; the output names them as not covered.

For a refused release, or without one, the output starts with `NOT A DOSSIER, nothing is signed`. It then lists what
each requirement has and what to do next, and nothing is kept.

A recorded check or design rule must also have run on the released code, by its code fingerprint, and a check with
the command that the released `.conductor/checks.json` declares. A record that says it was declared, but is not in that
list, is left out by name. Files that an
earlier release attempt left in `.conductor/rc/` count as code there: commit or remove them before you record. Rules
of an earlier workflow prove nothing. When the kernel wrote `design-summary.json`, every finding an operator
dropped is named and never counts as met: in the output, and in `dossier.md` above the matrix with the question, the
operator's words and the time.

When the test of a design rule changed after its first run, its requirement is not proven, even though the test
passed on the released code: no record shows yet that a review looked at the change. The dossier says "Passed, test changed,
review not recorded", and the first line of the output counts it apart. The kernel compares the whole test file, so a test
added to a file that a design rule names has this effect on every rule of that file. Put a new test into a new file.

Also named: design tests that were not applied to the run, an answer or plan
that came after the last judgement, and a record the kernel set aside because something wrote it by hand.

The dossier is of the release, not of the project as it is now: line 2 of the output names the commit.

The signature shows who made the dossier and that nothing changed since. It does not show that the recorded run
happened as recorded: whoever holds the key vouches for that. The records are not signed. Whoever can edit them before
the release gate runs, or can make its manifest and tag again afterwards, can also fake what they say, such as a command,
an exit code or a result. The dossier proves what the tag names, not that nobody forged it.

A must-fix, a security finding that blocked the release while an unattended run went on, is listed as open or closed, with
the review that closed it and its commit (`must_fixes`; `must-fixes.json` in the dossier). Only a closing review records a
commit. An open one is a gap. One that no review confirms as closed counts as open, also in a state that an earlier build
of the kernel wrote.

## What stays out, and what goes in

Log text stays out. A JUnit file is reduced to test names and outcomes, and a check or rule to its known fields, with
the SHA-256 of its output. `BRD-tracker.json`, `conductor-state.json`, the commands of recorded checks and an
operator's words about a dropped finding go in as they are, so look at them before you share the folder. Code Hardener's reports are not copied, because they can quote code and secrets.
gitleaks' report (run with `--redact`) keeps the rule, file, line and commit of a finding, not the commit's author,
mail address, date or message. All scan reports go in without the source lines they
quote; the message of a finding can still name a piece of the code.

When the run was started from approved versions, `approved-sources.json` names the PRD and the design with their hashes, after a
comparison with the released commit. A difference is a gap ([APPROVED-SOURCES.md](APPROVED-SOURCES.md)).

## Where it goes

`.conductor-dossier/<tag>-<n>/`, ignored by git, with all gaps in `.conductor-dossier/<tag>-<n>.gaps.json`. Start
with `dossier.md`. Anyone with your public key can check the folder offline:
`bpc dossier verify <folder> --anchor <public key>`.

The list of gaps is about proof: a missing, failing or unbound test, check, rule or scan. How many findings a scan has
and what the gates of the run decided stands in the dossier itself and is not a gap. A STANDARD or MAJOR release without a
Code Hardener scan is one: the list says who skipped the scan and why, as the tagged `rc-manifest.json` does. So is a release
without the record of its run (`run_record`): the list says who decided that and why, and that no validation record exists.

Exit codes: 0 built and checked with nothing missing, 1 built and checked with gaps, 2 usage error, 3 no dossier.
