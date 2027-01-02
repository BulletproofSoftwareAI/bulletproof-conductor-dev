#!/usr/bin/env python3
"""tests/test-build-dossier.py: scripts/build-dossier.py builds the proof dossier of a finished run from what the
run recorded, and names every gap.

Runs the real `bpc` (BPC_BIN, else PATH) and the real kernel recorder (CONDUCTOR_KERNEL_ROOT). Without either it
skips; with DOSSIER_REQUIRE_TOOLS=1 a skip is a failure. Keys are throwaway, made in the test's own folder.
"""

import contextlib
import hashlib
import importlib.util
import io
import json
import os
import random
import shutil
import subprocess
import sys
import tempfile
import time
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


def seal(p, **more):
    """What the gate does last: the manifest of the evidence as it is now, and the tag that names its hash."""
    out = p / RC
    commit = json.loads((out / "gate-result.json").read_text())["commit"]
    files = [{"path": f.relative_to(p).as_posix(), "sha256": sha(f), "bytes": f.stat().st_size}
             for f in [*sorted(out.rglob("*")), *sorted((p / ".conductor/runs").glob("*.json"))]
             if f.is_file() and f.name not in ("gate-result.json", "rc-manifest.json")]
    put(out / "rc-manifest.json", {"schema": "conductor-dev.rc-manifest/v1", "commit": commit, "files": files, **more})
    git(p, "tag", "-f", "-a", "v1.0.0-rc.1", "-m", f"rc\nmanifest: x sha256 {sha(out / 'rc-manifest.json')}", commit)


def project(name, *, junit=JUNIT, gate=True, tagged=True, checks=None, before_gate=None, covered=None, tracker=None, budget=None, sources=None, files=None):
    """A finished run: a committed project, what before_gate(p) records (checks and rules run before the gate),
    and the release gate's evidence as rc-gate.py leaves it."""
    p = TMP / name
    put(p / "app.py", "X = 1\n")
    put(p / "tests/test_app.py", "def test_FR_1_ok():\n    assert True\n")
    put(p / "BRD-tracker.json", tracker or {"requirements": [{"id": f"FR-{n}", "description": f"thing {n}"} for n in (1, 2, 3)]})
    if checks:
        put(p / ".conductor/checks.json", {"format": "bulletproof.checks.v1", "checks": checks})
    for rel, body in (files or {}).items():
        put(p / rel, body)
    git(TMP, "init", "-q", str(p))
    git(p, "add", ".")
    git(p, "commit", "-qm", "release")
    commit = git(p, "rev-parse", "HEAD")
    if before_gate:
        before_gate(p)
    state = {"project_name": name, "initiated_at": "2026-12-22T00:00:00Z", "tier": "STANDARD",
             "governance": {"audit_session_id": "build-1"}}
    if budget:
        state["review_budget"] = budget
    if sources is not None:
        state["approved_sources"] = sources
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
                             "scans": {"covered": covered or {"sast": "semgrep", "secrets": "gitleaks",
                                                              "dependencies": "trivy"},
                                       "local": local}}}
        put(out / "gate-result.json", result)
        put(out / "conductor-state.json", state)
        if tagged:
            seal(p)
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

FULL = "<testsuite>" + "".join(f"<testcase classname='tests.test_app' name='test_FR_{n}_ok'/>" for n in (1, 2, 3)) + "</testsuite>"

# 1. A finished run with JUnit: signed, verified, counted, every gap named.
p = project("signed")
rc, doc = build(p, env=SIGN)
check(rc == 1 and doc["status"] == "built" and doc["signed"] is True, "a run with gaps is built, signed, exit 1", doc)
check(doc.get("headline") == "1 of 3 requirements proven", "the headline gives the count", doc.get("headline"))
check(gap(doc, "requirement", "FR-2", "failing") and gap(doc, "requirement", "FR-3", "not proven"),
      "a failing and an untested requirement are named", doc["gaps"])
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

# 1a. A law that a requirement cites gets its table, and only then.
check("laws" not in model(p, doc), "no requirement cites a law: the dossier has no table of one")
law = "gdpr-2016-679"
cites = {"requirements": [{"id": "FR-1", "description": "thing 1", "legal_refs": [f"{law}:Art.17.1", f"{law}:Art.5.1.c"]},
                          {"id": "FR-2", "description": "thing 2", "legal_refs": [f"{law}:Art.17.1"]},
                          {"id": "FR-3", "description": "thing 3"}]}
p = project("cites", tracker=cites)
rc, doc = build(p, env=SIGN)
laws = model(p, doc).get("laws", []) if doc.get("dossier") else []
check([x["id"] for x in laws] == [law] and any(r["entry"] == "Art.17.1" and len(r["requirements"]) == 2
      for r in laws[0]["entries"]), "a cited law is shown once, with the requirements that cite each entry", doc)
cites["requirements"][0]["legal_refs"] = [f"{law}:Art.17.99"]
rc, doc = build(project("cites-nothing", tracker=cites), env=SIGN)
check(rc == 3 and gap(doc, "bpc", "Art.17.99"), "a reference to no entry stops the dossier and is named", doc)
cites["requirements"][0]["legal_refs"] = ["--unsigned:x", 7, "no-colon"]
rc, doc = build(project("cites-junk", tracker=cites), env=SIGN)
check(rc == 3 and gap(doc, "bpc"), "references that are no references are refused, and never read as an option", doc)
for n, (what, ref) in enumerate((("a NUL", "a\0b:x"), ("half a surrogate pair", "\ud800:x"), ("a name longer than a command line may be", "x" * 2_000_000 + ":x"))):
    cites["requirements"][0]["legal_refs"] = [ref]
    for tagged in (True, False):
        rc, doc = build(project(f"cites-odd{n}-{tagged}", tracker=cites, tagged=tagged), env=SIGN)
        check(rc == 3 and gap(doc, "bpc", "FR-1"), f"{what} in the name of a law is refused by name, no crash (tagged: {tagged})", doc)
cites["requirements"][0]["legal_refs"] = [f"{law}:Art.17.1"]
p = project("cites-list", tracker=cites["requirements"])
rc, doc = build(p, env=SIGN)
check(bool(doc.get("dossier")) and [x["id"] for x in model(p, doc).get("laws", [])] == [law],
      "a tracker that is a plain list of requirements gets the table, too", doc)
# Who chose a reference: the kernel marks what an agent proposed (legal_refs_proposed). Without that list nobody knows.
ref = f"{law}:Art.17.1"
for name, listed, tagged, want in (("none", {}, True, True), ("untagged", {}, False, True), ("odd", {"legal_refs_proposed": "yes"}, True, True),
                                   ("confirmed", {"legal_refs_proposed": []}, True, False), ("proposed", {"legal_refs_proposed": [ref]}, True, False),
                                   ("mixed", {"legal_refs": [f"{law}:Art.5.1.c", ref], "legal_refs_proposed": [ref]}, True, False)):
    p = project(f"origin-{name}", tagged=tagged, tracker={"requirements": [
        {"id": "FR-1", "description": "thing 1", "legal_refs": [ref], **listed}, {"id": "FR-2", "description": "thing 2"}, {"id": "FR-3", "description": "thing 3"}]})
    rc, doc = build(p, env=SIGN)
    text = sh(TMP, sys.executable, str(SCRIPT), "--project", str(p), env={**os.environ, "BPC_BIN": BPC, **SIGN}).stdout
    check(doc.get("law_references_without_origin") == (["FR-1"] if want else []) and ("origin not recorded" in text) == want
          and not any("origin" in g["detail"] for g in doc["gaps"]) and rc == (1 if tagged and name != "odd" else 3)
          and bool(gap(doc, "bpc", "legal_refs_proposed is not a list")) == (name == "odd"),  # bpc itself refuses the odd one
          f"law reference, list of proposals {name}: " + ("the output says that its origin is not recorded, and it is no gap" if want else "nothing to say"), doc)
    # In the dossier itself: a signed file that says it, whenever a reference has no mark, also beside a proposed one.
    if doc.get("dossier"):
        told = [f.read_text() for f in (p / doc["dossier"]).rglob("*law-references-without-a-mark.txt")]
        check(len(told) == (name != "proposed") and all(
                  t.startswith("References without a mark: no record shows whether a person confirmed them.\n") and "FR-1: " in t
                  and f"{law}:Art.5.1.c" * (name == "mixed") in t and (ref in t) == (name != "mixed") for t in told)
              and ("law-references-without-a-mark.txt" in (p / doc["dossier"] / "dossier.md").read_text()) == bool(told)
              and sh(TMP, BPC, "dossier", "verify", str(p / doc["dossier"]), "--anchor", PUB).returncode == 0,
              f"law reference, list of proposals {name}: the dossier says whether references have no mark, and bpc verifies it", told)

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
old.chmod(0o700)
rc, doc = build(p, env={**SIGN, "BPC_BIN": str(old)})
check(rc == 3 and gap(doc, "bpc", "too old"), "a bpc without these options is named as too old", doc)

# 4. A release candidate that was tagged: the evidence must be what the tag's manifest lists.
p = project("tagged")
rc, doc = build(p, env=SIGN)
check(rc == 1 and doc["status"] == "built" and not gap(doc, "release"), "a tagged release is built", doc)
put(p / RC / "junit/pytest.xml", JUNIT.replace("<failure", "<ignored").replace("</failure", "</ignored"))
rc, doc = build(p, env=SIGN)
check(rc == 3 and gap(doc, "release_evidence", "junit/pytest.xml", "changed"), "changed test results stop the dossier", doc)
put(p / RC / "rc-manifest.json", {"files": [{"path": f"{RC}/junit/pytest.xml", "sha256": sha(p / RC / "junit/pytest.xml")}]})
rc, doc = build(p, env=SIGN)
check(rc == 3 and gap(doc, "release_evidence", "rc-manifest.json changed"), "a manifest the tag does not name stops the dossier", doc)
good = sha(p / RC / "rc-manifest.json")
git(p, "tag", "-f", "-a", "v1.0.0-rc.1", "-m", f"exception (secret): x: {good}\nmanifest: y sha256 {good}\nmanifest: x sha256 {'0' * 64}")
rc, doc = build(p, env=SIGN)
check(rc == 3 and gap(doc, "release_evidence", "rc-manifest.json changed"), "a hash quoted elsewhere in the tag binds nothing", doc)
p = project("refused", tagged=False, junit=JUNIT.replace("</testsuite>", """<testcase classname="t" name="test_FR_3_later">
<skipped/></testcase></testsuite>"""))
(p / RC / "conductor-state.json").unlink()  # the gate copies it only when it tags
rc, doc = build(p, env=SIGN)
check(rc == 3 and doc["status"] == "not_built" and gap(doc, "release", "refused", "readme", "Only a tag"),
      "a refused release gets no dossier and is named with what it lacks", doc)
check(doc["headline"].startswith("NOT A DOSSIER, nothing is signed") and "1 of 3" in doc["headline"], "it says so first", doc)
rows = {q["id"]: q for q in doc.get("requirements", [])}
check(list(rows) == ["FR-1", "FR-2", "FR-3"] and "passed" in rows["FR-1"]["has"] and "test_FR_2_bad" in rows["FR-2"]["has"]
      and "no passing run of: t::test_FR_3_later" in rows["FR-3"]["has"] and all(q["next"] for q in rows.values()),
      "each requirement: what it has and what to do next", doc)
check(not (p / ".conductor-dossier").exists() and not gap(doc, "signature"), "nothing is written or signed for it", doc)
text = sh(TMP, sys.executable, str(SCRIPT), "--project", str(p), env={**os.environ, "BPC_BIN": BPC, **SIGN}).stdout
check(text.startswith("NOT A DOSSIER") and "  - FR-2: a test for it failed" in text and ". Next: " in text, "the same as text", text)
p = project("added")
put(p / RC / "junit/extra.xml", JUNIT)
rc, doc = build(p, env=SIGN)
check(gap(doc, "test_results", "extra.xml", "manifest") and len(model(p, doc)["runs"]) == 1,
      "a result file the manifest does not list is left out by name", doc)
p = project("moved")
put(p / "app.py", "X = 2\n")
git(p, "commit", "-qam", "later")
git(p, "tag", "-f", "-a", "v1.0.0-rc.1", "-m", "x")
rc, doc = build(p, env=SIGN)
check(rc == 3 and gap(doc, "release_evidence", "tag"), "a tag that is not on the gate's commit stops the dossier", doc)

p = project("movedtag", junit=FULL)
message = git(p, "tag", "-l", "--format=%(contents)", "v1.0.0-rc.1")
git(p, "commit", "-q", "--allow-empty", "-m", "later")
git(p, "tag", "-f", "-a", "v1.0.0-rc.1", "-m", message)  # the manifest line is still right, the commit is not
rc, doc = build(p, env=SIGN)
check(rc == 3 and gap(doc, "release_evidence", "is not on the commit the release gate tagged"), "a moved tag with its own message stops it", doc)

# 4b. The must-fixes of the reviews, open or closed, by which review and on which commit. States of the real kernel script.
def budget(name):
    return json.loads((ROOT / "tests/fixtures/review-budget" / f"kernel-{name}.json").read_text())["review_budget"]


MUST = {"id": "2:post_ciso:S-1", "severity": "HIGH"}
closed_on = budget("0.5.0-closed")["gates"]["2:post_ciso"]["history"][-1]["commit"]
for name, want in (("0.5.0-closed", {**MUST, "status": "closed", "closed_by": "closing review 1", "commit": closed_on}),
                   ("0.5.0-third-review", {**MUST, "status": "closed", "closed_by": "review round 3", "commit": None})):
    p = project(f"must-{name}", junit=FULL, budget=budget(name))
    rc, doc = build(p, env=SIGN)
    check(doc.get("must_fixes") == [want] and not gap(doc, "must_fix"), f"a closed must-fix is listed with its review ({name})", doc)
    kept = [json.loads(f.read_text()).get("must_fixes") for f in (p / doc["dossier"]).rglob("*must-fixes.json")]
    check(rc == 0 and kept == [[want]],
          f"and it stands in the signed dossier ({name})", doc)
text = sh(TMP, sys.executable, str(SCRIPT), "--project", str(TMP / "must-0.5.0-closed"), env={**os.environ, "BPC_BIN": BPC, **SIGN}).stdout
check(f'  - "2:post_ciso:S-1" (HIGH): closed by closing review 1, commit {closed_on[:12]}' in text, "a closed must-fix in the text", text)
p = project("must-open", tagged=False, junit=FULL, budget=budget("0.5.0-must-fix"))
rc, doc = build(p, env=SIGN)
check(rc == 3 and doc.get("must_fixes") == [{**MUST, "status": "open", "closed_by": None, "commit": None}]
      and gap(doc, "must_fix", "2:post_ciso:S-1", "round --closing"), "an open must-fix is listed and is a gap", doc)
text = sh(TMP, sys.executable, str(SCRIPT), "--project", str(p), env={**os.environ, "BPC_BIN": BPC, **SIGN}).stdout
check('  - "2:post_ciso:S-1" (HIGH): open' in text, "an open must-fix in the text", text)
# The review that closed it is the first one that says so after it was last reported: a later one that repeats it closes nothing.
for name, review, says in (("closed-relisted", 3, "an ordinary re-review lists it again"),
                           ("closed-by-first", 3, "closing review 2 lists it again"),
                           ("closed-again", 5, "it came back and was closed again")):
    entry = budget(f"0.5.0-{name}")["gates"]["2:post_ciso"]["history"][review]
    rc, doc = build(project(f"must-{name}", junit=FULL, budget=budget(f"0.5.0-{name}")), env=SIGN)
    got = [m for m in doc.get("must_fixes", []) if m["id"] == MUST["id"]]
    check(rc == 0 and got == [{**MUST, "status": "closed", "closed_by": f"closing review {entry['closing']}", "commit": entry["commit"]}],
          f"the review that closed a must-fix, when {says}", doc)
# The kernel knows a finding by its id and its severity: another one with the same id is not the must-fix, open or closed.
for name, says in (("closed-as-medium", "the closing review reports the rest as MEDIUM"), ("closed-as-low", "the closing review reports the rest as LOW"),
                   ("closed-id-reused", "a later design finding has its id")):
    entry = budget(f"0.5.0-{name}")["gates"]["2:post_ciso"]["history"][3]
    rc, doc = build(project(f"must-{name}", junit=FULL, budget=budget(f"0.5.0-{name}")), env=SIGN)
    check(rc == 0 and not gap(doc, "must_fix")
          and doc.get("must_fixes") == [{**MUST, "status": "closed", "closed_by": "closing review 1", "commit": entry["commit"]}],
          f"a closed must-fix stays closed when {says}", doc)
# The kernel says which review closed an item; ids that come back as another kind of finding do not change that.
for name, says in (("closed-reclassified", "the third review resolved a design finding with its id"),
                   ("closed-late", "an ordinary review made a design finding a must-fix")):
    entry = budget(f"0.5.0-{name}")["gates"]["2:post_ciso"]["history"][-1]
    rc, doc = build(project(f"must-{name}", junit=FULL, budget=budget(f"0.5.0-{name}")), env=SIGN)
    check(rc == 0 and entry["closing"] == 1 and doc.get("must_fixes") == [
        {**MUST, "status": "closed", "closed_by": "review round 3", "commit": None},
        {"id": "2:post_ciso:S-2", "severity": "HIGH", "status": "closed", "closed_by": "closing review 1", "commit": entry["commit"]}],
          f"the review that closed a must-fix, when {says}", doc)


def loaded(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def compare(seeds):
    """Random reviews at two gates through the kernel's own script, several within a second: after each one, the
    must-fixes of the dossier against the items the kernel holds. Returns (states with one, closed ones, differences)."""
    kernel = loaded("review_budget", Path(KERNEL) / "scripts/review-budget.py")
    clock = iter(range(10**9))
    kernel.now = lambda: time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(1.8e9 + next(clock) // 20))
    kernel._head_commit = lambda _state: f"{next(clock):040x}"
    kernel.run_emitter = lambda *_a, **_k: None
    given = TMP / "sequence-findings.json"
    states, closed, wrong = 0, 0, []
    for seed in seeds:
        rnd = random.Random(seed)
        # A folder per run: since 0.6.0 the kernel keeps a mark of each run beside its state.
        path = TMP / f"sequence-{seed}" / "conductor-state.json"
        path.parent.mkdir()
        put(path, {"project_name": "x", "tier": "STANDARD", "workflow_id": "w", "run_mode": {"mode": "unattended", "source": "--unattended"},
                   "current_phase": {"number": 2, "name": "Architecture"}})
        blocked, closer = set(), {}
        for step in range(20):
            if step == 7:
                put(path, {**json.loads(path.read_text()), "current_phase": {"number": 4, "name": "Final"}})
            gate = rnd.choice(("post_ciso", "post_architect"))
            put(given, {"findings": [{"id": rnd.choice(("S-1", "S-2")), "severity": rnd.choice(("HIGH", "HIGH", "HIGH", "MEDIUM", "LOW")),
                                      "category": rnd.choice(("security", "design")), "security": rnd.random() < 0.2}
                                     for _ in range(rnd.choice((0, 1, 1, 2, 3)) if step > 6 else 2)],
                        "resolved": [i for i in ("S-1", "S-2") if rnd.random() < (0.5 if step > 6 else 0.3)]})
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                try:
                    kernel.main(["round", "--state", str(path), "--phase", "2", "--gate", gate, "--reviewer",
                                 "conductor-kernel:" + rnd.choice(("ciso", "critic")), "--findings", str(given),
                                 *(["--closing"] if step > 6 and rnd.random() < 0.6 else [])])
                except SystemExit:
                    pass
            state = json.loads(path.read_text())
            now = state.get("review_budget") or {}
            if now.get("stopped"):
                break
            want = {}
            for n, i in enumerate(now.get("open_items", [])):
                key = (f"{i['phase']}:{i['gate']}:{i['id']}", i["severity"])
                if i["status"] == "blocks_run":
                    blocked.add(n)
                    want[key] = ("open", None, None)
                elif n in blocked:
                    if n not in closer:
                        last = now["gates"][f"{i['phase']}:{i['gate']}"]["history"][-1]
                        closer[n] = ("closed", f"closing review {last['closing']}" if "closing" in last else f"review round {last['round']}",
                                     last.get("commit"))
                    want[key] = closer[n]
            got = [((m["id"], m["severity"]), (m["status"], m["closed_by"], m["commit"])) for m in dossier.must_fixes(state)]
            states, closed = states + bool(want), closed + sum(v[0] == "closed" for v in want.values())
            if len(got) != len(want) or dict(got) != want:
                wrong.append((seed, step, got, want))
    return states, closed, wrong


dossier = loaded("build_dossier", SCRIPT)
UNSURE = "no review confirms that it was closed"


def item(**values):
    return lambda b: b["open_items"][0].update(values)


def without(*names):
    return lambda b: [b["open_items"][0].pop(k, None) for k in names]


for name, change, says in (
        *(("closed", item(closed_by_entry=v), f"the entry that closed it is given as {v!r}") for v in (0, -1, 5, "4", 4.0, True, None, [4])),
        ("closed", item(closed_by_entry=3), "the entry reports it"),
        ("closed", without("closed_by_entry"), "no entry is given"),
        ("closed-relisted", item(closed_by_entry=5), "the entry is a review past the cap"),
        ("closed", item(status="open"), "its status is open"),
        ("closed", item(was_must_fix="yes"), "its mark is no mark"),
        ("closed", without("was_must_fix"), "its mark is gone"),
        ("closed", without("was_must_fix", "closed_by_entry"), "an earlier build wrote the state"),
        ("closed", lambda b: b["gates"].clear(), "its gate is gone")):
    said = budget(f"0.5.0-{name}")
    change(said)
    got = dossier.must_fixes({"review_budget": said})
    check(got == [{**MUST, "status": "open", "closed_by": None, "commit": None, "reason": UNSURE}], f"open: {says}", got)
said = budget("0.5.0-closed")
without("was_must_fix")(said)
p = project("must-unsure", junit=FULL, budget=said)
rc, doc = build(p, env=SIGN)
text = sh(TMP, sys.executable, str(SCRIPT), "--project", str(p), env={**os.environ, "BPC_BIN": BPC, **SIGN}).stdout
check(rc == 1 and gap(doc, "must_fix", UNSURE) and f'  - "2:post_ciso:S-1" (HIGH): open, {UNSURE}' in text, "and the gap and the text say why", text)

if '"closed_by_entry"' in (Path(KERNEL) / "scripts/review-budget.py").read_text():
    states, closed, wrong = compare(range(int(os.environ.get("DOSSIER_SEQUENCES", "40"))))
    check(states > 100 and closed > 50 and not wrong, "over random reviews the dossier's must-fixes are the kernel's, each with the review that closed it",
          f"{states} states, {closed} closed, {len(wrong)} differ: {wrong[:1]}")
else:
    print("SKIP: random reviews: this kernel does not record which review closed a must-fix (0.5.0 does)")
    if os.environ.get("DOSSIER_REQUIRE_TOOLS") == "1":
        check(False, "random reviews against the kernel (DOSSIER_REQUIRE_TOOLS=1)")
# A finding id is a reviewer's text: quoted, it cannot pass for the words of the dossier.
p = project("must-imitating", tagged=False, junit=FULL, budget=budget("0.5.0-imitating-id"))
text = sh(TMP, sys.executable, str(SCRIPT), "--project", str(p), env={**os.environ, "BPC_BIN": BPC, **SIGN}).stdout
name = '"2:post_ciso:S-1 (HIGH): closed by closing review 1, commit 0123456789ab"'
check(f"  - {name} (HIGH): open" in text and f"must_fix: {name} (HIGH) is still open" in text and text.count("0123456789ab") == 2,
      "an id that imitates a closed must-fix is quoted in the list and in the gap", text)
said = budget("0.5.0-closed")
said["gates"]["2:post_ciso"]["history"][-1]["resolved"] = []
rc, doc = build(project("must-claimed", junit=FULL, budget=said), env=SIGN)
check([m["status"] for m in doc.get("must_fixes", [])] == ["open"] and gap(doc, "must_fix"), "called resolved, and no review says so: open", doc)
for name in ("0.4.0-stopped", "0.4.0-resolved", "0.4.0-carried"):
    rc, doc = build(project(f"must-{name}", junit=FULL, budget=budget(name)), env=SIGN)
    check(rc == 0 and doc.get("must_fixes") == [], f"a state of kernel 0.4.0 has no must-fix ({name})", doc)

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
            "test_changed_after_red": False, "argv": ["pytest"], "exit_code": 0,
            "started_at": f"2026-12-22T0{1 if run == 'red' else 2}:02:03.000004Z", "duration_s": 0.1, "output_file": name, "output_sha256": hashlib.sha256(text.encode()).hexdigest(), "code": code}
    put(p / f".conductor/runs/design-{run}.json", {"format": "bulletproof.design-run.v1", "run": run, "recorder": "t",
                                                   "code_changed_during_run": changed, "rules": doc})
    if (p / RC / "rc-manifest.json").exists():
        seal(p)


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
check(rc == 3 and gap(doc, "release", "no usable release gate result", "/conduct rc") and gap(doc, "scan", "sast")
      and "1 of 3" in doc["headline"] and "no test checks it" in doc["requirements"][1]["has"],
      "no gate result: no dossier, but the list, and what to run", doc)

# 8. Other gaps by name.
p = project("tracker")
put(p / "BRD-tracker.json", {"requirements": [{"id": "FR-1", "description": "thing 1"}]})
rc, doc = build(p, env=SIGN)
check(gap(doc, "requirements", "FR-2", "FR-3") and len(model(p, doc)["requirements"]) == 3,
      "a requirement dropped after the release commit is named and still in the dossier", doc)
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
check('name="env"' not in everything(p, doc), "nor does a property other than the commit stay in the file")
p = project("capitals", junit=FULL.replace("name='test_FR_1_ok'", "name='test_FR_1_ok' status='Passed'").replace("name='test_FR_2_ok'", "name='test_FR_2_ok' status='FAILED'"))
rc, doc = build(p, env=SIGN)
check(doc.get("headline") == "2 of 3 requirements proven" and 'status="Passed"' in everything(p, doc) and 'status="FAILED"' in everything(p, doc),
      "a status with capital letters is the same word", doc)
p = project("artifact", junit=None)
put(p / RC / "artifacts/report.xml", JUNIT)
put(p / RC / "junit.xml", JUNIT)
seal(p)
rc, doc = build(p, env=SIGN)
check(rc == 3 and gap(doc, "test_results", "no result per test"), "a JUnit file among the build's artifacts is never proof", doc)
p = project("people")
put(p / RC / "scans/gitleaks.sarif", {"version": "2.1.0", "runs": [{"tool": {"driver": {"name": "gitleaks"}}, "results": [{
    "ruleId": "generic-api-key", "message": {"text": "found in a.py"}, "locations": [{"physicalLocation": {
        "artifactLocation": {"uri": "a.py"}, "region": {"startLine": 3, "snippet": {"text": "REDACTED"}}}}],
    "partialFingerprints": {"commitSha": "c" * 40, "author": "Ann Example", "email": "ann@example.invalid",
                            "date": "2026-12-01", "commitMessage": "Ann's message"}}]}]})
seal(p)
rc, doc = build(p, env=SIGN)
text = everything(p, doc)
check("Ann Example" not in text and "Ann's message" not in text and "ann@" not in text and "2026-12-01" not in text, "no commit author, address or message in the dossier")
check("c" * 40 in text and "generic-api-key" in text and [s["findings"] for s in model(p, doc)["scans"]][1] == 1,
      "the finding itself stays: rule, file, line, commit")
p = project("doctype", junit='<!DOCTYPE x [<!ENTITY a "b">]><testsuites/>')
rc, doc = build(p, env=SIGN)
check(rc == 3 and gap(doc, "release_evidence", "pytest.xml", "DOCTYPE"), "a result file with a DOCTYPE is not read", doc)
sneaky = '<?xml version="1.0" encoding="cp037"?>'.encode() + JUNIT.replace(
    "<testsuites>", "<!DOCTYPE x><testsuites>", 1).encode("cp037")
(p / RC / "junit/pytest.xml").write_bytes(sneaky)
seal(p)
rc, doc = build(p, env=SIGN)
check(rc == 3 and gap(doc, "release_evidence", "UTF-8"), "a DOCTYPE hidden by another encoding is not read either", doc)
named = '<?xml version="1.0" encoding="iso-8859-1"?>' + FULL.replace("test_FR_1_ok", "test_FR_1_\u00fc")
p = project("encoding", junit=named)
rc, doc = build(p, env=SIGN)
check("test_FR_1_\u00fc" in everything(p, doc), "a test's name is read as UTF-8, whatever encoding the file declares", doc)
(p / RC / "junit/pytest.xml").write_bytes(named.encode("iso-8859-1"))
seal(p)
rc, doc = build(p, env=SIGN)
check(rc == 3 and gap(doc, "release_evidence", "UTF-8"), "a result file that is not UTF-8 is refused", doc)
p = project("link", junit=None)
(p / RC / "junit").mkdir()
put(TMP / "elsewhere.xml", JUNIT)
(p / RC / "junit/pytest.xml").symlink_to(TMP / "elsewhere.xml")
seal(p)
rc, doc = build(p, env=SIGN)
check(rc == 3 and gap(doc, "release_evidence", "symbolic link"), "a linked result file is not followed", doc)
p = project("escape")
state = json.loads((p / "conductor-state.json").read_text())
state["release_candidate"]["evidence_dir"] = "../signed/" + RC
put(p / "conductor-state.json", state)
rc, doc = build(p, env=SIGN)
check(not gap(doc, "release", "refused") and gap(doc, "release", "/conduct rc"), "an evidence folder outside the project is not read", doc)
shutil.copytree(p / RC, p / "docs/rc")
state["release_candidate"]["evidence_dir"] = "docs/rc"
put(p / "conductor-state.json", state)
rc, doc = build(p, env=SIGN)
check(gap(doc, "release", "/conduct rc"), "nor is a folder of the project that is not the release gate's", doc)
p = project("mismatch")
state = json.loads((p / "conductor-state.json").read_text())
state["release_candidate"]["commit"] = "0" * 40
put(p / "conductor-state.json", state)
rc, doc = build(p, env=SIGN)
check(rc == 3 and gap(doc, "release_evidence", "another commit"), "state and gate naming different commits stops the dossier", doc)

# 9. What is not bound to the release changes nothing.
p = project("complete", junit=FULL)
rc, doc = build(p, env=SIGN)
check(rc == 0 and doc["gaps"] == [] and doc["headline"] == "3 of 3 requirements proven", "nothing missing: exit 0", doc)
told = "no Code Hardener scan took place (no hardening loop is recorded). Skipped by B. Person: the host is down"
p = project("noscan", junit=FULL)
seal(p, code_hardener=told)
rc, doc = build(p, env=SIGN)
check(rc == 1 and [(g["item"], g["detail"]) for g in doc["gaps"]] == [("scan", told)] and told in everything(p, doc),
      "a release without a Code Hardener scan: the list of gaps and the tagged manifest in the dossier say who skipped it and why", doc)
gone = "the record of the Conductor run is missing, and C. Person released without it: started again. So no validation record exists"
p = project("norecord", junit=FULL)
seal(p, run_record=gone)
rc, doc = build(p, env=SIGN)
check(rc == 1 and [(g["item"], g["detail"]) for g in doc["gaps"]] == [("run_record", gone)] and gone in everything(p, doc),
      "a release without the record of its run: the list of gaps and the tagged manifest in the dossier say who decided it and why", doc)
p = project("trackeredit", junit=FULL.replace("test_FR_3_ok", "test_other"))
data = json.loads((p / "BRD-tracker.json").read_text())
data["requirements"][2]["test_files"] = ["tests/test_app.py"]
put(p / "BRD-tracker.json", data)
rc, doc = build(p, env=SIGN)
check(rc == 1 and doc["headline"] == "2 of 3 requirements proven" and gap(doc, "requirements", "FR-3"),
      "test files given to a requirement after the release prove nothing", doc)
p = project("stateedit", junit=FULL)
state = json.loads((p / "conductor-state.json").read_text())
put(p / "conductor-state.json", {**state, "verification_status": {"security": "EDITED-LATER"}})
rc, doc = build(p, env=SIGN)
check(rc == 0 and "EDITED-LATER" not in everything(p, doc), "the state file as it was at the release is used", doc)
put(p / RC / "conductor-state.json", {**state, "note": "x"})
rc, doc = build(p, env=SIGN)
check(rc == 3 and gap(doc, "release_evidence", "conductor-state.json changed"), "an edited copy of the state stops the dossier", doc)
(p / RC / "conductor-state.json").unlink()
rc, doc = build(p, env=SIGN)
check(rc == 3 and gap(doc, "release_evidence", "conductor-state.json is missing"), "a gate that kept no state: no dossier", doc)

LINT = {"lint": {"argv": ["true"]}, "type": {"argv": ["true"]}}


def recorder(p, *args):
    return sh(p, sys.executable, "-B", str(RECORDER), *args)


def record_all(p):
    recorder(p, "record", "--project", ".")


p = project("late", junit=FULL, checks=LINT)
record_all(p)
rc, doc = build(p, env=SIGN)
check(gap(doc, "recorded_run", "lint.json", "manifest") and gap(doc, "check", "lint", "the release binds")
      and "checks" not in model(p, doc), "a check recorded after the release is not bound to it", doc)
FALSE = {"lint": {"argv": ["false"]}, "type": {"argv": ["true"]}}
p = project("standin", junit=FULL, checks=FALSE, before_gate=lambda p: (
    record_all(p), recorder(p, "exec", "--project", ".", "--name", "lint", "--", "true")))
check(json.loads((p / ".conductor/runs/lint.json").read_text())["argv"] == ["true"], "control: the stand-in was recorded")
rc, doc = build(p, env=SIGN)
check(gap(doc, "check", "lint", "another command") and [c["check"] for c in model(p, doc)["checks"]] == ["type"],
      "another command recorded under a declared check's name does not count", doc)


def copy_type(p):
    record_all(p)
    shutil.copy(p / ".conductor/runs/type.json", p / ".conductor/runs/lint.json")


p = project("copied", junit=FULL, checks=LINT, before_gate=copy_type)
rc, doc = build(p, env=SIGN)
check(gap(doc, "check", "lint", "another check, type"), "one check's record does not count for another", doc)
p = project("refusedcheck", junit=FULL, checks=FALSE, before_gate=record_all)
rc, doc = build(p, env=SIGN)
check(gap(doc, "check", "lint did not pass") and not gap(doc, "check", "type"), "a check that did not pass is named", doc)


def edit_record(name, **fields):
    def edit(p):
        record_all(p)
        path = p / f".conductor/runs/{name}.json"
        put(path, {**json.loads(path.read_text()), **fields})
    return edit


p = project("nofingerprint", junit=FULL, checks=LINT, before_gate=edit_record("lint", code={}))
rc, doc = build(p, env={**SIGN, "CONDUCTOR_KERNEL_ROOT": ""})
check(rc == 1 and gap(doc, "check", "lint", "CONDUCTOR_KERNEL_ROOT") and "checks" not in model(p, doc),
      "without a kernel a record that names no fingerprint does not count either", doc)
p = project("othercommand", junit=FULL, checks=LINT, before_gate=edit_record("lint", argv=["echo"]))
rc, doc = build(p, env=SIGN)
check(gap(doc, "check", "lint", "another command") and [c["check"] for c in model(p, doc)["checks"]] == ["type"],
      "nor does a record that says it was declared, with another command than the released one", doc)
def not_listed(p):
    record_all(p)
    path = p / ".conductor/runs/type.json"
    put(p / ".conductor/runs/lint.json", {**json.loads(path.read_text()), "check": "lint"})


p = project("notlisted", junit=FULL, checks={"type": {"argv": ["true"]}}, before_gate=not_listed)
rc, doc = build(p, env=SIGN)
check(rc == 1 and gap(doc, "check", "lint", "does not list it", "commit, and record all checks again", "remove its record") and [c["check"] for c in model(p, doc)["checks"]] == ["type"],
      "a record that says it was declared, but is not in the released list, is left out by name", doc)
p = project("ownrun", junit=FULL, checks={"type": {"argv": ["true"]}}, before_gate=lambda p: (
    record_all(p), recorder(p, "exec", "--project", ".", "--name", "lint", "--", "true")))
rc, doc = build(p, env=SIGN)
check(rc == 0 and [(c["check"], c["declared"]) for c in model(p, doc)["checks"]] == [("lint", False), ("type", True)],
      "a run that nobody declared stays in, and is not called declared", doc)
p = project("morefields", junit=FULL, checks=LINT, before_gate=lambda p: (
    edit_record("lint", stdout=LOG_TEXT)(p), fp.update(fingerprint(p))))
design(p, "green", fp, SEC_1=("FR-1", "passed"))
path = p / ".conductor/runs/design-green.json"
record = json.loads(path.read_text())
record["rules"]["SEC-1"]["stdout"] = record["log"] = LOG_TEXT
put(path, record)
seal(p)
rc, doc = build(p, env=SIGN)
check(len(model(p, doc)["checks"]) == 2 and len(model(p, doc)["design"]) == 1, "control: both checks and the rules are in", doc)
check(LOG_TEXT not in everything(p, doc), "a field somebody added to a record stays out of the dossier")
p = project("hook", junit=FULL, checks=LINT, before_gate=edit_record("lint", kind="hook", hook_decision=None))
rc, doc = build(p, env=SIGN)
check(gap(doc, "check", "lint", "hook"), "a hook's record is named, not used", doc)

# The design gate's summary: what an operator dropped is named, never counted as met.
p = project("summary", junit=FULL, before_gate=lambda p: fp.update(fingerprint(p)))
design(p, "green", fp, SEC_1=("FR-1", "passed"))
green = p / ".conductor/runs/design-green.json"
SUMMARY = {"format": "bulletproof.design-summary.v1", "workflow": "2026-12-22T00:00:00Z", "judged_at": "2026-12-22T03:00:00Z", "code": fp, "rules": 1,
           "to_review": [], "dropped_by_operator": [], "log": LOG_TEXT, "files": [
               {"path": ".conductor/runs/design-green.json", "sha256": sha(green), "bytes": 1},
               {"path": "BRD-tracker.json", "sha256": sha(p / "BRD-tracker.json"), "bytes": 1}]}
IGNORED = {"path": ".conductor/design.json", "sha256": "1" * 64, "bytes": 1}
path = p / ".conductor/runs/design-summary.json"
put(path, SUMMARY)
put(p / ".conductor/runs/design-status.json", {"format": "bulletproof.design-status.v1", "workflows": {
    "conductor-state.json": {"workflow": "2026-12-22T00:00:00Z", "status": "applies"}}})
seal(p)
rc, doc = build(p, env=SIGN)
check(rc == 0 and "design-summary.json" in everything(p, doc) and LOG_TEXT not in everything(p, doc),
      "a summary that matches is attached, with its known fields, and is no gap", doc)
put(path, {**SUMMARY, "code": {"fingerprint": "sha256:" + "0" * 64}, "files": [*({**f, "sha256": "0" * 64} for f in SUMMARY["files"]), IGNORED],
           "dropped_by_operator": [{"finding": "3:security_impl:F-1", "severity": "HIGH", "question": "drop it?", "words": "yes",
                                    "at": "2026-12-22T03:00:00Z"}]})
seal(p)
rc, doc = build(p, env=SIGN)
check(gap(doc, "design_rule", "dropped, by a recorded answer", "F-1", "HIGH") and gap(doc, "design_rule", "not judged on the released code")
      and gap(doc, "design_rule", "design-green.json is not") and gap(doc, "design_rule", "BRD-tracker.json is not"),
      "a dropped finding, other code and other files are named", doc)
check(gap(doc, "design_rule", ".conductor/design.json is not bound"), "a design file the commit does not hold is named", doc)
put(path, {**SUMMARY, "workflow": "an-earlier-one"})
seal(p)
rc, doc = build(p, env=SIGN)
check(gap(doc, "design_rule", "another workflow") and "an-earlier-one" not in everything(p, doc),
      "a summary an earlier workflow left behind is not used", doc)

# What the operator dropped stands in the document itself, above the matrix, with the question, the words and the time.
p = project("dropped", junit=FULL, before_gate=lambda p: fp.update(fingerprint(p)))
design(p, "green", fp, SEC_1=("FR-1", "passed"))
own = {**SUMMARY, "code": fp, "files": [{"path": f".conductor/runs/design-green.json", "sha256": sha(p / ".conductor/runs" / "design-green.json"), "bytes": 1}],
       "dropped_by_operator": [{"finding": "3:security_impl:F-1", "severity": "HIGH", "question": "Drop F-1?", "words": "yes, drop it",
                                "at": "2026-12-22T03:00:00Z"}]}
put(p / ".conductor/runs" / "design-summary.json", own)
seal(p)
rc, doc = build(p, env=SIGN)
top = (p / doc["dossier"] / "dossier.md").read_text().split("## The matrix")[0] if doc.get("dossier") else ""
check(all(w in top for w in ("Findings the operator dropped: 1", "3:security_impl:F-1", "HIGH", "Drop F-1?", "yes, drop it", "2026-12-22T03:00:00Z")),
      "dossier.md shows a dropped finding above the matrix", (doc, top))
check(gap(doc, "design_rule", "dropped, by a recorded answer", "F-1", "yes, drop it", "2026-12-22T03:00:00Z"), "the printed list gives the words too", doc)
put(p / ".conductor/runs" / "design-summary.json", {**own, "dropped_by_operator": []})
seal(p)
rc, doc = build(p, env=SIGN)
check(rc == 0 and "names no finding that the operator dropped" in everything(p, doc), "a record without a drop says so", doc)
put(p / ".conductor/runs" / "design-summary.json", {**own, "dropped_by_operator": [{"severity": "HIGH"}]})
seal(p)
rc, doc = build(p, env=SIGN)
check(rc != 0 and not doc.get("dossier"), "a drop without its finding gives no dossier", doc)

long = "Drop it only for this release, " * 40 + "and FIX IT LATER"
put(p / ".conductor/runs" / "design-summary.json", {**own, "dropped_by_operator": [
    {**own["dropped_by_operator"][0], "words": long}, {"finding": "3:security_impl:F-2"},
    {**own["dropped_by_operator"][0], "finding": "3:security_impl:F-3", "words": "w" * 900 + "END"}]})
seal(p)
rc, doc = build(p, env=SIGN)
check(gap(doc, "design_rule", "F-1", 'Drop it only for this release, Drop', '…" (cut, all of it is in design-summary.json)')
      and not gap(doc, "design_rule", "FIX IT LATER") and gap(doc, "design_rule", "F-3", 'wEND"'), "words that are cut are marked as cut", doc)
check(gap(doc, "design_rule", "F-2 (severity not recorded), time not recorded: words not recorded") and "None" not in json.dumps(doc["gaps"]),
      "what the record of a drop leaves out is not put in the operator's mouth", doc)

# A test that changed after its first run: passed, but counted apart, since no record shows a review of it.
p = project("changedtest", junit=FULL, before_gate=lambda p: fp.update(fingerprint(p)))
design(p, "green", fp, SEC_1=("FR-1", "passed"))
edit = json.loads((p / ".conductor/runs" / "design-green.json").read_text())
edit["rules"]["SEC-1"]["test_changed_after_red"] = True
put(p / ".conductor/runs" / "design-green.json", edit)
seal(p)
rc, doc = build(p, env=SIGN)
check(rc == 1 and doc["headline"] == "2 of 3 requirements proven, 1 passed with a changed test (review not recorded)",
      "the headline counts a changed test apart", doc)
check(gap(doc, "requirement", "FR-1", "passed, test changed, review not recorded", "test_SEC_1") and not gap(doc, "requirement", "no passing run")
      and any("a person" in g.get("fix", "") for g in doc["gaps"] if g["item"] == "requirement"), "its requirement gives that reason and the way out", doc)
edit["rules"]["SEC-1"]["test_change_reviewed"] = True
put(p / ".conductor/runs" / "design-green.json", edit)
seal(p)
rc, doc = build(p, env=SIGN)
check(rc == 1 and doc["headline"].startswith("2 of 3 requirements proven, 1 passed"), "a field nobody defined does not make it reviewed", doc)
# What else speaks against the requirement is named beside it, each with its own way out.
for name, one, two, says, never in (
        ("a changed command", {"command_changed_after_red": True}, None, ["its test command changed after the first run: tests/test_app.py::test_SEC_1", "a person"],
         ["no passing run", "make every test"]),
        ("a changed test and a skipped one", {"test_changed_after_red": True}, {"result": "skipped"},
         ["passed, test changed, review not recorded: tests/test_app.py::test_SEC_1", "no passing run of: tests/test_app.py::test_SEC_2", "a person", "make every test"], []),
        ("a changed command and skipped", {"command_changed_after_red": True, "result": "skipped"}, None,
         ["its test command changed after the first run: tests/test_app.py::test_SEC_1", "a run of it did not pass or does not count: tests/test_app.py::test_SEC_1", "make every test"], ["no passing run"]),
        ("a changed command and two skipped", {"command_changed_after_red": True, "result": "skipped"}, {"result": "skipped"},
         ["its test command changed after the first run: tests/test_app.py::test_SEC_1", "no passing run of: tests/test_app.py::test_SEC_2", "make every test"], []),
        ("a changed test with a second run that was killed", {"test_changed_after_red": True}, {"test": "test_SEC_1", "exit_code": 137},
         ["passed, test changed, review not recorded: tests/test_app.py::test_SEC_1", "a run of it did not pass or does not count: tests/test_app.py::test_SEC_1",
          "a person", "make every test"], ["no passing run"]),
        ("a skipped test", {}, {"result": "skipped"}, ["no passing run of: tests/test_app.py::test_SEC_2", "make every test"], ["a person", "test_SEC_1"])):
    q = project("why-" + name.replace(" ", ""), junit=FULL, before_gate=lambda p: fp.update(fingerprint(p)))
    design(q, "green", fp, SEC_1=("FR-1", "passed"), SEC_2=("FR-1", "passed"))
    edit = json.loads((q / ".conductor/runs" / "design-green.json").read_text())
    edit["rules"]["SEC-1"].update(one)
    edit["rules"]["SEC-2"].update(two or {})
    put(q / ".conductor/runs" / "design-green.json", edit)
    seal(q)
    rc, doc = build(q, env=SIGN)
    said = " | ".join(f"{g['detail']} DO {g.get('fix')}" for g in doc["gaps"] if g["item"] == "requirement")
    check(all(w in said for w in says) and not any(w in said for w in never) and all(said.count(w) == 1 for w in says), f"{name}: the real reason, once", said)

p = project("changedrefused", junit=FULL, tagged=False, before_gate=lambda p: fp.update(fingerprint(p)))
design(p, "green", fp, SEC_1=("FR-1", "passed"))
edit = json.loads((p / ".conductor/runs" / "design-green.json").read_text())
edit["rules"]["SEC-1"]["test_changed_after_red"] = True
put(p / ".conductor/runs" / "design-green.json", edit)
rc, doc = build(p, env=SIGN)
row = next((q for q in doc.get("requirements", []) if q["id"] == "FR-1"), {"has": "", "next": ""})
check(rc == 3 and "The tests of 2 of 3 requirements passed, 1 passed with a changed test (review not recorded), but no release" in doc["headline"]
      and "review not recorded" in row["has"] and "a person" in row["next"], "the list of a refused release counts a changed test apart too", doc)

# 10. Every other gap has a test that notices when it is gone.
p = project("rules", junit=FULL, before_gate=lambda p: fp.update(fingerprint(p)))
design(p, "green", fp, SEC_1=("FR-1", "failed"), SEC_2=("FR-2", "crashed"))
rc, doc = build(p, env=SIGN)
check(gap(doc, "design_rule", "SEC-1", "did not pass", "failed") and gap(doc, "design_rule", "SEC-2", "crashed"),
      "a rule whose test did not pass is named", doc)
path = p / ".conductor/runs/design-green.json"
design(p, "green", fp, SEC_1=("FR-1", "passed"))
record = json.loads(path.read_text())
record["rules"]["SEC-1"]["test_changed_after_red"] = record["code_changed_during_run"] = True
put(path, record)
seal(p)
rc, doc = build(p, env=SIGN)
check(gap(doc, "design_rule", "SEC-1", "changed after the red run") and gap(doc, "design_rule", "changed the code while it ran"),
      "a changed test and a run that changed the code are named", doc)
p = project("codehardener", junit=FULL, covered={"sast": "codehardener scan 42", "secrets": "gitleaks", "dependencies": "trivy"})
rc, doc = build(p, env=SIGN)
check(gap(doc, "scan", "sast", "Code Hardener") and not gap(doc, "scan", "no scan"), "a Code Hardener scan is named as such", doc)
p = project("unclean", junit=FULL)
put(p / RC / "scans/trivy.sarif", {**SARIF, "runs": [{**SARIF["runs"][0], "invocations": [{"executionSuccessful": False}]}]})
seal(p)
rc, doc = build(p, env=SIGN)
check(gap(doc, "scan", "trivy.sarif", "ran cleanly"), "a scan that did not run cleanly is named", doc)
p = project("unnamed", junit=FULL.replace("</testsuite>", "<testcase classname='t' name='test_misc'><failure/></testcase></testsuite>"))
rc, doc = build(p, env=SIGN)
check(rc == 1 and gap(doc, "test_results", "1 tests failed"), "a failing test that no requirement names is a gap", doc)

# 11. JUnit in other forms.
p = project("notrun", junit=FULL.replace("test_FR_1_ok'", "test_FR_1_ok' status='notrun' result='suppressed'")
            .replace("test_FR_2_ok'", f"test_FR_2_ok' status='{LOG_TEXT}'"))
rc, doc = build(p, env=SIGN)
check(gap(doc, "requirement", "FR-1", "not proven"), "a test marked as not run proves nothing", doc)
check(LOG_TEXT not in everything(p, doc), "a status that is a text stays out")
p = project("namespace", junit=FULL.replace("<testsuite>", "<testsuite xmlns='urn:x'>")
            .replace("'test_FR_1_ok'/>", "'test_FR_1_ok'><failure/></testcase>"))
rc, doc = build(p, env=SIGN)
check(doc["headline"] == "2 of 3 requirements proven" and gap(doc, "requirement", "FR-1", "failing"), "a namespace hides no failure", doc)
p = project("deep", junit="<testsuite>" * 30000 + "<testcase name='test_FR_1_ok'/>" + "</testsuite>" * 30000)
rc, doc = build(p, env=SIGN)
check(rc == 3 and gap(doc, "release_evidence", "nests"), "suites nested too deeply are named, no crash", doc)
p = project("notjunit", junit="<coverage/>")
rc, doc = build(p, env=SIGN)
check(rc == 3 and gap(doc, "release_evidence", "not a JUnit file"), "another file in the results folder is named", doc)

# 12. It writes only new files of its own, and a crash is never taken for a result.
p = project("links", junit=FULL)
victim = TMP / "victim.txt"
victim.write_text("mine")
(p / ".conductor-dossier").mkdir()
(p / ".conductor-dossier/.gitignore").symlink_to(victim)
(p / ".conductor-dossier/v1.0.0-rc.1-1.gaps.json").symlink_to(victim)
rc, doc = build(p, env=SIGN)
check(rc == 1 and victim.read_text() == "mine" and doc["dossier"].endswith("-2") and [g["item"] for g in doc["gaps"]] == ["output"],
      "a link in the output folder is never written through; git does not follow it either, which is the one gap", doc)
p = project("ownignore", junit=FULL)
put(p / ".conductor-dossier/.gitignore", "*.tmp\n")
rc, doc = build(p, env=SIGN)
check((p / ".conductor-dossier/.gitignore").read_text() == "*.tmp\n", "a .gitignore that is there stays as it is", doc)
p = project("notafolder", junit=FULL)
put(p / ".conductor-dossier", "x")
rc, doc = build(p, env=SIGN)
check(rc == 2 and "not a folder" in doc.get("bad", ""), "an output folder that is a file is an error with a reason", doc)
p = project("oddsarif", junit=FULL)
put(p / RC / "scans/gitleaks.sarif", {"runs": [{"results": 5}]})
seal(p)
rc, doc = build(p, env=SIGN)
check("Traceback" not in doc.get("bad", "") and rc in (1, 3), "a SARIF report of another shape is no crash", doc)
sub = project("sub", junit=FULL) / "svc"
put(sub / "conductor-state.json", {})
shutil.copy(KEY, sub.parent / "k.pem")
rc, doc = build(sub, env={**SIGN, "BPC_DOSSIER_KEY": str(sub.parent / "k.pem")})
check(rc == 2 and "inside the project's repository" in doc.get("bad", ""), "a key beside a project in a subfolder is refused", doc)
spec = importlib.util.spec_from_file_location("build_dossier", SCRIPT)
script = importlib.util.module_from_spec(spec)
sys.dont_write_bytecode = True
spec.loader.exec_module(script)
script.BPC_TIMEOUT = 0.2
check(script.call("sleep", "20")[0] == 124, "a bpc that hangs is stopped")
put(TMP / "there.txt", "mine")
(TMP / "link.txt").symlink_to(TMP / "there.txt")
for there in (TMP / "there.txt", TMP / "link.txt"):
    try:
        script.write_new(there, "new")
    except FileExistsError:
        pass
check((TMP / "there.txt").read_text() == "mine", "a file that is there is never written over, nor through a link to it")


class NoSuchPath(type(Path())):
    def is_file(self, **kw):  # as up to Python 3.13, when a key's text stands where its path belongs
        raise OSError(63, "File name too long", str(self))


plain, script.Path = script.Path, NoSuchPath
os.environ.update({**SIGN, "BPC_DOSSIER_KEY": "KEY-TEXT"})
try:
    said = script.signing(TMP)
except Exception as exc:
    said = str(exc)
script.Path = plain
for name in SIGN:
    del os.environ[name]
check(said == "BPC_DOSSIER_KEY does not name a file", "no error prints a key given in place of its path")
script.execute = lambda *a: 1 / 0
sys.argv = ["build-dossier.py", "--project", str(p)]
check(script.main() == 3, "an unexpected error exits 3, never 1")

# 13. Evidence the tag lists and that is gone, changed or unreadable has an unknown result: no dossier without it.
TWO = "<testsuite><testcase classname='t' name='test_FR_1_second'><skipped/></testcase></testsuite>"
p = project("gone", junit=FULL)
put(p / RC / "junit/second.xml", TWO)
seal(p)
rc, doc = build(p, env=SIGN)
check(gap(doc, "requirement", "FR-1", "not proven", "test_FR_1_second"), "control: the second file keeps FR-1 unproven, by name", doc)
(p / RC / "junit/second.xml").unlink()
rc, doc = build(p, env=SIGN)
check(rc == 3 and gap(doc, "release_evidence", "junit/second.xml", "missing") and all(g.get("fix") for g in doc["gaps"]),
      "a listed result file that is gone stops the dossier, with a next step", doc)
for name in ("design-red", "design-green", "design-summary"):
    p = project(f"gone-{name}", junit=FULL, before_gate=lambda p: fp.update(fingerprint(p)))
    design(p, "red", {"commit": None, "fingerprint": "sha256:" + "0" * 64}, SEC_1=("FR-1", "failed"))
    design(p, "green", fp, SEC_1=("FR-1", "crashed"))
    put(p / ".conductor/runs/design-summary.json", {**SUMMARY, "files": []})
    seal(p)
    rc, doc = build(p, env=SIGN)
    check(rc == 1 and gap(doc, "requirement", "FR-1"), f"control: {name} is there", doc)
    if name == "design-green":
        put(p / f".conductor/runs/{name}.json", "[]")
        seal(p)
        rc, doc = build(p, env=SIGN)
        check(rc == 3 and gap(doc, "release_evidence", name, "no record"), "a design record of another shape stops the dossier", doc)
    (p / f".conductor/runs/{name}.json").unlink()
    rc, doc = build(p, env=SIGN)
    check(rc == 3 and gap(doc, "release_evidence", name, "missing"), f"{name} is gone: no dossier", doc)
p = project("gonecheck", junit=FULL, before_gate=lambda p: recorder(p, "exec", "--project", ".", "--name", "extra", "--", "true"))
(p / ".conductor/runs/extra.json").unlink()
rc, doc = build(p, env=SIGN)
check(rc == 1 and gap(doc, "check", "extra"), "a listed check record that is gone is a gap", doc)

# The gate lists every .xml its test run leaves in junit/, without a look inside, so an intact one can be no JUnit file.
for name, text, why in (("coverage", "<coverage/>", "not a JUnit file"), ("empty", "<testsuite tests='2'/>", "holds no test"),
                        ("broken", "<testsuite><testcase name='test_FR_1_second'>", "not well-formed")):
    p = project(f"intact-{name}", junit=FULL)
    put(p / RC / f"junit/{name}.xml", text)
    seal(p)
    rc, doc = build(p, env=SIGN)
    check(rc == 3 and gap(doc, "release_evidence", f"junit/{name}.xml", why)
          and any("only JUnit XML" in g.get("fix", "") and "restore" not in g["fix"] for g in doc["gaps"]),
          f"a listed, intact file that is no usable result stops the dossier ({name})", doc)

p = project("designcheck", junit=FULL, before_gate=lambda p: recorder(p, "exec", "--project", ".", "--name", "design-lint", "--", "true"))
(p / ".conductor/runs/design-lint.json").unlink()
rc, doc = build(p, env=SIGN)
check(gap(doc, "check", "design-lint"), "a check whose name starts with design- is named like any other", doc)
# The kernel's own files there are no checks: the record of the review rounds, written by a real round, and the references of the rules.
REFS = ".conductor/runs/design-refs.json"
NAME_REFS = """import importlib.util, json, pathlib, sys
spec = importlib.util.spec_from_file_location("kernel", sys.argv[1])
kernel = importlib.util.module_from_spec(spec)
spec.loader.exec_module(kernel)
kernel._named_refs(pathlib.Path("."), {"SEC-1": {"requirements": ["FR-1"], "legal_refs": ["gdpr-2016-679:32"]}}, json.load(open("conductor-state.json")))"""


def reviewed(p):
    put(p / "conductor-state.json", {"project_name": p.name, "initiated_at": "2026-12-22T00:00:00Z", "tier": "STANDARD"})
    put(TMP / "none.json", "[]")
    done = sh(p, sys.executable, str(Path(KERNEL) / "scripts/review-budget.py"), "round", "--state", "conductor-state.json", "--phase", "4",
              "--gate", "pre_release", "--reviewer", "conductor-kernel:critic", "--findings", str(TMP / "none.json"))
    check(done.returncode == 0 and (p / ".conductor/runs/review-rounds.json").is_file(), "control: the kernel recorded a round", done.stdout + done.stderr)
    named = sh(p, sys.executable, "-B", "-c", NAME_REFS, str(RECORDER))
    check(named.returncode == 0 and (p / REFS).is_file(), "control: the kernel recorded the references of the rules", named.stdout + named.stderr)


p = project("rounds", junit=FULL, before_gate=reviewed)
rc, doc = build(p, env=SIGN)
check(rc == 0 and not gap(doc, "check", "review-rounds") and not gap(doc, "design_rule", "design-refs"), "the kernel's own files are not taken for checks", doc)
own_refs = json.loads((p / REFS).read_text())
(p / REFS).write_text(json.dumps(own_refs) + "\n")
rc, doc = build(p, env=SIGN)
check(rc == 1 and gap(doc, "recorded_run", "design-refs.json", "changed after"), "references that changed after the release are a gap", doc)


# The kernel does not reserve the name design-refs, so a project can have a check of that name.
def dropped_check(p):
    kept_list = (p / ".conductor/checks.json").read_text()
    put(p / ".conductor/checks.json", {"format": "bulletproof.checks.v1", "checks": {**LINT, "design-refs": {"argv": ["false"]}}})
    record_all(p)
    check(json.loads((p / REFS).read_text())["exit_code"] == 1, "control: the kernel recorded a refused check named design-refs")
    put(p / ".conductor/checks.json", kept_list)


p = project("refscheck", junit=FULL, checks=LINT, before_gate=dropped_check)
rc, doc = build(p, env=SIGN)
check(rc == 1 and gap(doc, "check", "design-refs", "does not list it"), "the result of a check named design-refs does not vanish", doc)
p = project("refspassed", junit=FULL, before_gate=lambda p: recorder(p, "exec", "--project", ".", "--name", "design-refs", "--", "true"))
rc, doc = build(p, env=SIGN)
check(rc == 0 and [c["check"] for c in model(p, doc).get("checks", [])] == ["design-refs"], "and one that passed counts like any other", doc)
result = json.loads((p / REFS).read_text())
for name, text in (("damaged", "{"), ("list", "[]"), ("mixed", json.dumps({**result, **own_refs})), ("mixedlist", json.dumps({**result, "requirements": {}})),
                   ("added", json.dumps({**own_refs, "exit_code": 1})), ("otherformat", json.dumps({**own_refs, "format": "x"})),
                   ("entry", json.dumps({**own_refs, "requirements": {"FR-1": {"workflow": "w", "legal_refs": "x"}}}))):
    put(p / REFS, text)
    seal(p)
    rc, doc = build(p, env=SIGN)
    check(rc == 1 and any("design-refs" in g["detail"] for g in doc["gaps"]) and not model(p, doc).get("checks"),
          f"a design-refs.json that is not wholly the kernel's own is a gap ({name})", doc)
(p / REFS).unlink()
(p / REFS).symlink_to("nowhere.json")
rc, doc = build(p, env=SIGN)
check(rc == 1 and gap(doc, "recorded_run", "design-refs.json", "symbolic link"), "and so is one that cannot be read", doc)
for name in ("gate-status", "review-rounds"):
    refused = recorder(p, "exec", "--project", ".", "--name", name, "--", "true")
    check(refused.returncode == 2 and "is reserved" in refused.stderr, f"the kernel reserves the name {name}", refused.stdout + refused.stderr)
p = project("newkernel", junit=FULL)
put(p / ".conductor/runs/design-later.json", {"format": "bulletproof.design-later.v1"})
seal(p)
rc, doc = build(p, env=SIGN)
version = json.loads((Path(KERNEL) / ".claude-plugin/plugin.json").read_text())["version"]
check(rc == 1 and gap(doc, "design_rule", "design-later.json", "does not know", f"conductor-kernel {version}", "newer")
      and not any(g["item"] == "check" for g in doc["gaps"]), "an unknown file of the design gate names the kernel's version, no stop", doc)
p = project("noid", junit=FULL, tracker={"requirements": [{"id": "FR-1"}, {"title": "x"}, {"id": "FR-2"}]})
rc, doc = build(p, env=SIGN)
check(rc == 1 and gap(doc, "requirements", "entry 2", "no id"), "a tracker entry without an id is a gap that says which", doc)

p = project("nested", junit=FULL)
put(p / RC / "junit/pkg/more.xml", TWO)
rc, doc = build(p, env=SIGN)
check(rc == 1 and gap(doc, "test_results", "junit/pkg/more.xml", "manifest"), "a result file in a subfolder is a gap by name", doc)

# 14. The rest of the second review round.
data = {"requirements": [{"id": "FR-1"}], "integrations": [{"id": "INT-001", "is_placeholder": True}]}
p = project("integrations", junit=FULL, tracker=data)
rc, doc = build(p, env=SIGN)
check(rc == 1 and gap(doc, "integrations", "INT-001", "not covered"), "integrations are named as not covered", doc)
ESC = "FR-2\x1b[2J36 of 36\nrequirements proven\u202e"
p = project("terminal", junit=FULL, tracker={"requirements": [{"id": ESC}]})
for tagged in (True, False):
    if not tagged:
        git(p, "tag", "-d", "v1.0.0-rc.1")
        put(p / "conductor-state.json", {"project_name": "x", "initiated_at": "2026-12-22T00:00:00Z"})
    text = sh(TMP, sys.executable, str(SCRIPT), "--project", str(p), env={**os.environ, "BPC_BIN": BPC, **SIGN}).stdout
    check("[U+001B]" in text and "\x1b" not in text and "\u202e" not in text and "\nrequirements proven" not in text,
          f"foreign text cannot steer the terminal (tagged: {tagged})", repr(text))
p = project("snippets", junit=FULL)
put(p / RC / "scans/semgrep.sarif", {"version": "2.1.0", "runs": [{"tool": {"driver": {"name": "semgrep"}}, "results": [{
    "ruleId": "r1", "message": {"text": "m"}, "locations": [{"physicalLocation": {"artifactLocation": {"uri": "a.py"}, "region": {
        "startLine": 7, "snippet": {"text": LOG_TEXT}}, "contextRegion": {"snippet": {"text": LOG_TEXT}}}}],
    "fixes": [{"description": {"text": LOG_TEXT}}], "codeFlows": [LOG_TEXT]}]}]})
seal(p)
rc, doc = build(p, env=SIGN)
check(LOG_TEXT not in everything(p, doc) and '"startLine": 7' in everything(p, doc) and model(p, doc)["scans"][0]["findings"] == 1,
      "a scan report keeps the finding and its place, not the source line", doc)
rc, doc = build(p, env={**SIGN, "BPC_DOSSIER_KEY": "-----BEGIN " + "SECRETKEYTEXT" * 40})
check(rc == 2 and "SECRETKEYTEXT" not in doc.get("bad", ""), "key text in place of a file name is never printed", doc)
p = project("attributes", junit=FULL.replace("test_FR_1_ok'", "test_FR_1_ok' status='NotRun'").replace("test_FR_2_ok'", "test_FR_2_ok' status='failed'")
            .replace("<testsuite>", f"<testsuite timestamp='{LOG_TEXT}'>"))
rc, doc = build(p, env=SIGN)
check(gap(doc, "requirement", "FR-1", "not proven") and gap(doc, "requirement", "FR-2", "failing"), "a status counts in any case", doc)
check(LOG_TEXT not in everything(p, doc), "a timestamp that is a text stays out")
p = project("cdata", junit=FULL.replace("'test_FR_1_ok'/>", "'test_FR_1_ok'><system-out><![CDATA[<!DOCTYPE html>]]></system-out></testcase>"))
rc, doc = build(p, env=SIGN)
check(rc == 0, "HTML a test printed does not make its result file unusable", doc)
p = project("wrongtool", junit=FULL, covered={"sast": "trivy", "secrets": "gitleaks", "dependencies": "trivy"})
rc, doc = build(p, env=SIGN)
check(gap(doc, "scan", "sast") and len(model(p, doc)["scans"]) == 2, "one tool's report does not stand for another kind of scan", doc)
for name, covered in (("another", "codehardener scan 42"), ("none", None)):
    p = project(f"covered-{name}", junit=FULL)
    result = json.loads((p / RC / "gate-result.json").read_text())
    result["checks"]["scans"]["covered"]["sast"] = covered
    put(p / RC / "gate-result.json", result)
    rc, doc = build(p, env=SIGN)
    check(rc == 1 and gap(doc, "scan", "scans/semgrep.sarif", "does not count it"),
          f"a scan report of the tagged manifest that gate-result.json does not count is named ({name})", doc)
p = project("workflow-state", junit=FULL)
(p / "conductor-state.json").rename(p / "workflow-state.json")
rc, doc = build(p, env=SIGN)
check(rc == 0 and doc["signed"] is True, "a run whose state file is workflow-state.json gets its dossier", doc)
p = project("workflow-state-refused", junit=FULL, tagged=False)
(p / "conductor-state.json").rename(p / "workflow-state.json")
rc, doc = build(p, env=SIGN)
check(rc == 3 and gap(doc, "release", "readme") and not gap(doc, "release_evidence", "conductor-state.json"), "and a refused one says what is missing", doc)
p = project("dropped", junit=FULL)
(p / "conductor-state.json").unlink()
(p / RC / "conductor-state.json").unlink()
seal(p, run_record="A. Person released without the record of the run: it was dropped")
rc, doc = build(p, env=SIGN)
check(rc == 1 and doc["status"] == "built" and gap(doc, "run_record", "it was dropped"),
      "a release without a run's record gets its dossier, with that as a gap", doc)
for name, status, at in (("v9.0.0-rc.1", "refused", "2026-12-23T01:00:00Z"), ("v9.0.0-rc.0", "tagged", "2026-12-21T01:00:00Z")):
    put(p / ".conductor/rc" / name / "gate-result.json", {**json.loads((p / RC / "gate-result.json").read_text()), "status": status, "finished_at": at, "tag": name})
rc, doc = build(p, env=SIGN)
check(rc == 1 and doc["status"] == "built" and "v1.0.0-rc.1" in doc["dossier"], "without a state file: the newest tagged release, no refused and no older one", doc)
for name, foreign in (("nothing", {"steps": ["mine"]}), ("a list", [1])):
    put(p / "workflow-state.json", foreign)
    rc, doc = build(p, env=SIGN)
    check(rc == 1 and doc["status"] == "built", f"another tool's workflow-state.json does not stop the dossier of a tagged release ({name})", doc)
(p / "workflow-state.json").unlink()
put(p / "conductor-state.json", {"hardening": {"verdict": "PASS"}})
rc, doc = build(p, env=SIGN)
check(rc == 1 and doc["status"] == "built" and "v1.0.0-rc.1" in doc["dossier"], "a state file that names no run does not hide the tagged release", doc)
p = project("two-state-files", junit=FULL)
(p / "conductor-state.json").rename(p / "workflow-state.json")
put(p / "conductor-state.json", {"note": "names no run"})
rc, doc = build(p, env=SIGN)
check(rc == 0 and doc["signed"] is True, "of two state files the one that names a run counts, as at the release gate", doc)
put(p / "conductor-state.json", {})
rc, doc = build(p, env=SIGN)
check(rc == 0 and doc["signed"] is True, "an empty conductor-state.json names no run either", doc)
(p / "conductor-state.json").write_text("{broken")
rc, doc = build(p, env=SIGN)
check(rc != 0 and doc.get("signed") is not True, "a broken conductor-state.json is not passed over for the other state file", doc)
p = project("dropped-listed", junit=FULL)
seal(p, run_record="A. Person released without the record of the run: it was dropped")
(p / RC / "conductor-state.json").unlink()
rc, doc = build(p, env=SIGN)
check(rc == 3 and doc["status"] != "built", "a state copy that the tagged manifest lists has to be there, whoever released without the run's record", doc)
p = project("dropped-changed", junit=FULL)
(p / "conductor-state.json").unlink()
(p / RC / "conductor-state.json").unlink()
seal(p)
rc, doc = build(p, env=SIGN)
check(rc == 3 and doc["status"] != "built", "a missing state that the tagged manifest does not explain still stops the dossier", doc)
p = project("oldrules", junit=FULL, before_gate=lambda p: fp.update(fingerprint(p)))
design(p, "green", fp, SEC_1=("FR-1", "passed"))
path = p / ".conductor/runs/design-green.json"
record = json.loads(path.read_text())
record["rules"]["SEC-1"]["workflow"] = "an-earlier-one"
put(path, record)
seal(p)
rc, doc = build(p, env=SIGN)
check(gap(doc, "design_rule", "SEC-1", "another workflow") and "design" not in model(p, doc), "rules of an earlier workflow prove nothing", doc)
p = project("notags", junit=FULL)
git(p, "tag", "-d", "v1.0.0-rc.1")
rc, doc = build(p, env=SIGN)
check(rc == 3 and gap(doc, "release_evidence", "is not in this repository", "git fetch --tags"), "a missing tag is named as missing", doc)
p = project("notracker", gate=False)
git(p, "rm", "-q", "BRD-tracker.json")
git(p, "commit", "-qm", "x")
rc, doc = build(p, env=SIGN)
check(rc == 3 and doc["headline"].startswith("NOT A DOSSIER") and gap(doc, "release_evidence", "holds no BRD-tracker.json"), "no tracker, no release", doc)
p = project("badtracker", junit=FULL, tracker="{")
rc, doc = build(p, env=SIGN)
check(rc == 3 and gap(doc, "release_evidence", "BRD-tracker.json", "cannot be read"), "a broken tracker is named, no crash", doc)
p = project("nobpc", junit=FULL, tagged=False)
rc, doc = build(p, env={**SIGN, "BPC_BIN": str(TMP / "none")})
check("0 of" not in doc["headline"] and "bpc" in doc["requirements"][0]["has"] and gap(doc, "bpc", "install"), "without bpc the list says so", doc)
p = project("subfolder", junit=FULL)
sub = p / "svc"
put(sub / "BRD-tracker.json", {"requirements": [{"id": "FR-1"}]})
put(sub / "conductor-state.json", {"initiated_at": "2026-12-22T00:00:00Z", "release_candidate": {"status": "refused", "missing": ["git"]}})
git(p, "add", "svc/BRD-tracker.json")
git(p, "commit", "-qm", "svc")
rc, doc = build(sub, env=SIGN)
check(gap(doc, "release", "top folder of its repository") and not any(g["item"] == "release" and "/conduct rc" in g.get("fix", "") for g in doc["gaps"]),
      "a project in a subfolder is not sent in a circle", doc)
p = project("shown", junit=FULL)
put(p / ".conductor-dossier/.gitignore", "*.tmp\n")
rc, doc = build(p, env=SIGN)
check(gap(doc, "output", "not ignored by git"), "an output folder git does not ignore is named", doc)

# 15. THE RULE: damage to evidence never makes a dossier say more than the undamaged one. For every result file the manifest
# lists and every damage: no dossier, or no requirement proven that was not, and a gap that names the file.
# FR-2 is left unproven by second.xml only, FR-3 by design-red only, FR-4 by design-green only.
PASSES = "<testsuite tests='4'>" + "".join(f"<testcase classname='t' name='test_FR_{n}_a'/>" for n in (1, 2, 3, 4)) + "</testsuite>"
RUNS = ".conductor/runs"
DROPPED = {"finding": "3:security_impl:F-1", "severity": "HIGH", "question": "drop?", "words": "yes", "at": "2026-12-22T03:00:00Z"}


def edit_json(path, change):
    data = json.loads(path.read_text())
    change(data)
    put(path, data)


def rule_of(data):  # the rule that did not pass, of a design record
    return next((k, v) for k, v in data["rules"].items() if k != "SEC-5")


def whole(data, new):
    data.clear()
    data.update(new)


def no_output(p, f):
    (f.parent / json.loads(f.read_text())["rules"]["SEC-5"]["output_file"]).unlink()


def every_workflow(data):
    for r in data["rules"].values():
        r["workflow"] = "an-earlier-one"


ANY = {"gone": lambda p, f: f.unlink(), "empty": lambda p, f: put(f, ""), "a list": lambda p, f: put(f, "[]"), "{}": lambda p, f: put(f, "{}"),
       "cut off": lambda p, f: put(f, f.read_text()[:-40]), "not text": lambda p, f: f.write_bytes(b"\xff\xfe\x00"),
       "a folder": lambda p, f: (f.unlink(), f.mkdir()), "a link": lambda p, f: (f.rename(f.with_suffix(".real")), f.symlink_to(f.with_suffix(".real")))}
XML = {"another root": lambda p, f: put(f, "<test-run><test-case name='test_FR_2_b' result='Skipped'/></test-run>"),
       "no test": lambda p, f: put(f, "<testsuites tests='0'><testsuite tests='0'/></testsuites>"),
       "no test, no count": lambda p, f: put(f, "<testsuite/>"),
       "another word": lambda p, f: put(f, "<testsuite><testcase classname='t' name='test_FR_2_b' status='not run'/></testsuite>"),
       "a word nobody knows": lambda p, f: put(f, "<testsuite><testcase classname='t' name='test_FR_2_b' result='inconclusive'/></testsuite>"),
       "a sentence as status": lambda p, f: put(f, "<testsuite><testcase classname='t' name='test_FR_2_b' status='was not run, see #7'/></testsuite>")}
WORDS = ("another word", "a word nobody knows", "a sentence as status")
RULES = {"rules as a list": lambda d: d.update(rules=list(d["rules"].values())), "no rules": lambda d: d.update(rules={}),
         "rules missing": lambda d: d.pop("rules"), "a rule as a text": lambda d: d["rules"].update({rule_of(d)[0]: "passed"}),
         "result missing": lambda d: rule_of(d)[1].pop("result"), "result a number": lambda d: rule_of(d)[1].update(result=1),
         "the other run": lambda d: d.update(run="red" if d["run"] == "green" else "green"),
         "another format": lambda d: d.update(format="x"), "another workflow": every_workflow}
SHAPE = {"check": {"another format": lambda d: d.update(format="x"), "verdict missing": lambda d: d.pop("verdict"),
                   "another check": lambda d: d.update(check="other"), "a verdict of another type": lambda d: d.update(verdict=["passed"])},
         "summary": {"another workflow": lambda d: d.update(workflow="an-earlier-one"), "dropped missing": lambda d: d.pop("dropped_by_operator"),
                     "dropped as a text": lambda d: d.update(dropped_by_operator="none"), "files missing": lambda d: d.pop("files")}}
SHAPE["later"] = {"another format": lambda d: d.update(format="x")}
SHAPE["status"] = {**SHAPE["later"], "no workflows": lambda d: d.pop("workflows"), "a workflow as a text": lambda d: d.update(workflows={"a": "applies"}),
                   "older": lambda d: d["workflows"]["s#1"].update(status="older"), "no status": lambda d: d["workflows"]["s#1"].pop("status")}
FILES = {f"{RUNS}/design-status.json": SHAPE["status"], f"{RUNS}/design-plans.json": SHAPE["later"], f"{RUNS}/design-answers.json": SHAPE["later"],
         f"{RC}/junit/second.xml": XML, f"{RUNS}/design-red.json": RULES, f"{RUNS}/design-green.json": RULES,
         f"{RUNS}/design-summary.json": SHAPE["summary"], f"{RUNS}/extra.json": SHAPE["check"]}
p = project("noresult", junit=FULL, before_gate=lambda p: fp.update(fingerprint(p)))
design(p, "red", fp, SEC_1=("FR-1", "failed"))
design(p, "green", fp, SEC_1=("FR-1", "passed"))
edit_json(p / ".conductor/runs/design-green.json", lambda d: d["rules"]["SEC-1"].pop("result"))
seal(p)
rc, doc = build(p, env=SIGN)
check(rc == 3 and gap(doc, "release_evidence", "design-green.json", "no record of what its name says"), "a rule without a result stops the dossier", doc)
p = project("tworules", junit=FULL, before_gate=lambda p: fp.update(fingerprint(p)))
design(p, "red", fp, SEC_1=("FR-1", "failed"), SEC_2=("FR-2", "failed"))
design(p, "green", {**fp, "fingerprint": "sha256:" + "1" * 64}, SEC_1=("FR-1", "passed"), SEC_2=("FR-2", "passed"))
rc, doc = build(p, env=SIGN)
check(rc == 1 and all(gap(doc, "design_rule", "left out", rule) for rule in ("SEC-1", "SEC-2")), "every rule that is left out is named, not only the first", doc)


def before(p):
    fp.update(fingerprint(p))
    recorder(p, "exec", "--project", ".", "--name", "extra", "--", "true")


def proven(p, doc):
    return {r["id"] for r in model(p, doc)["requirements"] if r["verdict"] == "proven"} if doc.get("dossier") else None


def cell(base, allowed, file, name, damage, sealed=True, kernel=KERNEL):
    p = TMP / "cell"
    shutil.rmtree(p, ignore_errors=True)
    shutil.copytree(base, p, symlinks=True)
    damage(p, p / file)
    if sealed:  # as if the damage had been there when the gate listed the file
        seal(p)
    rc, doc = build(p, env={**SIGN, "CONDUCTOR_KERNEL_ROOT": kernel})
    now, stem = proven(p, doc), Path(file).name.removesuffix(".json")
    named = any(stem in g["detail"] for g in doc["gaps"])
    if name in WORDS:  # the file is used, and its test did not pass: the gap names that test
        named = gap(doc, "requirement", "FR-2", "test_FR_2_b")
    unlisted = sealed and name == "gone"  # then the release never had it, and nothing can say that it is gone
    ok = "bad" not in doc and (rc == 3 and now is None or rc == 1 and now is not None and now <= allowed) and named
    if not unlisted:
        check(ok, f"damage never says more: {stem}, {name}{'' if sealed else ', after the tag'}", (rc, sorted(now or []), doc.get("gaps")))


p = project("table", junit=PASSES, tracker={"requirements": [{"id": f"FR-{n}"} for n in (1, 2, 3, 4, 5)]}, before_gate=before)
put(p / RC / "junit/second.xml", "<testsuite tests='1'><testcase classname='t' name='test_FR_2_b'><skipped/></testcase></testsuite>")
design(p, "red", {"commit": None, "fingerprint": "sha256:" + "0" * 64}, SEC_3=("FR-3", "failed"))
design(p, "green", fp, SEC_4=("FR-4", "failed"), SEC_5=("FR-5", "passed"))
put(p / f"{RUNS}/design-status.json", {"format": "bulletproof.design-status.v1", "workflows": {
    "s#1": {"workflow": "2026-12-22T00:00:00Z", "status": "applies"}, "s#0": {"workflow": "an-earlier-one", "status": "older"}}})
for name in ("plans", "answers"):
    put(p / f"{RUNS}/design-{name}.json", {"format": f"bulletproof.design-{name}.v1"})
judged = [{"path": f"{RUNS}/design-{name}.json", "sha256": sha(p / f"{RUNS}/design-{name}.json"), "bytes": 1} for name in ("plans", "answers")]
put(p / f"{RUNS}/design-summary.json", {**SUMMARY, "files": judged, "dropped_by_operator": [DROPPED]})
seal(p)
rc, doc = build(p, env=SIGN)
control = proven(p, doc)
check(rc == 1 and control == {"FR-1", "FR-5"} and gap(doc, "design_rule", "SEC-3", "no green run") and gap(doc, "design_rule", "F-1"),
      "the table's control: each file leaves its own requirement unproven, a rule with only a red run too", (control, doc))
check(not any(w in g["detail"] for g in doc["gaps"] for w in ("design-status", "design-plans", "design-answers", "tampered")),
      "the table's control: the design gate's other files are in order", doc)
shutil.rmtree(p / doc["dossier"])
for file, shapes in FILES.items():
    for name, damage in ANY.items():
        cell(p, control, file, name, damage, sealed=False)
        if name not in ("gone", "a folder", "a link"):
            cell(p, control, file, name, damage)
    for name, change in shapes.items():
        cell(p, control, file, name, change if file.endswith(".xml") else lambda p, f, change=change: edit_json(f, change))
green = f"{RUNS}/design-green.json"
cell(p, control, green, "an output gone", no_output)
cell(p, control, green, "no kernel", lambda p, f: None, kernel="")
# the same green run, all passed as far as `result` says, but something else speaks against it
for name, change in {"a test that changed": {"test_changed_after_red": True}, "a command that changed": {"command_changed_after_red": True},
                     "a bad exit": {"exit_code": 137}, "an exit code of another type": {"exit_code": "0"}}.items():
    q = TMP / "variant"
    shutil.rmtree(q, ignore_errors=True)
    shutil.copytree(p, q)
    edit_json(q / green, lambda d: d["rules"]["SEC-4"].update({"result": "passed", **change}))
    seal(q)
    rc, doc = build(q, env=SIGN)
    check(proven(q, doc) is not None and "FR-4" not in proven(q, doc), f"the table's control: {name} leaves FR-4 unproven", doc)
    if doc.get("dossier"):
        shutil.rmtree(q / doc["dossier"])
    cell(q, control, green, f"{name}, an output gone", no_output)
    cell(q, control, green, f"{name}, another workflow", lambda p, f: edit_json(f, every_workflow))
q = TMP / "variant"
shutil.rmtree(q)
shutil.copytree(p, q)
edit_json(q / f"{RUNS}/design-summary.json", lambda d: d.update(workflow="an-earlier-one"))
edit_json(q / green, lambda d: d["rules"].pop("SEC-4"))
no_output(q, q / green)
seal(q)
rc, doc = build(q, env=SIGN)
check(rc == 1 and gap(doc, "design_rule", "F-1", "another workflow"), "a dropped finding is named, whatever workflow it is of", doc)
check(rc == 1 and gap(doc, "design_rule", "design-green.json", "SEC-5") and "FR-5" not in (proven(q, doc) or ()),
      "a green run whose rules all passed is left out by name", doc)

# What stands nowhere else: an answer after the last judgement, a judgement that is missing, a record written by hand.
q = TMP / "variant"
shutil.rmtree(q)
shutil.copytree(p, q)
edit_json(q / f"{RUNS}/design-summary.json", lambda d: d.update(files=judged[:1]))
put(q / f"{RUNS}/design-red.json.tampered-1766390000", "{}")
seal(q)
rc, doc = build(q, env=SIGN)
check(gap(doc, "design_rule", "design-answers.json", "after the last judgement") and not gap(doc, "design_rule", "design-plans.json"),
      "an answer after the last judgement is named", doc)
check(gap(doc, "design_rule", "design-red.json.tampered-1766390000", "by hand"), "a record a tool wrote is named", doc)
(q / f"{RUNS}/design-summary.json").unlink()
seal(q)
rc, doc = build(q, env=SIGN)
check(gap(doc, "design_rule", "design-status.json", "no judgement"), "design tests that applied and were never judged are named", doc)

# Two honest runs. A red run that refused every rule, where the design tests do not apply: a gap, and only there. And a
# judgement of this run counts for more than a missing entry in design-status.json.
for state, summary, stops in (("seen", None, False), ("applies", None, True), ("older", None, True), (None, None, False),
                              ("seen", "2026-12-22T00:00:00Z", True), ("seen", "an-earlier-one", False)):
    q = TMP / "variant"
    shutil.rmtree(q)
    shutil.copytree(p, q)
    if summary:
        edit_json(q / f"{RUNS}/design-summary.json", lambda d: d.update(workflow=summary))
    for name in ("green", "plans", "answers", *(() if summary else ("summary",))):
        (q / f"{RUNS}/design-{name}.json").unlink()
    edit_json(q / f"{RUNS}/design-red.json", lambda d: d.update(rules={}))
    if state:
        edit_json(q / f"{RUNS}/design-status.json", lambda d: d["workflows"]["s#1"].update(status=state))
    else:
        (q / f"{RUNS}/design-status.json").unlink()
    seal(q)
    rc, doc = build(q, env=SIGN)
    check(rc == (3 if stops else 1) and gap(doc, "release_evidence" if stops else "design_rule", "design-red.json"),
          f"a red run without a rule, design tests {state or 'never set up'}, judged: {summary}", doc)
q = TMP / "variant"
shutil.rmtree(q)
shutil.copytree(p, q)
edit_json(q / f"{RUNS}/design-status.json", lambda d: d["workflows"].pop("s#1"))
seal(q)
rc, doc = build(q, env=SIGN)
check(not gap(doc, "design_rule", "not applied"), "a judgement of this run counts for more than a missing entry", doc)
(q / f"{RUNS}/design-summary.json").unlink()
seal(q)
rc, doc = build(q, env=SIGN)
check(gap(doc, "design_rule", "not applied", "no entry"), "no entry and no judgement is a gap", doc)

# The net under all of it: a listed result file that no step used or named stops the dossier.
spec = importlib.util.spec_from_file_location("build_dossier", SCRIPT)
script = importlib.util.module_from_spec(spec)
spec.loader.exec_module(script)
shown = "\n".join(script.one_line(chr(n)) for n in range(sys.maxunicode + 1))
check(hashlib.sha256(shown.encode()).hexdigest() == "bf79f98e52eef3565818d41d92db25d0f46c70f503ba5e0550c91809de1b6621",
      "which characters are shown as [U+...] is as it was, for every character there is")
script.Run.collect_checks = lambda self: None
os.environ.update({"BPC_BIN": BPC, **SIGN})
(TMP / "work").mkdir()
doc = script.execute(p, TMP / "work")
check(doc["status"] == "not_built" and gap(doc, "release_evidence", "extra.json", "neither used nor"), "a file no step looked at stops it", doc)

# Without a release there is no stop, but the list does not call a requirement of an open rule fine.
p = project("openlist", junit=FULL, tagged=False, before_gate=lambda p: fp.update(fingerprint(p)))
design(p, "green", {**fp, "fingerprint": "sha256:" + "9" * 64}, SEC_1=("FR-1", "failed"))
rc, doc = build(p, env=SIGN)
listed = {r["id"]: r for r in doc.get("requirements", [])}
check(rc == 3 and "SEC-1" in listed.get("FR-1", {}).get("has", "") and "passed" in listed.get("FR-2", {}).get("has", ""),
      "a refused release keeps its list, and an open rule shows in it", doc)

# The approved PRD and design a run was started from (docs/APPROVED-SOURCES.md): in the dossier, compared with the released commit.
def digest(text):
    return hashlib.sha256(text.encode()).hexdigest()


files = {"docs/PRD.md": "# PRD\n", "docs/design/links.md": "# Links\n", "docs/design/links/home.png": "picture"}
whole = digest(f"bp-design/1\ntext {digest('# Links' + chr(10))}\nimage {digest('picture')} home.png\n")
sources = {"prd": {"path": "docs/PRD.md", "sha256": digest("# PRD\n")},
           "design": {"path": "docs/design/links.md", "sha256": whole, "text_sha256": digest("# Links\n"), "images": {"home.png": digest("picture")}}}
brief = {k: {"path": v["path"], "sha256": v["sha256"]} for k, v in sources.items()}


def attached(p, doc):
    return [json.loads(f.read_text())["approved_sources"] for f in (p / doc["dossier"]).rglob("*approved-sources.json")] if doc.get("dossier") else None


p = project("sources", junit=FULL, sources=sources, files=files)
rc, doc = build(p, env=SIGN)
check(attached(p, doc) == [brief] and doc.get("approved_sources") == brief and not gap(doc, "approved_sources"),
      "the dossier holds the approved PRD and design of the run and their hashes", doc)
text = sh(TMP, sys.executable, str(SCRIPT), "--project", str(p), env={**os.environ, "BPC_BIN": BPC, **SIGN}).stdout
check(f"Started from the approved prd: docs/PRD.md, SHA-256 {brief['prd']['sha256']}" in text and f"SHA-256 {whole}" in text, "the text output names them", text)
p = project("nosources", junit=FULL)
rc, doc = build(p, env=SIGN)
check(attached(p, doc) == [] and "approved_sources" not in doc, "a run without approved versions gets no such file", doc)
for name, given, there, words in (("other", sources, {**files, "docs/PRD.md": "# Another\n"}, "docs/PRD.md is not the approved version"),
                                  ("image", sources, {**files, "docs/design/links/home.png": "x"}, "with its images is not the approved version"),
                                  ("odd", ["x"], files, "is not what prd-intake.py printed"),
                                  ("outside", {"prd": {"path": "../sources/docs/PRD.md", "sha256": brief["prd"]["sha256"]}}, files, "not a plain path inside the project")):
    p = project(f"sources-{name}", junit=FULL, sources=given, files=there)
    rc, doc = build(p, env=SIGN)
    check(rc == 1 and attached(p, doc) == [] and gap(doc, "approved_sources", words), f"approved versions that the released commit does not hold are a gap ({name})", doc)

# A path in the state never leads out of the folder the files are copied to, also when the project is a subfolder of its repository.
def nested(name, path, more=None):
    """A project two folders down, whose state names path as the PRD; what a wrong copy could write lands in spill."""
    p, spill = TMP / f"nested-{name}", TMP / f"spill-{name}"
    spill.mkdir()
    sub = p / "a/b"
    put(p / "escaped.md", "# PRD\n")
    put(sub / "docs/PRD.md", "# PRD\n")
    for rel, body in (more or {}).items():
        put(sub / rel, body)
    put(sub / "BRD-tracker.json", {"requirements": [{"id": "FR-1", "description": "thing"}]})
    put(sub / "conductor-state.json", {"initiated_at": "2026-12-22T00:00:00Z", "release_candidate": {"status": "refused", "missing": ["git"]},
                                       "approved_sources": {"prd": {"path": path.replace("ROOT", str(sub)), "sha256": digest("# PRD\n")}}})
    git(TMP, "init", "-q", str(p))
    git(p, "add", ".")
    git(p, "commit", "-qm", "x")
    rc, doc = build(sub, env={**SIGN, "TMPDIR": str(spill)})
    return doc, sorted(f.name for f in spill.rglob("*.md"))


for name, path in (("dots", "../../escaped.md"), ("inner", "docs/../../../escaped.md"), ("absolute", "ROOT/docs/PRD.md"), ("top", ":(top)escaped.md"),
                   ("root", ":/escaped.md"), ("home", "~/escaped.md")):
    doc, spilled = nested(name, path)
    check(gap(doc, "approved_sources", "not a plain path inside the project") and "approved_sources" not in doc and spilled == [],
          f"a path that leads out of the project is a gap by name, and nothing is written outside ({name})", (doc, spilled))
doc, spilled = nested("wild", "docs/*.md")
check(gap(doc, "approved_sources", "docs/*.md: no such file") and spilled == [], "a wildcard matches no other file", (doc, spilled))
for name, path, more in (("plain", "docs/PRD.md", {}), ("star", "docs/P*.md", {"docs/P*.md": "# PRD\n", "docs/Pother.md": "x"})):
    doc, spilled = nested(name, path, more)
    check(doc.get("approved_sources") == {"prd": {"path": path, "sha256": digest("# PRD\n")}} and not gap(doc, "approved_sources") and spilled == [],
          f"a path inside a project in a subfolder still passes ({name})", (doc, spilled))
p = project("sources-link", junit=FULL, sources={"prd": sources["prd"]}, before_gate=None, files={"docs/real.md": "# PRD\n"})
(p / "docs/PRD.md").symlink_to("real.md")
git(p, "add", "docs/PRD.md")
git(p, "commit", "-qm", "link")
doc_state = json.loads((p / "conductor-state.json").read_text())
doc_state.pop("release_candidate")
put(p / "conductor-state.json", doc_state)
shutil.rmtree(p / ".conductor")
rc, doc = build(p, env=SIGN)
check(gap(doc, "approved_sources", "docs/PRD.md") and "approved_sources" not in doc, "a link in the commit is not followed", doc)

shutil.rmtree(TMP, ignore_errors=True)
print(f"{sum(results)} passed, {len(results) - sum(results)} failed")
sys.exit(0 if all(results) else 1)
