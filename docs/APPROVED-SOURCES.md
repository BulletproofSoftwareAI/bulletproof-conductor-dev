# Building from an approved PRD and design

A person approves a version of a PRD, or of a design, somewhere: in a dashboard, in a review, by mail. These options make
sure that a run starts from that version and from no other.

```
/conductor-dev:conduct new --prd docs/PRD.md --expect-sha256 <hash> \
  --design docs/design/shop.md --expect-design-sha256 <hash> A shop for tea
```

(On one line. The backslash is only for this page.)

- `--expect-sha256 <hash>` belongs to `--prd`.
- `--design <path>` and `--expect-design-sha256 <hash>` go together. A design can also come without a PRD: `new --design ...`.
- The options stand after the path of `--prd` (or after `new`) and before the description. Anywhere else they are refused, also when
  an editor has made one long dash of the two hyphens, so a run never starts without a check you asked for.
- Without these options nothing changes.

## What is checked, and when

| When | What | If a file differs |
|---|---|---|
| Start, before a tier, a state file or an agent | the files in the project | the prompt is blocked, nothing starts |
| `/conductor-dev:conduct resume` | the files in the project | the prompt is blocked, nothing is resumed |
| Release candidate gate, item `approved_sources` | the files in the commit to tag | no tag |
| Dossier | the files in the released commit | a gap in the dossier |

The run keeps the paths and hashes in `conductor-state.json` as `approved_sources`. The message of the tag, `gate-result.json` and the
dossier (`approved-sources.json`) repeat them, so a reviewer can compare them with the hash that was approved. The files must be
committed, or the gate does not find them.

The same checks by hand, in the project folder:

```
python3 <plugin>/scripts/prd-intake.py check --prd docs/PRD.md --expect-sha256 <hash>
python3 <plugin>/scripts/prd-intake.py sources
```

The recorded path is a plain path inside the project. An absolute path, one with `..`, one that starts with `:` or `~`, or a link that has
taken the place of the file is refused by name in all these checks.

A newer approved version needs a new run. There is no option to swap it in a run that has started, and no exception in the gate.

## The hashes

**PRD:** the SHA-256 of the bytes of the file (`shasum -a 256 docs/PRD.md`).

**Design:** one hash for the text and all its images, contract `bp-design/1`. The images of `<folder>/<name>.md` are the files in
`<folder>/<name>/`; no such folder means no images. The hash is the SHA-256 of these ASCII lines, each ending with a newline:

```
bp-design/1
text <SHA-256 of the bytes of the text>
image <SHA-256 of the bytes of the image> <file name>
```

with one `image` line per image, sorted by file name. A file name matches `[a-z0-9][a-z0-9-]{0,55}\.(png|jpg|webp)`. There are at most 12
images, and no file is larger than 4 MiB. Any other file, folder or link in the images' folder stops the check, because the hash would
not cover it. Hashes are 64 hexadecimal digits; capitals are accepted.

The plugin computes this itself and needs no other tool. A tool that writes designs may use the same contract; a change to it needs
a new name in the first line.

## What this does not prove

- **That an agent read the design or the PRD.** The Conductor names the files to the architect, the designers and the builders.
  Nothing records whether they opened them.
- **That the build meets them.** Tests, critics and your own look at the result are for that.
- **That a person approved the version, or that the approval still stands.** The plugin compares a file with the hash it was given.
  Who approved that hash, and whether it was withdrawn since, is known only where it was approved.
- **That nobody changed the record.** `conductor-state.json` is a file the agents of the run can write. The Conductor is told never to
  touch `approved_sources`, but a removed record looks like a run that never had one. Compare the hash in the dossier with the one you
  approved; if the dossier names none, the run was not tied to a version.
- **That the file was the same at every moment between two checks.** A file that is changed and put back in between is not noticed.
- On a machine without `python3` the hook does not run. The command then tells the Conductor to run the check itself, which is an
  instruction and not a lock.
