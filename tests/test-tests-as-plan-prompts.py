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
        "2. For every security rule in the spec's **Security and failure modes** section, write a negative test that asserts the unsafe input is refused or the failure path fails closed.",
        "3. Run the tests before implementing. Each should fail for the expected reason (red).",
        "Do not commit a red state:",
        "Never weaken, skip or delete a tests-as-plan test yourself.",
        "`TEST CHANGE REQUESTED: <test> - <reason>`",
        "The spec, not the test, decides. Until then the feature stays incomplete: do not commit its red tests or partial code",
        "each test is committed with the task that makes it pass (Rule 2's atomic commit for that task)",
    ],
    ("conductor-qa.md", "2a. Reviewing Tests as Plan"): [
        "- Every acceptance criterion in the spec maps to at least one test that asserts its observable result.",
        "- Every security rule in the spec's **Security and failure modes** section has a negative test that asserts the unsafe input is refused or the failure path fails closed.",
        "- Check each negative test against its guard in a disposable copy of the candidate commit (a clean `git worktree` of that commit or a `git archive` export, without untracked or ignored files such as `.env`), never in the checkout under review.",
        "A test run with a guard disabled must use disposable service state and test credentials only; when that is not available, record the check as unverified instead of running it.",
        "Then disable or mutate the guard and run the test again. Never stage or commit in the copy, and remove the copy when done.",
        "after it, confirm all three are unchanged. If they are not, stop and report a CRITICAL finding.",
        "- With the guard disabled, the test's own assertion must fail. A negative test that stays green while the forbidden outcome happened (the unsafe input was accepted) is a **HIGH** finding (vacuous test).",
        "record the check as inconclusive, not as passed.",
        "- A HIGH finding here blocks QA sign-off like any other HIGH finding.",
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
                        "follow the shared **TESTS AS PLAN** section before writing implementation code"
                        in body.replace("Follow the shared", "follow the shared"), ""))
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
conductor = re.sub(r"\s+", " ", read("conductor.md"))
check("Only when QA finds the test contradicts the spec, re-dispatch the builder naming the approved change;" in conductor
      and "never weakened to pass" in conductor,
      "conductor.md: a TEST CHANGE REQUESTED is decided by QA against the spec, never by weakening the test")

# Self-checks: weakening one obligation must fail exactly the case that holds it.
baseline = {msg: ok for msg, ok, _ in run_cases(texts)}
for name, old, new, case in (
        ("conductor-qa.md", "never in the checkout under review", "or in the checkout under review", "conductor-qa.md:"),
        ("conductor-qa.md", "Then disable or mutate the guard and run the test again. ", "", "conductor-qa.md:"),
        ("conductor-builder.md", "2. For every security rule", "2. For one security rule", "conductor-builder.md: 'TESTS"),
        ("conductor-builder.md", "Never weaken, skip or delete", "Try not to weaken, skip or delete", "conductor-builder.md: 'TESTS")):
    weakened = dict(texts)
    weakened[name] = texts[name].replace(old, new)
    after = {msg: ok for msg, ok, _ in run_cases(weakened)}
    flipped = [m for m in after if m.startswith(case) and baseline.get(m) and not after[m]]
    check(weakened[name] != texts[name] and flipped,
          f"self-check: {name} with '{old.strip()[:40]}' weakened fails its case")

print(f"\n{PASS} passed, {FAIL} failed")
sys.exit(1 if FAIL else 0)
