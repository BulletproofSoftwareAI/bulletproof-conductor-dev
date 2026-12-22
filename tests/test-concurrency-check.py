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
    fault, active, lock = "none", 0, threading.Lock()

    def log_message(self, *args):
        pass

    def do_POST(self):
        sent = self.rfile.read(int(self.headers.get("Content-Length", 0)))
        with App.lock:
            App.active += 1
            crowd = App.active
        status = (200 if b"c0-" in sent else 429) if self.path == "/limited" else 200 if self.path == "/login" or self.headers.get("Authorization") == "Bearer t1" else 401
        if status == 200 and self.path == "/items":
            if App.fault == "errors" and crowd > 5:
                status = 500
            elif App.fault == "starved" and random.random() < 0.05:
                time.sleep(0.6)
            elif App.fault == "dropped" and crowd > 5:
                status = None
        time.sleep(0.002)
        with App.lock:
            App.active -= 1
        if status is None:
            self.close_connection = True
            return
        body = b'{"token": "t1"}'
        self.send_response(status)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class Server(http.server.ThreadingHTTPServer):
    request_queue_size = 256
    daemon_threads = True

    def handle_error(self, request, client_address):
        """A client that hangs up is part of the test."""


server = Server(("127.0.0.1", 0), App)
threading.Thread(target=server.serve_forever, daemon=True).start()
tmp = tempfile.TemporaryDirectory()
OUT = os.path.join(tmp.name, "out.json")
LOGIN = {"method": "POST", "path": "/login", "json": {"email": "c{client}-{run}@example.com"}, "save": {"token": "token"}}
WRITE = {"method": "POST", "path": "/items", "headers": {"Authorization": "Bearer {token}"}, "json": {"n": "{n}"}}


def run(scenario, url=f"http://127.0.0.1:{server.server_port}", fault="none"):
    App.fault = fault
    path = os.path.join(tmp.name, "scenario.json")
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(scenario, fh)
    done = subprocess.run([sys.executable, os.path.join(ROOT, "scripts", "concurrency-check.py"), "--base-url", url, "--scenario", path,
                           "--out", OUT, "--clients", "20", "--seconds", "1.5"], text=True, capture_output=True)
    return done.returncode, done.stdout + done.stderr


GOOD = {"setup": [LOGIN], "steps": [LOGIN, WRITE]}
code, text = run(GOOD)
check(code == 0 and '"PASS"' in text, "a sound service passes", text)
for fault, sign in (("errors", "HTTP 500"), ("dropped", "RemoteDisconnected"), ("starved", "starved")):
    code, text = run(GOOD, fault=fault)
    check(code == 1 and sign in text, f"found: {fault}", text)
code, text = run({"steps": [WRITE]})
check(code == 1 and "HTTP 401" in text, "a service that rejects every client does not pass", text)
for name, scenario, url in (("setup fails", {"setup": [WRITE], "steps": [WRITE]}, None), ("no steps", {"steps": []}, None), ("a step without a path", {"steps": [WRITE, {}]}, None),
                            ("nothing listens", GOOD, "http://127.0.0.1:9"), ("another host", GOOD, "http://example.com")):
    with open(OUT, "w", encoding="utf-8") as fh:
        fh.write('{"verdict": "PASS"}')
    code, text = run(scenario, url) if url else run(scenario)
    with open(OUT, encoding="utf-8") as fh:
        check(code == 2 and '"NOT_RUN"' in fh.read(), f"not run, never a pass, and the old result is replaced: {name}", text)


code, text = run({"steps": [{**LOGIN, "path": "/limited", "expect": [200, 429], "save": {}}]})
check(code == 2 and "mostly rate limited" in text, "a step where one client is served and the others meet the rate limit is not a pass", text)
code, text = run({"setup": [LOGIN], "steps": [WRITE, {**LOGIN, "headers": {"X": "a\nb"}}]}, fault="errors")
check(code == 1 and "HTTP 500" in text and "ValueError" in text, "a later problem does not hide a failure that was found", text)
code, text = run({"steps": [{**LOGIN, "save": {"x": "absent"}}]})
check(code == 1 and "reply without the value to save" in text, "a broken reply is a failure of the service", text)
good_out, OUT = OUT, os.path.join(tmp.name, "absent", "out.json")
code, text = run(GOOD)
OUT = good_out
check(code == 2 and "Traceback" not in text, "a result that cannot be written is not a finding and not a pass", text)
code, text = run({"steps": [{**LOGIN, "headers": {"Authorization": "Bearer made-up\nvalue"}}]})
check(code == 2 and "ValueError" in text and "made-up" not in text, "an error does not print a header", text)


def prose(path):
    with open(os.path.join(ROOT, path), encoding="utf-8") as fh:
        return " ".join(fh.read().split())


conductor = prose("agents/conductor.md")
for words in ("One rule: launch `conductor-performance` when a requirement in the tracker or the PRD states a performance target",
              "or when you are not sure", "One of the two always runs", "Exit 2 means it did not run, which is not a pass", "launch `conductor-performance` instead",
              "one dispatch per TODO spec.",
              "`skipped` when it did not run for any reason", "the answer is `not run`: add the entry with `outcome` `skipped`"):
    check(words in conductor, f"conductor.md: {words}")
check("When it names a handoff file, write that file before you finish" in prose("agents/conductor-builder.md"), "conductor-builder.md: the handoff file")
command = prose("commands/conduct.md")
check("### Context cap notice (`new` and `resume`)" in command and "run `claude --autocompact 150k`, then" in command and
      "carry on without waiting" in command, "conduct.md tells the operator at the start how to get a context cap")
agents = glob.glob(os.path.join(ROOT, "agents", "*.md"))
missing = [os.path.basename(p) for p in agents if not re.search(r"(?m)\A---\n(?:(?!---\n).*\n)*?autoCompactWindow: 150000\n", open(p, encoding="utf-8").read())]
check(agents and not missing, "every agent sets autoCompactWindow: 150000", missing)

print(f"\n{sum(results)} passed, {len(results) - sum(results)} failed")
sys.exit(0 if all(results) else 1)
