#!/usr/bin/env python3
"""findings-in-repository.py <repository> <repository as the scanner sees it> [--severities a,b] [--exclude-scanners a,b]

Reads Code Hardener's answer to GET /api/v1/scans/<id>/findings on stdin and prints one JSON object:
  total     the number of open findings that Code Hardener states
  fix       findings whose file is below the repository once symlinks are resolved, with `hostFile`, its path there
  outside   all others, also those without a file, with a folder, in a repository inside this one, or in a .git directory (hooks there run as commands): they are
            for the operator, and nobody edits their files
  leftOut   how many the options left out: {"severity": N, "scanner": N}. An unknown severity is never left out.
  withoutId how many of all these have no id, or one that an earlier row had: they do not count as findings
  notShown  how many did not fit into the output. The ones to fix come first, the most severe before the others.
  policy    the options, so that a reader can see which findings were asked for
All findings are accounted for only when total = fix + outside + leftOut + notShown - withoutId.

An answer without a list of findings and their total is an error (exit 1), never "no findings".
File names come from the scanned repository, so they are compared here and never become part of a shell command.
The check protects against those names, not against something that changes the folder at the same time.
"""
import argparse
import json
import os
import sys

SEVERITIES = ["critical", "high", "medium", "low", "info"]
FIELDS = ("id", "filePath", "lineNumber", "severity", "scanner", "title", "description", "fixDescription")
MAX_TEXT = 400
MAX_OUTPUT = 24000  # an agent's shell tool cuts longer output


def no_plain_text(name):
    """True for a name with a control character (a line break, for example) or one that is no valid text."""
    return any(ord(c) < 32 or ord(c) == 127 or 0xD800 <= ord(c) < 0xE000 for c in name)


def inner_repository(root, path):
    """True for a path in a git repository inside `root` (a submodule, a nested or a bare one). Its commits are not those
    of `root`, and its own settings can name commands that git runs: so it is recognised without git."""
    folder = os.path.dirname(path)
    while folder.startswith(root + "/"):
        if os.path.lexists(folder + "/.git") or (os.path.isfile(folder + "/HEAD") and (
                os.path.lexists(folder + "/commondir") or all(os.path.isdir(f"{folder}/{d}") for d in ("objects", "refs")))):
            return True
        folder = os.path.dirname(folder)
    return False


def host_file(name, root, scanner_root):
    """The path of a reported file below the repository, symlinks resolved, or None when it is not there."""
    if not isinstance(name, str) or not name or no_plain_text(name):
        return None
    # Code Hardener scans a copy at /scan-target, and opengrep reports its paths there.
    for prefix in (scanner_root + "/", "/scan-target/"):
        if name.startswith(prefix):
            name = name[len(prefix):].lstrip("/")
            break
    real = os.path.realpath(root)
    path = os.path.realpath(os.path.join(root, name))
    inside = path[len(real) + 1:]
    if not path.startswith(real + "/") or no_plain_text(inside) or ".git" in f"{name}/{inside}".lower().split("/"):
        return None
    if (os.path.exists(path) and not os.path.isfile(path)) or inner_repository(real, path):
        return None
    return f"{root}/{inside}"


def main():
    names = lambda text: [n.strip().lower() for n in text.split(",") if n.strip()]
    ap = argparse.ArgumentParser()
    ap.add_argument("repository")
    ap.add_argument("scanner_path")
    ap.add_argument("--severities", type=names, default=SEVERITIES)
    ap.add_argument("--exclude-scanners", type=names, default=[])
    a = ap.parse_args()
    if not all(os.path.isabs(p) and p.strip("/") for p in (a.repository, a.scanner_path)) or not os.path.isdir(a.repository):
        ap.error("both paths must be absolute, and the repository a directory")
    try:
        answer = json.load(sys.stdin)
        rows, total = answer["data"], answer["meta"]["total"]
        if type(rows) is not list or type(total) is not int or total < len(rows) or not all(type(r) is dict for r in rows):
            raise ValueError
    except (KeyError, TypeError, ValueError):
        sys.exit("findings-in-repository.py: the answer has no list of findings with their total; this scan has no result")
    left, kept = {"severity": 0, "scanner": 0}, []
    ids = [r.get("id") for r in rows]
    distinct = len({str(i) for i in ids if type(i) in (str, int) and i != ""})
    for row in rows:
        severity = str(row.get("severity")).lower()
        if str(row.get("scanner")).lower() in a.exclude_scanners:
            left["scanner"] += 1
        elif severity in SEVERITIES and severity not in a.severities:
            left["severity"] += 1
        else:
            shown = {k: row.get(k) for k in FIELDS}
            for k, v in shown.items():
                if isinstance(v, str):
                    shown[k] = v[: None if k == "filePath" else MAX_TEXT].encode("utf-8", "replace").decode()
            path = host_file(row.get("filePath"), a.repository.rstrip("/"), a.scanner_path.rstrip("/"))
            rank = SEVERITIES.index(severity) if severity in SEVERITIES else 0
            kept.append((path is None, rank, {**shown, "hostFile": path} if path else shown))
    kept.sort(key=lambda k: k[:2])
    out = {"policy": ",".join(a.severities) + "|" + ",".join(a.exclude_scanners), "total": total, "leftOut": left, "notShown": 0, "withoutId": len(rows) - distinct, "fix": [], "outside": []}
    size = 0
    for is_outside, _, row in kept:
        size += len(json.dumps(row)) + 2
        if size > MAX_OUTPUT and (out["fix"] or out["outside"]):
            out["notShown"] += 1
        else:
            out["outside" if is_outside else "fix"].append(row)
    print(json.dumps(out))


if __name__ == "__main__":
    main()
