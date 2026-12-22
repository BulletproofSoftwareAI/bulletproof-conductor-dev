#!/usr/bin/env python3
"""tests/test-ci-starts-every-test.py: every script in tests/ is started by a workflow, or is listed here with a reason.

A test that no workflow starts can be red for releases without anybody seeing it. Counted as started: a script a `run:`
step of .github/workflows/*.yml calls, and one that such a script calls in turn. A name in a comment, in a step's name or
as an argument of another tool (shellcheck tests/x.sh) does not count.
"""

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
# Files no workflow starts on purpose: name -> reason. An entry that is not needed any more fails too.
EXCEPTIONS = {
    "validate-plugin.sh": "a contributor's local runner of the checks that CI starts one by one; CI would run them twice",
}
STARTER = r"(?:python3?|bash|sh|exec|pytest)"
NAME = r"([A-Za-z0-9_.-]+\.(?:py|sh))"
# In a workflow: the script itself in command position, or after an interpreter and its options.
CALL = re.compile(rf"(?:^|[;&|(]\s*|\b{STARTER}\s+(?:-\S+\s+)*)\"?(?:\./)?tests/{NAME}")
# In a script the folder may be a variable or $(dirname "$0").
INNER = re.compile(rf"(?:\b{STARTER}\s|sys\.executable).*?[/\"']{NAME}")


def run_lines(text: str) -> list[str]:
    """The shell lines of a workflow's `run:` steps, without comments."""
    out, block = [], None
    for line in text.splitlines():
        indent = len(line) - len(line.lstrip())
        if block is not None and line.strip() and indent <= block:
            block = None
        if block is not None:
            out.append(line.strip())
        elif m := re.match(r"(\s*(?:- )?)run:\s*(.*)$", line):
            if re.fullmatch(r"[|>][+-]?\d*\s*(?:#.*)?", m[2]):
                block = len(m[1])
            else:
                out.append(m[2].strip())
    return [x for x in out if x and not x.startswith("#")]


def started(workflows: list[str], scripts: dict[str, str]) -> set[str]:
    todo = [n for w in workflows for line in run_lines(w) for n in CALL.findall(line) if n in scripts]
    seen: set[str] = set()
    while todo:
        name = todo.pop()
        if name in seen:
            continue
        seen.add(name)
        for line in scripts[name].splitlines():
            if not line.lstrip().startswith("#"):
                todo += [n for n in INNER.findall(line) if n in scripts]
    return seen


def problems(workflows: list[str], scripts: dict[str, str], exceptions: dict[str, str]) -> list[str]:
    seen = started(workflows, scripts)
    return [f"tests/{n} is started by no workflow: add it to one, or to EXCEPTIONS with a reason"
            for n in sorted(set(scripts) - seen - set(exceptions))] + \
        [f"EXCEPTIONS: tests/{n} does not exist" for n in sorted(set(exceptions) - set(scripts))] + \
        [f"EXCEPTIONS: tests/{n} is started now, take the entry out" for n in sorted(set(exceptions) & seen)] + \
        [f"EXCEPTIONS: tests/{n} has no reason" for n, why in sorted(exceptions.items()) if not why.strip()]


FAILED = []


def check(what: str, ok: bool, detail: object = "") -> None:
    print(("PASS  " if ok else "FAIL  ") + what + ("" if ok else f"\n      {detail}"))
    if not ok:
        FAILED.append(what)


def wf(run: str) -> list[str]:
    return [f"jobs:\n  a:\n    steps:\n      - name: runs tests/named.py\n        run: {run}\n"]


ONE = {"a.py": ""}
for what, workflow, scripts, exceptions, want in (
        ("a call counts", wf("python3 tests/a.py"), ONE, {}, 0),
        ("a call in a block, with options", wf("|\n          set -e\n          python3 -B tests/a.py --x"), ONE, {}, 0),
        ("a script called directly", wf("tests/a.sh"), {"a.sh": ""}, {}, 0),
        ("a file nobody starts", wf("python3 tests/b.py"), ONE, {}, 1),
        ("a comment is no call", wf("|\n          # python3 tests/a.py\n          true"), ONE, {}, 1),
        ("a step's name is no call", wf("true"), {"named.py": ""}, {}, 1),
        ("an argument of another tool is no call", wf("shellcheck tests/a.sh"), {"a.sh": ""}, {}, 1),
        ("the line after a block is no call", wf("|\n          true\n        name: python3 tests/a.py"), ONE, {}, 1),
        ("a call through a script", wf("tests/w.sh"), {"w.sh": 'exec python3 "$(dirname "$0")/a.py" "$@"\n', "a.py": ""}, {}, 0),
        ("a comment in a script is no call", wf("tests/w.sh"), {"w.sh": '# python3 "$D/a.py"\n', "a.py": ""}, {}, 1),
        ("a call in a script nobody starts", wf("true"), {"w.sh": 'python3 "$D/a.py"\n', "a.py": ""}, {}, 2),
        ("an exception with a reason", wf("true"), ONE, {"a.py": "why"}, 0),
        ("an exception without a reason", wf("true"), ONE, {"a.py": " "}, 1),
        ("an exception that is started now", wf("python3 tests/a.py"), ONE, {"a.py": "why"}, 1),
        ("an exception for a file that is gone", wf("python3 tests/a.py"), ONE, {"b.py": "why"}, 1)):
    got = problems(workflow, scripts, exceptions)
    check(f"self-check: {what}", len(got) == want, got)

found = {p.name: p.read_text(encoding="utf-8") for p in sorted((ROOT / "tests").iterdir()) if p.suffix in (".py", ".sh")}
flows = [p.read_text(encoding="utf-8") for p in sorted((ROOT / ".github" / "workflows").glob("*.y*ml"))]
open_points = problems(flows, found, EXCEPTIONS)
check(f"every one of the {len(found)} scripts in tests/ is started by a workflow or listed with a reason",
      bool(found and flows) and not open_points, "\n      ".join(open_points))
print(f"\n{len(FAILED)} failed")
sys.exit(1 if FAILED else 0)
