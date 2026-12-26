#!/usr/bin/env python3
"""test-scan-proof.py: a local scanner counts for the release candidate gate only when its output proves a complete scan.

semgrep, gitleaks and trivy exit 0 after giving up on a file. These cases run the gate's own scan step
(Gate._local_scan) in a throwaway repository, with stand-ins that print what the real scanners print
(semgrep 1.174, gitleaks 8.30, trivy 0.69), one change at a time from a complete scan. real_cases runs the real ones.

Run: python3 tests/test-scan-proof.py   (exit 0 = all pass)
"""
import faulthandler
import hashlib
import importlib.util
import json
import os
import random
import shlex
import shutil
import signal
import string
import subprocess
import sys
import tempfile
import time
from pathlib import Path

sys.dont_write_bytecode = True
faulthandler.dump_traceback_later(900, exit=True)  # a case that never ends is a failure, not a hang
ROOT = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("rcgate", ROOT / "scripts" / "rc-gate.py")
g = importlib.util.module_from_spec(spec)
sys.modules["rcgate"] = g
spec.loader.exec_module(g)

FAKE = r'''#!/usr/bin/env python3
import json, os, sys, time
say = json.load(open(os.path.join(os.path.dirname(os.path.abspath(sys.argv[0])), "say.json")))
args = sys.argv[1:]
if args == ["version"]:
    print("2026-01-01T00:00:00Z\tINFO\tLoaded\tfile_path=\"trivy.yaml\"\nVersion: 9.8.7\nmore"); sys.exit(0)
time.sleep(say.get("sleep", 0))
if "node_modules" in os.environ["PATH"]:
    sys.exit("a directory of the project is on the scanner's PATH")
if args[:2] == ["show", "dump-config"]:
    print(say.get("dump", "")); sys.exit(say.get("dump_exit", 0))
if say.get("rule_timeout") and ["--timeout", say["rule_timeout"]] != args[args.index("--timeout"):][:2]:
    sys.exit("another rule limit than the gate's")
for flag in ("--output", "--report-path"):
    if flag in args and say.get("sarif") is not None:
        json.dump(say["sarif"], open(args[args.index(flag) + 1], "w"))
for a in args:
    if a.startswith("--json-output=") and say.get("json") is not None:
        json.dump(say["json"], open(a.split("=", 1)[1], "w"))
log = say.get("log", "")
if os.path.basename(sys.argv[0]) == "gitleaks" and not (os.environ.get("GIT_DIR", "").endswith("/history/.git")
                                                        and "--log-opts=--full-history --all --diff-merges=first-parent" in args):
    sys.exit("not the gate's own git folder, or not the whole history")
if os.path.basename(sys.argv[0]) == "gitleaks" and "--no-color" not in args:  # as the real one does
    log = "\n".join("\x1b[90m" + line + "\x1b[0m" for line in log.splitlines())
print(log, file=sys.stderr)
''' + ('_EMBEDDED = """title = "gitleaks config"\n\n[[rules]]\nid = "k"\nregex = "k"\n' + chr(12) + '"""\n')
passed = failed = 0


def rec(name, good, detail=""):
    global passed, failed
    passed, failed = passed + bool(good), failed + (not good)
    print(f"{'PASS' if good else 'FAIL'}: {name}" + ("" if good else f" -- {str(detail)[:400]}"))


class Repo:
    """A repository with `files`, and the gate object as it is when it starts a local scan."""
    limit = 600

    def __init__(self, base, files):
        self.dir = Path(tempfile.mkdtemp(dir=base))
        self.root = self.dir / "repo"
        self.root.mkdir()
        self.git("init", "-q", "-b", "main")
        for name, text in files.items():
            (self.root / name).parent.mkdir(parents=True, exist_ok=True)
            (self.root / name).write_text(text)
            self.git("add", "--", name)
        self.git("commit", "-qm", "base")

    def git(self, *a):
        return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", "-c", "commit.gpgsign=false", *a],
                              cwd=self.root, check=True, capture_output=True, text=True).stdout

    def scan(self, tool, say, exe=None, **kw):
        work = Path(tempfile.mkdtemp(dir=self.dir))
        for d in ("bin", "out", "own", "home"):
            (work / d).mkdir()
        (work / "home" / ".gitconfig").write_text("[init]\n\tdefaultRefFormat = reftable\n")
        if exe is None:
            exe = work / "bin" / tool
            exe.write_text(FAKE)
            exe.chmod(0o755)
            (work / "bin" / "say.json").write_text(json.dumps(say))
        gate = object.__new__(g.Gate)
        gate.root = gate.work = self.root
        gate.git_common, gate.checkout_tmp, gate.byproducts, gate.notes = self.root / ".git", work / "own", [], []
        gate.timeouts = {"CONDUCTOR_RC_SCAN_TIMEOUT": self.limit, "CONDUCTOR_RC_SEMGREP_RULE_TIMEOUT": 77}
        gate.materialised = {p: ("100644", "") for p in self.git("ls-files", "-z").split("\0") if p}
        gate.venv = gate.toolbin = gate.state = gate.state_other = gate.state_problem = gate.state_missing = gate.dropped = None
        gate.tool_dirs, gate.missing, gate.suppression_findings, gate._blobs = [], [], [], {}
        gate.commit, gate.object_format = self.git("rev-parse", "HEAD").strip(), "sha1"
        gate.find_tool = lambda name, internal=False: str(exe)
        g.PROJECT_HOME.clear()
        g.PROJECT_HOME.update({"HOME": str(work / "home")})
        gate._set_path()  # as for project processes: the project's node_modules/.bin comes first
        os.environ["GOMAXPROCS"] = "4"
        self.gate = gate
        return gate._local_scan("secrets" if tool == "gitleaks" else "x", tool, work / "out", **kw)

    def secrets(self, exe, excepted=(), tool="gitleaks"):
        """The real gitleaks (or trivy) and what the gate then says: its scan, the keys it refuses for, its notes."""
        r = self.scan(tool, None, exe)
        if not r["ran"]:
            return r, [], []
        self.gate.checks = {"scans": {"local": {tool: r}}}
        self.gate.config = {"exceptions": [{"finding": k, "reason": "made up", "confirmed_by": "A. Person"} for k in excepted]}
        self.gate.check_findings()
        return r, [m["detail"] for m in self.gate.missing], self.gate.notes


def sarif(results=0, success=True, rules=2, **run):
    return {"version": "2.1.0", "runs": [{"tool": {"driver": {"name": "t", "rules": [{"id": f"r{i}"} for i in range(rules)]}},
                                          "invocations": [{"executionSuccessful": success, "toolExecutionNotifications": []}],
                                          "results": [found("r0", "a.py", i + 1) for i in range(results)], **run}]}


def found(rule, path, line):
    return {"ruleId": rule, "message": {"text": "m"}, "locations": [{"physicalLocation": {
        "artifactLocation": {"uri": path}, "region": {"startLine": line}}}]}


def complete(repo, tool, name, say):
    r = repo.scan(tool, say)
    rec(f"{tool}: complete: {name}", r["ran"] is True, r)
    return r


def refused(repo, tool, name, say, *why):
    r = repo.scan(tool, say)
    rec(f"{tool}: not complete: {name}", r["ran"] is False and all(w in r.get("reason", "") for w in why), r)


def semgrep_cases(base):
    repo = Repo(base, {"a.py": "x = 1\n" * 100, "b.sh": "echo\n" * 10})
    RULES = "{ Rule.id = (\"r0\", _); severity = `Info }; { Rule.id = (\"r1\", _); severity = `Warning }"

    def say(results=0, errors=(), skipped=(), dump=RULES, report=None, **kw):
        return {"sarif": report or sarif(results), "dump": dump, "log": "Scan completed successfully.",
                "json": {"results": [{"check_id": "r0", "path": "a.py", "start": {"line": i + 1}, "extra": {"severity": "WARNING"}} for i in range(results)],
                         "errors": list(errors), "paths": {"scanned": ["a.py", "b.sh"], "skipped": list(skipped)}}, **kw}

    def partial(path, first, last):
        return {"code": 3, "level": "warn", "type": ["PartialParsing", [{"path": path, "start": {"line": first}, "end": {"line": last}}]], "path": path}

    parse_skip = {"path": "b.sh", "reason": "analysis_failed_parser_or_internal_error"}
    not_read = {"code": 3, "level": "warn", "type": "Syntax error", "path": "b.sh"}
    critical = RULES.replace("`Info", "`Critical")
    complete(repo, "semgrep", "no finding", say())
    complete(repo, "semgrep", "findings", say(3))
    r = complete(repo, "semgrep", "a file read in part, no rule that could refuse", say(errors=[partial("a.py", 1, 50)]))
    rec("semgrep: the file read in part is listed with its share", r.get("partly_read") == {"a.py": 50}, r)
    r = complete(repo, "semgrep", "a file not understood, no rule that could refuse", say(errors=[not_read], skipped=[parse_skip]))
    rec("semgrep: the file not understood is listed as 100%", r.get("partly_read") == {"b.sh": 100}, r)
    complete(repo, "semgrep", "10% unread with a CRITICAL rule", say(errors=[partial("a.py", 1, 10)], dump=critical))
    refused(repo, "semgrep", "11% unread with a CRITICAL rule", say(errors=[partial("a.py", 1, 11)], dump=critical), "a.py", "11%")
    refused(repo, "semgrep", "two parts, together 12%, overlaps counted once", say(errors=[partial("a.py", 1, 8), partial("a.py", 5, 12)], dump=critical), "12%")
    refused(repo, "semgrep", "a file not understood with a CRITICAL rule", say(errors=[not_read], skipped=[parse_skip], dump=critical), "b.sh")
    for word in ("High", "Error"):
        r = complete(repo, "semgrep", f"60% unread with a rule of severity {word}", say(errors=[partial("a.py", 1, 60)], dump=RULES.replace("`Info", "`" + word)))
        rec(f"semgrep: with a rule of severity {word} the file is listed", r.get("partly_read") == {"a.py": 60}, r)
    complete(repo, "semgrep", "a CRITICAL rule and every file read", say(dump=critical))
    for name, change in {"the rules cannot be listed": {"dump_exit": 2}, "the listed rules are not those of the report": {"dump": RULES + RULES}}.items():
        refused(repo, "semgrep", f"{name}, 11% unread", say(errors=[partial("a.py", 1, 11)], **change), "11%")
        complete(repo, "semgrep", f"{name}, 10% unread", say(errors=[partial("a.py", 1, 10)], **change))
    for field in ("skipped", "scanned"):
        odd = say()
        odd["json"]["paths"][field] = {}
        refused(repo, "semgrep", f"its list of {field} files is not a list", odd, "does not list")
    slow = Repo(base, {"a.py": "x = 1\n"})
    slow.limit = 2
    r = slow.scan("semgrep", {**say(), "sleep": 30})
    rec("semgrep: the whole scan ran out of time: the reason names the limit and the way out, the result the rule limit",
        r["ran"] is False and "did not finish within 2 seconds; raise CONDUCTOR_RC_SCAN_TIMEOUT" in r["reason"] and r.get("rule_timeout_seconds") == 77, r)
    refused(repo, "semgrep", "it says that it failed", say(report=sarif(success=False)))
    refused(repo, "semgrep", "it does not say whether it succeeded", say(report=sarif(invocations=[{}])))
    refused(repo, "semgrep", "no invocation in the report", say(report=sarif(invocations=[])))
    refused(repo, "semgrep", "no run in the report", say(report={"version": "2.1.0", "runs": []}))
    refused(repo, "semgrep", "the two reports differ", {**say(2), "sarif": sarif(1)}, "2", "1")
    refused(repo, "semgrep", "the two reports name different rules", {**say(2), "sarif": {
        **sarif(), "runs": [{**sarif()["runs"][0], "results": [found("r1", "a.py", 1), found("r0", "a.py", 2)]}]}}, "differ", "r0 at a.py:1")
    refused(repo, "semgrep", "no JSON report", {**say(), "json": None})
    partly = dict(errors=[partial("a.py", 1, 1)], dump=critical)
    a_skip = {"path": "a.py", "reason": "analysis_failed_parser_or_internal_error"}
    r = complete(repo, "semgrep", "one line unread, and semgrep lists the file as skipped for it", say(skipped=[a_skip], **partly))
    rec("semgrep: that file is listed with its share", r.get("partly_read") == {"a.py": 1}, r)
    for reason in ("insufficient_permissions", "exceeded_size_limit", "too_many_matches", "a_new_reason"):
        refused(repo, "semgrep", f"a file with one unread line, also skipped as {reason}", say(skipped=[{"path": "a.py", "reason": reason}], **partly), reason)
    complete(repo, "semgrep", "a file in a language no rule is for", say(skipped=[{"path": "b.sh", "reason": "wrong_language"}, {"path": "b.sh", "reason": "irrelevant_rule"}]))

    def paths(**kw):
        return {**say(), "json": {**say()["json"], "paths": kw}}

    refused(repo, "semgrep", "it scanned no file, and there is one", paths(scanned=[], skipped=[]), "a.py")
    complete(Repo(base, {"README.md": "x\n"}), "semgrep", "it scanned no file, and there is none for it", paths(scanned=[], skipped=[]))
    for name in ("a.mts", "a.cjs", "a.tsx", "a.vue"):
        refused(Repo(base, {name: "x\n"}), "semgrep", f"it scanned no file, and there is {name}", paths(scanned=[], skipped=[]), name)
    start, many = time.time(), say(6000)
    many["sarif"] = {**sarif(), "runs": [{**sarif()["runs"][0], "results": [found("r1", "a.py", i + 1) for i in range(6000)]}]}
    refused(repo, "semgrep", "6000 findings that differ", many, "r0 at a.py:1")
    rec("semgrep: comparing them takes no time to speak of", time.time() - start < 4, time.time() - start)
    refused(repo, "semgrep", "a file name with control characters", say(skipped=[{"path": "x\n  - tag: ok\x1b[2K\udcff", "reason": "too_big"}]), "x?  - tag: ok?[2K?")
    refused(repo, "semgrep", "it does not say what it scanned", paths())
    refused(repo, "semgrep", "it does not say what it skipped", paths(scanned=["a.py"]))
    for name, change in {"an invocation of null": {"report": sarif(invocations=[None])}, "a run of null": {"report": {"runs": [None]}},
                         "no runs": {"report": {"version": "2.1.0"}}, "results of null": {"report": {"runs": [{**sarif()["runs"][0], "results": None}]}},
                         "an error type that is a list": {"errors": [{"type": [[]], "path": "a.py"}]}, "an error of null": {"errors": [None]},
                         "a skipped file without a name": {"skipped": ["a.py"]}}.items():
        refused(repo, "semgrep", f"a malformed report: {name}", say(**change))
    refused(repo, "semgrep", "a rule timed out", say(errors=[{"level": "warn", "type": "Timeout", "path": "a.py", "rule_id": "r0"}], rule_timeout="77"),
            "rule r0 did not finish within 77 seconds in a.py", "raise CONDUCTOR_RC_SEMGREP_RULE_TIMEOUT")
    r = complete(repo, "semgrep", "the rule limit reaches it", say(rule_timeout="77"))
    rec("semgrep: the result names the rule limit", r.get("rule_timeout_seconds") == 77, r)
    rec("semgrep: the rule limit is 600 seconds by default", g.TIMEOUT_VARS["CONDUCTOR_RC_SEMGREP_RULE_TIMEOUT"] == 600)
    refused(repo, "semgrep", "an error type it does not know", say(errors=[{"level": "error", "type": ["New", []], "path": "a.py"}]), "New")
    refused(repo, "semgrep", "an error without a file", say(errors=[{"level": "warn", "type": "Syntax error"}]))
    refused(repo, "semgrep", "a file it may not read", say(skipped=[{"path": "a.py", "reason": "insufficient_permissions"}]), "insufficient_permissions", "a.py")
    refused(repo, "semgrep", "a file given up without a parse error", say(skipped=[parse_skip]), "b.sh")


def merge_copies():
    def f(commit, path="a.py", line=3, text="t1"):
        return {"key": f"sarif:gitleaks:rule@{path}:{line}:7@{commit}#same", "text": text}
    a, b, m = "a" * 40, "b" * 40, "c" * 40

    def kept(*hits, brought=(a,)):
        return g.without_merge_copies(list(hits), {m: set(brought)})
    rec("merge: the copy of a merged commit's finding is dropped, also on another line", kept(f(a), f(m, line=9)) == [f(a)])
    for name, own in {"text": f(m, text="t2"), "file": f(m, path="b.py")}.items():
        rec(f"merge: a finding with its own {name} stays", kept(f(a), own) == [f(a), own])
    unknown = [f(a, text=None), f(m, text=None)]
    rec("merge: a finding whose text is not known is no copy", kept(*unknown) == unknown)
    rec("merge: a finding that only the merge has stays", kept(f(m)) == [f(m)])
    rec("merge: the same finding in a commit that the merge did not bring in drops nothing", kept(f(b), f(m)) == [f(b), f(m)])
    rec("merge: one copy is dropped for each finding, not more", kept(f(a), f(m), f(m, line=9)) == [f(a), f(m, line=9)])
    start, merges = time.time(), {f"{i:040x}": {a} for i in range(1000)}
    own = [f(a, line=i, text=f"t{i}") for i in range(5000)]
    rec("merge: 5000 findings and 1000 merges take no time to speak of", g.without_merge_copies(own, merges) == own and time.time() - start < 6, time.time() - start)
    rec("merge: two copies of two findings are dropped", kept(f(a), f(b), f(m), f(m, line=9), brought=(a, b)) == [f(a), f(b)])


def rules_case(base):
    exe = Path(base) / "gitleaks-rules"
    exe.write_text('x\ntitle = "gitleaks config"\n[[allowlists]]\npaths = ["a"]\n[[rules]]\nid = "one"\nregex = "k"\n[[rules.allowlists]]\n'
                   'paths = [\n  "README[.]md$",\n]\n[[rules.allowlists]]\nregexes = ["EXAMPLE"]\n[[rules]]\nid = "two"\nregex = "k"\n[rules.allowlist]\n'
                   'paths = ["b"]\n[[rules.allowlists]]\ncondition = "AND"\npaths = ["c"]\nregexes = ["BOTH"]\n'
                   '[[rules.allowlists]]\npaths = ["d"]\nregexes = ["EITHER"]\n[[rules.allowlists]]\ncondition = "AND"\npaths = ["e"]\n' + chr(12))
    text = g.gitleaks_rules_config(str(exe)) or ""
    rec("gitleaks: its rules stay, without any exception by path alone", text.count("paths") == 1 and "EITHER" not in text
        and text.count("[[rules]]") == 2 and "EXAMPLE" in text and 'id = "two"' in text, text)
    rec("gitleaks: an exception that asks for a path and a text stays", 'paths = ["c"]' in text and "BOTH" in text, text)


def gitleaks_cases(base):
    rules_case(base)
    repo = Repo(base, {"a.txt": "a\n"})
    merge_copies()

    def say(found=0, line=None, report=None, commits=1, more=""):
        return {"sarif": report or sarif(found, invocations=[]),
                "log": f"9:00PM INF {commits} commits scanned.\n9:00PM INF scanned ~10 bytes (10 bytes) in 1ms\n{more}"
                       + (line if line is not None else f"9:00PM WRN leaks found: {found}" if found else "9:00PM INF no leaks found")}

    complete(repo, "gitleaks", "no leak", say())
    complete(repo, "gitleaks", "leaks", say(4))
    complete(repo, "gitleaks", "log lines it does not know", say(more="9:00PM INF Unknown SCM platform.\n9:00PM WRN a new harmless line\n"))
    refused(repo, "gitleaks", "more leaks in the log than in the report", say(1, line="9:00PM WRN leaks found: 2"), "2", "1")
    refused(repo, "gitleaks", "no leaks in the log, one in the report", say(1, line="9:00PM INF no leaks found"))
    refused(repo, "gitleaks", "the log does not say what was found", say(line=""))
    refused(repo, "gitleaks", "the log does not say how many commits", {**say(), "log": "9:00PM INF no leaks found"})
    refused(repo, "gitleaks", "the log says twice how many commits", say(more="9:00PM INF 0 commits scanned.\n"))
    refused(repo, "gitleaks", "the log says twice what was found", say(more="9:00PM INF no leaks found\n"), "what it found")
    refused(repo, "gitleaks", "it logged an error", say(more='9:00PM ERR could not read a patch error="made up"\n'), "could not read a patch")
    refused(repo, "gitleaks", "it scanned a part", say(line="9:00PM WRN no leaks found in partial scan"))
    refused(repo, "gitleaks", "no run in the report", say(report={"version": "2.1.0", "runs": []}))
    # A second commit with text, one that only deletes a file and an empty one: gitleaks counts two of the four.
    (repo.root / "b.txt").write_text("@@ -1 +1 @@\n-x\n+diff --git a/x b/x\n")
    repo.git("add", "b.txt")
    repo.git("commit", "-qm", "two")
    repo.git("rm", "-q", "a.txt")
    repo.git("commit", "-qm", "delete")
    repo.git("commit", "-q", "--allow-empty", "-m", "empty")
    complete(repo, "gitleaks", "every commit with text", say(commits=2))
    complete(repo, "gitleaks", "it counts more commits than the gate", say(commits=9))
    refused(repo, "gitleaks", "it scanned one commit fewer", say(commits=1), "1 commits", "2 with text")
    # A commit on another branch counts, and so does the merge that brings it in.
    repo.git("checkout", "-qb", "side", "HEAD~3")
    (repo.root / "side.txt").write_text("s\n")
    repo.git("add", "side.txt")
    repo.git("commit", "-qm", "side")
    repo.git("checkout", "-q", "main")
    refused(repo, "gitleaks", "it left out a branch", say(commits=2), "3 with text")
    repo.git("merge", "-q", "--no-ff", "-m", "merge", "side")
    refused(repo, "gitleaks", "it left out the merge", say(commits=3), "4 with text")
    complete(repo, "gitleaks", "branch and merge scanned", say(commits=4))
    # Settings of the repository's own .git that hide text from git's log hide it neither from the count nor from the scan.
    def state():
        return {str(p): p.read_bytes() for p in (repo.root / ".git").rglob("*") if p.is_file()}
    before = state()
    for key, value in {"log.showRoot": "false", "core.bigFileThreshold": "1", "color.ui": "always", "diff.orderFile": "/nonexistent"}.items():
        repo.git("config", key, value)
        refused(repo, "gitleaks", f"one commit too few, with {key}={value}", say(commits=3), "4 with text")
        repo.git("config", "--unset", key)
    (repo.root / ".git" / "info").mkdir(exist_ok=True)
    (repo.root / ".git" / "info" / "attributes").write_text("* -diff\n")
    refused(repo, "gitleaks", "one commit too few, with .git/info/attributes", say(commits=3), "4 with text")
    (repo.root / ".git" / "info" / "attributes").unlink()
    kept = (repo.root / ".git" / "config").read_text()  # git config --unset leaves empty section headers behind
    before[str(repo.root / ".git" / "config")] = kept.encode()
    rec("gitleaks: no file of the repository's .git is new, gone or changed", state() == before)
    # A commit graph that says the last commit has no parent.
    repo.git("commit-graph", "write", "--reachable")
    forge(repo.root / ".git" / "objects" / "info" / "commit-graph")
    rec("(the forged commit graph works on git)", repo.git("rev-list", "--count", "HEAD").strip() == "1")
    refused(repo, "gitleaks", "one commit too few, with a forged commit graph", say(commits=3), "4 with text")
    complete(repo, "gitleaks", "every commit, with a forged commit graph", say(commits=4))
    (repo.root / ".git" / "objects" / "info" / "commit-graph").unlink()
    clone = Repo(base, {"a.txt": "a\n"})
    clone.git("fetch", "-q", "--depth", "1", "file://" + str(repo.root), "main")
    refused(clone, "gitleaks", "a shallow clone", say(commits=9), " fetch --unshallow")
    repo.git("config", "remote.origin.promisor", "true")
    refused(repo, "gitleaks", "an error in a partial clone", say(more="9:00PM ERR [git] fatal: unable to read 78\n"), f"run first\n    git -C {shlex.quote(str(repo.root))} fetch --refetch --no-filter\n")
    repo.git("config", "--unset", "remote.origin.promisor")
    real, slow, old = shutil.which("git"), Path(tempfile.mkdtemp(dir=base)) / "git", Path(tempfile.mkdtemp(dir=base)) / "git"
    old.write_text(f'#!/bin/sh\nfor a in "$@"; do [ "$a" = version ] && echo "git version 2.30.9" && exit 0; done\nexec {real} "$@"\n')
    old.chmod(0o755)
    g.GIT = str(old)
    refused(repo, "gitleaks", "a git that is too old", say(commits=4), "git 2.31 or later", "2.30")
    # A git that is slow, and one of the project's own.
    slow.write_text(f'#!/bin/sh\n[ "$1" = log ] && exec sleep 20\nexec {real} "$@"\n')
    slow.chmod(0o755)
    g.GIT, repo.limit, start = str(slow), 2, time.time()
    refused(repo, "gitleaks", "git does not list the commits in time", say(commits=4), "in time")
    rec("gitleaks: the count stops at the scan's time limit", time.time() - start < 15, time.time() - start)
    g.GIT, repo.limit = real, 600
    tool = repo.root / "node_modules" / ".bin" / "git"
    tool.parent.mkdir(parents=True)
    tool.write_text("#!/bin/sh\nexit 0\n")
    tool.chmod(0o755)
    refused(repo, "gitleaks", "one commit too few, with a program named git in the project", say(commits=3), "4 with text")


def forge(graph):
    """Take every parent out of a commit graph and make its checksum right again."""
    d = bytearray(graph.read_bytes())
    chunks = {bytes(d[8 + 12 * i:12 + 12 * i]): int.from_bytes(d[12 + 12 * i:20 + 12 * i], "big") for i in range(d[6] + 1)}
    end = min(v for v in chunks.values() if v > chunks[b"CDAT"])
    for at in range(chunks[b"CDAT"], end, 36):
        d[at + 20:at + 28] = (0x70000000).to_bytes(4, "big") * 2
    graph.chmod(0o644)
    graph.write_bytes(bytes(d[:-20]) + hashlib.sha1(d[:-20]).digest())


def long_secrets(base):
    """Two secrets of 55 lines that differ in line 53: one key text (50 lines), but not the same secret."""
    lines = [f"line {i}\n" for i in range(1, 56)]
    repo = Repo(base, {"k.txt": "".join(lines)})
    one = repo.git("rev-parse", "HEAD").strip()
    lines[52] = "another\n"
    (repo.root / "k.txt").write_text("".join(lines))
    repo.git("commit", "-qam", "two")
    two = repo.git("rev-parse", "HEAD").strip()
    repo.scan("gitleaks", {"log": ""})
    report = repo.dir / "two.sarif"
    report.write_text(json.dumps({"runs": [{"results": [{"ruleId": "k", "partialFingerprints": {"commitSha": c}, "locations": [{"physicalLocation": {
        "artifactLocation": {"uri": "k.txt"}, "region": {"startLine": 1, "endLine": 55}}}]} for c in (one, two)]}]}))
    hits = g.sarif_findings(report, "gitleaks", None, content=repo.gate.flagged_text)
    rec("merge: long secrets that differ after line 50 are not copies", hits[0]["key"].split("#")[1] == hits[1]["key"].split("#")[1]
        and g.without_merge_copies(hits, {two: {one}}) == hits, hits)
    blank = g.sarif_findings(report, "gitleaks", None, content=lambda *a: "")
    rec("merge: a copy whose flagged lines are blank is a copy", g.without_merge_copies(blank, {two: {one}}) == blank[:1], blank)


def process_cases():
    """A time limit or a signal ends what a project process started, not only the process itself."""
    def stopped(d):
        time.sleep(0.5)
        if not (d / "child").is_file():
            return False
        state = subprocess.run(["ps", "-o", "stat=", "-p", (d / "child").read_text().strip()], capture_output=True, text=True).stdout.strip()
        return not state or state.startswith("Z")
    argv = ["bash", "-c", "echo hello; sleep 60 & echo $! > child; wait"]
    g.PROJECT_HOME.clear()
    g.PROJECT_HOME.update({"PATH": os.environ["PATH"]})
    with tempfile.TemporaryDirectory() as d:
        rc, out = g.run(argv, Path(d), timeout=4, project=True)
        rec("run: at the time limit the output is kept", rc is None and out.startswith("hello\n") and "timed out after 4s" in out, (rc, out))
        rec("run: at the time limit a grandchild ends too", stopped(Path(d)))
    with tempfile.TemporaryDirectory() as d:
        before = signal.signal(signal.SIGALRM, g._interrupted)
        start = time.monotonic()
        signal.setitimer(signal.ITIMER_REAL, 4)
        try:
            g.run(argv, Path(d), timeout=50, project=True)
            ended = False
        except g.Interrupted:
            ended = True
        signal.signal(signal.SIGALRM, before)
        took = time.monotonic() - start
        rec("run: a signal to the gate ends a grandchild too, at once", ended and took < 40 and stopped(Path(d)), took)
    with tempfile.TemporaryDirectory() as d:
        rec("run: input, exit code and a missing program", g.run(["cat"], Path(d), stdin=b"abc", project=True) == (0, "abc")
            and g.run(["bash", "-c", "exit 3"], Path(d), project=True)[0] == 3 and g.run(["/no/such"], Path(d), project=True)[0] is None)


def trivy_cases(base):
    lock = '{"name":"x","lockfileVersion":3,"packages":{"":{"name":"x"},"node_modules/y":{"version":"1.0.0"}}}'
    repo = Repo(base, {"package-lock.json": lock, "sub/requirements.txt": "requests==2.32.3\n", "README.md": "x\n"})
    named = ["package-lock.json", "sub/requirements.txt"]

    def say(names=named, num=None, more="", **kw):
        return {"sarif": sarif(0, invocations=[]), "log": "\n".join(
            [f"t\tINFO\tNumber of language-specific files\tnum={len(names) if num is None else num}"]
            + [f't\tDEBUG\t[npm] Scanning packages for vulnerabilities\tfile_path="{n}"' for n in names]) + "\n" + more, **kw}

    complete(repo, "trivy", "every lock file named", say())
    complete(repo, "trivy", "log lines it does not know", say(more='t\tWARN\ta new harmless line\terr="x"\nt\tERROR\tanother\n'))
    complete(repo, "trivy", "a lock file named twice", say(named + named[:1], num=2))
    r = complete(repo, "trivy", "a dependency file it does not name", say(named[:1]))
    rec("trivy: that file is listed as not checked", r.get("not_checked") == ["sub/requirements.txt"], r)
    r = complete(repo, "trivy", "a file named only as skipped", say(named[:1], more='t\tDEBUG\tSkipping file\tfile_path="sub/requirements.txt"\n'))
    rec("trivy: a file named only as skipped is listed as not checked", r.get("not_checked") == ["sub/requirements.txt"], r)
    odd = 'a "b" \\ \u00e9/requirements.txt'
    r = complete(Repo(base, {odd: "requests==2.32.3\n"}), "trivy", "a file name with quotes, a backslash and an accent",
             {**say([]), "log": say([])["log"] + 't\tDEBUG\t[pip] Scanning packages for vulnerabilities\tfile_path="a \\"b\\" \\\\ \u00e9/requirements.txt"\n'})
    rec("trivy: that file counts as named", r.get("not_checked") == [], r)
    r = complete(Repo(base, {"package.json": '{"devDependencies": {"y": "1.0.0"}}'}), "trivy", "a manifest with development packages and no lock file", say([]))
    rec("trivy: nothing is listed for it", r.get("not_checked") == [], r)
    refused(repo, "trivy", "results of null", {**say(), "sarif": {"runs": [{**sarif()["runs"][0], "results": None}]}}, "no run with results")
    gone = Repo(base, {"package-lock.json": lock, "package.json": "{}"})
    gone.git("update-index", "--skip-worktree", "package.json")
    (gone.root / "package.json").unlink()
    refused(gone, "trivy", "a manifest that is gone from the checkout", say(["package-lock.json"]), "could not be read", "package.json")
    refused(repo, "trivy", "the reason names its version", {**say(), "log": "t\tINFO\tdone"}, "(trivy 9.8.7)")
    refused(repo, "trivy", "a file it could not parse", say(more='t\tDEBUG\tWalk error\tfile_path="other.lock" err="parse error"\n'), "other.lock")
    complete(repo, "trivy", "it counts more files than it names (those without anything to check)", say(num=3))
    refused(repo, "trivy", "it does not state the number", {**say(), "log": "t\tINFO\tdone"})
    refused(repo, "trivy", "no run in the report", {**say(), "sarif": {"version": "2.1.0", "runs": []}})
    bare = Repo(base, {"README.md": "x\n"})
    complete(bare, "trivy", "no lock file at all", say([]))
    refused(bare, "trivy", "no lock file, and it does not state the number", {**say([]), "log": "t\tINFO\tdone"})
    said = "t\tINFO\tSuppressing dependencies for development and testing. To display them, try the '--include-dev-deps' flag.\n"
    r = complete(repo, "trivy", "it says that it left development packages out", say(more=said))
    rec("trivy: development packages are listed as not checked", r.get("not_checked") == ["development packages"], r)
    unknown = ["whether development packages were left out is unknown"]
    marked = {"npm": {"package-lock.json": '{"packages":{"node_modules/y":{"version":"1.0.0","dev":true}}}'}, "pnpm": {"pnpm-lock.yaml": "packages:\n  /y@1.0.0:\n    dev: true\n"},
              "yarn": {"yarn.lock": "y@1.0.0:\n", "package.json": '{"devDependencies": {"y": "1.0.0"}}'}, "pipenv": {"Pipfile.lock": '{"default": {}, "develop": {"y": {"version": "==1.0.0"}}}'},
              "composer": {"composer.lock": '{"packages-dev": [{"name": "a/b", "version": "1.0.0"}]}'}, "uv": {"uv.lock": '[package.dev-dependencies]\ndev = []\n'},
              "poetry": {"poetry.lock": "package = []\n", "pyproject.toml": '[tool.poetry.group.dev.dependencies]\ny = "1"\n'}}
    for name, files in marked.items():
        r = complete(Repo(base, files), "trivy", f"{name}: development packages, and it says nothing or uses other words", say([next(iter(files))], more="t\tINFO\tother words\n"))
        rec(f"trivy: {name}: that this is unknown is listed", r.get("not_checked") == unknown, r)
    plain = {"package-lock.json": lock, "package.json": '{"scripts": {"dev": "x"}, "dependencies": {"y": "1.0.0"}}', "b/Pipfile.lock": '{"default": {}, "develop": {}}'}
    r = complete(Repo(base, plain), "trivy", "no development packages", say(["package-lock.json", "b/Pipfile.lock"]))
    rec("trivy: without development packages nothing is listed", r.get("not_checked") == [], r)
    uv = Repo(base, {"uv.lock": 'version = 1\n'})
    refused(uv, "trivy", "a uv.lock that it could not parse", say([], more='t\tWARN\t[uv] Failed to parse uv lockfile\terr="uv lockfile must contain 1 root package"\n'), "uv.lock")
    complete(uv, "trivy", "a warning about one optional dependency", say([], more='t\tDEBUG\t[poetry] Failed to parse poetry dependency\terr="x"\n'))
    others = {n: "pyyaml==5.3\n" for n in ("Requirements-dev.txt", "requirements-prod.txt", "requirements/base.txt", "sub/requirements_x.txt")}
    r = complete(Repo(base, {**others, "docs/other.txt": "x\n"}), "trivy", "requirements files of other names", say([]))
    rec("trivy: each of those is listed", r.get("not_checked") == sorted(others), r)
    refused(repo, "trivy", "an error without the file's name", say(named[:1], more="t\tDEBUG\t[analyzer] Analysis error\terr=<nil>\n"), "sub/requirements.txt")
    refused(repo, "trivy", "a file name in its log that cannot be read", say(more='t\tDEBUG\tWalk error\tfile_path="a\\x" err="e"\n'))
    r = complete(Repo(base, ORDINARY), "trivy", "ordinary dependency files that it does not name", say([]))
    rec("trivy: each of them is listed", r.get("not_checked") == sorted(ORDINARY), r)
    for name, text in BROKEN.items():
        refused(Repo(base, {"x/" + name: text}), "trivy", f"a {name} that is not in its format, which it does not name", say([]), "x/" + name)
    link = Repo(base, {"README.md": "x\n"})
    (link.root / "package-lock.json").symlink_to("/dev/zero")
    link.git("add", "package-lock.json")
    r = complete(link, "trivy", "a link in the place of a dependency file", say([]))
    rec("trivy: the link is listed", r.get("not_checked") == ["package-lock.json"], r)


# Valid files in which trivy finds nothing to look up, or which it leaves out.
ORDINARY = {
    "dev/requirements.txt": "requests==2.32.3\n", "a/requirements.txt": "-r ../dev/requirements.txt\n--index-url https://example.com/simple\nfastapi\n",
    "b/requirements.txt": 'tomli; python_version < "3.11"\nfoo @ git+https://example.com/foo\n', "c/requirements.txt": "",
    "a/pnpm-lock.yaml": "lockfileVersion: '9.0'\n", "a/yarn.lock": "# yarn lockfile v1\n\n\n", "a/poetry.lock": 'package = []\n[metadata]\nlock-version = "2.0"\n',
    "a/composer.lock": '{"packages": [], "packages-dev": []}', "a/package-lock.json": '{"lockfileVersion": 1, "dependencies": {"y": {"version": "1.0.0", "dev": true}}}',
    "node_modules/y/package-lock.json": '{"lockfileVersion": 3, "packages": {}}', "a/go.mod": "module example.com/x // comment\n\ngo 1.22\n",
    "a/bun.lock": '{\n "lockfileVersion": 1,\n "packages": {\n },\n}\n', "a/Directory.Packages.props": "<Project></Project>"}
BROKEN = {"Package-Lock.json": '{"packages": {', "Pipfile.lock": '{"default": {', "app.deps.json": '{"targets": {', "build.sbt.lock": '{"dep',
          "Package.resolved": '{"pins": [', "pom.xml": "<project><dependencies>", "Directory.Packages.props": "<Project><ItemGroup>", "packages.config": "<packages>",
          **({"uv.lock": "version = \n[[pack", "pylock.toml": "[[pack"} if sys.version_info >= (3, 11) else {})}


def python_case():
    if sys.version_info < (3, 11):
        print("SKIP: broken TOML files are not judged before Python 3.11")


def since_cases(base):
    """What the gate finds between Code Hardener's scan and the tagged commit, where the whole gate cannot show it."""
    conf = g.CONFIG_FILE
    repo = Repo(base, {"a.txt": "a\n", conf: "{}\n", ".gitmodules": '[submodule "m"]\n\tpath = m\n\turl = ./m\n\tignore = all\n'})
    repo.git("update-index", "--add", "--cacheinfo", "160000," + "1" * 40 + ",m")
    repo.git("commit", "-qm", "module")
    scanned = repo.git("rev-parse", "HEAD").strip()
    gate = object.__new__(g.Gate)
    gate.root = repo.root

    def since():
        gate.commit = repo.git("rev-parse", "HEAD").strip()
        return gate._only_exceptions_since(scanned)

    (repo.root / ".git" / "shallow").write_text(scanned + "\n")
    repo.git("commit", "-q", "--allow-empty", "-m", "nothing")
    rec("since the scan: in a shallow clone, where commits can be missing, the scan does not count", "shallow" in (since()[0] or ""), since())
    far = gate._only_exceptions_since("3" * 40)
    rec("since the scan: when the scanned commit is missing in a shallow clone, the reason says so", "--unshallow" in (far[0] or ""), far)
    (repo.root / ".git" / "shallow").unlink()
    repo.git("update-index", "--chmod=+x", conf)
    repo.git("commit", "-qm", "mode")
    rec("since the scan: another file mode of the exceptions file is no new version to read", since() == (None, False), since())
    (repo.root / conf).write_text('{"exceptions": []}\n')
    repo.git("add", "--", conf)
    repo.git("commit", "-qm", "text")
    rec("since the scan: a new text is one", since() == (None, True), since())
    real = g.git_out
    for what, answer in (("fails", None), ("lists nothing", "")):
        g.git_out = lambda root, *a: answer if "rev-list" in a else real(root, *a)
        try:
            why = since()
        finally:
            g.git_out = real
        rec(f"since the scan: when git's list of the commits {what}, the scan does not count", why[0] and "list" in why[0], why)
    repo.git("update-index", "--cacheinfo", "160000," + "2" * 40 + ",m")
    repo.git("commit", "-qm", "module moved")
    rec("since the scan: a submodule that .gitmodules says to ignore counts as changed", since()[0] and "of m" in since()[0], since())


def real_cases(base):
    """The installed scanners themselves, each on a healthy project and on one with a gap: what a stand-in prints proves
    nothing about them. CONDUCTOR_TEST_REAL_SCANNERS=1 (CI) makes a missing scanner a failure."""
    rule = Path(base) / "rule.yaml"
    rule.write_text("rules:\n  - id: crit-eval\n    pattern: eval(...)\n    message: eval\n    languages: [python, javascript]\n    severity: CRITICAL\n")
    os.environ["CONDUCTOR_RC_SEMGREP_CONFIG"] = str(rule)
    lock = '{"name":"x","lockfileVersion":3,"packages":{"":{"name":"x"},"node_modules/y":{"version":"1.0.0"}}}'
    healthy = {"a.py": "x = 1\n", "b.js": "const a = 1;\n", "package-lock.json": lock, "requirements.txt": "requests==2.32.3\n",
               "dev/requirements.txt": "pytest>=8\n"}
    gap = {"semgrep": {**healthy, "broken.js": "function f( { eval(x) \n"},
           "trivy": {**healthy, "package-lock.json": '{"name":"x","lockfileVersion":3,"packages":{'}, "gitleaks": healthy}
    for tool in ("semgrep", "gitleaks", "trivy"):
        exe = shutil.which(tool)
        if exe is None:
            if os.environ.get("CONDUCTOR_TEST_REAL_SCANNERS") == "1":
                rec(f"real {tool}: installed", False, "not on PATH")
            else:
                print(f"SKIP: real {tool} is not installed; its output was not checked")
            continue
        repo = Repo(base, healthy)
        # A merge, an empty commit and a commit that only deletes a file, for gitleaks' count.
        repo.git("checkout", "-qb", "side")
        repo.git("rm", "-q", "b.js")
        repo.git("commit", "-qm", "delete")
        repo.git("checkout", "-q", "main")
        repo.git("commit", "-q", "--allow-empty", "-m", "empty")
        repo.git("merge", "-q", "--no-ff", "-m", "merge", "side")
        r = repo.scan(tool, None, exe)
        rec(f"real {tool}: a healthy project is a complete scan", r["ran"] is True, r)
        repo = Repo(base, gap[tool])
        if tool == "gitleaks":  # an object of the history is gone: git stops half way
            (repo.root / "a.py").write_text("x = 2\n")
            repo.git("commit", "-qam", "two")
            oid = repo.git("rev-parse", "HEAD~1:a.py").strip()
            (repo.root / ".git" / "objects" / oid[:2] / oid[2:]).unlink()
        r = repo.scan(tool, None, exe)
        rec(f"real {tool}: a project with a gap is refused", r["ran"] is False and "prove" in r.get("reason", ""), r)
        {"semgrep": real_semgrep, "gitleaks": real_gitleaks, "trivy": real_trivy}[tool](base, exe)


def real_semgrep(base, exe):
    names = ["a b.py", "\u00e9.py", "x%41.py", "[p].py", "q#1.py"]
    repo = Repo(base, {**{n: "danger(1)\n" for n in names}, "part.js": "var a = 1;\n" * 99 + "function f( { danger(x)\n", "README.md": "x\n"})
    rule = Path(base) / "danger.yaml"
    rule.write_text("rules:\n  - id: danger\n    pattern: danger(...)\n    message: m\n    languages: [python, javascript]\n    severity: CRITICAL\n")
    before, os.environ["CONDUCTOR_RC_SEMGREP_CONFIG"] = os.environ["CONDUCTOR_RC_SEMGREP_CONFIG"], str(rule)
    r = repo.scan("semgrep", None, exe)
    rec("real semgrep: findings in files with odd names, and one unread line of 100: complete and listed",
        r["ran"] is True and r.get("partly_read") == {"part.js": 1} and r["findings"]["total"] == len(names), r)
    if hasattr(os, "geteuid") and os.geteuid() != 0:  # root reads every file
        (repo.root / names[0]).chmod(0)
        r = repo.scan("semgrep", None, exe)
        rec("real semgrep: a file it may not read refuses", r["ran"] is False and "insufficient_permissions" in r["reason"], r)
    r = Repo(base, {"README.md": "x\n"}).scan("semgrep", None, exe)
    rec("real semgrep: a project without a file for it is complete", r["ran"] is True, r)
    # The forms that ordinary projects have: a script and a template that semgrep cannot read, with a ruleset that has ERROR rules.
    rule.write_text(rule.read_text().replace("severity: CRITICAL", "severity: ERROR")
                    + "  - id: shell\n    pattern: eval ...\n    message: m\n    languages: [bash]\n    severity: ERROR\n")
    repo = Repo(base, {"a.py": "x = 1\n", "b.py": "danger(1)\n", "hook.sh": "case $x in\n" + "  echo ${a[@]\n" * 20, "ok.sh": "echo 1\n"})
    r = repo.scan("semgrep", None, exe)
    rec("real semgrep: a script that it cannot read and an ERROR rule: complete, and the script is listed",
        r["ran"] is True and r.get("partly_read", {}).get("hook.sh", 0) > 10 and set(r["partly_read"]) == {"hook.sh"}, r)
    hits = g.sarif_findings(repo.root / r["report"], "semgrep", g.semgrep_severities(repo.root / r["json"])) if r["ran"] else None
    rec("real semgrep: the finding of an ERROR rule is HIGH", hits and [f.get("high") for f in hits] == [True], hits)
    os.environ["CONDUCTOR_RC_SEMGREP_CONFIG"] = before


def real_gitleaks(base, exe):
    chars = random.Random(7)
    token = "gh" + "p_" + "".join(chars.choice(string.ascii_letters + string.digits) for _ in range(36))  # made up

    def commit(repo, name, text):
        (repo.root / name).parent.mkdir(parents=True, exist_ok=True)
        (repo.root / name).write_text(text)
        repo.git("add", "--", name)
        repo.git("commit", "-qm", name)
        return repo.git("rev-parse", "HEAD").strip()

    def merge(repo, text=None):
        repo.git("merge", "-q", "--no-ff", "--no-commit", "side")
        if text is not None:
            (repo.root / "conf.txt").write_text(text)
            repo.git("add", "conf.txt")
        repo.git("commit", "-qm", "merge")
        return repo.git("rev-parse", "HEAD").strip()

    def key(repo, sha):
        """The key of the one finding in that commit, as the gate names it."""
        r = repo.scan("gitleaks", None, exe)
        keys = [f["key"] for f in g.sarif_findings(repo.root / r["report"], "gitleaks", None, content=repo.gate.flagged_text)]
        return [k for k in keys if f"@{sha}#" in k]

    # Only the exceptions file since a commit (after a Code Hardener scan): every version of it, and nothing else.
    conf, repo = g.CONFIG_FILE, Repo(base, {"a.txt": "a\n"})
    commit(repo, "old.txt", token + "\n")
    before = commit(repo, "b.txt", "b\n")
    commit(repo, conf, '{"exceptions": []}\n')
    r = repo.scan("gitleaks", None, exe, since=before)
    rec("since a commit: a clean exceptions file, and the token of an older commit is not read", r["ran"] and r["findings"]["total"] == 0, f"ran={r['ran']}, {(r.get('findings') or {}).get('total')} findings")
    leak = commit(repo, conf, json.dumps({"exceptions": [], "note": token}) + "\n")
    commit(repo, conf, '{"exceptions": []}\n')
    r = repo.scan("gitleaks", None, exe, since=before)
    hits = g.sarif_findings(repo.root / r["report"], "gitleaks", None, content=repo.gate.flagged_text) if r["ran"] else []
    rec("since a commit: a secret in one version of the exceptions file is found, also when the next one has it no more",
        len(hits) == 1 and conf in hits[0]["key"] and leak in hits[0]["key"] and token not in json.dumps([r, hits]), f"{len(hits)} findings; the value is shown: {token in json.dumps([r, hits])}")
    # The merge of a branch that has the token: one finding, and an exception for it is enough.
    repo = Repo(base, {"a.txt": "a\n"})
    repo.git("checkout", "-qb", "side")
    sha = commit(repo, "conf.txt", token + "\n")
    repo.git("checkout", "-q", "main")
    commit(repo, "b.txt", "b\n")
    copy = merge(repo)
    rec("(gitleaks reports the merge as well)", len(key(repo, sha)) == 1 and len(key(repo, copy)) == 1)
    r, missing, _ = repo.secrets(exe)
    rec("real gitleaks: a branch's secret and its merge are one finding", len(missing) == 1 and missing[0].startswith("1 secrets") and sha in missing[0], missing)
    r, missing, notes = repo.secrets(exe, key(repo, sha))
    rec("real gitleaks: an exception for the branch's secret covers the copy, and a note says so", not missing and any("copy" in n for n in notes), (missing, notes))
    # Excepted, removed, and brought back by a merge.
    repo = Repo(base, {"a.txt": "a\n"})
    sha = commit(repo, "conf.txt", token + "\n")
    commit(repo, "conf.txt", "none\n")
    repo.git("checkout", "-qb", "side")
    commit(repo, "s.txt", "s\n")
    repo.git("checkout", "-q", "main")
    commit(repo, "b.txt", "b\n")
    back = merge(repo, token + "\n")
    r, missing, _ = repo.secrets(exe, key(repo, sha))
    rec("real gitleaks: a secret that a merge brings back is a finding of its own", len(missing) == 1 and back in missing[0], missing)
    # The same token on a branch that was never merged.
    repo = Repo(base, {"a.txt": "a\n"})
    repo.git("checkout", "-qb", "other")
    sha = commit(repo, "conf.txt", token + "\n")
    repo.git("checkout", "-q", "main")
    repo.git("checkout", "-qb", "side")
    commit(repo, "s.txt", "s\n")
    repo.git("checkout", "-q", "main")
    commit(repo, "b.txt", "b\n")
    own = merge(repo, token + "\n")
    r, missing, _ = repo.secrets(exe, key(repo, sha))
    rec("real gitleaks: an exception on an unmerged branch covers no merge", len(missing) == 1 and own in missing[0], missing)
    # A program named git in the project, and a clone without the older commits.
    repo = Repo(base, {"a.txt": "a\n"})
    commit(repo, "conf.txt", token + "\n")
    commit(repo, "conf.txt", "none\n")
    tool = repo.root / "node_modules" / ".bin" / "git"
    tool.parent.mkdir(parents=True)
    tool.write_text(f'#!/bin/sh\nfor a in "$@"; do [ "$a" = log ] && exit 0; done\nexec {shutil.which("git")} "$@"\n')
    tool.chmod(0o755)
    r, missing, _ = repo.secrets(exe)
    rec("real gitleaks: a program named git in the project hides nothing", len(missing) == 1, (r, missing))
    clone = Repo(base, {"a.txt": "a\n"})
    clone.git("fetch", "-q", "--depth", "1", "file://" + str(repo.root), "main")
    r, missing, _ = clone.secrets(exe)
    rec("real gitleaks: a shallow clone is refused", r["ran"] is False and "--unshallow" in r["reason"], r)
    # gitleaks' own exceptions: by path alone (left out), and by path and text (kept).
    repo = Repo(base, {"node_modules/@octokit/auth-token/README.md": token + "\n"})
    r, missing, _ = repo.secrets(exe)
    rec("real gitleaks: a token counts in a file whose path gitleaks excepts", len(missing) == 1, (r, missing))
    value = "".join(chars.choice("0123456789abcdef") for _ in range(40))
    line = 'SRCREV_%s = "' + value + '"\n'
    r, missing, _ = Repo(base, {"recipe.bb": line % "apikey"}).secrets(exe)
    rec("real gitleaks: a revision in a recipe is no finding", r["ran"] is True and not missing, (r, missing))
    r, missing, _ = Repo(base, {"recipe.py": line % "apikey"}).secrets(exe)
    rec("real gitleaks: the same line in another file is one", len(missing) == 1, (r, missing))


def real_trivy(base, exe):
    # An old lodash has entries in trivy's database, whichever: at least one as a normal package, none as a development package.
    def npm(mark):
        return Repo(base, {"package-lock.json": '{"name":"x","lockfileVersion":3,"packages":{"":{"name":"x","dependencies":{"y":"1.0.0"}},'
                                                '"node_modules/y":{"version":"1.0.0"},"node_modules/lodash":{"version":"4.17.4"' + mark + "}}}"})
    repo = npm("")
    r, missing, _ = repo.secrets(exe, tool="trivy")
    rec("real trivy: an old package has findings", r["ran"] is True and r["findings"]["total"] > 0 and r["not_checked"] == [], (r, missing))
    repo = npm(',"dev":true')
    r, missing, _ = repo.secrets(exe, tool="trivy")
    rec("real trivy: the same as a development package: no finding, and it is listed", r["ran"] is True and not missing
        and r["findings"]["total"] == 0 and r["not_checked"] == ["development packages"], (r, missing))
    repo.gate.tag, repo.gate.checks["scans"]["covered"] = "v1.0.0-rc.1", {"dependencies": "trivy"}
    text = g.tag_message(repo.gate, {"path": "m", "sha256": "0"})
    rec("real trivy: the tag message says so", "  dependencies not checked: development packages\n" in text, text)
    r = Repo(base, {"Pipfile.lock": '{"default":{"requests":{"version":"==2.6.0"}},"develop":{"pyyaml":{"version":"==5.1"}}}'}).scan("trivy", None, exe)
    rec("real trivy: development packages of a Pipfile.lock are listed, too", r["ran"] is True and any("development packages" in x for x in r["not_checked"]), r)
    r = Repo(base, {"requirements.txt": "requests==2.32.3\n", **ORDINARY}).scan("trivy", None, exe)
    rec("real trivy: ordinary dependency files that it does not name are listed, not refused",
        r["ran"] is True and "a/requirements.txt" in r["not_checked"] and "requirements.txt" not in r["not_checked"], r)
    for name, text in {**BROKEN, "Podfile.lock": "PODS: [1\nb: }\n", "Cargo.lock": "[[package"}.items():
        r = Repo(base, {"x/" + name: text}).scan("trivy", None, exe)
        rec(f"real trivy: a broken {name} is refused by name, with trivy's version", r["ran"] is False and "x/" + name in r["reason"]
            and "(trivy 0." in r["reason"], r)


def tag_cases():
    gate = object.__new__(g.Gate)
    gate.tag, gate.commit = "v1.0.0-rc.1", "0" * 40
    gate.checks = {"scans": {"covered": {"sast": "semgrep", "dependencies": "trivy"}, "local": {
        "semgrep": {"findings": {"total": 0}, "partly_read": {"a.py": 7, "x\ncommit: forged\x1b[2K": 100}},
        "trivy": {"findings": {"total": 0}, "not_checked": ["b/requirements.txt"]}}}}
    text = g.tag_message(gate, {"path": "m", "sha256": "0"})
    rec("tag message: a file read in part is listed with its share", "partly read: a.py (7% of its lines unread)\n" in text, text)
    rec("tag message: dependencies that were not checked are listed",
        "dependencies not checked: b/requirements.txt\n" in text, text)
    gate.checks["scans"] = {"covered": {"sast": "codehardener scan s1", "secrets": "codehardener scan s1"}, "codehardener": {"not_run": ["bandit"]}}
    lines = g.tag_message(gate, {"path": "m", "sha256": "0"}).splitlines()
    rec("tag message: a scanner that the profile left out is listed once, under its category",
        [x for x in lines if "not run" in x] == ["  not run: bandit, left out by the profile"]
        and lines.index("  not run: bandit, left out by the profile") == lines.index("scan (SAST): codehardener scan s1") + 1, lines)
    many = [f"d{i}/requirements.txt" for i in range(60)]
    gate.checks["scans"] = {"covered": {"dependencies": "trivy"}, "local": {"trivy": {"findings": {"total": 0}, "not_checked": many}}}
    lines = g.tag_message(gate, {"path": "m", "sha256": "0"}).splitlines()
    rec("tag message: at most 50 files of a list, then how many more", sum("dependencies not checked: " in x for x in lines) == 50
        and lines.count("  and 10 more, see gate-result.json") == 1, lines)
    with tempfile.TemporaryDirectory() as d:
        repo = Repo(d, {"a": "a\n"})
        repo.git("config", "user.name", "t"), repo.git("config", "user.email", "t@example.com")  # a CI runner has no identity
        gate.root, gate.commit, gate.missing = repo.root, repo.git("rev-parse", "HEAD").strip(), []
        body = "title\n\n" + "a long line of the message\n" * 60000
        done = gate.create_tag(body)
        rec("tag: a message of 1.6 MB reaches the tag whole", done and repo.git("tag", "-l", "--format=%(contents)", gate.tag).rstrip() == body.rstrip(), gate.missing)
    rec("tag message: a file name adds no line and no control character", "\ncommit: forged" not in text and "\x1b" not in text, text)


tag_cases()
with tempfile.TemporaryDirectory() as tmp:
    python_case()
    process_cases()
    for cases in (since_cases, long_secrets, semgrep_cases, gitleaks_cases, trivy_cases, real_cases):
        cases(tmp)
print(f"scan-proof: {passed} passed, {failed} failed")
sys.exit(1 if failed else 0)
