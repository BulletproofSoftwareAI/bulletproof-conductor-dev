#!/usr/bin/env python3
"""performance-size.py: does this run need the full performance phase, or the short concurrency check?

  performance-size.py --tier TIER [--tracker BRD-tracker.json] FILE [FILE ...]

FILE is the PRD, the BRD or another text that says what the product must do. Prints one JSON line:
  {"size": "full" | "short", "reason": "..."}

full   a file or a requirement of the tracker states a performance target (a time limit, a rate, a number of concurrent users, a
       percentile, an SLA, a size limit of a bundle or page, a heading about performance), the tracker has a requirement of the
       category "performance", or the tier is MAJOR.
short  none of that. The conductor-performance agent then does one concurrency check of the main write path. The step is not left out.

In doubt it is full: a file that cannot be read, no file, an unknown tier. It reads words, not meaning, so a sentence such as
"there is no latency target" also gives full. The time a program may take to start, its health check, the time in which failed
logins are counted or something expires, and the number of attempts after which a login is locked are no target.
"""

import argparse
import json
import re
import sys

TIERS = ("TRIVIAL", "MINOR", "STANDARD", "MAJOR", "CRITICAL")
NUMBER = r"\d[\d,._ ]*"
STARTING = re.compile(r"start(?:s|ed|ing)?[ -]?up|\bstarts?\b|\bready\b|health[ -]?(?:check|z)|/health|\breadiness\b|\bliveness\b", re.I)
COUNTING = re.compile(r"\b(?:failed|wrong|invalid|unsuccessful)\s+(?:\w+\s+)?(?:log-?ins?|sign-?ins?|attempts?|tries|passwords?|codes?)\b|\battempts?\b|\bexpir", re.I)
LOCKING = re.compile(r"\b(?:un)?lock|\bblock|\brefus|\breject|\bban(?:s|ned)?\b|\bcaptcha\b", re.I)
TIME = NUMBER + r"\s*(?:ms|milliseconds?|s|secs?|seconds?|minutes?|mins?)\b"
LIMIT = re.compile(r"(?:within|under|below|less than|at most|no more than|not more than|no longer than|maximum(?: of)?|max\.?|faster than|up to|<=?|≤)\s*"
                   + TIME + r"|" + TIME + r"\s*(?:or (?:less|faster|better|under|below|quicker)|at (?:the )?most|max(?:imum)?\b)", re.I)
RATE = re.compile(NUMBER + r"\s*(?:[a-z]+\s+){0,2}(?:per|/|a|each|every)\s*(?:s|secs?|seconds?|minutes?|mins?|hours?)\b|\b(?:rps|qps|tps)\b", re.I)
TARGETS = (
    ("a percentile", re.compile(r"\bp(?:50|75|90|95|99)\b|\bpercentile\b", re.I)),
    ("a size limit", re.compile(r"\b(?:bundles?|page (?:weight|size)|first load)\b.*?" + NUMBER + r"\s*(?:[km]i?b|kilobytes?|megabytes?)\b", re.I)),
    ("concurrent use", re.compile(NUMBER + r"\s*(?:[a-z]+\s+){0,2}(?:concurrent|simultaneous|parallel)|(?:concurrent|simultaneous)(?:ly)?\s+(?:[a-z]+\s+){0,3}" + NUMBER
                                  + r"|" + NUMBER + r"\s*(?:[a-z]+\s+){1,3}(?:at the same time|at once|concurrently|simultaneously)", re.I)),
    ("a performance word", re.compile(r"\blatency\b|\bthroughput\b|\bresponse times?\b|\bload[ -]test|\bSL[AO]s?\b|\bperformance (?:requirement|target|budget|goal)s?\b|\bscalab", re.I)),
    ("a heading about performance", re.compile(r"^\s*(?:#+|\d+(?:\.\d+)*\.?|\*\*)\s*(?:\d+(?:\.\d+)*\.?\s*)?[^.]{0,40}\bperformance\b", re.I)),
)


def target(line):
    """The kind of performance target in a line, or None."""
    for kind, pattern in TARGETS:
        if pattern.search(line):
            return kind
    for clause in re.split(r"(?<=[.;])\s+", line):
        if LIMIT.search(clause) and not STARTING.search(clause) and not COUNTING.search(clause):
            return "a time limit"
        if RATE.search(clause) and not (COUNTING.search(clause) and LOCKING.search(clause)):
            return "a rate"
    return None


def texts(value):
    """Every text in a value read from JSON."""
    if isinstance(value, str):
        yield " ".join(value.split())
    elif isinstance(value, (list, dict)):
        for inner in value.values() if isinstance(value, dict) else value:
            yield from texts(inner)


def decide(tier, files, tracker=None):
    if tier not in TIERS:
        return "full", f"unknown tier {tier!r}"
    if tier in ("MAJOR", "CRITICAL"):
        return "full", f"tier {tier}"
    if not files:
        return "full", "no text to read"
    for path in files:
        try:
            with open(path, encoding="utf-8") as fh:
                lines = fh.read().splitlines()
        except (OSError, ValueError) as exc:
            return "full", f"{path} cannot be read ({type(exc).__name__})"
        if not any(line.strip() for line in lines):
            return "full", f"{path} is empty"
        for number, line in enumerate(lines, 1):
            kind = target(line) or target(line + " " + "".join(lines[number:number + 1]).strip())  # a sentence can go on in the next line
            if kind:
                return "full", f"{path}:{number} states {kind}: {line.strip()[:160]}"
    if tracker:
        try:
            with open(tracker, encoding="utf-8") as fh:
                requirements = json.load(fh)["requirements"]
            found = [r.get("id", "?") for r in requirements if str(r.get("category")).lower() == "performance"]
            stated = [(r.get("id", "?"), kind, text) for r in requirements for key in ("title", "name", "description", "acceptance_criteria")
                      for text in texts(r.get(key)) for kind in [target(text)] if kind]
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
            return "full", f"{tracker} cannot be read ({type(exc).__name__})"
        if found:
            return "full", f"{tracker}: {found[0]} has the category performance"
        if stated:
            return "full", f"{tracker}: {stated[0][0]} states {stated[0][1]}: {stated[0][2][:160]}"
    return "short", "no performance target in " + ", ".join(files + ([tracker] if tracker else []))


def main(argv):
    parser = argparse.ArgumentParser(description="Size of the performance phase: full or short.")
    parser.add_argument("--tier", required=True)
    parser.add_argument("--tracker")
    parser.add_argument("files", nargs="*")
    given = parser.parse_args(argv)
    size, reason = decide(given.tier.upper(), given.files, given.tracker)
    print(json.dumps({"size": size, "reason": reason}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
