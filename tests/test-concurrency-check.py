#!/usr/bin/env python3
"""tests/test-concurrency-check.py: the short concurrency check, against a small server with faults
that can be switched on, and the prompt rules that go with it (MC-6, MC-2)."""

import glob
import http.server
import json
import os
import random
import re
import subprocess
import sys
import tempfile
import threading
import time

ROOT = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
results = []


def check(ok, name, detail=""):
    results.append(bool(ok))
    print(("ok   " if ok else "FAIL ") + name + (f"\n     {str(detail)[:400]}" if detail and not ok else ""))


class App(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    fault, active, created, waited, lock = "none", 0, 0, False, threading.Lock()

    def log_message(self, *args):
        pass

    def do_DELETE(self):
        with App.lock:
            status, App.created = (200, App.created - 1) if App.created else (404, 0)
        self.send_response(status)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_POST(self):
        sent = self.rfile.read(int(self.headers.get("Content-Length", 0)))
        with App.lock:
            App.active += 1
            crowd = App.active
        status = 200 if self.path not in ("/items", "/by-cookie") or self.headers.get("Authorization") == "Bearer t1" else 401
        if self.path == "/by-cookie" and self.headers.get("Cookie") == "sid=s1":
            status = 200
        if self.path == "/items" and status == 200:
            if App.fault == "errors" and crowd > 5:
                status = 500
            elif App.fault == "starved" and random.random() < 0.05:
                time.sleep(0.6)
            elif App.fault == "dropped" and crowd > 5:
                status = None
            elif App.fault == "limited" and b"c0-" not in sent:
                status = 429
            elif App.fault == "conflict" and crowd > 5:
                status = 409
            elif App.fault == "cut 429":
                self.send_response(429)
                self.send_header("Content-Length", "50")
                self.end_headers()
                self.wfile.write(b"slow")
                self.close_connection = True
                with App.lock:
                    App.active -= 1
                return
            elif App.fault == "redirect":
                status = 302
            elif App.fault == "one starved" and b"c0-" in sent and not App.waited:
                App.waited = True
                time.sleep(1.2)
        elif self.path == "/login" and App.fault == "setup" and crowd > 1:
            status = 500
        time.sleep(0.002)
        with App.lock:
            App.active -= 1
        if status is None:
            self.close_connection = True
            return
        if self.path == "/create":
            with App.lock:
                App.created += 1
        body = b'{"token": "t1", "data": [{"token": "t1"}]}'
        self.send_response(status)
        self.send_header("Content-Length", str(len(body)))
        if self.path == "/login":
            self.send_header("Set-Cookie", "sid=s1; Path=/; HttpOnly")
        self.end_headers()
        if App.fault == "drip" and self.path == "/items":
            for byte in body:
                self.wfile.write(bytes([byte]))
                time.sleep(0.1)
            return
        self.wfile.write(body)


class Server(http.server.ThreadingHTTPServer):
    request_queue_size = 256
    daemon_threads = True

    def handle_error(self, request, client_address):
        """A client that hangs up is part of the test."""


server = Server(("127.0.0.1", 0), App)
threading.Thread(target=server.serve_forever, daemon=True).start()
tmp = tempfile.TemporaryDirectory()
LOGIN = {"method": "POST", "path": "/login", "json": {"email": "c{client}-{run}@example.com"}, "save": {"token": "token"}}
WRITE = {"method": "POST", "path": "/items", "headers": {"Authorization": "Bearer {token}"}, "json": {"n": "c{client}-{n}"}}


def run(scenario, url=f"http://127.0.0.1:{server.server_port}", fault="none"):
    App.fault, App.waited = fault, False
    path = os.path.join(tmp.name, "scenario.json")
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(scenario, fh)
    done = subprocess.run([sys.executable, os.path.join(ROOT, "scripts", "concurrency-check.py"), "--base-url", url, "--scenario", path,
                           "--clients", "20", "--seconds", "1.5", "--timeout", "2"], text=True, capture_output=True)
    return done.returncode, done.stdout + done.stderr


GOOD = {"setup": [LOGIN], "steps": [LOGIN, WRITE]}
code, text = run(GOOD)
check(code == 0 and json.loads(text)["verdict"] == "PASS", "a sound service passes", text)
for fault, sign in (("errors", "HTTP 500"), ("dropped", "RemoteDisconnected"), ("starved", "starved")):
    code, text = run(GOOD, fault=fault)
    check(code == 1 and sign in text and '"step 2 (POST)"' in text, f"found: {fault}", text)
code, text = run(GOOD, fault="setup")
check(code == 1 and '"setup 1 (POST)"' in text and "HTTP 500" in text, "a fault that already shows in setup is a failure, not 'not run'", text)
check(sum(json.loads(text)["steps"][0]["failures"].values()) <= 4, "a failed setup stops after its first four clients", text)
for fault, status, advice in (("limited", "HTTP 429", "raise it in the test configuration"), ("conflict", "HTTP 409", "each request has its own data")):
    code, text = run(GOOD, fault=fault)
    failed = [s for s in json.loads(text)["steps"] if s["failures"]]
    check(code == 1 and [s["step"] for s in failed] == ["step 2 (POST)"] and status in failed[0]["failures"] and advice in failed[0]["how_to_fix"][status],
          f"{status}: a failure that names the step, the status and the way to correct the scenario", text)
for fault, sign in (("redirect", "HTTP 302"), ("one starved", "starved"), ("drip", "TimeoutError")):
    code, text = run(GOOD, fault=fault)
    check(code == 1 and sign in text, f"found: {fault}", text)
code, text = run({"setup": [LOGIN], "steps": [{"method": "POST", "path": "/by-cookie"}]})
check(code == 0, "a session cookie is kept", text)
code, text = run({"setup": [{**LOGIN, "save": {"token": "data.0.token"}}], "steps": [WRITE]})
check(code == 0, "a nested value can be saved", text)
code, text = run(GOOD, fault="cut 429")
check(code == 1 and "HTTP 429" in text and "how_to_fix" in text, "an interrupted reply keeps its status and its advice", text)
code, text = run(GOOD, fault="redirect")
check("redirect to the login page" in text, "a redirect comes with advice", text)
ONCE = [{**WRITE, "path": "/create", "save": {"id": "token"}}, {"method": "DELETE", "path": "/once"}]
code, text = run({"setup": [LOGIN], "steps": [ONCE]})
check(code == 0 and '"step 1 (POST, DELETE)"' in text, "a list of steps is repeated as a unit, so a delete always has something to delete", text)
code, text = run({"setup": [LOGIN], "steps": [ONCE[1]]})
check(code == 1 and "HTTP 404" in text and "put it in a list" in text, "the same delete alone fails, with advice", text)
code, text = run({"steps": [{**LOGIN, "method": {"Authorization": "made-up"}}]})
check(code == 2 and "made-up" not in text, "a malformed method is refused and not printed", text)
code, text = run({"steps": [WRITE]})
check(code == 1 and "HTTP 401" in text, "a service that rejects every client does not pass", text)
code, text = run({"steps": [{**LOGIN, "save": {"x": "absent"}}]})
check(code == 1 and "check the name in save" in text, "a broken reply is a failure, with advice", text)
code, text = run({"setup": [LOGIN], "steps": [WRITE, {**LOGIN, "headers": {"X": "a\nb"}}]}, fault="errors")
check(code == 1 and "HTTP 500" in text and "ValueError" in text, "a later problem does not hide a failure that was found", text)
code, text = run({"setup": [LOGIN], "steps": [{**LOGIN, "path": "/login?code=made-up", "headers": {"Authorization": "Bearer made-up\nvalue"}}]})
check(code == 1 and "made-up" not in text, "the result holds no path and no header", text)
for name, scenario, url in (("no steps", {"steps": []}, None), ("a step without a path", {"steps": [WRITE, {}]}, None),
                            ("a header that is no text", {"steps": [{**LOGIN, "headers": {"X": 5}}]}, None),
                            ("accepting a status is not possible", {"steps": [{**LOGIN, "expect": [429]}]}, None),
                            ("nothing listens", GOOD, "http://127.0.0.1:9"), ("another host", GOOD, "http://example.com")):
    code, text = run(scenario, url) if url else run(scenario)
    check(code == 2 and json.loads(text)["verdict"] == "NOT_RUN", f"not run, never a pass: {name}", text)


def prose(path):
    with open(os.path.join(ROOT, path), encoding="utf-8") as fh:
        return " ".join(fh.read().split())


conductor = prose("agents/conductor.md")
for words in ("One rule: launch `conductor-performance` when a requirement in the tracker or the PRD states a performance target",
              "or when you are not sure", "One of the two always runs", "or when the scenario format cannot express an endpoint, launch `conductor-performance` instead",
              "one dispatch per TODO spec.", '"outcome": "skipped", "reason": "not reached"}`', "Update that entry, never add a second one",
              'with a `reason` other than "not reached"', "which has no step 13a, a stated target or the operator's request still launches",
              "goes into a list with the request that creates its data", "with more than 10 endpoints", "before you act on it", "The state entry after every run",
              "**Every report that ends a run has this line, in both run modes,**"):
    check(words in conductor, f"conductor.md: {words}")
check("When it names a handoff file, write that file before you finish" in prose("agents/conductor-builder.md"), "conductor-builder.md: the handoff file")
command = prose("commands/conduct.md")
check("### Context cap notice (`new` and `resume`)" in command and "run `claude --autocompact 150k`, then" in command and
      "carry on without waiting" in command, "conduct.md tells the operator at the start how to get a context cap")
check('is a placeholder, not a skipped step' in command, "conduct.md: a resume does not take the first entry for a skipped step")
check("curl -sf --max-time 5 --retry 60" in command and 'grep -qx "exit 0"' in command, "conduct.md: both waits end, and tell success from failure")
check('"concurrency check" entry in `completed_tasks` with `outcome` `skipped`' in command, "conduct.md creates the state with the check as not run")
with open(os.path.join(ROOT, "schemas", "conductor-state.schema.json"), encoding="utf-8") as fh:
    task = json.load(fh)["properties"]["completed_tasks"]["items"]
check("reason" in task["properties"] and "reason" not in task["required"], "the state schema has a reason, and older entries without one stay valid")
agents = glob.glob(os.path.join(ROOT, "agents", "*.md"))
missing = [os.path.basename(p) for p in agents if not re.search(r"(?m)\A---\n(?:(?!---\n).*\n)*?autoCompactWindow: 150000\n", open(p, encoding="utf-8").read())]
check(agents and not missing, "every agent sets autoCompactWindow: 150000", missing)

print(f"\n{sum(results)} passed, {len(results) - sum(results)} failed")
sys.exit(0 if all(results) else 1)
