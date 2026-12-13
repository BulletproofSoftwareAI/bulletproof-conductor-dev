#!/usr/bin/env python3
"""Unattended mode: a PRD without Section 3.6 yields a derived intent and no question;
interactive mode still asks.

Covers (docs/UNATTENDED.md):
  1. scripts/run-mode.sh picks the mode from flag > CONDUCTOR_UNATTENDED >
     CLAUDE_CODE_SESSION_ATTENDED > CLAUDE_CODE_ENTRYPOINT=sdk-cli > interactive default.
  2. scripts/intent-intake.py:
     - unattended + no Section 3.6 -> action "derive" (never "ask"), a derived intent built from
       the PRD's goals, users and constraints, marked derived: true with its source sections and
       sign_off_required: true, valid against the state schema's intent block;
     - interactive + no Section 3.6 -> action "ask" listing all four parts (current behaviour);
     - complete Section 3.6 -> "parse" in both modes; partial -> only the missing parts derived;
     - deterministic, and PRD text is never executed.
  3. hooks/scripts/ask-guard.sh, inside a conductor workflow only, refuses AskUserQuestion when
     the environment says unattended or this session passed --unattended, and stays silent (the
     question goes through) when interactive or outside a workflow.
  4. The prompts keep the interactive question and carry the unattended rules.
Exit 0 = all pass, 1 = any failure.
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
RUN_MODE = ROOT / "scripts" / "run-mode.sh"
INTAKE = ROOT / "scripts" / "intent-intake.py"
GUARD = ROOT / "hooks" / "scripts" / "ask-guard.sh"
FIX = ROOT / "tests" / "fixtures" / "unattended"
PARTS = ["objectives", "trade_offs", "delegation_boundaries", "hard_limits"]

passed = 0
failures = []


def check(cond, name, detail=""):
    global passed
    if cond:
        passed += 1
        print(f"PASS: {name}")
    else:
        failures.append(name)
        print(f"FAIL: {name}" + (f"\n      {detail}" if detail else ""))


def clean_env(**extra):
    """An environment with no run-mode signal, plus extra."""
    env = {k: v for k, v in os.environ.items()
           if k not in ("CONDUCTOR_UNATTENDED", "CLAUDE_CODE_SESSION_ATTENDED", "CLAUDE_CODE_ENTRYPOINT",
                        "CLAUDE_CODE_SESSION_ID")}
    env.update(extra)
    return env


def run(cmd, env=None, cwd=None, stdin=""):
    return subprocess.run(cmd, env=env or clean_env(), cwd=cwd, input=stdin, capture_output=True, text=True,
                          timeout=60)


# ---------------------------------------------------------------- 1. run mode
cases = [
    ("no signal -> interactive (unchanged default)", [], {}, "interactive", "default"),
    ("claude -p entrypoint -> unattended", [], {"CLAUDE_CODE_ENTRYPOINT": "sdk-cli"}, "unattended",
     "env CLAUDE_CODE_ENTRYPOINT=sdk-cli"),
    ("terminal entrypoint -> interactive", [], {"CLAUDE_CODE_ENTRYPOINT": "cli"}, "interactive", "default"),
    ("SESSION_ATTENDED=0 -> unattended", [], {"CLAUDE_CODE_SESSION_ATTENDED": "0"}, "unattended",
     "env CLAUDE_CODE_SESSION_ATTENDED=0"),
    ("claude -p: SESSION_ATTENDED=0 with entrypoint sdk-cli -> unattended", [],
     {"CLAUDE_CODE_SESSION_ATTENDED": "0", "CLAUDE_CODE_ENTRYPOINT": "sdk-cli"}, "unattended",
     "env CLAUDE_CODE_SESSION_ATTENDED=0"),
    ("IDE host over stream-json: SESSION_ATTENDED=0 with another entrypoint stays interactive", [],
     {"CLAUDE_CODE_SESSION_ATTENDED": "0", "CLAUDE_CODE_ENTRYPOINT": "claude-vscode"}, "interactive", "default"),
    ("SESSION_ATTENDED=1 beats sdk entrypoint",[], {"CLAUDE_CODE_SESSION_ATTENDED": "1",
                                                     "CLAUDE_CODE_ENTRYPOINT": "sdk-cli"}, "interactive",
     "env CLAUDE_CODE_SESSION_ATTENDED=1"),
    ("setting CONDUCTOR_UNATTENDED=1 -> unattended", [], {"CONDUCTOR_UNATTENDED": "1"}, "unattended",
     "env CONDUCTOR_UNATTENDED=1"),
    ("setting TRUE is case-insensitive", [], {"CONDUCTOR_UNATTENDED": "TRUE"}, "unattended",
     "env CONDUCTOR_UNATTENDED=1"),
    ("setting 0 beats headless signals", [], {"CONDUCTOR_UNATTENDED": "0", "CLAUDE_CODE_SESSION_ATTENDED": "0"},
     "interactive", "env CONDUCTOR_UNATTENDED=0"),
    ("invalid setting is ignored", [], {"CONDUCTOR_UNATTENDED": "maybe"}, "interactive", "default"),
    ("--unattended flag beats everything", ["--flag", "unattended"], {"CONDUCTOR_UNATTENDED": "0"}, "unattended",
     "flag --unattended"),
    ("--interactive flag beats headless", ["--flag", "interactive"], {"CLAUDE_CODE_SESSION_ATTENDED": "0"},
     "interactive", "flag --interactive"),
]
for name, args, env, mode, source in cases:
    r = run(["bash", str(RUN_MODE)] + args, env=clean_env(**env))
    try:
        got = json.loads(r.stdout)
    except ValueError:
        got = {}
    check(r.returncode == 0 and got == {"mode": mode, "source": source}, f"run-mode: {name}",
          f"rc={r.returncode} out={r.stdout.strip()} err={r.stderr.strip()}")
r = run(["bash", str(RUN_MODE)], env=clean_env(CLAUDE_CODE_SESSION_ID="abc-123", CLAUDE_CODE_SESSION_ATTENDED="0"))
check(json.loads(r.stdout or "{}") == {"mode": "unattended", "source": "env CLAUDE_CODE_SESSION_ATTENDED=0",
                                       "session_id": "abc-123"},
      "run-mode: reports Claude Code's session id", r.stdout)
r = run(["bash", str(RUN_MODE)], env=clean_env(CLAUDE_CODE_SESSION_ID='x","mode":"interactive'))
check(r.returncode == 0 and json.loads(r.stdout or "{}") == {"mode": "interactive", "source": "default"},
      "run-mode: a session id with JSON in it is left out, not echoed", r.stdout)
for bad in (["--flag", "sometimes"], ["--flag"], ["--unattended"], ["$(touch pwned)"]):
    r = run(["bash", str(RUN_MODE)] + bad)
    check(r.returncode == 2 and r.stdout == "", f"run-mode: rejects {bad!r}", f"rc={r.returncode} out={r.stdout!r}")


# ---------------------------------------------------------------- 2. intent intake
def intake(prd, mode):
    r = run([sys.executable, str(INTAKE), "--prd", str(prd), "--mode", mode])
    try:
        return r.returncode, json.loads(r.stdout)
    except ValueError:
        return r.returncode, {"_stdout": r.stdout, "_stderr": r.stderr}


no_intent = FIX / "prd-no-intent.md"

rc, out = intake(no_intent, "unattended")
d = out.get("derived_intent", {})
check(rc == 0 and out.get("action") == "derive", "unattended + no Section 3.6 -> derive", json.dumps(out)[:300])
check(out.get("action") != "ask" and "ask" not in out, "unattended + no Section 3.6 never asks")
check(out.get("section_3_6", {}).get("present") is False,
      "a '## 3.6 Intent Engineering' line inside a code block is not a section")
check(d.get("derived") is True and d.get("sign_off_required") is True,
      "derived intent is marked derived: true and sign_off_required: true")
check(set(PARTS) <= set(d) and set(PARTS) <= set(d.get("derived_fields", [])),
      "derived intent fills all four parts and lists them in derived_fields")
goals = [o.get("goal") for o in d.get("objectives", [])]
check(goals == ["Let a team record and categorise expenses through a REST API",
                "Give finance a monthly export they can trust"],
      "objectives come from the PRD's goals, in order, without template placeholders", str(goals))
check(d.get("objectives", [{}])[0].get("signals") == ["success metric: p95 latency of POST /expenses",
                                                     "target: under 200 ms"],
      "an objective's metric and target columns become its signals", str(d.get("objectives", [{}])[0]))
check(d.get("users") == ["Business Owner (Finance lead)", "End Users (Team members)",
                         "Field engineer: Records expenses from the road.",
                         "Finance analyst: Runs the monthly export."],
      "users come from the PRD's stakeholders and personas (not its user journeys)", str(d.get("users")))
limits = d.get("hard_limits", [])
check({"Regulatory: Card numbers are never stored", "Technical: Python 3.12 and PostgreSQL only",
       "Every endpoint requires an API key"} <= set(limits) and "No hardcoded secrets" in limits,
      "hard limits come from the PRD's constraints and security sections plus the baseline", str(limits))
check(d.get("prohibited_behaviors") == ["Building out-of-scope item: Mobile app"],
      "out-of-scope items become prohibited behaviours", str(d.get("prohibited_behaviors")))
src = d.get("derived_from", [])
check({"2.2 Business Objectives", "2.4 Stakeholders", "5.1 User Personas", "3.4 Constraints",
       "4.3.2 Security Requirements", "3.2 Out of Scope"} <= set(src) and "5.2 User Journeys" not in src,
      "derived_from names the PRD sections used", str(src))

rc2, out2 = intake(no_intent, "unattended")
check(out2 == out, "derivation is deterministic")

rc, out = intake(no_intent, "interactive")
check(rc == 0 and out.get("action") == "ask" and out.get("ask", {}).get("missing") == PARTS
      and "derived_intent" not in out,
      "interactive + no Section 3.6 still asks, for all four parts", json.dumps(out)[:300])

for mode in ("unattended", "interactive"):
    rc, out = intake(FIX / "prd-with-intent.md", mode)
    check(rc == 0 and out.get("action") == "parse" and "derived_intent" not in out and "ask" not in out,
          f"complete Section 3.6 -> parse ({mode})", json.dumps(out)[:300])

rc, out = intake(FIX / "prd-partial-intent.md", "unattended")
d = out.get("derived_intent", {})
check(out.get("action") == "derive" and out["section_3_6"]["found"] == ["objectives"]
      and "objectives" not in d and {"trade_offs", "delegation_boundaries", "hard_limits"} <= set(d)
      and "objectives" not in d.get("derived_fields", []),
      "partial Section 3.6 (placeholders only in three parts): only the missing parts are derived",
      json.dumps(out)[:400])
check("users" in d and "prohibited_behaviors" in d,
      "partial Section 3.6 without users or prohibited behaviours: both are derived", json.dumps(d)[:300])
with tempfile.TemporaryDirectory() as td:
    extra = Path(td) / "partial-extra.md"
    text = (FIX / "prd-partial-intent.md").read_text()
    anchor = "#### 3.6.2 Trade-Off Rules"
    assert anchor in text, "fixture has no 3.6.2 heading"
    extra.write_text(text.replace(anchor, "#### 3.6.5 Users\n\n- Finance reviewers who approve exports\n\n"
                                          "#### 3.6.6 Prohibited Behaviors\n\n- Emailing ledgers outside the company\n\n"
                                  + anchor))
    rc, out = intake(extra, "unattended")
    d = out.get("derived_intent", {})
    check(rc == 0 and out.get("action") == "derive" and "users" not in d and "prohibited_behaviors" not in d
          and "users" not in d.get("derived_fields", []) and "prohibited_behaviors" not in d.get("derived_fields", [])
          and {"trade_offs", "delegation_boundaries", "hard_limits"} <= set(d)
          and out["section_3_6"].get("also_filled") == ["users", "prohibited_behaviors"],
          "partial Section 3.6 that fills users and prohibited behaviours keeps them: neither is derived",
          json.dumps(out)[:500])
rc, out = intake(FIX / "prd-with-intent.md", "unattended")
check("derived_marker" not in out, "a Section 3.6 a person wrote carries no derived marker")
with tempfile.TemporaryDirectory() as td:
    marked = Path(td) / "marked.md"
    text = (FIX / "prd-with-intent.md").read_text()
    head, sep, rest = text.partition("Intent Engineering")
    assert sep, "fixture has no Intent Engineering heading"
    line_end = rest.index("\n")
    marked.write_text(head + sep + rest[:line_end + 1]
                      + "\n> Derived in an unattended run from sections 2.2 Business Objectives, 3.4 Constraints;"
                        " needs human sign-off.\n" + rest[line_end + 1:])
    for mode in ("unattended", "interactive"):
        rc, out = intake(marked, mode)
        m = out.get("derived_marker", {})
        check(rc == 0 and out.get("action") == "parse" and m.get("derived") is True
              and m.get("sign_off_required") is True
              and m.get("derived_from") == ["2.2 Business Objectives", "3.4 Constraints"],
              f"a Section 3.6 the research agent derived keeps derived: true and its sources ({mode})",
              json.dumps(out)[:400])
rc, out = intake(FIX / "prd-partial-intent.md", "interactive")
check(out.get("action") == "ask" and out["ask"]["missing"] == ["trade_offs", "delegation_boundaries", "hard_limits"],
      "partial Section 3.6, interactive: asks for exactly the missing parts", json.dumps(out)[:300])

with tempfile.TemporaryDirectory() as td:
    marker = Path(td) / "pwned"
    evil = Path(td) / "evil.md"
    evil.write_text(f"# A\n\n## Goals\n- $(touch {marker}) `touch {marker}` " + "x" * 600 + "\n\n# B\n")
    rc, out = intake(evil, "unattended")
    goal = out.get("derived_intent", {}).get("objectives", [{}])[0].get("goal", "")
    check(rc == 0 and not marker.exists() and len(goal) <= 300,
          "PRD text is never executed and each item is capped at 300 characters", f"len={len(goal)}")
    slow = Path(td) / "slow.md"
    slow.write_text("# x" + " " * 20000 + "a\n## Goals\n- Ship it\n" + ("#" * 3 + " " + "\t " * 5000 + "#\n") * 20)
    import time
    t0 = time.monotonic()
    rc, out = intake(slow, "unattended")
    took = time.monotonic() - t0
    check(rc == 0 and took < 10, "a crafted heading line cannot stall the intake (no regex backtracking)",
          f"rc={rc} took={took:.1f}s")
    for label, text in (("an unclosed <!-- flood", "# A\n\n## Goals\n- Ship it\n" + "<!-- x\n" * 100000),
                        ("a heading of 80000 '['", "# A\n\n## " + "[" * 80000 + "\n- Ship it\n")):
        flood = Path(td) / "flood.md"
        flood.write_text(text)
        t0 = time.monotonic()
        rc, out = intake(flood, "unattended")
        took = time.monotonic() - t0
        check(rc == 0 and took < 10, f"{label} cannot stall the intake", f"rc={rc} took={took:.1f}s")
    big = Path(td) / "big.md"
    big.write_text("# A\n\n## Goals\n- Ship it\n" + "x" * 2_100_000 + "\n")
    rc, out = intake(big, "unattended")
    check(rc == 2, "a PRD over 2 MB exits 2 instead of being parsed")
    rc, out = intake(Path(td) / "missing.md", "unattended")
    check(rc == 2, "an unreadable PRD exits 2")

try:
    import jsonschema  # noqa: F401
    schema = json.loads((ROOT / "schemas" / "conductor-state.schema.json").read_text())
    rc, out = intake(no_intent, "unattended")
    state = {"intent": out.get("derived_intent", {}),
             "run_mode": {"mode": "unattended", "source": "env CLAUDE_CODE_SESSION_ATTENDED=0",
                          "detected_at": "2026-12-11T00:00:00Z",
                          "decisions": [{"ask_point": "intent-missing", "behaviour": "default",
                                         "decision": "derived intent from PRD", "phase": 1}],
                          "stopped": None}}
    sub = {"$schema": schema.get("$schema"), "type": "object",
           "properties": {"intent": schema["properties"]["intent"],
                          "run_mode": schema["properties"].get("run_mode", False)},
           "$defs": schema.get("$defs", {}), "definitions": schema.get("definitions", {})}
    errs = [e.message for e in jsonschema.Draft202012Validator(sub).iter_errors(state)]
    check(not errs, "derived intent and run_mode validate against the state schema", "; ".join(errs)[:300])
    bad = dict(state, run_mode={"mode": "headless", "source": "x"})
    check(any(True for _ in jsonschema.Draft202012Validator(sub).iter_errors(bad)),
          "the schema rejects an unknown run mode")
except ImportError:
    print("SKIP: jsonschema not installed; schema checks not run")


# ---------------------------------------------------------------- 3. ask guard
SESSION = "11111111-2222-3333-4444-555555555555"


def guard(env, state=None, session=SESSION):
    with tempfile.TemporaryDirectory() as td:
        if state is not None:
            (Path(td) / "conductor-state.json").write_text(json.dumps(state))
        payload = json.dumps({"session_id": session, "tool_name": "AskUserQuestion",
                              "tool_input": {"questions": []}, "cwd": td})
        r = run(["bash", str(GUARD)], env=env, cwd=td, stdin=payload)
        return r.returncode, r.stdout


def denies(out):
    try:
        h = json.loads(out)["hookSpecificOutput"]
        return h["hookEventName"] == "PreToolUse" and h["permissionDecision"] == "deny" \
            and "docs/UNATTENDED.md" in h["permissionDecisionReason"]
    except (ValueError, KeyError, TypeError):
        return False


rc, out = guard(clean_env())
check(rc == 0 and out.strip() == "", "ask-guard: interactive, no workflow -> question goes through", out)
rc, out = guard(clean_env(), {"run_mode": {"mode": "interactive", "source": "default"}})
check(rc == 0 and out.strip() == "", "ask-guard: interactive workflow -> question goes through", out)
workflow = {"run_mode": {"mode": "unattended", "source": "env CLAUDE_CODE_SESSION_ATTENDED=0", "session_id": SESSION}}
rc, out = guard(clean_env(CONDUCTOR_UNATTENDED="0", CLAUDE_CODE_SESSION_ATTENDED="0"), workflow)
check(rc == 0 and out.strip() == "", "ask-guard: operator forced interactive -> question goes through", out)
rc, out = guard(clean_env(CLAUDE_CODE_SESSION_ATTENDED="0"), workflow)
check(rc == 0 and denies(out), "ask-guard: headless session in a workflow -> refused with a pointer to the table", out)
rc, out = guard(clean_env(CONDUCTOR_UNATTENDED="1"), {"run_mode": {"mode": "interactive", "source": "default"}})
check(rc == 0 and denies(out), "ask-guard: CONDUCTOR_UNATTENDED=1 in a workflow -> refused", out)
rc, out = guard(clean_env(CLAUDE_CODE_SESSION_ATTENDED="0", CLAUDE_CODE_ENTRYPOINT="claude-vscode"), workflow)
check(rc == 0 and out.strip() == "",
      "ask-guard: an IDE host reporting SESSION_ATTENDED=0 under another entrypoint -> question goes through", out)
for env in ({"CONDUCTOR_UNATTENDED": "1"}, {"CLAUDE_CODE_SESSION_ATTENDED": "0"}, {"CLAUDE_CODE_ENTRYPOINT": "sdk-cli"}):
    rc, out = guard(clean_env(**env))
    check(rc == 0 and out.strip() == "",
          f"ask-guard: outside a conductor workflow it never interferes, even when unattended ({env})", out)
flag_state = {"run_mode": {"mode": "unattended", "source": "flag --unattended", "session_id": SESSION}}
rc, out = guard(clean_env(CLAUDE_CODE_SESSION_ATTENDED="1"), flag_state)
check(rc == 0 and denies(out), "ask-guard: --unattended given in this session -> refused", out)
rc, out = guard(clean_env(CONDUCTOR_UNATTENDED="0"), flag_state)
check(rc == 0 and out.strip() == "", "ask-guard: CONDUCTOR_UNATTENDED=0 overrides a --unattended state", out)
interactive_flag = {"run_mode": {"mode": "interactive", "source": "flag --interactive", "session_id": SESSION}}
for env in ({"CONDUCTOR_UNATTENDED": "1", "CLAUDE_CODE_ENTRYPOINT": "cli", "CLAUDE_CODE_SESSION_ATTENDED": "1"},
            {"CONDUCTOR_UNATTENDED": "1"}, {"CLAUDE_CODE_SESSION_ATTENDED": "0"}):
    rc, out = guard(clean_env(**env), interactive_flag)
    check(rc == 0 and out.strip() == "",
          f"ask-guard: --interactive given in this session wins over the environment ({env})", out)
rc, out = guard(clean_env(CONDUCTOR_UNATTENDED="1"),
                dict(interactive_flag, run_mode=dict(interactive_flag["run_mode"],
                                                     session_id="99999999-0000-0000-0000-000000000000")))
check(rc == 0 and denies(out),
      "ask-guard: an --interactive state left by another session does not override CONDUCTOR_UNATTENDED=1", out)
rc, out = guard(clean_env(CONDUCTOR_UNATTENDED="1"), interactive_flag, session="")
check(rc == 0 and denies(out),
      "ask-guard: a payload without a session id never matches an --interactive state", out)
rc, out = guard(clean_env(CLAUDE_CODE_SESSION_ATTENDED="1"), workflow)
check(rc == 0 and out.strip() == "",
      "ask-guard: resuming a headless run's session interactively (same session id, env source) -> question "
      "goes through", out)
stale = {"run_mode": {"mode": "unattended", "source": "env CLAUDE_CODE_SESSION_ATTENDED=0",
                      "session_id": "99999999-0000-0000-0000-000000000000"}}
for env in ({"CONDUCTOR_UNATTENDED": "0"}, {"CLAUDE_CODE_SESSION_ATTENDED": "1"}, {"CLAUDE_CODE_ENTRYPOINT": "cli"}, {}):
    rc, out = guard(clean_env(**env), stale)
    check(rc == 0 and out.strip() == "",
          f"ask-guard: unattended state left by another session does not block an interactive question ({env})", out)
rc, out = guard(clean_env(), {"run_mode": {"mode": "unattended", "source": "flag --unattended"}})
check(rc == 0 and out.strip() == "", "ask-guard: unattended state with no session id is not trusted", out)
rc, out = guard(clean_env(), flag_state, session="")
check(rc == 0 and out.strip() == "", "ask-guard: a payload without a session id never matches the state", out)
if shutil.which("jq") is None:
    print("NOTE: jq not on PATH; ask-guard read the state through the python fallback")

hooks = json.loads((ROOT / "hooks" / "hooks.json").read_text())["hooks"]
pre = [h for entry in hooks.get("PreToolUse", []) if entry.get("matcher") == "AskUserQuestion"
       for h in entry.get("hooks", [])]
check(any("hooks/scripts/ask-guard.sh" in h.get("command", "") for h in pre),
      "hooks.json registers ask-guard.sh as a PreToolUse hook on AskUserQuestion")


# ---------------------------------------------------------------- 4. prompt contract
conductor = (ROOT / "agents" / "conductor.md").read_text()
conduct = (ROOT / "commands" / "conduct.md").read_text()
setup = (ROOT / "agents" / "conductor-project-setup.md").read_text()
check("`ask` (interactive mode): If intent section missing from BRD: **ASK the user**" in conductor,
      "conductor.md: interactive mode still asks for missing intent")
check("scripts/intent-intake.py\" --prd <BRD path> --mode <run_mode.mode>" in conductor
      and "`derive` (unattended mode): do not ask" in conductor,
      "conductor.md: step 4b runs intent-intake and derives in unattended mode")
check("## RUN MODE: INTERACTIVE OR UNATTENDED" in conductor and "scripts/run-mode.sh" in conductor
      and "data/unattended-ask-points.json" in conductor and "run_mode.stopped" in conductor,
      "conductor.md: RUN MODE section detects, records and applies the ask-point table")
check("Interactive mode** keeps every behaviour" in conductor,
      "conductor.md: interactive mode is declared unchanged")
check("### Run mode flags" in conduct and "--unattended" in conduct.split("\n---", 2)[1]
      and "Decide the run mode again" in conduct,
      "conduct.md: --unattended/--interactive flags, mode decided on new and re-decided on resume")
check("intent-intake.py\" --prd <BRD path> --mode unattended" in setup,
      "project-setup: the intent questionnaire derives instead of asking when unattended")

print(f"\n{passed} passed, {len(failures)} failed")
sys.exit(1 if failures else 0)
