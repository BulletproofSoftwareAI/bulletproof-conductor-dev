#!/usr/bin/env python3
"""scope-guard.py: size the performance work and the builder chunks (MC-6, MC-2).

  decide [--tracker BRD-tracker.json] [--prd FILE]
        Print one line of JSON: {"mode": "full" | "concurrency-check", "targets": [...], ...}.
        "full" when a requirement states a performance target (load, latency, throughput,
        concurrency, percentiles, web vitals, bundle size, a time limit on an operation, or any
        requirement recorded with category "performance"). A limit on start-up, readiness or a
        health endpoint, an expiry or a lockout is not a performance target. Any other
        stated duration is one, and in doubt the answer is "full".
        Without --prd, the tracker's brd_source is read too; one that cannot be read means "full".
        Exit 0; 2 when neither a tracker nor a PRD can be read (run the full phase then).
  hook  Claude Code hook. Acts only in a session with an unfinished workflow. Always exits 0.
        - PreToolUse, conductor-performance: denied when `decide` says "concurrency-check", unless the
          state records performance_scope {"mode": "full", "source": "operator"} or the prompt names a
          security finding (`FINDING: <id> <report>`). scripts/concurrency-check.py replaces the phase.
        - PostToolUse, conductor-state.json at STANDARD or above: past phase 3 the performance step
          must be settled: a passing check with evidence for the current code, or a reason why it
          does not apply. Otherwise the write is answered with a block.
        - PreToolUse, conductor-builder that writes code: needs `SPECS:` (at most 2 spec files, or
          "none" for a fix) and `HANDOFF: docs/handoffs/<name>.md`.
        - SubagentStop and PostToolUse, conductor-builder: no end without that file, and a chunk
          that came back without it is reported as incomplete.

Only the Python standard library is used.
"""

from __future__ import annotations

import argparse
import datetime
import hashlib
import json
import os
import re
import stat
import subprocess
import sys
import tempfile

MAX_SPECS = 2
MIN_CLIENTS, MIN_SECONDS = 50, 20  # the defaults of concurrency-check.py
MAX_BYTES = 4 * 1024 * 1024
FINISHED = {"completed", "complete", "released", "failed", "cancelled", "stopped"}
NUMBER = r"(?:\d[\d,.]*|one|two|three|four|five|six|seven|eight|nine|ten|fifteen|twenty|thirty|sixty|half a)"
UNIT = r"(?:ms|msecs?|milli-?seconds?|s|secs?|seconds?|min|mins|minutes?)"
# Words that only make sense for load, speed or size.
STRONG = re.compile(
    r"\bp(?:50|75|90|95|99)(?:\.\d+)?\b|\bpercentile|\b(?:rps|qps|tps|iops)\b|\bthroughput\b"
    r"|\blatenc(?:y|ies)\b(?=.*(?:\d|\btarget|\bbudget|\brequire|\blow|\bminim))|(?:\d.*|\b(?:low|minimal|minimum|reduced?)\s+(?:\w+\s+)?)\blatenc(?:y|ies)\b"
    r"|\bresponse[- ]times?\b"
    r"|\b(?:concurrent|simultaneous|parallel)(?:ly)?\s+(?:\w+\s+)?(?:users?|clients?|requests?|connections?|sessions?|"
    r"writers?|readers?|uploads?|logins?|visitors?|customers?)\b"
    r"|\b[\d,.]+\s*k?\s*(?:\w+\s+)?(?:users?|clients?|visitors?|customers?|connections?)\s+(?:at\s+once|at\s+the\s+same\s+time|"
    r"concurrently|simultaneously|in\s+parallel)\b"
    r"|\b(?:support|serve|handle|sustain|accommodate)(?:s|ing)?\s+(?:up\s+to\s+|at\s+least\s+|over\s+|more\s+than\s+)?"
    r"\d[\d,.]*\s*[km]?\s+(?:\w+\s+)?(?:users?|clients?|visitors?|customers?|connections?|requests?|orders?|devices?|tenants?)\b"
    r"|\b(?:load|stress|soak|spike|performance|scalability|capacity)[- ]test|\bperformance\s+(?:target|budget|goal|requirement)"
    r"|\bconcurrency\s+(?:of|target|level)\b|\b\d[\d,.]*\s*[kmg]i?b(?:its?)?(?:/s|ps)\b"
    r"|\bbundle\b.{0,40}\b\d+\s*[km]i?b\b|\b(?:memory|ram|heap)\b.{0,30}\b\d+\s*[mg]i?b\b"
    r"|\bcpu\b.{0,30}\b\d+\s*(?:%|percent|cores?)|\b(?:peak|maximum|max|expected)\s+(?:load|traffic|users)\b"
    r"|\blighthouse\b|\bcore web vitals\b|(?-i:\b(?:LCP|INP|CLS|TTFB|FID|TTI)\b)|\bbundle size\b|\bSL[AO]s?\b|\bapdex\b"
    r"|\b(?:memory|cpu|ram)\s+(?:usage|use|footprint|consumption|budget|limit)\b|\bscal(?:e|es|able)\s+to\b", re.I)
RATE = re.compile(r"\b\d[\d,.]*\s*[km]?\s+(?:\w+\s+)?\w+\s*(?:per|/|each|every|a)\s*(?:second|sec|s|minute|min|hour|h)\b", re.I)
DURATION = rf"\b{NUMBER}[\s-]*{UNIT}\b"
LIMIT = r"(?:within|under|below|less than|at most|no more than|no longer than|not exceed|faster than|in|than)"
TIMED = re.compile(rf"{DURATION}|\b{LIMIT}\s+an?\s+(?:second|minute)\b|\bsub-?(?:second|minute)\b"
                   rf"|\b{LIMIT}\s+(?:\w+\s+){{0,2}}?(?:{NUMBER}|an?)\s*(?:h|hrs?|hours?)\b", re.I)
# Durations that are no speed: a window or an interval. They are taken out before the search.
WINDOW = re.compile(rf"\b(?:(?:in|over|from|for|of|during|across|within)\s+)?the\s+(?:last|past|previous|next)\s+{NUMBER}[\s-]*\w+"
                    rf"|\b(?:last|past|previous)\s+{NUMBER}[\s-]*{UNIT}\b|\bevery\s+{NUMBER}[\s-]*\w+", re.I)
# A limit on start-up, readiness or a health endpoint: read for the whole sentence.
SERVICE = r"(?:app|application|server|service|container|process|daemon|system|api|it)"
START_UP = re.compile(rf"\bhealth[- ]?(?:checks?|endpoints?|probes?|status)\b|/healthz?\b|\breadiness\b|\bstart-?up\b|\bshut ?down\b|^ready\b"
                      rf"|\bstart(?:s|ed|ing)?\s+(?:up\s+)?(?:the\s+)?{SERVICE}\b"
                      rf"|\b{SERVICE}\s+(?:\w+\s+)?(?:starts?|started|boots?|is ready|becomes ready)\s*(?:up\b|within\b|in\b|after\b|and\b|[.,;]|$)", re.I)
# A time or rate that is a rule: read only for the clause that holds the number.
RULE = re.compile(r"\bexpir\w*|\block(?:ed|s)?[- ]?out\b|\blocked\b|\bunlock\w*|\btime-?outs?\b|\btimes?\s+out\b|\brate[- ]?limit\w*|\bthrottl\w*"
                  r"|\bretr(?:y|ies)\b|\bttl\b|\bfailed\s+(?:\w+\s+)?(?:logins?|attempts?|passwords?|sign-?ins?|tries)\b"
                  r"|\b(?:login|sign-?in|password)\s+attempts?\b|\battempts?\b|\bvalid\s+for\b|\bcool-?down\b|\blogged\s+out\b"
                  r"|\blimit(?:s|ed)?\s+(?:\w+\s+){0,4}to\b|\bper\s+(?:ip|user|account|client|address|key)\b", re.I)
# ... unless the clause says how fast something is done.
DONE_IN = re.compile(rf"\b(?:complet|return|render|load|respond|open|finish|appear|answer|display|show|process|import|export|search)\w*\b.{{0,40}}\b"
                     rf"(?:within|under|below|in|less than|at most|no more than|faster than)\s+(?:{NUMBER}|an?)[\s-]*{UNIT}\b", re.I)
MEASURE = r"(?:performance|latency|throughput|load|speed|scalability|response[- ]time)"
NO_TARGET = re.compile(rf"\b(?:no|without|not an?|not any)\s+(?:\w+\s+){{0,3}}?{MEASURE}[\s-]+(?:\w+\s+)?(?:targets?|requirements?|goals?|tests?|"
                       rf"testing|budgets?|numbers?|SLOs?)\b|\b{MEASURE}\b.{{0,40}}\b(?:out of scope|not required|not needed)\b", re.I)


def target_in(text, category=""):
    """Why this requirement states a performance target, or None. In doubt it does."""
    text = " ".join(str(text).replace("|", " ").split())  # a label and its value are two cells of one row
    declined = False
    for sentence in re.split(r"(?<=[.;!?])\s+", text):
        if NO_TARGET.search(sentence) and not re.search(r"\d", sentence):
            declined = True
            continue
        strong = STRONG.search(sentence)
        if strong:
            return strong.group(0)
        if START_UP.search(sentence):
            declined = True
            continue
        for clause in re.split(r",(?!\d)", WINDOW.sub(" ", sentence)):
            found = TIMED.search(clause) or RATE.search(clause)
            if found and (DONE_IN.search(clause) or not RULE.search(clause)):
                return found.group(0)
    return "category performance" if category.strip().lower() == "performance" and not declined else None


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
        read += ["tracker"] if tracker["requirements"] else []
        for item in tracker["requirements"]:
            if not isinstance(item, dict):
                continue
            text = ". ".join(str(item[k]) for k in ("title", "description", "text", "acceptance_criteria", "metric", "target")
                             if item.get(k))
            why = target_in(text, str(item.get("category") or item.get("type") or ""))
            if why:
                targets.append({"id": str(item.get("id", "?")), "because": why})
        source = tracker.get("brd_source")
        if not prd_path and isinstance(source, str) and source.strip().lower() not in ("", "none", "n/a"):
            prd_path = inside(os.path.dirname(os.path.abspath(tracker_path)), source.strip())
            if not prd_path or not re.search(r"\.(?:md|markdown|txt|rst|adoc)$", prd_path, re.I):
                targets.append({"id": "brd_source", "because": f"{source.strip()[:80]} cannot be read as text"})
                prd_path = None
    if prd_path and not os.path.isfile(prd_path):
        targets.append({"id": "prd", "because": f"{prd_path} cannot be read"})
    elif prd_path:
        read.append("prd")
        # Item by item, without headings: a limit and the thing it limits are often on two lines.
        text, line = read_text(prd_path), 1
        for block in re.split(r"(\n\s*\n|\n(?=\s*(?:[-*|#]|\d+\.)\s*))", text):
            why = target_in(re.sub(r"(?m)^\s*#.*$", "", block))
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


def read_state(path):
    try:
        state = json.loads(read_text(path))
    except (OSError, ValueError):
        return None
    return state if isinstance(state, dict) else None


def active_state(event):
    """(project directory, state) of this session's unfinished workflow, or (None, None)."""
    path = upward(event.get("cwd"), "conductor-state.json")
    state = read_state(path) if path else None
    if state is None or state.get("workflow_complete") is True:
        return None, None
    if str(state.get("workflow_status") or "").lower() in FINISHED:
        return None, None
    run_mode = state.get("run_mode")
    owner = run_mode.get("session_id") if isinstance(run_mode, dict) else None
    return (os.path.dirname(path), state) if not owner or owner == event.get("session_id") else (None, None)


def private_file(event, name):
    """A path in a directory that only this user can write, or None."""
    owner = os.getuid() if hasattr(os, "getuid") else 0
    folder = os.path.join(tempfile.gettempdir(), f"conductor-scope-{owner}")
    try:
        os.mkdir(folder, 0o700)
    except FileExistsError:
        pass
    info = os.lstat(folder)
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != owner or stat.S_IMODE(info.st_mode) & 0o077:
        return None
    return os.path.join(folder, re.sub(r"[^\w-]", "", f"{event.get('session_id', '')}-{name}")[:120])


def field(prompt, name):
    """The value after `name:`, on its line or as the bullets below it, without markdown marks."""
    m = re.search(rf"(?m)^[ \t>*_-]*{name}[*_`]*:[ \t*_`]*(.*(?:\n[ \t]*[-*][ \t]+(?!\w+:).*)*)", prompt)
    return " ".join(re.sub(r"(?m)^[ \t]*[-*][ \t]+|[`*]", " ", m.group(1)).split()).strip("_ ") or None if m else None


def decide_for(root, state):
    """The decision for a project: its tracker, and the PRD recorded in performance_scope or named PRD.md."""
    scope = state.get("performance_scope")
    named = scope.get("prd") if isinstance(scope, dict) else None
    tracker = os.path.join(root, "BRD-tracker.json")
    if isinstance(named, str) and named:
        return decide(tracker, inside(root, named) or named)
    decision = decide(tracker)
    if (not decision or "prd" not in decision["read"]) and inside(root, "PRD.md"):
        return decide(tracker, inside(root, "PRD.md"))
    return decision


def is_plan(prompt):
    mode = field(prompt, "MODE")
    if mode:
        return mode.lower().startswith("plan-only")
    return re.search(r'(?m)^\s*\{?\s*"mode"\s*:\s*"plan-only"', prompt) is not None


def check_performance(root, state, prompt):
    scope = state.get("performance_scope")
    if isinstance(scope, dict) and scope.get("mode") == "full" and scope.get("source") == "operator":
        return None
    # A security finding that is about load (rate limits, DoS) keeps its reviewer.
    finding = re.fullmatch(r"([A-Za-z][\w-]*\d[\w-]*)\s+(\S+)", field(prompt, "FINDING") or "")
    source = inside(root, finding.group(2)) if finding else None
    if source and re.search(rf"(?<![\w-]){re.escape(finding.group(1))}(?![\w-])", read_text(source)):
        return None
    decision = decide_for(root, state)
    if not decision or decision["mode"] == "full":
        return None
    return deny("PERFORMANCE SCOPE: no requirement states a performance target, so the full performance phase does not "
                "run. Do not skip the check: run scripts/concurrency-check.py of the conductor-dev plugin yourself (step "
                "13a in agents/conductor.md) and record the result in performance_scope. A failure is a HIGH finding for "
                "the builder; then run the same check again. Only an operator's request makes the scope full. To verify "
                "one security finding about load, add the line `FINDING: <id> <report file that names it>`.")


FORM = ("Start the prompt with these lines, then dispatch one builder per chunk:\n"
        "SPECS: TODO/05-example.md, TODO/06-example.md\n"
        "HANDOFF: docs/handoffs/05-06.md\n"
        "At most two specs, each named in full. For a fix of listed findings write `SPECS: none`. The builder writes the "
        "handoff file; give it to the next builder.")


def handoff_name(prompt):
    words = (field(prompt, "HANDOFF") or "").split()
    return words[0] if words and re.fullmatch(r"docs/handoffs/[\w-][\w.-]*\.md", words[0]) else None


def check_builder(event, root, prompt):
    if is_plan(prompt):
        return None
    marker = private_file(event, "incomplete")
    if marker and os.path.isfile(marker):
        name, since = read_text(marker).split("\n")[:2]
        if name != handoff_name(prompt) and not fresh_file(root, name, float(since)):
            return deny(f"INCOMPLETE CHUNK: the last builder returned without writing {name}. First dispatch a fresh builder "
                        f"with `HANDOFF: {name}` for the same specs, or write that file yourself with what is done and "
                        "what remains.")
        os.unlink(marker)
    specs, handoff = field(prompt, "SPECS"), field(prompt, "HANDOFF")
    if not specs or not handoff:
        return deny(f"SMALL CHUNKS: a builder dispatch that writes code names its specs and its handoff file. {FORM}")
    names = [n for n in re.split(r"[,\s]+", re.sub(r"\([^()]*\)", " ", specs)) if n and n != "and"]
    if re.match(r"none\b(?!\s*,)", specs, re.I) and not any(n.endswith(".md") for n in names):
        named = set(re.findall(r"\bTODO/[\w.-]+\.md\b", prompt))
        if len(named) > MAX_SPECS:
            return deny(f"SMALL CHUNKS: `SPECS: none` is for a fix, but the prompt names {len(named)} specs. {FORM}")
    elif not names or len(names) > MAX_SPECS or not all(re.fullmatch(r"[\w./-]+\.md", n) and ".." not in n for n in names):
        return deny(f"SMALL CHUNKS: list each spec file by name, at most {MAX_SPECS} for one builder. {FORM}")
    orders = [n for line in prompt.splitlines() if re.search(r"\b(?:implement|build|complete|code)\b", line, re.I)
              and not re.search(r"\b(?:not|never|later|next|don't|already|other)\b", line, re.I)
              for n in re.findall(r"\bTODO/[\w.-]+\.md\b", line)]
    if len(set(orders) | {n for n in names if n.startswith("TODO/")}) > MAX_SPECS:
        return deny(f"SMALL CHUNKS: the prompt orders more specs than SPECS lists. {FORM}")
    if not handoff_name(prompt):
        return deny(f"SMALL CHUNKS: HANDOFF must be a .md file under docs/handoffs/. {FORM}")
    return None


def fresh_file(root, name, since):
    """A non-empty regular file inside the project, no symlink, written after `since`."""
    try:
        info = os.lstat(os.path.join(root, name))
    except OSError:
        return False
    return stat.S_ISREG(info.st_mode) and info.st_size > 0 and info.st_mtime >= since and inside(root, name) is not None


def dispatch_of(path):
    """(prompt, start time) of a subagent: the first user message of its transcript."""
    with open(path, encoding="utf-8", errors="replace") as fh:
        for line in fh:
            try:
                entry = json.loads(line)
            except ValueError:
                continue
            if not isinstance(entry, dict) or entry.get("type") != "user" or not isinstance(entry.get("message"), dict):
                continue
            content = entry["message"].get("content")
            if isinstance(content, list):
                content = "\n".join(str(c.get("text", "")) for c in content if isinstance(c, dict))
            try:
                started = datetime.datetime.fromisoformat(str(entry.get("timestamp")).replace("Z", "+00:00")).timestamp()
            except ValueError:
                started = 0.0
            return str(content), started
    return "", 0.0


def check_handoff(event, root):
    """Sends the builder back up to three times; check_returned_builder deals with what is left."""
    if not event.get("agent_transcript_path"):
        return None
    prompt, started = dispatch_of(event["agent_transcript_path"])
    name = handoff_name(prompt)
    if not name or is_plan(prompt) or fresh_file(root, name, started - 1):
        return None
    counter = private_file(event, f"stops-{event.get('agent_id', '')}")
    asked = len(read_text(counter)) if counter and os.path.isfile(counter) else 0
    if asked >= 3:
        return None
    if counter:
        with open(counter, "a", encoding="ascii") as fh:
            fh.write(".")
    return {"decision": "block", "reason": f"Write the handoff file {name} (a regular file, in this run) before you finish: "
            "what is done, files changed, checks run and their result, checks not run, decisions, what remains. Commit it."}


def check_returned_builder(event, root):
    """After a foreground builder: a chunk without its handoff is not finished."""
    given, answer = event.get("tool_input") or {}, event.get("tool_response")
    answer = answer if isinstance(answer, dict) else {}
    name = handoff_name(str(given.get("prompt") or ""))
    if not name or is_plan(str(given.get("prompt"))) or given.get("run_in_background") is True or answer.get("status") == "async_launched":
        return None
    since, transcript = 0.0, str(event.get("transcript_path") or "")
    if re.fullmatch(r"[\w-]+", str(answer.get("agentId") or "")) and transcript.endswith(".jsonl"):
        log = os.path.join(transcript[:-len(".jsonl")], "subagents", f"agent-{answer['agentId']}.jsonl")
        since = dispatch_of(log)[1] - 1 if os.path.isfile(log) else 0.0
    if fresh_file(root, name, since):
        return None
    marker = private_file(event, "incomplete")
    if marker:
        with open(marker, "w", encoding="utf-8") as fh:
            fh.write(f"{name}\n{since}\n")
    return {"decision": "block", "reason": f"INCOMPLETE CHUNK: the builder returned without writing {name}. Do not mark its "
            "specs as implemented and do not start the next chunk: dispatch a fresh builder for the same SPECS and HANDOFF."}


# -- the check cannot disappear --------------------------------------------------------------

NOT_PRODUCT = re.compile(
    r"^(?:docs|TODO|COMPLETE|\.github|\.gitlab|\.conductor[\w-]*)/|(?:^|/)(?:tests?|__tests__|spec|e2e)/|\.(?:md|txt|rst)$|(?:^|/)LICENSE[^/]*$"
    r"|(?:^|/)test_[^/]*$|[._-](?:test|spec)\.\w+$|(?:^|/)openapi\.(?:ya?ml|json)$|(?:^|/)\.gitlab-ci\.yml$"
    r"|^(?:conductor-state|workflow-state|BRD-tracker|feature_list)\.json$|^\.git(?:ignore|attributes)$")


def changed_since(root, commit):
    """Product files that commits after this one changed, or None when git cannot say. What is not
    committed yet (a data file the service writes, for one) counts once it is committed."""
    if not re.fullmatch(r"[\da-f]+", str(commit or "")) or len(commit) < 7:
        return None
    done = subprocess.run(["git", "-C", root, "diff", "--name-only", "--relative", commit, "HEAD", "--", "."],
                          capture_output=True, text=True, check=False, timeout=8)
    if done.returncode != 0:
        return None
    return [f for f in done.stdout.splitlines() if not NOT_PRODUCT.search(f)]


def at_least(value, least):
    return isinstance(value, (int, float)) and value >= least


def digest(path):
    with open(path, "rb") as fh:
        return hashlib.sha256(fh.read()).hexdigest()


def gated(state):
    """The tier and domain rules of hooks/scripts/post-state-write.sh: unknown means enforced."""
    governance = state.get("governance")
    tier = state.get("tier") or (governance.get("conductor_tier") if isinstance(governance, dict) else None)
    domain = "".join(str(state.get("domain") or "").lower().split())
    return tier not in ("TRIVIAL", "MINOR") and domain not in ("soc", "clue", "clue-soc")


def open_performance(root, state):
    """Why the performance step of this workflow is not settled, or None."""
    scope = state.get("performance_scope")
    if not isinstance(scope, dict) or scope.get("mode") not in ("full", "concurrency-check"):
        return "performance_scope is not recorded"
    decision = decide_for(root, state)
    target = "no tracker or PRD can be read" if not decision else (
        decision["targets"][0]["because"] if decision["mode"] == "full" else None)
    full = scope["mode"] == "full"
    if not full and target:
        return f"there is a performance target or no way to rule one out ({target}), so the full phase is due"
    if full and not target and scope.get("source") != "operator":
        return "mode is full, but no requirement states a target and no operator asked for it: the short check is due"
    check = scope.get("check") if isinstance(scope.get("check"), dict) else {}
    if check.get("status") == "not_applicable" and not full:
        return None if len(str(check.get("reason") or "").strip()) >= 15 else "not_applicable needs its reason"
    if check.get("status") != "pass":
        return f"performance_scope.check.status is {check.get('status') or 'missing'}"
    files = check.get("evidence")
    files = [files] if isinstance(files, str) else files
    if not isinstance(files, list) or not files:
        return "the check names no evidence file"
    for name in files:
        path = inside(root, str(name))
        if not path:
            return f"evidence {name} does not exist in the project"
        commit = check.get("commit")
        if full:
            if not os.path.relpath(path, os.path.realpath(root)).startswith(os.path.join("docs", "performance") + os.sep):
                return f"{name} is no performance report (docs/performance/)"
        else:
            try:
                result = json.loads(read_text(path))
            except ValueError:
                result = None
            if not isinstance(result, dict) or result.get("check") != "concurrency" or result.get("verdict") != "PASS":
                return f"{name} is not a passing concurrency-check result"
            if not (at_least(result.get("clients"), MIN_CLIENTS) and at_least(result.get("seconds_per_part"), MIN_SECONDS)
                    and at_least(result.get("requests"), 1) and result.get("failures") == 0):
                return f"{name} is a shortened run (at least {MIN_CLIENTS} clients and {MIN_SECONDS} s for each part)"
            commit, scenario = result.get("commit"), inside(root, str(result.get("scenario") or ""))
            if not scenario or digest(scenario) != result.get("scenario_sha256"):
                return f"the scenario of {name} is missing or was changed after the run"
        changed = changed_since(root, commit)
        if changed is None:
            return f"{name}: no commit of this repository is recorded for it"
        if changed:
            return f"{name} is out of date: {', '.join(changed[:3])} changed after it"
    return None


def check_phase_exit(event):
    """After any write of the state file, the one that completes the workflow included."""
    given = event.get("tool_input") or {}
    if event.get("tool_name") == "Bash":
        path = upward(event.get("cwd"), "conductor-state.json") if "conductor-state" in str(given.get("command")) else None
    else:
        path = os.path.join(event.get("cwd") or ".", str(given.get("file_path") or ""))
    if not path or os.path.basename(path) != "conductor-state.json":
        return None
    root, state = os.path.dirname(path), read_state(path)
    if state is None or not gated(state):
        return None
    phase = state.get("current_phase")
    number = re.search(r"\d+(?:\.\d+)?", str(phase.get("number") if isinstance(phase, dict) else phase))
    if not number or float(number.group(0)) <= 3:
        return None
    why = open_performance(root, state)
    return why and {"decision": "block", "reason": f"PERFORMANCE CHECK OPEN: the workflow is past phase 3, but {why}. Go back to "
                    "step 13a (agents/conductor.md), run the check on the current commit and record it in performance_scope."}


def hook(event):
    name, tool = event.get("hook_event_name"), event.get("tool_name")
    if name == "PostToolUse" and tool in ("Write", "Edit", "MultiEdit", "Bash"):
        return check_phase_exit(event)
    root, state = active_state(event)
    if not root:
        return None
    if name == "SubagentStop":
        return check_handoff(event, root) if event.get("agent_type") == "conductor-dev:conductor-builder" else None
    given = event.get("tool_input")
    if tool not in ("Agent", "Task") or not isinstance(given, dict):
        return None
    kind, prompt = str(given.get("subagent_type") or ""), str(given.get("prompt") or "")
    if kind == "conductor-dev:conductor-builder":
        return check_returned_builder(event, root) if name == "PostToolUse" else check_builder(event, root, prompt)
    if kind == "conductor-dev:conductor-performance" and name == "PreToolUse":
        return check_performance(root, state, prompt)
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
