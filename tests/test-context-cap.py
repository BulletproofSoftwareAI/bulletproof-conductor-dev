#!/usr/bin/env python3
"""tests/test-context-cap.py: the 150k context cap, the builder handoff and the waits without polling
(MC-1, MC-2)."""

import glob
import json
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
    "Maximum 50% of context window (~75K tokens)", "no level stops the run", "save first, then carry on", "This holds in both run modes.", "a gate that is open before the compaction is open after it, and still has to pass", "go on through the compaction", "13a. **Parallel Quality Gates** - `conductor-performance` + `conductor-kernel:compliance`. Size the performance work first:", "The agent runs in both cases.")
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
# No status is a dead end: an interrupted spec is resumed, a blocked one is set back.
builder, conductor = read("agents/conductor-builder.md"), read("agents/conductor.md")
check('- When your dispatch says that an earlier builder was interrupted, also "implementing" without a handoff file. With or without one, read the code, `git log`, `git status` and claude_progress.txt first, and go on from there: a handoff file may be older than the last work.' in builder.splitlines(), "an interrupted spec is resumed from the work, not only from an old handoff file")
check([l for l in conductor.splitlines() if l.startswith("- Each re-dispatch of an interrupted spec")] == [
    "- Each re-dispatch of an interrupted spec and each reset of a blocked one counts as a retry of that spec (max 2). After the second retry, set the spec to `blocked` with the cause. Specs that wait for each other go to the architect. When only specs that stay blocked (the cause cannot be removed, or no retry is left) and work that depends on them remain, do not loop back to step 11: write the final report with the causes and end the run."],
    "neither rule can go on for ever")
check("First make sure that the earlier builder has returned or no longer runs." in conductor, "two builders never work on one spec")
statuses = [r.split("|")[3].strip() for r in read("agents/conductor-qa.md").splitlines() if re.match(r"\| (REQ|INT)-\d+ \|", r) and "gap-" in r]
check(statuses and set(statuses) <= set(order) | {"blocked"}, "the QA matrix has statuses that conductor.md defines", statuses)
has("agents/conductor.md", "A spec that stays at `implementing` while no builder works on it (a crash, a timeout, a `resume`) is dispatched again by name, and the dispatch says that the earlier builder was interrupted.",
    "`blocked` (set by a builder, or by you after the last retry, with the cause)", "When the cause is gone, you set the status back to `spec_created` and dispatch the spec again", "A cause that you cannot remove is a failed step (\"If Step Fails\"): the spec stays blocked and the run is not complete.",
    "A gap whose status is `extracted` goes to the architect first, for its spec.")
check("| Missing dependencies | When another spec still has to build it: report that and leave the status as it is. Otherwise document it and mark as blocked in BRD-tracker |" in builder,
      "a dependency that is only not built yet does not block a spec")
# Step 4, for a dispatch that names no spec, takes exactly these.
step4 = builder.split("#### Step 4: Select Next Feature")[1].split("#### Step 5")[0].strip().splitlines()
check([l for l in step4 if l.strip()][1:-1] == [
    'When your dispatch names specs, take only those, once all their dependencies are implemented. Without a named spec, cross-reference feature_list.json with BRD-tracker.json and select the highest priority feature where:',
    '- `"passes": false` in feature_list.json',
    '- Status is `"spec_created"` in BRD-tracker, or `"implementing"` with a handoff file at `docs/handoffs/<spec>.md`',
    '- All dependencies already implemented'], "without a named spec the builder selects one that is ready, and nothing else", step4)
split_back = builder.split("### Split-Back Protocol")[1].split("### ")[0]
check('2. Write the handoff file (below; `docs/handoffs/<spec>.md` when none was named) and include its path, which symptoms triggered, current progress and remaining work' in split_back.splitlines(), "a builder that splits back leaves a handoff file")
check("When your dispatch names specs, build only those; otherwise only the one you selected in Step 4." in builder, "a dispatch without a spec is no contradiction")
gap = re.search(r"(?m)^\*\*Current Status\*\*: \[(.*)\]$", read("agents/conductor-qa.md"))
check(bool(gap) and set(gap[1].split(" | ")) <= set(order) | {"blocked"}, "a gap has a status that conductor.md defines", gap and gap[1])
want = {json.dumps(d["version"]) for d in json.loads(read(".claude-plugin/plugin.json"))["dependencies"] if d["name"] == "conductor-kernel"}
now = re.search(r"(\d+\.\d+\.\d+) needs kernel (\d+\.\d+\.\d+) or a later", read("docs/INSTALL.md"))
check(bool(now) and want == {f'"^{now[2]}"'} and now[1] == json.loads(read(".claude-plugin/plugin.json"))["version"], "the upgrade note names this version and its kernel", now and now[0])
has("agents/conductor-architect.md", "(~75K tokens max)")
has("agents/conductor-builder.md", "When your dispatch names specs, take only those, once all their dependencies are implemented.", "or `\"implementing\"` with a handoff file at `docs/handoffs/<spec>.md`", "When it names a handoff file, write that file before you finish",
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

# No text says that a person's approval is checked --------------------------------------------
CLAIM = re.compile(r"person['\u2019]s\s+approval|human-approval\s+gates|person\s+(?:who\s+)?approve[ds]|excepted\s+by\s+a\s+person|"
                   r"dropped\s+by\s+the\s+operator|Operator\s+APPROVED|no\s+mandatory\s+step\s+can\s+be\s+skipped|"
                   r"only\s+a\s+person\b|(?:until|unless|or)\s+a\s+person\s+(?:has\s+)?(?:confirm|except|list|give|sign)\w*|"
                   r"no\s+person\s+(?:has\s+)?confirmed|person['\u2019]s\s+(?:exception|no_scan|name\s+and\s+reason)|"
                   r"exceptions`?\s+from\s+a\s+person", re.I)
PLACES = ("README.md", "docs/OVERVIEW.md", "docs/HOW-TO-USE.md", "docs/BUILD-DOSSIER.md", "media/system-overview.md",
          "scripts/rc-gate.py", "scripts/build-dossier.py", "scripts/hardening-verdict.py", "workflows/hardening-loop.js",
          "docs/UNATTENDED.md", "docs/CONFIGURATION.md", "commands/conduct.md", "agents/conductor.md")
claims = {}
for name in PLACES:
    with open(os.path.join(ROOT, name), encoding="utf-8") as fh:
        claims[name] = CLAIM.findall(fh.read())
check(not any(claims.values()), "no text claims an approval that nothing checks", str({k: v for k, v in claims.items() if v}))
check(all(CLAIM.search(t) for t in ("the release gate with a person's approval", "gates, human-approval\ngates", "the version a person approved",
                                    "the person who approves the release", "dropped by the operator: F-1", "only a person can except it",
                                    "fixed or a person excepted it", "until a person gives a name", "until they are fixed or a person confirmed the reasons",
                                    "that no person has confirmed", "needs a person's exception", "`exceptions` from a person",
                                    "still needs a person's name and reason")),
      "control: the old wording is found")

print(f"\n{sum(results)} passed, {len(results) - sum(results)} failed")
sys.exit(0 if all(results) else 1)
