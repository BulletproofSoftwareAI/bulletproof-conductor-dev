#!/usr/bin/env python3
"""test-hardening-verdict.py: one script decides whether a Code Hardener scan passes, and a real run can meet its rule.

The cases run scripts/hardening-verdict.py against a stand-in for Code Hardener. REPLAY has the findings of a real
unattended run that the rule before it (score 1000 and no open finding) stopped: 132 findings, score 605. The last
cases check that both loops use the script and that no text still asks for a score.

Run: python3 tests/test-hardening-verdict.py   (exit 0 = all pass)
"""
import http.server
import json
import os
import pty
import re
import subprocess
import sys
import tempfile
import threading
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

        def run(command, *args):
            paths = [str(repo)] + ([] if command == "confirm" else ["/host-code/demo-project"])
            p = subprocess.run([sys.executable, str(SCRIPT), command, *paths, *args], env=env, capture_output=True, text=True, stdin=subprocess.DEVNULL)
            try:
                return p.returncode, json.loads(p.stdout)
            except ValueError:
                return p.returncode, {"stderr": p.stderr or p.stdout}

        def scan(rows, total=None, cap=5000, **change):
            Scanner.rows, Scanner.total, Scanner.cap = rows, total, cap
            Scanner.scan = {"status": "completed", "score": 605, "qualityLevel": "moderate", "commit": git("rev-parse", "HEAD"), **change}

        def config(data):
            (repo / ".conductor").mkdir(exist_ok=True)
            (repo / CONFIG).write_text(json.dumps(data))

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
                ("the same findings with new ids and lines", [{**r, "id": "n" + r["id"], "lineNumber": 9} for r in REPLAY], 0),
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
                                 ("a person's exception for the one id", {"exceptions": [{"finding": "codehardener:id-1", "reason": "x"}]}, 0)):
            config(data)
            rc, v = run("check", "--scan", "scan-3")
            check(rc == want, f"real: {name}: exit {want}", v)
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

        # ---- who confirms
        config({"min_coverage": 80, "exceptions": [{"finding": "codehardener:other", "reason": "y"}]})
        scan(REPLAY)
        run("propose", "--scan", "scan-5", "--scanner", "threatmodel", "--rule", "STRIDE-DOS-001", "--reason", "test code")
        rc, v = run("confirm")
        check(rc not in (0, 2) and "for a person at a terminal" in v["stderr"] and len(json.loads((repo / CONFIG).read_text())["exceptions"]) == 1,
              "confirm: refused without a terminal", v)
        pid, fd = pty.fork()
        if pid == 0:
            os.execve(sys.executable, [sys.executable, str(SCRIPT), "confirm", str(repo)], env)
        os.write(fd, b"A. Person\nyes\n")
        out = b""
        try:
            while part := os.read(fd, 4096):
                out += part
        except OSError:  # Linux: the terminal is gone with the process
            pass
        os.waitpid(pid, 0)
        os.close(fd)
        data = json.loads((repo / CONFIG).read_text())
        check(data["min_coverage"] == 80 and data["proposed_exceptions"] == [] and data["exceptions"][1]["confirmed_by"] == "A. Person"
              and data["exceptions"][1]["reason"] == "test code", "confirm: a person at a terminal moves the reason to the exceptions", (data, out))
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
    print(f"\nhardening-verdict: {PASS} passed, {len(FAIL)} failed")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
