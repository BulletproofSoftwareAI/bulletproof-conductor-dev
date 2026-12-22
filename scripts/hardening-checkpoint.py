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
Exit 1 when `failed` is not empty (the other files are committed all the same): a new scan would then read fixes that
the commit does not have. Exit 2 when the arguments, the list or the note of --before are missing or wrong.

A listed file with uncommitted changes from before is committed as a whole, unless its agent changed nothing.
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
        return f"{os.stat(path).st_size} {os.stat(path).st_mtime_ns}"
    return digest.hexdigest()


def changes(root, top):
    """{absolute path: [git's two letters, content]} of the uncommitted changes under root."""
    answer = status(root, root)
    if answer.returncode != 0:
        sys.exit(f"hardening-checkpoint.py: {words(answer)}")
    entries = [(e[:2], os.path.join(top, e[3:])) for e in answer.stdout.split("\0") if e]
    return {path: [letters, content(path)] for letters, path in entries}


def in_git(path, known):
    """`path` as git spells it, when it is one of `known`: a file system can take other letter case or another form of an
    accent for the same file."""
    if path in known:
        return path
    form = lambda p: unicodedata.normalize("NFC", p)
    for other in known:
        if form(other) == form(path) or (form(other).casefold() == form(path).casefold() and os.path.exists(other)
                                         and os.path.exists(path) and os.path.samefile(other, path)):
            return other
    return path


def main():
    root = os.path.realpath(sys.argv[1]) if len(sys.argv) == 3 and os.path.isabs(sys.argv[1]) else ""
    if not root.strip("/"):
        sys.exit(print(__doc__, file=sys.stderr) or 2)
    place = git(root, "rev-parse", "--show-toplevel", "--absolute-git-dir")
    if place.returncode != 0:
        sys.exit(f"hardening-checkpoint.py: {words(place)}")
    top, folder = place.stdout.splitlines()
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
    ignored, failed, ready, listed = [], [], [], set()
    fail = lambda path, reason: failed.append({"file": path, "reason": reason})
    names = {}
    for kind, path in entries:
        real = in_git(os.path.normpath(os.path.join(root, path[len(given):])), now)
        listed.add(real)
        names[real] = path
        if inner(root, real):
            fail(path, "it belongs to another git repository inside this one")
        elif os.path.isdir(real) and not os.path.islink(real):
            fail(path, "it is a folder")
        elif status(root, real, "--ignored=matching").stdout.startswith("!!"):
            ignored.append(path)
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
    if ready:
        commit = git(root, "commit", "-m", sys.argv[2], "--", *(real for _, real in ready))
        for path, real in ready:
            if commit.returncode != 0:
                fail(path, f"{words(commit)} (it stays staged)")
            elif os.path.lexists(real):  # a hook that formats the file leaves the old text in the index
                git(root, "add", "--", real)
    # Whatever differs from the note now is in no commit: it is named, whoever changed it.
    after, done = changes(root, top), {real for _, real in ready}
    for path in sorted(set(before) | set(after)):
        if before.get(path) == after.get(path) or exempt(os.path.relpath(path, top)):
            continue
        if path in done and path in after and commit.returncode == 0:
            fail(names[path], "it changed after the commit, by a commit hook for example")
        elif path not in listed and path in after:
            fail(path, "it changed while the fix agents worked or by a commit hook, and it is not on the list")
        elif path not in listed:
            fail(path, "its uncommitted change from before the fix agents is gone: lost, or in a commit of somebody else")
    result = "failed" if failed else "committed" if ready else "nothing_to_commit"
    print(json.dumps({"status": result, "files": len(entries), "ignored": ignored, "failed": failed}))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
