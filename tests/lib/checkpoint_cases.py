#!/usr/bin/env python3
"""checkpoint_cases.py <plugin>: scripts/hardening-checkpoint.py with commit hooks and in unusual repositories.

Started by tests/test-hardening-loop.sh. Every case makes its own repository; all content is made up. With
CONDUCTOR_TEST_REAL_HOOK_TOOLS=1 the real pre-commit and lint-staged run as well, when they are installed.
"""
import hashlib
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
            os.chmod(self.path("run.sh"), 0o755)
            os.unlink(self.path("link"))
            os.symlink("edited.py", self.path("link"))
        self.note()

    def path(self, name):
        return os.path.join(self.dir, name)

    def git(self, *args, check=True, **kw):
        return subprocess.run(["git", "-C", kw.pop("cwd", self.dir), *args], check=check, capture_output=True, text=True, env=ENV, **kw).stdout

    def note(self):
        return subprocess.run([sys.executable, SCRIPT, self.target, "--before"], capture_output=True, text=True, env=ENV)

    def hook(self, name, text, folder=None):
        write(os.path.join(folder or self.path(".git/hooks"), name), text if text.startswith("#!") else "#!/bin/sh\n" + text + "\n", 0o755)

    def work(self, top=None):
        """Everything in the working folder: text, permissions, links."""
        found, top = {}, top or self.dir
        for folder, folders, files in os.walk(top):
            folders[:] = [f for f in folders if f != ".git"]
            for name in files + [f for f in folders if os.path.islink(os.path.join(folder, f))]:
                path = os.path.join(folder, name)
                info = os.lstat(path)
                text = os.readlink(path) if stat.S_ISLNK(info.st_mode) else hashlib.sha256(open(path, "rb").read()).hexdigest()
                found[os.path.relpath(path, top)] = (oct(info.st_mode), text)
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


    SAVED = ".git/conductor-hardening-saved"
    LEAVES = "trap 'mkdir .git/after; tar cf - --exclude ./.git . | tar xpf - -C .git/after' EXIT\n"  # first in a hook: how it leaves the folder

    def copies(self):
        """{file: (permissions, text or the link's target)} of all that was saved and is still there."""
        found = {}
        for folder in sorted(os.listdir(self.path(self.SAVED))) if os.path.isdir(self.path(self.SAVED)) else ():
            folder = self.path(os.path.join(self.SAVED, folder))
            if not os.path.isfile(os.path.join(folder, "files.json")):
                continue
            with open(os.path.join(folder, "files.json"), encoding="utf-8") as fh:
                for path, then in json.load(fh)["files"].items():
                    if then["copy"] and os.path.lexists(os.path.join(folder, then["copy"])):
                        copy = os.path.join(folder, then["copy"])
                        text = os.readlink(copy) if os.path.islink(copy) else hashlib.sha256(open(copy, "rb").read()).hexdigest()
                        found[os.path.relpath(path, self.dir)] = (then["was"][1], text, copy)
        return found

    def kept(self, untouched=True):
        """The folder is as the hook left it, and each open file that is not as before is named, with its copy and how to compare them."""
        after, copies = self.work(), self.copies()
        differ = [name for name in self.before if after.get(name) != self.before[name]]
        said = {**self.reasons, **self.notes}
        bad = [name for name in differ if name in self.open and not (
            name in copies and copies[name][1] == self.before[name][1] and (self.before[name][0].startswith("0o12") or oct(copies[name][0])[-3:] == self.before[name][0][-3:])
            and copies[name][2] in said.get(name, "") and "changed while the commit hooks ran" in said[name] and "diff " in said[name])]
        left = self.work(self.path(".git/after")) if untouched else after
        self.why = (self.rc, self.said, self.err[-300:], "not named or not saved:", bad, "written after the hook:", [k for k in set(left) | set(after) if left.get(k) != after.get(k)])
        return bool(differ) and not bad and left == after and stat.S_IMODE(os.stat(self.path(self.SAVED)).st_mode) == 0o700


    def refused(self, answer, *names):
        """The next start is refused: it names the folder, and each of these files with its copy and how to compare. It gives no
        command that deletes, and nothing is removed."""
        folders = [self.path(os.path.join(self.SAVED, name)) for name in (os.listdir(self.path(self.SAVED)) if os.path.isdir(self.path(self.SAVED)) else ())]
        copies, said = self.copies(), answer.stderr
        return answer.returncode == 2 and len(folders) == 1 and folders[0] in said and "can still be running" in said \
            and "move or remove this folder yourself" in said and not re.search(r"\b(rm|unlink|rmdir|git clean)\b|-delete", said) \
            and all(name in copies and f"diff '{copies[name][2]}' '{self.path(name)}'" in said and os.path.lexists(copies[name][2]) for name in names)

    def looked_after(self):
        """What the operator does after a refusal: the folder is out of the way."""
        os.rename(self.path(self.SAVED), self.path(f".git/seen-{time.time_ns()}"))


# For the script's own process: STOP_AT="before copyfile 2" kills it there. FULL_DISK, TYPING: what the name says.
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
            label = "git " + next((w for w in words[3:] if not w.startswith("-")), "")
            if "--index-info" in words and "GIT_INDEX_FILE" not in kw.get("env", {}):
                label = "git real-index"
        stop("before " + label)
        answer = call(*args, **kw)
        stop("after " + label)
        return answer
    setattr(module, name, wrapped)
if at:
    for module, name in ((shutil, "copyfile"), (os, "replace"), (subprocess, "run")):
        wrap(module, name)
if os.environ.get("FULL_DISK"):
    shutil.disk_usage = lambda path: type("Usage", (), {"free": 0})
if os.environ.get("TYPING"):
    copy = shutil.copyfile
    def typing(source, target, **kw):
        answer = copy(source, target, **kw)
        if source.endswith("edited.py"):
            with open(source, "a") as fh:
                fh.write("typed while it was copied")
        return answer
    shutil.copyfile = typing
"""


def what_a_hook_adds():
    r = Repo().run("a.py", "dir/b.py")
    rec("without hooks, the commit holds the repaired files and the operator's work is untouched", r.fine("a.py", "dir/b.py") and not r.notes and r.said["kept"] is None, r.why)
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
        r.fine("a.py", but=("doc.md", "clean.py")) and set(r.notes) == {"doc.md", "clean.py"} and os.path.exists(r.path("doc.md")), r.why)
    r = Repo()
    r.hook("pre-commit", "echo hook >> edited.py; echo hook >> new.py; git add edited.py new.py")
    r.run("a.py")
    rec("a hook that writes into the operator's open work: both files are named, with their copies, and stay as the hook left them",
        r.kept(False) and r.rc == 0 and r.held() == ["a.py"] and set(r.notes) == {"edited.py", "new.py"} and open(r.path("new.py")).read() == "new.py: mine\nhook\n", r.why)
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
        rec(f"a hook that {what}: the open work is as before, and no copies stay",
            (r.fine("a.py", "dir/b.py") if good else r.nothing() and "pre-commit refused" in r.reasons["a.py"]) and not os.path.exists(r.path(r.SAVED)), r.why)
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
        rec(f"a hook that {what}: nothing is written over, every file is named with its copy",
            r.kept() and (r.rc == 0 and r.held() == ["a.py", "dir/b.py"] and not r.reasons if commits else r.rc == 1 and r.head() == r.old), r.why)
    r = Repo()
    r.hook("pre-commit", aside + "kill -9 $$")
    r.run("a.py")
    rec("a hook that is killed while the work is away: every file is named with its copy", r.kept(False) and r.rc == 1 and r.head() == r.old, r.why)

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
        rec(f"the checkpoint is {name} while a hook has the work aside: nothing is written, and the next one refuses and names each file and its copy",
            gone and now == away and r.refused(answer, *gone), (gone, answer))
        time.sleep(5)
        written = open(r.path("edited.py")).read() == "by the hook, later\n"
        answer = r.note()
        rec(f"later, after the checkpoint was {name}: " + ("the hook was ended with it" if name == "ended" else "the hook has written once more, and the operator's text is still in the copy"),
            written == (name == "killed") and r.refused(answer, *gone) and r.copies()["edited.py"][1] == r.before["edited.py"][1], (written, answer))
        r.looked_after()
        answer = r.note()
        rec(f"after a checkpoint was {name}, with its folder out of the way, it goes on", answer.returncode == 0, answer)


def stopped_anywhere():
    """Killed at each step, with a program of a hook that goes on and writes later: at once and later the next start refuses."""
    folder = os.path.join(TMP, "steps")
    write(os.path.join(folder, "sitecustomize.py"), STEPS)
    for what, at, orphan in (
            ("before the first copy", "before copyfile 2", False), ("between two copies", "after copyfile 4", False),
            ("before the list of the copies is complete", "before replace 2", False), ("before the first hook, with all copies", "after replace 2", False),
            ("after the hooks, before the commit", "before git commit-tree 1", True), ("before the branch moves", "before git update-ref 1", True),
            ("between the commit and the index", "after git update-ref 1", True), ("after the index", "after git real-index 1", True)):
        r = Repo()
        r.hook("pre-commit", "(sleep 3; echo 'by the hook, later' > edited.py) & exit 0")
        child = r.start("a.py", env={"PYTHONPATH": folder, "STOP_AT": at})
        before = r.work()
        out, err = child.communicate(f"fixed {r.path('a.py')}\n", timeout=60)
        killed = child.returncode == -signal.SIGKILL and not out
        answer = r.note()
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
    rec("without a hook, a checkpoint that was ended is named, too, with its commit", r.refused(answer) and r.head() in answer.stderr, answer)

    r = Repo()
    r.hook("pre-commit", "echo > .git/ran")
    r.run("a.py", env={"PYTHONPATH": folder, "TYPING": "1"})
    rec("an open file that changes while it is copied: no hook runs, nothing is committed", r.rc == 1 and r.head() == r.old and "changed while it was being copied" in r.reasons["a.py"]
        and "edited.py" in r.reasons["a.py"] and not os.path.exists(r.path(".git/ran")) and not os.path.exists(r.path(r.SAVED)), (r.rc, r.said, r.err[-300:]))
    r = Repo()
    r.hook("pre-commit", "echo > .git/ran")
    r.run("a.py", env={"PYTHONPATH": folder, "FULL_DISK": "1"})
    rec("no room for the copies: no hook runs, nothing is committed", r.nothing() and "less space" in r.reasons["a.py"] and not os.path.exists(r.path(".git/ran")), r.why)

    r = Repo()
    r.hook("pre-commit", "echo hook >> edited.py")
    r.run("a.py")
    saved = [os.path.join(r.path(r.SAVED), name) for name in os.listdir(r.path(r.SAVED))][0]
    answer = r.note()
    rec("a checkpoint that ended and named what changed does not hold up the next one; only the copy of that file stays",
        answer.returncode == 0 and list(r.copies()) == ["edited.py"] and sorted(os.listdir(saved)) == sorted(["files.json", os.path.basename(r.copies()["edited.py"][2])]), (answer, os.listdir(saved)))
    rec("the result and the next start say how many folders with copies there are, and where, without refusing",
        r.path(r.SAVED) in (r.said["kept"] or "") and r.said["kept"].startswith("1 folder with") and "1 folder with" in answer.stderr and r.path(r.SAVED) in answer.stderr, (r.said, answer))
    r.run("a.py")
    rec("and it counts them", (r.said["kept"] or "").startswith("2 folders with") and len(os.listdir(r.path(r.SAVED))) == 2, r.said)
    second = next(name for name in os.listdir(r.path(r.SAVED)) if name != os.path.basename(saved))
    os.rename(r.path(os.path.join(r.SAVED, second)), r.path(".git/second"))
    os.rename(os.path.join(saved, "files.json"), r.path(".git/list"))
    held, answer = os.listdir(saved), r.note()
    rec("a folder with copies whose list is gone: refused, and nothing is removed", r.refused(answer) and os.listdir(saved) == held and held, answer)
    write(r.path(r.SAVED + "/.DS_Store"), "x")
    os.rename(saved, r.path(".git/seen"))
    answer = r.note()
    rec("a file of somebody else among these folders does not matter", answer.returncode == 0, answer)

    main = Repo()
    main.git("worktree", "add", "-q", "-b", "other", os.path.join(TMP, "w 2"))
    r = Repo()
    r.dir = r.target = os.path.join(TMP, "w 2")
    write(r.path("edited.py"), "mine in the worktree\n")
    r.note()
    child = r.start("a.py", env={"PYTHONPATH": folder, "STOP_AT": "after git update-ref 1"})
    child.communicate(f"fixed {r.path('a.py')}\n", timeout=60)
    there = os.listdir(main.path(main.SAVED)) if os.path.isdir(main.path(main.SAVED)) else []
    own, others = r.note(), main.note()
    rec("a second worktree: its copies are in the git folder that all share, and only its own next start is refused",
        child.returncode == -signal.SIGKILL and len(there) == 1 and own.returncode == 2 and others.returncode == 0, (child.returncode, there, own, others))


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
    rec("a program that a hook leaves running does not hold the loop up; the copies stay, because it can still write",
        r.fine("a.py") and time.time() - start < 40 and "still running" in " ".join(r.notes.values()) and {"edited.py", "new.py", "both.py"} <= set(r.copies()), (time.time() - start, r.why))

    # An older git cannot start hooks by name.
    old, real = os.path.join(TMP, "old"), shutil.which("git")
    write(os.path.join(old, "git"), f'#!/bin/bash\nfor a in "$@"; do case "$a" in hook) echo "git: hook is not a git command" >&2; exit 1;; version) echo "git version 2.34.1"; exit 0;; -*|/*) ;; *) break;; esac; done\nexec "{real}" "$@"\n', 0o755)
    path = {"PATH": old + os.pathsep + ENV["PATH"]}
    r = Repo()
    for name in ("pre-commit", "post-commit"):
        r.hook(name, f'echo "{name} $(basename "$PWD") $(git diff --cached --name-only | tr "\\n" " ")" >> .git/log')
    write(r.path(".git/hooks/commit-msg"), 'echo "no first line" >> "$1"\n', 0o755)
    r.run("a.py", env=path)
    said = open(r.path(".git/log")).read()
    rec("a git before 2.36: the hooks run all the same", r.fine("a.py") and [x.split()[0] for x in said.split("\n")[:-1]] == ["pre-commit", "post-commit"] and "no first line" in r.git("log", "-1", "--format=%B"), (r.why, said))
    r = Repo()
    r.hook("pre-commit", "exit 1")
    r.run("a.py", env=path)
    rec("a git before 2.36: a hook can refuse", r.nothing() and "refused" in r.reasons["a.py"], r.why)
    os.chmod(r.path(".git/hooks/pre-commit"), 0o644)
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
    kept = r.git("cat-file", "-p", note.split()[-1], check=False) if note else ""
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
    rec("no commit yet, and a hook that removes a file and refuses: it is named with its copy", r.kept() and r.rc == 1 and not os.path.exists(r.path("new.py")), r.why)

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
    rec("the operator edits an open file while a hook runs: the edit stays, the file is named with its copy, and nobody is blamed",
        open(r.path("edited.py"), "rb").read().endswith(b"typed while the hook ran\n") and r.rc == 0 and "changed while the commit hooks ran" in note
        and "edited.py" in r.copies() and r.copies()["edited.py"][2] in note and "a commit hook changed" not in note, detail(r))

    r = Repo(work=False)
    write(r.path("a.py"), "a.py: the operator's\n")
    r.note()
    r.hook("pre-commit", r.LEAVES + "git checkout -q HEAD -- a.py")
    r.run("a.py", "dir/b.py")
    rec("a repaired file that a hook resets, while another is committed: it does not count as fixed, and its copy has the operator's text and the fix",
        r.kept() and r.rc == 1 and r.said["status"] == "failed" and list(r.reasons) == ["a.py"] and r.held() == ["dir/b.py"]
        and open(r.copies()["a.py"][2]).read() == "a.py: the operator's\nfix\n" and not r.said["mixed"], r.why)
    r = Repo()
    r.hook("post-commit", "echo later >> a.py")
    r.run("a.py")
    rec("a repaired file that changes after the commit does not count as fixed", r.kept(False) and r.rc == 1 and list(r.reasons) == ["a.py"] and r.held() == ["a.py"], r.why)

    r = Repo()
    r.hook("pre-commit", "env -u GIT_INDEX_FILE git add edited.py")
    r.run("a.py")
    said = json.dumps(r.said)
    rec("what changes in the operator's index while the hooks run is named, with the copy of the index", "edited.py" in said and "staged" in said and r.SAVED in said, detail(r))
    r = Repo()
    r.hook("pre-commit", "echo 'a new text' > removed.py")
    r.run("a.py")
    rec("a file that the operator had removed and that is there again is named", "changed while the commit hooks ran" in r.notes.get("removed.py", "")
        and open(r.path("removed.py")).read() == "a new text\n", detail(r))
    r = Repo()
    r.hook("pre-commit", f"mv {r.SAVED} .git/elsewhere")
    r.run("a.py")
    rec("a saved folder that is gone: still a result that can be read, and it says so", r.rc == 1 and r.said.get("status") == "failed" and r.SAVED in json.dumps(r.said), detail(r))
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
    r.hook("pre-commit", f"grep -rl 'not in the repository' {r.SAVED} > .git/found; ls -ld {r.SAVED} | cut -c1-10 >> .git/found")
    r.run("a.py")
    rec("of a link only the link is copied, never its target; only the owner can read the folder", r.fine("a.py") and open(r.path(".git/found")).read() == "drwx------\n",
        (r.why, open(r.path(".git/found")).read()))
    if os.getuid() != 0:
        r = Repo()
        os.chmod(r.path("new.py"), 0)
        r.note()
        r.hook("pre-commit", "echo > .git/ran")
        child = r.start("a.py")
        out, err = child.communicate(f"fixed {r.path('a.py')}\n", timeout=60)
        os.chmod(r.path("new.py"), 0o644)
        rec("an open file that cannot be copied: it stops before the hooks and before the commit, and says which",
            child.returncode != 0 and "new.py" in out + err and not os.path.exists(r.path(".git/ran")) and r.git("rev-list", "--count", "HEAD") == "1\n", (out, err[-400:]))

    r = Repo()
    r.hook("pre-commit", "env -u GIT_INDEX_FILE git reset -q")
    r.run("a.py")
    copy = r.path(r.SAVED)
    staged = [open(os.path.join(at, f)).read() for at, _, files in os.walk(copy) for f in files if f.startswith("staged-")]
    rec("a partly staged file that is unstaged while the hooks run: what was staged is named and has its copy",
        "both.py: staged\n" in staged and "what is staged of it changed" in r.notes.get("both.py", "") and "staged-" in r.notes["both.py"] and r.work() == r.before, detail(r))
    r = Repo()
    r.hook("reference-transaction", 'if [ "$1" = committed ] && grep -q refs/heads/main; then echo > .git/index.lock; fi')
    r.run("a.py")
    os.unlink(r.path(".git/index.lock"))
    rec("the index cannot be updated after the commit: it says so, with the command that helps",
        r.rc == 1 and r.held() == ["a.py"] and "git reset -q HEAD" in r.reasons.get("a.py", ""), detail(r))
    r = Repo(work=False)
    write(r.path("a.py"), "a.py: the operator's\n")
    r.note()
    r.hook("post-commit", "git reset -q --hard HEAD^")
    r.run("a.py")
    rec("a commit with the operator's changes that a hook undoes: the reason has the whole id of the commit and the copy",
        r.kept(False) and r.rc == 1 and r.git("rev-parse", "HEAD@{1}").strip() in r.reasons["a.py"] and open(r.copies()["a.py"][2]).read() == "a.py: the operator's\nfix\n", r.why)
    r = Repo()
    write(r.path("conductor-state.json"), "{}\n")
    r.note()
    r.hook("pre-commit", "echo '{\"new\": 1}' > conductor-state.json")
    r.run("a.py")
    rec("the conductor's own file, written while the hooks run, is left alone and not named",
        r.rc == 0 and not r.notes and open(r.path("conductor-state.json")).read() == '{"new": 1}\n' and not os.path.exists(r.path(r.SAVED)), detail(r))
    r = Repo()
    r.hook("pre-commit", f'"{sys.executable}" "{SCRIPT}" "{r.dir}" --before 2> .git/second; echo $? >> .git/second')
    r.run("a.py")
    second = open(r.path(".git/second")).read()
    rec("a second checkpoint in the same repository is refused, and the first one goes on", r.fine("a.py") and "another checkpoint is at work" in second and second.endswith("2\n"), (r.why, second))
    r = Repo()
    r.hook("pre-commit", "exit 0")
    write(r.path(r.SAVED), "in the way\n")
    r.run("a.py")
    rec("the folder for the copies cannot be made: no hook runs, nothing is committed", r.nothing() and "cannot be copied" in r.reasons["a.py"], r.why)

    r = Repo(work=False)
    write(r.path("new\rname"), "mine\n")
    r.note()
    r.hook("pre-commit", "mv new* .git/taken")
    r.run("a.py")
    copies = r.copies()
    rec("a file with a carriage return in its name is copied and named", list(copies) == ["new\rname"] and open(copies["new\rname"][2]).read() == "mine\n" and "new\rname" in r.notes, detail(r))
    r = Repo()
    r.hook("pre-commit", "echo formatted >> a.py; git add a.py")
    r.run("a.py")
    rec("a formatter that changes only the fix: no note, and no copies stay", r.rc == 0 and not r.notes and not os.path.exists(r.path(r.SAVED)), detail(r))
    r = Repo(work=False)
    write(r.path("a.py"), "a.py: the operator's\n")
    write(r.path("new.py"), "new.py: mine\n")
    r.note()
    r.hook("pre-commit", "echo formatted >> a.py; git add a.py")
    r.run("a.py")
    rec("a formatter that changes a file with the operator's text: this copy stays, no other", r.rc == 0 and list(r.copies()) == ["a.py"] and list(r.notes) == ["a.py"], detail(r))
    r = Repo()
    r.hook("pre-commit", "i=0; while [ $i -lt 400 ]; do echo x > made-by-a-hook-with-a-long-name-$i.txt; i=$((i+1)); done; echo hook >> edited.py")
    r.run("a.py")
    place = next((n["file"] for n in r.said["notes"] if n["file"].endswith("result.json")), None)
    rec("very many notes: what was the operator's comes first, and the rest is in a file that is named", len(json.dumps(r.said)) <= 20000 and "edited.py" in r.notes and place
        and len(json.load(open(place))["notes"]) == 401, (len(json.dumps(r.said)), place, list(r.notes)[:3]))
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
        r.looked_after()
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
    for part in (what_a_hook_adds, put_aside, the_other_hooks, after_the_commit, the_index, signing, unusual_repositories, nothing_is_lost, stopped_anywhere, real_tools):
        try:
            part()
        except Exception:  # one broken case must not hide the others
            rec(f"{part.__name__} ran to its end", False, traceback.format_exc()[-700:])
finally:
    shutil.rmtree(TMP, ignore_errors=True)
print(f"checkpoint cases: {passed} passed, {failed} failed")
sys.exit(1 if failed else 0)
