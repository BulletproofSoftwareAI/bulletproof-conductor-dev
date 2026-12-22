#!/usr/bin/env python3
"""hardening-checkpoint.py <repository> --before
       notes which files have uncommitted changes, before the fix agents of an iteration start
   hardening-checkpoint.py <repository> <commit message> < list
       commits what these agents changed

The list has one line per file that an agent was given:
  fixed <absolute path>   the agent reported a fix
  open <absolute path>    the agent failed or reported no fix
Only the "fixed" files are committed, never what else is staged. Prints one JSON object:
  status   committed | nothing_to_commit | failed
  files    how many files the list has
  ignored  files that git ignores: they are not committed, and no error
  failed   [{file, reason}]: files that changed since --before and are in no commit, listed or not, and earlier changes
           that are gone
  mixed    committed files that also contain uncommitted changes from before; the commit message names them, too
Exit 1 when `failed` is not empty (the other files are committed all the same): a new scan would then read fixes that
the commit does not have. Exit 2 when the arguments, the list or the note of --before are missing or wrong.

A listed file with uncommitted changes from before is committed as a whole, unless its agent changed nothing.
A commit hook may add files that had no uncommitted change. When it adds another one, the operator's for example, the
commit is taken back: the working files stay as they are, and the fixes stay staged.
Not seen: the files that the conductor itself writes while it works, files that git ignores and no agent was given, and
everything in a repository inside this one (a submodule, for example): its own settings can name commands that git would run.
"""
import hashlib
import importlib.util
import json
import os
import subprocess
import sys
import unicodedata


def load(name):
    """A script of this folder as a module."""
    spec = importlib.util.spec_from_file_location(name.replace("-", "_"), os.path.join(os.path.dirname(os.path.abspath(__file__)), name + ".py"))
    module = sys.modules[spec.name] = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def git(root, *args):
    return subprocess.run(["git", "-C", root, "--literal-pathspecs", *args], capture_output=True, text=True, errors="surrogateescape")


def words(answer):
    text = answer.stderr.strip() or answer.stdout.strip() or f"git ended with {answer.returncode}"
    return text[-300:].encode("utf-8", "replace").decode()


def status(root, path, *options):
    # --ignore-submodules=all: git does not start itself in a submodule
    return git(root, "status", "--porcelain", "-z", "--no-renames", "--untracked-files=all", "--ignore-submodules=all", *options, "--", path)


def content(path):
    if os.path.islink(path):
        return os.readlink(path)
    if not os.path.isfile(path):
        return ""
    digest = hashlib.sha256()
    try:
        with open(path, "rb") as fh:
            while block := fh.read(1 << 20):
                digest.update(block)
    except OSError:  # not readable for us: its size and time have to do
        try:
            return f"{os.stat(path).st_size} {os.stat(path).st_mtime_ns}"
        except OSError:
            return "unreadable"
    return digest.hexdigest()


def changes(root, top):
    """{absolute path: [git's two letters, content]} of the uncommitted changes under root."""
    answer = status(root, root)
    if answer.returncode != 0:
        sys.exit(f"hardening-checkpoint.py: {words(answer)}")
    found = {}
    for entry in filter(None, answer.stdout.split("\0")):  # git names a file twice that is in HEAD, but not in the index
        path = os.path.join(top, entry[3:])
        found[path] = [found.get(path, [""])[0] + entry[:2], content(path)]
    return found


def in_git(path, known):
    """`path` as git spells it, when it is one of `known`: a file system can take other letter case or another form of an
    accent for the same file."""
    if path in known:
        return path
    form = lambda p: unicodedata.normalize("NFC", p)
    here = os.path.lexists(path)
    for other in known:
        if form(other).casefold() == form(path).casefold() and (
                os.path.lexists(other) and os.path.samestat(os.lstat(other), os.lstat(path)) if here else form(other) == form(path)):
            return other
    return path


def main():
    root = os.path.realpath(sys.argv[1]) if len(sys.argv) == 3 and os.path.isabs(sys.argv[1]) else ""
    if not root.strip("/"):
        sys.exit(print(__doc__, file=sys.stderr) or 2)
    place = git(root, "rev-parse", "--show-toplevel", "--absolute-git-dir", "--show-prefix")
    if place.returncode != 0:
        sys.exit(f"hardening-checkpoint.py: {words(place)}")
    top, folder, inside = place.stdout.split("\n")[:3]
    root = os.path.normpath(os.path.join(top, inside))  # as git spells it
    note = os.path.join(folder, "conductor-hardening.json")
    if sys.argv[2] == "--before":
        with open(note, "w", encoding="utf-8") as fh:
            json.dump(changes(root, top), fh)
        return 0

    given = sys.argv[1].rstrip("/") + "/"
    entries = [os.fsdecode(line).partition(" ")[::2] for line in sys.stdin.buffer.read().split(b"\n") if line.strip()]
    if not all(kind in ("fixed", "open") and path.startswith(given) and ".." not in path.split("/") for kind, path in entries):
        sys.exit(print(__doc__, file=sys.stderr) or 2)
    try:
        with open(note, encoding="utf-8") as fh:
            before = json.load(fh)
        os.unlink(note)  # it is for this iteration only
    except (OSError, ValueError):
        sys.exit(print("hardening-checkpoint.py: run it with --before before the fix agents start", file=sys.stderr) or 2)

    inner, exempt = load("findings-in-repository").inner_repository, load("rc-gate").exempt
    now = changes(root, top)
    known = {**now, **dict.fromkeys(os.path.join(top, p) for p in git(root, "ls-files", "-z", "--full-name", "--", root).stdout.split("\0") if p)}
    ignored, failed, ready, earlier, names, settled = [], [], [], [], {}, set()
    fail = lambda path, reason: failed.append({"file": path, "reason": reason})
    for kind, path in entries:
        real = in_git(os.path.normpath(os.path.join(root, path[len(given):])), known)
        names[real] = path
        if inner(root, real):
            fail(path, "it belongs to another git repository inside this one")
        elif os.path.isdir(real) and not os.path.islink(real):
            fail(path, "it is a folder")
        elif status(root, real, "--ignored=matching").stdout.startswith("!!"):
            ignored.append(path)
            settled.add(real)
        elif real not in now:
            shown = git(root, "ls-files", "-v", "--", real).stdout[:1]
            if (shown.islower() or shown == "S") if shown else os.path.lexists(real):
                fail(path, "git does not show changes of it: it has the flag assume-unchanged or skip-worktree, or another name in git")
        elif before.get(real) == now[real]:
            continue  # its agent changed nothing; what was changed before is the operator's
        elif kind == "open":
            fail(path, "it changed, but no fix was reported for it")
        elif now[real][0][0] == "D" and not os.path.lexists(real):
            ready.append((path, real))  # already removed from the index
        else:
            added = git(root, "add", "--", real)
            if added.returncode != 0:
                fail(path, words(added))
            elif status(root, real).stdout:  # nothing is left when only line endings differed
                ready.append((path, real))
            else:
                settled.add(real)
    if ready:
        head = lambda name: git(root, "rev-parse", "-q", "--verify", name).stdout.strip()
        old = head("HEAD")
        mixed = [(path, real) for path, real in ready if real in before]
        shown = sorted("".join(c if c.isprintable() else "?" for c in os.path.relpath(real, top)) for _, real in mixed)
        note = ["-m", "\n".join(["These files also contain your own changes from before:", *("- " + name for name in shown)])] if mixed else []
        commit = git(root, "commit", "-m", sys.argv[2], *note, "--", *(real for _, real in ready))
        made, foreign, back = [], [], False
        if commit.returncode == 0:
            new = head("HEAD")
            span = [old, new] if old else ["--root", new]  # a hook may have made further commits, or undone this one
            listing = git(root, "diff-tree", "--no-commit-id", "--name-only", "--no-renames", "-r", "-z", *span)
            made = [os.path.join(top, name) for name in listing.stdout.split("\0") if name]
            fixes, dirty = {real for _, real in ready}, {**before, **now}
            foreign = [p for p in made if p not in fixes and p in dirty]
            if foreign and head(new + "^") == old:
                move = ["HEAD", old, new] if old else ["-d", "HEAD", new]
                back = git(root, "update-ref", "-m", "hardening checkpoint: commit taken back", *move).returncode == 0
        for path in foreign:
            fail(names.get(path, path), "it is no reported fix, but a commit hook added it to the commit" +
                 ("; the commit was taken back" if back else ", and the commit could not be taken back"))
        earlier = [path for path, real in mixed if real in made and not back]
        for path, real in ready:
            if commit.returncode != 0:
                fail(path, f"{words(commit)} (it stays staged)")
            elif back:
                fail(path, "the commit was taken back, because a commit hook added a file to it that is no reported fix (it stays staged)")
            elif real not in made:
                fail(path, "its fix is in no commit: a commit hook took it out, or undid the commit")
            elif os.path.lexists(real):  # a hook that formats the file leaves the old text in the index
                git(root, "add", "--", real)
            settled.add(real)
        if not back:  # the same for a further file that a hook added to the commit
            more = [p for p in made if p not in settled and p not in foreign]
            if more:
                git(root, "reset", "-q", "HEAD", "--", *more)
    # Whatever differs from the note now is in no commit: it is named, whoever changed it.
    after, told = changes(root, top), {f["file"] for f in failed}
    for path in sorted(set(before) | set(after)):
        name = names.get(path, path)
        if before.get(path) == after.get(path) or name in told or exempt(os.path.relpath(path, root)):
            continue
        if path in after:
            fail(name, "it changed after the commit, by a commit hook for example" if path in names else
                 "it changed while the fix agents worked or by a commit hook, and it is not on the list")
        elif path not in settled and not (content(path) == before[path][1] and status(root, path, "--ignored=matching").stdout.startswith("!!")):
            fail(name, "its uncommitted change from before the fix agents is gone: lost, or in a commit of somebody else")
    result = "failed" if failed else "committed" if ready else "nothing_to_commit"
    print(json.dumps({"status": result, "files": len(entries), "ignored": ignored, "failed": failed, "mixed": earlier}))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
