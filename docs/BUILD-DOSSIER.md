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
| A result per test | any JUnit XML file in the release gate's evidence folder, or a green design run (`record-run.py design --green`), or `--run FILE` | no dossier |
| A signing key | `bpc dossier keygen FILE` outside the project, then `BPC_DOSSIER_KEY=FILE` and `BPC_DOSSIER_PUBLIC_KEY=<the public key it prints>` | a dossier marked UNSIGNED; the script never makes a key |
| `CONDUCTOR_KERNEL_ROOT` | the installed conductor-kernel | recorded checks and design rules are left out, each by name |

## How a test counts for a requirement

- its name carries the requirement's id: `test_FR_2_rejects_bad_urls`, or `FR-2: rejects bad urls` in JavaScript;
- or it is in a file that `BRD-tracker.json` lists under the requirement's `test_files`. A JavaScript file is
  matched when the runner writes the file's path as the JUnit `classname`, as vitest does;
- or a design rule names both the requirement and the test.

A requirement is proven when every such test passed on the released commit, and every listed file had a test that
ran. That a test names a requirement is the builder's claim: the dossier does not show that the test really checks what
the requirement asks.

## What ties it to the release

The release gate's `gate-result.json` names the commit. For a tagged release, the evidence must still be what the
manifest named in the tag lists: a changed file, a moved tag, or a state file that names another commit stops the
dossier. A recorded check or design rule counts only when its code fingerprint is the released commit's. For a
refused release the dossier is still built, says so, and uses the evidence as found, because only a tag pins it.

The signature shows who made the dossier and that nothing changed since. It does not show that the recorded run
happened as recorded: whoever holds the key vouches for that.

## What stays out

Log text. A JUnit file is reduced to test names and outcomes, and a check or rule is cited by its record, which
gives the SHA-256 of its output. Code Hardener's reports are not copied, because they can quote code and secrets.
gitleaks' report (run with `--redact`) keeps the rule, file, line and commit of a finding, not the commit's author,
mail address, date or message. The other scan reports are copied as the gate wrote them, and semgrep's can quote
source lines, so look at it before you share the folder.

## Where it goes

`.conductor-dossier/<tag>-<n>/`, ignored by git, with all gaps in `.conductor-dossier/<tag>-<n>.gaps.json`. Start
with `dossier.md`. Anyone with your public key can check the folder offline:
`bpc dossier verify <folder> --anchor <public key>`.

Exit codes: 0 built and checked with nothing missing, 1 built and checked with gaps, 2 usage error, 3 no dossier.
