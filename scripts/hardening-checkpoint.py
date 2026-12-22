#!/usr/bin/env python3
"""hardening-checkpoint.py <repository> --before
       notes which files have uncommitted changes, before the fix agents of an iteration start; on standard error: `kept`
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
  kept     how many folders with copies earlier checkpoints and this one have left, and where; null for none
  notes    [{file, note}]: what else the operator should know, for example what changed while the commit hooks ran
Exit 1 when `failed` is not empty (the other files are committed all the same): a new scan would then read fixes that
the commit does not have. Exit 2 when the arguments, the list or the note of --before are missing or wrong.

The script builds the commit itself, in an index of its own, from HEAD and the "fixed" files. Nothing else can get into
it, whatever is staged and whatever a commit hook adds. The hooks pre-commit, prepare-commit-msg and commit-msg run on
that index as for `git commit`, and each can refuse; of what they add, only the fixed files are taken. post-commit runs
afterwards.
The script never writes to, moves or deletes a file in the working folder. Before the hooks run, it copies every
uncommitted file and the index into .git/conductor-hardening-saved, which only the owner can read; when a file cannot be
copied, no hook runs and nothing is committed. Whatever differs after the hooks is named with its copy, and that copy stays.
Nobody can know whether a hook or a person changed it. Copies are removed only by the process that made them, after its own
hooks have ended, and only for files that are as before. When a checkpoint was stopped (killed, no power), its copies stay
and every later start is refused (exit 2) until the operator has removed that folder: a hook of it can still be running.
A fixed file with uncommitted changes from before is committed as a whole, unless its agent changed nothing. One that is
not as in the commit when the hooks are done counts as failed.
Not covered: the files that the conductor itself writes while it works, files that git ignores or that are marked
assume-unchanged or skip-worktree, and everything in a repository inside this one (a submodule, for example): its own
settings can name commands that git would run.
"""
import contextlib
import fcntl
import hashlib
import importlib.util
import json
import os
import re
import shlex
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time
import unicodedata

ENDS = (signal.SIGTERM, signal.SIGHUP, signal.SIGINT)
CHANGED = "changed while the commit hooks ran"
PRINTED = 20000  # characters of the result: the shell tool of an agent cuts longer output
NAMED = 6000  # characters of file names and commands in a refusal


def load(name):
    """A script of this folder as a module."""
    spec = importlib.util.spec_from_file_location(name.replace("-", "_"), os.path.join(os.path.dirname(os.path.abspath(__file__)), name + ".py"))
    module = sys.modules[spec.name] = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def git(root, *args, index=None, stdin=None, env=None):
    env = {**os.environ, **(env or {}), **({"GIT_INDEX_FILE": index} if index else {})}
    answer = subprocess.run(["git", "-C", root, *args], capture_output=True, input=None if stdin is None else stdin.encode("utf-8", "surrogateescape"), env=env)
    # Not as text: that would turn a carriage return, which a file name can have, into a line feed.
    answer.stdout, answer.stderr = (out.decode("utf-8", "surrogateescape") for out in (answer.stdout, answer.stderr))
    return answer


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


def whole_index(top):
    """{path relative to the top: ["mode oid stage", ...]} of the operator's index, or None when git cannot read it."""
    found, answer = {}, git(top, "ls-files", "-s", "-z")
    if answer.returncode != 0:
        return None
    for line in filter(None, answer.stdout.split("\0")):
        meta, name = line.split("\t", 1)
        found.setdefault(name, []).append(meta)
    return found


@contextlib.contextmanager
def not_ended():
    """A signal that would end the script waits until this is done."""
    signal.pthread_sigmask(signal.SIG_BLOCK, ENDS)
    try:
        yield
    finally:
        signal.pthread_sigmask(signal.SIG_UNBLOCK, ENDS)


class Saved:
    """Copies of the uncommitted files and of the index as they are before the hooks run, in a folder of git's own folder.
    files.json there: copied (all of them), files {path: {was, copy}}, index, staged {object id: copy}, new (id of the
    commit), commit (what it has), told (the operator has the result). Without `told` the checkpoint was stopped."""

    def __init__(self, top, folder):
        # In the folder that all worktrees share: the one of a worktree goes when the worktree is removed.
        self.top, self.above = top, os.path.join(top, git(top, "rev-parse", "--git-common-dir").stdout.rstrip("\n"), "conductor-hardening-saved")
        self.mark = hashlib.sha256(os.fsencode(folder)).hexdigest()[:8]  # of this worktree
        self.folder = os.path.join(self.above, f"{time.strftime('%Y%m%d-%H%M%S')}-{os.getpid()}-{self.mark}")
        self.note = {"copied": False, "files": {}, "index": {}, "staged": {}, "new": None, "commit": None, "told": False}

    @staticmethod
    def look(path):
        """[kind, permissions, content] of the file as it is now."""
        try:
            info = os.lstat(path)
        except OSError:
            return ["gone", 0, ""]
        if stat.S_ISLNK(info.st_mode):
            return ["link", 0, os.readlink(path)]
        if stat.S_ISDIR(info.st_mode):
            return ["folder", 0, ""]
        return ["file" if stat.S_ISREG(info.st_mode) else "other", stat.S_IMODE(info.st_mode), content(path)]

    def write(self):
        with open(os.path.join(self.folder, "files.json.new"), "w", encoding="utf-8") as fh:
            json.dump(self.note, fh)
            self.to_disk(fh)
        os.replace(fh.name, os.path.join(self.folder, "files.json"))
        for folder in (self.folder, self.above, os.path.dirname(self.above)):  # the names, too
            with contextlib.suppress(OSError):  # not every file system can do that for a folder
                handle = os.open(folder, os.O_RDONLY)
                try:
                    os.fsync(handle)
                finally:
                    os.close(handle)

    @staticmethod
    def to_disk(fh):
        """Not only in memory: the copies are for the case that the power goes, too."""
        fh.flush()
        os.fsync(fh.fileno())

    def copy(self, path, name):
        target = os.path.join(self.folder, name)
        shutil.copyfile(path, target, follow_symlinks=False)
        if not os.path.islink(target):
            with open(target, "rb") as fh:
                self.to_disk(fh)

    def save(self, state, index):
        """Copy these files ({path: [git's letters, content]}) and the index at `index`. Raises Refused when one cannot be
        copied as it is; no hook has run then, so what is copied already can go."""
        path, paths = self.above, list(state)
        try:
            os.makedirs(self.above, 0o700, exist_ok=True)
            os.chmod(self.above, 0o700)
            os.mkdir(self.folder, 0o700)
            need = sum(os.lstat(p).st_size for p in paths if os.path.lexists(p))
            if need > shutil.disk_usage(self.folder).free:
                raise Refused(f"the uncommitted files have {need >> 20} MB, and there is less space for their copies in {self.above}")
            for number, path in enumerate(paths):
                was = self.look(path)
                self.note["files"][path] = {"was": was, "copy": str(number) if was[0] in ("file", "link") else None}
            path = self.folder
            self.write()  # what is to be copied: for one that is stopped now
            for path, then in self.note["files"].items():
                was, copy = then["was"], then["copy"]
                if was[0] == "gone" and "?" in state[path][0]:
                    raise Refused(f"{path} was there a moment ago, so it cannot be copied before the commit hooks run")
                if was[0] == "other":
                    raise Refused(f"{path} has uncommitted changes and is no ordinary file, so it cannot be copied before the commit hooks run")
                if copy:
                    self.copy(path, copy)
                if self.look(path) != was or copy and self.look(os.path.join(self.folder, copy))[2] != was[2]:
                    raise Refused(f"{path} changed while it was being copied before the commit hooks run")
            path = index
            if os.path.exists(index):
                self.copy(index, "index")
            self.note["index"] = whole_index(self.top)
            if self.note["index"] is None:
                self.note["index"] = {}
                raise Refused("git cannot read its index, so it cannot be compared after the commit hooks")
            for path in paths:  # what is staged can be another text than the file has; git keeps it only for some time
                for meta in self.note["index"].get(os.path.relpath(path, self.top), ()):
                    mode, oid, _ = meta.split()
                    if mode != "160000" and oid not in self.note["staged"]:
                        self.note["staged"][oid] = "staged-" + oid
                        with open(os.path.join(self.folder, "staged-" + oid), "wb") as fh:
                            if subprocess.run(["git", "-C", self.top, "cat-file", "blob", oid], stdout=fh, stderr=subprocess.DEVNULL).returncode != 0:
                                raise Refused(f"git cannot read what is staged of {path}, so it cannot be copied before the commit hooks run")
                            self.to_disk(fh)
            path, self.note["copied"] = self.folder, True
            self.write()
        except OSError as why:
            self.clear()
            raise Refused(f"{path} cannot be copied before the commit hooks run: {why.strerror or why}") from why
        except Refused:
            self.clear()
            raise

    def differs(self, exempt, expected=None):
        """{file: what the operator has to know} of everything that is not as it was. expected: the index entries of a commit."""
        found = {}
        for path, then in self.note["files"].items():
            (kind, mode, text), now = then["was"], self.look(path)
            if now == then["was"]:
                continue
            if kind in ("gone", "folder"):
                found[path] = f"{CHANGED}: " + ("you had removed it, and it is there again" if kind == "gone" else "it is a repository of its own, which is not copied, and it is no longer there")
                continue
            copy = os.path.join(self.folder, then["copy"])
            what = "it is gone" if now[0] == "gone" else "it is a folder now" if now[0] == "folder" else \
                f"its permissions were {mode:o}" if [now[0], now[2]] == [kind, text] else "it was a symbolic link" if kind == "link" else "its content is another"
            if self.look(copy)[2] != text:
                found[path] = f"{CHANGED}: {what}, and its copy {copy} is gone or changed, too"
            else:
                show = f"diff <(readlink {shlex.quote(copy)}) <(readlink {shlex.quote(path)})" if "link" in (kind, now[0]) else f"diff {shlex.quote(copy)} {shlex.quote(path)}"
                found[path] = f"{CHANGED}: {what}. As it was: {copy}. Compare: {show}"
        index = whole_index(self.top)
        if index is None:
            found[self.top] = f"git's index cannot be read any more. As it was: {os.path.join(self.folder, 'index')}"
            return found
        before = {**self.note["index"], **(expected or {})}
        for name in sorted(set(index) | set(before)):
            old, new = before.get(name) or [], index.get(name) or []
            path = os.path.join(self.top, name)
            if old == new or exempt(path):
                continue
            was = [os.path.join(self.folder, self.note["staged"][m.split()[1]]) if m.split()[1] in self.note["staged"] else f"git cat-file -p {m.split()[1]}" for m in old]
            found[path] = (found[path] + ". Also, " if path in found else "") + f"what is staged of it {CHANGED}. It was: {', '.join(was) or 'nothing'}; the whole index as it was: {os.path.join(self.folder, 'index')}"
        return found

    def clear(self, keep=(), index=False):
        """Remove the copies that this process made, except those of the files in `keep` and, with `index`, of the index.
        Only for a checkpoint whose hooks have ended, or have not started."""
        files, staged = self.note["files"], self.note["staged"]
        names = [then["copy"] for path, then in files.items() if then["copy"] and path not in keep] + ([] if index else [*staged.values(), "index"])
        if keep or index:
            self.note.update({"files": {path: then for path, then in files.items() if path in keep}, "staged": staged if index else {}, "index": self.note["index"] if index else {}})
            self.write()
        else:
            names += ["files.json.new", "files.json"]
        for name in names:
            with contextlib.suppress(OSError):
                os.unlink(os.path.join(self.folder, name))
        for folder in (self.folder, self.above):  # stays when there is something in it
            with contextlib.suppress(OSError):
                os.rmdir(folder)

    def finish(self):
        """The index step of a checkpoint that was killed right after its commit: without it, the fix looks undone."""
        late = {}
        for name, (old, new) in (self.note["commit"] or {}).items():
            path = os.path.join(self.top, name)
            shown = git_files(self.top, "ls-tree", "-z", "HEAD", "--", name).stdout.split("\t")[0].split()
            if entries_of(self.top, [path]).get(path) == old != new and (f"{shown[0]} {shown[2]}" if shown else None) == new:
                late[path] = new
        if late:
            answer = git(self.top, "update-index", "-z", "--index-info", stdin=index_lines(self.top, late, len(git(self.top, "hash-object", "--stdin", stdin="").stdout.strip())))
            print("hardening-checkpoint.py: an earlier checkpoint was stopped right after its commit; git's index now has that commit for "
                  + ", ".join(late), file=sys.stderr)
            if answer.returncode != 0:
                return f"git's index shows the last commit of the hardening loop as undone and could not be updated ({words(answer)}): run git reset -q HEAD -- " + shlex.join(late)
        self.note["commit"] = None  # once is enough: later it can be the operator who staged that
        self.write()
        return None

    @classmethod
    def left_over(cls, top, folder, exempt):
        """What the operator has to know about checkpoints of this worktree that were stopped, or None. Nothing is removed."""
        texts = []
        for name in cls.stopped(cls(top, folder)):
            old = cls(top, folder)
            old.folder = os.path.join(old.above, name)
            lines, room = [f"A checkpoint was stopped before it had ended. Its copies of your uncommitted files are in {old.folder}. A commit hook of it "
                           "can still be running and change files later, so no hardening loop starts here while that folder is there."], NAMED
            try:
                with open(os.path.join(old.folder, "files.json"), encoding="utf-8") as fh:
                    old.note = {**old.note, **json.load(fh)}
                late, entry = old.finish(), {name: [f"{new} 0"] if new else [] for name, (_, new) in (old.note["commit"] or {}).items()}
                index = whole_index(top) or {}
                found = old.differs(exempt, {name: value for name, value in entry.items() if (index.get(name) or []) == value})
                lines += [late] if late else []
                if old.note["new"] and git(top, "merge-base", "--is-ancestor", old.note["new"], "HEAD").returncode == 0:
                    lines.append(f"It had made the commit {old.note['new']}.")
                if not old.note["copied"]:
                    lines.append("It was still copying, so no commit hook had run.")
                lines.append("Not as in the copies:" if found else "At the moment nothing differs from the copies. They are of:")
                shown = [f"  {path}: {text}" for path, text in found.items()] or [
                    f"  {path}: diff {shlex.quote(os.path.join(old.folder, then['copy']))} {shlex.quote(path)}" for path, then in old.note["files"].items() if then["copy"] and os.path.lexists(os.path.join(old.folder, then["copy"]))] or ["  no file"]
                for number, line in enumerate(shown):
                    room -= len(line)
                    if room < 0 and number:
                        lines.append(f"  and {len(shown) - number} more: files.json in that folder has all of them")
                        break
                    lines.append(line)
            except (OSError, ValueError, KeyError, TypeError, AttributeError):
                lines.append("Its files.json is missing or cannot be read, so look at the numbered copies in there yourself.")
            lines.append("Once you have what you need, move or remove this folder yourself; the loop will not start before that.")
            texts.append("\n".join(lines))
        return "\n".join(texts) or None

    def folders(self):
        """{name: whether that checkpoint has ended with a result} of the folders of all worktrees."""
        found = {}
        for name in sorted(os.listdir(self.above)) if os.path.isdir(self.above) else ():
            if re.fullmatch(r"\d{8}-\d{6}-\d+-[0-9a-f]{8}", name):
                try:
                    with open(os.path.join(self.above, name, "files.json"), encoding="utf-8") as fh:
                        found[name] = json.load(fh)["told"] is True
                except (OSError, ValueError, KeyError, TypeError):
                    found[name] = False
        return found

    def stopped(self):
        """The folders of checkpoints of this worktree that have not ended with a result."""
        return [name for name, told in self.folders().items() if not told and name.endswith("-" + self.mark)]

    def kept(self, this=0):
        """How many folders with copies are there of checkpoints that have ended, and where; None for none. this: 1 when the
        one that is about to end keeps its folder, too."""
        number = sum(self.folders().values()) + this
        return f"{number} folder{'s' * (number > 1)} with copies of uncommitted files that changed during a checkpoint in {self.above}: move or remove them when you no longer need them" if number else None


class Refused(Exception):
    """Nothing is committed; the text says why."""


class Commit:
    """One commit on HEAD that holds the fixed files and nothing else."""

    HOOKS = ("pre-commit", "prepare-commit-msg", "commit-msg", "post-commit", "reference-transaction", "post-index-change")

    def __init__(self, top, folder):
        self.top, self.folder, self.notes = top, folder, []
        self.index = os.path.join(folder, "conductor-hardening.index")
        self.real_index = os.path.join(top, git(top, "rev-parse", "--git-path", "index").stdout.rstrip("\n"))
        self.old, self.branch = self.where()
        self.saved = Saved(top, folder)
        self.new, self.entries, self.groups = None, {}, []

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
        self.clean()  # after one that was killed
        if os.path.exists(self.real_index):
            shutil.copyfile(self.real_index, self.index)
        self.check("read-tree", *(("-i", "-m", "HEAD") if self.old else ("--empty",)), index=self.index)

    def clean(self):
        for leftover in (self.index, self.index + ".lock", self.index + ".head", self.index + ".head.lock"):
            with contextlib.suppress(FileNotFoundError):
                os.unlink(leftover)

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
                    self.groups.append(child.pid)
                    break
                except OSError as why:  # no first line that names an interpreter: git uses sh, too
                    if call is calls[-1]:
                        return 126, f"the hook could not be started: {why.strerror}"
            try:
                code = child.wait()
            except BaseException:  # we are being ended: the hook goes first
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

    def running(self):
        """Whether something that a hook started in its own group is still there."""
        for group in self.groups:
            with contextlib.suppress(ProcessLookupError, PermissionError):  # macOS: no permission for a group that is just ending
                os.killpg(group, 0)
                return True
        return False

    def ask(self, name, *args):
        code, said = self.hook(name, *args, index=self.index)
        if code != 0:
            raise Refused(f"the hook {name} refused the commit (exit {code}): {said}")

    def make(self, fixes, message):
        """Commit these files. Returns {file: reason} for those that are in no commit all the same."""
        ident = re.fullmatch(r"(.*) <(.*)> (\d+) (\S+)", self.check("var", "GIT_AUTHOR_IDENT").strip())
        if not ident:
            raise Refused("git does not know who the author is")
        self.author = {"GIT_AUTHOR_NAME": ident[1], "GIT_AUTHOR_EMAIL": ident[2], "GIT_AUTHOR_DATE": f"@{ident[3]} {ident[4]}"}
        head = {}
        base = self.index + ".head"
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
        out = {path: "its fix was taken out of the commit while the commit hooks ran" for path in fixes if wanted[path] == head.get(path)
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
        self.saved.note["new"] = new
        self.saved.note["commit"] = {os.path.relpath(path, self.top): [staged.get(path), entry] for path, entry in wanted.items()}
        if os.path.isdir(self.saved.folder):
            self.saved.write()
        with not_ended():
            self.check("update-ref", "-m", subject, "HEAD", new, self.old)
            self.new = new
            answer = self.stage(wanted, width)
            self.entries = wanted if answer.returncode == 0 else {}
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
                                                         f"{self.new} on {self.branch or 'no branch'}; nothing was repaired"})
            more = git(self.top, "diff-tree", "-r", "-z", "--name-only", "--no-renames", self.new, "HEAD").stdout.split("\0")[:-1] if now else []
            if more and branch == self.branch:
                self.notes[-1]["note"] += "; it differs from that commit in " + ", ".join(more[:20]) + (f" and {len(more) - 20} more" if len(more) > 20 else "")
            for path, entry in wanted.items():
                shown = git_files(self.top, "ls-tree", "-z", "HEAD", "--", os.path.relpath(path, self.top)).stdout.split("\t")[0].split()
                if branch != self.branch or (f"{shown[0]} {shown[2]}" if shown else None) != entry:
                    out[path] = f"its fix is not in the commit that HEAD is at now, only in {self.new}"
        return out

    def stage(self, wanted, width):
        """The operator's index gets the new entries of these files and nothing else. Without it the commit looks undone."""
        for wait in (0, 0.2, 1, 3, None):
            answer = git(self.top, "update-index", "-z", "--index-info", stdin=index_lines(self.top, wanted, width))
            if answer.returncode == 0 or wait is None:
                return answer
            time.sleep(wait)

    def start_again(self, target):
        """A second index with only what HEAD has: the commit is made from it."""
        shutil.copyfile(self.index, target)
        self.check("read-tree", *(("-i", "-m", "HEAD") if self.old else ("--empty",)), index=target)


def commit_fixes(top, folder, fixes, message, exempt, before):
    """(what is in no commit: {file: reason}, notes, whether there is a commit, the copies). before: the operator's open files."""
    work = Commit(top, folder)
    done, out = False, {}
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
            return out, work.notes, False, work.saved
        # Without a hook nothing else runs, and only the note of the commit is needed, for a checkpoint that is killed.
        state = changes(top, top) if work.has_hooks() else {}
        work.saved.save({path: then for path, then in state.items() if not exempt(path)}, work.real_index)
        try:
            out.update(work.make(fixes, message))
            done = work.new is not None
        except Refused as why:
            out.update({path: f"{why} (nothing was committed)" for path in fixes})
        there = os.path.isfile(os.path.join(work.saved.folder, "files.json"))
        found = work.saved.differs(exempt, {os.path.relpath(path, top): [f"{entry} 0"] if entry else [] for path, entry in work.entries.items()})
        if done:
            for path in fixes:
                if path not in out and status(top, path).stdout:
                    out[path] = "it is not as in the commit, so it does not count as fixed"
                elif path not in out and path not in before:
                    found.pop(path, None)  # a hook has formatted the fix, and the commit has it so: nothing of the operator's
        keep, running = set(found), work.running()
        for path, now in changes(top, top).items() if state else ():
            if path not in fixes and path not in state and path not in found and not exempt(path):
                found[path] = f"{CHANGED}; it had no uncommitted changes before, and it is not in the commit"
        for path, text in found.items():
            if path in out:
                out[path] += f"; {text}"
            else:
                work.notes.append({"file": path, "note": text})
        if not there:
            out[work.saved.folder] = "this folder with the copies of your uncommitted files is gone since the commit hooks ran"
        elif running:
            work.notes.append({"file": work.saved.folder, "note": "a program that a commit hook started is still running and can change files later, so the copies of all your uncommitted files stay here"})
        else:
            work.saved.clear(keep, any("staged of it" in found[path] or path == top for path in keep))
    except Refused as why:
        out.update({path: f"{why} (nothing was committed)" for path in fixes})
    finally:
        work.clean()
    return out, work.notes, done, work.saved


def shorter(whole, saved):
    """The result, or as much of it as can be printed; then all of it is in a file with the copies."""
    if saved is None or len(json.dumps(whole)) <= PRINTED:
        return whole
    os.makedirs(saved.folder, 0o700, exist_ok=True)
    place = os.path.join(saved.folder, "result.json")
    with open(place, "w", encoding="utf-8") as fh:
        json.dump(whole, fh, indent=1)
    first = lambda entry: "As it was: " not in entry.get("note", "") and "It was: " not in entry.get("note", "")
    short = {**whole, "failed": [], "notes": [], "mixed": [], "ignored": []}
    for kind in ("failed", "notes", "mixed", "ignored"):  # what was the operator's comes first
        entries = sorted(whole[kind], key=first) if kind == "notes" else whole[kind]
        for number, entry in enumerate(entries):
            if len(json.dumps(short)) + len(json.dumps(entry)) > PRINTED * {"failed": 0.5, "notes": 0.8, "mixed": 0.9, "ignored": 1}[kind] - 600:
                short["notes"].append({"file": place, "note": f"{len(entries) - number} more under {kind}: this file has the whole result"})
                break
            short[kind].append(entry)
    return short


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
    own_file = load("rc-gate").exempt
    exempt = lambda path: own_file(os.path.relpath(path, root))
    lock = open(os.path.join(folder, "conductor-hardening.lock"), "w")  # held until this process ends
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        sys.exit(print("hardening-checkpoint.py: another checkpoint is at work in this repository: wait until it has ended", file=sys.stderr) or 2)
    killed = Saved.left_over(top, folder, exempt)
    if killed:
        sys.exit(print(f"hardening-checkpoint.py: {killed}".encode("utf-8", "replace").decode(), file=sys.stderr) or 2)
    if sys.argv[2] == "--before":
        with open(note, "w", encoding="utf-8") as fh:
            json.dump(changes(root, top), fh)
        kept = Saved(top, folder).kept()
        if kept:
            print(f"hardening-checkpoint.py: {kept}", file=sys.stderr)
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

    inner = load("findings-in-repository").inner_repository
    now = changes(root, top)
    known = {**now, **dict.fromkeys(os.path.join(top, p) for p in git_files(root, "ls-files", "-z", "--full-name", "--", root).stdout.split("\0") if p)}
    tracked = {path for path in known if path not in now or "?" not in now[path][0]}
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
        elif any(other.startswith(real + os.sep) or real.startswith(other + os.sep) for other in tracked):
            fail(path, "git has a folder where this file is, or a file where its folder is: commit that yourself")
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
    mixed, notes, done, saved = [], [], False, None
    if fixes:
        mixed = [path for path in fixes if path in before]
        shown = sorted("".join(c if c.isprintable() else "?" for c in os.path.relpath(path, top)) for path in mixed)
        lines = ["", "These files also contain your own changes from before:", *("- " + (n if len(n) < 90 else "..." + n[-86:]) for n in shown)] if mixed else []
        out, notes, done, saved = commit_fixes(top, folder, fixes, "\n".join([sys.argv[2], *lines]), exempt, before)
        for path, reason in out.items():
            fail(names.get(path, path), reason)
        mixed = [names[path] for path in mixed if done and path not in out]
    result = "failed" if failed else "committed" if done else "nothing_to_commit"
    whole = {"status": result, "files": len(entries), "ignored": ignored, "failed": failed, "mixed": mixed, "notes": notes,
             "kept": Saved(top, folder).kept(int(bool(saved) and os.path.isdir(saved.folder)))}
    print(json.dumps(shorter(whole, saved)), flush=True)
    if saved and os.path.isdir(saved.folder):
        saved.note["told"] = True  # not before: only now the operator has it
        saved.write()
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
