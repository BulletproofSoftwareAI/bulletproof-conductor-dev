#!/usr/bin/env python3
"""scope-guard.py: size the performance work and the builder chunks (MC-6, MC-2).

  decide [--tracker BRD-tracker.json] [--prd FILE]
        Print one line of JSON: {"mode": "full" | "concurrency-check", "targets": [...], ...}.
        "full" when a requirement states a performance target (load, latency, throughput,
        concurrency, percentiles, web vitals, bundle size, a time limit on an operation, or any
        requirement recorded with category "performance"). A limit on start-up, readiness or a
        health endpoint, an expiry or a lockout is not a performance target. In doubt: "full".
        Without --prd, the tracker's brd_source is read too when it lies inside the project.
        Exit 0; 2 when neither a tracker nor a PRD can be read (run the full phase then).
  hook  Claude Code hook (PreToolUse on Agent|Task, SubagentStop). Always exits 0.
        - conductor-performance: denied when `decide` says "concurrency-check", unless the state
          records performance_scope {"mode": "full", "source": "operator"}. The short test
          (scripts/concurrency-check.py) replaces it; the check is never dropped.
        - conductor-builder that writes code: needs `SPECS:` with at most 2 spec files (or "none"
          for a fix) and `HANDOFF: <file>`; it may not finish before that file exists.

Only the Python standard library is used.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys

MAX_SPECS = 2
MAX_BYTES = 4 * 1024 * 1024
STRONG = re.compile(
    r"\bp(?:50|75|90|95|99)(?:\.\d+)?\b|\bpercentile|\b(?:rps|qps|tps|iops)\b|\bthroughput\b|\blatenc(?:y|ies)\b"
    r"|\bresponse[- ]times?\b|\b(?:requests?|transactions?|messages?|events?|queries|jobs|rows|records|uploads?)\s*"
    r"(?:per|/|each|every|a)\s*(?:second|sec|s|minute|min|hour)\b"
    r"|\b(?:concurrent|simultaneous|parallel)(?:ly)?\s+(?:\w+\s+)?(?:users?|clients?|requests?|connections?|sessions?|"
    r"writers?|readers?|uploads?|logins?|visitors?|customers?)\b"
    r"|\b[\d,.]+\s*k?\s*(?:\w+\s+)?(?:users?|clients?|visitors?|customers?|connections?)\s+(?:at\s+once|at\s+the\s+same\s+time|"
    r"concurrently|simultaneously|in\s+parallel)\b"
    r"|\b(?:load|stress|soak|spike|performance|scalability|capacity)[- ]test|\bperformance\s+(?:target|budget|goal|requirement)"
    r"|\blighthouse\b|\bcore web vitals\b|\b(?:LCP|INP|CLS|TTFB|FID|TTI)\b|\bbundle size\b|\bSL[AO]s?\b|\bapdex\b"
    r"|\b(?:memory|cpu|ram)\s+(?:usage|use|footprint|consumption|budget|limit)\b|\bscal(?:e|es|able)\s+to\b"
    r"|\b\d[\d.,]*\s*(?:ms|msec|milliseconds?)\b", re.I)
TIMED = re.compile(r"\b(?:within|under|below|less than|at most|no more than|faster than|in|max(?:imum)?(?: of)?)\s+"
                   r"(?:\w+\s+)?[\d.,]+\s*(?:s|secs?|seconds?)\b|[<≤]=?\s*[\d.,]+\s*(?:s|secs?|seconds?)\b", re.I)
NOT_LOAD = re.compile(r"\bhealth\w*|\bready\b|\breadiness\b|\bstart(?:s|ed|ing|up|-up)?\b|\bboots?\b|\bshut ?down\b|\bexpir\w*|"
                      r"\block(?:ed|out|s)?\b|\bunlock\w*|\btime-?out\b|\brate[- ]limit|\bretry\b|\bttl\b", re.I)
NEGATED = re.compile(r"\b(?:no|without|not? (?:a|an|any)|not required|out of scope)\b[^.;|]{0,60}?"
                     r"\b(?:performance|latency|throughput|load|response[- ]time|scalab)", re.I)


def target_in(text, category=""):
    """Why this requirement states a performance target, or None."""
    text = " ".join(str(text).split())
    if NEGATED.search(text) and not re.search(r"\d+\s*(?:ms|rps|qps|tps)\b", text, re.I):
        return None
    strong = STRONG.search(text)
    if strong:
        return strong.group(0)
    if NOT_LOAD.search(text):
        return None
    if category.strip().lower() == "performance":
        return "category performance"
    timed = TIMED.search(text)
    return timed.group(0) if timed else None


def read_text(path):
    with open(path, encoding="utf-8", errors="replace") as fh:
        return fh.read(MAX_BYTES)


def inside(root, path):
    root, full = os.path.realpath(root), os.path.realpath(os.path.join(root, path))
    return full if os.path.commonpath([root, full]) == root and os.path.isfile(full) else None


def decide(tracker_path, prd_path=None):
    """The decision, or None when there is nothing to read."""
    targets, read = [], []
    tracker = None
    if tracker_path and os.path.isfile(tracker_path):
        try:
            tracker = json.loads(read_text(tracker_path))
        except ValueError:
            tracker = None
    if isinstance(tracker, dict) and isinstance(tracker.get("requirements"), list):
        read.append("tracker")
        for item in tracker["requirements"]:
            if not isinstance(item, dict):
                continue
            text = " ".join(str(item[k]) for k in ("title", "description", "text", "acceptance_criteria", "metric", "target")
                            if item.get(k))
            why = target_in(text, str(item.get("category") or item.get("type") or ""))
            if why:
                targets.append({"id": str(item.get("id", "?")), "because": why})
        source = tracker.get("brd_source")
        if not prd_path and isinstance(source, str):
            prd_path = inside(os.path.dirname(os.path.abspath(tracker_path)), source)
    if prd_path and os.path.isfile(prd_path):
        read.append("prd")
        # Paragraph by paragraph: a limit and the thing it limits are often on two lines.
        text, line = read_text(prd_path), 1
        for block in re.split(r"(\n\s*\n|\n(?=\s*(?:[-*|#]|\d+\.)\s*))", text):
            why = target_in(block) if block.strip() and not block.lstrip().startswith("#") else None
            if why:
                targets.append({"id": f"{os.path.basename(prd_path)}:{line}", "because": why})
            line += block.count("\n")
    if not read:
        return None
    return {"mode": "full" if targets else "concurrency-check", "source": "requirements", "read": read,
            "targets": targets[:20]}


# -- hook ------------------------------------------------------------------------------------

def upward(cwd, name):
    here = os.path.abspath(cwd or ".")
    while True:
        path = os.path.join(here, name)
        if os.path.isfile(path):
            return path
        if os.path.dirname(here) == here:
            return None
        here = os.path.dirname(here)


def deny(reason):
    return {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                   "permissionDecisionReason": reason}}


def check_performance(event):
    state_path = upward(event.get("cwd"), "conductor-state.json")
    if state_path:
        try:
            scope = json.loads(read_text(state_path)).get("performance_scope")
        except (ValueError, AttributeError):
            scope = None
        if isinstance(scope, dict) and scope.get("mode") == "full" and scope.get("source") == "operator":
            return None
    decision = decide(upward(event.get("cwd"), "BRD-tracker.json"))
    if not decision or decision["mode"] == "full":
        return None
    return deny("PERFORMANCE SCOPE: no requirement states a performance target, so the full performance phase does not "
                "run. Do not skip the check: run scripts/concurrency-check.py of the conductor-dev plugin yourself (step "
                "13a in agents/conductor.md) and record the result in performance_scope. A failure is a HIGH finding for "
                "the builder; then run the same check again. Only an operator's request makes the scope full.")


def field(prompt, name):
    m = re.search(rf"(?m)^[ \t>*-]*{name}:[ \t]*(\S.*?)[ \t]*$", prompt)
    return m.group(1).strip("`* ") if m else None


def check_builder(prompt):
    if re.search(r"(?mi)^[ \t]*MODE:\s*`?plan-only", prompt):
        return None
    form = ("Start the prompt with these lines, then dispatch one builder per chunk:\n"
            "SPECS: TODO/05-example.md, TODO/06-example.md   (at most 2; `none` for a fix of listed findings)\n"
            "HANDOFF: docs/handoffs/05-06.md                 (the builder writes it, the next one reads it)")
    specs, handoff = field(prompt, "SPECS"), field(prompt, "HANDOFF")
    if not specs or not handoff:
        return deny(f"SMALL CHUNKS: a builder dispatch that writes code names its specs and its handoff file. {form}")
    count = 0 if specs.lower().startswith("none") else len([s for s in re.split(r"[,\s]+", specs) if re.search(r"\.md\W*$", s)])
    if count > MAX_SPECS or re.search(r"\.\.|\*", specs) or (count == 0 and not specs.lower().startswith("none")):
        return deny(f"SMALL CHUNKS: list each spec file by name, at most {MAX_SPECS} for one builder. {form}")
    if os.path.isabs(handoff) or ".." in handoff.split("/") or not handoff.endswith(".md"):
        return deny(f"SMALL CHUNKS: HANDOFF must be a .md path inside the project. {form}")
    return None


def first_prompt(path):
    """The dispatch prompt: the first user message of the subagent's transcript."""
    with open(path, encoding="utf-8", errors="replace") as fh:
        for line in fh:
            try:
                entry = json.loads(line)
            except ValueError:
                continue
            if entry.get("type") != "user" or not isinstance(entry.get("message"), dict):
                continue
            content = entry["message"].get("content")
            if isinstance(content, list):
                content = "\n".join(str(c.get("text", "")) for c in content if isinstance(c, dict))
            return str(content)
    return ""


def check_handoff(event):
    if event.get("stop_hook_active") or not event.get("agent_transcript_path"):
        return None
    handoff = field(first_prompt(event["agent_transcript_path"]), "HANDOFF")
    if not handoff or os.path.isabs(handoff):
        return None
    tracker = upward(event.get("cwd"), "conductor-state.json") or upward(event.get("cwd"), "BRD-tracker.json")
    roots = {os.path.abspath(event.get("cwd") or "."), os.path.dirname(tracker) if tracker else os.path.abspath(".")}
    if any(os.path.isfile(os.path.join(r, handoff)) and os.path.getsize(os.path.join(r, handoff)) for r in roots):
        return None
    return {"decision": "block", "reason": f"Write the handoff file {handoff} before you finish: what is done, files "
            "changed, checks run and their result, checks not run, decisions, what remains. Commit it with your work."}


def hook(event):
    kind = str(event.get("agent_type") or "")
    if event.get("hook_event_name") == "SubagentStop":
        return check_handoff(event) if kind == "conductor-dev:conductor-builder" else None
    given = event.get("tool_input")
    if event.get("tool_name") not in ("Agent", "Task") or not isinstance(given, dict):
        return None
    kind = str(given.get("subagent_type") or "")
    if kind == "conductor-dev:conductor-performance":
        return check_performance(event)
    if kind == "conductor-dev:conductor-builder" and upward(event.get("cwd"), "conductor-state.json"):
        return check_builder(str(given.get("prompt") or ""))
    return None


def main(argv=None):
    parser = argparse.ArgumentParser(description="Size the performance work and the builder chunks.")
    sub = parser.add_subparsers(dest="command", required=True)
    one = sub.add_parser("decide")
    one.add_argument("--tracker", default="BRD-tracker.json")
    one.add_argument("--prd")
    sub.add_parser("hook")
    args = parser.parse_args(argv)
    if args.command == "decide":
        decision = decide(args.tracker, args.prd)
        if decision is None:
            print("scope-guard: no readable tracker or PRD: run the full performance phase", file=sys.stderr)
            return 2
        print(json.dumps(decision))
        return 0
    try:
        event = json.load(sys.stdin)
        decision = hook(event) if isinstance(event, dict) else None
    except Exception as exc:  # fail open, and say so
        print(f"scope-guard: not checked: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 0
    if decision:
        print(json.dumps(decision))
    return 0


if __name__ == "__main__":
    sys.exit(main())
