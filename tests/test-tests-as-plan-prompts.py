#!/usr/bin/env python3
"""test-tests-as-plan-prompts.py - the agent prompts carry efficiency proposal P7.

P7: the architecture stays at the interface level and every feature and integration spec has a
"Security and failure modes" section; the implementer writes the acceptance tests first (tests as
plan), with a negative, fail-closed test for every security rule, and never weakens one itself;
QA reviews that test code and checks each negative test against its guard in a disposable copy.
This suite pins the load-bearing sentences, whole, inside the section that must hold them, so an
edit cannot drop or reverse an obligation silently.

AGENTS_DIR=<dir> runs it against another copy of agents/. Negative controls: the 1.3.2 prompts
fail every case, and the suite's own self-check reverses one obligation in memory and expects a
failure.
Usage: python3 tests/test-tests-as-plan-prompts.py      Exit 0 = all pass.
"""

import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
AGENTS = os.environ.get("AGENTS_DIR") or os.path.join(ROOT, "agents")
PASS = FAIL = 0
TABLE = ("| Field or input | Writer | Reader | Type | Behaviour when absent | Behaviour when malformed | "
         "Trust boundaries crossed |")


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


def read(name):
    with open(os.path.join(AGENTS, name), encoding="utf-8") as f:
        return f.read()


def section(text, heading):
    """The body under a heading, up to the next heading of the same or a higher level."""
    m = re.search(r"^(#{2,4}) " + re.escape(heading) + r"[^\n]*$", text, re.M)
    if not m:
        return ""
    level = len(m.group(1))
    rest = text[m.end():]
    end = re.search(r"^#{1,%d} " % level, rest, re.M)
    return re.sub(r"\s+", " ", rest[:end.start()] if end else rest)


def missing(body, sentences):
    return [s for s in sentences if re.sub(r"\s+", " ", s) not in body]


RULES = {
    ("conductor-architect.md", "3.2.1 Interface Level and Security and Failure Modes"): [
        "Every feature and integration spec stays at the interface level:",
        "Define the contracts between callers and the modules they use.",
        "Specify the data shapes each interface accepts and returns.",
        "Leave implementation code and step-by-step code design to the implementer.",
        "Every feature and integration spec has a **Security and failure modes** section",
        TABLE,
        "The implementer writes a negative test for every security rule listed there",
    ],
    ("conductor-builder.md", "TESTS AS PLAN (implement-only and plan-and-implement)"): [
        "Before writing implementation code, turn each acceptance criterion in the spec into an executable acceptance test.",
        "write a negative test that asserts the unsafe input is refused or the failure path fails closed.",
        "Each should fail for the expected reason (red).",
        "Do not commit a red state:",
        "Never weaken, skip or delete a tests-as-plan test yourself.",
        "`TEST CHANGE REQUESTED: <test> - <reason>`",
        "In an unattended run the request goes to the final report, and the test stays as written.",
    ],
    ("conductor-qa.md", "2a. Reviewing Tests as Plan"): [
        "Every acceptance criterion in the spec maps to at least one test that asserts its observable result.",
        "has a negative test that asserts the unsafe input is refused or the failure path fails closed.",
        "in a disposable copy of the candidate commit (a separate `git worktree` or a copied directory), never in the checkout under review.",
        "Never stage or commit in the copy, and remove the copy when done.",
        "confirm the checkout under review is unchanged",
        "is a **HIGH** finding (vacuous test) when the forbidden outcome actually happened in the copy",
    ],
}


def run_cases(texts):
    results = []
    for (name, heading), sentences in RULES.items():
        body = section(texts[name], heading)
        gone = missing(body, sentences) if body else ["<section not found>"]
        results.append((f"{name}: '{heading}' holds every obligation", not gone, f"missing: {gone}"))
    builder = texts["conductor-builder.md"]
    for mode in ("## MODE 2: IMPLEMENT-ONLY", "## MODE 3: PLAN-AND-IMPLEMENT"):
        body = section(builder, mode[3:])
        results.append((f"conductor-builder.md: {mode[3:]} loads TESTS AS PLAN before implementation code",
                        "follow **TESTS AS PLAN** (the section after the mode parameter) before writing implementation code"
                        in body.replace("Follow **", "follow **"), ""))
    results.append(("conductor-builder.md: the mode rule loads the shared section in both implementing modes",
                    "load it in implement-only and plan-and-implement mode" in re.sub(r"\s+", " ", builder), ""))
    arch = texts["conductor-architect.md"]
    templates = [m.start() for m in re.finditer(r"^## Security and failure modes\s*$", arch, re.M)]
    results.append(("conductor-architect.md: both spec templates carry the field and input table",
                    len(templates) == 2 and all(TABLE in arch[t:t + 900] for t in templates), f"{len(templates)} sections"))
    return results


texts = {n: read(n) for n in ("conductor-architect.md", "conductor-builder.md", "conductor-qa.md")}
for msg, ok, detail in run_cases(texts):
    check(ok, msg, detail)

# Self-check: reversing one obligation must fail the suite.
reversed_texts = dict(texts)
reversed_texts["conductor-qa.md"] = texts["conductor-qa.md"].replace(
    "never in the checkout under review", "or in the checkout under review")
check(any(not ok for _, ok, _ in run_cases(reversed_texts)),
      "self-check: allowing the guard check in the checkout under review fails the suite")

print(f"\n{PASS} passed, {FAIL} failed")
sys.exit(1 if FAIL else 0)
