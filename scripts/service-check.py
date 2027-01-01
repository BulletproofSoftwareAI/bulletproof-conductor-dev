#!/usr/bin/env python3
"""service-check.py: can this run use Code Hardener and the second-model reviewer? Asked once, at the start.

Usage:  service-check.py --project-root DIR --mode interactive|unattended [--validator PATH]

PATH is conductor-kernel's scripts/gemini-validate.sh, which sends the reviewer one small question
(--check). Code Hardener gets the health request of scripts/codehardener-curl.sh, without a key: that it
answers does not show that it accepts the key. A kernel that cannot record a spec-alignment verdict is named, too.

Output: a SERVICE-CHECK line for each service, a NOT-VERIFIED line for each one that cannot be used, then
ASK-SERVICES: yes|no and SERVICE_CHECK=<object for conductor-state.json>. It writes no file and decides no gate.
Exit: 0 checked, whatever the result; 2 usage error.
"""
import argparse
import datetime
import json
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
MISSING = {
    "codehardener": "the security scans of Code Hardener: not verified in this run; the hardening gate and the release stay closed without them",
    "second_reviewer": "the second-model validation of each step: not verified in this run; the release gate stays closed without it",
}


def run(command, limit):
    """(exit status, output). A program that does not start or does not end is a failure with a reason."""
    try:
        done = subprocess.run(command, stdin=subprocess.DEVNULL, capture_output=True, timeout=limit)
    except subprocess.TimeoutExpired:
        return 124, f"SUMMARY: no answer within {limit} s"
    except OSError as e:
        return 127, f"SUMMARY: could not be started ({e.strerror})"
    return done.returncode, (done.stdout + b"\n" + done.stderr).decode("utf-8", "replace")


def reason(text, otherwise):
    """One printable line: the SUMMARY of the output when it has one."""
    found = [one[8:] for one in text.splitlines() if one.startswith("SUMMARY:")]
    return " ".join("".join(c if c.isprintable() else " " for c in (found or [otherwise])[0]).split())[:300]


def codehardener():
    tool = os.path.join(HERE, "codehardener-curl.sh")
    code, text = run(["bash", tool, "health"], 30)
    if code == 0:
        return {"status": "ok"}
    lines = [one for one in text.splitlines() if one.strip()]
    return {"status": "unavailable", "reason": reason(text, lines[-1] if code == 2 and lines else "the health request got no answer")}


def second_reviewer(validator, project):
    if not validator or not os.path.isfile(validator):
        return {"status": "unavailable", "reason": "gemini-validate.sh of conductor-kernel was not found"}
    code, text = run(["bash", validator, "--check", project], 120)
    if code == 0:
        return {"status": "ok"}
    if code == 2 and "SUMMARY: usage:" in text:  # a conductor-kernel without --check: nothing is known
        return {"status": "unknown", "reason": "this conductor-kernel cannot check its reviewer; update it"}
    return {"status": "unavailable", "reason": reason(text, f"it ended with exit {code}")}


def too_old(validator):
    """A conductor-kernel whose review-budget.py has no --verdict: no STANDARD or MAJOR run gets past Phase 2 with it."""
    try:
        with open(os.path.join(os.path.dirname(validator), "review-budget.py"), encoding="utf-8") as fh:
            return bool(validator) and "--verdict" not in fh.read()
    except OSError:
        return False


def main():
    ap = argparse.ArgumentParser(allow_abbrev=False)
    ap.add_argument("--project-root", required=True)
    ap.add_argument("--mode", required=True, choices=("interactive", "unattended"))
    ap.add_argument("--validator", default="")
    args = ap.parse_args()
    if not os.path.isdir(args.project_root):
        ap.error("--project-root is not a folder")
    result = {"at": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
              "codehardener": codehardener(),
              "second_reviewer": second_reviewer(args.validator, os.path.abspath(args.project_root))}
    for name in MISSING:
        one = result[name]
        print(f"SERVICE-CHECK {name}: {one['status']}" + (f": {one['reason']}" if "reason" in one else ""))
    missing = [name for name in MISSING if result[name]["status"] == "unavailable"]
    for name in missing:
        print(f"NOT-VERIFIED {MISSING[name]}")
    old = too_old(args.validator)
    if old:
        print("NOT-VERIFIED spec alignment: conductor-kernel is older than 0.7.2 and cannot record the reviewer's verdict; "
              "Phase 3 of a STANDARD or MAJOR run stays closed. Update conductor-kernel first")
    print(f"ASK-SERVICES: {'yes' if (missing or old) and args.mode == 'interactive' else 'no'}")
    print("SERVICE_CHECK=" + json.dumps(result))


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8", errors="backslashreplace")
    main()
