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

import json
import os
import re
import subprocess
import sys
import tempfile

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

NEW_FILE = "From the start of Phase 3 a test that closes a finding goes into a new test file, never into one that a rule names already"
WHY = "the record is kept per file, so one added test marks every other rule of that file as changed after its failing run"
OWED = "a `.conductor-cache/round-findings.json` that is still there is a review round that was not recorded, or that ended with a stop"
RECORD = "record it with `review-budget.py` first and never simply delete it"
STEP = "If that round is already in `review_budget`, delete the file, because recording it again would use up a round; if it cannot be recorded, stop and tell the operator."
DESIGN = {  # the design gate (kernel docs/DESIGN-GATE.md): what each step has to say
    ("conductor.md", ""): [
        "in the `findings` of a rule as `<phase>:<gate>:<finding id>`",
        "treat its NOTE about closed findings that no rule names as a refusal",
        "Only you drop a finding, never a builder",
        "evidence that starts with `dropped:`",
        "as dropped, never as fixed",
        "In an unattended run ask nobody: the gate stays unsatisfied, the finding is listed as open and the run ends at that exit",
    ],
    ("conductor.md", "Phase 0.5: Brownfield Analysis"): ["Launch `conductor-builder` with `MODE: plan-only`"],
    ("conductor.md", "Phase 2: Architecture & Specification"): [
        "it writes `.conductor/design.json`; give it the full path of the kernel's `docs/DESIGN-GATE.md`",
        "one test per rule, then `record-run.py design --red`",
        "name every finding closed in Phases 1 and 2 in a rule",
    ],
    ("conductor.md", "Phase 3: Implementation Loop"): [
        "Launch `conductor-builder` with `MODE: plan-only` (every tier but TRIVIAL), read the plan, `record-run.py accept-plan`",
        "(`MODE: implement-only`, `PLAN: <file>`; TRIVIAL: `MODE: plan-and-implement`, no plan)",
        "after `design --green` and `record`",
    ],
    ("conductor.md", "Phase 4: Final BRD Verification"): [
        "`record-run.py design --green`, `record` and `gate --gate pre_release`; give the critic the whole output",
    ],
    ("conductor.md", "Phase 7: Final Validation, Compliance, and Closeout"): [
        "First commit everything still owed, then run the three commands of Phase 4 step 5b again on the final commit",
        "never delete `.conductor/runs/`",
        "then add every `dropped` finding again",
        "names something to be reviewed that the PRE-RELEASE critic has not seen",
        OWED, RECORD, STEP,
        "then run the gate's **Candidate scan**",
    ],
    ("conductor-architect.md", "3.2.1 Interface Level and Security and Failure Modes"): [
        "as a rule in `.conductor/design.json`", "`\"format\": \"bulletproof.design.v1\"`", "under `none`",
    ],
    ("conductor-qa.md", "2. Test Planning & Strategy"): [
        "Then run `record-run.py design --red` until it reports no refusal and no NOTE about closed findings",
        NEW_FILE,
    ],
    ("conductor-builder.md", "TESTS AS PLAN (implement-only and plan-and-implement)"): [
        "When `.conductor/design.json` exists:",
        "run `record-run.py design --red` before the code and `design --green` after it",
        "Rules of specs outside your dispatch may still fail: report them. Yours must pass.",
        "Never drop a finding yourself",
        NEW_FILE, WHY,
        "Change an existing test only when it is wrong itself",
        "a test file that no rule names is covered only by the declared checks",
    ],
}
texts["conductor.md"] = read("conductor.md")
for (name, heading), sentences in DESIGN.items():
    gone = missing(section(texts[name], heading) if heading else re.sub(r"\s+", " ", texts[name]), sentences)
    check(not gone, f"{name}: '{heading or 'anywhere'}' carries the design gate's steps", f"missing: {gone}")

with open(os.path.join(ROOT, "commands", "conduct.md"), encoding="utf-8") as f:
    conduct = re.sub(r"\s+", " ", f.read())
check(NEW_FILE in conduct and WHY in conduct,
      "conduct.md: a finding's test goes into a new file, with the reason")
check("Each agent receives: the lines `MODE: implement-only` and `PLAN: <file>` (the accepted plan, §2.3), the absolute path `hostFile`" in conduct
      and "Edit ONLY the file you were given; change, create and delete no other file" in conduct,
      "conduct.md: a fix agent of the hardening loop gets the accepted plan and edits only its own file")

check("at most two rounds, after each fix running the three commands of Phase 4 step 5b (`agents/conductor.md`), "
      "then re-running the candidate scan and then the gate" in conduct
      and "a changed test they name for review goes to `conductor-kernel:critic` before the gate" in conduct
      and OWED in conduct and RECORD in conduct and STEP in conduct and "`design` → " in conduct
      and "`*.tampered-*`" in conduct,
      "conduct.md: a fix after a refused release gate is judged by the design gate again, and set-aside records may go")


def deletes(text):
    """The sentences outside code blocks that tell to delete round-findings.json, a file that the release gate accepts, or
    all of .conductor-cache/. It knows the usual words for it, not every wording."""
    prose = re.sub(r"\s+", " ", re.sub(r"(?ms)^\s*```.*?^\s*```", " ", text))
    found = []
    for sentence in re.split(r"(?<=[.;:])\s", prose):
        order = re.search(r"\b(?:delete|remove|clear|rm|drop|discard|erase|wipe)\b", sentence, re.I)
        if order and re.search(r"round-findings|review-budget\.lock|escalation-(?:\*|words|question)"
                               r"|\b(?:everything|all|every(?: other)? file)\b[^.;:]*\.conductor-cache/", sentence) \
                and not re.search(r"\bnever (?:(?:simply )?(?:delete|remove)\b|`\.conductor-cache/round-findings\.json`)", sentence, re.I):
            found.append(sentence.strip())
    return found


OLD = "Then delete `review-budget.lock`, `round-findings.json`, `escalation-*.txt` and every other file you wrote yourself in `.conductor-cache/`, which the gate would refuse."
check(deletes(OLD) and deletes("first run it; also delete `round-findings.json`")
      and deletes("Then drop `round-findings.json`, which the gate would refuse.") and deletes("Then delete everything in `.conductor-cache/`.") and not deletes("Record it and never simply delete `round-findings.json`."),
      "the search for an order to delete an unrecorded review round finds one")
told = {}
for folder, _, names in os.walk(ROOT):
    if any(part in (".git", "node_modules", "tests") for part in os.path.relpath(folder, ROOT).split(os.sep)):
        continue
    for name in names:
        if name.endswith((".md", ".js", ".mjs", ".txt", ".html")) and name != "CHANGELOG.md":  # history, and what to do with an old version's file
            with open(os.path.join(folder, name), encoding="utf-8") as f:
                said = deletes(f.read())
            if said:
                told[os.path.relpath(os.path.join(folder, name), ROOT)] = said
check(not told, "no instruction or document tells to delete an unrecorded review round, or a file the release gate accepts", str(told))
fixes = next((l for l in conduct.splitlines() if "`clean_tree` → commit" in l), "")
check("never `.conductor-cache/round-findings.json`" in fixes and "never a `.conductor-audit-outbox.*` file" in fixes,
      "conduct.md: the fix for clean_tree neither removes an unrecorded review round nor commits audit events")
DESIGN_FIRST = "`record-run.py design --green`, `record` and `gate --gate pre_release`"
check(f"When `.conductor/design.json` exists, first commit what is owed and run {DESIGN_FIRST}" in conduct
      and f"When `.conductor/design.json` exists, run {DESIGN_FIRST} on it now" in conduct,
      "conduct.md: the design gate judges the candidate commit before it is scanned and tagged, also in `/conduct rc`")
rows = [re.split(r"\s*\|\s*", l)[1:5] for l in texts["conductor-builder.md"].splitlines()
        if re.match(r"\| (TRIVIAL|MINOR) \|", l)]
check(rows == [["TRIVIAL", "plan-and-implement", "plan-and-implement", "plan-only"],
               ["MINOR", "plan-only then implement", "plan-only then implement", "plan-only"]],
      "conductor-builder.md: only TRIVIAL plans and implements in one pass, as the conductor dispatches it", str(rows))

# The plan file the builder is told to write is one the kernel accepts.
kernel = os.environ.get("CONDUCTOR_KERNEL_ROOT", "")
recorder = os.path.join(kernel, "scripts", "record-run.py")
pin = next(d["version"] for d in json.load(open(os.path.join(ROOT, ".claude-plugin", "plugin.json"),
                                                encoding="utf-8"))["dependencies"] if d["name"] == "conductor-kernel")
template = re.search(r"^```markdown\n(# Plan: .*?)^```$", texts["conductor-builder.md"], re.M | re.S)
if not (kernel and os.path.isfile(recorder) and "accept-plan" in open(recorder, encoding="utf-8").read()):
    # a kernel before 0.3.0 has no design gate; with a pin on one that has it, this may not be skipped
    check(re.match(r"\^0\.2\.", pin), f"builder plan: NOT RUN, no kernel with accept-plan (allowed only while the pin is ^0.2.x, it is {pin})")
else:
    with tempfile.TemporaryDirectory() as d:
        plan = template.group(1).replace("[Anything unclear, or none]", "none") if template else ""
        for path, content in (("plan.md", plan), ("bad.md", plan.replace("## Questions", "## Open points")),
                              ("conductor-state.json", json.dumps({"tier": "STANDARD", "initiated_at": "x", "current_phase": {"number": 3}}))):
            with open(os.path.join(d, path), "w", encoding="utf-8") as f:
                f.write(content)
        codes = [subprocess.run([sys.executable, recorder, "accept-plan", "--project", d, "--plan", n],
                                capture_output=True, text=True) for n in ("plan.md", "bad.md")]
        check(codes[0].returncode == 0 and codes[1].returncode != 0,
              "builder plan: the kernel accepts the template, and not without its Questions heading",
              str([(c.returncode, c.stdout[-200:], c.stderr[-200:]) for c in codes]))

# References to a law: only with a kernel that marks them as proposed by an agent, checked by a command that runs.
LAWS = {
    ("conductor.md", "Phase 2: Architecture & Specification"): [
        "If the app will hold personal data, first run the command under **Law list** below",
        "on `NO LAW LIST` say that there is none, and nothing is cited",
        "If a rule in `.conductor/design.json` has `legal_refs`, run the **Law list** command again",
        'Otherwise run `"${BPC_BIN:-bpc}" laws --check --path <project>`',
        "On `NO LAW LIST` have the architect take every `legal_refs` out of the rules before step 9",
        "No agent writes `legal_refs` or `legal_refs_proposed` into `BRD-tracker.json`",
    ],
    ("conductor-architect.md", "3.2.1 Interface Level and Security and Failure Modes"): [
        "Write references only into `.conductor/design.json`, never into `BRD-tracker.json`: `record-run.py design --red` copies them there and marks them as proposed.",
        "If your dispatch gives no such list, cite nothing and say so in the spec.",
    ],
}
for (name, heading), sentences in LAWS.items():
    gone = missing(section(texts[name], heading), sentences)
    check(not gone, f"{name}: law references go through the design rules and their mark", f"missing: {gone}")
check("commits `BRD-tracker.json` and runs `/conduct rc` again, because the dossier uses the tracker of the released commit" in conduct
      and "with a conductor-kernel that does not mark the references (before 0.6.0), nothing is cited" in conduct
      and "No agent writes either list into `BRD-tracker.json`" in conduct,
      "conduct.md: who marks a law reference, and what a confirmation takes")

block = re.search(r"^\*\*Law list\.\*\*[^\n]*\n+```bash\n(.*?)^```$", texts["conductor.md"], re.M | re.S)
LIST = ".conductor-cache/gdpr-2016-679.txt"
ENTRY = "gdpr-2016-679:Art.17.1  Erasure\n"


def law_list(where, script, bpc):
    """(what the command prints, the list it leaves or None), begun with a list of an earlier run in place."""
    path = os.path.join(where, LIST)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write("an earlier list\n")
    command = block.group(1).replace('RB="<path>"', f'RB="{script}"') if block else "exit 9"
    env = {k: v for k, v in os.environ.items() if k not in ("SHELLOPTS", "POSIXLY_CORRECT")}
    said = subprocess.run(["bash", "-c", command], cwd=where, env={**env, "BPC_BIN": bpc}, capture_output=True, text=True).stdout
    if not os.path.exists(path):
        return said, None
    with open(path, encoding="utf-8") as f:
        return said, f.read()


with tempfile.TemporaryDirectory() as d:
    def put(name, text):
        path = os.path.join(d, name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)
        os.chmod(path, 0o755)
        return path

    good = put("bpc", f'#!/bin/sh\n[ "$*" = "laws gdpr-2016-679" ] && echo "{ENTRY.strip()}"\n')
    put("new kernel/record-run.py", 'item["legal_refs_proposed"] = told\n')
    put("record-run.py", 'item["legal_refs_proposed"] = told\n')  # the project's own file of that name says nothing
    put("old/record-run.py", 'item["legal_refs"] = have\n')
    for folder in ("new kernel", "old", "none"):
        put(f"{folder}/review-budget.py", "")
    new, old, none = (os.path.join(d, k, "review-budget.py") for k in ("new kernel", "old", "none"))
    said, kept = law_list(d, new, good)
    check(said.startswith("LAW LIST: ") and kept == ENTRY,
          "law list: a kernel that marks references and a bpc with laws give the list", f"{said!r} {kept!r}")
    for why, script, bpc in (("a kernel that does not mark references", old, good), ("no record-run.py", none, good), ("no known kernel", "", good),
                             ("no bpc", new, os.path.join(d, "no-bpc")),
                             ("a bpc without laws", new, put("bpc-old", "#!/bin/sh\necho usage\nexit 2\n")),
                             ("a bpc that prints nothing", new, put("bpc-mute", "#!/bin/sh\nexit 0\n"))):
        said, kept = law_list(d, script, bpc)
        check(said.startswith("NO LAW LIST: ") and kept is None, f"law list: none with {why}, not even an earlier one", f"{said!r} {kept!r}")
    if kernel and os.path.isfile(recorder):  # what the command concludes about the real kernel is what that kernel does
        put("run/conductor-state.json", "{}")
        put("run/BRD-tracker.json", '{"requirements": [{"id": "R-1"}]}')
        put("run/tests/t.py", "def test_x():\n    assert False\n")
        put("run/fail.py", """import sys
open(sys.argv[1], "w").write('<testsuite><testcase file="tests/t.py" classname="tests.t" name="test_x"><failure message="m"/></testcase></testsuite>')
sys.exit(1)
""")
        put("run/.conductor/design.json", json.dumps({
            "format": "bulletproof.design.v1", "none": {"security": "none", "privacy": "none"},
            "rules": [{"id": "P-1", "kind": "acceptance", "rule": "r", "requirements": ["R-1"], "legal_refs": ["law:1"], "file": "tests/t.py", "test": "test_x"}],
            "run": {"argv": [sys.executable, "fail.py", "{junit}", "{files}"]}}))
        for args in (["init", "-q"], ["add", "."], ["-c", "user.name=t", "-c", "user.email=t@example.invalid", "-c", "commit.gpgsign=false", "commit", "-qm", "t"]):
            subprocess.run(["git", *args], cwd=os.path.join(d, "run"), check=True)
        ran = subprocess.run([sys.executable, recorder, "design", "--red", "--project", os.path.join(d, "run")], capture_output=True, text=True)
        with open(os.path.join(d, "run", "BRD-tracker.json"), encoding="utf-8") as f:
            row = json.load(f)["requirements"][0]
        said, _ = law_list(d, os.path.join(kernel, "scripts", "review-budget.py"), good)
        check(row.get("legal_refs") == ["law:1"] and said.startswith("LAW LIST: " if row.get("legal_refs_proposed") == ["law:1"] else "NO LAW LIST: "),
              "law list: given exactly when the real kernel marks the references it copies", f"{said!r} {row} {(ran.stdout + ran.stderr)[-400:]}")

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
