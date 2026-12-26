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
- The options stand after the path of `--prd` (or after `new`) and before the description.
- Anywhere else in a `/conduct` command, `--expect` or `--sha256`, also inside a word, and `--design` block the prompt. `--design`
  does not count when a letter, a digit or `_` stands right before it, or one of these or a hyphen right after it: `shop--design`,
  `--designer` and `--design-tokens` pass.
  Other dashes, one dash, `_` for `-` and quotes make no difference. Another misspelling is not noticed and becomes part of the
  description: look for the `APPROVED-SOURCE` line at the start.
- So a description that mentions such an option is blocked too, also in a run without approved versions. Write its name without the
  hyphens: "a tool with a design option".
- Without these options there is no other change to a run.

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

The start and resume also ask git whether a commit would hold the same bytes. If not, they refuse and name the remedy, because the gate
could never pass. A file that git ignores must be committed with `git add -f`. For one whose line endings or encoding git changes, or that
a filter such as Git LFS replaces, the refusal lists the git attributes the file has. Give this file `-text -filter -ident
!working-tree-encoding`, after the rule that sets them and in the same file: `.gitattributes` in the project or in a folder of it, or
`.git/info/attributes`. For `core.autocrlf` alone, any of them will do. In `.gitattributes` of a folder the path starts at that folder,
and `[`, `*`, `?` and spaces in a name need the quoting that `git help attributes` describes. The path is recorded as the disk writes it,
also on a disk that takes `docs/prd.md` for `docs/PRD.md`; an accented name is recorded in the form git stores (`core.precomposeunicode`).
A file that git still holds under a name with other capitals, which it does not notice on such a disk, is refused with the `git mv` that
corrects it, and a file in a submodule or in another repository with the advice to copy it into the project. In a folder without git these
questions are left out.

The record itself is compared too, on resume, in the gate and in the dossier: `approved_sources` must be what the first commit of this
run's state file has. A removed or changed record is refused. It is the same run when `initiated_at` is the same or, if one of the two
states has none, `workflow_id`. A state without either is taken for the same run, so a new run needs ids of its own. In a shallow clone
the first commit may be missing, so a run with a record is refused there until `git fetch --unshallow` has run.

A Code Hardener finding in an approved file is not fixed by the run: the fix agents are told to leave the file as it is. A person
gives a written reason for the finding, or approves a corrected version and starts a new run with it.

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
- **That the record was written, or that nobody changed it.** The Conductor writes `conductor-state.json`, and the agents of the run can
  write it too. A change is noticed once the record was committed. It is not noticed before that, when the history is rewritten, or when
  the state is given out as another run. In a shallow clone a removed record is not noticed, because a run without a record may
  go on there; the gate then refuses only when gitleaks does its secrets scan, which needs the whole history. If the Conductor never wrote the record, nothing later reports it: the hook that saw the
  options keeps nothing. Compare the hash in the tag or the dossier with the one you approved; if they name none, the run was not
  tied to a version.
- **That a run started before `git init` can go on.** With a file name in decomposed Unicode form (an accent as a character of its own) it
  is refused at the first resume, because git stores the name in another form, and needs a new run.
- **That the file was the same at every moment between two checks.** A file that is changed and put back in between is not noticed.
- On a machine without `python3` the hook does not run. The command then tells the Conductor to run the check itself, which is an
  instruction and not a lock.
