#!/usr/bin/env python3
"""hardening-checkpoint.py <repository> --before
       notes which files have uncommitted changes, before the fix agents of an iteration start
   hardening-checkpoint.py <repository> <commit message> < list
       commits what these agents changed

The list has one line per file that an agent was given:
  fixed <absolute path>   the agent reported a fix
  open <absolute path>    the agent failed or reported no fix
Prints one JSON object:
  status   committed | nothing_to_commit | failed
  files    how many files the list has
  ignored  files that git ignores: they are not committed, and no error
  failed   [{file, reason}]: files that changed since --before and are in no commit, listed or not, and earlier changes
           that are gone
  mixed    committed files that also contain uncommitted changes from before; the commit message names them, too
  notes    [{file, note}]: what else the operator should know, for example what a commit hook did
Exit 1 when `failed` is not empty (the other files are committed all the same): a new scan would then read fixes that
the commit does not have. Exit 2 when the arguments, the list or the note of --before are missing or wrong.

The script builds the commit itself, in an index of its own, from HEAD and the "fixed" files. Nothing else can get into
it, whatever is staged and whatever a commit hook adds. The hooks pre-commit, prepare-commit-msg and commit-msg run on
that index as for `git commit`, and each can refuse; of what they add, only the fixed files are taken. post-commit runs
afterwards. While hooks run, the uncommitted files are saved; one that a hook changed or lost is put back.
A fixed file with uncommitted changes from before is committed as a whole, unless its agent changed nothing.
Not seen: the files that the conductor itself writes while it works, files that git ignores and no agent was given, and
everything in a repository inside this one (a submodule, for example): its own settings can name commands that git would run.
"""
import hashlib
import importlib.util
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unicodedata

ENDS = (signal.SIGTERM, signal.SIGHUP, signal.SIGINT)
SAVE_LIMIT = 200 << 20  # bytes of untracked files that are saved while hooks run; what is above is only checked


def load(name):
    """A script of this folder as a module."""
    spec = importlib.util.spec_from_file_location(name.replace("-", "_"), os.path.join(os.path.dirname(os.path.abspath(__file__)), name + ".py"))
    module = sys.modules[spec.name] = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def git(root, *args, index=None, stdin=None, env=None):
    env = {**os.environ, **(env or {}), **({"GIT_INDEX_FILE": index} if index else {})}
    return subprocess.run(["git", "-C", root, *args], capture_output=True, text=True, errors="surrogateescape", input=stdin, env=env)


def git_files(root, *args, **kw):
    """For commands that take file names: they are names, not patterns."""
    return git(root, "--literal-pathspecs", *args, **kw)


def words(answer):
    text = answer.stderr.strip() or answer.stdout.strip() or f"git ended with {answer.returncode}"
    return text[-300:].encode("utf-8", "replace").decode()


def status(root, path, *options):
    # --ignore-submodules=all: git does not start itself in a submodule
    return git_files(root, "status", "--porcelain", "-z", "--no-renames", "--untracked-files=all", "--ignore-submodules=all", *options, "--", path)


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


def entries_of(top, paths, index=None):
    """{absolute path: "mode oid"} of these files in an index; a file with a merge conflict has "conflict"."""
    found = {}
    for line in filter(None, git_files(top, "ls-files", "-s", "-z", "--", *paths, index=index).stdout.split("\0")):
        meta, name = line.split("\t", 1)
        mode, oid, stage = meta.split()
        found[os.path.join(top, name)] = f"{mode} {oid}" if stage == "0" else "conflict"
    return found


def index_lines(top, entries, width):
    """The input of `git update-index -z --index-info` that sets each file to its entry, or removes it. width: of an id."""
    return "".join(f"{entry or '0 ' + '0' * width}\t{os.path.relpath(path, top)}\0" for path, entry in entries.items())


class Saved:
    """The uncommitted files as they are before the hooks run, copied into git's own folder."""

    def __init__(self, folder):
        self.folder = os.path.join(folder, "conductor-hardening-saved")
        self.list = os.path.join(self.folder, "files.json")
        self.files = {}

    @staticmethod
    def look(path):
        """(kind, permissions, content) of the file as it is now."""
        try:
            info = os.lstat(path)
        except OSError:
            return ["gone", 0, ""]
        if os.path.islink(path):
            return ["link", 0, os.readlink(path)]
        if os.path.isdir(path):
            return ["folder", 0, ""]
        return ["file", info.st_mode & 0o7777, content(path)]

    def left_over(self):
        """The folder of a checkpoint that was killed, when a file differs from its copy; an equal one is cleared away."""
        if not os.path.isdir(self.folder):
            return None
        try:
            with open(self.list, encoding="utf-8") as fh:
                self.files = json.load(fh)
        except (OSError, ValueError):
            self.files = {}  # killed before a hook had started
        if any(self.look(path) != then["was"] for path, then in self.files.items()):
            return self.folder
        self.clear()
        return None

    def save(self, state):
        os.mkdir(self.folder, 0o700)
        room = SAVE_LIMIT
        for number, (path, (letters, _)) in enumerate(state.items()):
            was = self.look(path)
            then = {"was": was, "copy": None}
            if was[0] == "file":
                size = os.path.getsize(path)
                if "?" not in letters or size <= room:
                    room -= size if "?" in letters else 0
                    then["copy"] = os.path.join(self.folder, str(number))
                    try:
                        shutil.copyfile(path, then["copy"])
                    except PermissionError:  # not readable for us, so not for a hook either
                        then["copy"] = None
            self.files[path] = then
        with open(self.list + ".new", "w", encoding="utf-8") as fh:
            json.dump(self.files, fh)
        os.replace(self.list + ".new", self.list)

    def put_back(self, leave, is_committed):
        """Every file except those in `leave` as it was. Returns ([put back], [not possible])."""
        done, lost = [], []
        for path, then in self.files.items():
            kind, mode, text = then["was"]
            if path in leave or kind == "folder" or self.look(path) == then["was"]:
                continue
            try:
                if kind == "gone":
                    if not is_committed(path):  # a new text of the hook: nothing of the operator's, so it stays
                        continue
                    os.unlink(path)
                elif kind == "link" or then["copy"]:
                    os.makedirs(os.path.dirname(path), exist_ok=True)
                    if os.path.isdir(path) and not os.path.islink(path):
                        os.rmdir(path)  # only an empty one
                    beside = f"{path}.{os.getpid()}.conductor"
                    if kind == "link":
                        os.symlink(text, beside)
                    else:
                        shutil.copyfile(then["copy"], beside)
                        os.chmod(beside, mode)
                    os.replace(beside, path)
                else:
                    lost.append(path)
                    continue
                done.append(path)
            except OSError:
                lost.append(path)
        return done, lost

    def clear(self):
        shutil.rmtree(self.folder)


class Refused(Exception):
    """Nothing is committed; the text says why."""


class Commit:
    """One commit on HEAD that holds the fixed files and nothing else."""

    HOOKS = ("pre-commit", "prepare-commit-msg", "commit-msg", "post-commit")

    def __init__(self, top, folder):
        self.top, self.folder, self.notes = top, folder, []
        self.index = os.path.join(folder, "conductor-hardening.index")
        self.real_index = os.path.join(top, git(top, "rev-parse", "--git-path", "index").stdout.rstrip("\n"))
        self.old, self.branch = self.where()
        self.saved = Saved(folder)
        self.new = None

    def where(self):
        """(commit, branch) that HEAD is at; "" for none."""
        return tuple(git(self.top, *a).stdout.strip() for a in (("rev-parse", "-q", "--verify", "HEAD"), ("symbolic-ref", "-q", "HEAD")))

    def check(self, *args, **kw):
        answer = git(self.top, *args, **kw)
        if answer.returncode != 0:
            raise Refused(words(answer))
        return answer.stdout

    def start(self):
        """The own index: what HEAD has. The copy of the operator's keeps git's notes for a sparse checkout."""
        for name, what in (("MERGE_HEAD", "merge"), ("CHERRY_PICK_HEAD", "cherry-pick"), ("REVERT_HEAD", "revert"), ("rebase-merge", "rebase"), ("rebase-apply", "rebase")):
            if os.path.lexists(os.path.join(self.top, git(self.top, "rev-parse", "--git-path", name).stdout.rstrip("\n"))):
                raise Refused(f"a {what} is in progress: finish it first")
        if os.path.exists(self.real_index):
            shutil.copyfile(self.real_index, self.index)
        self.check("read-tree", *(("-i", "-m", "HEAD") if self.old else ("--empty",)), index=self.index)

    def add(self, path):
        """git's words when the file could not be added to the own index, else None."""
        answer = git_files(self.top, "add", "--", path, index=self.index)
        return words(answer) if answer.returncode != 0 else None

    def hook_file(self, name):
        return os.path.join(self.top, git(self.top, "rev-parse", "--git-path", f"hooks/{name}").stdout.rstrip("\n"))

    def has_hooks(self):
        return any(os.path.isfile(self.hook_file(name)) for name in self.HOOKS) or git(self.top, "config", "--get-regexp", r"^hook\.").returncode == 0

    def hook(self, name, *args, index):
        """Run a hook as `git commit` does: (exit code, what it said). 0 when there is none."""
        env = {**os.environ, **self.author, "GIT_INDEX_FILE": index, "GIT_EDITOR": ":"}
        version = re.search(r"(\d+)\.(\d+)", git(self.top, "version").stdout)
        if version and tuple(map(int, version.groups())) >= (2, 36):
            calls = [["git", "-C", self.top, "hook", "run", "--ignore-missing", name, "--", *args]]
        else:  # this git cannot start a hook by name
            path = self.hook_file(name)
            if not os.path.isfile(path):
                return 0, ""
            if not os.access(path, os.X_OK):
                self.notes.append({"file": path, "note": "this hook is not executable, so git does not run it"})
                return 0, ""
            env.update({"GIT_PREFIX": ""}, **({} if os.path.isdir(os.path.join(self.top, ".git")) else {"GIT_DIR": self.folder}))
            calls = [[path, *args], ["sh", path, *args]]
        with tempfile.TemporaryFile() as said:  # no pipe: a program that the hook leaves running would hold it open
            for call in calls:
                try:
                    child = subprocess.Popen(call, cwd=self.top, env=env, stdin=subprocess.DEVNULL, stdout=said, stderr=said, start_new_session=True)
                    break
                except OSError as why:  # no first line that names an interpreter: git uses sh, too
                    if call is calls[-1]:
                        return 126, f"the hook could not be started: {why.strerror}"
            try:
                code = child.wait()
            except BaseException:  # we are being ended: the hook goes first, then its work is undone
                for number in ENDS:  # a second signal must not leave the hook running
                    signal.signal(number, signal.SIG_IGN)
                for number in (signal.SIGTERM, signal.SIGKILL):
                    try:
                        os.killpg(child.pid, number)
                        child.wait(5)
                    except (OSError, subprocess.TimeoutExpired):
                        pass
                raise
            said.seek(max(0, said.seek(0, 2) - 300))
            return code, said.read().decode("utf-8", "replace").strip()

    def ask(self, name, *args):
        code, said = self.hook(name, *args, index=self.index)
        if code != 0:
            raise Refused(f"the hook {name} refused the commit (exit {code}): {said}")

    def is_committed(self, path):
        """Whether the file holds what HEAD had for it."""
        if not self.old:
            return False
        there = git(self.top, "rev-parse", "-q", "--verify", f"{self.old}:{os.path.relpath(path, self.top)}").stdout.strip()
        return bool(there) and git(self.top, "hash-object", f"--path={os.path.relpath(path, self.top)}", "--", path).stdout.strip() == there

    def make(self, fixes, message):
        """Commit these files. Returns {file: reason} for those that are in no commit all the same."""
        ident = re.fullmatch(r"(.*) <(.*)> (\d+) (\S+)", self.check("var", "GIT_AUTHOR_IDENT").strip())
        if not ident:
            raise Refused("git does not know who the author is")
        self.author = {"GIT_AUTHOR_NAME": ident[1], "GIT_AUTHOR_EMAIL": ident[2], "GIT_AUTHOR_DATE": f"@{ident[3]} {ident[4]}"}
        head = {}
        base = self.index + ".head"
        try:
            self.start_again(base)
            head = entries_of(self.top, fixes, base)
            staged = entries_of(self.top, fixes)
            text = os.path.join(self.folder, "COMMIT_EDITMSG")
            with open(text, "w", encoding="utf-8", errors="surrogateescape") as fh:
                fh.write(message + "\n")
            name = os.path.relpath(text, self.top) if os.path.isdir(os.path.join(self.top, ".git")) else text
            self.ask("pre-commit")
            self.ask("prepare-commit-msg", name, "message")
            self.ask("commit-msg", name)
            with open(text, encoding="utf-8", errors="surrogateescape") as fh:
                message = self.check("stripspace", stdin=fh.read())
            if not message.strip():
                raise Refused("a commit hook left the commit message empty")
            ready = entries_of(self.top, fixes, self.index)
            if "conflict" in ready.values():
                raise Refused("a commit hook left a merge conflict")
            wanted = {path: ready.get(path) for path in fixes}
            out = {path: "a commit hook took its fix out of the commit" for path in fixes if wanted[path] == head.get(path)
                   or (wanted[path] is None and os.path.lexists(path))}
            wanted = {path: entry for path, entry in wanted.items() if path not in out}
            if not wanted:
                return out
            width = len(self.check("write-tree", index=base).strip())
            self.check("update-index", "-z", "--index-info", index=base, stdin=index_lines(self.top, wanted, width))
            tree = self.check("write-tree", index=base).strip()
            sign = git(self.top, "config", "--type=bool", "--get", "commit.gpgsign").stdout.strip() == "true"
            new = self.check("commit-tree", tree, *(("-p", self.old) if self.old else ()), *(("-S",) if sign else ()), "-F", "-", stdin=message, env=self.author).strip()
            if os.path.exists(self.real_index + ".lock"):
                raise Refused("another git command is at work here (index.lock)")
            if self.where() != (self.old, self.branch):
                raise Refused("the branch moved or was switched while the hooks ran")
            subject = "commit" + ("" if self.old else " (initial)") + ": " + message.split("\n")[0]
            self.check("update-ref", "-m", subject, "HEAD", new, self.old)
            self.new = new
        finally:
            if os.path.exists(base):
                os.unlink(base)
        # From here on the commit exists. The operator's index gets the new entries of these files and nothing else.
        for wait in (0, 0.2, 1, 3, None):
            answer = git(self.top, "update-index", "-z", "--index-info", stdin=index_lines(self.top, wanted, width))
            if answer.returncode == 0 or wait is None:
                break
            time.sleep(wait)
        for path, entry in wanted.items():
            was = staged.get(path)
            if answer.returncode != 0:
                out[path] = f"it is committed, but git's index could not be updated and shows it as undone ({words(answer)}): run git reset -q HEAD -- for it"
            elif was not in (head.get(path), entry):
                self.notes.append({"file": path, "note": "you had staged another version of it; it is no longer staged" + (
                    f", but git still has it: git cat-file -p {was.split()[1]}" if was and was != "conflict" else " (its removal)" if not was else "")})
        code, said = self.hook("post-commit", index=self.real_index)
        if code != 0:
            self.notes.append({"file": self.hook_file("post-commit"), "note": f"the hook post-commit ended with {code}: {said}"})
        now, branch = self.where()
        if (now, branch) != (self.new, self.branch):
            self.notes.append({"file": self.top, "note": f"after the hook post-commit HEAD is {now[:12] or 'no commit'} on {branch or 'no branch'}, not the commit "
                                                         f"{self.new[:12]} on {self.branch or 'no branch'}; nothing was repaired"})
            more = git(self.top, "diff-tree", "-r", "-z", "--name-only", "--no-renames", self.new, "HEAD").stdout.split("\0")[:-1] if now else []
            if more and branch == self.branch:
                self.notes[-1]["note"] += "; it differs from that commit in " + ", ".join(more[:20]) + (f" and {len(more) - 20} more" if len(more) > 20 else "")
            for path, entry in wanted.items():
                shown = git_files(self.top, "ls-tree", "-z", "HEAD", "--", os.path.relpath(path, self.top)).stdout.split("\t")[0].split()
                if branch != self.branch or (f"{shown[0]} {shown[2]}" if shown else None) != entry:
                    out[path] = "its fix is not in the commit that HEAD is at now: a commit hook moved it"
        return out

    def start_again(self, target):
        """A second index with only what HEAD has: the commit is made from it."""
        shutil.copyfile(self.index, target)
        self.check("read-tree", *(("-i", "-m", "HEAD") if self.old else ("--empty",)), index=target)


def commit_fixes(top, folder, fixes, message, exempt):
    """(what is in no commit: {file: reason}, notes, whether there is a commit)."""
    work = Commit(top, folder)
    done, out, lost = False, {}, []
    try:
        work.start()
        for path in list(fixes):
            why = work.add(path)
            if why:
                out[path] = why
        fixes = [p for p in fixes if p not in out]
        there = entries_of(top, fixes, work.index)
        head = git_files(top, "ls-tree", "-r", "-z", "HEAD", "--", *(os.path.relpath(p, top) for p in fixes)).stdout if fixes and work.old else ""
        known = {os.path.join(top, e.split("\t", 1)[1]): " ".join(e.split("\t", 1)[0].split()[::2]) for e in head.split("\0") if e}
        fixes = [p for p in fixes if there.get(p) != known.get(p)]  # nothing is left when only line endings differed
        if not fixes:
            return out, work.notes, False
        state = changes(top, top) if work.has_hooks() else None
        if state is not None:
            work.saved.save(state)
        try:
            out.update(work.make(fixes, message))
            done = work.new is not None
        except Refused as why:
            out.update({path: f"{why} (nothing was committed)" for path in fixes})
        finally:
            if state is not None:
                for number in ENDS:  # not in the middle of this
                    signal.signal(number, signal.SIG_IGN)
                back, lost = work.saved.put_back(set(fixes) if work.new else set(), work.is_committed)
                if not lost:
                    work.saved.clear()
                for number in ENDS:
                    signal.signal(number, end)
        if state is not None:
            for path in back:
                work.notes.append({"file": path, "note": "a commit hook changed it, but it held uncommitted work: it was put back as it was"})
            for path, now in changes(top, top).items():
                if path not in fixes and path not in state and not exempt(path):
                    work.notes.append({"file": path, "note": "a commit hook changed it; it is not in the commit"})
        for path in lost:
            out[path] = f"a commit hook changed it and it could not be put back; what was saved is in {work.saved.folder}"
        if done:
            for path in fixes:
                if path not in out and status(top, path).stdout:
                    out[path] = "a commit hook changed it and did not add that to the commit"
    except Refused as why:
        out.update({path: f"{why} (nothing was committed)" for path in fixes})
    finally:
        for leftover in (work.index, work.index + ".lock"):
            if os.path.exists(leftover):
                os.unlink(leftover)
    return out, work.notes, done


def end(number, _):
    sys.exit(128 + number)


def main():
    for number in ENDS:
        signal.signal(number, end)
    root = os.path.realpath(sys.argv[1]) if len(sys.argv) == 3 and os.path.isabs(sys.argv[1]) else ""
    if not root.strip("/"):
        sys.exit(print(__doc__, file=sys.stderr) or 2)
    place = git(root, "rev-parse", "--show-toplevel", "--absolute-git-dir", "--show-prefix")
    if place.returncode != 0:
        sys.exit(f"hardening-checkpoint.py: {words(place)}")
    top, folder, inside = place.stdout.split("\n")[:3]
    root = os.path.normpath(os.path.join(top, inside))  # as git spells it
    note = os.path.join(folder, "conductor-hardening.json")
    killed = Saved(folder).left_over()
    if killed:
        sys.exit(print(f"hardening-checkpoint.py: an earlier checkpoint was killed while a commit hook ran, and files have changed since. Their copies are in {killed} "
                       "(files.json says which is which). Compare them, then remove that folder.", file=sys.stderr) or 2)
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

    inner, own_file = load("findings-in-repository").inner_repository, load("rc-gate").exempt
    exempt = lambda path: own_file(os.path.relpath(path, root))
    now = changes(root, top)
    known = {**now, **dict.fromkeys(os.path.join(top, p) for p in git_files(root, "ls-files", "-z", "--full-name", "--", root).stdout.split("\0") if p)}
    ignored, failed, fixes, names = [], [], [], {}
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
        elif real not in now:
            shown = git_files(root, "ls-files", "-v", "--", real).stdout[:1]
            if (shown.islower() or shown == "S") if shown else os.path.lexists(real):
                fail(path, "git does not show changes of it: it has the flag assume-unchanged or skip-worktree, or another name in git")
        elif before.get(real) == now[real]:
            continue  # its agent changed nothing; what was changed before is the operator's
        elif kind == "open":
            fail(path, "it changed, but no fix was reported for it")
        elif real not in fixes:
            fixes.append(real)
    # Compared with the note before any hook runs: so whatever differs here is the agents' doing, or somebody else's.
    told = {f["file"] for f in failed} | set(ignored)
    for path in sorted(set(before) | set(now)):
        if before.get(path) == now.get(path) or names.get(path, path) in told or path in fixes or exempt(path):
            continue
        if path in now:
            fail(names.get(path, path), "it changed while the fix agents worked, and it is not on the list")
        elif not (content(path) == before[path][1] and status(root, path, "--ignored=matching").stdout.startswith("!!")):
            fail(names.get(path, path), "its uncommitted change from before the fix agents is gone: lost, or in a commit of somebody else")
    mixed, notes, done = [], [], False
    if fixes:
        mixed = [path for path in fixes if path in before]
        shown = sorted("".join(c if c.isprintable() else "?" for c in os.path.relpath(path, top)) for path in mixed)
        lines = ["", "These files also contain your own changes from before:", *("- " + (n if len(n) < 90 else "..." + n[-86:]) for n in shown)] if mixed else []
        out, notes, done = commit_fixes(top, folder, fixes, "\n".join([sys.argv[2], *lines]), exempt)
        for path, reason in out.items():
            fail(names.get(path, path), reason)
        mixed = [names[path] for path in mixed if done and path not in out]
    result = "failed" if failed else "committed" if done else "nothing_to_commit"
    print(json.dumps({"status": result, "files": len(entries), "ignored": ignored, "failed": failed, "mixed": mixed, "notes": notes}))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
