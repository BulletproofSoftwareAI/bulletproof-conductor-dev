#!/usr/bin/env python3
"""hardening-checkpoint.py <repository> --before
       notes which files have uncommitted changes, before the fix agents of an iteration start
   hardening-checkpoint.py <repository> <commit message> < list
       commits what these agents changed
   hardening-checkpoint.py <repository> --seen <hash>
       for the operator only: shows what a stopped checkpoint had stored and what differs now, and notes that it was seen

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
  notes    [{file, note}]: what else the operator should know, for example what changed while the commit hooks ran
  saved    {hash, list}: the git object with what was stored before the commit; null when nothing was stored
Exit 1 when `failed` is not empty (the other files are committed all the same): a new scan would then read fixes that
the commit does not have. Exit 2 when the arguments, the list or the note of --before are missing or wrong, and after a
checkpoint that was stopped.

The script builds the commit itself, in an index of its own, from HEAD and the "fixed" files. Nothing else can get into
it, whatever is staged and whatever a commit hook adds. The hooks pre-commit, prepare-commit-msg and commit-msg run on
that index as for `git commit`, and each can refuse; of what they add, only the fixed files are taken. post-commit runs
afterwards.
The script never writes to, moves or deletes a file in the working folder. When the project has commit hooks, every
uncommitted file is stored first; without hooks only the files the loop repaired. They are stored with their exact bytes,
with what is staged of them, as git objects that one commit object holds. No branch, tag or
stash refers to it. The script never removes it: git's own cleanup does, at least two weeks later (gc.pruneExpire). When a
file cannot be stored, no hook runs and nothing is committed. Afterwards the script compares, and says what differs and
how to get the stored text back. Nobody can know whether a hook or a person changed a file.
A list in the git folder that all worktrees share has a line for the start and the end of each checkpoint. One that was
stopped (killed, no power) has no end there: every later start is refused until the operator has looked (--seen).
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
from urllib.parse import quote, unquote

ENDS = (signal.SIGTERM, signal.SIGHUP, signal.SIGINT)
CHANGED = "changed while the commit hooks ran"
PRINTED = 20000  # characters of the result: the shell tool of an agent cuts longer output
NAMED = 6000  # characters of file names and commands in a refusal
KEPT = "git keeps it for at least two weeks (gc.pruneExpire), unless somebody cleans up earlier"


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


def git_version(root):
    found = re.search(r"(\d+)\.(\d+)", git(root, "version").stdout)
    return tuple(map(int, found.groups())) if found else (0, 0)


def durable(root):
    """Options that make git write an object to the disk before it goes on: the power can go, too."""
    return ("-c", "core.fsync=loose-object" if git_version(root) >= (2, 36) else "core.fsyncObjectFiles=true")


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
    found, paths = {}, set(paths)
    some = paths if len(paths) < 500 else ()  # a command line has a limit
    for line in filter(None, git_files(top, "ls-files", "-s", "-z", "--", *some, index=index).stdout.split("\0")) if paths else ():
        meta, name = line.split("\t", 1)
        mode, oid, stage = meta.split()
        if os.path.join(top, name) in paths:
            found[os.path.join(top, name)] = f"{mode} {oid}" if stage == "0" else "conflict"
    return found


def committed(top, commit, *options):
    """{absolute path: "mode oid"} of the files that a commit has. options: `--` and paths, for only these."""
    listed = git_files(top, "ls-tree", "-r", "-z", "--full-tree", commit, *options).stdout.split("\0")
    return {os.path.join(top, e.split("\t", 1)[1]): " ".join(e.split("\t", 1)[0].split()[::2]) for e in listed if e}


def index_lines(top, entries, width):
    """The input of `git update-index -z --index-info` that sets each file to its entry, or removes it. width: of an id."""
    return "".join(f"{entry or '0 ' + '0' * width}\t{os.path.relpath(path, top)}\0" for path, entry in entries.items())


@contextlib.contextmanager
def not_ended():
    """A signal that would end the script waits until this is done."""
    signal.pthread_sigmask(signal.SIG_BLOCK, ENDS)
    try:
        yield
    finally:
        signal.pthread_sigmask(signal.SIG_UNBLOCK, ENDS)


class Refused(Exception):
    """Nothing is committed; the text says why."""


class NoRecord(OSError):
    """git's own file about a linked worktree cannot be read."""


class EmptyList(ValueError):
    """The list is there, without a line."""


class Log:
    """The list of the checkpoints of a repository, one line each: number, time, state, hash of what is stored, commit or -,
    worktree. It only grows. Numbers in a row show a line that is missing before others, not one that is missing at the end.
    States: started, commit (is about to be made), indexed (git's index has it), ended, seen (by the operator)."""
    LINE = re.compile(r"(\d+) (\S+) (started|commit|indexed|ended|seen) ([0-9a-f]{40,64}) ([0-9a-f]{40,64}|-) (\S+)")

    def __init__(self, common, own):
        self.path, self.worktrees = os.path.join(common, "conductor-hardening-list"), os.path.join(common, "worktrees")
        # git's name of the worktree, not its path: that changes when a folder is renamed.
        self.own = "." if os.path.realpath(own) == os.path.realpath(common) else quote(os.path.basename(own), safe="")

    def read(self, locked=False):
        """The lines as lists. ValueError for a list that is damaged; OSError when it cannot be read; [] without one."""
        try:
            with open(self.path, encoding="ascii", newline="\n") as fh:
                if not locked:  # another checkpoint can be in the middle of a line
                    fcntl.flock(fh, fcntl.LOCK_SH)
                text = fh.read()
        except FileNotFoundError:
            return []
        found = [self.LINE.fullmatch(line) for line in text.split("\n")[:-1]]
        for number, line in enumerate(found, 1):
            if not line or int(line[1]) != number:
                raise ValueError(f"line {number} is damaged, or a line is missing before it")
        if not text.endswith("\n") and (text or not locked):
            raise ValueError(f"line {len(found) + 1} is not complete") if text else EmptyList("it is empty")
        return [list(line.groups()) for line in found]

    def add(self, state, saved, new="-", worktree=None):
        """One more line, on disk when this returns. OSError or ValueError when that is not possible."""
        with open(self.path, "ab", buffering=0) as fh:
            fcntl.flock(fh, fcntl.LOCK_EX)  # the checkpoints of other worktrees write here, too
            number = len(self.read(locked=True)) + 1
            if number == 1 and state != "started":
                raise ValueError("it has lost its lines")
            line = f"{number} {time.strftime('%Y-%m-%dT%H:%M:%S%z')} {state} {saved} {new} {worktree or self.own}\n".encode("ascii")
            if fh.write(line) != len(line):
                raise OSError(f"{self.path} could not be written")
            os.fsync(fh.fileno())
        with contextlib.suppress(OSError):  # its name, too; not every file system can do that
            handle = os.open(os.path.dirname(self.path), os.O_RDONLY)
            try:
                os.fsync(handle)
            finally:
                os.close(handle)

    def is_gone(self, worktree):
        """Whether a linked worktree is no longer there. git keeps its entry for months after its folder was deleted by hand."""
        entry = os.path.join(self.worktrees, unquote(worktree))
        try:
            with open(os.path.join(entry, "gitdir"), encoding="utf-8", errors="surrogateescape") as fh:
                return not os.path.exists(os.path.join(entry, fh.read().rstrip("\n")))
        except FileNotFoundError:
            return True
        except OSError as why:
            raise NoRecord(f"git's record of a worktree cannot be read: {why}") from why

    def stopped(self):
        """{hash: (its lines, whether it is of this worktree)} of those without an end that stop this worktree: its own ones, and
        those of a worktree that is gone. To be asked by the one who holds the lock of this worktree."""
        found = {}
        for line in self.read():
            found.setdefault(line[3], []).append(line)
        return {saved: (lines, lines[0][5] == self.own) for saved, lines in found.items() if not {"ended", "seen"} & {line[2] for line in lines}
                and (lines[0][5] == self.own or lines[0][5] != "." and self.is_gone(lines[0][5]))}


class Store:
    """All uncommitted files and what is staged of them, as git objects that one commit object holds: the trees `files` and
    `staged`, and in its message, as JSON, {hooks: whether there are any, files: {path: [kind, permissions, object id]},
    staged: {path: "mode oid", or null when git's index does not have it}}."""

    def __init__(self, top, folder):
        self.top, self.folder, self.hash, self.hooks, self.files, self.staged = top, folder, None, True, {}, {}
        self.durable = durable(top)

    def look(self, paths, write=False):
        """{path: [kind, permissions, object id]} of these files as they are now. write: store them, too."""
        found, plain = {}, []
        for path in paths:
            try:
                info = os.lstat(path)
            except OSError:
                found[path] = ["gone", 0, ""]
                continue
            kind = "link" if stat.S_ISLNK(info.st_mode) else "folder" if stat.S_ISDIR(info.st_mode) else "file" if stat.S_ISREG(info.st_mode) else "other"
            found[path] = [kind, stat.S_IMODE(info.st_mode) if kind == "file" else 0, ""]
            if kind == "file":
                plain.append(path)
            elif kind == "link":
                found[path][2] = (self.ask("hash-object", "-w", "--stdin", stdin=os.readlink(path)) if write else
                                  git(self.top, "hash-object", "--stdin", stdin=os.readlink(path)).stdout).strip() or "unreadable"
        for start in range(0, len(plain), 100):
            some = plain[start:start + 100]
            answer = git(self.top, *self.durable, "hash-object", *["-w"] * write, "--no-filters", "--", *some)
            ids = answer.stdout.split()
            if answer.returncode != 0 and not write:  # one cannot be read: each alone
                ids = [git(self.top, "hash-object", "--no-filters", "--", path).stdout.strip() or "unreadable" for path in some]
            elif answer.returncode != 0:
                raise Refused(f"an uncommitted file cannot be stored before the commit hooks run: {words(answer)}")
            for path, oid in zip(some, ids):
                found[path][2] = oid
        return found

    def ask(self, *args, **kw):
        answer = git(self.top, *self.durable, *args, **kw)
        if answer.returncode != 0:
            raise Refused(f"the uncommitted files cannot be stored before the commit hooks run: {words(answer)}")
        return answer.stdout

    def missing(self, ids):
        """Those of these objects that git does not have (any more)."""
        shown = git(self.top, "cat-file", "--batch-check", stdin="".join(oid + "\n" for oid in ids)).stdout.split("\n")
        return set(ids) - {line.split()[0] for line in shown if line and not line.endswith(" missing")}

    def save(self, state, hooks):
        """Store these files: {path: [git's letters, content]}. Raises Refused when one cannot be stored as it is."""
        when = lambda path: (lambda i: (i.st_ino, i.st_size, i.st_mtime_ns, i.st_ctime_ns))(os.lstat(path)) if os.path.lexists(path) else None
        times, self.hooks = {path: when(path) for path in state}, hooks
        self.files = self.look(state, write=True)
        for path, (kind, _, _) in self.files.items():
            if kind == "other":
                raise Refused(f"{printable(path)} has uncommitted changes and is no ordinary file, so it cannot be stored before the commit hooks run")
            if when(path) != times[path] or kind == "gone" and "?" in state[path][0]:
                raise Refused(f"{printable(path)} changed while it was being stored before the commit hooks run")
        entries = entries_of(self.top, state)
        if "conflict" in entries.values():
            raise Refused("git's index has a merge conflict: finish it first")
        self.staged = {path: entries.get(path) for path in state}
        index = os.path.join(self.folder, "conductor-hardening.index.stored")
        lines = [f"{'120000' if kind == 'link' else '100755' if mode & 0o100 else '100644'} {oid}\tfiles/{os.path.relpath(path, self.top)}\0"
                 for path, (kind, mode, oid) in self.files.items() if oid]
        lines += [f"{entry}\tstaged/{os.path.relpath(path, self.top)}\0" for path, entry in self.staged.items() if entry and not entry.startswith("160000")]
        try:
            self.ask("read-tree", "--empty", index=index)
            self.ask("update-index", "-z", "--index-info", index=index, stdin="".join(lines))
            tree = self.ask("write-tree", index=index).strip()
        finally:
            for leftover in (index, index + ".lock"):
                with contextlib.suppress(FileNotFoundError):
                    os.unlink(leftover)
        short = lambda known: {os.path.relpath(path, self.top): value for path, value in known.items()}
        text = json.dumps({"what": "uncommitted files before the commit hooks of a hardening checkpoint", "time": time.time_ns(), "hooks": hooks,
                           "files": short(self.files), "staged": short(self.staged)}, indent=1)
        who = {f"GIT_{role}_{part}": value for role in ("AUTHOR", "COMMITTER") for part, value in (("NAME", "hardening checkpoint"), ("EMAIL", "none"))}
        # Always a new object, whatever it holds: git counts its age, and keeps everything that a young one holds.
        self.hash = self.ask("commit-tree", tree, "-F", "-", stdin=text, env=who).strip()

    def load(self, saved):
        """What an earlier checkpoint has stored. False when git does not have it any more."""
        answer = git(self.top, "cat-file", "commit", saved)
        try:
            known = json.loads(answer.stdout.split("\n\n", 1)[1])
            self.files, self.staged = ({os.path.join(self.top, name): value for name, value in known[part].items()} for part in ("files", "staged"))
            self.hooks = known["hooks"]
        except (ValueError, KeyError, IndexError, AttributeError):
            return False
        self.hash = saved
        return True

    def back(self, path, gone=()):
        """The command that gives the stored file back, under a name that is free, and one for its permissions."""
        kind, mode, oid = self.files[path]
        if oid in gone:
            return "What was stored of it is gone: git has cleaned it up"
        above, name = os.path.split(path)
        above = above if os.path.isdir(above) and above.isprintable() else self.top
        name = (name if name.isprintable() else oid[:12]) + ("" if above == os.path.dirname(path) else "." + hashlib.sha256(os.fsencode(path)).hexdigest()[:8])
        number, target = 1, os.path.join(above, name + ".before")
        while os.path.lexists(target):
            number, target = number + 1, os.path.join(above, f"{name}.before{number}")
        read, target = f"git -C {shlex.quote(self.top)} cat-file blob {oid}", shlex.quote(target)
        if kind == "link":  # the shell drops line breaks at the end of a target; the object has them
            return "To get it back:" + own_line(f'ln -s -- "$({read})" {target}')
        return "To get it back:" + own_line(f"(umask 077; set -C; {read} > {target})") + (  # set -C: overwrites nothing
            "\nand then, if that worked, for its permissions:" + own_line(f"chmod {mode:o} {target}") if mode != 0o600 else "")

    def differs(self, exempt, new=None):
        """{file: what the operator has to know} of every stored file that is not as it was. new: {file: "mode oid" or None} of a
        commit that was made since: the index may have that."""
        found, now, index = {}, self.look(self.files), entries_of(self.top, self.files)
        changed = [path for path, was in self.files.items() if now[path] != was and not exempt(path)]
        gone = self.missing({self.files[path][2] for path in changed} - {""})
        for path in changed:
            kind, mode, oid = self.files[path]
            if kind in ("gone", "folder"):
                found[path] = f"{CHANGED}: " + ("you had removed it, and it is there again" if kind == "gone" else "it is a repository of its own, which is not stored, and it is no longer there")
                continue
            what = "it is gone" if now[path][0] == "gone" else "it is a folder now" if now[path][0] == "folder" else \
                f"its permissions were {mode:o}" if [now[path][0], now[path][2]] == [kind, oid] else "it was a symbolic link" if kind == "link" else "its content is another"
            found[path] = f"{CHANGED}: {what}. {self.back(path, gone)}"
        for path, old in self.staged.items():
            if index.get(path) not in (old, (new or {}).get(path, old)) and not exempt(path):
                text = f"what is staged of it {CHANGED}. It was" + (" nothing" if not old else ":" + own_line(f"git -C {shlex.quote(self.top)} cat-file blob {old.split()[1]}") if not old.startswith("160000") else f" the commit {old.split()[1]} of a submodule")
                found[path] = f"{text}\nAlso, {found[path]}" if path in found else text
        return found


def printable(text):
    """A file name in a sentence: a line break in it must not start a line of its own, where a command is expected."""
    return "".join(c if c.isprintable() else "?" for c in text)


def own_line(command):
    """A command for the operator, on a line that holds nothing else: what is pasted along can change what it does."""
    return f"\n    {command}"


def still_there(top, was):
    """How to get at the version of a file that the operator had staged. was: its entry in the index then."""
    return ", but git still has it:" + own_line(f"git -C {shlex.quote(top)} cat-file blob {was.split()[1]}") if was and was != "conflict" else " (its removal)" if not was else ""


def made_by(top, store, new):
    """({path: its entry in the commit `new`}, for the files that this commit of a checkpoint changed)."""
    parent = committed(top, new + "^") if git(top, "rev-parse", "-q", "--verify", new + "^").returncode == 0 else {}
    has = committed(top, new)
    return {path: has.get(path) for path in store.staged if has.get(path) != parent.get(path)}


def finish(top, store, lines, new):
    """The index step of a checkpoint that was stopped right after its commit `new`: without it, the fix looks undone.
    Returns (what to tell, the entries of that commit, whether the index has them)."""
    made = made_by(top, store, new)
    if git(top, "merge-base", "--is-ancestor", new, "HEAD").returncode != 0:
        return "", {}, False
    text, good = f"It had made the commit {new}.", True
    index, head = entries_of(top, made), committed(top, "HEAD")
    late = {path: entry for path, entry in made.items() if index.get(path) == store.staged[path] != entry == head.get(path)}
    # Only until it has worked once: later it can be the operator who has staged that. Before, nothing tells the two apart.
    if late and "indexed" not in {line[2] for line in lines}:
        answer = git(top, "update-index", "-z", "--index-info", stdin=index_lines(top, late, len(new)))
        good = answer.returncode == 0
        text += (" git's index now has it, too, for " if good else f" git's index shows it as undone and could not be updated ({words(answer)}), so the next commit would undo it, for ") + printable(shlex.join(late)) + ("" if good else ". The next start tries again until you have used --seen; after that, stage these files again before you commit")
    before = committed(top, new + "^") if git(top, "rev-parse", "-q", "--verify", new + "^").returncode == 0 else {}
    for path, entry in made.items():
        if store.staged[path] not in (before.get(path), entry):
            text += f"\nBefore this checkpoint you had staged another version of {printable(path)}; the repaired one takes its place{still_there(top, store.staged[path])}"
    return text, made, good


def stopped(top, folder, root, log, exempt, only=None):
    """What the operator has to know about stopped checkpoints, or "". only: the hash of one, which is then shown whole."""
    texts = []
    for saved, (lines, own) in log.stopped().items():
        if only not in (None, saved):
            continue
        store, new = Store(top, folder), next((line[4] for line in lines if line[2] == "commit"), None)
        text = [f"The checkpoint {saved} (started {lines[0][1]}" + ("" if own else f", in the worktree {unquote(lines[0][5])}, which is gone") + ") was stopped before it had ended."]
        if not store.load(saved):
            text.append("What it had stored of your uncommitted files is gone: git has cleaned it up (it keeps it for two weeks at least, if gc.pruneExpire is not shorter). "
                        "So nothing can be compared or got back; look at your files yourself." + (f" It was about to make the commit {new}: when git log has it, check before the next commit that what is staged does not undo it." if new else ""))
        else:
            made = {}
            if own and new:
                done, made, good = finish(top, store, lines, new)
                text += [done] * bool(done)
                if good and "indexed" not in {line[2] for line in lines}:
                    log.add("indexed", saved, new)
            elif new and "indexed" not in {line[2] for line in lines}:
                files = shlex.join(os.path.relpath(path, top) for path in made_by(top, store, new))  # no command: what is right depends on what that worktree looks like then
                text.append(f"It was making the commit {new}" + f", which repairs {printable(files)}" * bool(files) + ". If that worktree comes back and its git log has this commit, check there "
                            "before the next one that what is staged does not undo it.")
            text.append("A commit hook of it can still be running and change files later." if store.hooks else "There was no commit hook.")
            shown = store.differs(exempt, made) if own else {}
            text.append("Not as stored:" if shown else "At the moment nothing differs from what is stored. Stored are:" if own else "Stored are, with their paths as they would be in this worktree:")
            gone = store.missing({oid for _, _, oid in store.files.values()} - {""})
            shown = shown or {path: store.back(path, gone) for path, (_, _, oid) in store.files.items() if oid}
            room = NAMED
            for number, (path, line) in enumerate(shown.items()):
                room -= len(path) + len(line)
                if room < 0 and number and not only:
                    text.append(f"  and {len(shown) - number} more:" + own_line(f"git -C {shlex.quote(top)} cat-file commit {saved}"))
                    break
                text.append(f"  {printable(path)}: {line}")
        if not only:
            text.append("No checkpoint starts here before the operator has looked. This is for the operator, never for an agent: when no hook of it is running any more and you have what you need, run"
                        + own_line(f"python3 {shlex.quote(os.path.abspath(__file__))} {shlex.quote(root)} --seen {saved}") + "\nIt shows this once more and removes nothing.")
        texts.append("\n".join(text))
    return "\n".join(texts)


class Commit:
    """One commit on HEAD that holds the fixed files and nothing else."""

    HOOKS = ("pre-commit", "prepare-commit-msg", "commit-msg", "post-commit", "reference-transaction", "post-index-change")

    def __init__(self, top, folder, log):
        self.top, self.folder, self.log, self.notes = top, folder, log, []
        self.index = os.path.join(folder, "conductor-hardening.index")
        self.real_index = os.path.join(top, git(top, "rev-parse", "--git-path", "index").stdout.rstrip("\n"))
        self.old, self.branch = self.where()
        self.saved = Store(top, folder)
        self.new, self.entries = None, {}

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
        """Whether a hook can run in a commit; also when nobody can tell."""
        try:
            os.listdir(os.path.dirname(self.hook_file("pre-commit")))
        except (FileNotFoundError, NotADirectoryError):
            pass
        except OSError:
            return True
        return any(os.path.isfile(self.hook_file(name)) for name in self.HOOKS) or git(self.top, "config", "--get-regexp", r"^hook\.").returncode != 1  # 1: none

    def hook(self, name, *args, index):
        """Run a hook as `git commit` does: (exit code, what it said). 0 when there is none."""
        env = {**os.environ, **self.author, "GIT_INDEX_FILE": index, "GIT_EDITOR": ":"}
        if git_version(self.top) >= (2, 36):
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

    def ask(self, name, *args):
        code, said = self.hook(name, *args, index=self.index)
        if code != 0:
            raise Refused(f"the hook {name} refused the commit (exit {code}): {said}")

    def note(self, state, new="-"):
        try:
            self.log.add(state, self.saved.hash, new)
        except (OSError, ValueError) as why:
            raise Refused(f"the list of checkpoints {self.log.path} cannot be written: {why}") from why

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
        self.note("commit", new)
        with not_ended():
            self.check("update-ref", "-m", subject, "HEAD", new, self.old)
            self.new = new
            answer = self.stage(wanted, width)
            self.entries = wanted if answer.returncode == 0 else {}
            if answer.returncode == 0:
                with contextlib.suppress(Refused):  # the commit is made; a later start finds the index as it should be
                    self.note("indexed", new)
        for path, entry in wanted.items():
            was = staged.get(path)
            other = was not in (head.get(path), entry)
            still = still_there(self.top, was) if other else ""
            if answer.returncode != 0:
                out[path] = f"it is committed, but git's index could not be updated and shows it as undone ({words(answer)}): stage this file again before the next commit, which would undo the repair otherwise" + (
                    f". You had staged another version of it, which is then no longer staged{still}" if other else "")
            elif other:
                self.notes.append({"file": path, "note": f"you had staged another version of it; it is no longer staged{still}"})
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


def commit_fixes(top, folder, log, fixes, message, exempt, before):
    """(what is in no commit: {file: reason}, notes, whether there is a commit, the hash of what is stored). before: the
    operator's open files."""
    work = Commit(top, folder, log)
    done, out = False, {}
    try:
        work.start()
        for path in list(fixes):
            why = work.add(path)
            if why:
                out[path] = why
        fixes = [p for p in fixes if p not in out]
        there = entries_of(top, fixes, work.index)
        known = committed(top, "HEAD", "--", *(os.path.relpath(p, top) for p in fixes)) if fixes and work.old else {}
        fixes = [p for p in fixes if there.get(p) != known.get(p)]  # nothing is left when only line endings differed
        if not fixes:
            return out, work.notes, False, None
        hooks = work.has_hooks()  # without one nothing else runs: then only the fixes, for a checkpoint that is killed
        state = {path: then for path, then in changes(top, top).items() if (hooks or path in fixes) and not exempt(path)}
        work.saved.save(state, hooks)
        work.note("started")
        try:
            out.update(work.make(fixes, message))
            done = work.new is not None
        except Refused as why:
            out.update({path: f"{why} (nothing was committed)" for path in fixes})
        found = work.saved.differs(exempt, work.entries)
        if work.saved.missing([work.saved.hash]):
            out[top] = f"what was stored of your uncommitted files before the commit hooks ({work.saved.hash}) is gone: something has cleaned up git's objects meanwhile"
        for path in fixes if done else ():
            if path not in out and status(top, path).stdout:
                out[path] = "it is not as in the commit, so it does not count as fixed"
            elif path not in out and path in found:  # a formatter, or somebody who wrote in it just then
                found[path] = f"The commit has it as it is now; {found[path]}"
        for path in changes(top, top) if hooks else ():
            if path not in fixes and path not in state and path not in found and not exempt(path):
                found[path] = f"{CHANGED}; it had no uncommitted changes before, and it is not in the commit"
        for path, text in found.items():
            if path in out:
                out[path] += f"; {text}"
            else:
                work.notes.append({"file": path, "note": text})
        if found:
            work.notes.append({"file": log.path, "note": f"{'All uncommitted' if hooks else 'The repaired'} files as they were before the commit are in the git object {work.saved.hash}; {KEPT}. "
                                                    "Files can still change when a hook has left a program running"})
    except Refused as why:
        out.update({path: f"{why} (nothing was committed)" for path in fixes})
    finally:
        work.clean()
    return out, work.notes, done, work.saved.hash


def shorter(whole, folder):
    """The result, or as much of it as can be printed; then all of it is in a file in git's folder."""
    if len(json.dumps(whole)) <= PRINTED:
        return whole
    place = os.path.join(folder, "conductor-hardening-result.json")
    try:
        with open(place, "w", encoding="utf-8") as fh:
            json.dump(whole, fh, indent=1)
        rest = "this file has the whole result"
    except OSError as why:
        rest = f"the whole result could not be written here ({why.strerror})"
    first = lambda entry: "To get it back:" not in entry.get("note", "") and "It was:" not in entry.get("note", "")
    short = {**whole, "failed": [], "notes": [], "mixed": [], "ignored": []}
    for kind in ("failed", "notes", "mixed", "ignored"):  # what was the operator's comes first
        entries = sorted(whole[kind], key=first) if kind == "notes" else whole[kind]
        for number, entry in enumerate(entries):
            if len(json.dumps(short)) + len(json.dumps(entry)) > PRINTED * {"failed": 0.5, "notes": 0.8, "mixed": 0.9, "ignored": 1}[kind] - 600:
                short["notes"].append({"file": place, "note": f"{len(entries) - number} more under {kind}: {rest}"})
                break
            short[kind].append(entry)
    return short


def end(number, _):
    sys.exit(128 + number)


def main():
    for number in ENDS:
        signal.signal(number, end)
    seen = sys.argv[3] if len(sys.argv) == 4 and sys.argv[2] == "--seen" else None
    root = os.path.realpath(sys.argv[1]) if (seen or len(sys.argv) == 3 and sys.argv[2] != "--seen") and os.path.isabs(sys.argv[1]) else ""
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
    say = lambda text: print(f"hardening-checkpoint.py: {text}".encode("utf-8", "replace").decode(), file=sys.stderr)
    try:
        lock = open(os.path.join(folder, "conductor-hardening.lock"), "w")  # held until this process ends
    except OSError as why:
        sys.exit(say(f"git's folder cannot be written: {why}") or 2)
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        sys.exit(print("hardening-checkpoint.py: another checkpoint is at work in this worktree: wait until it has ended", file=sys.stderr) or 2)
    log = Log(os.path.realpath(os.path.join(root, git(root, "rev-parse", "--git-common-dir").stdout.rstrip("\n"))), folder)
    try:
        killed = stopped(top, folder, root, log, exempt, seen)
        if seen and killed:
            print(killed.encode("utf-8", "replace").decode(), flush=True)
            log.add("seen", seen, worktree=log.stopped()[seen][0][0][5])
            return 0
    except NoRecord as why:
        sys.exit(say(f"{why}. So nobody can tell whether that worktree is gone and what its stopped checkpoint has left, and none starts here. Make it readable; the list of checkpoints is in order") or 2)
    except EmptyList:
        sys.exit(say(f"the list of checkpoints {log.path} is empty: the first one was stopped before it had begun, or the lines were lost. For the operator, never for an agent: if a "
                     "checkpoint ever ran here, what it stored of your uncommitted files can still be there as git objects. This lists them:"
                     + own_line(f"git -C {shlex.quote(top)} fsck --unreachable | sed -n 's/^unreachable commit //p' | git -C {shlex.quote(top)} log --stdin --no-walk --author='hardening checkpoint' --format='%H %cd'")
                     + "\nThis shows the files of one:" + own_line(f"git -C {shlex.quote(top)} cat-file commit <number>") + "\nWhen you have what you need, move the list somewhere else") or 2)
    except (OSError, ValueError) as why:
        sys.exit(say(f"the list of checkpoints {log.path} cannot be used: {why}. So nobody can tell whether a checkpoint was stopped, and none starts here. For the operator, never for an "
                     f"agent: the long numbers in it are git objects with your uncommitted files from before a checkpoint. This lists the files of one:"
                     + own_line(f"git -C {shlex.quote(top)} cat-file commit <number>") + "\nLook at the last ones, then "
                     "repair the list or move it somewhere else") or 2)
    if seen:
        sys.exit(say(f"no stopped checkpoint {seen} blocks this worktree; give the whole hash") or 2)
    if killed:
        sys.exit(say(killed) or 2)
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
        shown = sorted(printable(os.path.relpath(path, top)) for path in mixed)
        lines = ["", "These files also contain your own changes from before:", *("- " + (n if len(n) < 90 else "..." + n[-86:]) for n in shown)] if mixed else []
        out, notes, done, saved = commit_fixes(top, folder, log, fixes, "\n".join([sys.argv[2], *lines]), exempt, before)
        for path, reason in out.items():
            fail(names.get(path, path), reason)
        mixed = [names[path] for path in mixed if done and path not in out]
    result = "failed" if failed else "committed" if done else "nothing_to_commit"
    whole = {"status": result, "files": len(entries), "ignored": ignored, "failed": failed, "mixed": mixed, "notes": notes,
             "saved": {"hash": saved, "list": log.path} if saved else None}
    print(json.dumps(shorter(whole, folder)), flush=True)
    try:
        if saved and saved in log.stopped():  # not before: only now the operator has the result
            log.add("ended", saved)
    except (OSError, ValueError) as why:
        say(f"the end of this checkpoint cannot be written into the list {log.path}: {why}. So the next start will be refused")
        return 1
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
