#!/usr/bin/env python3
"""concurrency-check.py: one short test. Does a local service fail when many clients use it at once?

  concurrency-check.py --base-url http://127.0.0.1:8080 --scenario FILE [--out FILE]
                       [--clients 50] [--seconds 20] [--timeout 15]

Scenario (JSON): {"setup": [step, ...], "steps": [step, ...]}
  step = {"method": "POST", "path": "/api/login", "json": {...}, "headers": {...},
          "expect": [200], "save": {"token": "token"}}
  "setup" runs once per client (register, log in). Then all clients repeat each step on its own for
  --seconds. {client}, {n} and {run} in any string become the client number, a counter and an id of
  this run; "save" copies a key of the JSON reply into a variable for later steps. A step that
  never gets a reply below 400, or gets 429 for more than half of its requests, was not tested, so it
  cannot pass.

A step fails on: a status outside "expect" (default 200-299), any 5xx, a dropped connection, a
timeout, or starvation: 1% of the requests take over 0.1 s and over 50 times the median, which is how
writers that block each other look before they become errors. A service that is evenly slow for everyone passes: read the times. Exit 0: pass. Exit 1: fail. Exit 2: the
check did not run, which is not a pass. It is not a load test, and it can miss a rare fault. The
starvation limits were tuned on one fault in one application.
"""

import argparse
import collections
import http.client
import json
import re
import sys
import threading
import time
import urllib.parse
import uuid


def fill(value, variables):
    if isinstance(value, str):
        return re.sub(r"\{(\w+)\}", lambda m: str(variables.get(m.group(1), m.group(0))), value)
    if isinstance(value, dict):
        return {k: fill(v, variables) for k, v in value.items()}
    return [fill(v, variables) for v in value] if isinstance(value, list) else value


class Client:
    def __init__(self, url, timeout, number, run):
        self.url, self.timeout, self.conn, self.used, self.served, self.limited = url, timeout, None, 0, 0, 0
        self.variables = {"client": number, "run": run, "n": 0}

    def send(self, step):
        """(what went wrong or None, seconds)"""
        self.variables["n"] += 1
        step = fill(step, self.variables)
        body = json.dumps(step["json"]) if "json" in step else None
        headers = {"Content-Type": "application/json", **step.get("headers", {})}
        started = time.monotonic()
        try:
            if self.conn is None or self.used >= 50:  # before a server's own limit ends the connection
                self.close()
                self.conn = http.client.HTTPConnection(self.url.hostname, self.url.port, timeout=self.timeout)
            self.used += 1
            self.conn.request(step.get("method", "GET"), self.url.path.rstrip("/") + step["path"], body, headers)
            reply = self.conn.getresponse()
            payload, status = reply.read(), reply.status
        except (OSError, http.client.HTTPException) as exc:
            self.close()
            return type(exc).__name__, time.monotonic() - started
        took = time.monotonic() - started
        if status >= 500 or status not in step.get("expect", range(200, 300)):
            return f"HTTP {status}", took
        self.served += status < 400
        self.limited += status == 429
        if step.get("save"):
            try:
                self.variables.update({name: json.loads(payload)[key] for name, key in step["save"].items()})
            except (ValueError, KeyError, TypeError):
                return "reply without the value to save", took
        return None, took

    def close(self):
        if self.conn:
            self.conn.close()
        self.conn, self.used = None, 0


def together(work, clients):
    """Run work(client) in one thread per client; return what they raised."""
    raised = []

    def guarded(client):
        try:
            work(client)
        except RuntimeError as exc:
            raised.append(str(exc))
        except Exception as exc:  # its text can hold a header or a token
            raised.append(type(exc).__name__)
    threads = [threading.Thread(target=guarded, args=(c,)) for c in clients]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    return raised


def burst(clients, step, seconds):
    failures, times = collections.Counter(), []
    end = time.monotonic() + seconds

    def work(client):
        client.close()
        client.served = client.limited = 0
        while time.monotonic() < end:
            wrong, took = client.send(step)
            times.append(took)
            if wrong:
                failures[wrong] += 1
    raised = together(work, clients)
    problem = raised[0] if raised else "no reply below 400" if not any(c.served for c in clients) \
        else "mostly rate limited" if 2 * sum(c.limited for c in clients) > len(times) else None
    times = sorted(times) or [0]
    median, p99 = times[len(times) // 2], times[int(len(times) * 0.99)]
    if p99 > max(0.1, 50 * median):
        failures["starved"] += max(1, len(times) // 100)
    return {"step": f"{step.get('method', 'GET')} {step['path']}", "requests": len(times), "below_400": sum(c.served for c in clients), "failures": dict(failures), "problem": problem,
            "ms": {"p50": round(median * 1000, 1), "p99": round(p99 * 1000, 1), "max": round(times[-1] * 1000, 1)}}


def run(args):
    url = urllib.parse.urlsplit(args.base_url)
    if url.scheme != "http" or url.hostname not in ("127.0.0.1", "localhost", "::1"):
        raise ValueError("--base-url must be http:// on this machine")
    with open(args.scenario, encoding="utf-8") as fh:
        scenario = json.load(fh)
    if args.clients < 2 or not scenario["steps"] or not all(s["path"] for s in scenario.get("setup", []) + scenario["steps"]):
        raise ValueError("needs at least 2 clients, one step, and a path in every step")
    clients = [Client(url, args.timeout, i, uuid.uuid4().hex[:8]) for i in range(args.clients)]

    def set_up(client):
        for step in scenario.get("setup", []):
            wrong, _ = client.send(step)
            if wrong:
                raise RuntimeError(f"setup {step['path']}: {wrong}")
    for i in range(0, len(clients), 4):  # not part of the test, so not all at once
        raised = together(set_up, clients[i:i + 4])
        if raised:
            raise RuntimeError(raised[0])
    steps = [burst(clients, step, args.seconds) for step in scenario["steps"]]
    verdict = "FAIL" if any(s["failures"] for s in steps) else "NOT_RUN" if any(s["problem"] for s in steps) else "PASS"
    return {"verdict": verdict, "clients": args.clients,
            "seconds": args.seconds, "steps": steps}


def main():
    parser = argparse.ArgumentParser(description="One short concurrency test against a local service.")
    parser.add_argument("--base-url", required=True)
    parser.add_argument("--scenario", required=True)
    parser.add_argument("--out")
    parser.add_argument("--clients", type=int, default=50)
    parser.add_argument("--seconds", type=float, default=20)
    parser.add_argument("--timeout", type=float, default=15)
    args = parser.parse_args()
    def save(result):
        text = json.dumps(result, indent=2)
        if args.out:
            with open(args.out, "w", encoding="utf-8") as fh:
                fh.write(text + "\n")
        return text
    try:
        save({"verdict": "NOT_RUN", "reason": "the check did not finish"})  # an older result must not stand
        result = run(args)
    except Exception as exc:
        result = {"verdict": "NOT_RUN", "reason": f"{type(exc).__name__}: {exc}"}
    print(json.dumps(result, indent=2))
    try:
        save(result)
    except OSError as exc:
        print(f"no result file: {exc}", file=sys.stderr)
    return {"PASS": 0, "FAIL": 1, "NOT_RUN": 2}[result["verdict"]]


if __name__ == "__main__":
    sys.exit(main())
