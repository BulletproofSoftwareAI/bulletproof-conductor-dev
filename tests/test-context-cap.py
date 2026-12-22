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
    "Maximum 50% of context window (~75K tokens)", "no level stops the run", "save first, then carry on", "This holds in both run modes.", "a gate that is open before the compaction is open after it, and still has to pass", "go on through the compaction", "13a. **Parallel Quality Gates** - `conductor-performance` + `conductor-kernel:compliance`")
has("agents/conductor-architect.md", "(~75K tokens max)")
has("agents/conductor-builder.md", "When your dispatch names specs, take only those", "not replaced by another one", "Build only the specs your dispatch names. When it names a handoff file, write that file before you finish",
    "If the chunk does not fit, stop at a green commit", "never `sleep` and look")
has("commands/conduct.md", "### Context cap notice (`new` and `resume`)", "run `claude --autocompact 150k`, then", "carry on without waiting",
    "### 2.10 Waiting for Agents (No Polling)", "(`completed`, `failed` or `cancelled`)", "Stop after 15 looks (900 s).", 'is reported as "no scan result", never as a score', "**Cap: about 150,000 tokens for every agent")
check("**do NOT dispatch.**" not in read("agents/conductor.md") and "instruct the user to continue in a fresh session" not in read("agents/conductor.md"),
      "a compaction that the cap brings on does not end the run")
has("workflows/hardening-loop.js", "once a minute")
has("docs/UNATTENDED.md", 'claude --autocompact 150k -p "/conductor-dev:conduct new ..."')
has("CLAUDE.md", "about 150K tokens per agent (`autoCompactWindow: 150000` in every agent)")
has("CHANGELOG.md", "All 19 agents set `autoCompactWindow: 150000`", "a Code Hardener scan is looked at once a minute", "a low context level no longer ends the run")
has(".github/workflows/validate.yml", "python3 tests/test-context-cap.py")

command = read("commands/conduct.md")
check("kill -0" not in command and "take the result from its exit code, never from its output" in command, "the result of a long command is its exit code")
check("with a Bash `timeout` of 600000: `curl -sf --max-time 5 --retry 60" in command, "the documented wait for a service has a limit")
start = re.search(r"\nCOMMIT=\$\(git rev-parse HEAD\)\n(SCAN_ID=.*?)\n```", command, re.S)
look = re.search(r"```bash\n(sleep 60; .*?)\n```", command, re.S)
with tempfile.TemporaryDirectory() as tmp:
    api = os.path.join(tmp, "ch.sh")
    with open(api, "w", encoding="utf-8") as fh:
        fh.write('[ "$1" = POST ] && echo \'{"data": {"id": "scan-7"}}\' || echo "{\\"data\\": {\\"status\\": \\"$STATUS\\", \\"score\\": 87, \\"findingsCount\\": 3}}"\n')
    def bash(block, **env):
        return subprocess.run(["bash", "-c", "sleep() { :; }\n" + (block.group(1) if block else "")], env={**os.environ, "CH": api, **env}, text=True, capture_output=True, timeout=60).stdout
    out = bash(start, PROJECT_ID="p", COMMIT="c")
    check("SCAN_ID=scan-7" in out, "starting a scan prints the id that the next call needs", out)
    for status in ("completed", "running", "failed", "cancelled"):
        out = bash(look, SCAN_ID="scan-7", STATUS=status)
        check(status in out and ("87" in out) == (status == "completed") and ("no scan result" in out) == (status != "completed"),
              f"one call waits, then looks; only a completed scan shows a score: {status}", out)

print(f"\n{sum(results)} passed, {len(results) - sum(results)} failed")
sys.exit(0 if all(results) else 1)
