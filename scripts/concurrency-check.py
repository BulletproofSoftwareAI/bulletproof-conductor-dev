#!/usr/bin/env python3
"""concurrency-check.py: one short test. Does a local service fail when many clients use it at once?

  concurrency-check.py --base-url http://127.0.0.1:8080 --scenario FILE
                       [--clients 50] [--seconds 20] [--timeout 15]

Scenario (JSON): {"setup": [step, ...], "steps": [step, ...]}
  step = {"method": "POST", "path": "/api/login", "json": {...}, "headers": {...}, "save": {"token": "token"}}
  "setup" runs once per client (register, log in). Then all clients repeat each step on its own for
  --seconds. {client}, {n} and {run} in any string become the client number, a counter and an id of
  this run; "save" copies a key of the JSON reply into a variable for later steps. Use made-up
  accounts, never a real credential, and no endpoint that streams without end.

PASS (exit 0) only when every request of every client succeeded (status 200-399) and none starved.
NOT_RUN (exit 2) only when the scenario is unusable or the service never answered.
Anything else is FAIL (exit 1), a 409 or 429 too: the scenario must not collide with itself or meet a
rate limit. Starved: 1% of the requests take over 0.1 s and over 50 times the median, which is how
writers that block each other look before they become errors.

It is not a load test, it can miss a rare fault, and a service that is evenly slow for everyone
passes: read the times. The starvation limits were tuned on one fault in one application.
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

HINTS = {
    "HTTP 401": "check the login in the scenario: setup must save the token that this step sends",
    "HTTP 409": "the requests collide: put {client}, {n} and {run} into the values so that each request has its own data",
    "HTTP 429": "a rate limit: raise it in the test configuration (never in the product) and run again",
}


def fill(value, variables):
    if isinstance(value, str):
        return re.sub(r"\{(\w+)\}", lambda m: str(variables.get(m.group(1), m.group(0))), value)
    if isinstance(value, dict):
        return {k: fill(v, variables) for k, v in value.items()}
    return [fill(v, variables) for v in value] if isinstance(value, list) else value


class Client:
    def __init__(self, url, timeout, number):
        self.url, self.timeout, self.conn, self.used, self.answered = url, timeout, None, 0, False
        self.variables = {"client": number, "run": uuid.uuid4().hex[:8], "n": 0}

    def send(self, step):
        """What went wrong, or None. The text never holds a path, a header or a reply."""
        self.variables["n"] += 1
        try:
            step = fill(step, self.variables)
            body = json.dumps(step["json"]) if "json" in step else None
            if self.conn is None or self.used >= 50:  # before a server's own limit ends the connection
                self.close()
                self.conn = http.client.HTTPConnection(self.url.hostname, self.url.port, timeout=self.timeout)
            self.used += 1
            self.conn.request(step.get("method", "GET"), self.url.path.rstrip("/") + step["path"], body,
                              {"Content-Type": "application/json", **step.get("headers", {})})
            reply = self.conn.getresponse()
            self.answered = True
            payload = reply.read()
            if not 200 <= reply.status < 400:
                return f"HTTP {reply.status}"
            for name, key in step.get("save", {}).items():
                self.variables[name] = json.loads(payload)[key]
        except (KeyError, TypeError, json.JSONDecodeError):
            return "reply without the value to save"
        except Exception as exc:
            self.close()
            return type(exc).__name__
        return None

    def close(self):
        if self.conn:
            self.conn.close()
        self.conn, self.used = None, 0


def together(work, clients):
    threads = [threading.Thread(target=work, args=(c,)) for c in clients]
    for t in threads:
        t.start()
    for t in threads:
        t.join()


def report(name, step, failures, **more):
    hints = {f: HINTS.get(f, "if this request is wrong, correct it in the scenario") for f in failures if f.startswith("HTTP 4")}
    return {"step": f"{name} ({step.get('method', 'GET')})", "failures": dict(failures), **({"how_to_fix": hints} if hints else {}), **more}


def burst(name, clients, step, seconds):
    failures, times = collections.Counter(), []
    end = time.monotonic() + seconds

    def work(client):
        client.close()
        succeeded = False
        while time.monotonic() < end:
            started = time.monotonic()
            wrong = client.send(step)
            times.append(time.monotonic() - started)
            succeeded = succeeded or not wrong
            if wrong:
                failures[wrong] += 1
        if not succeeded:
            failures["client without any success"] += 1
    together(work, clients)
    ordered = sorted(times) or [0]
    median, p99 = ordered[len(ordered) // 2], ordered[int(len(ordered) * 0.99)]
    if p99 > max(0.1, 50 * median):
        failures["starved"] += max(1, len(times) // 100)
    return report(name, step, failures, requests=len(times),
                  ms={"p50": round(median * 1000, 1), "p99": round(p99 * 1000, 1), "max": round(ordered[-1] * 1000, 1)})


def usable(args):
    """(url, setup steps, steps); ValueError when the check cannot start."""
    url = urllib.parse.urlsplit(args.base_url)
    if url.scheme != "http" or url.hostname not in ("127.0.0.1", "localhost", "::1"):
        raise ValueError("--base-url must be http:// on this machine")
    if args.clients < 2 or not args.seconds > 0:
        raise ValueError("needs at least 2 clients and more than 0 seconds")
    with open(args.scenario, encoding="utf-8") as fh:
        scenario = json.load(fh)
    setup, steps = scenario.get("setup", []), scenario.get("steps")
    if not steps:
        raise ValueError("the scenario has no steps")
    for step in setup + steps:
        if not str(step.get("path", "")).startswith("/") or not all(isinstance(step.get(k, {}), dict) for k in ("headers", "save")) or set(step) - {"method", "path", "json", "headers", "save"}:
            raise ValueError("a step needs a path that starts with / and may have method, json, headers and save, nothing else")
    return url, setup, steps


def run(url, setup, steps, args):
    clients = [Client(url, args.timeout, i) for i in range(args.clients)]
    failed = [collections.Counter() for _ in setup]

    def set_up(client):
        for step, failures in zip(setup, failed):
            wrong = client.send(step)
            if wrong:
                failures[wrong] += 1
                return
    for i in range(0, len(clients), 4):  # not the test itself, so not all at once
        together(set_up, clients[i:i + 4])
    results = [report(f"setup {i}", step, failures) for i, (step, failures) in enumerate(zip(setup, failed), 1) if failures]
    if not results:
        results = [burst(f"step {i}", clients, step, args.seconds) for i, step in enumerate(steps, 1)]
    if not any(c.answered for c in clients):
        return {"verdict": "NOT_RUN", "reason": "the service never answered", "steps": results}
    return {"verdict": "FAIL" if any(r["failures"] for r in results) else "PASS",
            "clients": args.clients, "seconds": args.seconds, "steps": results}


def main():
    parser = argparse.ArgumentParser(description="One short concurrency test against a local service.")
    parser.add_argument("--base-url", required=True)
    parser.add_argument("--scenario", required=True)
    parser.add_argument("--clients", type=int, default=50)
    parser.add_argument("--seconds", type=float, default=20)
    parser.add_argument("--timeout", type=float, default=15)
    args = parser.parse_args()
    try:
        ready = usable(args)
    except Exception as exc:
        result = {"verdict": "NOT_RUN", "reason": f"unusable scenario or arguments: {type(exc).__name__}: {exc}"}
    else:
        result = run(*ready, args)
    print(json.dumps(result, indent=2))
    return {"PASS": 0, "FAIL": 1, "NOT_RUN": 2}[result["verdict"]]


if __name__ == "__main__":
    sys.exit(main())
