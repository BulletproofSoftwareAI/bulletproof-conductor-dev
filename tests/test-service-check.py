#!/usr/bin/env python3
"""scripts/service-check.py: what the start of a run says about Code Hardener and the second-model reviewer.

Offline: Code Hardener is a small local server, the reviewer a fake gemini-validate.sh. When CONDUCTOR_KERNEL_ROOT names
a conductor-kernel, its real gemini-validate.sh is asked too, with a fake agy. Exit 0 = all pass, 1 = any failure.
"""
import http.server
import json
import os
import re
import socket
import subprocess
import sys
import tempfile
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts" / "service-check.py"
FAILED = []


def rec(name, ok, detail=""):
    print(("PASS " if ok else "FAIL ") + name + ("" if ok else f"\n     {detail}"))
    if not ok:
        FAILED.append(name)


class Health(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200 if self.path == "/health" else 404)
        self.end_headers()

    def log_message(self, *_):
        pass


def check(url, validator, mode="interactive", **more):
    env = {k: v for k, v in os.environ.items() if not k.startswith(("CODEHARDENER_", "CONDUCTOR_", "AGY_"))}
    env.update(CODEHARDENER_URL=url, **more)
    done = subprocess.run([sys.executable, str(SCRIPT), "--project-root", str(project), "--mode", mode, "--validator", str(validator)],
                          env=env, capture_output=True, text=True, timeout=60)
    found = re.search(r"^SERVICE_CHECK=(.*)$", done.stdout, re.M)
    return done, json.loads(found[1]) if found else {}


work = Path(tempfile.mkdtemp(prefix="service-check-"))
project = work / "project"
project.mkdir()
server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Health)
threading.Thread(target=server.serve_forever, daemon=True).start()
up = f"http://127.0.0.1:{server.server_port}"
with socket.socket() as s:
    s.bind(("127.0.0.1", 0))
    down = f"http://127.0.0.1:{s.getsockname()[1]}"


def fake(name, body):
    path = work / name
    path.write_text("#!/usr/bin/env bash\n" + body + "\n")
    path.chmod(0o755)
    return path


good = fake("good.sh", '[ "$1" = --check ] && [ -d "$2" ] || exit 9\necho "VERDICT: PASS"')
bad = fake("bad.sh", 'printf "VERDICT: ERROR\\nSUMMARY: not signed in\\n"\nexit 3')
old = fake("old.sh", 'printf "VERDICT: ERROR\\nSUMMARY: usage: gemini-validate.sh <project_root> <agent_name> <prompt-file>\\n"\nexit 2')

done, state = check(up, good)
rec("both answer: ok, nothing is missing, nobody is asked", done.returncode == 0 and state["codehardener"] == {"status": "ok"}
    and state["second_reviewer"] == {"status": "ok"} and "NOT-VERIFIED" not in done.stdout and "ASK-SERVICES: no\n" in done.stdout, done)

done, state = check(down, bad)
rec("neither answers: both are named with the reason, and the user is asked", done.returncode == 0
    and state["codehardener"]["status"] == "unavailable" and state["second_reviewer"] == {"status": "unavailable", "reason": "not signed in"}
    and done.stdout.count("NOT-VERIFIED ") == 2 and "ASK-SERVICES: yes\n" in done.stdout, done)
rec("what could not run is never called passed", not re.search(r"\bpass", done.stdout, re.I) and done.stdout.count("not verified") == 2, done.stdout)

done, _ = check(down, bad, "unattended")
rec("unattended: the same lines, and nobody is asked", done.returncode == 0 and done.stdout.count("NOT-VERIFIED ") == 2
    and "ASK-SERVICES: no\n" in done.stdout, done)

done, state = check(down, good)
rec("only Code Hardener is missing: only that is named", state["second_reviewer"] == {"status": "ok"}
    and done.stdout.count("NOT-VERIFIED ") == 1 and "NOT-VERIFIED the security scans" in done.stdout, done)

done, state = check(up, old)
rec("a kernel without --check: unknown, not ok and not unavailable", state["second_reviewer"]["status"] == "unknown"
    and "ASK-SERVICES: no\n" in done.stdout, done)

budget = work / "review-budget.py"
budget.write_text("no such option\n")
done, _ = check(up, good)
rec("a kernel without --verdict: named with the version it needs, and asked about",
    "NOT-VERIFIED spec alignment: conductor-kernel is older than 0.7.2" in done.stdout and "ASK-SERVICES: yes" in done.stdout, done.stdout)
done, _ = check(up, good, "unattended")
rec("the same unattended: named, not asked", "older than 0.7.2" in done.stdout and "ASK-SERVICES: no" in done.stdout, done.stdout)
budget.write_text('add_argument("--verdict")\n')
done, _ = check(up, good)
rec("a kernel with --verdict is not named", "spec alignment" not in done.stdout and "ASK-SERVICES: no" in done.stdout, done.stdout)
budget.unlink()
done, state = check(up, work / "none.sh")
rec("no kernel script: unavailable", state["second_reviewer"]["status"] == "unavailable", done)

done, state = check("http://name:word@127.0.0.1:1", good)
rec("a refused address is not repeated", state["codehardener"]["status"] == "unavailable" and "name:word" not in done.stdout + done.stderr, done)
rec("it writes nothing into the project", not list(project.iterdir()), list(project.iterdir()))

schema = json.loads((ROOT / "schemas" / "conductor-state.schema.json").read_text())["properties"].get("service_check", {})
part = schema.get("properties", {})
rec("the state schema takes the object", schema.get("additionalProperties") is False and set(state) <= set(part)
    and {"ok", "unavailable", "unknown"} == set(part.get("codehardener", {}).get("properties", {}).get("status", {}).get("enum", [])), schema)

conduct = (ROOT / "commands" / "conduct.md").read_text()
new = conduct.split('### If `$ARGUMENTS` starts with "new":', 1)[1].split("\n### ", 1)[0]
resume = conduct.split('### If `$ARGUMENTS` is "resume":', 1)[1].split("\n### ", 1)[0]
rec("a new run starts the check, a resumed one repeats it", "scripts/service-check.py" in new and "NOT-VERIFIED" in new and "service check again" in resume)
rec("one environment failure ends the dispatches until the release gate", "**One environment failure is enough.**" in conduct
    and "do not dispatch the validator again" in conduct and "repeat no other step" in conduct)
rec("an unreachable Code Hardener still blocks STANDARD and MAJOR", bool(re.search(r"^\|[^\n]*(STANDARD|MAJOR)[^\n]*BLOCK", conduct, re.M | re.I)))

kernel = os.environ.get("CONDUCTOR_KERNEL_ROOT")
if kernel:
    real = Path(kernel) / "scripts" / "gemini-validate.sh"
    agy = fake("agy", 'printf "VERDICT: PASS\\nSUMMARY: fine\\n"')
    done, state = check(up, real, AGY_BIN=str(agy))
    want = "ok" if "--check" in real.read_text() else "unknown"
    rec(f"the kernel's own script: {want}", state["second_reviewer"]["status"] == want, done)
    done, state = check(up, real, AGY_BIN=str(work / "no-agy"))
    want = "unavailable" if want == "ok" else want
    rec(f"the kernel's own script with a reviewer that does not work: {want}", state["second_reviewer"]["status"] == want, done)
else:
    print("note: CONDUCTOR_KERNEL_ROOT is not set; the kernel's own script was not asked")

server.shutdown()
print(f"\n{len(FAILED)} failed")
sys.exit(1 if FAILED else 0)
