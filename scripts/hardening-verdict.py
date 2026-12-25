#!/usr/bin/env python3
"""The one rule that decides whether a Code Hardener scan passes. commands/conduct.md and workflows/hardening-loop.js run
it, and scripts/rc-gate.py imports its functions, so no agent and no second rule decides.

  hardening-verdict.py check <repository> <repository as the scanner sees it> [--scan <id>]
      Reads the scan and every page of its findings, prints one JSON object with `result`, and records it under
      hardening.verdict in the repository's conductor-state.json. Without --scan it judges the last recorded scan
      again when the code is still the code of that scan: a resumed run learns at once what is missing.
  hardening-verdict.py propose <repository> <repository as the scanner sees it> --scan <id> --scanner <name> --rule <rule id> --reason <text>
      Writes a reason for each group of findings of that scanner and rule to proposed_exceptions in
      .conductor/rc-gate.json. For findings of the noisy scanners and about the whole repository only.
  hardening-verdict.py confirm <repository>
      For a person at a terminal: shows every proposed reason and moves the confirmed ones to exceptions.

The rule, for findings of critical, high, medium or unknown severity, whatever status Code Hardener gives them:
  fix          in a file of the repository: the build does not pass until it is fixed, or a person listed an exception
  unplaced     its file cannot be found in the repository, or a secrets scanner names no file: the same
  needsReason  from a scanner in NOISY_SCANNERS: does not pass without a written reason, proposed or confirmed
  repository   about the whole repository (no file): passes, but the release gate refuses it until it is fixed or a
               person listed an exception
The score is shown and decides nothing.
result: "pass"; "open" (exit 3): `missing` says what; "no_result" (exit 4): the scan failed, is of other code, or its
findings do not add up, so it proves nothing.
"""
import argparse
import datetime
import hashlib
import importlib.util
import json
import os
import re
import subprocess
import sys
import tempfile
from urllib.parse import quote

sys.dont_write_bytecode = True
HERE = os.path.dirname(os.path.abspath(__file__))
CONFIG_FILE = ".conductor/rc-gate.json"
STATE_FILE = "conductor-state.json"
BLOCKING = ("critical", "high", "medium")
KNOWN_SEVERITIES = BLOCKING + ("low", "info")
# Heuristic scanners whose findings are mostly false alarms. They are never left out: each group needs a written reason.
NOISY_SCANNERS = ("deepeval", "keploy", "threatmodel", "typos", "selenium-gen")
SECRETS_SCANNERS = ("gitleaks", "trufflehog", "detect-secrets", "secretlint", "ggshield", "whispers")
QUALITY_LEVELS = ("excellent", "good", "moderate", "poor", "critical")  # "unknown": the scan assessed nothing
PAGE_SIZE = 5000
SCAN_ID = re.compile(r"[A-Za-z0-9_-]{1,100}")
# codehardener-group:<scanner>:<rule>:<severity>:<count>#<hash of the files and titles>: a further or another finding
# gives another key, so a reason never covers what its writer has not seen.
GROUP_KEY = re.compile(r"codehardener-group:[A-Za-z0-9_.%~-]+:[A-Za-z0-9_.%~-]*:[a-z0-9_.%~-]+:[1-9][0-9]*#[0-9a-f]{16}")
# What a run writes about itself: a change there is no change of the scanned code.
RUN_FILES = (CONFIG_FILE, STATE_FILE, "conductor-last-status.txt", "claude_progress.txt")
RUN_FOLDERS = (".conductor/runs/", ".conductor/rc/", ".conductor-cache/")
SHOWN = 40  # rows of one list in the printed answer; the counts are always complete


class NoResult(Exception):
    """The scan proves nothing; the text says why."""


def load(name):
    spec = importlib.util.spec_from_file_location(name.replace("-", "_"), os.path.join(HERE, name + ".py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


host_file = load("findings-in-repository").host_file


def text(value, most=300):
    """Text from the scanned repository for one line of output."""
    return "".join(c if c.isprintable() else "?" for c in str(value if value is not None else ""))[:most]


# ---------- the rule ----------

def severity_of(row):
    return str(row.get("severity") or "").strip().lower()


def group_id(row):
    return (str(row.get("scanner") or "unnamed").lower(), str(row.get("ruleId") or ""), severity_of(row) or "unknown")


def groups(rows):
    """{key: rows}: the findings of one scanner, rule and severity, under a key that holds for exactly these findings,
    also in a later scan, which gives every finding a new id."""
    by_id = {}
    for row in rows:
        by_id.setdefault(group_id(row), []).append(row)
    out = {}
    for (scanner, rule, severity), members in by_id.items():
        seen = sorted([re.sub(r"\A/scan-target/", "", str(r.get("filePath") or "")), str(r.get("title") or "")] for r in members)
        digest = hashlib.sha256(json.dumps(seen).encode()).hexdigest()[:16]
        name = ":".join(quote(part, safe="") for part in (scanner, rule, severity))
        out[f"codehardener-group:{name}:{len(members)}#{digest}"] = members
    return out


def kind_of(row, root, scanner_root):
    """fix, unplaced, needsReason or repository; None for a finding of low or info severity."""
    severity, scanner = severity_of(row), str(row.get("scanner") or "").lower()
    if severity in KNOWN_SEVERITIES and severity not in BLOCKING:
        return None
    if scanner in NOISY_SCANNERS:
        return "needsReason"
    name = row.get("filePath")
    if host_file(name, root, scanner_root):
        return "fix"
    if name in (None, "") and scanner and scanner not in SECRETS_SCANNERS:
        return "repository"
    return "unplaced"


def judge(rows, root, scanner_root, config):
    """The rule for complete findings. config: the content of CONFIG_FILE."""
    confirmed = {e["finding"] for e in entries(config, "exceptions")}
    proposed = {e["finding"] for e in entries(config, "proposed_exceptions")}
    kinds = {"fix": [], "unplaced": [], "needsReason": [], "repository": []}
    out = {k: [] for k in kinds}
    out.update(excepted=[], proposed=[])
    for row in rows:
        kind = kind_of(row, root, scanner_root)
        if kind:
            kinds[kind].append(row)
    # fix and unplaced have their keys in common: the release gate does not know the scanner's path and cannot tell them apart.
    together = (kinds["fix"] + kinds["unplaced"], kinds["needsReason"], kinds["repository"])
    key_of = {id(r): key for members in together for key, group in groups(members).items() for r in group}
    for kind, members in kinds.items():
        for key in dict.fromkeys(key_of[id(r)] for r in members):
            group = [r for r in members if key_of[id(r)] == key]
            secret = str(group[0].get("scanner") or "").lower() in SECRETS_SCANNERS  # a person looks at each secret
            left = [r for r in group if (secret or key not in confirmed) and f"codehardener:{r.get('id')}" not in confirmed]
            entry = {"key": key, "kind": kind, "severity": group_id(group[0])[2], "scanner": text(group[0].get("scanner")),
                     "rule": text(group[0].get("ruleId")), "title": text(group[0].get("title")), "count": len(left),
                     "ids": [r.get("id") for r in left]}
            if not left:
                out["excepted"].append({**entry, "count": len(group)})
            elif kind in ("needsReason", "repository") and key in proposed:
                out["proposed"].append(entry)
            else:
                out[kind].append(entry)
    out["pass"] = not (out["fix"] or out["unplaced"] or out["needsReason"])
    return out


def entries(config, name):
    """The valid entries of a list in CONFIG_FILE. rc-gate.py refuses the others as bad config; here they waive nothing.
    An exception for a group counts only with the name of the person who confirmed it."""
    listed = config.get(name) if isinstance(config, dict) else None
    return [e for e in (listed if isinstance(listed, list) else [])
            if isinstance(e, dict) and isinstance(e.get("finding"), str) and isinstance(e.get("reason"), str) and e["reason"].strip()
            and (name != "exceptions" or not e["finding"].startswith("codehardener-group:")
                 or (isinstance(e.get("confirmed_by"), str) and e["confirmed_by"].strip()))]


# ---------- the scan ----------

def get(path):
    p = subprocess.run(["bash", os.path.join(HERE, "codehardener-curl.sh"), "GET", path], capture_output=True)
    if p.returncode != 0:
        raise NoResult(f"Code Hardener did not answer the request for {path.split('?')[0]} "
                       f"(exit {p.returncode}): {text(p.stderr.decode('utf-8', 'replace').strip() or 'no message')}")
    try:
        answer = json.loads(p.stdout.decode("utf-8", "replace"))
    except (ValueError, RecursionError):
        answer = None
    if not isinstance(answer, dict):
        raise NoResult(f"the answer for {path.split('?')[0]} is no JSON object")
    return answer


def count(value):
    return type(value) is int and value >= 0


def read_scan(scan_id):
    """(scan, every finding of it). NoResult when it is not complete."""
    scan = get(f"/api/v1/scans/{scan_id}").get("data")
    if not isinstance(scan, dict):
        raise NoResult("the scan could not be read")
    if scan.get("status") != "completed":
        raise NoResult(f"scan status: {text(scan.get('status'), 40) or 'unknown'}")
    if not count(scan.get("score")) or scan["score"] > 1000:
        raise NoResult("the scan has no valid score")
    if scan.get("qualityLevel") not in QUALITY_LEVELS:
        raise NoResult("the scan has no known quality level, so nothing shows that it assessed the code")
    rows, total, page = [], None, 1
    while total is None or len(rows) < total:
        answer = get(f"/api/v1/scans/{scan_id}/findings?status=all&limit={PAGE_SIZE}&page={page}")
        data, meta = answer.get("data"), answer.get("meta")
        stated = meta.get("total") if isinstance(meta, dict) else None
        if not isinstance(data, list) or not count(stated) or not all(isinstance(r, dict) for r in data):
            raise NoResult(f"page {page} of the findings has no list of findings with their total")
        if total is not None and stated != total:
            raise NoResult(f"the total changed between pages ({total}, then {stated})")
        total, page = stated, page + 1
        rows += data
        if not data:
            break
    ids = [r.get("id") for r in rows]
    if any(type(i) not in (str, int) or i == "" for i in ids):
        raise NoResult("a finding has no id")
    if len(rows) != total or len({str(i) for i in ids}) != total:
        raise NoResult(f"the pages hold {len({str(i) for i in ids})} different findings, not the stated total {total}")
    by_severity = scan.get("findingsCount")
    if isinstance(by_severity, dict) and by_severity and all(count(v) for v in by_severity.values()):
        still_open = sum(str(r.get("status") or "open") == "open" for r in rows)
        if sum(by_severity.values()) not in (total, still_open):
            raise NoResult(f"the scan states {sum(by_severity.values())} findings, but its list holds {total}")
    return scan, rows


# ---------- the repository ----------

def git(root, *args):
    p = subprocess.run(["git", "-C", root, "-c", "core.fsmonitor=false", "-c", "core.quotePath=false", *args], capture_output=True)
    return p.stdout.decode("utf-8", "surrogateescape") if p.returncode == 0 else None


def changed_since(root, commit, uncommitted):
    """The files that are not as in `commit`, without those that a run writes about itself; None when git cannot say."""
    if not isinstance(commit, str) or not re.fullmatch(r"[0-9a-f]{40}(?:[0-9a-f]{24})?", commit):
        return None
    lists = [git(root, "diff", "--no-ext-diff", "--no-textconv", "--name-only", "--no-renames", "-z", commit, *([] if uncommitted else ["HEAD"]), "--")]
    if uncommitted:
        lists.append(git(root, "ls-files", "--others", "--exclude-standard", "-z"))
    if None in lists:
        return None
    names = {n for part in lists for n in part.split("\0") if n}
    return sorted(n for n in names if n not in RUN_FILES and not n.startswith(RUN_FOLDERS))


def read_object(path, what):
    """The JSON object in a file, {} without one. A damaged one is an error: it is never overwritten."""
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except FileNotFoundError:
        return {}
    except (OSError, ValueError, RecursionError) as exc:
        sys.exit(f"hardening-verdict.py: {what} cannot be read ({type(exc).__name__}); repair it first")
    if not isinstance(data, dict):
        sys.exit(f"hardening-verdict.py: {what} is not a JSON object; repair it first")
    return data


def write_object(path, data):
    path = os.path.realpath(path)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    mode = os.stat(path).st_mode & 0o777 if os.path.exists(path) else 0o644
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path), prefix=".hardening-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(json.dumps(data, indent=2, ensure_ascii=False) + "\n")
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    except BaseException:
        os.unlink(tmp)
        raise


def record(root, verdict):
    path = os.path.join(root, STATE_FILE)
    state = read_object(path, STATE_FILE)
    if not state:
        return
    hardening = state.get("hardening") if isinstance(state.get("hardening"), dict) else {}
    hardening["lastScanId"] = verdict["scanId"]
    hardening["verdict"] = {
        "result": verdict["result"], "scanId": verdict["scanId"], "commit": verdict["commit"], "score": verdict["score"],
        "total": verdict["total"], "missing": verdict["missing"],
        "repository": [{k: e[k] for k in ("key", "severity", "title")} for e in verdict["repository"]],
        "proposed": [{k: e[k] for k in ("key", "kind", "severity", "title")} for e in verdict["proposed"]],
        "checkedAt": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}
    state["hardening"] = hardening
    write_object(path, state)


# ---------- commands ----------

def sentence(entry):
    return f"{entry['count']} {entry['severity']} from {entry['scanner'] or 'an unnamed scanner'}, rule {entry['rule'] or '(none)'}: {entry['title']}"


def missing_of(judged):
    say = {"fix": "fix", "unplaced": "find the file and fix", "needsReason": "fix, or propose a reason for"}
    return [f"{word} {sentence(e)}" for kind, word in say.items() for e in judged[kind]]


def scan_of_state(root):
    hardening = read_object(os.path.join(root, STATE_FILE), STATE_FILE).get("hardening")
    return hardening.get("lastScanId") if isinstance(hardening, dict) else None


def check(a):
    scan_id = a.scan or scan_of_state(a.repository)
    try:
        if not isinstance(scan_id, str) or not SCAN_ID.fullmatch(scan_id):
            raise NoResult("no scan is recorded: a scan is needed" if not a.scan else "this is no scan id")
        scan, rows = read_scan(scan_id)
        commit = scan.get("commit")
        changed = changed_since(a.repository, commit, uncommitted=not a.scan)
        if changed is None:
            raise NoResult("the scan names no commit of this repository, so it is not tied to the code: a new scan is needed")
        if changed:
            raise NoResult(f"{len(changed)} file(s) changed since the scan ({', '.join(text(n, 100) for n in changed[:5])}"
                           f"{', ...' if len(changed) > 5 else ''}): a new scan is needed")
    except NoResult as why:
        print(json.dumps({"result": "no_result", "scanId": scan_id if isinstance(scan_id, str) else None, "reason": str(why)}))
        return 4
    judged = judge(rows, a.repository, a.scanner_path, read_object(os.path.join(a.repository, CONFIG_FILE), CONFIG_FILE))
    verdict = {"result": "pass" if judged["pass"] else "open", "scanId": scan_id, "commit": commit, "score": scan["score"],
               "total": len(rows), "missing": missing_of(judged),
               "beforeRelease": [f"fix, or have a person confirm an exception for, {sentence(e)}" for e in judged["repository"] + judged["proposed"]],
               **{k: judged[k] for k in ("repository", "proposed", "excepted")}}
    record(a.repository, verdict)
    lists = {k: v for k, v in verdict.items() if isinstance(v, list)}
    shown = {k: [({x: y for x, y in e.items() if x != "ids"} if isinstance(e, dict) else e) for e in v[:SHOWN]] for k, v in lists.items()}
    print(json.dumps({**verdict, **shown, "counts": {
        **{k: sum(e["count"] for e in judged[k]) for k in ("fix", "unplaced", "needsReason", "repository", "proposed", "excepted")}}}))
    return 0 if judged["pass"] else 3


def propose(a):
    if not a.reason.strip():
        sys.exit("hardening-verdict.py: the reason is empty")
    try:
        if not SCAN_ID.fullmatch(a.scan):
            raise NoResult("this is no scan id")
        _, rows = read_scan(a.scan)
    except NoResult as why:
        sys.exit(f"hardening-verdict.py: nothing is proposed: {why}")
    path = os.path.join(a.repository, CONFIG_FILE)
    config = read_object(path, CONFIG_FILE)
    judged = judge(rows, a.repository, a.scanner_path, {**config, "proposed_exceptions": []})
    mine = lambda e: e["scanner"].lower() == a.scanner.lower() and e["rule"] == a.rule
    refused = [e for kind in ("fix", "unplaced") for e in judged[kind] if mine(e)]
    if refused:
        sys.exit(f"hardening-verdict.py: nothing is proposed: {sentence(refused[0])}. A finding in a file of the project has to be fixed. "
                 f"When it is a false alarm, only a person can say so, with {refused[0]['key']}, a reason and confirmed_by (the person's name) "
                 f"under exceptions in {CONFIG_FILE}; a secret is excepted one by one, as codehardener:<its id>")
    chosen = [e for kind in ("needsReason", "repository") for e in judged[kind] if mine(e)]
    if not chosen:
        sys.exit("hardening-verdict.py: nothing is proposed: this scan has no such finding without a reason")
    current = {e["key"] for kind in ("needsReason", "repository") for e in judged[kind]}
    listed = config.get("proposed_exceptions", [])
    if not isinstance(listed, list):
        sys.exit(f"hardening-verdict.py: proposed_exceptions in {CONFIG_FILE} is not a list; repair it first")
    keys = {e["key"] for e in chosen}
    # An entry for findings that this scan does not have any more says nothing.
    kept = [e for e in listed if isinstance(e, dict) and e.get("finding") in current - keys]
    config["proposed_exceptions"] = kept + [{"finding": e["key"], "reason": a.reason.strip()} for e in chosen]
    write_object(path, config)
    print(json.dumps({"proposed": [{k: e[k] for k in ("key", "count", "title")} for e in chosen]}))
    return 0


def confirm(a):
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        sys.exit("hardening-verdict.py: confirm is for a person at a terminal; an agent never runs it. Nothing was confirmed")
    path = os.path.join(a.repository, CONFIG_FILE)
    config = read_object(path, CONFIG_FILE)
    proposed = entries(config, "proposed_exceptions")
    if not proposed:
        print("No reason is proposed.")
        return 0
    name = input("Your name, recorded with every reason you confirm: ").strip()
    if not name:
        sys.exit("hardening-verdict.py: no name, nothing was confirmed")
    done = []
    hardening = read_object(os.path.join(a.repository, STATE_FILE), STATE_FILE).get("hardening")
    verdict = hardening.get("verdict") if isinstance(hardening, dict) else None
    known = verdict.get("proposed") if isinstance(verdict, dict) else None
    titles = {str(k.get("key")): k.get("title") for k in (known if isinstance(known, list) else []) if isinstance(k, dict)}
    for e in proposed:
        print(f"\n{text(e['finding'])}\n  finding: {text(titles.get(e['finding'], 'see the scan'))}\n  proposed reason: {text(e['reason'], 2000)}")
        if input("Type yes to confirm it, anything else to leave it open: ").strip().lower() == "yes":
            done.append(e)
    config["proposed_exceptions"] = [e for e in config["proposed_exceptions"] if not any(e is d for d in done)]
    config["exceptions"] = (config.get("exceptions") or []) + [{"finding": e["finding"], "reason": e["reason"], "confirmed_by": name} for e in done]
    if done:
        write_object(path, config)
    print(f"\n{len(done)} confirmed, {len(proposed) - len(done)} left open. Commit {CONFIG_FILE} and run the release gate again.")
    return 0


def main():
    ap = argparse.ArgumentParser(description="Decide whether a Code Hardener scan passes")
    sub = ap.add_subparsers(dest="command", required=True)
    for name, run in (("check", check), ("propose", propose), ("confirm", confirm)):
        p = sub.add_parser(name)
        p.set_defaults(run=run)
        p.add_argument("repository")
        if name != "confirm":
            p.add_argument("scanner_path")
            p.add_argument("--scan", required=name == "propose")
        if name == "propose":
            for option in ("--scanner", "--rule", "--reason"):
                p.add_argument(option, required=True)
    a = ap.parse_args()
    if not os.path.isabs(a.repository) or not os.path.isdir(a.repository) or not os.path.isabs(getattr(a, "scanner_path", "/")):
        ap.error("both paths must be absolute, and the repository a directory")
    a.repository = a.repository.rstrip("/") or "/"
    if hasattr(a, "scanner_path"):
        a.scanner_path = a.scanner_path.rstrip("/")
    sys.exit(a.run(a))


if __name__ == "__main__":
    main()
