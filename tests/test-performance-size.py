#!/usr/bin/env python3
"""tests/test-performance-size.py: the performance work fits the need (MC-6), and the state file can hold milestones,
areas, decisions, releases and skipped gates (MC-9 and the fields a status page reads)."""

import json
import os
import subprocess
import sys
import tempfile

import jsonschema

ROOT = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
results = []


def check(ok, name, detail=""):
    results.append(bool(ok))
    print(("ok   " if ok else "FAIL ") + name + (f"\n     {str(detail)[:400]}" if detail and not ok else ""))


def read(path):
    with open(os.path.join(ROOT, path), encoding="utf-8") as fh:
        return " ".join(fh.read().split())


tmp = tempfile.TemporaryDirectory()
PLAIN = """# Notes

People write notes and share them with a team.
- A user signs in with email and password.
- After 5 failed logins within 15 minutes the next one is refused.
- The container starts and is ready within 30 seconds; `/healthz` answers within 2 seconds.
- A reset link expires after at most 60 minutes.
- Lock the account after 5 attempts per minute.
- An upload may have up to 10 MB.
"""


def file(name, content):
    path = os.path.join(tmp.name, name)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(content if isinstance(content, str) else json.dumps(content))
    return path


def size(*args):
    done = subprocess.run([sys.executable, "-I", os.path.join(ROOT, "scripts", "performance-size.py"), *args], text=True, capture_output=True)
    return json.loads(done.stdout) if done.returncode == 0 else {"size": f"exit {done.returncode}", "reason": done.stderr}


prd = file("PRD.md", PLAIN)
got = size("--tier", "STANDARD", prd)
check(got["size"] == "short", "no target: the short check; start, health check, failed logins and an expiry are none", got)
for line in ("Search answers within 200 ms.", "p95 of the list is 300 ms.", "It takes 50 requests per second.", "100 concurrent users can work.", "20 users write at the same time.",
             "A file of 10,000 lines is done\nwithin 30 seconds.", "Latency matters.", "## 4. Performance", "The service has an SLA of 99.9%.",
             "It is ready within 30 seconds. A search returns in under 1 second.", "Search must return results in 200 ms or less.",
             "The JavaScript bundle must stay under 200 KB.", "It handles 50 login attempts per second.",
             "The service must reject 500 login attempts per second."):
    got = size("--tier", "STANDARD", file("T.md", PLAIN + line + "\n"))
    check(got["size"] == "full" and "states" in got["reason"], f"full: {line!r}", got)
check(size("--tier", "MAJOR", prd)["size"] == "full", "MAJOR is full in any case")
for what, args in (("no file", []), ("a missing file", [os.path.join(tmp.name, "none.md")]), ("an empty file", [file("E.md", "\n")])):
    check(size("--tier", "STANDARD", *args)["size"] == "full", f"in doubt full: {what}")
check(size("--tier", "HUGE", prd)["size"] == "full", "in doubt full: an unknown tier")
for category, want in (("functional", "short"), ("performance", "full")):
    tracker = file("t.json", {"requirements": [{"id": "REQ-1", "category": category}]})
    check(size("--tier", "MINOR", "--tracker", tracker, prd)["size"] == want, f"a requirement of the category {category}: {want}")
for text, want in (("Search answers within 200 ms.", "full"), ("Search finds a word in the title.", "short")):
    for key, value in (("description", text), ("source_line", text), ("acceptance_criteria", [{"id": "AC-1", "text": text}])):
        got = size("--tier", "STANDARD", "--tracker", file("t.json", {"requirements": [{"id": "REQ-1", "category": "Search", key: value}]}), prd)
        check(got["size"] == want, f"a requirement whose {key} says {text!r}: {want}", got)
check(size("--tier", "MINOR", "--tracker", file("bad.json", "{"), prd)["size"] == "full", "in doubt full: a tracker that cannot be read")

with open(os.path.join(ROOT, "schemas", "conductor-state.schema.json"), encoding="utf-8") as fh:
    schema = jsonschema.Draft202012Validator(json.load(fh), format_checker=jsonschema.FormatChecker())
AT = "2026-12-01T10:00:00Z"
STATE = {
    "project_name": "Notes", "initiated_at": AT, "last_updated": AT, "tier": "STANDARD",
    "current_phase": {"number": 3, "name": "Implementation", "started_at": AT}, "current_step": {"number": 11, "name": "Code Generation", "status": "in_progress"},
    "phases_planned": {"1": "Requirements", "2": "Architecture", "3": "Implementation"},
    "task_queue": [{"step": 4, "name": "Pay by card", "agent": "conductor-builder", "status": "in_progress", "area": "Payments", "estimate_hours": 6, "started_at": AT}],
    "completed_tasks": [{"step": 3, "name": "Sign in", "agent": "conductor-builder", "outcome": "success", "area": "Accounts", "estimate_hours": 3, "started_at": AT, "completed_at": AT}],
    "blocked_tasks": [{"step": 5, "name": "Refunds", "blocked_reason": "No provider", "blocked_since": AT, "waiting_for": "D-7", "area": "Payments", "estimate_hours": 2}],
    "open_decisions": [{"id": "D-7", "question": "Which provider?"}],
    "decisions": {"D-5": {"question": "Text messages?", "date": "2026-12-01", "choice": "Not now", "decided_by": "owner"}},
    "releases": [{"version": "0.1", "released_at": AT, "summary": "Sign in"}, {"version": "1.0"}],
    "skipped_gates": [{"gate": "dast", "status": "skipped", "reason": "no target", "phase": 5, "at": AT}],
    "performance_plan": {"size": "short", "reason": "no performance target"},
    "token_budget": {"by_phase": {"3": {"budget_tokens": 73000000}, "4 and later": {"budget_tokens": 13000000}}},
    "verification_status": {},
}
errors = [f"{list(e.path)}: {e.message}" for e in schema.iter_errors(STATE)]
check(not list(schema.iter_errors({**STATE, "decisions": {"D-1": "old text form"}})), "a decision in the older text form is valid")
check(not errors, "a state with milestones, areas, decisions, releases, skipped gates and budgets is valid", errors)
for key, value in (("performance_plan", {"size": "none", "reason": "x"}), ("skipped_gates", [{"gate": "dast"}]), ("releases", [{"summary": "x"}]), ("phases_planned", {"1": 1}),
                   ("decisions", {"D-5": False}), ("decisions", [7]),
                   ("task_queue", [{**STATE["task_queue"][0], "estimate_hours": "6h"}])):
    check(any(True for _ in schema.iter_errors({**STATE, key: value})), f"refused: {key} = {json.dumps(value)[:70]}")

conductor, conduct, agent = read("agents/conductor.md"), read("commands/conduct.md"), read("agents/conductor-performance.md")
for words in ("every task in `task_queue` gets an `area`", "`phases_planned`, the number and name of each phase this tier runs", "copy `area`, `estimate_hours` and `started_at` along",
              "write it to `decisions` under the same id", "with `blocked_reason`, `blocked_since` and `waiting_for`", "add `{version, released_at, summary}` to `releases`",
              "It satisfies no gate, and a blocking gate still blocks.", "scripts/performance-size.py", "The agent runs in both cases.", "keep every `gate skipped: <gate>: <status>: <reason>` line"):
    check(words in conductor, f"agents/conductor.md: {words}")
for words in ("and `phases_planned` (the number", "write its object to `token_budget.by_phase`", "The record does not satisfy the gate: MAJOR and STANDARD still stop."):
    check(words in conduct, f"commands/conduct.md: {words}")
check("## MODE: short" in agent and "Send 20 to 50 requests at the same time" in agent and "FULL PERFORMANCE PHASE NEEDED" in agent, "the performance agent knows the short mode and its way back to the full one")

print(f"\n{sum(results)} passed, {len(results) - sum(results)} failed")
sys.exit(0 if all(results) else 1)
