#!/usr/bin/env python3
"""checkpoint_cases.py <plugin>: scripts/hardening-checkpoint.py with commit hooks and in unusual repositories.

Started by tests/test-hardening-loop.sh. Every case makes its own repository; all content is made up. With
CONDUCTOR_TEST_REAL_HOOK_TOOLS=1 the real pre-commit and lint-staged run as well, when they are installed.
"""
import hashlib
import importlib.util
import json
import os
import re
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time
import traceback

SCRIPT = os.path.join(os.path.abspath(sys.argv[1]), "scripts", "hardening-checkpoint.py")
os.umask(0o077)  # what these cases and git create here is for its owner only
TMP = os.path.realpath(tempfile.mkdtemp())
ENV = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")} | {
    "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.com", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.com",
    "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.path.join(TMP, "gitconfig")}
with open(ENV["GIT_CONFIG_GLOBAL"], "w") as out:
    out.write("[init]\n\tdefaultBranch = main\n[protocol \"file\"]\n\tallow = always\n[commit]\n\tgpgsign = false\n")
passed = failed = 0


def rec(what, ok, detail=""):
    global passed, failed
    passed, failed = passed + bool(ok), failed + (not ok)
    print(f"PASS: checkpoint: {what}" if ok else f"FAIL: checkpoint: {what}: {str(detail)[:900]}", flush=True)


def write(path, text, mode=None):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as fh:
        fh.write(text if isinstance(text, bytes) else text.encode())
    if mode:
        os.chmod(path, mode)


class Repo:
    """a.py and dir/b.py are for the agents; the operator has open work of every kind in the other files."""
    count = 0

    def __init__(self, target="", work=True, commit=True, options=()):
        Repo.count += 1
        self.dir = os.path.join(TMP, f"r {Repo.count}")
        os.mkdir(self.dir)
        self.git("init", "-q", *options)
        self.target = os.path.join(self.dir, target) if target else self.dir
        for name in ("a.py", "dir/b.py", "clean.py", "edited.py", "staged.py", "both.py", "removed.py", "run.sh"):
            write(self.path(name), f"{name} 1\n{name} 2\n{name} 3\n")
        os.symlink("clean.py", self.path("link"))
        if commit:
            self.git("add", "a.py", "dir/b.py", "clean.py", "edited.py", "staged.py", "both.py", "removed.py", "run.sh", "link")
            self.git("commit", "-qm", "base")
        if work:
            write(self.path("edited.py"), "edited.py 1\nmine, with \x00 and no end of line")
            write(self.path("staged.py"), "staged.py: mine\n")
            write(self.path("both.py"), "both.py: staged\n")
            if commit:
                self.git("add", "staged.py", "both.py")
            write(self.path("both.py"), "both.py: staged and more\n")
            write(self.path("new.py"), "new.py: mine\n")
            os.unlink(self.path("removed.py"))
            os.chmod(self.path("run.sh"), 0o700)
            os.unlink(self.path("link"))
            os.symlink("edited.py", self.path("link"))
        self.note()

    def path(self, name):
        return os.path.join(self.dir, name)

    def git(self, *args, check=True, **kw):
        return subprocess.run(["git", "-C", kw.pop("cwd", self.dir), *args], check=check, capture_output=True, text=True, env=ENV, **kw).stdout

    def note(self):
        answer = subprocess.run([sys.executable, SCRIPT, self.target, "--before"], capture_output=True, text=True, env=ENV)
        TEXTS.append(answer.stderr)
        return answer

    def hook(self, name, text, folder=None):
        write(os.path.join(folder or self.path(".git/hooks"), name), text if text.startswith("#!") else "#!/bin/sh\n" + text + "\n", 0o700)

    def work(self, top=None):
        """Everything in the working folder: text, permissions, links."""
        found, top = {}, top or self.dir
        for folder, folders, files in os.walk(top):
            folders[:] = [f for f in folders if f != ".git"]
            for name in files + [f for f in folders if os.path.islink(os.path.join(folder, f))]:
                path = os.path.join(folder, name)
                info = os.lstat(path)
                text = os.readlink(path) if stat.S_ISLNK(info.st_mode) else hashlib.sha256(open(path, "rb").read()).hexdigest()
                # A link's own permissions mean nothing; macOS sets them by the umask.
                found[os.path.relpath(path, top)] = (oct(stat.S_IFMT(info.st_mode) if stat.S_ISLNK(info.st_mode) else info.st_mode), text)
        return found

    def staged(self):
        return self.git("diff", "--cached", "--raw", "--no-abbrev", "--no-renames", "--ignore-submodules=none")

    def start(self, *fixed, message="m", env=None):
        for name in fixed:
            with open(self.path(name), "a") as fh:
                fh.write("fix\n")
        return subprocess.Popen([sys.executable, SCRIPT, self.target, message], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                                env=ENV | (env or {}))

    def run(self, *fixed, **kw):
        """The agents repair these files, then the checkpoint runs. Sets what came of it."""
        child = self.start(*fixed, **kw)
        self.before, self.index_before = self.work(), self.staged()
        self.open = {"a.py", "dir/b.py", "edited.py", "staged.py", "both.py", "new.py", "run.sh", "link"}
        self.old = self.git("rev-parse", "-q", "--verify", "HEAD", check=False).strip()
        out, self.err = child.communicate("".join(f"fixed {self.path(name)}\n" for name in fixed), timeout=120)
        self.rc = child.returncode
        self.said = json.loads(out) if out.strip() else {}
        self.reasons = {os.path.relpath(f["file"], self.dir): f["reason"] for f in self.said.get("failed", [])}
        self.notes = {os.path.relpath(f["file"], self.dir): f["note"] for f in self.said.get("notes", [])}
        TEXTS.extend((*self.reasons.values(), *self.notes.values(), self.err))
        return self

    def held(self, commit="HEAD"):
        return sorted(self.git("show", "--name-only", "--format=", "--no-renames", commit).split("\n")[:-1])

    def head(self):
        return self.git("rev-parse", "-q", "--verify", "HEAD", check=False).strip()

    def fine(self, *held, but=()):
        """One new commit with exactly these files; the rest of the folder and of the index is as it was."""
        after = self.work()
        same = all(after.get(k) == v for k, v in self.before.items() if k not in but) and not set(after) - set(self.before) - set(but)
        self.why = (self.rc, self.said, self.err[-300:], self.held() if self.head() else None, [k for k in set(after) | set(self.before) if after.get(k) != self.before.get(k)],
                    self.index_before, self.staged())
        return self.rc == 0 and self.said["status"] == "committed" and self.held() == sorted(held) and self.git("rev-parse", "HEAD^").strip() == self.old \
            and same and self.staged() == self.index_before

    def nothing(self):
        """No commit, and folder and index are as they were."""
        self.why = (self.rc, self.said, self.err[-300:], self.index_before, self.staged(), [k for k in set(self.work()) | set(self.before) if self.work().get(k) != self.before.get(k)])
        return self.rc == 1 and self.head() == self.old and self.work() == self.before and self.staged() == self.index_before


    LIST = ".git/conductor-hardening-list"
    LEAVES = "trap 'mkdir .git/after; tar cf - --exclude ./.git . | tar xpf - -C .git/after' EXIT\n"  # first in a hook: how it leaves the folder

    def lines(self):
        """The list of checkpoints: [number, time, state, hash, commit, worktree] each."""
        return [line.split(" ") for line in open(self.path(self.LIST)).read().split("\n")[:-1]] if os.path.exists(self.path(self.LIST)) else []

    def states(self):
        return [line[2] for line in self.lines()]

    def blob(self, oid):
        return subprocess.run(["git", "-C", self.dir, "cat-file", "blob", oid], check=True, capture_output=True, env=ENV).stdout

    def copies(self, saved=None):
        """{file: (permissions, text or the link's target, bytes)} of all that the last checkpoint has stored."""
        if not saved and not self.lines():
            return {}
        known = json.loads(self.git("cat-file", "commit", saved or self.lines()[-1][3]).split("\n\n", 1)[1])
        found = {}
        for name, (kind, mode, oid) in known["files"].items():
            if oid:
                data = self.blob(oid)
                found[name] = (mode, os.fsdecode(data) if kind == "link" else hashlib.sha256(data).hexdigest(), data)
        return found

    def prints(self, command, text, *folders):
        """Whether a printed command gives this text in each shell, in a folder without a repository and in these."""
        for shell in ("/bin/bash", "/bin/sh") + (("/bin/zsh",) if os.path.exists("/bin/zsh") else ()):
            for folder in (TMP, self.dir, *folders):
                done = subprocess.run([shell, "-c", command], cwd=folder, env=ENV, capture_output=True, text=True)
                if done.returncode or text not in done.stdout:
                    return False
        return True

    def back(self, name, text):
        """Whether the commands in `text`, each pasted alone, give this file back as it was. They overwrite nothing."""
        command = re.search(r"To get it back:\n    (.*)(?:\nand then, if that worked, for its permissions:\n    (.*))?", text)
        if not command:
            return False
        was, here = self.before[name], self.work()
        for shell in ("/bin/bash", "/bin/sh") + (("/bin/zsh",) if os.path.exists("/bin/zsh") else ()):
            done = subprocess.run([shell, "-c", "umask 022\n" + command[1]], cwd=TMP, env=ENV, capture_output=True, text=True)
            again = subprocess.run([shell, "-c", "umask 022\n" + command[1]], cwd=TMP, env=ENV, capture_output=True, text=True)
            if command[2]:
                subprocess.run([shell, "-c", command[2]], cwd=TMP, env=ENV, check=True)
            after = self.work()
            new = [k for k in after if k not in here]
            good = os.stat(TMP).st_mode & 0o700 == 0o700 and done.returncode == 0 and again.returncode != 0 and len(new) == 1 and after[new[0]] == was and all(after.get(k) == v for k, v in here.items())
            for k in new:
                os.unlink(self.path(k))
            if not good:
                return False
        return True

    def kept(self, untouched=True):
        """The folder is as the hook left it, and each open file that is not as before is named, with a command that gives it back."""
        after = self.work()
        differ = [name for name in self.before if after.get(name) != self.before[name]]
        said = {**self.reasons, **self.notes}
        bad = [name for name in differ if name in self.open and not ("changed while the commit hooks ran" in said.get(name, "") and self.back(name, said[name]))]
        left = self.work(self.path(".git/after")) if untouched else after
        self.why = (self.rc, self.said, self.err[-300:], "not named or not to be had back:", bad, "written after the hook:", [k for k in set(left) | set(after) if left.get(k) != after.get(k)])
        return bool(differ) and not bad and left == after and "at least two weeks" in json.dumps(self.said) and self.states()[-1] == "ended"

    DELETES = r"\b(rm|unlink|rmdir|git clean|prune)\b|-delete"

    def refused(self, answer, *names, hooks=True):
        """The next start is refused: it names the checkpoint, and each of these files with a command that gives it back. It gives
        no command that deletes, and says how the operator goes on."""
        said, saved = answer.stderr, next((line[3] for line in reversed(self.lines()) if line[2] == "started"), "none")
        told = {name: said.partition(f"\n  {self.path(name)}: ")[2] for name in names}  # a name that is printed as it is
        return answer.returncode == 2 and saved in said and ("can still be running" in said) == hooks and f"--seen {saved}" in said and "never for an agent" in said \
            and not re.search(self.DELETES, said) and all(self.back(name, text) for name, text in told.items())

    def see(self, saved=None):
        """What the operator does after a refusal."""
        answer = subprocess.run([sys.executable, SCRIPT, self.target, "--seen", saved or self.lines()[-1][3]], capture_output=True, text=True, env=ENV)
        TEXTS.extend((answer.stdout, answer.stderr))
        return answer


# For the script's own process: STOP_AT="before git commit-tree 2" kills it there. TYPING, FULL_DISK, NO_LIST: what the name says.
TEXTS = []  # all that the script has said in these cases
STEPS = """import os, shutil, signal, subprocess, sys
at, seen = os.environ.get("STOP_AT", ""), []
def stop(name):
    seen.append(name)
    if at == f"{name} {seen.count(name)}":
        os.kill(os.getpid(), getattr(signal, os.environ.get("STOP_WITH", "SIGKILL")))
def wrap(module, name):
    call = getattr(module, name)
    def wrapped(*args, **kw):
        label = name
        if name == "run":
            words = args[0]
            label = "git " + next((w for w in words[3:] if not w.startswith("-") and not w.startswith("core.")), "")
            if "--index-info" in words and "GIT_INDEX_FILE" not in kw.get("env", {}):
                label = "git real-index"
        stop("before " + label)
        answer = call(*args, **kw)
        stop("after " + label)
        return answer
    setattr(module, name, wrapped)
if at:
    for module, name in ((os, "fsync"), (subprocess, "run")):
        wrap(module, name)
run = subprocess.run
def other(words, *args, **kw):
    storing = "hash-object" in words and "-w" in words and "--no-filters" in words
    if storing and os.environ.get("FULL_DISK"):
        return subprocess.CompletedProcess(words, 128, b"", b"fatal: unable to write file: No space left on device")
    answer = run(words, *args, **kw)
    if storing and os.environ.get("TYPING"):
        with open(next(w for w in words if w.endswith("edited.py")), "a") as fh:
            fh.write("typed while it was stored")
    return answer
if os.environ.get("FULL_DISK") or os.environ.get("TYPING"):
    subprocess.run = other
if os.environ.get("NO_LIST"):
    sync = os.fsync
    def no_room(fh):
        with open(os.environ["NO_LIST"]) as now:
            if now.read().count("\\n") >= int(os.environ.get("NO_LIST_AFTER", "0")):
                raise OSError(28, "No space left on device")
        return sync(fh)
    os.fsync = no_room
"""


def what_a_hook_adds():
    r = Repo().run("a.py", "dir/b.py")
    rec("without hooks, the commit holds the repaired files and the operator's work is untouched", r.fine("a.py", "dir/b.py") and not r.notes and r.said["saved"] == {"hash": r.lines()[0][3], "list": r.path(r.LIST)}
        and r.states() == ["started", "commit", "indexed", "ended"], (r.why, r.lines()))
    rec("without hooks, only the repaired files are stored", set(r.copies()) == {"a.py", "dir/b.py"}, sorted(r.copies()))
    for what in ("a hook in core.hooksPath", "a hook from the settings", "a folder of hooks that cannot be listed", "settings that git cannot read"):
        r = Repo()
        env = {}
        if "core.hooksPath" in what:
            r.hook("commit-msg", "exit 0", r.path(".git/own"))
            r.git("config", "core.hooksPath", r.path(".git/own"))
        elif "from the settings" in what:
            r.git("config", "hook.x.command", "true")
            r.git("config", "hook.x.event", "pre-commit")
        elif "listed" in what:
            if os.getuid() == 0:
                continue
            os.mkdir(r.path(".git/own"), 0o300)
            r.git("config", "core.hooksPath", r.path(".git/own"))
        else:  # only for the question about hooks
            folder = os.path.join(TMP, "no settings")
            write(os.path.join(folder, "git"), f'#!/bin/bash\ncase "$*" in *get-regexp*) echo "fatal: bad config" >&2; exit 128;; esac\nexec "{shutil.which("git")}" "$@"\n', 0o700)
            env = {"PATH": folder + os.pathsep + ENV["PATH"]}
        r.run("a.py", env=env)
        rec(f"{what}: every uncommitted file is stored", r.rc == 0 and set(r.copies()) >= {"a.py", "edited.py", "staged.py", "both.py", "new.py", "run.sh", "link"}, (sorted(r.copies()), r.said, r.err[-300:]))
    for what, text in (("git add -u", "git add -u"), ("git add -A", "git add -A"), ("git add of one of his files", "git add staged.py new.py"),
                       ("git rm --cached of a clean file", "git rm -q --cached clean.py")):
        r = Repo()
        r.hook("pre-commit", text)
        r.run("a.py")
        rec(f"a hook with {what}: only the repaired file is in the commit, all else is untouched", r.fine("a.py") and not r.notes, r.why)
    r = Repo("dir")
    r.hook("pre-commit", "git add -u")
    r.run("dir/b.py")
    rec("the target is a subfolder, a hook with git add -u: work elsewhere stays out of the commit", r.fine("dir/b.py"), r.why)
    r = Repo(work=False)
    sub = Repo(work=False)
    r.git("submodule", "--quiet", "add", sub.dir, "module")
    r.git("commit", "-qm", "module")
    write(r.path("module/a.py"), "moved on\n")
    r.git("commit", "-qam", "moved", cwd=r.path("module"))
    r.git("init", "-q", r.path("nested"))
    write(r.path("nested/n.py"), "n\n")
    r.git("add", "n.py", cwd=r.path("nested"))
    r.git("commit", "-qm", "n", cwd=r.path("nested"))
    r.note()
    r.hook("pre-commit", "git add -A 2>/dev/null")
    r.run("a.py")
    rec("a moved submodule and a repository inside stay out of the commit", r.fine("a.py"), r.why)
    r = Repo()
    r.hook("pre-commit", "echo hook >> a.py; git add a.py")
    r.run("a.py")
    rec("a formatter: its text of the repaired file is in the commit, and the file is clean",
        r.fine("a.py", but=("a.py",)) and r.git("show", "HEAD:a.py").endswith("fix\nhook\n") and not r.git("status", "--porcelain", "--", "a.py"), r.why)
    r = Repo()
    r.hook("pre-commit", "echo hook >> a.py")
    r.run("a.py")
    rec("a hook that changes the repaired file and does not add it: a failure that names it", r.rc == 1 and "does not count as fixed" in r.reasons.get("a.py", ""), r.said)
    r = Repo()
    r.hook("pre-commit", "echo doc > doc.md; echo doc >> clean.py; git add doc.md clean.py")
    r.run("a.py")
    rec("a hook's own files are named, are not in the commit, and the loop goes on",
        r.fine("a.py", but=("doc.md", "clean.py")) and set(r.notes) == {"doc.md", "clean.py", r.LIST} and os.path.exists(r.path("doc.md")), r.why)
    r = Repo()
    r.hook("pre-commit", "echo hook >> edited.py; echo hook >> new.py; git add edited.py new.py")
    r.run("a.py")
    rec("a hook that writes into the operator's open work: both files are named, with the way back, and stay as the hook left them",
        r.kept(False) and r.rc == 0 and r.held() == ["a.py"] and set(r.notes) == {"edited.py", "new.py", r.LIST} and open(r.path("new.py")).read() == "new.py: mine\nhook\n", r.why)
    r = Repo()
    r.hook("pre-commit", "git reset -q -- a.py")
    r.run("a.py", "dir/b.py")
    rec("a hook that takes one repaired file out: it is named, the other one is committed",
        r.rc == 1 and list(r.reasons) == ["a.py"] and "taken out" in r.reasons["a.py"] and r.held() == ["dir/b.py"], r.said)


def put_aside():
    """What pre-commit and lint-staged do: the open work goes away and comes back."""
    aside = "git diff --binary --no-ext-diff > .git/aside; git checkout -q -- .; "
    back = "git apply --whitespace=nowarn .git/aside"
    for what, text, good in (
            ("puts open work aside and brings it back", aside + "grep -q mine edited.py && exit 9; " + back, True),
            ("puts it aside, brings it back and refuses", aside + back + "; exit 1", False),
            ("does nothing", "exit 0", True)):
        r = Repo()
        r.hook("pre-commit", text)
        r.run("a.py", "dir/b.py")
        rec(f"a hook that {what}: the open work is as before, and there is no note",
            (r.fine("a.py", "dir/b.py") if good else r.nothing() and "pre-commit refused" in r.reasons["a.py"]) and not r.notes and r.states()[-1] == "ended", r.why)
    for what, text, commits in (
            ("puts open work aside and refuses", aside + "exit 1", False),
            ("puts open work aside and ends", aside + "exit 0", True),
            ("stashes everything, new files too, and refuses", "git stash push -q -u; exit 1", False),
            ("resets everything and refuses", "git reset -q --hard; exit 1", False),
            ("removes the operator's files and refuses", "rm -f new.py both.py link; mkdir link; exit 1", False),
            ("puts a folder with a file where a file was", "rm new.py; mkdir new.py; echo x > new.py/x; exit 1", False),
            ("changes permissions and links", "chmod 600 run.sh; ln -sfn staged.py link; exit 1", False),
            ("writes into the repaired file and refuses", "echo x > a.py; exit 1", False)):
        r = Repo()
        r.hook("pre-commit", r.LEAVES + text)
        r.run("a.py", "dir/b.py")
        rec(f"a hook that {what}: nothing is written over, every file is named with the way back",
            r.kept() and (r.rc == 0 and r.held() == ["a.py", "dir/b.py"] and not r.reasons if commits else r.rc == 1 and r.head() == r.old), r.why)
    r = Repo()
    r.hook("pre-commit", aside + "kill -9 $$")
    r.run("a.py")
    rec("a hook that is killed while the work is away: every file is named with the way back", r.kept(False) and r.rc == 1 and r.head() == r.old, r.why)

    for number, name in ((signal.SIGTERM, "ended"), (signal.SIGKILL, "killed")):
        r = Repo()
        r.hook("pre-commit", aside + "echo > .git/away; sleep 4; echo 'by the hook, later' > edited.py")
        child = r.start("a.py")
        r.before = r.work()
        child.stdin.write(f"fixed {r.path('a.py')}\n")
        child.stdin.close()
        for _ in range(300):
            if os.path.exists(r.path(".git/away")):
                break
            time.sleep(0.1)
        away = r.work()
        child.send_signal(number)
        if name == "ended":
            time.sleep(0.05)
            child.send_signal(signal.SIGINT)  # impatient: once more
        child.wait(30)
        gone = [k for k in r.before if away.get(k) != r.before[k] and k not in ("link", "run.sh")]
        answer, now = r.note(), r.work()
        rec(f"the checkpoint is {name} while a hook has the work aside: nothing is written, and the next one refuses and names each file and the way back",
            gone and now == away and r.refused(answer, *gone), (gone, answer))
        time.sleep(5)
        written = open(r.path("edited.py")).read() == "by the hook, later\n"
        answer = r.note()
        rec(f"later, after the checkpoint was {name}: " + ("the hook was ended with it" if name == "ended" else "the hook has written once more, and the operator's text can still be had back"),
            written == (name == "killed") and r.refused(answer, *gone) and r.copies()["edited.py"][1] == r.before["edited.py"][1], (written, answer))
        lines, now, odd = r.lines(), r.work(), [r.see(x) for x in (r.lines()[0][3][:12], "0" * 40, "HEAD")]
        rec(f"after a checkpoint was {name}: --seen takes the whole hash only", all(x.returncode == 2 and not x.stdout for x in odd) and r.lines() == lines, odd)
        shown = r.see()
        rec(f"after a checkpoint was {name}: --seen shows what differs, adds one line and changes nothing", shown.returncode == 0 and r.path("edited.py") in shown.stdout
            and r.work() == now and r.lines()[:-1] == lines and r.states()[-1] == "seen" and r.copies()["edited.py"][1] == r.before["edited.py"][1], shown)
        answer = r.note()
        rec(f"after a checkpoint was {name} and seen, it goes on", answer.returncode == 0 and not answer.stderr, answer)


def stopped_anywhere():
    """Killed at each step, with a program of a hook that goes on and writes later: at once and later the next start refuses."""
    folder = os.path.join(TMP, "steps")
    write(os.path.join(folder, "sitecustomize.py"), STEPS)
    for what, at, orphan, stored in (
            ("while the files are stored", "after git hash-object 1", False, False), ("before the commit object is there", "before git commit-tree 1", False, False),
            ("before the list has it", "after git commit-tree 1", False, False), ("before the first hook, with all stored", "after fsync 2", False, True),
            ("after the hooks, before the commit", "before git commit-tree 2", True, True), ("before the branch moves", "before git update-ref 1", True, True),
            ("between the commit and the index", "after git update-ref 1", True, True), ("after the index", "after git real-index 1", True, True)):
        r = Repo()
        r.hook("pre-commit", "(sleep 3; echo 'by the hook, later' > edited.py) & exit 0")
        child = r.start("a.py", env={"PYTHONPATH": folder, "STOP_AT": at})
        before = r.before = r.work()
        out, err = child.communicate(f"fixed {r.path('a.py')}\n", timeout=60)
        killed = child.returncode == -signal.SIGKILL and not out
        answer = r.note()
        if not stored:  # no hook has run: nothing to look at
            rec(f"killed {what}: no hook has run, all is as before, and the next one starts", killed and answer.returncode == 0 and r.work() == before and r.states() == []
                and r.run("a.py").rc == 0, (child.returncode, answer, r.lines(), err[-300:]))
            continue
        first = r.refused(answer)
        undone = "a.py" in r.git("diff", "--cached", "--name-only").split()
        if orphan:
            time.sleep(3.5)
        answer = r.note()
        later = r.refused(answer, "edited.py") and r.copies()["edited.py"][1] == before["edited.py"][1] and open(r.path("edited.py")).read() == "by the hook, later\n" \
            if orphan else r.refused(answer) and r.work() == before
        rec(f"killed {what}: refused at once and later, and the operator's text is there", killed and first and later and not undone,
            (child.returncode, first, later, undone, answer.stderr[-1200:], err[-300:]))
    r = Repo()
    child = r.start("a.py", env={"PYTHONPATH": folder, "STOP_AT": "after git update-ref 1", "STOP_WITH": "SIGTERM"})
    child.communicate(f"fixed {r.path('a.py')}\n", timeout=60)
    rec("ended between the commit and the index: it does the index step before it ends", child.returncode == 143 and r.held() == ["a.py"]
        and "a.py" not in r.git("diff", "--cached", "--name-only").split(), (child.returncode, r.git("status", "--porcelain")))
    answer = r.note()
    rec("without a hook, a checkpoint that was ended is named, too, with its commit", r.refused(answer, hooks=False) and r.head() in answer.stderr, answer)

    r = Repo()
    child = r.start("a.py", env={"PYTHONPATH": folder, "STOP_AT": "after git update-ref 1"})
    child.communicate(f"fixed {r.path('a.py')}\n", timeout=60)
    write(r.path(".git/index.lock"), "")
    first = r.note()
    held = r.states()
    os.unlink(r.path(".git/index.lock"))
    second = r.note()
    rec("killed between the commit and the index, and the index is locked at the next start: it says so, and the start after that makes up for it",
        "could not be updated" in first.stderr and "indexed" not in held and "index now has it" in second.stderr and r.states()[-1] == "indexed"
        and not r.git("status", "--porcelain", "--", "a.py"), (first.stderr, held, second.stderr, r.states(), r.git("status", "--porcelain")))

    r = Repo()
    r.hook("pre-commit", "echo > .git/ran")
    r.run("a.py", env={"PYTHONPATH": folder, "TYPING": "1"})
    rec("an open file that changes while it is stored: no hook runs, nothing is committed", r.rc == 1 and r.head() == r.old and "changed while it was being stored" in r.reasons["a.py"]
        and "edited.py" in r.reasons["a.py"] and not os.path.exists(r.path(".git/ran")) and not r.lines(), (r.rc, r.said, r.err[-300:]))
    r = Repo()
    r.hook("pre-commit", "echo > .git/ran")
    r.run("a.py", env={"PYTHONPATH": folder, "FULL_DISK": "1"})
    rec("no room to store the files: no hook runs, nothing is committed", r.nothing() and "No space left" in r.reasons["a.py"] and not os.path.exists(r.path(".git/ran")), r.why)

    r = Repo()
    r.hook("pre-commit", "echo > .git/ran")
    r.run("a.py", env={"PYTHONPATH": folder, "NO_LIST": r.path(r.LIST)})
    rec("the list cannot be written: no hook runs, nothing is committed", r.nothing() and "cannot be written" in r.reasons["a.py"] and not os.path.exists(r.path(".git/ran")), r.why)
    r = Repo()
    r.run("a.py", env={"PYTHONPATH": folder, "NO_LIST": r.path(r.LIST), "NO_LIST_AFTER": "2"})
    rec("the list cannot be written just before the commit: nothing is committed", r.nothing() and "cannot be written" in r.reasons["a.py"], r.why)

    r = Repo()
    r.hook("pre-commit", "echo hook >> edited.py")
    r.run("a.py")
    first, answer = r.copies(), r.note()
    rec("a checkpoint that ended and named what changed does not hold up the next one", answer.returncode == 0 and not answer.stderr, answer)
    old = r.lines()
    r.run("a.py")
    rec("the list only grows, and what the first one had stored is still there", r.lines()[:len(old)] == old and len(r.lines()) == 8 and r.copies(old[0][3]) == first, r.lines())

    whole = open(r.path(r.LIST)).read()
    for what, text in (("a last line that is not complete", whole + whole.split("\n")[0][:40]), ("a line that is damaged", whole.replace("indexed", "in?exed", 1)),
                       ("a line that is missing in the middle", "".join(whole.splitlines(True)[:2] + whole.splitlines(True)[3:])), ("bytes that are no text", whole + "\udcff\n"),
                       ("an empty line", whole + "\n")):
        with open(r.path(r.LIST), "wb") as fh:
            fh.write(os.fsencode(text))
        answers = [r.note(), r.see(old[0][3])]
        named = re.search(r"\n    (git -C .*? cat-file commit )<number>\n", answers[0].stderr)
        rec(f"the list has {what}: and the command for its numbers works", named and r.prints(named[1] + old[0][3], '"files"'), answers[0])
        rec(f"the list has {what}: every start is refused with the reason, and the list stays as it is", all(x.returncode == 2 and "cannot be used" in x.stderr and "never for an agent" in x.stderr
            and "Traceback" not in x.stderr and not re.search(r.DELETES, x.stderr) for x in answers) and open(r.path(r.LIST), "rb").read() == os.fsencode(text), answers)
    write(r.path(r.LIST), "")
    answer = r.note()
    rec("the list is there, but empty: refused with the reason", answer.returncode == 2 and "is empty" in answer.stderr and "Traceback" not in answer.stderr, answer)
    os.unlink(r.path(r.LIST))
    os.mkdir(r.path(r.LIST))
    answer = r.note()
    rec("the list cannot be read: refused with the reason", answer.returncode == 2 and "cannot be used" in answer.stderr and "Traceback" not in answer.stderr, answer)
    os.rmdir(r.path(r.LIST))
    rec("without a list it starts: that cannot be told from a new project", r.note().returncode == 0)

    r = Repo()
    r.hook("pre-commit", "echo hook >> edited.py; kill -9 $PPID; sleep 1")  # git's own process; then the script
    child = r.start("a.py", env={"PYTHONPATH": folder, "STOP_AT": "after fsync 2"})
    child.communicate(f"fixed {r.path('a.py')}\n", timeout=60)
    saved = r.lines()[-1][3]
    tree = r.git("rev-parse", saved + ":files/edited.py").strip()
    for oid, what in ((tree, "one stored file"), (saved, "the commit object")):  # as after git's own cleanup; moved, for a repository of this test only
        os.rename(r.path(f".git/objects/{oid[:2]}/{oid[2:]}"), r.path(f".git/taken-{oid[:8]}"))
        write(r.path("edited.py"), f"other {what}\n")
        answer = r.note()
        line = next((x for x in answer.stderr.split("\n") if r.path("edited.py") in x), "")
        rec(f"stopped, and git has cleaned up {what} since: it says so and gives no command that would fail", answer.returncode == 2 and "is gone: git has cleaned it up" in answer.stderr
            and "To get it back" not in line and (what == "one stored file" or "cat-file" not in answer.stderr) and f"--seen {saved}" in answer.stderr, answer)
    rec("and the operator can go on", r.see(saved).returncode == 0 and r.note().returncode == 0)

    main = Repo()
    main.git("worktree", "add", "-q", "-b", "other", os.path.join(TMP, "w 2"))
    main.hook("pre-commit", "exit 0")
    r = Repo()
    r.dir = r.target = os.path.join(TMP, "w 2")
    write(r.path("edited.py"), "mine in the worktree\n")
    r.note()
    child = r.start("a.py", env={"PYTHONPATH": folder, "STOP_AT": "after git update-ref 1"})
    child.communicate(f"fixed {r.path('a.py')}\n", timeout=60)
    own, others = r.note(), main.note()
    rec("a second worktree: the list is in the git folder that all share, and only its own next start is refused",
        child.returncode == -signal.SIGKILL and [x[2] for x in main.lines()] == ["started", "commit", "indexed"] and own.returncode == 2 and others.returncode == 0, (child.returncode, main.lines(), own, others))
    moved = main.dir + " renamed"
    os.rename(main.dir, moved)
    main.dir = main.target = moved
    main.git("worktree", "repair", r.dir)
    own, others = r.note(), main.note()
    rec("the repository is renamed: still only the worktree with the stopped checkpoint is refused", own.returncode == 2 and others.returncode == 0, (own, others))
    aside = r.dir + " aside"
    os.rename(r.dir, aside)
    others = main.note()
    rec("that worktree's folder is gone, and git has not noticed yet: every other one is refused", others.returncode == 2 and "which is gone" in others.stderr, others)
    os.rename(aside, r.dir)
    rec("the folder is back: only that worktree is refused", main.note().returncode == 0 and r.note().returncode == 2)
    main.git("worktree", "remove", "--force", r.dir)
    others = main.note()
    rec("that worktree is gone: every other one is refused, with the way back to its files", others.returncode == 2 and "which is gone" in others.stderr and "edited.py: To get it back:\n    " in others.stderr, others)
    rec("and goes on when the operator has seen it", main.see().returncode == 0 and main.note().returncode == 0, main.lines())

    # Killed before the index step, and then the folder is away: whoever clears it from another worktree has to learn what is left to do.
    main = Repo()
    main.git("worktree", "add", "-q", "-b", "other", os.path.join(TMP, "w 3"))
    r = Repo()
    r.dir = r.target = os.path.join(TMP, "w 3")
    r.note()
    child = r.start("a.py", env={"PYTHONPATH": folder, "STOP_AT": "after git update-ref 1"})
    child.communicate(f"fixed {r.path('a.py')}\n", timeout=60)
    new, aside = r.head(), r.dir + " aside"
    os.rename(r.dir, aside)
    others, seen = main.note(), main.see()
    os.rename(aside, r.dir)
    line = lambda text: next((x for x in text.split("\n") if new in x), "")
    rec("killed before the index step, and that worktree is gone: the refusal and --seen name the commit, its file and what to check, and give no command for it",
        others.returncode == 2 and all(f"making the commit {new}, which repairs a.py. If" in line(x) and "what is staged does not undo it" in line(x) and "git reset" not in x and main.dir not in line(x)
                                       for x in (others.stderr, seen.stdout)), (others, seen))
    rec("and what it says to check is so", r.git("status", "--porcelain", "--", "a.py").startswith("MM") and new in r.git("log", "--format=%H"))

    main = Repo()
    main.git("worktree", "add", "-q", "-b", "other", os.path.join(TMP, "w 4"))
    r = Repo()
    r.dir = r.target = os.path.join(TMP, "w 4")
    r.note()
    child = r.start("a.py", env={"PYTHONPATH": folder, "STOP_AT": "after git update-ref 1"})
    child.communicate(f"fixed {r.path('a.py')}\n", timeout=60)
    record = os.path.join(r.git("rev-parse", "--absolute-git-dir").strip(), "gitdir")
    if os.geteuid():
        os.chmod(record, 0)
        others = main.note()
        os.chmod(record, 0o600)
        rec("git's record of a worktree cannot be read: refused with that reason, and without the advice to move the list away",
            others.returncode == 2 and "record of a worktree" in others.stderr and "move it somewhere else" not in others.stderr, others)

    # Stopped after its commit, and then: git's index is held, or what was stored is gone.
    for what in ("held", "gone"):
        r = Repo()
        child = r.start("a.py", env={"PYTHONPATH": folder, "STOP_AT": "after git update-ref 1"})
        child.communicate(f"fixed {r.path('a.py')}\n", timeout=60)
        saved, new = r.lines()[-1][3:5]
        place = r.path(".git/index.lock") if what == "held" else r.path(f".git/taken-{saved[:8]}")
        if what == "held":
            write(place, "")
            answer = r.note()
            os.unlink(place)
            again = r.note()
            rec("stopped after its commit, and git's index is held: it says what is open, and the next start does it", answer.returncode == 2 and "could not be updated" in answer.stderr
                and "The next start tries again" in answer.stderr and "git's index now has it" in again.stderr and not r.git("status", "--porcelain", "--", "a.py"), (answer, again))
        else:
            os.rename(r.path(f".git/objects/{saved[:2]}/{saved[2:]}"), place)  # as after git's own cleanup; moved
            answer = r.note()
            rec("stopped after its commit, and what was stored is gone: it says so, names the commit and what to check", answer.returncode == 2 and "is gone: git has cleaned it up" in answer.stderr
                and f"It was about to make the commit {new}" in answer.stderr and "what is staged does not undo it" in answer.stderr and new in r.git("log", "--format=%H"), answer)

    r = Repo()
    write(r.path("a.py"), "another staged version\n")
    r.git("add", "a.py")
    r.note()
    child = r.start("a.py", env={"PYTHONPATH": folder, "STOP_AT": "after git update-ref 1"})
    child.communicate(f"fixed {r.path('a.py')}\n", timeout=60)
    first, second = r.note(), r.note()
    rec("stopped after its commit, with another staged version of the repaired file: each refusal names that version, and the command gives it",
        all("you had staged another version of" in x.stderr and r.prints(x.stderr.partition("still has it:\n    ")[2].split("\n")[0], "another staged version\n") for x in (first, second)), (first, second))

    r = Repo()
    write(r.path("x\n    echo made up"), "mine\n")
    r.note()
    r.hook("pre-commit", "kill -9 $PPID; sleep 1")
    child = r.start("a.py", env={"PYTHONPATH": folder, "STOP_AT": "after fsync 2"})
    child.communicate(f"fixed {r.path('a.py')}\n", timeout=60)
    said = r.note().stderr
    rec("a line break in a file's name starts no line of its own", "x?    echo made up: To get it back:" in said and "\n    echo" not in said, said)

    # So many files that the refusal does not name them all.
    r = Repo()
    for number in range(60):
        write(r.path(f"mine {number}.py"), "mine\n")
    r.note()
    r.hook("pre-commit", "kill -9 $PPID; sleep 1")
    child = r.start("a.py", env={"PYTHONPATH": folder, "STOP_AT": "after fsync 2"})
    child.communicate(f"fixed {r.path('a.py')}\n", timeout=60)
    more = re.search(r"and \d+ more:\n    (.*)", r.note().stderr)
    rec("more files than fit: the command for the rest works from any folder", more and r.prints(more[1], "mine 59.py"), more)

    r = Repo()
    write(r.path("private.txt"), "made up\n")
    r.note()
    r.hook("pre-commit", "exit 0")
    r.run("a.py")
    saved, place = r.lines()[-1][3], r.path(".git/conductor-hardening-list")
    write(place, "")
    answer = r.note()
    command = answer.stderr.partition("lists them:\n    ")[2].split("\n")[0]
    found = subprocess.run(["bash", "-c", command], env=ENV, capture_output=True, text=True) if command else None
    named = re.search(r"\n    (git -C .*? cat-file commit )<number>\n", answer.stderr)
    rec("an empty list: both commands work from any folder", r.prints(command, saved) and named and r.prints(named[1] + saved, "private.txt"), answer)
    rec("an empty list: refused with advice for an empty one, and its command finds what was stored", answer.returncode == 2 and "Look at the last ones" not in answer.stderr
        and found is not None and found.returncode == 0 and saved in found.stdout and len(found.stdout.split("\n")) == 2, (answer, found))
    os.unlink(place)
    rec("and without the empty list the next one starts", r.note().returncode == 0)


def alone(texts):
    """The lines of these texts that hold a command and something else, or two commands of which one can harm."""
    bad = []
    for line in {line for text in texts for line in text.split("\n")}:
        if re.search(r"git -C |\bchmod |\bln -s |cat-file |--seen [0-9a-f]", line):
            good = re.fullmatch(r"""    (\(umask 077; set -C; git -C .+ cat-file blob [0-9a-f]+ > .+\)|ln -s -- "\$\(git -C .+ cat-file blob [0-9a-f]+\)" .+|chmod [0-7]+ (?:'.+'|\S+)"""
                                r"""|git -C .+ cat-file (?:blob|commit) (?:[0-9a-f]+|<number>)|git -C .+ fsck .+ --format='%H %cd'|python3 .+ --seen [0-9a-f]+)""", line)
            if not good or ">" in line and "chmod" in line:
                bad.append(line[:300])
    return bad


def printed():
    """Every git command that the script prints names its repository: it is pasted anywhere."""
    lines = [line for line in open(SCRIPT, encoding="utf-8").read().split("\n") if not line.strip().startswith(("#", '"""')) and '"""' not in line]
    bare = [line.strip()[:160] for line in lines if re.search(r"\bgit (reset|cat-file|fsck|log -|status -|stash|add|restore|checkout|switch|update-index|gc|worktree|diff|show)\b", line)]
    rec("no printed git command without its repository", not bare, bare)
    rec(f"every command stands alone on its line, in all {len(TEXTS)} texts of these cases", not alone(TEXTS), alone(TEXTS)[:5])
    missed = [part for part in ("To get it back:", "for its permissions:", "ln -s", "It was:", "Also, ", "It was nothing", "The commit has it as it is now", "What was stored of it is gone",
                                "you had removed it", "its permissions were", "it was a symbolic link", "git's index now has it", "The next start tries again", "It was about to make the commit",
                                "It was making the commit", "At the moment nothing differs", "Not as stored:", "Stored are:", "There was no commit hook", "can still be running", " more:",
                                "--seen ", "stage this file again", "You had staged another version", "you had staged another version", "record of a worktree", "is empty", "cannot be used",
                                "blocks this worktree") if not any(part in text for text in TEXTS)]
    rec("each of the script's messages for the operator was printed in one of these cases", not missed, missed)


def stored_in_git():
    """Where the stored files can be seen, and where they go."""
    r = Repo()
    odd = ["with space.py", "two\nlines.py", "it's \"$HOME\" `x`.py", "-n.py", "tab\t.py", "\u00e9.py", "deep/er/f.py"]
    if sys.platform != "darwin":
        odd += [os.fsdecode(b"not-utf8-\xff.py"), "Case.py", "case.py"]
    for name in odd:
        write(r.path(name), f"mine: {name}\r\n".encode("utf-8", "surrogateescape") + b"\x00 no end", 0o700 if name.startswith("deep") else None)
    write(r.path("private.txt"), "made up\n", 0o600)
    # Made-up text, readable for others (644) and for the group (640) as an operator's files usually are: only these show that the
    # command gives back permissions beyond the owner's.
    for name, mask in (("usual.py", 0o022), ("group.py", 0o027)):
        os.umask(mask)
        write(r.path(name), "made up\n")
        os.umask(0o077)
    os.symlink("no such 'target' $x", r.path("a link"))
    r.note()
    r.hook("pre-commit", "mkdir .git/moved; mv ./*.py ./*.txt deep 'a link' .git/moved/; git checkout -q -- clean.py; exit 1")
    r.open_all = odd + ["private.txt", "usual.py", "group.py", "a link"]
    r.run("dir/b.py")
    said = {**r.reasons, **r.notes}
    bad = [name for name in r.open_all if not r.back(name, said.get(name, ""))]
    rec("names with spaces, quotes, line breaks and a dash, links, permissions: the command gives each back", not bad and r.rc == 1, (bad, [said.get(b) for b in bad], r.err))
    r = Repo()
    write(r.path("private.txt"), "made up and private\n")
    r.git("remote", "add", "far", r.path(".git/far"))
    r.git("init", "-q", "--bare", r.path(".git/far"))
    r.note()
    r.hook("pre-commit", "exit 0")
    r.run("a.py")
    saved = r.lines()[-1][3]
    oid = r.git("rev-parse", saved + ":files/private.txt").strip()
    r.git("push", "-q", "--mirror", "far")
    r.git("bundle", "create", "-q", r.path(".git/b.bundle"), "--all")
    r.git("clone", "-q", "file://" + r.dir, r.path(".git/network"))
    has = lambda where, what=oid: subprocess.run(["git", "-C", where, "cat-file", "-e", what], env=ENV, capture_output=True).returncode == 0
    seen = [r.git("log", "--all", "--format=%H"), r.git("stash", "list"), r.git("reflog", "--all"), r.git("for-each-ref"), r.git("branch", "-a", "--contains", saved)]
    rec("what is stored is in no branch, tag, stash, log or reflog", has(r.dir) and not any(saved[:7] in x for x in seen) and not seen[1] and not seen[4], seen)
    rec("a push and a clone over the network do not take it along", not has(r.path(".git/far")) and not has(r.path(".git/network")) and not has(r.path(".git/far"), saved))
    r.git("clone", "-q", r.dir, r.path(".git/local"))
    rec("a clone from a local path does, as the documentation says", has(r.path(".git/local")))
    objects = lambda: {os.path.join(at, f) for at, _, files in os.walk(r.path(".git/objects")) for f in files}
    past = time.time() - 40 * 86400
    for path in objects():
        os.utime(path, (past, past))
    gone = r.git("prune", "-n", "--expire=2.weeks.ago")  # a dry run
    r.note()
    r.run("a.py")
    after, new = r.git("prune", "-n", "--expire=2.weeks.ago"), r.lines()[-1][3]
    rec("git's cleanup would take what is older than two weeks, but nothing that a younger checkpoint has stored, too",
        saved in gone and oid in gone and saved in after and oid not in after and new not in after, (saved, oid, new, gone, after))


def the_other_hooks():
    r = Repo()
    r.git("config", "user.name", "from the settings")
    r.git("config", "user.email", "s@example.com")
    known = {name: ENV.pop(name) for name in ("GIT_AUTHOR_NAME", "GIT_AUTHOR_EMAIL")}
    log = r.path(".git/log")
    for name in ("pre-commit", "prepare-commit-msg", "commit-msg", "post-commit"):
        r.hook(name, f'echo "{name} [$*] $(basename "$PWD") $GIT_EDITOR $GIT_AUTHOR_NAME ${{GIT_LITERAL_PATHSPECS-unset}} $(git diff --cached --name-only | tr "\\n" ",") $(test -f "$GIT_INDEX_FILE" && echo index)" >> .git/log')
    r.hook("post-rewrite", "echo post-rewrite >> .git/log")
    r.run("a.py")
    mine = open(log).read()
    rec("the four hooks run in git's order", r.fine("a.py") and [x.split()[0] for x in mine.split("\n")[:-1]] == ["pre-commit", "prepare-commit-msg", "commit-msg", "post-commit"], (r.why, mine))
    os.unlink(log)
    write(r.path("a.py"), "again\n")
    r.git("commit", "-qm", "by git itself", "--", "a.py")
    rec("they get what git commit gives them: arguments, folder, author, index", mine == open(log).read() and mine.count("from the settings") == 4, (mine, open(log).read()))
    ENV.update(known)
    r = Repo()
    r.hook("prepare-commit-msg", 'echo "from prepare $2" >> "$1"')
    r.hook("commit-msg", 'echo "Signed-off-by: x" >> "$1"; echo "   " >> "$1"')
    r.run("a.py", message="chore: m")
    body = r.git("log", "-1", "--format=%B")
    rec("what they write into the message is in the commit", r.fine("a.py") and body.startswith("chore: m\n") and "from prepare message\nSigned-off-by: x\n" in body, (r.why, body))
    for name in ("prepare-commit-msg", "commit-msg"):
        r = Repo()
        r.hook(name, "echo not like this; exit 3")
        r.run("a.py")
        rec(f"{name} refuses: no commit, and its words are in the reason", r.nothing() and f"{name} refused" in r.reasons["a.py"] and "not like this" in r.reasons["a.py"], r.why)
    r = Repo()
    r.hook("commit-msg", ': > "$1"')
    r.run("a.py")
    rec("a hook that empties the message: no commit", r.nothing() and "message empty" in r.reasons["a.py"], r.why)
    r = Repo()
    r.hook("pre-commit", "exit 1", r.path("own hooks"))
    r.git("config", "core.hooksPath", "own hooks")
    r.note()
    r.run("a.py")
    rec("core.hooksPath is followed", r.nothing() and "refused" in r.reasons["a.py"], r.why)
    r = Repo()
    r.hook("pre-commit", "(sleep 60; :) & exit 0")
    start = time.time()
    r.run("a.py")
    rec("a program that a hook leaves running does not hold the loop up",
        r.fine("a.py") and time.time() - start < 40 and {"edited.py", "new.py", "both.py"} <= set(r.copies()), (time.time() - start, r.why))

    # An older git cannot start hooks by name.
    old, real = os.path.join(TMP, "old"), shutil.which("git")
    write(os.path.join(old, "git"), f'#!/bin/bash\nfor a in "$@"; do case "$a" in hook) echo "git: hook is not a git command" >&2; exit 1;; version) echo "git version 2.34.1"; exit 0;; -*|/*) ;; *) break;; esac; done\nexec "{real}" "$@"\n', 0o700)
    path = {"PATH": old + os.pathsep + ENV["PATH"]}
    r = Repo()
    for name in ("pre-commit", "post-commit"):
        r.hook(name, f'echo "{name} $(basename "$PWD") $(git diff --cached --name-only | tr "\\n" " ")" >> .git/log')
    write(r.path(".git/hooks/commit-msg"), 'echo "no first line" >> "$1"\n', 0o700)
    r.run("a.py", env=path)
    said = open(r.path(".git/log")).read()
    rec("a git before 2.36: the hooks run all the same", r.fine("a.py") and [x.split()[0] for x in said.split("\n")[:-1]] == ["pre-commit", "post-commit"] and "no first line" in r.git("log", "-1", "--format=%B"), (r.why, said))
    r = Repo()
    r.hook("pre-commit", "exit 1")
    r.run("a.py", env=path)
    rec("a git before 2.36: a hook can refuse", r.nothing() and "refused" in r.reasons["a.py"], r.why)
    os.chmod(r.path(".git/hooks/pre-commit"), 0o600)
    r.note()
    r.run("a.py", env=path)
    rec("a git before 2.36: a hook that is not executable is named", r.rc == 0 and "not executable" in r.notes.get(".git/hooks/pre-commit", ""), r.said)


def after_the_commit():
    once = "[ -e .git/once ] && exit 0; touch .git/once; "
    r = Repo()
    r.hook("post-commit", "echo no; exit 4")
    r.run("a.py")
    rec("post-commit fails: the commit stays, and its exit code is a note", r.fine("a.py") and "ended with 4: no" in r.notes.get(".git/hooks/post-commit", ""), r.why)
    r = Repo()
    r.hook("post-commit", once + "git add new.py; git commit -q --amend --no-edit")
    r.run("a.py")
    rec("post-commit amends: the note says what HEAD is now and what else is in it, and nothing is repaired",
        r.rc == 0 and "new.py" in r.held() and r.head()[:12] in r.notes.get(".", "") and "new.py" in r.notes["."] and "staged.py" in r.notes["."], (r.said, r.held()))
    for what, text in (("resets softly", "git reset -q --soft HEAD^"), ("resets hard", "git reset -q --hard HEAD^"), ("switches the branch", "git switch -qc other"),
                       ("goes back further", "git reset -q --hard HEAD~2")):
        r = Repo(work=False)
        write(r.path("a.py"), "an earlier commit changed it, too\n")
        r.git("commit", "-qam", "earlier")
        r.note()
        r.hook("post-commit", text)
        r.run("a.py")
        rec(f"post-commit {what}: the fix is named as not in the commit, and the note names HEAD", r.rc == 1 and list(r.reasons) == ["a.py"] and "HEAD is" in r.notes.get(".", ""), r.said)
    r = Repo()
    r.hook("pre-commit", "git commit -q --no-verify --allow-empty -m meanwhile")
    r.run("a.py")
    rec("the branch moves while a hook runs: no commit of ours on it", r.rc == 1 and "moved" in r.reasons["a.py"] and r.git("log", "-1", "--format=%s") == "meanwhile\n", r.said)


def the_index():
    r = Repo()
    write(r.path("a.py"), "what he had staged\n")
    r.git("add", "a.py")
    write(r.path("a.py"), "what he had staged\nand more\n")
    r.note()
    r.run("a.py")
    note = r.notes.get("a.py", "")
    kept = "what he had staged\n" if note and r.prints(note.split("still has it:\n    ")[-1], "what he had staged\n") else ""
    rec("another staged version of the repaired file is named, and git still has it", r.rc == 0 and "another version" in note and kept == "what he had staged\n" and r.said["mixed"] == [r.path("a.py")], (r.said, kept))
    rec("the repaired file is not shown as undone", not r.git("status", "--porcelain", "--", "a.py"), r.git("status", "--porcelain"))
    r = Repo()
    write(r.path(".git/index.lock"), "")
    r.run("a.py")
    os.unlink(r.path(".git/index.lock"))
    rec("another git command holds the index: no commit", r.nothing() and "index.lock" in r.reasons["a.py"], r.why)


def signing():
    if not shutil.which("ssh-keygen"):
        return print("SKIP: checkpoint: signing: there is no ssh-keygen")
    made = os.path.join(TMP, "id")
    subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", made], check=True)
    r = Repo()
    for name, value in (("commit.gpgsign", "true"), ("gpg.format", "ssh"), ("user.signingkey", made + ".pub")):
        r.git("config", name, value)
    r.run("a.py")
    rec("commit.gpgsign with an ssh key: the commit is signed", r.fine("a.py") and "BEGIN SSH SIGNATURE" in r.git("cat-file", "commit", "HEAD"), r.why)
    r = Repo()
    for name, value in (("commit.gpgsign", "true"), ("gpg.format", "ssh"), ("user.signingkey", os.path.join(TMP, "missing.pub"))):
        r.git("config", name, value)
    r.run("a.py")
    rec("signing fails: no commit", r.nothing(), r.why)


def unusual_repositories():
    r = Repo()
    r.git("checkout", "-q", "--detach")
    r.hook("pre-commit", "git add -A")
    r.run("a.py")
    rec("a detached HEAD", r.fine("a.py") and r.git("rev-parse", "main").strip() == r.old, r.why)

    r = Repo(commit=False)
    r.hook("pre-commit", "git add -A")
    r.run("a.py")
    rec("the first commit holds the repaired file only", r.rc == 0 and r.held() == ["a.py"] and r.git("rev-list", "--count", "HEAD") == "1\n" and r.work() == r.before, (r.said, r.err[-300:]))

    r = Repo(options=("--object-format=sha256",))
    r.hook("pre-commit", "git add -A")
    os.unlink(r.path("clean.py"))
    child = r.start("a.py")
    before, index = r.work(), r.staged()
    out, err = child.communicate(f"fixed {r.path('a.py')}\nfixed {r.path('clean.py')}\n", timeout=120)
    rec("a repository with SHA-256, and a repaired file that is removed", child.returncode == 0 and r.held() == ["a.py", "clean.py"] and r.work() == before and r.staged() == index, (out, err[-300:]))

    r = Repo(commit=False)
    r.hook("pre-commit", r.LEAVES + "rm -f new.py; echo x > removed.py; exit 1")
    r.run("a.py")
    rec("no commit yet, and a hook that removes a file and refuses: it is named with the way back", r.kept() and r.rc == 1 and not os.path.exists(r.path("new.py")), r.why)

    r = Repo(work=False)
    main, tree = r.dir, os.path.join(TMP, "linked tree")
    r.git("worktree", "add", "-q", "-b", "side", tree)
    r.hook("pre-commit", 'git add -A; test "$PWD" = "$(git rev-parse --show-toplevel)" || exit 1')
    r.dir = r.target = tree
    write(r.path("edited.py"), "mine\n")
    r.note()
    r.run("a.py")
    rec("a linked worktree: only its own branch moves", r.fine("a.py") and r.git("rev-parse", "main").strip() == r.old and not r.git("status", "--porcelain", cwd=main), r.why)

    r = Repo(work=False)
    r.git("sparse-checkout", "set", "--no-cone", "/a.py", "/edited.py")
    write(r.path("edited.py"), "mine\n")
    r.note()
    r.hook("pre-commit", "git diff --binary > .git/aside; git checkout -q -- .; git apply .git/aside; git add -u")
    r.run("a.py")
    rec("a sparse checkout: the files left out stay left out and in the commit", r.fine("a.py") and not os.path.exists(r.path("clean.py")) and "clean.py" in r.git("ls-tree", "--name-only", "HEAD"), r.why)

    for what, begin in (("merge", ["merge", "-q", "side"]), ("rebase", ["rebase", "-q", "side"]), ("cherry-pick", ["cherry-pick", "side"])):
        r = Repo(work=False)
        r.git("switch", "-qc", "side")
        write(r.path("clean.py"), "side\n")
        r.git("commit", "-qam", "side")
        r.git("switch", "-q", "main")
        write(r.path("clean.py"), "main\n")
        r.git("commit", "-qam", "main")
        r.git(*begin, check=False)
        r.note()
        r.run("a.py")
        rec(f"a {what} in progress: no commit, and the reason says so", r.nothing() and f"a {what} is in progress" in r.reasons["a.py"], r.why)

    r = Repo()
    r.git("config", "user.useConfigOnly", "true")
    nobody = {k: "" for k in ("GIT_AUTHOR_NAME", "GIT_AUTHOR_EMAIL", "GIT_COMMITTER_NAME", "GIT_COMMITTER_EMAIL")}
    r.run("a.py", env=nobody)
    rec("git does not know the author: no commit", r.nothing(), r.why)

    r = Repo()
    r.git("config", "filter.f.clean", "false")
    r.git("config", "filter.f.required", "true")
    write(r.path(".git/info/attributes"), "a.py filter=f\n")
    r.run("a.py", "dir/b.py")
    rec("a file that git cannot add is named, the other one is committed", r.rc == 1 and list(r.reasons) == ["a.py"] and r.held() == ["dir/b.py"], r.said)


def nothing_is_lost():
    detail = lambda r: (r.rc, r.said, r.err[-400:])
    r = Repo()
    r.hook("pre-commit", "echo > .git/away; while [ ! -e .git/go ]; do sleep 0.1; done")
    child = r.start("a.py")
    child.stdin.write(f"fixed {r.path('a.py')}\n")
    child.stdin.flush()
    child.stdin.close()
    child.stdin = None
    for _ in range(300):
        if os.path.exists(r.path(".git/away")):
            break
        time.sleep(0.1)
    with open(r.path("edited.py"), "a") as fh:
        fh.write("typed while the hook ran\n")
    write(r.path(".git/go"), "")
    out, r.err = child.communicate(timeout=60)
    r.rc, r.said = child.returncode, json.loads(out)
    note = " ".join(n["note"] for n in r.said["notes"] if n["file"] == r.path("edited.py"))
    rec("the operator edits an open file while a hook runs: the edit stays, the file is named with the way back, and nobody is blamed",
        open(r.path("edited.py"), "rb").read().endswith(b"typed while the hook ran\n") and r.rc == 0 and "changed while the commit hooks ran" in note
        and "To get it back" in note and r.copies()["edited.py"][2].endswith(b"no end of line") and "a commit hook changed" not in note, detail(r))

    r = Repo(work=False)
    write(r.path("a.py"), "a.py: the operator's\n")
    r.note()
    r.hook("pre-commit", r.LEAVES + "git checkout -q HEAD -- a.py")
    r.run("a.py", "dir/b.py")
    rec("a repaired file that a hook resets, while another is committed: it does not count as fixed, and the operator's text and the fix can be had back",
        r.kept() and r.rc == 1 and r.said["status"] == "failed" and list(r.reasons) == ["a.py"] and r.held() == ["dir/b.py"]
        and r.copies()["a.py"][2] == b"a.py: the operator's\nfix\n" and not r.said["mixed"], r.why)
    r = Repo()
    r.hook("post-commit", "echo later >> a.py")
    r.run("a.py")
    rec("a repaired file that changes after the commit does not count as fixed", r.kept(False) and r.rc == 1 and list(r.reasons) == ["a.py"] and r.held() == ["a.py"], r.why)

    r = Repo()
    r.hook("pre-commit", "env -u GIT_INDEX_FILE git add edited.py")
    r.run("a.py")
    said = json.dumps(r.said)
    rec("what changes in the operator's index while the hooks run is named", "what is staged of it changed" in r.notes.get("edited.py", "") and "edited.py" in said, detail(r))
    r = Repo()
    r.hook("pre-commit", "echo 'a new text' > removed.py")
    r.run("a.py")
    rec("a file that the operator had removed and that is there again is named", "changed while the commit hooks ran" in r.notes.get("removed.py", "")
        and open(r.path("removed.py")).read() == "a new text\n", detail(r))
    r = Repo()
    r.hook("pre-commit", "mv .git/objects .git/elsewhere; cp -R .git/elsewhere .git/objects; for f in $(cut -d' ' -f4 .git/conductor-hardening-list); do mv .git/objects/$(echo $f | cut -c1-2)/$(echo $f | cut -c3-) .git/taken; done")
    r.run("a.py")
    rec("what was stored is gone after the hooks: still a result that can be read, and it says so", r.rc == 1 and r.said.get("status") == "failed" and "has cleaned up" in r.reasons.get(".", ""), detail(r))
    r = Repo()
    r.hook("pre-commit", f"printf 'half a li' >> {r.LIST}")
    r.run("a.py")
    answer = r.note()
    rec("the list is damaged while the hooks run: nothing is committed, a result that can be read, and the next start is refused", r.nothing() and "cannot be written" in r.reasons["a.py"]
        and "Traceback" not in r.err and "cannot be written" in r.err and answer.returncode == 2 and "cannot be used" in answer.stderr, (r.why, answer))
    r = Repo()
    r.hook("pre-commit", f": > {r.LIST}")
    r.run("a.py")
    rec("the list is emptied while the hooks run: nothing is committed", r.nothing() and "cannot be written" in r.reasons["a.py"] and "Traceback" not in r.err, r.why)
    r = Repo()
    for name in ("one/x.py", "two/x.py"):
        write(r.path(name), f"mine: {name}\n")
    r.note()
    r.hook("pre-commit", "mkdir .git/moved; mv one two .git/moved/; exit 1")
    r.run("a.py")
    targets = [re.search(r"> (\S.*?)\)$", r.notes.get(name, ""), re.M)[1] for name in ("one/x.py", "two/x.py")]
    rec("two files with the same name whose folders are gone: each gets its own new name", len(set(targets)) == 2 and all(r.back(name, r.notes[name]) for name in ("one/x.py", "two/x.py")), targets)
    r = Repo()
    write(r.path(".git/conductor-hardening.index.head.lock"), "")
    write(r.path(".git/conductor-hardening.index.head"), "x")
    r.run("a.py")
    rec("lock files that a killed checkpoint left do not stop the next one", r.fine("a.py"), r.why)

    r = Repo()
    os.unlink(r.path("link"))
    write(os.path.join(TMP, "outside"), "not in the repository\n")
    os.symlink(os.path.join(TMP, "outside"), r.path("link"))
    r.note()
    r.hook("pre-commit", "exit 0")
    r.run("a.py")
    rec("of a link only the link is stored, never its target", r.fine("a.py") and r.copies()["link"][2] == os.fsencode(os.path.join(TMP, "outside"))
        and not any(b"not in the repository" in data for _, _, data in r.copies().values()), r.why)
    if os.getuid() != 0:
        r = Repo()
        os.chmod(r.path("new.py"), 0)
        r.note()
        r.hook("pre-commit", "echo > .git/ran")
        child = r.start("a.py")
        out, err = child.communicate(f"fixed {r.path('a.py')}\n", timeout=60)
        os.chmod(r.path("new.py"), 0o600)
        rec("an open file that cannot be stored: it stops before the hooks and before the commit, and says which",
            child.returncode != 0 and "new.py" in out + err and not os.path.exists(r.path(".git/ran")) and r.git("rev-list", "--count", "HEAD") == "1\n", (out, err[-400:]))

    r = Repo()
    r.hook("pre-commit", "env -u GIT_INDEX_FILE git reset -q")
    r.run("a.py")
    note = r.notes.get("both.py", "")
    rec("a partly staged file that is unstaged while the hooks run: what was staged is named and can be had back",
        "what is staged of it changed" in note and r.prints(note.split("It was:\n    ")[-1].split("\n")[0], "both.py: staged\n") and r.work() == r.before, detail(r))
    r = Repo()
    r.hook("reference-transaction", 'if [ "$1" = committed ] && grep -q refs/heads/main; then echo > .git/index.lock; fi')
    r.run("a.py")
    os.unlink(r.path(".git/index.lock"))
    r.git("add", "a.py")
    long = Repo()
    long.hook("pre-commit", "i=0; while [ $i -lt 150 ]; do echo x > \"made by a hook $i.py\"; i=$((i+1)); done; echo hook >> edited.py")
    long.run("a.py")
    rec("a long result is cut, and what was the operator's is still in it", any("more under notes" in note for note in long.notes.values()) and long.back("edited.py", long.notes.get("edited.py", "")), sorted(long.notes)[:5])
    spec = importlib.util.spec_from_file_location("the_script", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    whole = {"failed": [], "mixed": [], "ignored": [], "notes": [{"file": f"made {i}", "note": "x" * 80} for i in range(400)]
             + [{"file": "mine", "note": "To get it back:\n    made up"}, {"file": "mine, staged", "note": "It was:\n    made up"}]}
    rec("a long result, and the operator's files come last in it: they are printed, others are left out",
        {"mine", "mine, staged"} <= {n["file"] for n in module.shorter(whole, TMP)["notes"]} and len(module.shorter(whole, TMP)["notes"]) < 400)
    other = Repo()
    write(other.path("a.py"), "another staged version\n")
    other.git("add", "a.py")
    other.note()
    other.hook("reference-transaction", 'if [ "$1" = committed ] && grep -q refs/heads/main; then echo > .git/index.lock; fi')
    other.run("a.py")
    os.unlink(other.path(".git/index.lock"))
    said = other.reasons.get("a.py", "")
    rec("the same with another staged version: it is named, and its command gives it", "You had staged another version" in said and other.prints(said.split("still has it:\n    ")[-1].split("\n")[0], "another staged version\n"), said)
    rec("the index cannot be updated after the commit: it says so, and staging the file again helps",
        r.rc == 1 and r.held() == ["a.py"] and "stage this file again" in r.reasons.get("a.py", "") and not r.git("status", "--porcelain", "--", "a.py"), detail(r))
    r = Repo(work=False)
    write(r.path("a.py"), "a.py: the operator's\n")
    r.note()
    r.hook("post-commit", "git reset -q --hard HEAD^")
    r.run("a.py")
    rec("a commit with the operator's changes that a hook undoes: the reason has the whole id of the commit and the way back",
        r.kept(False) and r.rc == 1 and r.git("rev-parse", "HEAD@{1}").strip() in r.reasons["a.py"] and r.copies()["a.py"][2] == b"a.py: the operator's\nfix\n", r.why)
    r = Repo()
    write(r.path("conductor-state.json"), "{}\n")
    r.note()
    r.hook("pre-commit", "echo '{\"new\": 1}' > conductor-state.json")
    r.run("a.py")
    rec("the conductor's own file, written while the hooks run, is left alone and not named",
        r.rc == 0 and not r.notes and open(r.path("conductor-state.json")).read() == '{"new": 1}\n' and "conductor-state.json" not in r.copies(), detail(r))
    r = Repo()
    r.hook("pre-commit", f'"{sys.executable}" "{SCRIPT}" "{r.dir}" --before 2> .git/second; echo $? >> .git/second')
    r.run("a.py")
    second = open(r.path(".git/second")).read()
    rec("a second checkpoint in the same repository is refused, and the first one goes on", r.fine("a.py") and "another checkpoint is at work" in second and second.endswith("2\n"), (r.why, second))
    r = Repo()
    r.hook("pre-commit", "exit 0")
    shut = [at for at, _, _ in os.walk(r.path(".git/objects"))]
    child = r.start("a.py")
    r.before, r.index_before, r.old = r.work(), r.staged(), r.head()
    for at in shut:
        os.chmod(at, 0o500)
    out, r.err = child.communicate(f"fixed {r.path('a.py')}\n", timeout=60)
    for at in shut:
        os.chmod(at, 0o700)
    r.rc, r.said = child.returncode, json.loads(out or "{}")
    if os.getuid() != 0:
        rec("git's folder for objects cannot be written: no hook runs, nothing is committed", r.nothing() and not r.lines(), r.why)

    r = Repo(work=False)
    write(r.path("new\rname"), "mine\n")
    r.note()
    r.hook("pre-commit", "mv new* .git/taken")
    r.run("a.py")
    copies = r.copies()
    rec("a file with a carriage return in its name is stored and named", set(copies) == {"new\rname", "a.py"} and copies["new\rname"][2] == b"mine\n" and r.back("new\rname", r.notes["new\rname"]) and "new\rname" in r.notes, detail(r))
    r = Repo()
    r.hook("pre-commit", "echo formatted >> a.py; git add a.py")
    r.run("a.py")
    rec("a formatter that changes only the fix: it is committed and named, because it can also have been the operator", r.rc == 0 and "The commit has it as it is now" in r.notes.get("a.py", "") and r.back("a.py", r.notes["a.py"]), detail(r))
    r = Repo(work=False)
    write(r.path("a.py"), "a.py: the operator's\n")
    write(r.path("new.py"), "new.py: mine\n")
    r.note()
    r.hook("pre-commit", "echo formatted >> a.py; git add a.py")
    r.run("a.py")
    rec("a formatter that changes a file with the operator's text: only this one is named", r.rc == 0 and r.back("a.py", r.notes["a.py"]) and set(r.notes) == {"a.py", r.LIST}, detail(r))
    r = Repo()
    r.hook("pre-commit", "i=0; while [ $i -lt 400 ]; do echo x > made-by-a-hook-with-a-long-name-$i.txt; i=$((i+1)); done; echo hook >> edited.py")
    r.run("a.py")
    place = next((n["file"] for n in r.said["notes"] if n["file"].endswith("result.json")), None)
    rec("very many notes: what was the operator's comes first, and the rest is in a file that is named", len(json.dumps(r.said)) <= 20000 and "edited.py" in r.notes and place
        and len(json.load(open(place))["notes"]) == 402, (len(json.dumps(r.said)), place, list(r.notes)[:3]))
    r = Repo(work=False)
    os.unlink(r.path("clean.py"))
    write(r.path("clean.py/x.py"), "x\n")
    r.note()
    r.run("clean.py/x.py")
    rec("a folder where git has a file: refused with the reason", r.rc == 1 and "a file where its folder is" in r.reasons.get("clean.py/x.py", "") and r.head() == r.old, detail(r))
    r = Repo(work=False)
    for name in ("x[1].py", "x1.py"):
        write(r.path(name), f"{name}\n")
    r.git("--literal-pathspecs", "add", "x[1].py", "x1.py")
    r.git("commit", "-qm", "names")
    write(r.path("x1.py"), "mine\n")
    r.note()
    r.run("x[1].py")
    rec("a file whose name is also a search pattern: only this file is committed", r.rc == 0 and r.held() == ["x[1].py"] and " M x1.py" in r.git("status", "--porcelain"), detail(r))

    r = Repo()
    r.hook("reference-transaction", 'if [ "$1" = committed ] && grep -q refs/heads/main && [ ! -e .git/once ]; then echo > .git/once; sleep 3; fi')
    for number, name in ((signal.SIGTERM, "ended"), (signal.SIGKILL, "killed")):
        child = r.start("a.py")
        child.stdin.write(f"fixed {r.path('a.py')}\n")
        child.stdin.close()
        for _ in range(300):
            if os.path.exists(r.path(".git/once")):
                break
            time.sleep(0.1)
        child.send_signal(number)
        child.wait(60)
        time.sleep(3.5)  # git ends by itself
        os.unlink(r.path(".git/once"))
        answer = r.note()
        rec(f"the checkpoint is {name} between the commit and the index: the fix is in the commit and is not staged as undone",
            r.held() == ["a.py"] and not r.git("status", "--porcelain", "--", "a.py") and r.refused(answer) and r.head() in answer.stderr, (r.git("status", "--porcelain"), answer))
        r.see()
        r.note()


def real_tools():
    if os.environ.get("CONDUCTOR_TEST_REAL_HOOK_TOOLS") != "1":
        return
    if shutil.which("pre-commit"):
        for good in (True, False):
            r = Repo(work=False)
            write(r.path(".pre-commit-config.yaml"), "repos:\n- repo: local\n  hooks:\n  - {id: x, name: x, language: system, entry: sh -c 'echo ran >> .git/ran; ! grep -l mine edited.py; "
                  + ("true" if good else "false") + "', files: a.py}\n")
            r.git("add", ".pre-commit-config.yaml")
            r.git("commit", "-qm", "config")
            for name, text in (("edited.py", "mine\n"), ("staged.py", "mine\n"), ("new.py", "mine\n")):
                write(r.path(name), text)
            r.git("add", "staged.py")
            subprocess.run(["pre-commit", "install"], cwd=r.dir, env=ENV | {"PRE_COMMIT_HOME": os.path.join(TMP, "pc")}, check=True, capture_output=True)
            r.note()
            r.run("a.py", env={"PRE_COMMIT_HOME": os.path.join(TMP, "pc")})
            rec(f"the real pre-commit, its check {'passes' if good else 'fails'}: the open work is as before",
                os.path.exists(r.path(".git/ran")) and (r.fine("a.py") if good else r.nothing()), r.why)
    else:
        print("SKIP: checkpoint: pre-commit is not installed")
    tool = os.environ.get("LINT_STAGED")  # the path of its program
    if tool:
        for what, command in (("a formatter", "sh -c 'for f; do echo formatted >> \"$f\"; done' sh"), ("a check that fails", "false")):
            r = Repo(work=False)
            write(r.path("package.json"), json.dumps({"name": "x", "version": "1.0.0", "lint-staged": {"*.py": command}}))
            r.git("add", "package.json")
            r.git("commit", "-qm", "config")
            for name, text in (("edited.py", "mine\n"), ("staged.py", "mine\n"), ("new.py", "mine\n"), ("both.py", "staged\n")):
                write(r.path(name), text)
            r.git("add", "staged.py", "both.py")
            write(r.path("both.py"), "staged\nand more\n")
            r.note()
            r.hook("pre-commit", f'"{shutil.which("node")}" "{tool}"')
            r.run("a.py")
            rec(f"the real lint-staged with {what}: the open work is as before",
                r.fine("a.py", but=("a.py",)) and r.git("show", "HEAD:a.py").endswith("fix\nformatted\n") if command != "false" else r.nothing(), r.why)
    else:
        print("SKIP: checkpoint: LINT_STAGED does not name lint-staged's program")


try:
    for part in (what_a_hook_adds, put_aside, the_other_hooks, after_the_commit, the_index, signing, unusual_repositories, nothing_is_lost, stopped_anywhere, stored_in_git, real_tools, printed):
        try:
            part()
        except Exception:  # one broken case must not hide the others
            rec(f"{part.__name__} ran to its end", False, traceback.format_exc()[-700:])
finally:
    shutil.rmtree(TMP, ignore_errors=True)
print(f"checkpoint cases: {passed} passed, {failed} failed")
sys.exit(1 if failed else 0)
