#!/usr/bin/env python3
"""test-tests-as-plan-prompts.py - the agent prompts carry efficiency proposal P7.

P7: the architecture stays at the interface level and always has a "Security and failure modes"
section; the implementer writes the acceptance tests first (tests as plan), with a negative,
fail-closed test for every security rule; QA reviews that test code and checks each negative test
fails when its rule is removed. This suite pins the load-bearing sentences in the three prompts
that carry it, so an edit cannot drop one silently.

AGENTS_DIR=<dir> runs it against another copy of agents/; the negative control is the 1.3.2
prompts, which fail every case.
Usage: python3 tests/test-tests-as-plan-prompts.py      Exit 0 = all pass.
"""

import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
AGENTS = os.environ.get("AGENTS_DIR") or os.path.join(ROOT, "agents")
PASS = FAIL = 0


def check(cond, msg, detail=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"ok   {msg}")
    else:
        FAIL += 1
        print(f"FAIL {msg}")
        if detail:
            print(f"     {detail}")


def section(name, heading):
    with open(os.path.join(AGENTS, name), encoding="utf-8") as f:
        text = f.read()
    m = re.search(r"^#{2,4} " + re.escape(heading) + r"\s*$(.*?)(?=^#{1,4} |\Z)", text, re.M | re.S)
    return re.sub(r"\s+", " ", m.group(1)) if m else ""


cases = [
    ("conductor-architect.md", "Interface level and security/failure modes (P7)",
     ["interface level", "contracts", "data shapes", "Leave implementation code and step-by-step code design to the implementer",
      "Security and failure modes", "Writer", "Reader", "Behaviour when absent", "Behaviour when malformed",
      "Trust boundaries crossed"]),
    ("conductor-builder.md", "Tests as plan (P7)",
     ["Before writing implementation code", "executable acceptance test", "negative test", "fails closed",
      "(red)", "Commit the tests first", "(green)", "Never weaken or delete a tests-as-plan test"]),
    ("conductor-qa.md", "Reviewing tests as plan (P7)",
     ["every acceptance criterion maps to at least one test", "negative test",
      "Temporarily disable or mutate its guard", "Restore the guard", "**HIGH** finding", "vacuous"]),
]
for name, heading, needles in cases:
    body = section(name, heading)
    missing = [n for n in needles if n not in body]
    check(body and not missing, f"{name}: section '{heading}' carries the rule",
          f"missing: {missing}" if body else "section not found")

with open(os.path.join(AGENTS, "conductor-builder.md"), encoding="utf-8") as f:
    builder = f.read()
mode3 = builder.split("## MODE 3", 1)[1] if "## MODE 3" in builder else ""
check("same tests-as-plan order as Mode 2" in re.sub(r"\s+", " ", mode3),
      "conductor-builder.md: MODE 3 (plan and implement) keeps the tests-as-plan order")

print(f"\n{PASS} passed, {FAIL} failed")
sys.exit(1 if FAIL else 0)
