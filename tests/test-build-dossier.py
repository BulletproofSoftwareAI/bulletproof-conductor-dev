#!/usr/bin/env python3
"""tests/test-build-dossier.py: scripts/build-dossier.py builds the proof dossier of a finished run from what the
run recorded, and names every gap.

Runs the real `bpc` (BPC_BIN, else PATH) and the real kernel recorder (CONDUCTOR_KERNEL_ROOT). Without either it
skips; with DOSSIER_REQUIRE_TOOLS=1 a skip is a failure. Keys are throwaway, made in the test's own folder.
"""

import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts" / "build-dossier.py"
BPC = os.environ.get("BPC_BIN") or shutil.which("bpc") or ""
KERNEL = os.environ.get("CONDUCTOR_KERNEL_ROOT", "")
RECORDER = Path(KERNEL) / "scripts" / "record-run.py"
if not (BPC and KERNEL and RECORDER.is_file()):
    print("SKIP: set BPC_BIN and CONDUCTOR_KERNEL_ROOT to run tests/test-build-dossier.py")
    sys.exit(1 if os.environ.get("DOSSIER_REQUIRE_TOOLS") == "1" else 0)

TMP = Path(tempfile.mkdtemp(prefix="dossier-test."))
results = []
RC = ".conductor/rc/v1.0.0-rc.1"
LOG_TEXT = "RAW-LOG-TEXT-7731"  # stands for whatever a test prints; it must never reach a dossier
JUNIT = f"""<testsuites><testsuite name="pytest" timestamp="2026-12-22T01:00:00">
<testcase classname="tests.test_app" name="test_FR_1_ok" time="0.1"><system-out>{LOG_TEXT}</system-out></testcase>
<testcase classname="tests.test_app" name="test_FR_2_bad" time="0.1"><failure message="{LOG_TEXT}">{LOG_TEXT}</failure></testcase>
</testsuite></testsuites>"""
SARIF = {"version": "2.1.0", "runs": [{"tool": {"driver": {"name": "x"}}, "results": []}]}


def check(ok, name, detail=""):
    results.append(bool(ok))
    print(("ok   " if ok else "FAIL ") + name + (f"\n     {str(detail)[:900]}" if detail and not ok else ""))


def sh(cwd, *argv, **kw):
    return subprocess.run(argv, cwd=cwd, capture_output=True, text=True, **kw)


def git(p, *args):
    r = sh(p, "git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", "-c", "commit.gpgsign=false",
           "-c", "tag.gpgsign=false", *args)
    assert r.returncode == 0, r.stderr
    return r.stdout.strip()


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def put(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(data if isinstance(data, str) else json.dumps(data))


def project(name, *, junit=JUNIT, gate=True, tagged=False, checks=None, before_gate=None):
    """A finished run: a committed project, what before_gate(p) records (checks and rules run before the gate),
    and the release gate's evidence as rc-gate.py leaves it."""
    p = TMP / name
    put(p / "app.py", "X = 1\n")
    put(p / "tests/test_app.py", "def test_FR_1_ok():\n    assert True\n")
    put(p / "BRD-tracker.json", {"requirements": [{"id": f"FR-{n}", "description": f"thing {n}"} for n in (1, 2, 3)]})
    if checks:
        put(p / ".conductor/checks.json", {"format": "bulletproof.checks.v1", "checks": checks})
    git(TMP, "init", "-q", str(p))
    git(p, "add", ".")
    git(p, "commit", "-qm", "release")
    commit = git(p, "rev-parse", "HEAD")
    if before_gate:
        before_gate(p)
    state = {"project_name": name, "initiated_at": "2026-12-22T00:00:00Z", "tier": "STANDARD",
             "governance": {"audit_session_id": "build-1"}}
    if gate:
        out = p / RC
        for tool in ("semgrep", "gitleaks", "trivy"):
            put(out / f"scans/{tool}.sarif", SARIF)
        put(out / "tests-python.log", LOG_TEXT)
        if junit:
            put(out / "junit/pytest.xml", junit)
        local = {t: {"ran": True, "report": f"{RC}/scans/{t}.sarif"} for t in ("semgrep", "gitleaks", "trivy")}
        status = "tagged" if tagged else "refused"
        result = {"schema": "conductor-dev.rc-gate-result/v1", "status": status, "project": str(p), "commit": commit,
                  "candidate_tag": "v1.0.0-rc.1", "tag": "v1.0.0-rc.1" if tagged else None, "version": "1.0.0",
                  "missing": [] if tagged else [{"item": "readme", "detail": LOG_TEXT}], "notes": [],
                  "finished_at": "2026-12-22T01:00:00Z",
                  "checks": {"tests": [{"suite": "python", "detail": "1 passed", "coverage_percent": 90.0}],
                             "scans": {"covered": {"sast": "semgrep", "secrets": "gitleaks", "dependencies": "trivy"},
                                       "local": local}}}
        put(out / "gate-result.json", result)
        if tagged:
            files = [{"path": f.relative_to(p).as_posix(), "sha256": sha(f), "bytes": f.stat().st_size}
                     for f in sorted(out.rglob("*")) if f.is_file() and f.name != "gate-result.json"]
            put(out / "rc-manifest.json", {"schema": "conductor-dev.rc-manifest/v1", "commit": commit, "files": files})
            git(p, "tag", "-a", "v1.0.0-rc.1", "-m", f"rc\nmanifest: x sha256 {sha(out / 'rc-manifest.json')}")
        state["release_candidate"] = {"status": status, "commit": commit, "evidence_dir": RC,
                                      "candidate_tag": "v1.0.0-rc.1", "missing": [m["item"] for m in result["missing"]]}
    put(p / "conductor-state.json", state)
    return p


def build(p, *args, env=None):
    e = {k: v for k, v in os.environ.items() if not k.startswith("BPC_")}
    e.update({"BPC_BIN": BPC, "CONDUCTOR_KERNEL_ROOT": KERNEL, **(env or {})})
    r = sh(TMP, sys.executable, str(SCRIPT), "--project", str(p), "--format", "json", *args, env=e)
    try:
        doc = json.loads(r.stdout)
    except ValueError:
        doc = {"gaps": [], "bad": r.stdout + r.stderr}
    return r.returncode, doc


def gap(doc, item, *words):
    return any(g["item"] == item and all(w in g["detail"] + " " + (g.get("fix") or "") for w in words) for g in doc["gaps"])


def model(p, doc):
    return json.loads((p / doc["dossier"] / "dossier.json").read_text())


def everything(p, doc):
    return "".join(f.read_text(errors="replace") for f in (p / doc["dossier"]).rglob("*") if f.is_file())


(TMP / "keys").mkdir()
KEY = TMP / "keys" / "k.pem"
PUB = sh(TMP, BPC, "dossier", "keygen", str(KEY)).stdout.split("public key: ")[1].split()[0]
SIGN = {"BPC_DOSSIER_KEY": str(KEY), "BPC_DOSSIER_PUBLIC_KEY": PUB}

# 1. A finished run with JUnit: signed, verified, counted, every gap named.
p = project("signed")
rc, doc = build(p, env=SIGN)
check(rc == 1 and doc["status"] == "built" and doc["signed"] is True, "a run with gaps is built, signed, exit 1", doc)
check(doc.get("headline") == "1 of 3 requirements proven", "the headline gives the count", doc.get("headline"))
check(gap(doc, "requirement", "FR-2", "failing") and gap(doc, "requirement", "FR-3", "not proven"),
      "a failing and an untested requirement are named", doc["gaps"])
check(gap(doc, "release", "refused", "readme"), "a refused release is named with what it lacks", doc["gaps"])
check(not gap(doc, "note", "names no commit"), "results from the gate are of the commit it names", doc["gaps"])
check(LOG_TEXT not in everything(p, doc) and str(p) not in everything(p, doc),
      "no log text and no local path reaches the dossier")
check(sh(TMP, BPC, "dossier", "verify", str(p / doc["dossier"]), "--anchor", PUB).returncode == 0,
      "bpc itself verifies the dossier with the pinned key")
check(git(p, "status", "--porcelain", "--", ".conductor-dossier") == "", "the dossier leaves git status clean")
text = sh(TMP, sys.executable, str(SCRIPT), "--project", str(p), env={**os.environ, "BPC_BIN": BPC, **SIGN}).stdout
check(text.splitlines()[0] == "1 of 3 requirements proven", "the first line of the text output is the count", text)
victim = TMP / "tampered"
shutil.copytree(p / doc["dossier"], victim)
md = victim / "dossier.md"
before = md.read_text()
md.write_text(before.replace("| Not proven |", "| Proven |", 1))
check(md.read_text() != before and sh(TMP, BPC, "dossier", "verify", str(victim), "--anchor", PUB).returncode == 1, "a tampered dossier is refused")

# 2. No key: unsigned, says so first, and how to set one up. Nothing makes a key.
p = project("unsigned")
rc, doc = build(p)
check(rc == 1 and doc["signed"] is False and doc["headline"].startswith("UNSIGNED: 1 of 3"), "no key: UNSIGNED first", doc)
check(gap(doc, "signature", "bpc dossier keygen"), "no key: the one command that makes one is named", doc["gaps"])
check(not list(p.rglob("*.pem")), "no key was made")
rc, doc = build(p, env={"BPC_DOSSIER_KEY": str(TMP / "nokey.pem"), "BPC_DOSSIER_PUBLIC_KEY": PUB})
check(rc == 2, "a configured key that is missing is an error, never a silent unsigned dossier", doc)
rc, doc = build(p, env={"BPC_DOSSIER_KEY": str(KEY)})
check(rc == 2 and "BPC_DOSSIER_PUBLIC_KEY" in doc.get("bad", ""), "a key without its public half is an error", doc)
shutil.copy(KEY, p / "k.pem")
rc, doc = build(p, env={**SIGN, "BPC_DOSSIER_KEY": str(p / "k.pem")})
check(rc == 2 and "inside the project" in doc.get("bad", ""), "a key inside the project is refused", doc)
other = sh(TMP, BPC, "dossier", "keygen", str(TMP / "keys/o.pem")).stdout.split("public key: ")[1].split()[0]
p = project("wrongkey")
rc, doc = build(p, env={**SIGN, "BPC_DOSSIER_PUBLIC_KEY": other})
check(rc == 3 and gap(doc, "verification", "bad_signature") and not list((p / ".conductor-dossier").glob("*/dossier.json")),
      "a dossier that does not verify is not left behind", doc)

# 3. Nothing per test was recorded: no dossier, and what to run.
p = project("nojunit", junit=None)
rc, doc = build(p, env=SIGN)
check(rc == 3 and doc["status"] == "not_built" and doc["dossier"] is None, "no recorded test results: no dossier", doc)
check(gap(doc, "test_results", "design --green"), "it says which command produces them", doc["gaps"])
rc, doc = build(p, env={**SIGN, "BPC_BIN": str(TMP / "nobpc")})
check(rc == 3 and gap(doc, "bpc", "install") and gap(doc, "test_results"), "no bpc: says so, how to get it, and the other gaps", doc)
old = TMP / "oldbpc"
old.write_text("#!/bin/sh\necho 'usage: bpc dossier build --key KEY'\n")
old.chmod(0o755)
rc, doc = build(p, env={**SIGN, "BPC_BIN": str(old)})
check(rc == 3 and gap(doc, "bpc", "too old"), "a bpc without these options is named as too old", doc)

# 4. A release candidate that was tagged: the evidence must be what the tag's manifest lists.
p = project("tagged", tagged=True)
rc, doc = build(p, env=SIGN)
check(rc == 1 and doc["status"] == "built" and not gap(doc, "release"), "a tagged release is built", doc)
put(p / RC / "junit/pytest.xml", JUNIT.replace("<failure", "<ignored").replace("</failure", "</ignored"))
rc, doc = build(p, env=SIGN)
check(rc == 3 and gap(doc, "release_evidence", "junit/pytest.xml", "changed"), "changed release evidence stops the dossier", doc)
p = project("added", tagged=True)
put(p / RC / "junit/extra.xml", JUNIT)
rc, doc = build(p, env=SIGN)
check(gap(doc, "test_results", "extra.xml", "manifest") and len(model(p, doc)["runs"]) == 1,
      "a result file the manifest does not list is left out by name", doc)
p = project("moved", tagged=True)
put(p / "app.py", "X = 2\n")
git(p, "commit", "-qam", "later")
git(p, "tag", "-f", "-a", "v1.0.0-rc.1", "-m", "x")
rc, doc = build(p, env=SIGN)
check(rc == 3 and gap(doc, "release_evidence", "tag"), "a tag that is not on the gate's commit stops the dossier", doc)

# 5. Recorded checks count only for the released code; their log stays out.
PRINTS = {"lint": {"argv": [sys.executable, "-c", f"print('{LOG_TEXT}')"]}, "type": {"argv": ["true"]}}
p = project("checks", checks=PRINTS, before_gate=lambda p: sh(
    p, sys.executable, str(RECORDER), "record", "--project", ".", "--check", "lint"))
rc, doc = build(p, env=SIGN)
got = [c["check"] for c in model(p, doc).get("checks", [])]
check(got == ["lint"] and gap(doc, "check", "type", "record --project"), "a recorded check is in, one never run is a gap", doc)
out_files = [f.name for f in (p / doc["dossier"]).rglob("*.out")]
check(not out_files, "a check's output stays out of the dossier", out_files)
rc, doc = build(p, env={**SIGN, "CONDUCTOR_KERNEL_ROOT": ""})
check(gap(doc, "check", "lint", "CONDUCTOR_KERNEL_ROOT") and "checks" not in model(p, doc),
      "without the kernel a check cannot be tied to the release, so it is left out by name", doc)
put(p / ".conductor/runs/lint.out", "edited")
rc, doc = build(p, env=SIGN)
check(gap(doc, "check", "lint", "output"), "a record whose output changed is left out by name", doc)


def record_other_code(p):
    put(p / "app.py", "X = 2\n")
    sh(p, sys.executable, str(RECORDER), "record", "--project", ".")
    put(p / "app.py", "X = 1\n")


p = project("stale", checks=PRINTS, before_gate=record_other_code)
rc, doc = build(p, env=SIGN)
check(gap(doc, "check", "lint", "not the released code") and "checks" not in model(p, doc), "a check of other code is a gap", doc)

# 6. Design rules: requirement -> test -> red and green run, without JUnit.


def fingerprint(p):
    code = "import importlib.util as u,json,sys,pathlib;s=u.spec_from_file_location('r',sys.argv[1]);m=u.module_from_spec(s);" \
           "s.loader.exec_module(m);print(json.dumps(m.code_fingerprint(pathlib.Path(sys.argv[2]))))"
    return json.loads(sh(p, sys.executable, "-B", "-c", code, str(RECORDER), str(p)).stdout)


def design(p, run, code, changed=False, **rules):
    doc = {}
    for rid, (req, result) in rules.items():
        text = f"{LOG_TEXT} {rid} {run}"
        name = f"design-{hashlib.sha256(text.encode()).hexdigest()[:16]}.out"
        put(p / ".conductor/runs" / name, text)
        doc[rid.replace("_", "-")] = {
            "kind": "security", "rule": "refuse it", "requirements": [req], "findings": [], "file": "tests/test_app.py",
            "test": f"test_{rid}", "test_sha256": "a" * 64, "result": result, "already_met": None,
            "test_changed_after_red": False, "argv": ["pytest"], "exit_code": 0, "started_at": "2026-12-22T01:02:03.000004Z",
            "duration_s": 0.1, "output_file": name, "output_sha256": hashlib.sha256(text.encode()).hexdigest(), "code": code}
    put(p / f".conductor/runs/design-{run}.json", {"format": "bulletproof.design-run.v1", "run": run, "recorder": "t",
                                                   "code_changed_during_run": changed, "rules": doc})


fp = {}
p = project("design", junit=None, before_gate=lambda p: fp.update(fingerprint(p)))
design(p, "red", {"commit": None, "fingerprint": "sha256:" + "0" * 64}, SEC_1=("FR-1", "failed"), SEC_2=("FR-2", "failed"))
design(p, "green", fp, SEC_1=("FR-1", "passed"))
rc, doc = build(p, env=SIGN)
check(doc.get("headline") == "1 of 3 requirements proven" and len(model(p, doc)["design"]) == 2,
      "a green rule on the released code proves its requirement without JUnit", doc)
check(gap(doc, "design_rule", "SEC-2", "no green run"), "a rule with a red run and no green run is a gap", doc["gaps"])
check(LOG_TEXT not in everything(p, doc), "a rule's output stays out of the dossier")
put(p / "conductor-state.json", {**json.loads((p / "conductor-state.json").read_text()), "note": 1})
git(p, "add", "conductor-state.json")
git(p, "commit", "-qm", "closeout")
rc, doc = build(p, env=SIGN)
check(doc.get("headline") == "1 of 3 requirements proven", "a closeout commit of the state file changes nothing", doc)
design(p, "green", {**fp, "fingerprint": "sha256:" + "1" * 64}, SEC_1=("FR-1", "passed"))
rc, doc = build(p, env=SIGN)
check(rc == 3 and gap(doc, "design_rule", "not the released code"), "a green run of other code proves nothing", doc)

# 7. The run never reached the release gate.
p = project("nogate", gate=False)
design(p, "green", fingerprint(p), SEC_1=("FR-1", "passed"))
rc, doc = build(p, env=SIGN)
check(doc["status"] == "built" and gap(doc, "release", "/conduct rc") and gap(doc, "scan", "sast"),
      "no gate result: built for the current commit, release and scans named as missing", doc)

# 8. Other gaps by name.
p = project("tracker")
put(p / "BRD-tracker.json", {"requirements": [{"id": "FR-1", "description": "thing 1"}]})
rc, doc = build(p, env=SIGN)
check(gap(doc, "requirements", "FR-2", "FR-3"), "a requirement dropped after the release commit is named", doc)
p = project("noscan")
(p / RC / "scans/trivy.sarif").unlink()
rc, doc = build(p, env=SIGN)
check(gap(doc, "scan", "dependencies"), "a scan whose report is gone is a gap", doc)
p = project("othercommit", junit=f"""<testsuites>
<testsuite><properties><property name="commit" value="{'0' * 40}"/><property name="env" value="{LOG_TEXT}"/></properties>
<testcase classname="t" name="test_FR_1_ok"/></testsuite>
<testsuite><testcase classname="t" name="test_FR_2_ok"/></testsuite>
<testsuite><properties><property name="commit" value="{LOG_TEXT}"/></properties><testcase classname="t" name="test_FR_3_ok"/>
</testsuite></testsuites>""")
rc, doc = build(p, env=SIGN)
check(doc.get("headline") == "1 of 3 requirements proven" and gap(doc, "note", "2 tests", "another commit")
      and gap(doc, "requirement", "FR-1", "not proven"), "tests that name another commit do not count, their neighbours do", doc)
check(LOG_TEXT not in everything(p, doc), "a JUnit property's text stays out of the dossier")
p = project("byhand", junit=None)
put(TMP / "hand.xml", JUNIT)
rc, doc = build(p, "--run", str(TMP / "hand.xml"), env=SIGN)
check(doc["status"] == "built" and gap(doc, "test_results", "hand.xml", "by hand")
      and gap(doc, "note", "names no commit"), "a file given by hand is used and named as such", doc)
p = project("people")
put(p / RC / "scans/gitleaks.sarif", {"version": "2.1.0", "runs": [{"tool": {"driver": {"name": "gitleaks"}}, "results": [{
    "ruleId": "generic-api-key", "message": {"text": "found in a.py"}, "locations": [{"physicalLocation": {
        "artifactLocation": {"uri": "a.py"}, "region": {"startLine": 3, "snippet": {"text": "REDACTED"}}}}],
    "partialFingerprints": {"commitSha": "c" * 40, "author": "Ann Example", "email": "ann@example.invalid",
                            "date": "2026-12-01", "commitMessage": "Ann's message"}}]}]})
rc, doc = build(p, env=SIGN)
text = everything(p, doc)
check("Ann" not in text and "ann@" not in text and "2026-12-01" not in text, "no commit author, address or message in the dossier")
check("c" * 40 in text and "generic-api-key" in text and [s["findings"] for s in model(p, doc)["scans"]][1] == 1,
      "the finding itself stays: rule, file, line, commit")
p = project("doctype", junit='<!DOCTYPE x [<!ENTITY a "b">]><testsuites/>')
rc, doc = build(p, env=SIGN)
check(rc == 3 and gap(doc, "test_results", "pytest.xml"), "a result file with a DOCTYPE is not read", doc)
sneaky = '<?xml version="1.0" encoding="cp037"?>'.encode() + JUNIT.replace(
    "<testsuites>", "<!DOCTYPE x><testsuites>", 1).encode("cp037")
(p / RC / "junit/pytest.xml").write_bytes(sneaky)
rc, doc = build(p, env=SIGN)
check(rc == 3 and gap(doc, "test_results", "UTF-8"), "a DOCTYPE hidden by another encoding is not read either", doc)
p = project("link", junit=None)
(p / RC / "junit").mkdir()
(p / RC / "junit/pytest.xml").symlink_to(TMP / "hand.xml")
rc, doc = build(p, env=SIGN)
check(rc == 3 and gap(doc, "test_results", "symbolic link"), "a linked result file is not followed", doc)
p = project("escape")
state = json.loads((p / "conductor-state.json").read_text())
state["release_candidate"]["evidence_dir"] = "../signed/" + RC
put(p / "conductor-state.json", state)
rc, doc = build(p, env=SIGN)
check(not gap(doc, "release", "refused") and gap(doc, "release", "/conduct rc"), "an evidence folder outside the project is not read", doc)
p = project("mismatch")
state = json.loads((p / "conductor-state.json").read_text())
state["release_candidate"]["commit"] = "0" * 40
put(p / "conductor-state.json", state)
rc, doc = build(p, env=SIGN)
check(rc == 3 and gap(doc, "release_evidence", "another commit"), "state and gate naming different commits stops the dossier", doc)

shutil.rmtree(TMP, ignore_errors=True)
print(f"{sum(results)} passed, {len(results) - sum(results)} failed")
sys.exit(0 if all(results) else 1)
