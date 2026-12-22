#!/usr/bin/env python3
"""test-scope-guard.py: performance sized to the requirements (MC-6), small builder chunks (MC-2).

Runs scripts/scope-guard.py and scripts/concurrency-check.py, the hooks as hooks/hooks.json
declares them, and checks the prompts that use them. On the released 1.4.0 neither script nor
hook exists, so the suite fails there.

DEV_ROOT=<dir> runs the suite against another checkout (the negative control).
Usage: python3 tests/test-scope-guard.py      Exit 0 = all pass.
"""

import datetime
import glob
import hashlib
import http.server
import importlib.util
import json
import os
import random
import re
import subprocess
import sys
import tempfile
import threading
import time

ROOT = os.path.abspath(os.environ.get("DEV_ROOT") or os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
PASS = FAIL = 0


def check(cond, msg, detail=""):
    global PASS, FAIL
    PASS, FAIL = PASS + bool(cond), FAIL + (not cond)
    print(f"{'ok  ' if cond else 'FAIL'} {msg}" + (f"\n     {str(detail)[:400]}" if detail and not cond else ""))


def script(name, *args, **kw):
    return subprocess.run([sys.executable, os.path.join(ROOT, "scripts", name), *args], text=True, capture_output=True,
                          timeout=120, **kw)


def load(text):
    try:
        return json.loads(text)
    except ValueError:
        return {}


tmp = tempfile.TemporaryDirectory()
WORK = tmp.name


def write(name, content):
    path = os.path.join(WORK, name)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(content if isinstance(content, str) else json.dumps(content))
    return path


def mode(text, category="functional", key="description"):
    path = write("t/BRD-tracker.json", {"requirements": [{"id": "REQ-001", key: text, "category": category}]})
    return (GUARD.decide(path) or {}).get("mode") if GUARD else None


GUARD = None  # called in this process for the many short texts; the command itself is run below
if os.path.isfile(os.path.join(ROOT, "scripts", "scope-guard.py")):
    spec = importlib.util.spec_from_file_location("scope_guard", os.path.join(ROOT, "scripts", "scope-guard.py"))
    GUARD = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(GUARD)

# 1. What is a performance target ----------------------------------------------------------------
FULL = ["The API answers 95% of requests in under 200 ms.", "p99 latency stays below 1 second", "Sustain 1,000 RPS",
        "Support 500 concurrent users", "At least 50 requests per second", "Largest Contentful Paint: LCP under 2.5 s",
        "200 users at the same time can check out", "Search results appear within 2 seconds",
        "Memory usage stays under 512 MB", "The import handles 10,000 rows per minute", "Run a load test before release",
        "No request may fail under a load of 500 concurrent users", "No more than 2 seconds of latency per search",
        "Search must not take longer than 2 seconds", "A page load must not exceed 3 seconds", "Process 100 orders per second",
        "The API sustains 200 req/s", "The system supports 10,000 users", "The report opens in two seconds",
        "The batch import must finish within 2 minutes", "After acquiring a lock, checkout completes within 2 seconds",
        "Reports are ready within 5 seconds", "Results appear within 2 seconds, even after the session expires",
        "Supports many concurrent users with no performance degradation", "LCP under 2.5 s; no load balancer required.",
        "The healthcare portal returns patient search results within 2 seconds.",
        "After the user starts a search, results appear within 2 seconds.", "Process 200 writes/sec", "Ingest 50 MB/s",
        "Target concurrency of 500", "Keep JS bundle under 250 KB", "Keep memory under 256 MB",
        "Search across the last 90 days returns results within 2 seconds.", "The report for the previous month renders within 5 seconds.",
        "The patient health record opens within 2 seconds.", "It starts playback within 2 seconds.",
        "Failed imports are reported within 5 seconds.", "Page load time: 2 seconds max.", "Maximum page load time is 3 seconds.",
        "Search returns sub-second results.", "Pages open in under a second.",
        "Produce the next frame within 16 ms", "Export 50,000 rows in under 5 seconds before the 30-second gateway timeout.",
        "Keep CPU below 60%", "Health insurance claims must process within 3 seconds.",
        "The system starts returning search results within 200 ms.", "Loading the next page must complete within 500 ms.",
        "The dashboard shows the last 30 days of transactions in under 2 seconds.", "Search queries per user must complete within 1 second.",
        "Checkouts must not exceed 2 seconds even under database row locks.", "| Max memory | 256 MB |", "| Peak load | 500 users |",
        "Scale to 1 million records", "Response time of the list page is acceptable", "SLA: 99.9%"]
SHORT = ["`GET /healthz` returns 200, answering within 2 seconds, once the app is ready to serve requests.",
         "Running it starts the app in the foreground, ready within 30 seconds.",
         "After 5 failed logins within 15 minutes the account is locked and unlocks 900 seconds later.",
         "A password shorter than 10 characters returns 400.", "Sessions expire within 3600 seconds.",
         "There is no performance target for this release.", "Load testing is out of scope.", "Log latency for troubleshooting.", "The classmethod takes cls.",
         "| Session expiry | 30 minutes |", "Send a digest every 30 minutes.", "Show the logins of the last 15 minutes.",
         "Lock the account for 15 minutes after five failed logins.", "Requests time out after 30 seconds.",
         "Add a second user to the account.", "The service starts within 30 seconds.", "Limit each address to 10 requests per minute.",
         "Health checks must complete within 200 ms.", "Allow at most 5 login attempts per minute.", "Users can export their expenses as CSV."]
for text in FULL:
    check(mode(text) == "full", f"full: {text}")
for text in SHORT:
    check(mode(text) == "concurrency-check", f"short test: {text}")
check(mode("Pages feel fast", "performance") == "full", "full: category performance, even without a number")
check(mode("Ready within 30 seconds", "performance") == "concurrency-check", "short test: start-up time filed under performance")
check(mode("p95 under 1 s", key="text") == "full", "a tracker that uses `text` instead of `description` is read too")
write("p/PRD.md", "# App\n\n- Users can log in.\n- The search must return\n  within 300 ms.\n")
tracker = write("p/BRD-tracker.json", {"brd_source": "PRD.md", "requirements": [{"id": "R1", "description": "Users can log in."}]})
out = load(script("scope-guard.py", "decide", "--tracker", tracker).stdout)
check(out.get("mode") == "full" and out["targets"][0]["id"].startswith("PRD.md:"),
      "a target the extraction missed is found in the PRD", out)
write("outside.md", "p99 under 5 ms")
tracker = write("q/BRD-tracker.json", {"brd_source": "../outside.md", "requirements": [{"id": "R1", "description": "Log in."}]})
out = load(script("scope-guard.py", "decide", "--tracker", tracker).stdout)
check(out.get("read") == ["tracker"] and out.get("mode") == "full", "brd_source outside the project is not read, and unread means full", out)
for name, text, want in (("My PRD.md", "p99 under 200 ms", "full"), ("PRD.pdf", "x", "full"), ("docs/brd.md (v2)", "", "full"),
                         ("Plain PRD.md", "Users can log in.", "concurrency-check"), ("none", "", "concurrency-check")):
    if text:
        write(f"src/{name}", text)
    tracker = write("src/BRD-tracker.json", {"brd_source": name, "requirements": [{"id": "R1", "description": "Users can log in."}]})
    check(load(script("scope-guard.py", "decide", "--tracker", tracker).stdout).get("mode") == want, f"brd_source {name!r}: {want}")
prd = write("h/PRD.md", "# App\n## Performance\nThe API answers within 200 ms.\n")
check(load(script("scope-guard.py", "decide", "--tracker", "none", "--prd", prd).stdout).get("mode") == "full", "a target right under its heading is found")
check(script("scope-guard.py", "decide", "--tracker", write("e/BRD-tracker.json", {"requirements": []})).returncode == 2, "an empty tracker decides nothing: exit 2")
done = script("scope-guard.py", "decide", "--tracker", os.path.join(WORK, "none.json"))
check(done.returncode == 2 and "full performance phase" in done.stderr, "nothing to read: exit 2, run the full phase", done.stderr)

# 2. The hooks -----------------------------------------------------------------------------------
with open(os.path.join(ROOT, "hooks", "hooks.json"), encoding="utf-8") as fh:
    HOOKS = json.load(fh)["hooks"]


def hook(event):
    target = event["agent_type"] if event["hook_event_name"] == "SubagentStop" else event["tool_name"]
    for group in HOOKS.get(event["hook_event_name"], []):
        if not re.search(f"^(?:{group.get('matcher', '.*')})$", target):
            continue
        for item in group["hooks"]:
            if "scope-guard" in item["command"]:
                done = subprocess.run(["bash", "-c", item["command"]], input=json.dumps(event), text=True, capture_output=True,
                                      env={**os.environ, "CLAUDE_PLUGIN_ROOT": ROOT, "TMPDIR": WORK}, timeout=30)
                return load(done.stdout) if done.stdout.strip() else {"rc": done.returncode, "err": done.stderr}
    return {"missing": True}


def dispatch(agent, prompt, cwd):
    result = hook({"hook_event_name": "PreToolUse", "tool_name": "Agent", "cwd": cwd,
                   "tool_input": {"subagent_type": f"conductor-dev:{agent}", "prompt": prompt}})
    return result.get("hookSpecificOutput", result)


ALLOWED = {"rc": 0, "err": ""}
P = os.path.join(WORK, "proj")
write("proj/conductor-state.json", {"workflow_status": "in_progress"})
write("proj/BRD-tracker.json", {"requirements": [{"id": "R1", "description": "Users can log in."}]})
result = dispatch("conductor-performance", "Load test it", P)
check(result.get("permissionDecision") == "deny" and "Do not skip the check" in result["permissionDecisionReason"]
      and "concurrency-check.py" in result["permissionDecisionReason"], "no target: the full phase is denied and the short test demanded", result)
write("proj/docs/security/ciso.md", "SEC-4: verify the rate limit")
check(dispatch("conductor-performance", "FINDING: SEC-4 docs/security/ciso.md\nVerify it.", P) == ALLOWED, "a named security finding keeps its reviewer")
check(dispatch("conductor-performance", "FINDING: SEC-9 docs/security/ciso.md", P).get("permissionDecision") == "deny", "a finding the report does not name does not")
write("proj/conductor-state.json", {"performance_scope": {"mode": "full", "source": "requirements"}})
check(dispatch("conductor-performance", "x", P).get("permissionDecision") == "deny", "the state cannot claim a target the requirements lack")
write("proj/conductor-state.json", {"performance_scope": {"mode": "full", "source": "operator", "reason": "load test it"}})
check(dispatch("conductor-performance", "x", P) == ALLOWED, "the operator can ask for the full phase")
write("proj/conductor-state.json", {"workflow_status": "in_progress"})
write("proj/BRD-tracker.json", {"requirements": [{"id": "R1", "description": "p95 under 200 ms"}]})
check(dispatch("conductor-performance", "x", P) == ALLOWED, "a stated target: the full phase runs as before")
write("bare/x.txt", "x")
check(dispatch("conductor-performance", "x", os.path.join(WORK, "bare")) == ALLOWED, "no tracker: the full phase is not blocked")

HEAD = "RUN_MODE: unattended.\nMODE: implement-only\n"
CASES = [
    (HEAD + "SPECS: TODO/05-crud.md, TODO/06-list.md\nHANDOFF: docs/handoffs/05-06.md\nBuild it.", True, "two specs and a handoff"),
    (HEAD + "**SPECS:** TODO/05-crud.md\n**HANDOFF:** docs/handoffs/05.md", True, "bold field names"),
    (HEAD + "SPECS: none (findings: docs/reviews/ciso.md)\nHANDOFF: docs/handoffs/fix-1.md", True, "a fix without a spec"),
    ("MODE: plan-only\nPlan TODO/01..09-*.md", True, "plan-only may read every spec"),
    (HEAD + "Implement TODO/05-a.md, 06-b.md, 07-c.md, 08-d.md, 09-e.md", False, "the five-spec chunk of the measured run"),
    (HEAD + "SPECS: TODO/05-a.md, TODO/06-b.md, TODO/07-c.md\nHANDOFF: docs/handoffs/x.md", False, "three specs"),
    (HEAD + "SPECS: TODO/05..09-*.md\nHANDOFF: docs/handoffs/x.md", False, "a range of specs"),
    (HEAD + "SPECS: TODO/05-a.md", False, "no handoff file"),
    (HEAD + "SPECS: TODO/05-a.md\nHANDOFF: ../../x.md", False, "a handoff outside the project"),
    (HEAD + "SPECS: TODO/05-a.md\nHANDOFF: README.md", False, "an ordinary file as handoff"),
    (HEAD + "SPECS: none, A.md, B.md, C.md\nHANDOFF: docs/handoffs/x.md", False, "none mixed with specs"),
    (HEAD + "SPECS: TODO/05-a.md, TODO/06-b, TODO/07-c\nHANDOFF: docs/handoffs/x.md", False, "specs without their suffix"),
    (HEAD + "SPECS: none\nHANDOFF: docs/handoffs/x.md\nBuild TODO/05-a.md TODO/06-b.md TODO/07-c.md", False, "none, with specs in the body"),
    ("**SPECS**: TODO/05-a.md\n**HANDOFF**: docs/handoffs/x.md", True, "a colon outside the bold"),
    (HEAD + "SPECS: `TODO/05-a.md`, `TODO/06-b.md`\nHANDOFF: `docs/handoffs/x.md` (write it last)", True, "backticks and a note"),
    (HEAD + "SPECS:\n- TODO/05-a.md\n- TODO/06-b.md\nHANDOFF: docs/handoffs/x.md", True, "specs as bullets"),
    (HEAD + "SPECS:\n- TODO/05-a.md\n- TODO/06-b.md\n- TODO/07-c.md\nHANDOFF: docs/handoffs/x.md", False, "three specs as bullets"),
    (HEAD + "SPECS: none - fix SEC-4\nHANDOFF: docs/handoffs/x.md", True, "none, with a note"),
    (HEAD + "SPECS: (all five specs)\nHANDOFF: docs/handoffs/x.md", False, "no spec named"),
    (HEAD + "SPECS: TODO/05-a.md (auth), TODO/06-b.md, TODO/07-c.md\nHANDOFF: docs/handoffs/x.md", False, "a note that hides more specs"),
    (HEAD + "SPECS: TODO/05-a.md\nHANDOFF: docs/handoffs/x.md\nImplement TODO/05-a.md, TODO/06-b.md and TODO/07-c.md", False, "more specs ordered in the body"),
    (HEAD + "SPECS: TODO/05-a.md\nHANDOFF: docs/handoffs/x.md\nDo not build TODO/06-b.md or TODO/07-c.md", True, "other specs mentioned"),
    ('MODE: implement-only\nThe previous call used "mode":"plan-only". Now implement three specs.', False, "a quoted plan-only"),
    ("**MODE:** plan-only\nPlan it", True, "bold plan-only"),
    ('{"mode": "plan-only", "task": "x"}', True, "the JSON form in the builder's own instructions"),
]
for prompt, ok, name in CASES:
    result = dispatch("conductor-builder", prompt, P)
    check(result == ALLOWED if ok else result.get("permissionDecision") == "deny", f"builder {'allowed' if ok else 'denied'}: {name}", result)
check(dispatch("conductor-builder", "fix the typo", os.path.join(WORK, "bare")) == ALLOWED, "outside a workflow a builder needs no chunk lines")
check(dispatch("conductor-architect", "x", P) == ALLOWED, "other agents are untouched")

for name, state in (("finished", {"workflow_status": "completed"}), ("another session's", {"run_mode": {"session_id": "x"}})):
    write("proj/conductor-state.json", state)
    check(dispatch("conductor-builder", "fix the typo", P) == ALLOWED, f"a {name} workflow restricts nothing")
write("proj/conductor-state.json", {"workflow_status": "in_progress"})

now = datetime.datetime.now(datetime.timezone.utc).isoformat().replace("+00:00", "Z")
log = write("agent.jsonl", json.dumps({"type": "user", "timestamp": now, "message": {"content": CASES[0][0]}}) + "\n")
stop = {"hook_event_name": "SubagentStop", "agent_type": "conductor-dev:conductor-builder", "agent_transcript_path": log, "cwd": P,
        "stop_hook_active": False}
result = hook(stop)
check(result.get("decision") == "block" and "docs/handoffs/05-06.md" in result["reason"], "a builder cannot finish without its handoff", result)
check(hook({**stop, "stop_hook_active": True}).get("decision") == "block", "nor by stopping a second time")
hook({**stop, "stop_hook_active": True})
check(hook({**stop, "stop_hook_active": True}) == ALLOWED, "after three reminders it may stop")
stop["agent_id"] = "again"
back = {"hook_event_name": "PostToolUse", "tool_name": "Agent", "cwd": P, "tool_input": {
    "subagent_type": "conductor-dev:conductor-builder", "prompt": CASES[0][0], "run_in_background": False}}
check("INCOMPLETE CHUNK" in hook(back).get("reason", ""), "a builder that returned without it left an incomplete chunk")
check("INCOMPLETE CHUNK" in dispatch("conductor-builder", HEAD + "SPECS: TODO/07-c.md\nHANDOFF: docs/handoffs/07.md", P).get("permissionDecisionReason", ""),
      "the next chunk waits for the incomplete one")
check(dispatch("conductor-builder", CASES[0][0], P) == ALLOWED, "the same chunk may be sent again")
handoff = write("proj/docs/handoffs/05-06.md", "old")
os.utime(handoff, (1, 1))
check(hook(stop).get("decision") == "block", "an old file is no handoff")
os.unlink(handoff)
os.symlink(write("outside.md", "p99 under 5 ms"), handoff)
check(hook(stop).get("decision") == "block", "a symlink is no handoff")
os.unlink(handoff)
write("proj/docs/handoffs/05-06.md", "done")
check(hook(back) == ALLOWED, "with it, the chunk is accepted")
os.utime(handoff, (1, 1))
write("s/subagents/agent-b1.jsonl", json.dumps({"type": "user", "timestamp": now, "message": {"content": CASES[0][0]}}) + "\n")
late = {**back, "transcript_path": os.path.join(WORK, "s.jsonl"), "tool_response": {"status": "completed", "agentId": "b1"}}
check("INCOMPLETE CHUNK" in hook(late).get("reason", ""), "a handoff older than the builder does not count")
check(hook({**back, "tool_response": {"status": "async_launched"}}) == ALLOWED, "a builder still running is not judged")
os.utime(handoff)
check(hook(stop) == ALLOWED, "with the handoff file it finishes")
check(hook({**stop, "agent_type": "conductor-dev:conductor-qa"}).get("decision") is None, "other agents finish as before")

# The performance step cannot disappear: phase exit, evidence, stale evidence
G = os.path.join(WORK, "git")


def git(*args):
    return subprocess.run(["git", "-C", G, "-c", "user.name=t", "-c", "user.email=t@example.com", *args], capture_output=True, text=True).stdout.strip()


write("git/app.py", "a = 1\n")
write("git/BRD-tracker.json", {"requirements": [{"id": "R1", "description": "Users can log in."}]})
git("init", "-q")
git("add", "app.py")
git("commit", "-qm", "one")
FIRST = git("rev-parse", "HEAD")


def exit_state(scope, number=4, tier="STANDARD", **extra):
    state = {"workflow_status": "in_progress", "tier": tier, "current_phase": {"number": number}, **extra}
    path = write("git/conductor-state.json", {**state, **({"performance_scope": scope} if scope is not None else {})})
    return hook({"hook_event_name": "PostToolUse", "tool_name": "Write", "cwd": G, "tool_input": {"file_path": path}})


def scope(**check_fields):
    return {"mode": "concurrency-check", "source": "requirements", "check": check_fields}


PASSED = scope(status="pass", evidence="docs/c.json")
SCENARIO = write("git/docs/scenario.json", {"steps": [{"path": "/a"}]})
with open(SCENARIO, "rb") as fh:
    RUN = {"clients": 50, "seconds_per_part": 20.0, "requests": 900, "failures": 0, "scenario": "docs/scenario.json",
           "scenario_sha256": hashlib.sha256(fh.read()).hexdigest()}
write("git/docs/c.json", {"check": "concurrency", "verdict": "PASS", **RUN, "commit": FIRST})
check(exit_state(PASSED) == ALLOWED, "phase exit: a pass on the current code is accepted")
for name, value in (("nothing recorded", None), ("decided but never run", scope()), ("failed", scope(status="fail", evidence="docs/c.json")),
                    ("not run", scope(status="not_run", reason="no time")), ("a pass without evidence", scope(status="pass")),
                    ("evidence that does not exist", scope(status="pass", evidence="docs/none.json")),
                    ("not applicable without a reason", scope(status="not_applicable"))):
    check("PERFORMANCE CHECK OPEN" in exit_state(value).get("reason", ""), f"phase exit blocked: {name}")
check(exit_state(scope(status="not_applicable", reason="a library without concurrent callers")) == ALLOWED, "phase exit: not applicable, with a reason")
check(exit_state(None, number=3) == ALLOWED, "still in phase 3: nothing is asked yet")
check(exit_state(None, tier="MINOR") == ALLOWED, "MINOR has no performance step")
write("git/docs/c.json", {"check": "concurrency", "verdict": "PASS", "clients": 2, "seconds_per_part": 0.01, "commit": FIRST})
check("shortened run" in exit_state(PASSED).get("reason", ""), "phase exit blocked: a run with 2 clients is not the check")
write("git/docs/c.json", {"check": "concurrency", "verdict": "PASS", **RUN, "clients": "50", "commit": FIRST})
check("shortened run" in exit_state(PASSED).get("reason", ""), "phase exit blocked: a number given as text")
write("git/docs/c.json", {"check": "concurrency", "verdict": "PASS", **RUN, "commit": FIRST})
write("git/docs/scenario.json", {"steps": [{"path": "/a"}, {"path": "/b"}]})
check("scenario" in exit_state(PASSED).get("reason", ""), "phase exit blocked: the scenario changed after the run")
write("git/docs/scenario.json", {"steps": [{"path": "/a"}]})
check("PERFORMANCE CHECK OPEN" in exit_state(None, workflow_status="completed", workflow_complete=True).get("reason", ""), "completing the workflow is checked too")
check("PERFORMANCE CHECK OPEN" in exit_state(None, tier=None, governance={"conductor_tier": "STANDARD"}).get("reason", ""), "the tier under governance counts")
check(exit_state(None, tier=None, governance={"conductor_tier": "MINOR"}) == ALLOWED, "and so does MINOR there")
check("PERFORMANCE CHECK OPEN" in exit_state(None, tier=None).get("reason", ""), "no tier means enforced")
check(exit_state(None, domain="soc") == ALLOWED, "another domain's workflow has no such step")
exit_state(None)
shell = {"hook_event_name": "PostToolUse", "tool_name": "Bash", "cwd": G, "tool_input": {"command": "jq . x > conductor-state.json"}}
check("PERFORMANCE CHECK OPEN" in hook(shell).get("reason", ""), "a state written by a shell command is checked too")
shell["tool_input"]["command"] = "make test"
check(hook(shell) == ALLOWED, "other shell commands are not")
write("git/docs/c.json", {"check": "concurrency", "verdict": "NOT_RUN"})
check("not a passing" in exit_state(PASSED).get("reason", ""), "phase exit blocked: the evidence says NOT_RUN")
write("git/docs/c.json", {"check": "concurrency", "verdict": "PASS", **RUN, "commit": FIRST})
write("git/docs/notes.md", "x")
git("add", "docs")
git("commit", "-qm", "docs")
check(exit_state(PASSED) == ALLOWED, "documents changed after the check do not make it stale")
write("git/app.py", "a = 2\n")
git("commit", "-qam", "two")
check("app.py changed after it" in exit_state(PASSED).get("reason", ""), "phase exit blocked: the code changed after the check")
write("git/app.py", "a = 2\n")
SECOND = git("rev-parse", "HEAD")
write("git/docs/c.json", {"check": "concurrency", "verdict": "PASS", **RUN, "commit": SECOND})
write("git/data.db", "x")
for name, text in ((".github/workflows/ci.yml", "x"), ("src/a.test.ts", "x"), ("openapi.yaml", "x"), ("LICENSE", "x")):
    write(f"git/{name}", text)
git("add", ".github", "src", "openapi.yaml", "LICENSE")
git("commit", "-qm", "release files")
check(exit_state(PASSED) == ALLOWED, "CI, licence, API text, tests and data files do not make the check stale")
check("PERFORMANCE CHECK OPEN" in exit_state(None, number=4, current_phase="phase_4_docs").get("reason", ""), "a phase given by name is read too")
README = write("git/README.md", "x")
fake = {"mode": "full", "source": "requirements", "check": {"status": "pass", "evidence": "README.md", "commit": SECOND}}
check("short check is due" in exit_state(fake).get("reason", ""), "phase exit blocked: mode full on a project without a target")
check("no performance report" in exit_state({**fake, "source": "operator"}).get("reason", ""), "phase exit blocked: a README is no performance report")
report = {"mode": "full", "source": "operator", "check": {"status": "pass", "evidence": "docs/performance/report.md", "commit": SECOND}}
write("git/docs/performance/report.md", "ok")
check(exit_state(report) == ALLOWED, "phase exit: the full phase with its report is accepted")
report["check"]["commit"] = FIRST
check("out of date" in exit_state(report).get("reason", ""), "phase exit blocked: the full phase tested older code")
# A project in a subdirectory of its repository
write("git/svc/BRD-tracker.json", {"requirements": [{"id": "R1", "description": "Users can log in."}]})
write("git/svc/docs/c.json", {"check": "concurrency", "verdict": "PASS", **RUN, "commit": SECOND})
write("git/svc/docs/scenario.json", {"steps": [{"path": "/a"}]})
sub = write("git/svc/conductor-state.json", {"tier": "STANDARD", "current_phase": {"number": 4}, "performance_scope": PASSED})
git("add", "svc")
git("commit", "-qm", "svc")
check(hook({"hook_event_name": "PostToolUse", "tool_name": "Write", "cwd": os.path.dirname(sub), "tool_input": {"file_path": sub}}) == ALLOWED,
      "a project below the repository root: its own state file does not make the check stale")
write("git/PRD.md", "# App\nIt answers within 200 ms.\n")
check(dispatch("conductor-performance", "run", G) == ALLOWED, "a target that only PRD.md states allows the full phase")
os.unlink(os.path.join(G, "PRD.md"))
write("git/BRD-tracker.json", {"requirements": [{"id": "R1", "description": "p95 under 200 ms"}]})
check("status is not_applicable" in exit_state({"mode": "full", "source": "requirements", "check": {
    "status": "not_applicable", "reason": "there is no time to run it now"}}).get("reason", ""), "phase exit blocked: a stated target cannot be waived")
check("full phase is due" in exit_state(PASSED).get("reason", ""), "phase exit blocked: a target needs the full phase, not the short test")

# 3. The concurrency check -----------------------------------------------------------------------
class App(http.server.BaseHTTPRequestHandler):
    """Writes fail or starve only when many clients write at once, like a lock timeout."""
    protocol_version = "HTTP/1.1"
    fault, writing, lock, starved = "none", 0, threading.Lock(), False

    def log_message(self, *args):
        pass

    def reply(self, status, body=b"{}"):
        self.send_response(status)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        self.reply(200)

    def do_POST(self):
        self.rfile.read(int(self.headers.get("Content-Length", 0)))
        self.count = getattr(self, "count", 0) + 1
        if self.path == "/recycle" and self.count >= 100:
            self.close_connection = True  # without saying so in a header
        if self.path == "/slowhead":
            try:
                self.wfile.write(b"HTTP/1.1 200 OK\r\n")
                while True:
                    self.wfile.write(b"X-A: b\r\n")
                    time.sleep(0.2)
            except OSError:
                return None
        if self.path in ("/moved", "/cut", "/busy"):
            self.send_response({"/moved": 302, "/cut": 200, "/busy": 503}[self.path])
            self.send_header("Content-Length", "100" if self.path == "/cut" else "0")
            self.end_headers()
            if self.path == "/cut":
                self.wfile.write(b"x")
                self.close_connection = True
            return None
        if self.path == "/unfair" and random.random() < 0.05:  # 5% of the clients wait far longer than the rest
            time.sleep(0.6)
        if self.path == "/drip":
            self.send_response(200)
            self.send_header("Transfer-Encoding", "chunked")
            self.end_headers()
            try:
                while True:
                    self.wfile.write(b"1\r\nx\r\n")
                    time.sleep(0.2)
            except OSError:
                return None
        if self.path == "/login":
            return self.reply(200, b'{"token": "t1"}')
        if self.headers.get("Authorization") != "Bearer t1":
            return self.reply(401)
        with App.lock:
            App.writing += 1
            busy = App.writing
            starve = App.fault == "starve" and busy > 5 and not App.starved
            App.starved = App.starved or starve
        time.sleep(3.3 if starve else 0.002)
        with App.lock:
            App.writing -= 1
        self.reply(500 if App.fault == "locked" and busy > 5 else 201)


class Server(http.server.ThreadingHTTPServer):
    def handle_error(self, request, client_address):
        """A client that hangs up is part of the test."""

    request_queue_size = 256
    daemon_threads = True


server = Server(("127.0.0.1", 0), App)
threading.Thread(target=server.serve_forever, daemon=True).start()
URL = f"http://127.0.0.1:{server.server_address[1]}"
AUTH = {"Authorization": "Bearer {token}"}
SCENARIO = {"setup": [{"method": "POST", "path": "/login", "json": {"u": "{client}"}, "expect": [200], "save": {"token": "token"}}],
            "steps": [{"method": "POST", "path": "/items", "headers": AUTH, "json": {"n": "{n}"}, "expect": [201]},
                      {"method": "GET", "path": "/items", "headers": AUTH, "expect": [200]}]}
scenario = write("scenario.json", SCENARIO)


def concurrency(path=scenario, url=URL, *extra):
    return script("concurrency-check.py", "--base-url", url, "--scenario", path, "--clients", "20", "--seconds", "1", *extra)


done = concurrency()
out = load(done.stdout)
check(done.returncode == 0 and out.get("verdict") == "PASS" and [p["part"] for p in out["parts"]] ==
      ["burst POST /items", "burst GET /items", "mixed"], "a sound service passes; each step gets a burst, then all mixed", done.stderr or out)
App.fault = "locked"
done = concurrency(scenario, URL, "--out", os.path.join(WORK, "result.json"))
out = load(done.stdout)
check(done.returncode == 1 and any("POST /items: HTTP 500" in k for k in out.get("failures_by_kind", {})), "errors that need many writers are found", out)
check(os.path.isfile(os.path.join(WORK, "result.json")), "the evidence file is written")
App.fault = "starve"
done = concurrency()
check(done.returncode == 1 and any("stalled" in k for k in load(done.stdout).get("failures_by_kind", {})), "a starved request is found before it becomes an error", done.stdout)
App.fault = "none"
rejected = write("rejected.json", {"steps": [{"method": "POST", "path": "/items"}]})
check(concurrency(rejected).returncode == 1, "a service that rejects every client does not pass, even without `expect`")
for path, why in (("/moved", "HTTP 302"), ("/cut", "TruncatedReply"), ("/slowhead", "TooSlow")):
    done = concurrency(write("one.json", {"steps": [{"method": "POST", "path": path}]}), URL, "--timeout", "1")
    check(done.returncode == 1 and why in done.stdout, f"{path[1:]}: {why} fails the check", done.stdout or done.stderr)
listed = write("one.json", {"steps": [{"method": "POST", "path": "/busy", "expect": [200, 503]}]})
check(concurrency(listed).returncode == 1, "a 5xx fails even when `expect` lists it")
done = concurrency(write("one.json", {"steps": [{"method": "POST", "path": "/recycle", "expect": [401]}]}))
check(done.returncode == 0, "a server that ends a connection after 100 requests is healthy", done.stdout or done.stderr)
drip = write("drip.json", {"steps": [{"method": "POST", "path": "/drip"}]})
unfair = write("unfair.json", {"steps": [{"method": "POST", "path": "/unfair", "expect": [200, 201, 404]}]})
done = concurrency(unfair)
check(done.returncode == 1 and "starved" in done.stdout, "a few starved clients among fast ones fail the check", done.stdout or done.stderr)
started = time.monotonic()
done = concurrency(drip, URL, "--timeout", "1")
check(done.returncode == 1 and "TooSlow" in done.stdout and time.monotonic() - started < 30, "an endless reply ends at the timeout and fails", done.stdout or done.stderr)
evidence = os.path.join(WORK, "result.json")
done = concurrency(write("bad.json", {"steps": []}), URL, "--out", evidence)
with open(evidence, encoding="utf-8") as fh:
    check(done.returncode == 2 and json.load(fh)["verdict"] == "NOT_RUN", "a run that did not happen replaces the older evidence")
os.unlink(evidence)
os.symlink(write("victim.txt", "keep"), evidence)
concurrency(scenario, URL, "--out", evidence)
with open(os.path.join(WORK, "victim.txt"), encoding="utf-8") as fh:
    check(fh.read() == "keep" and not os.path.islink(evidence), "the evidence file is never written through a symlink")
os.makedirs(os.path.join(WORK, "linked"))
os.symlink(target_dir := tempfile.mkdtemp(dir=WORK), os.path.join(WORK, "linked", "docs"))
done = subprocess.run([sys.executable, os.path.join(ROOT, "scripts", "concurrency-check.py"), "--base-url", URL, "--scenario", scenario,
                       "--out", "docs/r.json", "--clients", "2", "--seconds", "0.2"], cwd=os.path.join(WORK, "linked"), capture_output=True, text=True)
check(done.returncode == 2 and os.listdir(target_dir) == [], "nor through a linked directory", done.stderr)
crash = write("crash.json", {"steps": [{"path": "/items", "json": {}, "headers": {"X-A": "line\nbreak"}, "expect": [200]}]})
check(concurrency(crash).returncode != 0, "a client that cannot send its request never counts as a pass")
for name, bad, url in (("setup fails", {**SCENARIO, "setup": [{"method": "POST", "path": "/items"}]}, URL), ("no steps", {"steps": []}, URL),
                       ("nothing listens", SCENARIO, "http://127.0.0.1:1"), ("not loopback", SCENARIO, "http://example.com")):
    done = concurrency(write("bad.json", bad), url)
    check(done.returncode == 2 and "NOT RUN" in done.stderr, f"{name}: exit 2, never a pass", done.stderr or done.stdout)
server.shutdown()

# 4. Prompts, agents, schema ---------------------------------------------------------------------
def text(*parts):
    with open(os.path.join(ROOT, *parts), encoding="utf-8") as fh:
        return fh.read()


conductor = " ".join(text("agents", "conductor.md").split())
for phrase in ("scripts/scope-guard.py decide", "scripts/concurrency-check.py --base-url", "Exit 2 means the check did not run",
               "it is never a pass", "Never weaken the limit in the product", "The phase cannot be left without it", "do not call the software load-tested", "`HANDOFF: docs/handoffs/05.md`"):
    check(phrase in conductor, f"conductor prompt: {phrase}")
check("A hook sends you back while it is missing" in text("agents", "conductor-builder.md"), "builder prompt: handoff file")
command = text("commands", "conduct.md")
check("### 2.10 Waiting for Agents (No Polling)" in command, "the synced canonical block carries the no-polling rule")
agents = glob.glob(os.path.join(ROOT, "agents", "*.md"))
capped = [a for a in agents if re.search(r"(?m)^autoCompactWindow: 1[0-5]0000$", text("agents", os.path.basename(a)).split("\n---", 1)[0])]
check(len(agents) >= 19 and len(capped) == len(agents), "every agent caps its context", f"{len(capped)}/{len(agents)}")
models = dict(re.findall(r"(?m)^name: (\S+)$(?:.|\n)*?^model: (\S+)$", "\n".join(text("agents", os.path.basename(a)) for a in agents)))
check(models.get("conductor-architect") == models.get("conductor-builder") == "opus[1m]", "architect and builder keep their model", models)
scope = load(text("schemas", "conductor-state.schema.json"))["properties"].get("performance_scope", {})
check(scope.get("properties", {}).get("source", {}).get("enum") == ["requirements", "operator"], "the state schema has performance_scope")

tmp.cleanup()
print(f"\n{PASS} passed, {FAIL} failed")
sys.exit(1 if FAIL else 0)
