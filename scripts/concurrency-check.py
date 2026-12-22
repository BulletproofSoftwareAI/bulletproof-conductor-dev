#!/usr/bin/env python3
"""concurrency-check.py: one short concurrency test against a local server (MC-6).

The conductor runs this when the requirements state no performance target
(`scripts/scope-guard.py decide` prints mode "concurrency-check"). It is not a load test and
sets no speed target: it asks one question, "does the service return errors when many clients
use it at once?" It hits every step on its own first (a burst), then all steps mixed: writers that
starve each other show up when one writing endpoint is hit alone and hide in a mixed load.

Usage
  concurrency-check.py --base-url http://127.0.0.1:8080 --scenario scenario.json [options]
    --clients N      concurrent clients (default 50)
    --seconds S      length of one burst and of the mixed load (default 20)
    --rounds R       how often the whole set runs, each part with new connections (default 1)
    --timeout S      per-request timeout (default 15)
    --out FILE       also write the JSON result there; a run that did not happen writes NOT_RUN there,
                     so an older PASS never stands in for it
    --allow-remote   allow a host other than loopback (only a test system you own)

Scenario file (JSON)
  {"setup": [step, ...],     run once per client before the clock starts (register, log in)
   "steps": [step, ...]}     each gets its own burst, then all run in order as the mixed load
  step = {"method": "POST", "path": "/api/login", "json": {...} | "body": "text",
          "headers": {...}, "expect": [200], "save": {"token": "token"}, "burst": true}
  "{client}", "{n}" and "{run}" in path, header, body and JSON strings become the client number, a
  counter, and an id that is new on every invocation. "save" copies a top-level key of the JSON reply
  into a variable, so {"Authorization": "Bearer {token}"} works in later steps. Set "burst": false
  on a step that cannot repeat alone (a delete of the id the step before it created). Cover the
  paths that write and the paths that authenticate, not only a health endpoint.

A request fails the check on a status outside "expect" (without "expect": outside 200-299), on
every 5xx, a connection error, a truncated reply, a reply that is not complete within --timeout, or one over 64 MB. Leave
endless streams out of the scenario and say so in the report. A burst also fails when clients are
starved, because the next one may hit a lock timeout: one request over 3 s and over 50 times the
median ("stalled"), or 1% of them over 0.1 s and over 50 times the median ("starved"). Other latency
is reported and never fails the check. Exit codes: 0 no failures, 1 failures, 2 usage, scenario or setup
error (the check did not run, so it is not a pass). Only the Python standard library is used.
"""

from __future__ import annotations

import argparse
import collections
import hashlib
import http.client
import json
import os
import re
import selectors
import socket
import ssl
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
import uuid

STALL_SECONDS, STALL_RATIO = 3.0, 50   # one request this slow, and this many times the median
STARVED_SECONDS = 0.1                  # 1% of the requests this slow, and that many times the median
MAX_REPLY = 64 * 1024 * 1024
# A dropped connection is a finding and is never retried. So a connection is renewed before the
# usual server limits (100 requests or a few idle seconds) would end it.
MAX_REUSE, MAX_IDLE = 50, 1.0
LOOPBACK = {"localhost", "127.0.0.1", "::1"}
VAR = re.compile(r"\{([A-Za-z_][A-Za-z0-9_]*)\}")


class ScenarioError(Exception):
    pass


def fill(value, variables):
    if isinstance(value, str):
        return VAR.sub(lambda m: str(variables.get(m.group(1), m.group(0))), value)
    if isinstance(value, list):
        return [fill(v, variables) for v in value]
    if isinstance(value, dict):
        return {k: fill(v, variables) for k, v in value.items()}
    return value


def load_scenario(path):
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError) as exc:
        raise ScenarioError(f"cannot read the scenario: {exc}") from exc
    if not isinstance(data, dict) or not isinstance(data.get("steps"), list) or not data["steps"]:
        raise ScenarioError('the scenario needs a non-empty "steps" list')
    if not isinstance(data.get("setup", []), list):
        raise ScenarioError('"setup" must be a list')
    for step in data.get("setup", []) + data["steps"]:
        if not isinstance(step, dict) or not str(step.get("path", "")).startswith("/"):
            raise ScenarioError('every step needs a "path" that starts with "/"')
        expect = step.get("expect", [])
        if not isinstance(expect, list) or not all(type(s) is int for s in expect):
            raise ScenarioError('"expect" must be a list of status numbers')
        if type(step.get("burst", True)) is not bool:
            raise ScenarioError('"burst" must be true or false')
        if not isinstance(step.get("save", {}), dict) or not isinstance(step.get("headers", {}), dict):
            raise ScenarioError('"save" and "headers" must be objects')
    return data


class Client:
    def __init__(self, url, timeout, variables):
        self.url, self.timeout, self.variables = url, timeout, variables
        self.conn = self.sock = self.deadline = None
        self.used, self.last = 0, 0.0

    def stale(self):
        """True when the kept connection must not carry another request."""
        if self.conn.sock is None or self.used >= MAX_REUSE or time.monotonic() - self.last > MAX_IDLE:
            return True
        with selectors.DefaultSelector() as ready:  # readable while idle: the server closed it
            ready.register(self.conn.sock, selectors.EVENT_READ)
            return bool(ready.select(0))

    def cut_off(self, now):
        """End a request that is past its deadline, whatever the server still sends."""
        deadline, sock = self.deadline, self.sock
        if deadline is not None and now > deadline and sock is not None:
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass  # already closed

    def close(self):
        if self.conn is not None:
            self.conn.close()
            self.conn = None

    def _connect(self):
        if self.url.scheme == "https":
            return http.client.HTTPSConnection(self.url.hostname, self.url.port, timeout=self.timeout,
                                               context=ssl.create_default_context())
        return http.client.HTTPConnection(self.url.hostname, self.url.port, timeout=self.timeout)

    def send(self, step):
        """(status or None, error text or None, seconds). Never raises for a network fault."""
        self.variables["n"] = self.variables.get("n", 0) + 1
        headers = {k: str(v) for k, v in fill(step.get("headers", {}), self.variables).items()}
        body = None
        if "json" in step:
            body = json.dumps(fill(step["json"], self.variables)).encode()
            headers.setdefault("Content-Type", "application/json")
        elif "body" in step:
            body = str(fill(step["body"], self.variables)).encode()
        path = self.url.path.rstrip("/") + fill(step["path"], self.variables)
        started = time.monotonic()
        try:
            if self.conn is not None and self.stale():
                self.close()
            if self.conn is None:
                self.conn, self.used = self._connect(), 0
                self.conn.connect()
            self.sock, self.deadline = self.conn.sock, started + self.timeout
            self.used += 1
            self.conn.request(str(step.get("method", "GET")).upper(), path, body, headers)
            reply = self.conn.getresponse()
            payload = bytearray()
            while chunk := reply.read1(65536):  # a reply that trickles must not outlast the timeout
                payload += chunk
                if time.monotonic() - started > self.timeout or len(payload) > MAX_REPLY:
                    self.close()
                    return None, "ReplyTooLong", time.monotonic() - started
            if time.monotonic() - started >= self.timeout:  # cut off: an end inside the headers looks like a reply
                self.close()
                return None, "TooSlow", time.monotonic() - started
            if reply.length:  # what Content-Length promised and never came
                self.close()
                return None, "TruncatedReply", time.monotonic() - started
            if reply.will_close:
                self.close()
            self.last = time.monotonic()
        except (OSError, http.client.HTTPException, ValueError) as exc:
            self.close()
            late = time.monotonic() - started >= self.timeout
            return None, "TooSlow" if late else type(exc).__name__, time.monotonic() - started
        finally:
            self.deadline = None
        if step.get("save") and 200 <= reply.status < 300:
            try:
                answer = json.loads(payload)
                self.variables.update({var: answer[key] for var, key in step["save"].items()})
            except (ValueError, KeyError, TypeError):
                return reply.status, "SaveFailed", time.monotonic() - started
        return reply.status, None, time.monotonic() - started


def failure(step, status, error):
    if error:
        return error
    if status >= 500 or ((status not in step["expect"]) if step.get("expect") else not 200 <= status < 300):
        return f"HTTP {status}"
    return None


def label(step):
    return f"{str(step.get('method', 'GET')).upper()} {step['path']}"


def run(args, scenario, url):
    run_id = uuid.uuid4().hex[:12]
    clients = [Client(url, args.timeout, {"client": i, "run": run_id}) for i in range(args.clients)]
    problems = []

    def set_up(client):
        for step in scenario.get("setup", []):
            status, error, _ = client.send(step)
            bad = failure(step, status, error)
            if bad:
                problems.append(f"{label(step)}: {bad}")
                return

    # Setup is not the test: a few clients at a time, so a fault here means a wrong scenario.
    for i in range(0, len(clients), 4):
        in_threads(set_up, clients[i:i + 4])
    if problems:
        raise ScenarioError(f"setup failed for {len(problems)} client(s), first: {problems[0]}")

    parts = [(f"burst {label(step)}", [step]) for step in scenario["steps"] if step.get("burst", True)]
    if len(scenario["steps"]) > 1 or not parts:
        parts.append(("mixed", scenario["steps"]))
    failures, results = collections.Counter(), []
    for _ in range(args.rounds):
        for name, steps in parts:
            results.append(load(clients, name, steps, args.seconds, failures))
    for client in clients:
        client.close()
    bad = sum(r["failures"] for r in results)
    return {"check": "concurrency", "verdict": "FAIL" if bad else "PASS", "clients": args.clients,
            "seconds_per_part": args.seconds, "parts": results, "requests": sum(r["requests"] for r in results),
            "failures": bad, "failures_by_kind": dict(failures.most_common(20))}


def in_threads(work, clients):
    """Run work(client) for every client at once. A crash in one of them ends the check."""
    crashes = []

    def guarded(client):
        try:
            work(client)
        except Exception as exc:
            crashes.append(f"{type(exc).__name__}: {exc}")

    threads = [threading.Thread(target=guarded, args=(c,)) for c in clients]
    started = []
    for t in threads:
        try:
            t.start()
            started.append(t)
        except RuntimeError as exc:
            crashes.append(f"cannot start a client: {exc}")
    while any(t.is_alive() for t in started):
        for client in clients:
            client.cut_off(time.monotonic())
        next(t for t in reversed(started) if t.is_alive() or t is started[0]).join(0.2)
    if crashes:
        raise ScenarioError(f"{len(crashes)} client(s) crashed, first: {crashes[0]}")


def load(clients, name, steps, seconds, failures):
    """Every client repeats the steps for the given time. Returns one row of the result."""
    lock, barrier = threading.Lock(), threading.Barrier(len(clients))
    counts, latencies = collections.Counter(), []

    def work(client):
        client.close()
        bad, times = collections.Counter(), []
        barrier.wait(timeout=60)
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            for step in steps:
                status, error, took = client.send(step)
                times.append(took)
                why = failure(step, status, error)
                if why:
                    bad[f"{label(step)}: {why}"] += 1
        with lock:
            counts.update(bad)
            latencies.extend(times)

    in_threads(work, clients)
    if not latencies:
        raise ScenarioError(f"{name} sent no request, so the check proves nothing")
    latencies.sort()

    def pct(p):
        return round(latencies[min(len(latencies) - 1, int(len(latencies) * p))] * 1000, 1)

    if name != "mixed":
        limit = max(STALL_SECONDS, STALL_RATIO * latencies[len(latencies) // 2])
        stalled = sum(1 for t in latencies if t > limit)
        limit = max(STARVED_SECONDS, STALL_RATIO * latencies[len(latencies) // 2])
        starved = sum(1 for t in latencies if t > limit)
        if stalled:
            counts[f"{label(steps[0])}: stalled over {STALL_SECONDS} s and {STALL_RATIO} times the median"] += stalled
        elif starved > len(latencies) / 100:
            counts[f"{label(steps[0])}: starved, 1% waited over {STALL_RATIO} times the median"] += starved
    failures.update(counts)
    return {"part": name, "requests": len(latencies), "failures": sum(counts.values()),
            "latency_ms": {"p50": pct(0.5), "p99": pct(0.99), "max": pct(1.0)}}


def commit_here():
    done = subprocess.run(["git", "rev-parse", "HEAD"], capture_output=True, text=True, check=False)
    return done.stdout.strip() if done.returncode == 0 else None


def save(path, result):
    """Replace the evidence file in one step; a symlink there is replaced, never followed."""
    folder = os.path.realpath(os.path.dirname(os.path.abspath(path)))
    if not os.path.isabs(path) and os.path.commonpath([folder, os.path.realpath(".")]) != os.path.realpath("."):
        raise ScenarioError(f"--out {path} leads out of the project")
    path = os.path.join(folder, os.path.basename(path))
    handle, temporary = tempfile.mkstemp(dir=folder, prefix=".concurrency-")
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as fh:
            fh.write(json.dumps(result, indent=2) + "\n")
        os.chmod(temporary, 0o644)
        os.replace(temporary, path)
    except OSError:
        os.unlink(temporary)
        raise


def main(argv=None):
    parser = argparse.ArgumentParser(description="One short concurrency test against a local server.")
    parser.add_argument("--base-url", required=True)
    parser.add_argument("--scenario", required=True)
    parser.add_argument("--clients", type=int, default=50)
    parser.add_argument("--seconds", type=float, default=20)
    parser.add_argument("--rounds", type=int, default=1)
    parser.add_argument("--timeout", type=float, default=15)
    parser.add_argument("--out")
    parser.add_argument("--allow-remote", action="store_true")
    args = parser.parse_args(argv)
    try:
        if not (2 <= args.clients <= 500 and 0 < args.seconds <= 120 and 1 <= args.rounds <= 10
                and 0 < args.timeout <= 120):
            raise ScenarioError("out of range: clients 2-500, seconds up to 120, rounds 1-10, timeout up to 120")
        url = urllib.parse.urlsplit(args.base_url)
        if url.scheme not in ("http", "https") or not url.hostname:
            raise ScenarioError("--base-url must be an http(s) URL")
        if url.hostname not in LOOPBACK and not args.allow_remote:
            raise ScenarioError(f"{url.hostname} is not a loopback address; --allow-remote is for a test system you own")
        scenario = load_scenario(args.scenario)
        with open(args.scenario, "rb") as fh:
            digest = hashlib.sha256(fh.read()).hexdigest()
        commit = commit_here()
        if args.out:  # a run that is killed must not leave an older PASS behind
            save(args.out, {"check": "concurrency", "verdict": "NOT_RUN", "reason": "started, not finished"})
        result = {**run(args, scenario, url), "commit": commit, "scenario": args.scenario, "scenario_sha256": digest}
        if commit_here() != commit:
            raise ScenarioError("the commit changed during the run, so the result belongs to neither")
        if args.out:
            save(args.out, result)
    except (ScenarioError, OSError, ValueError) as exc:
        print(f"concurrency-check: NOT RUN: {exc}", file=sys.stderr)
        if args.out:
            try:
                save(args.out, {"check": "concurrency", "verdict": "NOT_RUN", "reason": str(exc)})
            except (ScenarioError, OSError) as err:
                print(f"concurrency-check: cannot write {args.out}: {err}", file=sys.stderr)
        return 2
    print(json.dumps(result, indent=2))
    return 1 if result["failures"] else 0


if __name__ == "__main__":
    sys.exit(main())
