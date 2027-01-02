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
  5. With CONDUCTOR_KERNEL_ROOT pointing at a kernel checkout that ships review-budget.py, the real
     script's exit contract holds and the state it wrote is schema-valid too (skipped, visibly,
     without one): a re-review that lists the CRITICAL under "resolved" PASSes, a plain [] after a
     CRITICAL does not (REVISE below the cap, STOP at it), a validator that exits 124 by itself is
     125, one killed by signal N is 128+N, a STOP it cannot record (read-only state directory) is
     still exit 124 ending in REVIEW-BUDGET: STOP, and per-finding history, severity_raw and detected_by validate.
  6. With the same checkout, the review_budget block of schemas/conductor-state.schema.json equals
     the kernel's workflow-state schema apart from descriptions.
  7. A must-fix (kernel 0.5.0) refuses the release until a closing review, a state of 0.4.0 reads as before, and
     the phase-gate hook lets the run go on: with recorded states and, given a checkout, with the live script.

Usage: python3 tests/test-review-budget-state.py      Exit 0 = all pass.
With REVIEW_BUDGET_REQUIRE_KERNEL=1 (CI, next to the pinned kernel) cases 5, 6 and 7 fail instead of
skipping when they cannot run.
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


# CI sets REVIEW_BUDGET_REQUIRE_KERNEL=1 next to a pinned kernel checkout: then the kernel cases
# (5, 6) must run, and a reason to skip them is a failure.
REQUIRE_KERNEL = os.environ.get("REVIEW_BUDGET_REQUIRE_KERNEL") == "1"


def kernel_skip(msg):
    if REQUIRE_KERNEL:
        bad(f"{msg} (REVIEW_BUDGET_REQUIRE_KERNEL=1)")
    else:
        skip(msg)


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
    s["review_budget"] = {**budget, "gates": {**s["review_budget"]["gates"], **budget["gates"]}}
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
(ok if "`REVIEW-BUDGET: CARRY_FORWARD` is believed only if `conductor-state.json` `review_budget.cap_hits` "
       "has a new `validation_time`" in prose
 else bad)("conductor.md checks a validator's CARRY_FORWARD against the recorded cap hit "
           "(validator text alone cannot turn a FAIL into a carry-forward)")
(ok if "`REVIEW-BUDGET: STOP` is always obeyed" in prose and "STOP not recorded in conductor-state.json" in prose
 else bad)("conductor.md obeys a validator's STOP even when the runner could not record it, and says so")
(ok if "Believe it only if" not in prose else bad)(
    "conductor.md no longer makes a STOP depend on the state file")
for needle in ('{"findings": [...], "resolved": [...]}', "| no `REVIEW-BUDGET:` line | 2 |",
               "| no `REVIEW-BUDGET:` line | any other (1, 126, 127, ...) |",
               "125 means the validator itself exited 124 (mapped to 125) or 125 (passed through unchanged)",
               "Exit 20 is a STOP even when stderr says it was NOT recorded",
               "125 means the validator itself exited 124", "128+N that it was killed by signal N"):
    (ok if needle in prose else bad)(f"conductor.md covers {needle}")
with open(os.path.join(ROOT, "commands", "conduct.md")) as f:
    conduct = f.read()
for needle in ("| any | 125 |", "or exited 125 (passed through unchanged)", "| any | 128+N |",
               "| any, with a `review-budget: ERROR:` line on stderr | 2 |",
               "| any, with a Python traceback on stderr | 1 |", "| any | 126 / 127 |",
               "| any | any other (1 without a traceback, ...) |",
               'unless stderr says "this STOP was NOT recorded"',
               '`{"findings": [...], "resolved": [...]}`'):
    (ok if needle in conduct else bad)(f"conduct.md covers {needle}")
(ok if "remediation_loops < 3? If exceeded, ESCALATE to user" not in prose else bad)(
    "conductor.md no longer escalates an uncapped loop to a user who is not there")

# 5. Real kernel script, when a checkout is named ----------------------------------------
kroot = os.environ.get("CONDUCTOR_KERNEL_ROOT", "")
rb = os.path.join(kroot, "scripts", "review-budget.py") if kroot else ""
if not rb or not os.path.isfile(rb):
    kernel_skip("real review-budget.py: set CONDUCTOR_KERNEL_ROOT to a conductor-kernel checkout that has it")
elif jsonschema is None:
    kernel_skip("real review-budget.py: python jsonschema is not installed")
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
    run_last = (r.stdout.decode().strip().splitlines() or [""])[-1]

    def fresh(name):
        """A new state file in a folder of its own: a STOP elsewhere must not decide these rounds, and
        since 0.6.0 the kernel keeps a mark of each run beside the state, so two states of one run in
        one folder count as one that lost its reviews."""
        os.makedirs(os.path.join(d, name))
        sp = os.path.join(d, name, f"{name}.json")
        with open(sp, "w") as fh:
            json.dump(base, fh)
        return sp

    def check(cond, msg, detail):
        (ok(msg) if cond else bad(msg, detail))

    def rounds(sp, phase, gate, files):
        """Record one round per findings object in state sp; return the exit codes."""
        out = []
        for n, content in enumerate(files):
            fp = os.path.join(d, f"{phase}-{gate}-{n}.json")
            with open(fp, "w") as fh:
                json.dump(content, fh)
            rr = subprocess.run([sys.executable, rb, "round", "--state", sp, "--phase", phase, "--gate",
                                 gate, "--reviewer", "conductor-kernel:critic", "--findings", fp],
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env, timeout=60)
            out.append(rr.returncode)
        return out

    crit = [{"id": "CRITICAL-1", "Severity": " Crit\n", "category": "design", "title": "x"}]
    sp_resolved = fresh("resolved")
    resolved = rounds(sp_resolved, "2", "post_ciso", [crit, {"findings": [], "resolved": ["CRITICAL-1"]}])
    sp_cap = fresh("plain-cap")
    plain_cap = rounds(sp_cap, "2", "post_implementation", [crit, []])
    plain_open = rounds(fresh("plain-open"), "3", "post_qa", [crit, []])
    # Any key case, an alias, and a finding with no severity at all (counts as CRITICAL).
    odd = [{"id": "ODD-1", "SEVERITY": "Crit ", "title": "x"}, {"id": "ODD-2", "title": "no severity"}]
    sp_raw = fresh("raw")
    raw_codes = rounds(sp_raw, "2", "post_architect", [odd, odd])
    own124 = subprocess.run([sys.executable, rb, "run", "--state", p, "--phase", "2", "--gate", "gemini-y",
                             "--label", "gemini-validator", "--budget", "30", "--", "sh", "-c", "exit 124"],
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env, timeout=60)
    killed = subprocess.run([sys.executable, rb, "run", "--state", p, "--phase", "2", "--gate", "gemini-z",
                             "--label", "gemini-validator", "--budget", "30", "--", "sh", "-c", "kill -TERM $$"],
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env, timeout=60)
    # A STOP the runner cannot record: tier MAJOR, state directory read-only. The runner still
    # exits 124 with REVIEW-BUDGET: STOP last and says on stderr that it was NOT recorded; the
    # state file is unchanged, so the conductor must obey the STOP without a cap hit to check.
    ro = tempfile.mkdtemp(prefix="rb-ro.")
    TMP.append(ro)
    ro_state = os.path.join(ro, "conductor-state.json")
    with open(ro_state, "w") as fh:
        json.dump(dict(base, tier="MAJOR"), fh)
    with open(ro_state, "rb") as fh:
        ro_before = fh.read()
    os.chmod(ro, 0o500)
    try:
        if os.access(ro, os.W_OK):
            ro_result = None  # root: mode bits do not apply, the case cannot be built here
        else:
            rr = subprocess.run([sys.executable, rb, "run", "--state", ro_state, "--phase", "2", "--gate",
                                 "gemini-ro", "--label", "gemini-validator", "--budget", "1", "--",
                                 "sleep", "30"],
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env, timeout=60)
            with open(ro_state, "rb") as fh:
                ro_result = (rr.returncode, (rr.stdout.decode().strip().splitlines() or [""])[-1],
                             "NOT recorded" in rr.stderr.decode(), fh.read() == ro_before)
    finally:
        os.chmod(ro, 0o700)
    if ro_result is None:
        skip("real review-budget.py: unrecorded STOP needs a non-root user (read-only directory)")
    else:
        check(ro_result == (124, "REVIEW-BUDGET: STOP", True, True),
              "real review-budget.py: a STOP it cannot record (read-only state) is still exit 124 ending in "
              "REVIEW-BUDGET: STOP, stderr NOT recorded, state unchanged",
              f"(rc, last line, stderr says NOT recorded, state unchanged) = {ro_result}")
    with open(p) as f:
        written = json.load(f)
    with open(sp_resolved) as f:
        written_resolved = json.load(f)
    with open(sp_cap) as f:
        written_cap = json.load(f)
    with open(sp_raw) as f:
        written_raw = json.load(f)
    valid = True
    for w in (written, written_resolved, written_cap, written_raw):
        try:
            jsonschema.validate(w, schema)
        except jsonschema.ValidationError as e:
            valid = e.message
    if codes == [10, 20] and r.returncode == 124 and run_last in ("REVIEW-BUDGET: CARRY_FORWARD",
                                                                  "REVIEW-BUDGET: STOP"):
        ok("real review-budget.py: a security HIGH stops at the cap; a budget hit is exit 124 "
           "ending in a REVIEW-BUDGET line")
    else:
        bad("real review-budget.py: cap and budget hit", f"codes={codes} run={r.returncode} last={run_last!r}")
    check(resolved == [10, 0],
        "real review-budget.py: a re-review listing the CRITICAL under \"resolved\" PASSes", f"codes={resolved}")
    check(plain_cap == [10, 20],
        "real review-budget.py: a plain [] after a CRITICAL is STOP at the cap, never PASS", f"codes={plain_cap}")
    check(plain_open == [10, 10],
        "real review-budget.py: a plain [] after a CRITICAL is REVISE below the cap", f"codes={plain_open}")
    check(raw_codes == [10, 20],
          "real review-budget.py: a missing severity and an upper-case key alias count as CRITICAL (STOP at the cap)",
          f"codes={raw_codes}")
    check(killed.returncode == 128 + 15 and b"REVIEW-BUDGET:" not in killed.stdout,
          "real review-budget.py: a validator killed by SIGTERM from outside is 128+15, not a budget hit",
          f"rc={killed.returncode}")
    check(own124.returncode == 125,
        "real review-budget.py: a validator that exits 124 by itself is exit 125", f"rc={own124.returncode}")
    rbs = written.get("review_budget") or {}
    rbr = written_resolved.get("review_budget") or {}
    hist = (rbr.get("gates") or {}).get("2:post_ciso", {}).get("findings") or []
    raws = {i.get("id"): (i.get("severity"), i.get("severity_raw", "<absent>"))
            for i in (written_raw.get("review_budget") or {}).get("open_items") or []}
    detected = [h.get("detected_by") for h in rbs.get("cap_hits") or [] if h.get("kind") == "validation_time"]
    shapes = (any(h.get("id") == "CRITICAL-1" and h.get("resolved") is True for h in hist)
              and raws == {"ODD-1": ("CRITICAL", "Crit "), "ODD-2": ("CRITICAL", None)}
              and detected == ["runner_budget"])
    if valid is True and shapes:
        ok("real review-budget.py: its state (finding history, severity_raw, detected_by, a STOP) "
           "is schema-valid here")
    else:
        bad("real review-budget.py state", f"valid={valid} history={hist} raws={raws} detected={detected}")

# 6. Same review_budget schema as the kernel's, apart from descriptions -------------------
kschema = os.path.join(kroot, "schemas", "workflow-state.schema.json") if kroot else ""
if not kschema or not os.path.isfile(kschema):
    kernel_skip("review_budget schema equals the kernel's: set CONDUCTOR_KERNEL_ROOT to a kernel checkout")
else:
    def _nodesc(o):
        if isinstance(o, dict):
            return {k: _nodesc(v) for k, v in o.items() if k != "description"}
        if isinstance(o, list):
            return [_nodesc(x) for x in o]
        return o
    with open(kschema) as f:
        kblock = json.load(f).get("properties", {}).get("review_budget")
    with open(SCHEMA) as f:
        dblock = json.load(f)["properties"].get("review_budget")
    (ok if kblock is not None and _nodesc(kblock) == _nodesc(dblock) else bad)(
        "schema: review_budget equals the kernel's workflow-state schema apart from descriptions")

# 7. Must-fixes: the run goes on, the release waits for a closing review --------------------
def must(cond, msg, detail=""):
    (ok(msg) if cond else bad(msg, str(detail)[:900]))


spec = importlib.util.spec_from_file_location("rc_gate", os.path.join(ROOT, "scripts", "rc-gate.py"))
rc_gate = importlib.util.module_from_spec(spec)
sys.modules["rc_gate"] = rc_gate
spec.loader.exec_module(rc_gate)


def release(state):
    """What the release gate makes of the review budget: (keys of the open items, problems)."""
    items, problems = rc_gate.review_budget_items(state)
    return [i["key"] for i in items], problems


def recorded(name):
    """A state the real kernel script of that version wrote (tests/fixtures/review-budget)."""
    with open(os.path.join(ROOT, "tests", "fixtures", "review-budget", f"kernel-{name}.json")) as fh:
        return json.load(fh)


KEY = "open_item:2:post_ciso:S-1"
for name in ("0.5.0-repair-round", "0.5.0-must-fix"):
    keys, problems = release(recorded(name))
    must(keys == [KEY] and len(problems) == 1, f"release: {name} is refused for its must-fix", (keys, problems))
    must("fix it" in str(problems) and "round --closing --phase 2 --gate post_ciso" in str(problems),
         f"release: {name}: the refusal says what to do", problems)
    forged = recorded(name)
    for entry in forged["review_budget"]["gates"]["2:post_ciso"]["findings"]:
        entry.update(resolved=True, resolved_round=3)
    keys, problems = release(forged)
    must(keys == [KEY] and len(problems) == 1, f"release: {name} with a history that is all resolved is refused too", (keys, problems))
for name in ("0.5.0-closed", "0.5.0-third-review", "0.4.0-resolved"):
    must(release(recorded(name)) == ([], []), f"release: {name} passes", release(recorded(name)))
must(release(recorded("0.4.0-carried")) == (["open_item:2:post_architect:D-1"], []),
     "release: a HIGH design finding that 0.4.0 carried forward is no refusal, as before", release(recorded("0.4.0-carried")))
keys, problems = release(recorded("0.4.0-stopped"))
must(keys == [KEY] and len(problems) == 2 and "stopped the run" in problems[0]
     and problems[1] == "open item S-1 (HIGH) blocks the run", "release: a run that 0.4.0 stopped is refused, as before", problems)
# The note on HIGH findings that do not refuse leaves out the must-fix, which does.
with tempfile.TemporaryDirectory(prefix="rb-note.") as d:
    noted = recorded("0.5.0-must-fix")
    noted["review_budget"]["gates"]["2:post_ciso"]["findings"].append(
        {"id": "D-1", "severity": "HIGH", "category": "design", "title": "No paging", "round": 3, "resolved": False})
    for rel, text in (("conductor-state.json", json.dumps(noted)), ("README.md", "# x\n")):
        with open(os.path.join(d, rel), "w") as fh:
            fh.write(text)
    for args in (["init", "-q"], ["add", "conductor-state.json", "README.md"], ["commit", "-qm", "x"]):
        subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", "-c", "commit.gpgsign=false", *args],
                       cwd=d, check=True, capture_output=True)
    r = subprocess.run([sys.executable, os.path.join(ROOT, "scripts", "rc-gate.py"), "--project", d, "--format", "json"],
                       capture_output=True, text=True, timeout=120)
    notes = [n for n in json.loads(r.stdout or "{}").get("notes", []) if "unresolved HIGH" in n]
    must(len(notes) == 1 and notes[0].startswith("1 unresolved HIGH") and "D-1" in notes[0] and "S-1" not in notes[0],
         "release: the note on HIGH findings that do not refuse leaves out the must-fix", (notes, r.stderr))
if jsonschema is not None:
    with open(SCHEMA) as f:
        block = {"properties": {"review_budget": json.load(f)["properties"]["review_budget"]}}
    for name in sorted(os.listdir(os.path.join(ROOT, "tests", "fixtures", "review-budget"))):
        name = name[len("kernel-"):-len(".json")]
        errors = [e.message for e in jsonschema.Draft7Validator(block).iter_errors(recorded(name))]
        must(not errors, f"schema: the review_budget of {name} is valid", errors)
if shutil.which("jq") is not None:
    live = fixture_state("advisory_pass_with_findings", recorded("0.5.0-must-fix")["review_budget"])
    live["run_mode"] = {"mode": "unattended", "source": "--unattended"}
    rc, out = run_hook(live)
    must(rc == 0 and "schema validation failed" not in out,
         "hook: a must-fix with advisory_pass_with_findings lets the unattended run go on", f"rc={rc} {out}")

# The same with the kernel checkout, live: what it writes now is what the fixtures say.
if not rb or not os.path.isfile(rb):
    kernel_skip("must-fix with the real review-budget.py: set CONDUCTOR_KERNEL_ROOT")
else:
    d = tempfile.mkdtemp(prefix="rb-must.")
    TMP.append(d)
    sp, fp = os.path.join(d, "conductor-state.json"), os.path.join(d, "f.json")
    env = {k: v for k, v in os.environ.items() if not k.startswith("CONDUCTOR_") or k == "CONDUCTOR_KERNEL_ROOT"}
    env["CONDUCTOR_AUDIT_SUBSTRATE_CONFIG"] = os.path.join(d, "none.json")

    def review(content, *more, gate="post_ciso"):
        with open(fp, "w") as fh:
            json.dump(content, fh)
        r = subprocess.run([sys.executable, rb, "round", "--state", sp, "--phase", "2", "--gate", gate, "--reviewer",
                            "conductor-kernel:ciso", "--findings", fp, *more], capture_output=True, text=True, env=env, timeout=60)
        with open(sp) as fh:
            return r.returncode, json.load(fh)

    sec, done = [{"id": "S-1", "severity": "HIGH", "category": "security", "title": "x"}], {"findings": [], "resolved": ["S-1"]}
    with open(sp, "w") as f:
        json.dump({"project_name": "fixture", "tier": "STANDARD", "run_mode": {"mode": "unattended", "source": "--unattended"},
                   "current_phase": {"number": 2, "name": "Architecture"}}, f)
    codes = [review(sec)[0] for _ in range(3)]
    rc, state = review(done)
    must(codes == [10, 10, 11] and rc == 2 and len(release(state)[1]) == 1,
         "real kernel: an ordinary round does not close a must-fix, and the release stays refused", (codes, rc, release(state)))
    state["current_phase"] = {"number": 4, "name": "Final"}
    with open(sp, "w") as f:
        json.dump(state, f)
    rc, state = review(sec, "--closing")
    must(rc == 10 and len(release(state)[1]) == 1, "real kernel: a closing review that still finds it keeps the release refused", (rc, release(state)))
    rc, state = review(done, "--closing")
    must(rc == 0 and release(state) == ([], []), "real kernel: after the closing review that confirms the fix the release passes", (rc, release(state)))

for d in TMP:
    shutil.rmtree(d, ignore_errors=True)
print(f"\nreview-budget-state: {PASS} passed, {FAIL} failed, {SKIP} skipped")
sys.exit(1 if FAIL else 0)
