#!/usr/bin/env python3
"""findings-in-repository.py <repository> <repository as the scanner sees it>

Reads Code Hardener's answer to GET /api/v1/scans/<id>/findings on stdin and prints {"fix": [...], "outside": [...]}.
"fix" has the findings whose file is below the repository once symlinks are resolved, with `hostFile`, its real path.
"outside" has all others, also those without a file: they are for the operator, and nobody edits their files.
File names come from the scanned repository, so they are compared here and never become part of a shell command.
"""
import json
import os
import sys


def host_file(name, root, scanner_root):
    """The real path of a reported file, or None when it is not below the repository."""
    if not isinstance(name, str) or not name or any(ord(c) < 32 or ord(c) == 127 for c in name):
        return None
    if name.startswith(scanner_root + "/"):
        name = name[len(scanner_root) + 1:]
    path = os.path.realpath(os.path.join(root, name))
    return path if path.startswith(root + "/") else None


def main():
    if len(sys.argv) != 3 or not all(os.path.isabs(a) for a in sys.argv[1:]) or not os.path.isdir(sys.argv[1]):
        sys.exit("usage: findings-in-repository.py <repository> <repository as the scanner sees it> (absolute paths)")
    root = os.path.realpath(sys.argv[1])
    rows = json.load(sys.stdin)["data"]
    out = {"fix": [], "outside": []}
    for row in rows:
        path = host_file(row.get("filePath"), root, sys.argv[2].rstrip("/"))
        out["fix" if path else "outside"].append({**row, "hostFile": path} if path else row)
    print(json.dumps(out, indent=2))


if __name__ == "__main__":
    main()
