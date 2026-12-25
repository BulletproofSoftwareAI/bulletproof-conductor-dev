#!/usr/bin/env python3
"""What each command of hooks/hooks.json does when its script is gone, as after a plugin update in the middle of a session.

A missing script must not end the command with exit 2: for a prompt, a question or a write that is a block. The command
says what is not checked now and lets the session go on. With the script there it hands over everything unchanged.

Run: python3 tests/test-hooks-missing-scripts.py
"""
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
HOOKS = json.loads((ROOT / "hooks" / "hooks.json").read_text(encoding="utf-8"))["hooks"]
COMMANDS = [(event, hook["command"]) for event, groups in HOOKS.items() for group in groups for hook in group["hooks"]]
SCRIPT = re.compile(r'\$\{CLAUDE_PLUGIN_ROOT\}"?/([\w./-]+\.(?:sh|py))')
RESULTS = []


def check(name, ok, detail=""):
    RESULTS.append(bool(ok))
    print(("ok   " if ok else "FAIL ") + name + ("" if ok else f"\n     {detail}"))


def start(command, plugin, cwd):
    return subprocess.run(["sh", "-c", command], input='{"prompt": "hello"}', capture_output=True, text=True, cwd=cwd,
                          env={**os.environ, "CLAUDE_PLUGIN_ROOT": str(plugin)})


def message(output):
    try:
        said = json.loads(output)
        return said["systemMessage"] if set(said) == {"systemMessage"} else ""
    except (ValueError, KeyError, TypeError):
        return ""


check("hooks.json has commands", len(COMMANDS) >= 5, COMMANDS)
for event, command in COMMANDS:
    names = sorted(set(SCRIPT.findall(command)))
    if len(names) != 1 or not (ROOT / names[0]).is_file():
        check(f"{event}: the command names one script of this plugin", False, command)
        continue
    name = names[0]
    label = f"{event}, {Path(name).name}"
    with tempfile.TemporaryDirectory() as tmp:
        cwd = Path(tmp) / "project"
        cwd.mkdir()
        for what, plugin in (("the plugin's folder is gone", Path(tmp) / "gone"), ("only the script is gone", Path(tmp) / "with a space")):
            if what.startswith("only"):
                (plugin / name).parent.mkdir(parents=True)
            done = start(command, plugin, cwd)
            said = message(done.stdout)
            check(f"{label}: {what}: the session goes on", done.returncode == 0 and not done.stderr, done)
            check(f"{label}: {what}: a message names the script, the plugin and the way out",
                  Path(name).name in said and "conductor-dev" in said and "Restart Claude Code" in said, done.stdout)
        # A stand-in in the script's place: input, words, output and exit code pass through.
        script = plugin / name
        script.write_text("import sys\nprint(sys.stdin.read(), sys.argv[1:])\nprint('why', file=sys.stderr)\nsys.exit(2)\n" if name.endswith(".py")
                          else 'cat; echo " [$*]"; echo why >&2; exit 2\n')
        done = start(command, plugin, cwd)
        words = "['hook']" if name.endswith(".py") else "[]"
        check(f"{label}: with the script there everything passes through",
              (done.returncode, done.stdout, done.stderr) == (2, '{"prompt": "hello"} ' + words + "\n", "why\n"), done)

print(f"\n{sum(RESULTS)}/{len(RESULTS)} passed")
sys.exit(0 if all(RESULTS) else 1)
