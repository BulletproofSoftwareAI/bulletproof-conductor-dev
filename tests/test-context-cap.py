#!/usr/bin/env python3
"""tests/test-context-cap.py: the 150k context cap, the builder handoff and the waits without polling
(MC-1, MC-2)."""

import glob
import os
import re
import sys

ROOT = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
results = []


def check(ok, name, detail=""):
    results.append(bool(ok))
    print(("ok   " if ok else "FAIL ") + name + (f"\n     {str(detail)[:400]}" if detail and not ok else ""))


def read(path):
    with open(os.path.join(ROOT, path), encoding="utf-8") as fh:
        return fh.read()


def has(path, *words):
    text = " ".join(read(path).split())
    for w in words:
        check(w in text, f"{path}: {w}")


agents = glob.glob(os.path.join(ROOT, "agents", "*.md"))
missing = [os.path.basename(p) for p in agents if not re.search(r"(?m)\A---\n(?:(?!---\n).*\n)*?autoCompactWindow: 150000\n", read(p))]
check(agents and not missing, "every agent sets autoCompactWindow: 150000", missing)

has("agents/conductor.md", "with a FRESH context (150k-token window)", "Every agent, you included, stays under about 150,000 tokens, and nobody polls",
    "one dispatch per TODO spec.", "a handoff file (`docs/handoffs/<spec>.md`) that the builder writes and the next builder reads",
    "Maximum 50% of context window (~75K tokens)", "no level stops the run", "save first, then carry on", "This holds in both run modes.", "a gate that is open before the compaction is open after it, and still has to pass", "go on through the compaction", "13a. **Parallel Quality Gates** - `conductor-performance` + `conductor-kernel:compliance`")
# The builder does not read conductor.md, so its rule names the statuses. The rule is read from the text and applied.
rule = re.search(r'- BRD-tracker shows requirement as "(\w+)"\. To continue work that a handoff file \(.*?\) or review findings describe, also ((?:"\w+"(?:, | or )?)+)\. Never ("\w+") or ("\w+")',
                 read("agents/conductor-builder.md"))
fresh, continued, never = ([rule[1]], re.findall(r"\w+", rule[2].replace(" or ", " ")), re.findall(r"\w+", rule[3] + rule[4])) if rule else ([], [], [])


def taken(status, continues):
    return status not in never and (status in fresh or (continues and status in continued))


order = re.findall(r"`(\w+)`", re.search(r"(?m)^- Status values: (.*)$", read("agents/conductor.md")).group(1))
check(not taken("blocked", False) and not taken("blocked", True), "a blocked spec is never built", never)
check(not taken("extracted", False) and not taken("extracted", True), "an extracted requirement without a spec is never built", never)
check(taken("spec_created", False) and not any(taken(s, False) for s in ("implementing", "implemented", "tested", "complete")),
      "a finished spec is not built again without a handoff file or review findings", (fresh, continued))
check(all(taken(s, True) for s in ("spec_created", "implementing", "implemented", "tested", "complete")),
      "work that a handoff file or review findings describe is continued", (fresh, continued))
check(set(fresh + continued + never) == set(order) | {"blocked"}, "the builder names every status that conductor.md defines", order)
has("agents/conductor-architect.md", "(~75K tokens max)")
has("agents/conductor-builder.md", "When your dispatch names specs, take only those, once all their dependencies are implemented.", "or `\"implementing\"` with a handoff file at `docs/handoffs/<spec>.md`", "Build only the specs your dispatch names. When it names a handoff file, write that file before you finish",
    "If the chunk does not fit, stop at a green commit", "never `sleep` and look")
has("commands/conduct.md", "### Context cap notice (`new` and `resume`)", "run `claude --autocompact 150k`, then", "without a terminal, `claude --autocompact 150k -p", "carry on without waiting",
    "### 2.10 Waiting for Agents (No Polling)", "**Cap: about 150,000 tokens for every agent")
lines = read("agents/conductor.md").splitlines()
level2 = [l for l in lines if l.startswith("  - **L2 ")]
check(len(level2) == 1 and level2[0].endswith("then dispatch lean: the paths of everything the task or review needs."),
      "at a low context level a dispatch keeps the inputs of its task or review", level2)
bullet = [l for l in lines if l.startswith("- Pass the specific spec file")]
check(len(bullet) == 1 and "the paths of everything the task or review needs (a handoff file, findings)" in bullet[0] and not any("Pass ONLY the specific" in l for l in lines),
      "a builder dispatch passes a handoff file and findings too", bullet)
check("**do NOT dispatch.**" not in read("agents/conductor.md") and "instruct the user to continue in a fresh session" not in read("agents/conductor.md"),
      "a compaction that the cap brings on does not end the run")
has("docs/UNATTENDED.md", 'claude --autocompact 150k -p "/conductor-dev:conduct new ..."')
has("CLAUDE.md", "about 150K tokens per agent (`autoCompactWindow: 150000` in every agent)")
has("CHANGELOG.md", "All 19 agents set `autoCompactWindow: 150000`", "a low context level no longer ends the run")
has(".github/workflows/validate.yml", "python3 tests/test-context-cap.py")

command = read("commands/conduct.md")
check("kill -0" not in command and "take the result from its exit code, never from its output" in command, "the result of a long command is its exit code")
check("with a Bash `timeout` of 600000: `curl -sf --max-time 5 --retry 60" in command, "the documented wait for a service has a limit")

print(f"\n{sum(results)} passed, {len(results) - sum(results)} failed")
sys.exit(0 if all(results) else 1)
