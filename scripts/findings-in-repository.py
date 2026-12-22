#!/usr/bin/env python3
"""findings-in-repository.py <repository> <repository as the scanner sees it>

Reads Code Hardener's answer to GET /api/v1/scans/<id>/findings on stdin and prints {"total": N, "fix": [...], "outside": [...]}.
An answer without a list of findings and their total is an error (exit 1), never "no findings".
"fix" has the findings whose file is below the repository once symlinks are resolved, with `hostFile`, its real path.
"outside" has all others, also those without a file and those in a .git directory (hooks there run as commands): they are for the operator, and nobody edits their files.
File names come from the scanned repository, so they are compared here and never become part of a shell command.
The check protects against those names, not against something that changes the folder at the same time.
"""
import json
import os
import sys


def host_file(name, root, scanner_root):
    """The real path of a reported file, or None when it is not below the repository."""
    if not isinstance(name, str) or not name or any(ord(c) < 32 or ord(c) == 127 for c in name):
        return None
    # Code Hardener scans a copy at /scan-target, and opengrep reports its paths there.
    for prefix in (scanner_root + "/", "/scan-target/"):
        if name.startswith(prefix):
            name = name[len(prefix):].lstrip("/")
            break
    path = os.path.realpath(os.path.join(root, name))
    in_git = ".git" in f"{name}/{path[len(root):]}".lower().split("/")
    return path if path.startswith(root + "/") and not in_git else None


def main():
    if len(sys.argv) != 3 or not all(os.path.isabs(a) and a.strip("/") for a in sys.argv[1:]) or not os.path.isdir(sys.argv[1]):
        sys.exit("usage: findings-in-repository.py <repository> <repository as the scanner sees it> (absolute paths)")
    root = os.path.realpath(sys.argv[1])
    try:
        answer = json.load(sys.stdin)
        rows, total = answer["data"], answer["meta"]["total"]
        if type(rows) is not list or type(total) is not int or total < len(rows) or not all(type(r) is dict for r in rows):
            raise ValueError
    except (KeyError, TypeError, ValueError):
        sys.exit("findings-in-repository.py: the answer has no list of findings with their total; this scan has no result")
    out = {"total": total, "fix": [], "outside": []}
    for row in rows:
        path = host_file(row.get("filePath"), root, sys.argv[2].rstrip("/"))
        out["fix" if path else "outside"].append({**row, "hostFile": path} if path else row)
    print(json.dumps(out, indent=2))


if __name__ == "__main__":
    main()
