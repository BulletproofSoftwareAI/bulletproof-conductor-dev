#!/usr/bin/env python3
"""This plugin's copy of the phase hook refuses a folder in which two state files both name a run, as the kernel's does.

The rule is hooks/scripts/lib/state_runs.py, byte for byte the kernel's file. scripts/rc-gate.py has the same definition
of what names a run; the second part compares the two over many pairs of files.

Claude Code starts both hooks on the same write, so the third part does too, in both orders, and asks for the verdict of
each. The other hook is the kernel's when CONDUCTOR_KERNEL_ROOT names a checkout that has the rule, else a second copy of
this one, which differs from the kernel's in one line only (scripts/copies-manifest.json).

Run: python3 tests/test-one-run-hook.py
"""
import importlib.util
import itertools
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
HOOK = ROOT / "hooks" / "scripts" / "post-state-write.sh"
A, B = FILES = ("conductor-state.json", "workflow-state.json")
RESULTS = []


def check(name, ok, detail=""):
    RESULTS.append(bool(ok))
    print(("ok   " if ok else "FAIL ") + name + ("" if ok else f"\n     {detail}"))


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def write(folder, name, state, hook=HOOK, land=True):
    """(whether the hook lets the landed write stand, what it says). land=False: judge the write that is already there."""
    if land:
        (folder / name).write_text(json.dumps(state))
    variables = {k: v for k, v in os.environ.items() if k != "SESSION_DIR"}
    done = subprocess.run(["bash", str(hook)], env=variables, capture_output=True, text=True, cwd=folder,
                          input=json.dumps({"tool_name": "Write", "tool_input": {"file_path": str(folder / name)}}))
    return done.returncode == 0, done.stdout


def run(phase, **more):
    return {"workflow_id": "w", "tier": "STANDARD", "domain": "dev", "current_phase": {"number": phase},
            "verification_status": {"post_ciso": "pass", "post_extraction": "pass"}, **more}


for one, other in (FILES, FILES[::-1]):
    with tempfile.TemporaryDirectory() as tmp:
        d = Path(tmp)
        check(f"{one}: one run passes", write(d, one, run(1))[0])
        check(f"{one}: beside another tool's {other} too",
              other == A or (write(d, other, {"jobs": []})[0] and write(d, one, run(2))[0]))
        ok, said = write(d, other, run(3, workflow_status="completed"))
        check(f"{one}: a run in {other} is refused, finished or not", not ok and A in said and B in said and "own" in said, said)
        ok, said = write(d, one, run(2))
        check(f"{one}: and so is the first", not ok and "Move the state file of the finished run out of the project" in said, said)
        (d / other).unlink()
        ok, said = write(d, one, run(3))
        check(f"{one}: with the other gone it is judged from phase 1", not ok and "spec_alignment" in said, said)
        check(f"{one}: and goes on with its gates", write(d, one, run(2))[0])
        (d / ".conductor-cache/conductor_run_phase").unlink()
        ok, said = write(d, one, run(3))
        check(f"{one}: a deleted record skips no gate", not ok and "spec_alignment" in said and "from phase 1 on" in said, said)

rule, gate = load("state_runs", ROOT / "hooks/scripts/lib/state_runs.py"), load("rc_gate", ROOT / "scripts/rc-gate.py")
check("the release gate and the hook look at the same files and keys",
      (tuple(rule.STATE_FILES), tuple(rule.RUN_KEYS)) == (tuple(gate.STATE_FILES), tuple(gate.RUN_KEYS)))
TEXTS = [b"{}", b"[]", b"3", b"null", b"", b"{", b'\xef\xbb\xbf{"tier": "MINOR"}', b'{"notes": 1}', b'{"started_at": "x"}',
         b'{"tier": "\xff"}'] + [json.dumps({k: v}).encode() for k in rule.RUN_KEYS for v in ("x", "", None, 0, {})]
differ = []
for texts in itertools.product(TEXTS, TEXTS):
    with tempfile.TemporaryDirectory() as tmp:
        for name, text in zip(FILES, texts):
            (Path(tmp) / name).write_bytes(text)
        found, why = rule.runs(tmp), str(gate.read_state(Path(tmp), "HEAD")[2] or "")
        unread = any(state is None for _, state in found)
        if ("so nothing shows whose findings count" in why) != (len(found) == 2 and not unread) or \
                ("is not a readable JSON object" in why) != unread:
            differ.append((texts, found, why))
check(f"they agree on {len(TEXTS) ** 2} pairs of files", not differ, differ[:3])

kernel, plugins = Path(os.environ.get("CONDUCTOR_KERNEL_ROOT") or "/nowhere"), tempfile.TemporaryDirectory()
if (kernel / "hooks/scripts/lib/state_runs.py").is_file():
    TWIN, whose = kernel / "hooks/scripts/post-state-write.sh", "the kernel's hook"
else:
    TWIN, whose = Path(plugins.name) / "hooks/scripts/post-state-write.sh", "a second copy of this hook"
    shutil.copytree(HOOK.parent, TWIN.parent)
    shutil.copytree(ROOT / "schemas", Path(plugins.name) / "schemas")
FULL = json.loads((ROOT / "tests/fixtures/gates/phase2-gates-pass.json").read_text())
print(f"\nBoth hooks on the same write; the other one is {whose}")
for order, hooks in (("this hook first", (HOOK, TWIN)), ("this hook second", (TWIN, HOOK))):
    with tempfile.TemporaryDirectory() as tmp:
        d = Path(tmp)
        cache, note = d / ".conductor-cache", d / ".conductor-phase-not-saved"

        def both(what, want, phase, words="", **more):
            """One write, judged by each hook: the same verdict, for the same reason."""
            got = [write(d, A, run(phase, **more), hook, land=hook is hooks[0]) for hook in hooks]
            check(f"{order}: {what}: both {'let it pass' if want else 'block it'}",
                  [ok for ok, _ in got] == [want, want] and all(words in said for _, said in got), got)

        def on_record():
            return (cache / "conductor_run_phase").read_text().split()[:3]

        gates = {key: value for key, value in FULL.items() if key in ("verification_status", "spec_alignment", "builder_readback")}
        both("phase 1", True, 1)
        both("phase 2", True, 2)
        both("phase 3 without its gate", False, 3, "spec_alignment")
        both("the same again", False, 3, "spec_alignment")
        check(f"{order}: and phase 2 stays on record", on_record() == ["2", "STANDARD", "dev"], on_record())
        both("phase 3 with its gate", True, 3, **gates)
        check(f"{order}: and phase 3 is on record", on_record() == ["3", "STANDARD", "dev"], on_record())
        came_from = (cache / "conductor_run_phase").read_text().split()[3]
        check(f"{order}: and the second hook judged the same step, from phase 2", came_from == "2", came_from)
        if os.geteuid():
            cache.chmod(0o555)
            (cache / "conductor_run_phase").chmod(0o444)
            try:
                both("a step back that cannot be saved", True, 1, "could not be saved")
                check(f"{order}: and the note on it is there", note.is_file())
            finally:
                cache.chmod(0o755)
                (cache / "conductor_run_phase").chmod(0o644)
            both("then phase 3 without its gate, though the old record names phase 3", False, 3, "spec_alignment")
            check(f"{order}: and the note stays", note.is_file())
            both("then phase 3 with every gate before it", True, 3, **gates)
            check(f"{order}: which saves it and takes the note away", on_record()[0] == "3" and not note.exists(), on_record())
            both("and a further write in phase 3", True, 3)
        else:
            print(f"NOT RUN: {order}: a failed save (root can write everywhere)")
plugins.cleanup()

print(f"\n{sum(RESULTS)}/{len(RESULTS)} passed")
sys.exit(0 if all(RESULTS) else 1)
