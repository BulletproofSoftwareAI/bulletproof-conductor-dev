#!/usr/bin/env python3
"""test-hardening-verdict.py: one script decides whether a Code Hardener scan passes, and a real run can meet its rule.

The cases run scripts/hardening-verdict.py against a stand-in for Code Hardener. REPLAY has the findings of a real
unattended run that the rule before it (score 1000 and no open finding) stopped: 132 findings, score 605. The last
cases check that both loops use the script and that no text still asks for a score.

Run: python3 tests/test-hardening-verdict.py   (exit 0 = all pass)
"""
import ast
import http.server
import importlib.util
import json
import os
import pty
import re
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from urllib.parse import parse_qs, urlparse

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts" / "hardening-verdict.py"
CONFIG = ".conductor/rc-gate.json"
PASS, FAIL = 0, []


def check(ok, name, detail=""):
    global PASS
    if ok:
        PASS += 1
        print(f"PASS: {name}")
    else:
        FAIL.append(name)
        print(f"FAIL: {name}: {str(detail)[:600]}")


def finding(n, severity, scanner, rule="r", path="src/demo/app.py", title="t", **more):
    return {"id": f"id-{n}", "severity": severity, "scanner": scanner, "ruleId": rule, "filePath": path, "title": title, "status": "open", **more}


SCORECARD = [finding(f"sc{i}", "high", "scorecard", f"SCORECARD-{name.upper()}", "", f"OpenSSF Scorecard: {name} (0/10)", lineNumber=0)
             for i, name in enumerate(("Security-Policy", "SAST", "License", "Fuzzing", "Dependency-Update-Tool"))]
THREATS = [finding(f"tm{i}", "medium", "threatmodel", "STRIDE-DOS-001", f"tests/test_{'abcdefg'[i % 7]}.py",
                   "[Denial of Service] Missing resource consumption limits", lineNumber=i + 1) for i in range(56)]
KEPLOY = [finding(f"k{i}", "medium", "keploy", "keploy-no-tests", "tests/test_a.py", "No recorded test") for i in range(2)]
REST = [finding(f"lo{i}", "low", "bandit") for i in range(20)] + [finding(f"in{i}", "info", "ruff") for i in range(49)]
REPLAY = SCORECARD + THREATS + KEPLOY + REST


class Scanner(http.server.BaseHTTPRequestHandler):
    scan, rows, total, cap, asked = {}, [], None, 5000, 0

    def log_message(self, *a):
        pass

    def do_GET(self):
        cls = type(self)
        cls.asked += 1
        url = urlparse(self.path)
        q = parse_qs(url.query)
        code, body = 200, {"error": "no"}
        if re.fullmatch(r"/api/v1/scans/scan-\d+", url.path):
            body = {"data": {**cls.scan, "id": url.path.rsplit("/", 1)[1]}}
        elif url.path.endswith("/findings"):
            size, page = min(int(q["limit"][0]), cls.cap), int(q.get("page", ["1"])[0])
            rows = [r for r in cls.rows if q["status"][0] in ("all", r.get("status"))]
            body = {"data": rows[(page - 1) * size:page * size], "meta": {"total": len(rows) if cls.total is None else cls.total}}
        else:
            code = 404
        raw = json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)


def load_rule():
    spec = importlib.util.spec_from_file_location("hardening_verdict", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def main():
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Scanner)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    env = {k: v for k, v in os.environ.items() if not k.startswith(("CODEHARDENER_", "GIT_")) and k not in ("SHELLOPTS", "POSIXLY_CORRECT")}
    env.update(CODEHARDENER_URL=f"http://127.0.0.1:{server.server_port}", GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1", NO_PROXY="*",
               GIT_AUTHOR_NAME="F", GIT_AUTHOR_EMAIL="f@example.invalid", GIT_COMMITTER_NAME="F", GIT_COMMITTER_EMAIL="f@example.invalid")
    with tempfile.TemporaryDirectory() as tmp:
        repo = Path(tmp).resolve() / "demo-project"
        for name in ("src/demo/app.py", *(f"tests/test_{c}.py" for c in "abcdefg")):
            (repo / name).parent.mkdir(parents=True, exist_ok=True)
            (repo / name).write_text("x = 1\n")
        state = repo / "conductor-state.json"
        state.write_text(json.dumps({"workflow_id": "wf_demo", "hardening": {"iteration": 4}}))

        def git(*args):
            return subprocess.run(["git", "-C", str(repo), *args], env=env, check=True, capture_output=True, text=True).stdout.strip()

        def commit():
            git("add", "--", ".")
            git("commit", "-qm", "x", "--allow-empty")
            return git("rev-parse", "HEAD")

        def run(command, *args, at=repo):
            paths = [str(at)] + ([] if command == "confirm" else ["/host-code/demo-project"])
            p = subprocess.run([sys.executable, str(SCRIPT), command, *paths, *args], env=env, capture_output=True, text=True, stdin=subprocess.DEVNULL)
            try:
                return p.returncode, json.loads(p.stdout)
            except ValueError:
                return p.returncode, {"stderr": p.stderr or p.stdout}

        def scan(rows, total=None, cap=5000, **change):
            Scanner.rows, Scanner.total, Scanner.cap = rows, total, cap
            Scanner.scan = {"status": "completed", "score": 605, "qualityLevel": "moderate", "commit": git("rev-parse", "HEAD"), **change}

        def config(data, committed=True):
            (repo / ".conductor").mkdir(exist_ok=True)
            (repo / CONFIG).write_text(json.dumps(data))
            if committed:
                git("add", "--", CONFIG)
                git("commit", "-qm", "settings", "--allow-empty", "--", CONFIG)

        def verdict():
            return json.loads(state.read_text())["hardening"]["verdict"]

        def group_key(row):
            """The key that `propose` names when it refuses a finding in a file."""
            _, v = run("propose", "--scan", "scan-3", "--scanner", row["scanner"], "--rule", row["ruleId"], "--reason", "x")
            return (re.findall(r"codehardener-group:\S+#[0-9a-f]{16}", v.get("stderr", "")) or ["none"])[0]

        def person(finding):
            return {"finding": finding, "reason": "a demo reason", "confirmed_by": "A. Person"}

        git("init", "-q")
        commit()

        # ---- the real run
        scan(REPLAY)
        rc, v = run("check", "--scan", "scan-1")
        check(rc == 3 and v.get("result") == "open" and v["counts"] == {"fix": 0, "unplaced": 0, "needsReason": 58, "repository": 5, "proposed": 0, "excepted": 0}
              and v["total"] == 132 and len(v["missing"]) == 2, "replay: only the two groups of false alarms are missing, with their counts", v)
        for scanner, rule in (("threatmodel", "STRIDE-DOS-001"), ("keploy", "keploy-no-tests")):
            rc, v = run("propose", "--scan", "scan-1", "--scanner", scanner, "--rule", rule, "--reason", "the test code never serves a request")
            check(rc == 0, f"replay: one reason for all findings of {scanner}", v)
        rc, v = run("check", "--scan", "scan-1")
        check(rc == 0 and v["result"] == "pass" and v["score"] == 605 and len(v["beforeRelease"]) == 7 and sum("scorecard" in x for x in v["beforeRelease"]) == 5,
              "replay: the build goes on at score 605, and names what the release waits for", v)
        saved = json.loads(state.read_text())["hardening"]
        check(saved["iteration"] == 4 and saved["lastScanId"] == "scan-1" and saved["verdict"]["result"] == "pass" and len(saved["verdict"]["repository"]) == 5
              and len(saved["verdict"]["proposed"]) == 2, "the verdict is recorded in the state file, and the rest of it stays", saved)

        # ---- resume
        commit()
        before = Scanner.asked
        rc, v = run("check")
        check(rc == 0 and Scanner.asked == before + 2, "resume: state and reasons are committed, the code is the same: judged at once, no new scan", v)
        run_config = json.loads((repo / CONFIG).read_text())
        config({})
        rc, v = run("check")
        check(rc == 3 and len(v["missing"]) == 2, "resume: it says at once what is missing", v)
        config(run_config)
        (repo / "src/demo/app.py").write_text("x = 2\n")
        rc, v = run("check")
        check(rc == 4 and "new scan is needed" in v["reason"] and "src/demo/app.py" in v["reason"], "resume: changed code needs a new scan", v)
        commit()
        rc, v = run("check", "--scan", "scan-1")
        check(rc == 4, "a scan of another commit is no result", v)
        (repo / "new.py").write_text("")
        scan([])
        check(run("check")[0] == 4, "resume: a new file needs a new scan")
        (repo / "new.py").unlink()

        # ---- a reason covers what its writer has seen, and nothing else
        for name, rows, want in (
                ("the same findings with new ids", [{**r, "id": "n" + r["id"]} for r in REPLAY], 0),
                ("the same findings on other lines", [{**r, "lineNumber": r.get("lineNumber", 0) + 1} for r in REPLAY], 3),
                ("other code on the same line", SCORECARD + [{**THREATS[0], "codeSnippet": "run(query)"}] + THREATS[1:] + KEPLOY, 3),
                ("another text, without a line or code to tell them apart", SCORECARD + THREATS + [{**KEPLOY[0], "description": "another defect"}, KEPLOY[1]], 3),
                ("one more finding of the same rule", REPLAY + [finding("x", "medium", "threatmodel", "STRIDE-DOS-001", "src/demo/app.py", THREATS[0]["title"])], 3),
                ("the same number, one in another file", SCORECARD + [{**THREATS[0], "filePath": "src/demo/app.py"}] + THREATS[1:] + KEPLOY, 3),
                ("another rule of the scanner", REPLAY + [finding("x", "medium", "threatmodel", "STRIDE-SPOOF-1")], 3),
                ("a higher severity", SCORECARD + [{**r, "severity": "high"} for r in THREATS] + KEPLOY, 3)):
            scan(rows)
            rc, v = run("check", "--scan", "scan-2")
            check(rc == want, f"reasons: {name}: exit {want}", v)

        # ---- real findings
        config({})
        for name, row in (("critical", finding(1, "critical", "opengrep")), ("high", finding(1, "high", "ruff")), ("medium", finding(1, "medium", "spectral")),
                          ("unknown severity", finding(1, "urgent", "ruff")), ("no severity", finding(1, None, "ruff")),
                          ("dismissed in Code Hardener", finding(1, "high", "ruff", status="false_positive")),
                          ("in the scanner's copy", finding(1, "high", "opengrep", path="/scan-target/src/demo/app.py")),
                          ("a file that is not there", finding(1, "high", "ruff", path="../elsewhere.py")),
                          ("a secret without a file", finding(1, "high", "gitleaks", path="")),
                          ("no scanner and no file", finding(1, "high", None, path=None))):
            scan([row])
            rc, v = run("check", "--scan", "scan-3")
            check(rc == 3 and v["counts"]["fix"] + v["counts"]["unplaced"] == 1, f"real: {name} stops the build", v)
            rc, v = run("propose", "--scan", "scan-3", "--scanner", str(row["scanner"] or "unnamed"), "--rule", "r", "--reason", "looks fine")
            check(rc not in (0, 2) and "nothing is proposed" in v["stderr"] and json.loads((repo / CONFIG).read_text()) == {}, f"real: {name}: no agent's reason is taken", v)
        scan([finding(1, "high", "ruff")])
        _, v = run("propose", "--scan", "scan-3", "--scanner", "ruff", "--rule", "r", "--reason", "x")
        key = re.search(r"codehardener-group:\S+#[0-9a-f]{16}", v["stderr"]).group()
        for name, data, want in (("a proposal written by hand", {"proposed_exceptions": [{"finding": key, "reason": "x"}]}, 3),
                                 ("an exception without the person's name", {"exceptions": [{"finding": key, "reason": "x"}]}, 3),
                                 ("an exception without a reason", {"exceptions": [{"finding": key, "reason": " ", "confirmed_by": "A. Person"}]}, 3),
                                 ("a person's exception", {"exceptions": [{"finding": key, "reason": "x", "confirmed_by": "A. Person"}]}, 0),
                                 ("an exception for the one id without the person's name", {"exceptions": [{"finding": "codehardener:id-1", "reason": "x"}]}, 3),
                                 ("a person's exception for the one id", {"exceptions": [person("codehardener:id-1")]}, 0)):
            config(data)
            rc, v = run("check", "--scan", "scan-3")
            check(rc == want, f"real: {name}: exit {want}", v)
        for name in ("\u200b", "\u2060\ufeff", "\u3164", "\u00ad \u115f", "\u2800"):
            config({"exceptions": [{**person("codehardener:id-1"), "confirmed_by": name}]})
            check(run("check", "--scan", "scan-3")[0] == 3, f"invisible characters are no name: {ascii(name)}")
        config({"exceptions": [{**person("codehardener:id-1"), "confirmed_by": "\u674e"}]})
        check(run("check", "--scan", "scan-3")[0] == 0, "a name in another script is one")
        config({})
        scan(REST)
        check(run("check", "--scan", "scan-3")[0] == 0, "low and info findings stop nothing")

        # ---- a scan that proves nothing
        for name, args in (("failed", {"status": "failed"}), ("still running", {"status": "running"}), ("no score", {"score": None}), ("score 1001", {"score": 1001}),
                           ("unknown quality level", {"qualityLevel": "unknown"}), ("no commit", {"commit": None}), ("fewer findings than stated", {"total": 70}),
                           ("more findings than stated", {"total": 60}), ("a scan that states another number", {"findingsCount": {"high": 1, "low": 20, "info": 49}})):
            scan(REST, **args)
            rc, v = run("check", "--scan", "scan-4")
            check(rc == 4 and v["result"] == "no_result" and v["reason"], f"no result: {name}", v)
        for name, rows in (("a finding without an id", [{**REST[0], "id": None}]), ("one id twice", [REST[0], REST[0]])):
            scan(rows)
            check(run("check", "--scan", "scan-4")[0] == 4, f"no result: {name}")
        many = REST + [finding("last", "high", "ruff")]
        scan(many, cap=20)
        rc, v = run("check", "--scan", "scan-4")
        check(rc == 3 and v["total"] == 70 and v["counts"]["fix"] == 1, "every page is read: the finding on the last one counts", v)
        env["CODEHARDENER_URL"] = "http://127.0.0.1:9"
        rc, v = run("check", "--scan", "scan-4")
        check(rc == 4 and v["result"] == "no_result", "no result: Code Hardener does not answer", v)
        env["CODEHARDENER_URL"] = f"http://127.0.0.1:{server.server_port}"

        # ---- the answer names what has to be read, and every spelling of a rule can be proposed
        scan([finding(1, "medium", "keploy", None, "tests/test_a.py", "No recorded test", lineNumber=7), finding(2, "medium", "typos", "-x", "tests/test_b.py", "typo")])
        rc, v = run("check", "--scan", "scan-6")
        shown = {e["scanner"]: e for e in v.get("needsReason") or []}
        check(rc == 3 and shown.get("keploy", {}).get("where") == ["tests/test_a.py:7"], "the groups that need a reason are listed with file and line", v)
        rc, v = run("propose", "--scan", "scan-6", "--scanner", "keploy", "--rule", "(none)", "--reason", "x")
        check(rc == 0, "propose: a finding without a rule is named as it is shown", v)
        rc, v = run("propose", "--scan", "scan-6", "--scanner", "typos", "--rule", "-x", "--reason", "\u3164")
        check(rc == 1 and "reason" in v.get("stderr", ""), "propose: a reason that shows nothing is refused", v)
        rc, v = run("propose", "--scan", "scan-6", "--scanner", "typos", "--rule", "-x", "--reason", "-- a demo reason")
        check(rc == 0, "propose: a rule that begins with a dash", v)
        config({})

        # ---- uncommitted files: the scan is tied to the commit, so a pass would be about other code
        scan([])
        (repo / "src/demo/app.py").write_text("x = 99\n")
        rc, v = run("check", "--scan", "scan-7")
        check(rc == 4 and "src/demo/app.py" in v["reason"], "a changed project file is no pass, and is named", v)
        git("checkout", "--", "src/demo/app.py")
        for name in ("new.py", ".conductor/runs/helper.py", ".conductor-cache/helper.py"):
            (repo / name).parent.mkdir(parents=True, exist_ok=True)
            (repo / name).write_text("")
            rc, v = run("check", "--scan", "scan-7")
            check(rc == 4 and name in v["reason"], f"an untracked {name} is no pass, and is named", v)
            (repo / name).unlink()
        for name in ("claude_progress.txt", ".conductor/runs/design-red.json", ".conductor-cache/prior_state.json"):
            (repo / name).write_text("{}")
        rc, v = run("check", "--scan", "scan-7")
        check(rc == 0, "the run's own records may differ", v)
        commit()
        check(run("check")[0] == 0, "and may be committed after the scan")

        # ---- what git status does not show: index flags, .git/info/exclude, and a link in the place of a record
        scan([])
        for flag in ("assume-unchanged", "skip-worktree"):
            git("update-index", f"--{flag}", "src/demo/app.py")
            (repo / "src/demo/app.py").write_text("x = 77\n")
            rc, v = run("check", "--scan", "scan-7")
            check(rc == 4 and "src/demo/app.py" in v["reason"] and flag in v["reason"], f"a changed file that {flag} hides is no pass, and is named", v)
            git("update-index", f"--no-{flag}", "src/demo/app.py")
            git("checkout", "--", "src/demo/app.py")
        exclude = repo / ".git/info/exclude"
        exclude.parent.mkdir(exist_ok=True)
        exclude.write_text("hidden.py\n")
        (repo / "hidden.py").write_text("")
        rc, v = run("check", "--scan", "scan-7")
        check(rc == 4 and "hidden.py" in v["reason"] and ".git/info/exclude" in v["reason"], "a new file that .git/info/exclude hides is no pass, and is named", v)
        (repo / ".gitignore").write_text("hidden.py\n")
        git("add", "--", ".gitignore")
        git("commit", "-qm", "ignore")
        scan([])
        rc, v = run("check", "--scan", "scan-7")
        check(rc == 0, "a file that the project's .gitignore names is ignored", v)
        exclude.write_text("")
        (repo / "hidden.py").unlink()
        progress = repo / "claude_progress.txt"
        progress.unlink()
        progress.symlink_to("src/demo/app.py")
        rc, v = run("check", "--scan", "scan-7")
        check(rc == 4 and "claude_progress.txt" in v["reason"], "a link under the name of a run's record is no record", v)
        progress.unlink()
        progress.write_text("{}")

        # ---- an old pass does not outlive a later scan without a result
        for name, change in (("failed", {"status": "failed"}), ("in which every scanner failed", {"scannerResults": [
                {"scanner": "opengrep", "status": "error"}, {"scanner": "gitleaks", "status": "skipped"}]})):
            scan([])
            check(run("check", "--scan", "scan-8")[0] == 0 and verdict()["result"] == "pass", f"before a scan {name}: pass")
            scan([], **change)
            rc, v = run("check", "--scan", "scan-9")
            check(rc == 4 and verdict()["result"] == "no_result" and verdict()["scanId"] == "scan-9", f"a scan {name} replaces the pass before it", (v, verdict()))
        scan([], scannerResults=[{"scanner": "opengrep", "status": "success"}, {"scanner": "gitleaks", "status": "error"}])
        check(run("check", "--scan", "scan-8")[0] == 0, "one scanner that ran is enough for a result")
        for no_id in ("null", "undefined", "None", ""):
            rc, v = run("check", "--scan", no_id)
            check(rc == 4 and "no scan id" in v.get("reason", "") and verdict()["result"] == "pass" and verdict()["scanId"] == "scan-8",
                  f"the scan id {no_id!r} is none: refused, and the recorded pass stays", (rc, v, verdict()))
        check(verdict()["scanId"] == "scan-8" and json.loads(state.read_text())["hardening"]["lastScanId"] == "scan-8", "and takes no recorded scan and verdict back", verdict())
        run("check", "--scan", "scan-8")
        env["CODEHARDENER_URL"] = "http://127.0.0.1:9"
        check(run("check")[0] == 4 and verdict()["result"] == "pass", "resume: a scanner that does not answer takes no verdict back")
        env["CODEHARDENER_URL"] = f"http://127.0.0.1:{server.server_port}"

        # ---- a project folder that cannot be written: one sentence, no traceback
        mode = repo.stat().st_mode
        repo.chmod(0o555)
        try:
            if os.access(repo, os.W_OK):
                print("SKIP: a read-only project folder: this user may write everywhere")
            else:
                rc, v = run("check", "--scan", "scan-8")
                said = v.get("stderr", "").strip()
                check(rc == 1 and "not saved" in said and "Traceback" not in said, "a read-only project folder: one sentence and exit 1", (rc, v))
        finally:
            repo.chmod(mode)

        # ---- a program that is missing, and an answer that nobody reads
        path, env["PATH"] = env["PATH"], str(Path(tmp) / "nothing-here")
        rc, v = run("check", "--scan", "scan-8")
        env["PATH"] = path
        said = v.get("stderr", "")
        check(rc not in (0, 3) and "git" in said and "writable" not in said and "Traceback" not in said, "a missing git is named, and no folder is blamed", (rc, v))

        def unread(*args):
            r, w = os.pipe()
            os.close(r)
            try:
                return subprocess.run([sys.executable, str(SCRIPT), "check", str(repo), "/host-code/demo-project", *args], env=env, stdout=w,
                                      stderr=subprocess.PIPE, text=True, stdin=subprocess.DEVNULL)
            finally:
                os.close(w)
        run("check", "--scan", "scan-8")
        before = verdict()["result"]
        p = unread("--scan", "scan-8")
        check(before == verdict()["result"] == "pass" and p.returncode not in (0, 3) and "could not be printed" in p.stderr and "not saved" not in p.stderr
              and len(p.stderr.strip().splitlines()) == 1, "an unread answer: saved, and one sentence that does not say otherwise", (before, p.returncode, p.stderr))
        env["CODEHARDENER_URL"] = "http://127.0.0.1:9"
        p = unread("--scan", "scan-unread")
        env["CODEHARDENER_URL"] = f"http://127.0.0.1:{server.server_port}"
        check(verdict()["result"] == "no_result" and p.returncode not in (0, 3), "an unread answer about a new scan without a result ends the older pass", (verdict(), p.stderr))
        run("check", "--scan", "scan-8")

        rule, start = load_rule(), time.monotonic()
        blank = {"scanner": "semgrep", "severity": "high", "title": " " * 20000 + "x"}
        check(not rule.is_secret(blank) and rule.is_secret({**blank, "title": "Private   key\n in  repository"}) and time.monotonic() - start < 2,
              "a title of 20,000 spaces takes no time, and spaces do not hide a secret", time.monotonic() - start)

        # ---- permissions: a file that exists keeps its own, a new one gets those of any new file
        with tempfile.TemporaryDirectory() as d:
            before, seen = os.umask(0o022), {}
            try:
                for name, mask, mode in (("private", 0o022, 0o600), ("shared", 0o077, 0o644), ("new", 0o022, None), ("new and private", 0o077, None)):
                    path = Path(d) / name
                    if mode is not None:
                        path.write_text("{}")
                        path.chmod(mode)
                    os.umask(mask)
                    (Path(d) / f".hardening-{os.getpid()}").write_text("left by a stopped run")
                    rule.put_object(str(path), {"a": 1})
                    (Path(d) / f".hardening-{os.getpid()}").unlink()
                    seen[name] = path.stat().st_mode & 0o777
            finally:
                os.umask(before)
            check(seen == {"private": 0o600, "shared": 0o644, "new": 0o644, "new and private": 0o600} and len(os.listdir(d)) == 4,
                  "a saved file keeps its permissions, a new one follows the umask, and nothing else is left", (seen, os.listdir(d)))

        # ---- the state file is the one that the release gate reads; nothing saved is an error
        # An old time in the verdict: one that is saved again within the same second would otherwise be the same text.
        other, kept = repo / "workflow-state.json", re.sub(r'("checkedAt": ")[^"]*', r"\g<1>2020-01-01T00:00:00Z", state.read_text())
        run_state = json.dumps({"workflow_id": "wf_other"})
        scan([])
        for name, mine, theirs, rc_wanted, where in (("only workflow-state.json", None, run_state, 0, other), ("conductor-state.json names no run", "{}", run_state, 0, other),
                                                     ("another tool's workflow-state.json", kept, '{"jobs": []}', 0, state), ("an empty conductor-state.json", "{}", None, 0, state),
                                                     ("both name a run", kept, run_state, 1, None), ("no state file", None, None, 1, None), ("only another tool's file", None, '{"jobs": []}', 1, None)):
            for path, body in ((state, mine), (other, theirs)):
                path.unlink(missing_ok=True)
                if body is not None:
                    path.write_text(body)
            old = {p: p.read_text() for p in (state, other) if p.exists()}
            rc, v = run("check", "--scan", "scan-8")
            new = {p: p.read_text() for p in (state, other) if p.exists()}
            changed = [p for p in new if new[p] != old.get(p)]
            check(rc == rc_wanted and changed == ([where] if where else []) and (where is None or json.loads(new[where])["hardening"]["verdict"]["result"] == "pass")
                  and (rc == 0 or "not saved" in v.get("stderr", "")), f"state: {name}", (rc, v, [p.name for p in changed]))
            if where:
                check(run("check")[0] == 0, f"state: {name}: a resumed run finds the scan there")
        other.unlink(missing_ok=True)
        state.write_text(kept)

        # ---- the exceptions are those of the commit, as in the release gate, and the verdict says which it used
        row = finding(1, "high", "ruff", lineNumber=3, codeSnippet="open(x)")
        scan([row])
        key = group_key(row)
        config({"exceptions": [person(key)]}, committed=False)
        rc, v = run("check", "--scan", "scan-3")
        check(rc == 3 and "commit" in " ".join(v["missing"]) and CONFIG in " ".join(v["missing"]), "an exception that is not committed waives nothing, and the answer says so", v)
        config({"exceptions": [person(key), person("codehardener:other")]})
        rc, v = run("check", "--scan", "scan-3")
        used = verdict().get("exceptions") or {}
        check(rc == 0 and used.get("findings") == [key] and re.fullmatch(r"[0-9a-f]{64}", used.get("digest") or ""), "committed: it passes, and the verdict names the used exception", used)
        for reason in ("\u200b", "\u3164", ".", "-"):
            config({"exceptions": [{**person(key), "reason": reason}]})
            check(run("check", "--scan", "scan-3")[0] == 3, f"the reason {ascii(reason)} waives nothing")
        config({"exceptions": [person(key), person("codehardener:other")]})
        for name, change in (("another line", {"lineNumber": 4}), ("other code", {"codeSnippet": "open(y)"})):
            scan([{**row, **change}])
            check(run("check", "--scan", "scan-3")[0] == 3, f"the exception does not cover another finding of the same rule, title and file: {name}")

        # ---- secrets: one list, any spelling, and an unknown scanner that says so
        for name, row in (("secretlint", finding(1, "high", "secretlint")), ("Gitleaks", finding(1, "high", "Gitleaks")), ("ggshield", finding(1, "medium", "ggshield")),
                          ("whispers", finding(1, "medium", "Whispers")), ("an unknown scanner, by its title", finding(1, "high", "newtool", title="Hardcoded password in source")),
                          ("an unknown scanner, by its rule", finding(1, "high", "newtool", "exposed-api-key")), ("an unknown scanner, by CWE", finding(1, "high", "newtool", cwe="CWE-798"))):
            scan([row])
            config({})
            key = group_key(row)
            config({"exceptions": [person(key)]})
            rc, v = run("check", "--scan", "scan-3")
            check(rc == 3 and key != "none", f"secret, {name}: no group exception waives it", (key, v))
            config({"exceptions": [person("codehardener:id-1")]})
            check(run("check", "--scan", "scan-3")[0] == 0, f"secret, {name}: a person's exception for the one finding does")
        for severity in ("low", "info"):
            scan([finding(1, severity, "gitleaks"), finding(2, severity, "bandit")])
            config({})
            rc, v = run("check", "--scan", "scan-3")
            check(rc == 3 and v.get("counts", {}).get("fix") == 1, f"secret of {severity} severity from a secrets scanner: open, like at the release gate", (rc, v))
            config({"exceptions": [person("codehardener:id-1")]})
            check(run("check", "--scan", "scan-3")[0] == 0, f"secret of {severity} severity: a person's exception closes it")
        rule = load_rule()
        for title, more in (("t", {"cwe": "CWE-798: Use of Hard-coded Credentials"}), ("t", {"cwe": ["CWE-20", "CWE-0321: Use of Hard-coded Key"]}), ("t", {"cwe": 798}),
                            ("AWS Access Key ID Value detected", {}), ("JWT token detected", {}), ("GitHub Personal Access Token", {}), ("Asymmetric Private Key", {}),
                            ("AWS API Key", {}), ("AWS Access Key ID", {}), ("Stripe Secret Token", {}), ("t", {"ruleId": "generic.secrets.security.detected-x.detected-x"}),
                            ("Private key in repository", {}), ("Password found in the repo", {}), ("Slack webhook URL", {}), ("Slack Webhook", {}), ("Discord webhook URL detected", {}),
                            ("t", {"ruleId": "github-pat"}), ("t", {"ruleId": "aws-access-key-id"})):
            check(rule.is_secret({**finding(1, "high", "newtool", title=title), **more}), f"a secret by its words or CWE: {title} {more}")
        for title, more in (("Missing access token", {}), ("Weak private key", {}), ("CSRF token", {}), ("SQL injection", {"cwe": "CWE-89: 798 rows"}), ("t", {"cwe": "CWE-1321"}),
                            ("Missing Slack webhook URL", {}), ("SSRF via webhook URL", {}), ("Slack webhook signature is not verified", {}),
                            ("Manage secrets", {}), ("RBAC allows reading secrets", {}), ("Login form without password", {}), ("Cookie lacks access token", {}), ("t", {"cwe": "CWE-7980"}), ("Access token is not checked for its audience", {})):
            check(not rule.is_secret({**finding(1, "high", "newtool", title=title), **more}), f"no secret: {title} {more}")
        scan([finding(1, "medium", "scorecard", "TOKEN", "", "Token-Permissions: no CSRF token check, password field without autocomplete")])
        config({})
        check(run("check", "--scan", "scan-3")[0] == 0, "a finding that only mentions tokens is no secret")

        # ---- odd data
        for name, row in (("severity n/a", finding(1, "n/a", "ruff")), ("a lone surrogate", finding(1, "high", "ruff", "r\ud800", title="t\ud800", codeSnippet="\udfff"))):
            scan([row])
            rc, v = run("check", "--scan", "scan-3")
            key = v["fix"][0]["key"] if v.get("fix") else ""
            check(rc == 3 and re.fullmatch(r"codehardener-group:[A-Za-z0-9_.%~-]+:[A-Za-z0-9_.%~-]*:[a-z]+:1#[0-9a-f]{16}", key), f"{name}: open, with a key the release gate accepts", v)

        # ---- a folder of a repository, and no repository
        scan([])
        sub = repo / "src"
        (sub / "conductor-state.json").write_text(json.dumps({"workflow_id": "wf_sub"}))
        commit()
        scan([])
        rc, v = run("check", "--scan", "scan-3", at=sub)
        rc2, v2 = run("check", at=sub)
        check((rc, rc2) == (0, 0), "a project in a folder of its repository: its own state file is no change", (v, v2))
        (sub / "demo/app.py").write_text("x = 5\n")
        rc, v = run("check", at=sub)
        check(rc == 4 and "demo/app.py" in v["reason"], "and a changed file in it is one", v)
        git("checkout", "--", "src/demo/app.py")
        bare = Path(tmp) / "no-git"
        bare.mkdir()
        (bare / "conductor-state.json").write_text("{}")
        rc, v = run("check", "--scan", "scan-3", at=bare)
        check(rc == 4 and "git repository" in v["reason"], "without git: it says that a git repository is needed", v)

        # ---- who confirms
        config({"min_coverage": 80, "exceptions": [{"finding": "codehardener:other", "reason": "y"}]})
        scan(REPLAY)
        run("propose", "--scan", "scan-5", "--scanner", "threatmodel", "--rule", "STRIDE-DOS-001", "--reason", "test code")
        rc, v = run("confirm")
        check(rc not in (0, 2) and "for a person at a terminal" in v["stderr"] and len(json.loads((repo / CONFIG).read_text())["exceptions"]) == 1,
              "confirm: refused without a terminal", v)
        def at_terminal(typed, *args):
            pid, fd = pty.fork()
            if pid == 0:
                os.execve(sys.executable, [sys.executable, str(SCRIPT), "confirm", str(repo), *args], env)
            os.write(fd, typed)
            out = b""
            try:
                while part := os.read(fd, 4096):
                    out += part
            except OSError:  # Linux: the terminal is gone with the process
                pass
            code = os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1])
            os.close(fd)
            return code, out, json.loads((repo / CONFIG).read_text())

        out, data = at_terminal(b"A. Person\nyes\n")[1:]
        check(data["min_coverage"] == 80 and data["proposed_exceptions"] == [] and data["exceptions"][1]["confirmed_by"] == "A. Person"
              and data["exceptions"][1]["reason"] == "test code", "confirm: a person at a terminal moves the reason to the exceptions", (data, out))
        # ---- who releases without a scan
        before = data
        p = subprocess.run([sys.executable, str(SCRIPT), "confirm", str(repo), "--no-scan", "1.2.3"], env=env, capture_output=True, text=True, stdin=subprocess.DEVNULL)
        check(p.returncode == 1 and "for a person at a terminal" in p.stderr and json.loads((repo / CONFIG).read_text()) == before,
              "confirm --no-scan: refused without a terminal, nothing written", p.stderr)
        for typed, args, why in ((b"\n", ("--no-scan", "1.2.3"), "no name"), (b"A. Person\n . \n", ("--no-scan", "1.2.3"), "no reason"),
                                 (b"A. Person\nx\n", ("--no-scan", "v1.2"), "X.Y.Z"), (b"A. Person\nx\n", ("--no-scan", "1.2.3-rc.1"), "X.Y.Z")):
            code, out, data = at_terminal(typed, *args)
            check(code == 1 and why.encode() in out and data == before, f"confirm --no-scan: {args[1]} with {typed!r} writes nothing", (code, out, data))
        for version in ("1.2.3", "1.2.4"):
            code, out, data = at_terminal("A. P\u00e9rson\nthe host is down\n".encode(), "--no-scan", version)
            check(code == 0 and data == {**before, "no_scan": {"version": version, "reason": "the host is down", "confirmed_by": "A. P\u00e9rson"}},
                  f"confirm --no-scan {version}: one entry with the name and the reason, the other settings unchanged", (code, out, data))
        p = subprocess.run([sys.executable, str(SCRIPT), "confirm", "."], cwd=repo, env=env, capture_output=True, text=True, stdin=subprocess.DEVNULL)
        check("for a person at a terminal" in p.stderr, "confirm: takes the path `.`", p.stderr)
        (repo / CONFIG).write_text("{broken")
        rc, v = run("check", "--scan", "scan-5")
        check(rc not in (0, 3) and (repo / CONFIG).read_text() == "{broken", "a damaged settings file is no pass and is not overwritten", v)

    # ---- one rule
    conduct = (ROOT / "commands/conduct.md").read_text()
    loop = (ROOT / "workflows/hardening-loop.js").read_text()
    check("hardening-verdict.py" in conduct and "hardening-verdict.py" in loop, "both loops run the script")
    noisy = re.search(r"NOISY_SCANNERS = \((.*?)\)", SCRIPT.read_text()).group(1).replace('"', "'") if SCRIPT.exists() else None
    check(noisy and f"[{noisy}]" in loop, "both name the same noisy scanners", noisy)
    for name in ("commands/conduct.md", "README.md", "templates/COMPLIANCE-OVERVIEW.md", "agents/conductor.md"):
        old = re.findall(r"[^\n]*(?:score\W{0,3}(?:=\s*|to\s+|of\s+)?1000|zero open findings)[^\n]*", (ROOT / name).read_text(), re.I)
        check(not old, f"{name} asks for no score", old)
    gate_items = next((ast.literal_eval(n.value) for n in ast.parse((ROOT / "scripts/rc-gate.py").read_text()).body
                       if isinstance(n, ast.Assign) and getattr(n.targets[0], "id", "") == "ITEMS"), None)
    schema = json.loads((ROOT / "schemas/conductor-state.schema.json").read_text())["properties"]
    check(gate_items and list(gate_items) == schema["release_candidate"]["properties"]["missing"]["items"]["enum"],
          "the state schema knows every item that the release gate can refuse", gate_items)
    check("verdict" in schema["hardening"]["properties"], "the state schema knows the verdict")
    print(f"\nhardening-verdict: {PASS} passed, {len(FAIL)} failed")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
