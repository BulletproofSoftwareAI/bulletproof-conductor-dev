#!/usr/bin/env python3
"""Every write gets one valid entry in the change log when the hook inherits POSIX mode, errexit, nounset or pipefail.

bash before 5.1 (macOS ships 3.2 as /bin/bash) cannot parse `< <(...)` in POSIX mode. The tracker's
helpers then load only in part, and the log line has fields without a value. A newer bash parses it
either way, so the order of the lines in the hook is checked as well. An inherited `errexit` stopped the hook
before it wrote anything.
"""
import json
import os
import pathlib
import subprocess
import tempfile

ROOT = pathlib.Path(__file__).resolve().parent.parent
HOOK = ROOT / "hooks" / "scripts" / "change-tracker.sh"
FAILED = []


def check(name, ok, detail=""):
    print(("PASS " if ok else "FAIL ") + name + ("" if ok else f": {detail}"))
    if not ok:
        FAILED.append(name)


def shells():
    """Every different bash of this machine."""
    found = {}
    for folder in ["/bin", *os.environ.get("PATH", "").split(os.pathsep)]:
        path = os.path.abspath(os.path.join(folder, "bash"))
        if os.path.isfile(path) and os.access(path, os.X_OK):
            found.setdefault(os.path.realpath(path), path)
    return list(found.values())


def run(shell, mode, file_name):
    """One Write through the hook: (exit code, stderr, lines of the log)."""
    env = {k: v for k, v in os.environ.items() if k not in ("SHELLOPTS", "POSIXLY_CORRECT")}
    env.update(mode)
    with tempfile.TemporaryDirectory() as folder:
        env.update(CLAUDE_PROJECT_DIR=folder, CLAUDE_PLUGIN_ROOT=str(ROOT))
        target = pathlib.Path(folder) / file_name
        target.write_text("x\n")
        call = {"tool_name": "Write", "tool_input": {"file_path": str(target)}}
        done = subprocess.run([shell, str(HOOK)], input=json.dumps(call), env=env, cwd=folder,
                              capture_output=True, text=True, timeout=60)
        log = pathlib.Path(folder) / ".conductor" / "change-log.jsonl"
        return done.returncode, done.stderr, log.read_text().splitlines() if log.is_file() else []


MODES = {
    "no POSIX mode": {},
    "POSIXLY_CORRECT": {"POSIXLY_CORRECT": "1"},
    "SHELLOPTS=posix": {"SHELLOPTS": "posix"},
    "SHELLOPTS=errexit:nounset:pipefail": {"SHELLOPTS": "errexit:nounset:pipefail"},
    "SHELLOPTS=errexit:nounset:pipefail:posix": {"SHELLOPTS": "errexit:nounset:pipefail:posix"},
}

found = shells()
check("a bash was found", bool(found))
for shell in found:
    for label, mode in MODES.items():
        name = f"{shell}, {label}"
        code, err, lines = run(shell, mode, "notes.txt")
        try:
            entries = [json.loads(line) for line in lines]
        except ValueError as exc:
            entries = []
            err += f" / invalid line: {exc}: {lines}"
        check(f"{name}: one valid entry that names the tool and the file",
              code == 0 and [(e.get("tool"), e.get("file")) for e in entries] == [("Write", "notes.txt")],
              f"exit {code}, {err.strip()[:400]}")
        check(f"{name}: no shell error", "syntax error" not in err and "command not found" not in err, err.strip()[:400])

        code, err, lines = run(shell, mode, "id_rsa")
        check(f"{name}: a file of the denylist is logged without its name",
              code == 0 and len(lines) == 1 and "id_rsa" not in lines[0] and "REDACTED" in lines[0].upper(),
              f"exit {code}, {err.strip()[:200]}, {lines}")

code_lines = [line.strip() for line in HOOK.read_text().splitlines()]
check("POSIX mode is switched off before the helpers are loaded",
      "set +o posix" in code_lines and code_lines.index("set +o posix") < code_lines.index('source "${HELPERS}"'))

print(f"{len(FAILED)} failed")
raise SystemExit(1 if FAILED else 0)
