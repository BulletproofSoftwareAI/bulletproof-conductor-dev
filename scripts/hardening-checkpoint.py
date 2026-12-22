#!/usr/bin/env python3
"""hardening-checkpoint.py <repository> <commit message> < list

Commits what the fix agents of one hardening iteration changed. The list has one line per file:
  fixed <absolute path>   its agent reported a fix
  open <absolute path>    its agent failed or reported no fix, so the file should not have changed
Prints one JSON object:
  status   committed | nothing_to_commit | failed
  files    how many files the list has
  ignored  files that git ignores: they are not committed, and no error
  failed   [{file, reason}]: changed files that are in no commit
Exit 1 when `failed` is not empty (the other files are committed all the same): a new scan would then read fixes that
the commit does not have. Exit 2 when the list or the arguments are wrong.

Nothing else is committed, also when somebody else has staged it.
"""
import json
import os
import subprocess
import sys


def git(folder, *args):
    return subprocess.run(["git", "-C", folder, "--literal-pathspecs", *args], capture_output=True, text=True, errors="replace")


def words(answer):
    return (answer.stderr.strip() or answer.stdout.strip() or f"git ended with {answer.returncode}")[-300:]


def status(folder, path):
    return git(folder, "status", "--porcelain", "-z", "--ignored=matching", "--untracked-files=all", "--", path)


def main():
    lines = [os.fsdecode(line) for line in sys.stdin.buffer.read().split(b"\n") if line.strip()]
    entries = [line.partition(" ")[::2] for line in lines]
    root = sys.argv[1].rstrip("/") if len(sys.argv) == 3 else ""
    if not os.path.isabs(root) or not all(
        kind in ("fixed", "open") and path.startswith(root + "/") and ".." not in path.split("/") for kind, path in entries
    ):
        sys.exit(print(__doc__, file=sys.stderr) or 2)
    top = git(root, "rev-parse", "--show-toplevel").stdout
    ignored, failed, ready = [], [], []
    fail = lambda path, reason: failed.append({"file": path, "reason": reason})
    for kind, path in entries:
        state = status(root, path)
        if state.returncode == 0 and state.stdout.startswith("!!"):
            ignored.append(path)
            continue
        # git says nothing here about a changed file in a submodule or another repository inside this one.
        folder = os.path.dirname(path)
        other = os.path.isdir(folder) and git(folder, "rev-parse", "--show-toplevel").stdout != top
        if other:
            state = status(folder, path)
        if state.returncode != 0:
            fail(path, words(state))
        elif not state.stdout:
            continue  # it did not change
        elif other:
            fail(path, "it belongs to another git repository inside this one")
        elif os.path.isdir(path) and not os.path.islink(path):
            fail(path, "it is a folder")
        elif kind == "open":
            fail(path, "it changed, but no fix was reported for it")
        else:
            added = git(root, "add", "--", path)
            if added.returncode != 0:
                fail(path, words(added))
            elif status(root, path).stdout:  # nothing is left when only line endings differed
                ready.append(path)
    if ready:
        commit = git(root, "commit", "-m", sys.argv[2], "--", *ready)
        if commit.returncode != 0:
            for path in ready:
                fail(path, words(commit))
    result = "failed" if failed else "committed" if ready else "nothing_to_commit"
    print(json.dumps({"status": result, "files": len(entries), "ignored": ignored, "failed": failed}))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
