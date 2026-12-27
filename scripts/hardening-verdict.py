#!/usr/bin/env python3
"""The one rule that decides whether a Code Hardener scan passes. commands/conduct.md and workflows/hardening-loop.js run
it, and scripts/rc-gate.py imports its functions, so no agent and no second rule decides.

  hardening-verdict.py check <repository> <repository as the scanner sees it> [--scan <id>]
      Reads the scan and every page of its findings, prints one JSON object with `result`, and records it under
      hardening.verdict in the state file that the release gate reads. Without --scan it judges the last recorded scan
      again: a resumed run learns at once what is missing. Either way the files must be those of the scanned commit.
  hardening-verdict.py propose <repository> <repository as the scanner sees it> --scan <id> --scanner <name> --rule <rule id> --reason <text>
      Writes a reason for each group of findings of that scanner and rule to proposed_exceptions in
      .conductor/rc-gate.json. For findings of the noisy scanners and about the whole repository only.
  hardening-verdict.py confirm <repository>
      For a person at a terminal: shows every proposed reason and moves the confirmed ones to exceptions.
  hardening-verdict.py confirm <repository> --no-scan <X.Y.Z>
      For a person at a terminal: asks who releases exactly this version without a Code Hardener scan, and why, and
      writes that as no_scan. The release gate then says so in the release. It waives no finding.

The rule, for findings of critical, high, medium or unknown severity, whatever status Code Hardener gives them:
  fix          in a file of the repository: the build does not pass until it is fixed, or a person listed an exception
  unplaced     its file cannot be found in the repository, or a secrets scanner names no file: the same
  needsReason  from a scanner in NOISY_SCANNERS: does not pass without a written reason, proposed or confirmed
  repository   about the whole repository (no file): passes, but the release gate refuses it until it is fixed or a
               person listed an exception
The score is shown and decides nothing. A reason holds for the findings its writer saw: their files, titles, lines and
code. When a line only moves, the reason is asked for again; that is on purpose, because nothing shows that it is the same
finding. A secret is excepted one by one. Every exception names the person who confirmed it (confirmed_by). Exceptions are
read from the commit, as in the release gate; proposed reasons from the working tree, because they waive nothing there.
`confirm` asks at a terminal, which keeps an agent that follows its instructions out. It is no proof of a person: a program
can open a terminal of its own or write the file.
When there is no state file to record the verdict in, or two name a run, `check` says so and ends with exit 1.
result: "pass"; "open" (exit 3): `missing` says what; "no_result" (exit 4): the scan failed, is of other code, a project
file is not committed, or its findings do not add up, so it proves nothing.
"""
import argparse
import datetime
import functools
import hashlib
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from urllib.parse import quote

sys.dont_write_bytecode = True
HERE = os.path.dirname(os.path.abspath(__file__))
CONFIG_FILE = ".conductor/rc-gate.json"
BLOCKING = ("critical", "high", "medium")
KNOWN_SEVERITIES = BLOCKING + ("low", "info")
# Heuristic scanners whose findings are mostly false alarms. They are never left out: each group needs a written reason.
NOISY_SCANNERS = ("deepeval", "keploy", "threatmodel", "typos", "selenium-gen")
SECRETS_SCANNERS = ("gitleaks", "trufflehog", "detect-secrets", "secretlint", "ggshield", "whispers")
QUALITY_LEVELS = ("excellent", "good", "moderate", "poor", "critical")  # "unknown": the scan assessed nothing
PAGE_SIZE = 5000
SCAN_ID = re.compile(r"(?!(?i:null|none|undefined)\Z)[A-Za-z0-9_-]{1,100}")  # jq and a script print those words for an id that is not there
# What another scanner says about a secret: the weakness, words for one that lies open, or nothing but its name. A bare "token" is none.
SECRET_CWE = re.compile(r"(?i)(?:\bCWE-|\A\W*)0*(?:259|321|798)(?!\d)")
SECRET_WORDS = r"(?:secrets?|credentials?|passwords?|passwd|(?:api|access|private|secret|encryption)[\s_-]*keys?(?:[\s_-]+id)?(?:[\s_-]+value)?|(?:api|access|auth|bearer|jwt|refresh|secret)[\s_-]*tokens?|(?:slack|discord|teams)[\s_-]+(?:incoming[\s_-]+)?web[\s_-]*hooks?(?:[\s_-]+urls?)?)"
SAYS_SECRET = re.compile(rf"(?i)(?<![a-z])(?:hard[\s_-]*coded|exposed|leaked|committed|embedded)(?:[\s_-]+[a-z]+){{0,2}}?[\s_-]+{SECRET_WORDS}(?![a-z])"
                         rf"|(?<![a-z]){SECRET_WORDS}[\s_-]+(?:was |were |is |are )?(?:detected|found|leak(?:ed)?|exposed|hard[\s_-]*coded|in[\s_-]+(?:the[\s_-]+)?(?:source|code|repo(?:sitory)?))(?![a-z])"
                         rf"|\A\s*(?:secrets?|credentials?)\s*\Z|\bsecrets\.(?:security|gitleaks)\."
                         rf"|\A\s*(?!.*\b(?:without|lacks|manage|reading)[\s_-]+{SECRET_WORDS}\s*\Z)(?!.*\b(?:no|missing|weak|unused|expired|invalid)\b)(?:[a-z0-9]+[\s_-]+){{1,4}}?(?:{SECRET_WORDS}|pat)\s*\Z|\A\s*(?:private[\s_-]*key|(?=[a-z\s_-]*hook){SECRET_WORDS})\s*\Z")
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
    return (str(row.get("scanner") or "unnamed").lower(), str(row.get("ruleId") or ""),
            severity_of(row) if severity_of(row) in KNOWN_SEVERITIES else "unknown")


def is_secret(row):
    """Whether a finding is a secret, which only a person excepts, and one by one: every finding of SECRETS_SCANNERS, and one
    of another scanner that stops the build and says so. The release gate asks here, too."""
    scanner = str(row.get("scanner") or "").strip().lower()
    if scanner in SECRETS_SCANNERS:
        return True
    if scanner in NOISY_SCANNERS or severity_of(row) in ("low", "info"):
        return False
    return bool(SECRET_CWE.search(str(row.get("cwe") or ""))
                or any(SAYS_SECRET.search(" ".join(str(row.get(k) or "").split())) for k in ("title", "ruleId", "category", "type")))


def named(value):
    """Whether confirmed_by names somebody, or a reason says something: a letter or digit that can be seen. The four fillers count as letters, but show nothing."""
    return isinstance(value, str) and any(c.isalnum() and c not in "\u115f\u1160\u3164\uffa0" for c in value)


def content_of(row):
    """What tells a finding from another of the same rule: file, title, line and code; its text when it has neither of these."""
    line, code = str(row.get("lineNumber") or ""), str(row.get("codeSnippet") or "")
    return [re.sub(r"\A/scan-target/", "", str(row.get("filePath") or "")), str(row.get("title") or ""), line, code,
            "" if line or code else str(row.get("description") or "")]


def groups(rows):
    """{codehardener-group:<scanner>:<rule>:<severity>:<count>#<hash of their content>: rows}: the findings of one scanner,
    rule and severity. A new scan gives every finding a new id; this key stays while the findings do."""
    by_id = {}
    for row in rows:
        by_id.setdefault(group_id(row), []).append(row)
    out = {}
    for (scanner, rule, severity), members in by_id.items():
        digest = hashlib.sha256(json.dumps(sorted(map(content_of, members))).encode()).hexdigest()[:16]
        name = ":".join(quote(part, safe="", errors="backslashreplace") for part in (scanner, rule, severity))
        out[f"codehardener-group:{name}:{len(members)}#{digest}"] = members
    return out


def kind_of(row, root, scanner_root):
    """fix, unplaced, needsReason or repository; None for a finding of low or info severity that is no secret."""
    severity, scanner = severity_of(row), str(row.get("scanner") or "").lower()
    if severity in KNOWN_SEVERITIES and severity not in BLOCKING and not is_secret(row):
        return None
    if scanner in NOISY_SCANNERS:
        return "needsReason"
    name = row.get("filePath")
    if host_file(name, root, scanner_root):
        return "fix"
    if name in (None, "") and scanner and not is_secret(row):
        return "repository"
    return "unplaced"


def judge(rows, root, scanner_root, config):
    """The rule for complete findings. config: the content of CONFIG_FILE."""
    confirmed = {e["finding"] for e in entries(config, "exceptions")}
    proposed = {e["finding"] for e in entries(config, "proposed_exceptions")}
    kinds = {"fix": [], "unplaced": [], "needsReason": [], "repository": []}
    out = {k: [] for k in kinds}
    out.update(excepted=[], proposed=[], used=set())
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
            by = {id(r): key if key in confirmed and not is_secret(r) else f"codehardener:{r.get('id')}" for r in group}
            left = [r for r in group if by[id(r)] not in confirmed]
            out["used"] |= {by[id(r)] for r in group} & confirmed
            entry = {"key": key, "kind": kind, "severity": group_id(group[0])[2], "scanner": text(group[0].get("scanner")),
                     "rule": text(group[0].get("ruleId")), "title": text(group[0].get("title")), "count": len(left),
                     "where": [text(r.get("filePath"), 200) + (f":{r['lineNumber']}" if type(r.get("lineNumber")) is int and r["lineNumber"] else "")
                               for r in left[:SHOWN]],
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
    An exception counts only with the name of the person who confirmed it."""
    listed = config.get(name) if isinstance(config, dict) else None
    return [e for e in (listed if isinstance(listed, list) else [])
            if isinstance(e, dict) and isinstance(e.get("finding"), str) and named(e.get("reason"))
            and (name != "exceptions" or named(e.get("confirmed_by")))]


def used_exceptions(config, findings):
    """What the verdict keeps of the exceptions it used: their findings, and a hash of the whole entries. The release gate
    computes it again from the settings it reads, so an exception that was withdrawn or changed since then shows."""
    used = sorted([e["finding"], e["reason"], e["confirmed_by"]] for e in entries(config, "exceptions") if e["finding"] in findings)
    return {"findings": sorted({u[0] for u in used}), "digest": hashlib.sha256(json.dumps(used).encode()).hexdigest()}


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


def nothing_ran(scan):
    """Whether the scan lists its scanners and none of them succeeded."""
    results = scan.get("scannerResults")
    return isinstance(results, list) and results != [] and not any(isinstance(r, dict) and r.get("status") == "success" for r in results)


def score_problem(scan):
    """Why the scan's score or quality level does not show that it assessed the code, or None."""
    if not count(scan.get("score")) or scan["score"] > 1000:
        return "the scan has no valid score"
    if scan.get("qualityLevel") not in QUALITY_LEVELS:
        return "the scan has no known quality level, so nothing shows that it assessed the code"
    return None


def count_problem(scan, rows):
    """Why the scan's own count by severity does not fit the findings in its list, or None."""
    by_severity = scan.get("findingsCount")
    if isinstance(by_severity, dict) and by_severity and all(count(v) for v in by_severity.values()):
        still_open = sum(str(r.get("status") or "open") == "open" for r in rows)
        if sum(by_severity.values()) not in (len(rows), still_open):
            return f"the scan states {sum(by_severity.values())} findings, but its list holds {len(rows)}"
    return None


def read_scan(scan_id):
    """(scan, every finding of it). NoResult when it is not complete."""
    scan = get(f"/api/v1/scans/{scan_id}").get("data")
    if not isinstance(scan, dict):
        raise NoResult("the scan could not be read")
    if scan.get("status") != "completed":
        raise NoResult(f"scan status: {text(scan.get('status'), 40) or 'unknown'}")
    if why := score_problem(scan):
        raise NoResult(why)
    if nothing_ran(scan):
        raise NoResult("none of the scan's scanners succeeded, so it found nothing because it looked at nothing")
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
    if why := count_problem(scan, rows):
        raise NoResult(why)
    return scan, rows


# ---------- the repository ----------

def git(root, *args):
    p = subprocess.run(["git", "-C", root, "-c", "core.fsmonitor=false", "-c", "core.quotePath=false", *args], capture_output=True)
    return p.stdout.decode("utf-8", "surrogateescape") if p.returncode == 0 else None


@functools.lru_cache(maxsize=None)
def gate():
    return load("rc-gate")


def own_record(name):
    """Whether a file is a record that a run writes about itself, so that a change there is no change of the scanned code.
    The release gate's list, each file by name, and the settings with the exceptions, which are committed after the scan."""
    return name in (CONFIG_FILE, "conductor-last-status.txt") or gate().exempt(name)


def changed_since(root, commit):
    """The files under root that are not as in `commit`, committed or not, without own_record; None when git cannot say. A file that an
    index flag or .git/info/exclude hides from git status is one, whatever it holds. A link is no record, except for the state file."""
    if not isinstance(commit, str) or not re.fullmatch(r"[0-9a-f]{40}(?:[0-9a-f]{24})?", commit):
        return None
    lists = [git(root, "diff", "--no-ext-diff", "--no-textconv", "--name-only", "--no-renames", "--relative", "--ignore-submodules=none", "-z", commit, "--"),
             git(root, "ls-files", "--others", "--exclude-standard", "-z")]
    flags = git(root, "ls-files", "-v", "-z")
    # Without the user's own exclude file, once with and once without .git/info/exclude.
    ignored, all_new = (git(root, "-c", f"core.excludesFile={os.devnull}", "ls-files", "--others", how, "-z")
                        for how in ("--exclude-standard", "--exclude-per-directory=.gitignore"))
    if None in (*lists, flags, ignored, all_new):
        return None
    names = {n for part in lists for n in part.split("\0")} | (set(all_new.split("\0")) - set(ignored.split("\0")))
    names |= {e[2:] for e in flags.split("\0") if e[:1].islower() or e[:1] == "S"}
    return sorted(n for n in names - {""} if not own_record(n) or (n not in gate().STATE_FILES and os.path.islink(os.path.join(root, n))))


def committed_config(root):
    """CONFIG_FILE of the commit, {} without one: the version that the release gate reads."""
    raw = git(root, "show", f"HEAD:./{CONFIG_FILE}")
    try:
        data = json.loads(raw) if raw is not None else {}
    except (ValueError, RecursionError):
        data = None
    if not isinstance(data, dict):
        sys.exit(f"hardening-verdict.py: the committed {CONFIG_FILE} is not a JSON object; repair it first")
    return data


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
    try:
        put_object(path, data)
    except OSError as exc:
        sys.exit(f"hardening-verdict.py: not saved: {path} cannot be written ({exc.strerror}). Make its folder writable, then run this again")


def put_object(path, data):
    path = os.path.realpath(path)
    body = json.dumps(data, indent=2, ensure_ascii=False)
    if re.search("[\ud800-\udfff]", body):  # half of a character: only its escape can be written
        body = json.dumps(data, indent=2)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    if os.path.exists(path):
        fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path), prefix=".hardening-")
        out = os.fdopen(fd, "w", encoding="utf-8")
    else:  # a new file gets the permissions that the umask gives any new file
        tmp = os.path.join(os.path.dirname(path), f".hardening-{os.urandom(8).hex()}")
        out = open(tmp, "x", encoding="utf-8")
    try:
        with out:
            out.write(body + "\n")
        if os.path.exists(path):
            shutil.copymode(path, tmp)
        os.replace(tmp, path)
    except BaseException:
        os.unlink(tmp)
        raise


def read_state(root):
    """(file name, content) of the state file that the release gate reads, (None, {}) without one. The gate's own function chooses it."""
    found = gate().present_state(Path(root))
    if found and found.problem:
        sys.exit(f"hardening-verdict.py: the verdict is not saved: {found.problem}")
    return (found.file, found.state if found.state is not None else found.other) if found else (None, {})


def record(root, verdict):
    name, state = read_state(root)
    if name is None:
        sys.exit(f"hardening-verdict.py: the verdict ({verdict['result']}) is not saved: there is no state file of a run. Copy the run's state file "
                 "back, or, when the project never had a run, write a conductor-state.json with {} in it, list that file in the file that `git rev-parse --git-path info/exclude` names and do not commit it; then run this again")
    path = os.path.join(root, name)
    hardening = state.get("hardening") if isinstance(state.get("hardening"), dict) else {}
    hardening["lastScanId"] = verdict["scanId"]
    kept = {k: verdict[k] for k in ("result", "scanId", "reason", "commit", "score", "total", "missing", "exceptions") if k in verdict}
    if verdict["result"] != "no_result":
        kept.update(repository=[{k: e[k] for k in ("key", "severity", "title")} for e in verdict["repository"]],
                    proposed=[{k: e[k] for k in ("key", "kind", "severity", "title")} for e in verdict["proposed"]])
    hardening["verdict"] = {
        **kept, "checkedAt": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}
    state["hardening"] = hardening
    write_object(path, state)


# ---------- commands ----------

def sentence(entry):
    return f"{entry['count']} {entry['severity']} from {entry['scanner'] or 'an unnamed scanner'}, rule {entry['rule'] or '(none)'}: {entry['title']}"


def missing_of(judged):
    say = {"fix": "fix", "unplaced": "find the file and fix", "needsReason": "fix, or propose a reason for"}
    return [f"{word} {sentence(e)}" for kind, word in say.items() for e in judged[kind]]


def scan_of_state(root):
    hardening = read_state(root)[1].get("hardening")
    return hardening.get("lastScanId") if isinstance(hardening, dict) else None


def check(a):
    scan_id = scan_of_state(a.repository) if a.scan is None else a.scan
    try:
        if not isinstance(scan_id, str) or not SCAN_ID.fullmatch(scan_id):
            raise NoResult("no scan is recorded: a scan is needed" if a.scan is None else "this is no scan id")
        if git(a.repository, "rev-parse", "--verify", "--quiet", "HEAD^{commit}") is None:
            raise NoResult("the project is no git repository with a commit, and the hardening loop needs one to tie a scan to the code")
        scan, rows = read_scan(scan_id)
        commit = scan.get("commit")
        changed = changed_since(a.repository, commit)
        if changed is None:
            raise NoResult("the scan names no commit of this repository, so it is not tied to the code: a new scan is needed")
        if changed:
            raise NoResult(f"{len(changed)} file(s) are not as in the scanned commit ({', '.join(text(n, 100) for n in changed[:5])}"
                           f"{', ...' if len(changed) > 5 else ''}): commit or undo what is not committed; a new scan is needed for changed code. "
                           "When git status does not show a file, it is flagged assume-unchanged or skip-worktree (git update-index --no-assume-unchanged "
                           "--no-skip-worktree <file> clears that) or listed in .git/info/exclude (list it in .gitignore instead)")
    except NoResult as why:
        answer = {"result": "no_result", "scanId": scan_id if isinstance(scan_id, str) and SCAN_ID.fullmatch(scan_id) else None, "reason": str(why)}
        # A new scan ends what an older one proved. Asking again about the old one does not, and neither does a start that made no scan.
        if a.scan is not None and (SCAN_ID.fullmatch(a.scan) or not scan_of_state(a.repository)):
            try:
                print(json.dumps(answer), flush=True)
            finally:  # also when nobody reads the answer: the older verdict must not stay
                record(a.repository, answer)
        else:
            print(json.dumps(answer))
        return 4
    local, committed = read_object(os.path.join(a.repository, CONFIG_FILE), CONFIG_FILE), committed_config(a.repository)
    config = {"exceptions": committed.get("exceptions"), "proposed_exceptions": local.get("proposed_exceptions")}
    judged = judge(rows, a.repository, a.scanner_path, config)
    verdict = {"result": "pass" if judged["pass"] else "open", "scanId": scan_id, "commit": commit, "score": scan["score"],
               "total": len(rows), "missing": missing_of(judged),
               "beforeRelease": [f"fix, or have a person confirm an exception for, {sentence(e)}" for e in judged["repository"] + judged["proposed"]],
               "exceptions": used_exceptions(config, judged["used"]), **{k: judged[k] for k in ("repository", "proposed", "excepted")}}
    if not judged["pass"] and local.get("exceptions") != committed.get("exceptions"):
        verdict["missing"].append(f"commit {CONFIG_FILE}: only the exceptions of the commit count, and this file has others")
    record(a.repository, verdict)
    lists = {**{k: v for k, v in verdict.items() if isinstance(v, list)}, **{k: judged[k] for k in ("fix", "unplaced", "needsReason")}}
    shown = {k: [({x: y for x, y in e.items() if x != "ids"} if isinstance(e, dict) else e) for e in v[:SHOWN]] for k, v in lists.items()}
    print(json.dumps({**verdict, **shown, "counts": {
        **{k: sum(e["count"] for e in judged[k]) for k in ("fix", "unplaced", "needsReason", "repository", "proposed", "excepted")}}}))
    return 0 if judged["pass"] else 3


def propose(a):
    a.rule = "" if a.rule == "(none)" else a.rule  # as sentence() shows a finding without one
    if not named(a.reason):
        sys.exit("hardening-verdict.py: the reason needs at least one letter or digit")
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
    if a.no_scan is not None:
        return confirm_no_scan(a.no_scan, path, config)
    proposed = entries(config, "proposed_exceptions")
    if not proposed:
        print("No reason is proposed.")
        return 0
    name = input("Your name, recorded with every reason you confirm: ").strip()
    if not named(name):
        sys.exit("hardening-verdict.py: no name, nothing was confirmed")
    done = []
    hardening = read_state(a.repository)[1].get("hardening")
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


def confirm_no_scan(version, path, config):
    if not gate().SEMVER.fullmatch(version):
        sys.exit("hardening-verdict.py: --no-scan takes the exact version of the release, X.Y.Z. Nothing was written")
    print(f"Release {version} without a Code Hardener scan. The release will say so, with your name and your reason.")
    name = input("Your name: ").strip()
    if not named(name):
        sys.exit("hardening-verdict.py: no name, nothing was written")
    reason = input("Why no scan takes place: ").strip()
    if not named(reason):
        sys.exit("hardening-verdict.py: no reason, nothing was written")
    write_object(path, {**config, "no_scan": {"version": version, "reason": reason, "confirmed_by": name}})
    print(f"\nWritten. Commit {CONFIG_FILE} and run the release gate again.")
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
        else:
            p.add_argument("--no-scan", metavar="X.Y.Z")
        if name == "propose":
            for option in ("--scanner", "--rule", "--reason"):
                p.add_argument(option, required=True)
    argv = sys.argv[1:]
    for option in ("--scanner", "--rule", "--reason"):  # their values come from the scan and can begin with a dash
        if option in argv[:-1]:
            at = argv.index(option)
            argv[at:at + 2] = [f"{option}={argv[at + 1]}"]
    a = ap.parse_args(argv)
    if not os.path.isdir(a.repository) or not os.path.isabs(getattr(a, "scanner_path", "/")):
        ap.error("the repository must be a directory, and the path that the scanner sees absolute")
    a.repository = os.path.abspath(a.repository)
    if hasattr(a, "scanner_path"):
        a.scanner_path = a.scanner_path.rstrip("/")
    try:
        code = a.run(a)
        sys.stdout.flush()
    except BrokenPipeError:
        os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())  # or Python complains once more at its end
        sys.exit("hardening-verdict.py: the answer could not be printed, because nothing read it to the end; run this again")
    except OSError as exc:
        sys.exit(f"hardening-verdict.py: stopped: {exc.filename or 'a file or program'}: {exc.strerror}")
    sys.exit(code)


if __name__ == "__main__":
    main()
