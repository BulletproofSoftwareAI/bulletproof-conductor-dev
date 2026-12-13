#!/usr/bin/env python3
"""test-review-budget-state.py - the review budget fits this plugin's state, gates and audit trail.

conductor-kernel's scripts/review-budget.py caps review rounds and records its decisions in
conductor-state.json under "review_budget". This plugin owns the state schema, the phase-gate hook
and the conductor prose that act on those decisions. The cases:

  1. A state carrying a review_budget block (gates, open_items, cap_hits, stopped) passes
     schemas/conductor-state.schema.json; a cap hit with an unknown action or kind does not.
  2. The phase-gate hook lets a phase-2 exit through when a capped gate was CARRIED FORWARD
     (verification_status = advisory_pass_with_findings) and prints no schema warning, and
     BLOCKS it when the gate was STOPPED (verification_status = fail). The hook acts on the gate
     value the conductor writes as agents/conductor.md tells it to; it does not read
     review_budget.stopped itself.
  3. The audit emitter (byte-identical with the kernel's) turns each new cap hit into one
     review_cap_hit / review_cap_stop event.
  4. agents/conductor.md carries the decision table for every line the script prints, and the
     old uncapped "ESCALATE to user" loop rule is gone.
  5. With CONDUCTOR_KERNEL_ROOT pointing at a kernel checkout that ships review-budget.py, a state
     the real script wrote is schema-valid too (skipped, visibly, without one).

Usage: python3 tests/test-review-budget-state.py      Exit 0 = all pass.
"""

import copy
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCHEMA = os.path.join(ROOT, "schemas", "conductor-state.schema.json")
FIXTURE = os.path.join(ROOT, "tests", "fixtures", "gates", "phase2-gates-pass.json")
HOOK = os.path.join(ROOT, "hooks", "scripts", "post-state-write.sh")
EMITTER = os.path.join(ROOT, "hooks", "scripts", "lib", "audit_emitter.py")
CONDUCTOR = os.path.join(ROOT, "agents", "conductor.md")
PASS = FAIL = SKIP = 0
TMP = []


def ok(msg):
    global PASS
    PASS += 1
    print(f"PASS {msg}")


def bad(msg, detail=""):
    global FAIL
    FAIL += 1
    print(f"FAIL {msg}")
    if detail:
        print(f"     {detail[:600]}")


def skip(msg):
    global SKIP
    SKIP += 1
    print(f"SKIP {msg}")


HIT = {"at": "2026-12-11T07:39:00Z", "kind": "review_rounds", "phase": "2", "gate": "post_architect",
       "reviewer": "conductor-kernel:critic", "limit": 2, "used": 2, "action": "carry_forward",
       "finding_ids": ["MEDIUM-1"], "reason": "review cap of 2 rounds reached at gate 2:post_architect"}
BUDGET = {
    "config": {"max_review_rounds": 2, "max_review_rounds_by_phase": {"3": 3},
               "validation_budget_seconds": 300, "stop_severities": ["CRITICAL"],
               "security_stop_severities": ["CRITICAL", "HIGH"]},
    "gates": {"2:post_architect": {"phase": "2", "gate": "post_architect", "rounds_used": 2,
                                   "max_rounds": 2, "status": "carried_forward",
                                   "history": [{"round": 1, "blocking": 1}, {"round": 2, "blocking": 1}]}},
    "open_items": [{"id": "MEDIUM-1", "severity": "MEDIUM", "category": "design", "title": "x",
                    "source": "", "security": False, "phase": "2", "gate": "post_architect",
                    "round": 2, "reviewer": "conductor-kernel:critic", "recorded_at": "2026-12-11T07:39:00Z",
                    "status": "open"}],
    "cap_hits": [HIT],
    "stopped": None,
}


def fixture_state(gate_value, budget):
    with open(FIXTURE) as f:
        s = json.load(f)
    s["verification_status"]["post_architect"] = gate_value
    s["review_budget"] = budget
    return s


# 1. Schema -----------------------------------------------------------------------------
try:
    import jsonschema
except ImportError:
    jsonschema = None
if jsonschema is None:
    skip("schema cases: python jsonschema is not installed")
else:
    with open(SCHEMA) as f:
        schema = json.load(f)
    try:
        jsonschema.validate(fixture_state("advisory_pass_with_findings", BUDGET), schema)
        ok("schema: a state with a review_budget block is valid")
    except jsonschema.ValidationError as e:
        bad("schema: a state with a review_budget block is valid", e.message)
    for desc, mutate in [("an unknown cap-hit action", lambda b: b["cap_hits"][0].update(action="ignore")),
                         ("an unknown cap-hit kind", lambda b: b["cap_hits"][0].update(kind="tokens")),
                         ("an unknown gate status", lambda b: b["gates"]["2:post_architect"].update(status="waived")),
                         ("an open item without a severity", lambda b: b["open_items"][0].pop("severity"))]:
        b = copy.deepcopy(BUDGET)
        mutate(b)
        try:
            jsonschema.validate(fixture_state("advisory_pass_with_findings", b), schema)
            bad(f"schema rejects {desc}")
        except jsonschema.ValidationError:
            ok(f"schema rejects {desc}")

# 2. Phase-gate hook ----------------------------------------------------------------------
def run_hook(state):
    d = tempfile.mkdtemp(prefix="rb-hook.")
    TMP.append(d)
    p = os.path.join(d, "conductor-state.json")
    state = copy.deepcopy(state)
    state["current_phase"]["number"] = 3
    with open(p, "w") as f:
        json.dump(state, f, indent=2)
    os.makedirs(os.path.join(d, ".conductor-cache"))
    with open(os.path.join(d, ".conductor-cache", "conductor_last_phase"), "w") as f:
        f.write("2\n")
    env = dict(os.environ, CONDUCTOR_AUDIT_SUBSTRATE_CONFIG=os.path.join(d, "no-audit-config.json"))
    r = subprocess.run(["bash", HOOK], input=json.dumps({"tool_input": {"file_path": p}}).encode(),
                       stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env, timeout=120)
    return r.returncode, r.stdout.decode() + r.stderr.decode()


if shutil.which("jq") is None:
    skip("hook cases: jq is not installed (the hook does not gate without it)")
else:
    rc, out = run_hook(fixture_state("advisory_pass_with_findings", BUDGET))
    if rc == 0 and "schema validation failed" not in out:
        ok("hook: a carried-forward gate (advisory_pass_with_findings) lets the phase continue")
    else:
        bad("hook: carried-forward gate lets the phase continue", f"rc={rc} {out}")
    stopped = copy.deepcopy(BUDGET)
    stopped["gates"]["2:post_architect"]["status"] = "stopped"
    stopped["open_items"][0].update(id="HIGH-1", severity="HIGH", category="supply-chain", status="blocks_run")
    stopped["cap_hits"][0].update(action="stop", finding_ids=["HIGH-1"])
    stopped["stopped"] = {"at": "2026-12-11T07:39:00Z", "phase": "2", "gate": "post_architect",
                          "reason": "security-critical", "finding_ids": ["HIGH-1"]}
    rc, out = run_hook(fixture_state("fail", stopped))
    if rc == 2 and '"block"' in out:
        ok("hook: a stopped gate (fail) blocks the phase exit")
    else:
        bad("hook: a stopped gate blocks the phase exit", f"rc={rc} {out}")

# 3. Audit emitter ------------------------------------------------------------------------
spec = importlib.util.spec_from_file_location("audit_emitter", EMITTER)
em = importlib.util.module_from_spec(spec)
spec.loader.exec_module(em)
prior = {"project_name": "t", "review_budget": {"cap_hits": [HIT]}}
stop_hit = dict(HIT, action="stop", finding_ids=["HIGH-1"], gate="post_ciso")
current = {"project_name": "t", "review_budget": {"cap_hits": [HIT, stop_hit]}}
evs = [e for e in em.detect_events(prior, current) if e["event_type"].startswith("review_cap")]
if [e["event_type"] for e in evs] == ["review_cap_stop"] and evs[0]["payload"]["gate"] == "post_ciso":
    ok("emitter: one event per new cap hit; a stop is review_cap_stop")
else:
    bad("emitter: one event per new cap hit", json.dumps(evs))
evs = [e["event_type"] for e in em.detect_events({}, prior) if e["event_type"].startswith("review_cap")]
(ok if evs == ["review_cap_hit"] else bad)("emitter: a carry-forward is review_cap_hit")

# 4. Conductor prose ----------------------------------------------------------------------
with open(CONDUCTOR) as f:
    prose = f.read()
for line in ("REVIEW-BUDGET: PASS", "REVIEW-BUDGET: REVISE", "REVIEW-BUDGET: CARRY_FORWARD",
             "REVIEW-BUDGET: STOP"):
    (ok if f"`{line}`" in prose else bad)(f"conductor.md tells the conductor what to do on `{line}`")
for needle in ("scripts/review-budget.py", " round --state conductor-state.json", "report --state",
               "docs/OPEN-ITEMS.md", "advisory_pass_with_findings", "CONDUCTOR_VALIDATION_BUDGET_SECONDS"):
    (ok if needle in prose else bad)(f"conductor.md names {needle.strip()}")
(ok if "Believe it only if `conductor-state.json` `review_budget.cap_hits` has a new `validation_time`" in prose
 else bad)("conductor.md checks a validator's REVIEW-BUDGET line against the recorded cap hit "
           "(validator text alone cannot turn a FAIL into a carry-forward)")
(ok if "remediation_loops < 3? If exceeded, ESCALATE to user" not in prose else bad)(
    "conductor.md no longer escalates an uncapped loop to a user who is not there")

# 5. Real kernel script, when a checkout is named ----------------------------------------
kroot = os.environ.get("CONDUCTOR_KERNEL_ROOT", "")
rb = os.path.join(kroot, "scripts", "review-budget.py") if kroot else ""
if not rb or not os.path.isfile(rb):
    skip("real review-budget.py: set CONDUCTOR_KERNEL_ROOT to a conductor-kernel checkout that has it")
elif jsonschema is None:
    skip("real review-budget.py: python jsonschema is not installed")
else:
    d = tempfile.mkdtemp(prefix="rb-real.")
    TMP.append(d)
    p = os.path.join(d, "conductor-state.json")
    with open(FIXTURE) as f:
        base = json.load(f)
    with open(p, "w") as f:
        json.dump(base, f)
    ff = os.path.join(d, "f.json")
    with open(ff, "w") as f:
        json.dump([{"id": "HIGH-1", "severity": "HIGH", "category": "security", "title": "x"}], f)
    env = {k: v for k, v in os.environ.items() if not k.startswith("CONDUCTOR_REVIEW_MAX_ROUNDS")}
    env["CONDUCTOR_AUDIT_SUBSTRATE_CONFIG"] = os.path.join(d, "none.json")
    codes = []
    for _ in range(5):
        r = subprocess.run([sys.executable, rb, "round", "--state", p, "--phase", "2", "--gate",
                            "post_architect", "--reviewer", "conductor-kernel:critic", "--findings", ff],
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env, timeout=60)
        codes.append(r.returncode)
        if r.returncode != 10:
            break
    r = subprocess.run([sys.executable, rb, "run", "--state", p, "--phase", "2", "--gate", "gemini-x",
                        "--label", "gemini-validator", "--budget", "1", "--", "sleep", "30"],
                       stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env, timeout=60)
    with open(p) as f:
        written = json.load(f)
    try:
        jsonschema.validate(written, schema)
        valid = True
    except jsonschema.ValidationError as e:
        valid = e.message
    if codes == [10, 20] and r.returncode == 124 and valid is True:
        ok("real review-budget.py: its state (a STOP and a validation timeout) is schema-valid here")
    else:
        bad("real review-budget.py state", f"codes={codes} run={r.returncode} valid={valid}")

for d in TMP:
    shutil.rmtree(d, ignore_errors=True)
print(f"\nreview-budget-state: {PASS} passed, {FAIL} failed, {SKIP} skipped")
sys.exit(1 if FAIL else 0)
