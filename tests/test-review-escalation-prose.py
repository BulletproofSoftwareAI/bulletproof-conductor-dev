#!/usr/bin/env python3
"""test-review-escalation-prose.py - the conductor's escalation and backlog steps match the kernel.

agents/conductor.md (REVIEW BUDGET) tells the conductor what to do when conductor-kernel's
review-budget.py escalates a gate at its cap (efficiency proposal P1) and how to batch the review
backlog before the Phase-4 exit (P2). This suite checks both halves of that contract:

  1. Prose: the attended and unattended handling, the recorded answer, the backlog check before
     the Phase-4 exit, and the rule that only counted findings are re-dispatched.
  2. Commands: with CONDUCTOR_KERNEL_ROOT pointing at a kernel checkout, the `answer` and
     `backlog check` commands exactly as agents/conductor.md writes them (placeholders filled)
     run against a state the kernel escalated, and do what the prose says.

Without a kernel checkout the command cases are skipped, unless REVIEW_BUDGET_REQUIRE_KERNEL=1
(CI, next to the pinned kernel), where they fail instead. Negative control: the 1.3.2
agents/conductor.md (AGENT_FILE=<path>) fails the prose cases, and the 0.2.15 kernel fails the
command cases (no ESCALATE line, no answer or backlog subcommand).
Usage: python3 tests/test-review-escalation-prose.py      Exit 0 = all pass.
"""

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
AGENT = os.environ.get("AGENT_FILE") or os.path.join(ROOT, "agents", "conductor.md")
KERNEL = os.environ.get("CONDUCTOR_KERNEL_ROOT")
REQUIRE = os.environ.get("REVIEW_BUDGET_REQUIRE_KERNEL") == "1"
PASS = FAIL = SKIP = 0


def check(cond, msg, detail=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"PASS {msg}")
    else:
        FAIL += 1
        print(f"FAIL {msg}")
        if detail:
            print(f"     {detail[:600]}")


with open(AGENT, encoding="utf-8") as f:
    raw = f.read()
text = re.sub(r"\s+", " ", raw)

# 1. Prose ----------------------------------------------------------------------------------------
for sentence, what in (
        ("write every finding the reviewer reported, each with the severity the reviewer gave it (never lower one)",
         "every finding is recorded with the reviewer's severity"),
        ("MEDIUM, LOW and INFO findings go to the review backlog (a `BACKLOG: BL-n, ...` line) and are never a reason to re-dispatch",
         "backlog findings are never re-dispatched"),
        ("Re-dispatch the producing agent with exactly the findings the round counted (never the `BACKLOG:` ones)",
         "REVISE re-dispatches only the counted findings"),
        ("- **Attended run:** ask the operator with AskUserQuestion: the `ESCALATE:` text as the question, one option per `OPTIONS:` entry",
         "an attended escalation is asked with the kernel's options"),
        ("After a STOP the only option is `stop_run`", "a STOP is never reopened"),
        ("- **Unattended run:** ask nobody and do not run `answer` (it refuses there): the decision line stands.",
         "an unattended escalation asks nobody"),
        ("Before writing the Phase-4 exit (before documentation, supply chain and deployment), run `backlog check`.",
         "the backlog check runs before the Phase-4 exit"),
        ("The Phase-4 exit waits until the check prints `REVIEW-BACKLOG: CLEAR`, with one batch per exit",
         "the Phase-4 exit waits for CLEAR, one batch per exit"),
        ("in an unattended run what it left open (including what the batch's own review reported) is listed as open items in the final report",
         "an unattended run never hangs on the backlog"),
        ("an operator's answer never stands in for it", "an operator answer is never a gate verdict"),
        ("The command passes each file's text as one argument, so nothing in it (the question quotes reviewer finding ids) is ever run by the shell.",
         "operator text reaches the command as files, never as shell source"),
        ("**A budget decision is not a gate verdict.**", "a budget decision never writes a gate verdict"),
        ("The Gemini remediation loop is not a review round: it keeps its own bound",
         "Gemini remediation never spends review rounds"),
        ("`[]` only when the reviewer reported nothing", "the first round passes every finding, not only blocking ones"),
        ("`findings` holds every finding the reviewer still reports, old or new, whatever its severity",
         "a re-review passes every finding, not only blocking ones"),
        ("First write .conductor-cache/round-findings.json with the Write tool",
         "the findings file is written with a file tool"),
        ("ahead of the Phase-4 sign-off reviews (the PRE-RELEASE critic and the POST-PENTEST review)",
         "the backlog batch precedes the sign-off reviews"),
        ("`backlog close --state conductor-state.json --id BL-n --resolution fixed --evidence=",
         "backlog close names the state file"),
        ("A finding backlogged after the Phase-4 exit is batched the same way before the last phase exit",
         "late backlog findings are batched before the last exit"),
        ("first fix that gate's backlog items: one re-dispatch for them, then the re-review recorded as the gate's next round",
         "a verdict withheld for backlogged findings gets that gate's batch first"),
        ("**Repair round and must-fix** (unattended runs, kernel 0.5.0).", "the repair round has its own paragraph"),
        ("write the gate's `verification_status` as `advisory_pass_with_findings` and go on", "the run goes on with a must-fix"),
        ("only for a must-fix, and never for `spec_alignment`", "a must-fix never stands in for spec_alignment"),
        ("Name every must-fix, as `<phase>:<gate>:<finding id>`, in the `findings` of a design rule whose test fails before the code",
         "a must-fix gets a failing test before Phase 3"),
        ("add `--closing` and give the gate's original `--phase` and `--gate`", "the closing review names the gate's own phase"),
        ("At most 2 closing reviews per gate and 6 per run", "the closing reviews are bounded"),
        ("the builder fixes what is open, once, then one more closing review of the new commit", "a closing review is repeated after one fix"),
        ("name it as `<phase>:<gate>:<finding id>` in the `findings` of a rule whose test is in a new test file, and run "
         "`record-run.py design --red`: the test has to fail before the fix", "a new HIGH of a closing review gets its failing test before the fix"),
        ("Do not review this gate again (but a must-fix gets its closing review, below) unless the operator",
         "the closing review is the exception to the cap"),
        ("the run ends with the release refused", "a must-fix that stays open ends the run as refused")):
    check(sentence in text, f"prose: {what}")
with open(os.path.join(ROOT, "commands", "conduct.md"), encoding="utf-8") as f:
    check("A new HIGH security finding of a closing review gets its rule and its failing test (`design --red`) before the builder fixes it"
          in re.sub(r"\s+", " ", f.read()), "prose: commands/conduct.md: the same failing test comes before the fix")
check("printf '%s\\n' '<FINDINGS_JSON>'" not in text and "'<FINDINGS_JSON>'" not in text,
      "prose: no reviewer text is pasted into a shell command")

# 2. Commands -------------------------------------------------------------------------------------
KERNEL = os.path.abspath(KERNEL) if KERNEL else ""
script = os.path.join(KERNEL, "scripts", "review-budget.py") if KERNEL else ""
if not (script and os.path.isfile(script)):
    if REQUIRE:
        check(False, "commands: CONDUCTOR_KERNEL_ROOT must name a kernel checkout with scripts/review-budget.py")
    else:
        SKIP += 1
        print("SKIP commands: set CONDUCTOR_KERNEL_ROOT to a kernel checkout to run them")
else:
    blocks = re.findall(r"```bash\n(.*?)```", raw, re.S)
    answer_cmd = next((b for b in blocks if " answer --state" in b), "")
    backlog_cmd = next((b for b in blocks if " backlog check --state" in b), "")
    round_cmd = next((b for b in blocks if " round --state" in b), "")
    check(answer_cmd and backlog_cmd and round_cmd,
          "commands: agents/conductor.md has the round, answer and backlog check commands")
    d = tempfile.mkdtemp(prefix="review-escalation-prose.")
    try:
        state = os.path.join(d, "conductor-state.json")
        with open(state, "w") as f:
            json.dump({"project_name": "fixture", "tier": "STANDARD"}, f)
        env = {k: v for k, v in os.environ.items() if not k.startswith("CONDUCTOR_REVIEW_")
               and k != "CONDUCTOR_UNATTENDED"}
        env["CONDUCTOR_KERNEL_ROOT"] = KERNEL
        env["CONDUCTOR_AUDIT_SUBSTRATE_CONFIG"] = os.path.join(d, "no-audit-config.json")
        def run(block, **fill):
            cmd = block.replace('RB="<path>"', f'RB="{rb_path}"')
            if block == round_cmd:  # written anew for each round: the command deletes it once the round is recorded
                with open(ff, "w") as f:
                    json.dump(found, f)
            for k, v in fill.items():
                cmd = cmd.replace(k, v)
            return subprocess.run(["bash", "-c", cmd], capture_output=True, text=True, env=env, cwd=d, timeout=60)

        # The first command finds the script and prints its path; the others are given that path.
        rb_path = "<path>"
        rb_path = run(next((b for b in blocks if '"$RB" config' in b), "")).stdout.split("\n")[0]
        check(rb_path == os.path.join(KERNEL, "scripts", "review-budget.py"),
              "commands: the first command prints the path the others use", rb_path)

        later = [b for b in blocks if 'RB="<path>"' in b]
        ends = [subprocess.run(["bash", "-c", b], capture_output=True, text=True, env=env, cwd=d, timeout=60) for b in later]
        check(len(later) == 5 and all(e.returncode == 2 and "run the first command again" in e.stderr for e in ends),
              "commands: a path that was not filled in stops, and does not read as a missing kernel",
              str([(e.returncode, e.stdout, e.stderr) for e in ends]))

        # A must-fix, with the round command as written: the run goes on, then --closing with the gate's own phase closes it.
        main_state, env["CONDUCTOR_UNATTENDED"] = open(state).read(), "1"
        os.makedirs(os.path.join(d, ".conductor-cache"), exist_ok=True)
        ff = os.path.join(d, ".conductor-cache", "round-findings.json")
        with open(state, "w") as f:
            json.dump({"project_name": "fixture", "tier": "STANDARD", "current_phase": {"number": 2, "name": "x"}}, f)
        must_fill = {"<current_phase.number>": "2", "<qualified reviewer agent>": "conductor-kernel:ciso",
                     "<gate id: post_architect, post_ciso, post_implementation, ...>": "post_ciso"}
        found = [{"id": "S-1", "severity": "HIGH", "category": "security", "title": "x"}]
        codes = [run(round_cmd, **must_fill).returncode for _ in range(3)]
        with open(state) as f:
            built = json.load(f)
        built["current_phase"]["number"] = 4
        with open(state, "w") as f:
            json.dump(built, f)
        found = {"findings": [], "resolved": ["S-1"]}
        r = run(round_cmd, **must_fill, **{" round --state": " round --closing --state"})
        check(codes == [10, 10, 11] and r.returncode == 0 and "REVIEW-BUDGET: PASS" in r.stdout,
              "commands: a must-fix goes on past Phase 2, and the round command with --closing closes it",
              str(codes) + r.stdout + r.stderr)
        del env["CONDUCTOR_UNATTENDED"]
        with open(state, "w") as f:
            f.write(main_state)

        # The findings file as the Write tool leaves it, with reviewer text a shell would run.
        cache = os.path.join(d, ".conductor-cache")
        os.makedirs(cache, exist_ok=True)
        ff = os.path.join(cache, "round-findings.json")
        low_title = "It's `touch PWNED-5` and $(touch PWNED-6)'; touch PWNED-7; '"
        found = [{"id": "HIGH-1", "severity": "HIGH", "category": "design", "title": "x"},
                 {"id": "LOW-1", "severity": "LOW", "category": "docs", "title": low_title}]
        round_fill = {"<current_phase.number>": "2",
                      "<gate id: post_architect, post_ciso, post_implementation, ...>": "post_architect",
                      "<qualified reviewer agent>": "conductor-kernel:critic"}
        out = ""
        for _ in range(2):
            r = run(round_cmd, **round_fill)
            out = r.stdout
        esc = next((x.split(": ", 1)[1] for x in out.splitlines() if x.startswith("ESCALATION-ID: ")), "")
        with open(state) as f:
            backlog = (json.load(f).get("review_budget") or {}).get("backlog") or []
        check(r.returncode == 11 and esc and "BACKLOG: BL-1" in out,
              "commands: the round command as written escalates the capped gate and backlogs the LOW finding",
              out + r.stderr)
        check(any(b.get("title") == low_title for b in backlog)
              and not [x for x in os.listdir(d) if x.startswith("PWNED")],
              "commands: reviewer text in the findings file is recorded verbatim and never runs",
              json.dumps(backlog)[:400] + str(os.listdir(d)))
        r = run(backlog_cmd)
        check(r.returncode == 10 and r.stdout.startswith("REVIEW-BACKLOG: OPEN"),
              "commands: backlog check as written is OPEN while BL-1 is open", r.stdout + r.stderr)
        # `backlog close` as the text gives it, on a copy of the state: the check is CLEAR after it, not before.
        with open(state) as f:
            open_state = f.read()
        close_text = next(iter(re.findall(r"`(backlog close --state conductor-state\.json --id BL-n [^`]*)`", raw)), "")
        close_block = backlog_cmd.replace("backlog check --state conductor-state.json", close_text.replace("BL-n", "BL-1"))
        with open(os.path.join(cache, "backlog-evidence.txt"), "w") as f:
            f.write("0123abc: the page was read again")
        r = run(close_block)
        closed = run(backlog_cmd)
        check(close_text and close_block != backlog_cmd and r.returncode == 0 and closed.returncode == 0
              and closed.stdout.startswith("REVIEW-BACKLOG: CLEAR"),
              "commands: backlog close as written closes BL-1, and the check is CLEAR after it",
              close_text + r.stdout + r.stderr + closed.stdout + closed.stderr)
        with open(state, "w") as f:
            f.write(open_state)
        hostile = "Yes, one more round. It's fine'; touch PWNED-1; ' $(touch PWNED-2) `touch PWNED-3`"
        with open(os.path.join(cache, "escalation-words.txt"), "w") as f:
            f.write(hostile)
        question = "Authorize one more round for x'; touch PWNED-4; '?"
        with open(os.path.join(cache, "escalation-question.txt"), "w") as f:
            f.write(question)
        r = run(answer_cmd, **{"<ESC-n>": esc or "ESC-1",
                               "<accept_open_items | authorize_extra_round | stop_run>": "authorize_extra_round"})
        with open(state) as f:
            auths = (json.load(f).get("review_budget") or {}).get("authorizations") or []
        answered = (r.returncode == 0 and "REVIEW-BUDGET: ANSWERED" in r.stdout and bool(auths)
                    and auths[-1].get("operator_verbatim") == hostile and auths[-1].get("question") == question)
        check(answered, "commands: the answer command as written records the operator's words and the question "
              "verbatim", r.stdout + r.stderr)
        check(answered and not [x for x in os.listdir(d) if x.startswith("PWNED")],
              "commands: quotes, $( ) and backticks in the operator's words or the question never run",
              str(os.listdir(d)))
        # The authorized round still reports HIGH-1: the gate is capped again and escalates afresh.
        r = run(round_cmd, **round_fill)
        esc2 = next((x.split(": ", 1)[1] for x in r.stdout.splitlines() if x.startswith("ESCALATION-ID: ")), "")
        check(r.returncode == 11 and esc2 and esc2 != esc,
              "commands: the authorized round, still reporting HIGH-1, escalates again", r.stdout + r.stderr)
        with open(state, "rb") as f:
            before = f.read()
        env["CONDUCTOR_UNATTENDED"] = "1"
        r = run(answer_cmd, **{"<ESC-n>": esc2 or "ESC-2",
                               "<accept_open_items | authorize_extra_round | stop_run>": "accept_open_items"})
        with open(state, "rb") as f:
            after = f.read()
        pending = [e for e in (json.loads(after).get("review_budget") or {}).get("escalations") or []
                   if e.get("id") == esc2 and e.get("status") == "pending"]
        check(r.returncode == 2 and "unattended" in r.stderr and before == after and pending,
              "commands: the same command refuses a pending escalation in an unattended run, and writes nothing",
              r.stdout + r.stderr)
    finally:
        shutil.rmtree(d, ignore_errors=True)

# 3. The steps of the phases, and the text for the gate ---------------------------------------------
phase4 = raw.split("### Phase 4: Final BRD Verification", 1)[-1].split("### Phase 5", 1)[0]
closing, design = phase4.find("**CLOSING REVIEW**"), phase4.find("5b. **DESIGN ON THIS COMMIT**")
check(0 < closing < design, "prose: Phase 4 has the closing review before step 5b", f"{closing} {design}")
with open(os.path.join(ROOT, "commands", "conduct.md"), encoding="utf-8") as f:
    conduct = f.read()
row = next((x for x in conduct.splitlines() if x.startswith("| `review_budget` |")), "")
check("--closing" in row and "blocks_run" in row, "prose: the release gate's review_budget row names the closing review", row)
with open(os.path.join(ROOT, "data", "unattended-ask-points.json"), encoding="utf-8") as f:
    points = {q["id"]: q for q in json.load(f)["points"]}
check("repair round" in points["conduct-review-budget-escalation"]["behaviour"] and "repair round" in points["review-cap-escalation"]["behaviour"],
      "prose: both ask points of the review cap name the repair round")
if KERNEL and os.path.isfile(os.path.join(KERNEL, "lib", "dispatcher-core.md")):
    with open(os.path.join(KERNEL, "lib", "dispatcher-core.md"), encoding="utf-8") as f:
        check(f.read().strip() in conduct, "prose: commands/conduct.md holds this kernel's dispatcher core")

print(f"\nreview-escalation-prose: {PASS} passed, {FAIL} failed, {SKIP} skipped")
sys.exit(1 if FAIL else 0)
