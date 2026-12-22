#!/usr/bin/env python3
"""tests/test-context-cap.py: the 150k context cap, the builder handoff and the waits without polling
(MC-1, MC-2). The commands in the prompts are run, against stand-ins for the services."""

import glob
import os
import re
import subprocess
import sys
import tempfile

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
    "Maximum 50% of context window (~75K tokens)", "13a. **Parallel Quality Gates** - `conductor-performance` + `conductor-kernel:compliance`")
has("agents/conductor-architect.md", "(~75K tokens max)")
has("agents/conductor-builder.md", "Build only the specs your dispatch names. When it names a handoff file, write that file before you finish",
    "If the chunk does not fit, stop at a green commit", "never `sleep` and look")
has("commands/conduct.md", "### Context cap notice (`new` and `resume`)", "run `claude --autocompact 150k`, then", "carry on without waiting",
    "### 2.10 Waiting for Agents (No Polling)", "**Cap: about 150,000 tokens for every agent")
has("docs/UNATTENDED.md", 'claude --autocompact 150k -p "/conductor-dev:conduct new ..."')
has("CLAUDE.md", "about 150K tokens per agent (`autoCompactWindow: 150000` in every agent)")
has("CHANGELOG.md", "All 19 agents set `autoCompactWindow: 150000`", "a Code Hardener scan is waited for in one command")
has(".github/workflows/validate.yml", "python3 tests/test-context-cap.py")

command = read("commands/conduct.md")
with tempfile.TemporaryDirectory() as tmp:
    wait = re.search(r"`(while kill -0 .*?)`", command)
    for line, expected in (("exit 0", 0), ("exit 1", 1), ("still working", 1)):
        log = os.path.join(tmp, "log")
        with open(log, "w", encoding="utf-8") as fh:
            fh.write(line + "\n")
        code = wait and subprocess.run(["bash", "-c", wait.group(1).replace("<pid>", "999999").replace("<log>", log)], capture_output=True).returncode
        check(code == expected, f"the documented wait for a long command returns {expected} after {line!r}")
    check("curl -sf --max-time 5 --retry 60" in command, "the documented wait for a service cannot hang on a silent one")

    # The scan wait: the API stand-in says "running" twice, then its last status.
    scan = re.search(r"```bash\n(END=\$\(\(SECONDS.*?)```", command, re.S)
    api = os.path.join(tmp, "ch.sh")
    with open(api, "w", encoding="utf-8") as fh:
        fh.write('n=$(cat "$COUNT" 2>/dev/null || echo 0); echo $((n + 1)) > "$COUNT"\n'
                 's=running; [ "$n" -ge 2 ] && s=$LAST\n'
                 'echo "{\\"data\\": {\\"status\\": \\"$s\\", \\"score\\": 87, \\"findingsCount\\": 3}}"\n')
    for last, scored in (("completed", True), ("failed", False), ("cancelled", False)):
        count = os.path.join(tmp, "count-" + last)
        env = {**os.environ, "CH": api, "SCAN_ID": "s1", "COUNT": count, "LAST": last}
        done = scan and subprocess.run(["bash", "-c", "sleep() { :; }\n" + scan.group(1)], env=env, text=True, capture_output=True, timeout=60)
        out = done.stdout if done else ""
        check(f"scan status: {last}" in out and ("87" in out) == scored, f"one call waits for the scan; a score is read only when it completed: {last}", out)

print(f"\n{sum(results)} passed, {len(results) - sum(results)} failed")
sys.exit(0 if all(results) else 1)
