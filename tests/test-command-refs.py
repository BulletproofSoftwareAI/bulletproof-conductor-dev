#!/usr/bin/env python3
"""test-command-refs.py — every dispatch id and kernel path in the shipped prose resolves.

commands/conduct.md, CLAUDE.md and agent-cards/*.json once named agents
`conductor-dev:architect`, `conductor-dev:builder`, ... but every agent's
frontmatter is `name: conductor-<x>`, so the qualified id is
`conductor-dev:conductor-<x>` (as the workflows already used). A Task dispatch as
written named agent types that do not exist.

B6: four /conduct subcommands ran `${CLAUDE_PLUGIN_ROOT}/../conductor-kernel/scripts/...`,
which exists only in a sibling-checkout layout; under a marketplace install the
kernel is not at ../conductor-kernel, so they failed with "No such file".

Checks:
  1. every `conductor-dev:<id>` in commands/, agents/, workflows/, agent-cards/,
     docs/, README.md and CLAUDE.md names an agent frontmatter `name:` or the
     `conduct` command;
  2. no shipped file reaches the kernel through `${CLAUDE_PLUGIN_ROOT}/../`.
  3. no command pre-approves an unscoped shell: `allowed-tools` once listed bare
     `Bash`, so every command the conductor chose to run (including one a
     prompt-injected diff or BRD talked it into) ran without a prompt. Each Bash
     entry must be `Bash(<prefix>)`, and the prefix may not be an interpreter,
     a downloader or a wildcard.
Exit 0 = all pass, 1 = any failure.
"""
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PASS = 0
FAIL = 0


def rec(name, ok, detail=""):
    global PASS, FAIL
    if ok:
        PASS += 1
        print(f"PASS: {name}")
    else:
        FAIL += 1
        print(f"FAIL: {name} {detail}")


names = set()
for p in sorted((ROOT / "agents").glob("*.md")):
    m = re.search(r"^name:\s*([A-Za-z0-9_-]+)\s*$", p.read_text(), re.M)
    if m:
        names.add(m.group(1))
commands = {p.stem for p in (ROOT / "commands").glob("*.md")}
valid = names | commands

files = []
for d in ("commands", "agents", "workflows", "agent-cards", "docs"):
    files += [p for p in (ROOT / d).rglob("*") if p.is_file() and p.suffix in (".md", ".js", ".json")]
files += [ROOT / "README.md", ROOT / "CLAUDE.md"]

bad = []
for p in files:
    if not p.is_file():
        continue
    for i, line in enumerate(p.read_text(errors="replace").splitlines(), 1):
        for ident in re.findall(r"conductor-dev:([A-Za-z0-9_-]+)", line):
            if ident not in valid:
                bad.append(f"{p.relative_to(ROOT)}:{i}:{ident}")
rec(f"every conductor-dev:<id> names one of {len(names)} agents or a command",
    not bad, "unresolved=" + ", ".join(bad[:40]) + (f" (+{len(bad) - 40} more)" if len(bad) > 40 else ""))

up = []
for p in ROOT.rglob("*"):
    if p.is_file() and ".git" not in p.parts and p.suffix in (".md", ".sh", ".json", ".js", ".py") \
            and "tests" not in p.relative_to(ROOT).parts[:1] and p.name != "CHANGELOG.md":
        for i, line in enumerate(p.read_text(errors="replace").splitlines(), 1):
            if "CLAUDE_PLUGIN_ROOT}/../" in line:
                up.append(f"{p.relative_to(ROOT)}:{i}")
rec("no shipped file reaches the kernel through ${CLAUDE_PLUGIN_ROOT}/../", not up, "sites=" + ", ".join(up))

import json

# Prefixes that are an arbitrary-code or arbitrary-network grant in practice.
OPEN_PREFIXES = {"", "*", "bash", "sh", "zsh", "env", "eval", "exec", "sudo", "xargs", "python", "python3", "node",
                 "perl", "ruby", "curl", "wget", "nc", "ssh", "git", "docker", "npx", "npm", "rm", "find"}


def unscoped(entry):
    """Why a Bash allowed-tools entry is too broad, or '' when it is scoped."""
    if entry == "Bash":
        return "bare Bash"
    m = re.fullmatch(r"Bash\((.*)\)", entry)
    if not m:
        return "not Bash(<prefix>)"
    prefix = re.sub(r"[:\s]*\*$", "", m.group(1)).strip()
    return "open prefix" if prefix in OPEN_PREFIXES else ""


broad, checked = [], 0
for p in sorted((ROOT / "commands").glob("*.md")):
    m = re.search(r"^allowed-tools:\s*(.*)$", p.read_text().split("\n---", 1)[0], re.M)
    if not m:
        continue
    try:
        tools = json.loads(m.group(1))
    except ValueError:
        tools = [x.strip() for x in m.group(1).split(",")]
    for entry in tools:
        if str(entry).startswith("Bash"):
            checked += 1
            why = unscoped(str(entry))
            if why:
                broad.append(f"{p.name}: {entry} ({why})")
rec(f"no command pre-approves an unscoped shell ({checked} Bash entries checked)", checked > 0 and not broad,
    "; ".join(broad) or "no Bash entry found to check")
for entry, want in (("Bash", True), ("Bash(*)", True), ("Bash(bash:*)", True), ("Bash(curl:*)", True),
                    ("Bash(git:*)", True), ("Bash(python3 *)", True), ("Bash(git diff:*)", False), ("Bash(mktemp)", False)):
    rec(f"the scope check {'rejects' if want else 'accepts'} {entry}", bool(unscoped(entry)) == want)

print(f"test-command-refs: {PASS} passed, {FAIL} failed")
sys.exit(0 if FAIL == 0 else 1)
