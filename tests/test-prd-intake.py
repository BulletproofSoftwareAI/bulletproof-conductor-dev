#!/usr/bin/env python3
"""test-prd-intake.py — `/conduct new --prd <path>` checks the PRD before anything starts.

THE HOLE. `/conduct new` took free text only. A PRD file was used only when the description
happened to name it, nothing compared it with the BRD template the conductor builds from, and a
PRD without section 3.6 ran on until Phase 1 asked a question no headless run can answer.

THE FIX UNDER TEST.
  1. scripts/prd-intake.py checks a Markdown PRD against schemas/prd-v1.sections.json, the
     required sections of the kernel's built-in BRD template, and names every missing or empty
     one. Exit codes: 0 pass, 1 sections missing/empty, 2 input refused, 3 internal error.
  2. It reads only a regular Markdown file inside the project: `..`, absolute paths elsewhere,
     symlinks that leave the project, missing, empty, binary, PDF/Word and FIFO inputs are refused
     without reading them.
  3. A UserPromptSubmit hook runs the same check on `/conductor-dev:conduct new --prd <path>` and
     blocks the prompt (exit 2) on failure; other prompts pass through untouched. A missing or
     empty Section 3.6 is a warning in both run modes, never a failure: unattended lists it to
     derive, interactive lists it to ask the operator.
  4. The section list matches the kernel template (when a kernel checkout is available), the
     state schema declares `prd_intake`, and commands/conduct.md stops before tier and state on
     a failed check.

Kernel checkout: $CONDUCTOR_KERNEL_ROOT, else ./.kernel-pinned (CI), else ../bulletproof-conductor-kernel.
With PRD_INTAKE_REQUIRE_KERNEL=1 a missing checkout fails instead of skipping.

Usage: python3 tests/test-prd-intake.py
Exit 0 = all pass.
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import runpy
import shlex
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts" / "prd-intake.py"
FIXTURE = ROOT / "tests" / "fixtures" / "prd" / "complete-prd.md"
SECTIONS = ROOT / "schemas" / "prd-v1.sections.json"
PASS = FAIL = SKIP = 0


def rec(name, ok, detail=""):
    global PASS, FAIL
    if ok:
        PASS += 1
        print(f"PASS: {name}")
    else:
        FAIL += 1
        print(f"FAIL: {name} {detail}".rstrip())


def skip(name, why):
    global SKIP
    SKIP += 1
    print(f"SKIP: {name} ({why})")


if not SCRIPT.is_file():
    rec("scripts/prd-intake.py exists", False, "missing")
    print(f"RESULT: test-prd-intake {PASS} passed, {FAIL} failed, {SKIP} skipped")
    sys.exit(1)

spec = importlib.util.spec_from_file_location("prd_intake", SCRIPT)
pi = importlib.util.module_from_spec(spec)
spec.loader.exec_module(pi)


RUN_MODE_VARS = ("CONDUCTOR_UNATTENDED", "CLAUDE_CODE_SESSION_ATTENDED", "CLAUDE_CODE_ENTRYPOINT",
                 "CLAUDE_CODE_SESSION_ID")


def clean_env(**extra):
    """The test's environment with no run-mode signal (the hook reads the run mode), plus extra."""
    env = {k: v for k, v in os.environ.items() if k not in RUN_MODE_VARS}
    env.update(extra)
    return env


def run(args, cwd, stdin=None, timeout=20, env=None):
    p = subprocess.run([sys.executable, str(SCRIPT)] + args, cwd=str(cwd), input=stdin,
                       capture_output=True, text=True, timeout=timeout, env=env or clean_env())
    return p.returncode, p.stdout, p.stderr


def hook(prompt, cwd, run_cwd=None, env=None):
    payload = json.dumps({"hook_event_name": "UserPromptSubmit", "prompt": prompt, "cwd": str(cwd)})
    return run(["hook"], run_cwd or cwd, stdin=payload, env=env)


sections_doc = json.loads(SECTIONS.read_text())
sections = sections_doc["sections"]
complete = FIXTURE.read_text()
labels = [pi.section_label(s) for s in sections]

work = Path(tempfile.mkdtemp(prefix="prd-intake-test-"))
try:
    proj = work / "project"
    proj.mkdir()
    outside = work / "outside"
    outside.mkdir()
    # A complete, valid PRD OUTSIDE the project: if any trick made the checker read it, the
    # check would PASS, so every refusal below is a real refusal, not a section failure.
    (outside / "PRD.md").write_text(complete + "\nOUTSIDE-SENTINEL-7f3a\n")
    (proj / "PRD.md").write_text(complete)

    # ------------------------------------------------------------ section list
    rec("section list is prd/v1 with 66 required sections", sections_doc.get("template_id") == "prd/v1"
        and len(sections) == 66, f"got {len(sections)}")
    for want in ("Document Control", "1. Executive Summary", "3.6 Intent Engineering", "3.6.1 Objectives",
                 "3.6.2 Trade-Off Rules", "3.6.3 Delegation Boundaries", "3.6.4 Hard Limits", "4.3.2 Security Requirements",
                 "12. Approvals"):
        rec(f"section list includes {want}", any(lbl.startswith(want) for lbl in labels))
    rec("bracketed placeholders (4.2.1 [Feature Area 1]) are not required",
        not any(s["title"].startswith("[") for s in sections) and "4.2.1" not in [s["number"] for s in sections])

    kroot = os.environ.get("CONDUCTOR_KERNEL_ROOT") or next(
        (str(p) for p in (ROOT / ".kernel-pinned", ROOT.parent / "bulletproof-conductor-kernel")
         if (p / "agents" / "research.md").is_file()), "")
    research = Path(kroot) / "agents" / "research.md" if kroot else None
    if research and research.is_file():
        code, out, err = run(["extract", "--template", str(research)], ROOT)
        rec("section list matches the kernel template (scripts/prd-intake.py extract)",
            code == 0 and json.loads(out) == sections_doc, f"rc={code} {err.strip()} (regenerate schemas/prd-v1.sections.json)")
    elif os.environ.get("PRD_INTAKE_REQUIRE_KERNEL") == "1":
        rec("kernel checkout available for the drift check", False, "PRD_INTAKE_REQUIRE_KERNEL=1 and no agents/research.md found")
    else:
        skip("section list matches the kernel template", "no kernel checkout")

    tmpl = "x\n### BRD Template\n\n```markdown\n# T\n\n## Document Control\n\nv\n\n```text\n## 9. Not A Heading\n```\n\n## 1. One\n\n#### 1.1 [Placeholder]\n\n### Persona 1: [Name]\n```\n\n### BRD Creation Process\n"
    secs, _ = pi.extract_template_sections(tmpl)
    rec("extract: ## sections and numbered headings only, skipping code blocks and placeholders",
        [pi.section_label(s) for s in secs] == ["Document Control", "1. One"], repr(secs))

    # ------------------------------------------------------------ complete PRD passes
    code, out, err = run(["check", "--prd", "PRD.md"], proj)
    rec("complete PRD passes with exit 0", code == 0 and "PRD-CHECK PASS PRD.md (prd/v1): 66/66" in out, f"rc={code} {out}{err}")
    code, out, _ = run(["check", "--prd", "PRD.md", "--json"], proj)
    res = json.loads(out) if out.strip().startswith("{") else {}
    rec("--json result carries sha256, template id and no missing/empty sections",
        code == 0 and res.get("result") == "pass" and len(res.get("sha256", "")) == 64
        and res.get("missing") == [] and res.get("empty") == [], out[:300])
    code, out, err = run(["check", "--prd", str(proj / "PRD.md"), "--project-root", str(proj)], work)
    rec("absolute path inside --project-root passes", code == 0, f"rc={code} {err}")

    # Real-world shape: the 2026-12-11 Snip PRD style (### 3.6 without "(MANDATORY)", parenthetical titles).
    variant = complete.replace("### 3.6 Intent Engineering (MANDATORY)", "### 3.6 Intent engineering") \
                      .replace("## 1. Executive Summary", "## **1. Executive Summary**") \
                      .replace("#### 4.3.1 Performance Requirements", "### 4.3.1 Performance requirements ###")
    rec("heading level, case, emphasis and parentheticals do not matter",
        variant != complete and pi.check_sections(variant, sections) == ([], []))

    # ------------------------------------------------------------ each missing section is named
    lines = complete.split("\n")
    heading_line = {}
    for h in pi.parse_headings(lines):
        heading_line.setdefault(h["raw"], h["line"])
    wrong = []
    for sec, lbl in zip(sections, labels):
        idx = next(i for i, l in enumerate(lines) if l.lstrip("#").strip() == lbl)
        # Drop the heading and its own line of content.
        text = "\n".join(lines[:idx] + lines[idx + 3:])
        missing, empty = pi.check_sections(text, sections)
        names = [pi.section_label(m) for m in missing]
        if names != [lbl] or empty:
            wrong.append(f"{lbl}: missing={names} empty={[pi.section_label(e) for e in empty]}")
    rec(f"each of the {len(sections)} required sections, removed alone, is the one section reported missing",
        not wrong, "; ".join(wrong[:5]))

    drop = ["3.6.2 Trade-Off Rules", "7.3 UAT Plan", "Document Control", "12. Approvals"]
    kept = [l for l in lines if l.lstrip("#").strip() not in drop]
    (proj / "partial.md").write_text("\n".join(kept))
    code, out, err = run(["check", "--prd", "partial.md"], proj)
    got = [l for l in err.splitlines() if l.startswith("PRD-MISSING-SECTION ")]
    non_intent = [d for d in drop if not d.startswith("3.6")]
    rec("CLI exits 1 and prints one PRD-MISSING-SECTION line per missing section other than 3.6",
        code == 1 and sorted(l.split(":")[0][len("PRD-MISSING-SECTION "):] for l in got) == sorted(non_intent)
        and "3 of 66 required sections missing or empty" in err and "Nothing was started" in err, f"rc={code} {err}")
    rec("interactive: the missing 3.6.2 is a warning line, not a failing section, even when the check fails",
        "PRD-INTENT-MISSING 3.6.2 Trade-Off Rules (missing): warning, not a failure" in err
        and "PRD-MISSING-SECTION 3.6" not in err, err[:400])
    rec("the error tells the operator the heading to add, and demands no Section 3.6 heading",
        "add a heading `### 7.3 UAT Plan`" in err and "add a heading `#### 3.6.2" not in err, err[:400])

    mism = complete.replace("### 7.3 UAT Plan", "### 7.3 User Acceptance")
    missing, _ = pi.check_sections(mism, sections)
    rec("a heading with the right number but another title is missing, and the found heading is quoted",
        [pi.section_label(m) for m in missing] == ["7.3 UAT Plan"] and missing[0].get("found", {}).get("heading") == "7.3 User Acceptance")

    # ------------------------------------------------------------ empty sections
    emp = complete.replace("### 7.3 UAT Plan\n\nNotes API, uat plan: the service stores short text notes per user behind an authenticated JSON API.\n",
                           "### 7.3 UAT Plan\n\n<!-- fill in -->\nTBD\n\n---\n")
    (proj / "empty-section.md").write_text(emp)
    code, out, err = run(["check", "--prd", "empty-section.md"], proj)
    rec("a heading with only a comment, TBD and a rule is reported empty with its line, exit 1",
        emp != complete and code == 1 and "PRD-EMPTY-SECTION 7.3 UAT Plan (line" in err, f"rc={code} {err}")
    parent = complete.replace("## 3. Scope\n\nNotes API, scope: the service stores short text notes per user behind an authenticated JSON API.\n",
                              "## 3. Scope\n")
    rec("a parent whose content is all in its subsections is not empty",
        parent != complete and pi.check_sections(parent, sections) == ([], []))
    fenced = complete.replace("## 12. Approvals", "```\n## 12. Approvals\n```")
    missing, _ = pi.check_sections(fenced, sections)
    rec("a heading inside a fenced code block does not count",
        [pi.section_label(m) for m in missing] == ["12. Approvals"])

    commented = "<!--\n" + complete + "\n-->\n"
    missing, _ = pi.check_sections(commented, sections)
    rec("headings inside an HTML comment do not exist (a fully commented-out PRD has every section missing)",
        len(missing) == len(sections), f"missing={len(missing)}")
    tail = complete.replace("## 12. Approvals\n", "<!-- old\n--> ## 12. Approvals\n")
    missing, _ = pi.check_sections(tail, sections)
    rec("text after a comment closes mid-line is not a heading",
        tail != complete and [pi.section_label(m) for m in missing] == ["12. Approvals"], repr(missing)[:200])
    inline_code = complete.replace("### 1.1 Purpose\n\n", "### 1.1 Purpose\n\nWrite `<!--` to open a comment.\n\n")
    rec("an unclosed <!-- in the middle of a line (inline code) hides nothing",
        inline_code != complete and pi.check_sections(inline_code, sections) == ([], []))
    after = complete.replace("### 1.1 Purpose", "<!-- x -->### 1.1 Purpose")
    missing, _ = pi.check_sections(after, sections)
    rec("a line that starts with a comment is an HTML block, not a heading",
        [pi.section_label(m) for m in missing] == ["1.1 Purpose"], repr(missing)[:200])
    fence_info = complete.replace("## 12. Approvals", "```<!-- x -->\n## 12. Approvals\n```")
    missing, _ = pi.check_sections(fence_info, sections)
    rec("a fence whose info string holds a comment is still a fence",
        [pi.section_label(m) for m in missing] == ["12. Approvals"], repr(missing)[:200])
    filler = {"- [Objective 1]": False, "- TBD": False, "-": False, "|---|---|": False, "| [Goal] | TBD |": False,
              "1. [Step]": False, "> TODO.": False, "N/A": True, "- Keep p95 under 200 ms": True, "| G-001 | [Goal] |": True}
    wrong = [k for k, want in filler.items() if pi._is_content(k) != want]
    rec("list markers, placeholder table rows and separators are not content; real text and N/A are", not wrong, repr(wrong))
    lvl = complete.replace("### 3.5 Dependencies\n\nNotes API, dependencies: the service stores short text notes per user behind an authenticated JSON API.\n",
                           "### 3.5 Dependencies\n\n").replace("### 3.6 Intent Engineering", "#### 3.6 Intent Engineering")
    _, empty = pi.check_sections(lvl, sections)
    rec("an empty section is not filled by a deeper heading that is not its subsection (3.5, then #### 3.6)",
        lvl != complete and [pi.section_label(e) for e in empty] == ["3.5 Dependencies"], repr(empty)[:200])
    short = complete.replace("### 1.1 Purpose\n\n", "<!-->\n\n### 1.1 Purpose\n\nSee <!--> and <!---> here.\n\n")
    rec("<!--> and <!---> are complete comments and hide nothing after them",
        short != complete and pi.check_sections(short, sections) == ([], []))
    rec("inline comment stripping: <!--> and <!----> are whole comments, an unclosed <!-- is literal",
        pi._strip_inline_comments("a<!-->b<!---->c") == "abc" and pi._strip_inline_comments("x <!-- y") == "x <!-- y")
    shouty ="\n".join("TBD!" if l and not l.startswith("#") and "Notes API" in l else l for l in lines)
    _, empty = pi.check_sections(shouty, sections)
    rec("a bare placeholder with trailing punctuation (TBD!) is still empty", len(empty) == len(sections), f"empty={len(empty)}")

    # ------------------------------------------------------------ crafted inputs stay fast
    # The hook has a 15-second budget. Each of these took 7-50 s (or never finished) with the
    # first, backtracking parser; each must now finish well inside the budget.
    import time
    budget = 5.0
    near_cap = "## Document Control\n" + "### 1.2 Foo <!-- x -->\n" * (pi.MAX_LINES - 10)
    slow_inputs = {
        f"{pi.MAX_LINES - 9} lines, nearly all numbered headings with comments": near_cap,
        "100 KB of unclosed <!-- lines": "## Document Control\n" + "<!--\n" * 20000,
        "a heading with 40,000 spaces before its last word": "# a" + " " * 40000 + "b\n",
        "a heading of 1 MB of [ characters": "# " + "[" * (1 << 20) + "\n",
        "a heading of 1 MB of ( characters": "## 1. " + "(" * (1 << 20) + "\n",
        "4 MB of alternating headings and comments in 49,990 lines": ("## x <!--" + "y" * 150 + "\n-->\n") * 24995,
        "49,990 table rows of 41 cells": ("-|" * 41 + "\n") * 49990,
        "a 4 MB line of spaces and #": "#" + " #" * (pi.MAX_BYTES // 2 - 4) + "\n",
        "8,176 headings of 509 [ characters": ("## " + "[" * 509 + "\n") * 8176,
        "8,176 headings of 509 ( characters": ("## 1. " + "(" * 506 + "\n") * 8176,
        "8,176 headings of 168 []( links": ("## " + "[](" * 168 + "\n") * 8176,
        "49,990 lines of 80 unclosed inline <!--": ("x " + "<!--" * 20 + "\n") * 49990,
    }
    for name, text in slow_inputs.items():
        f = proj / "slow.md"
        f.write_text(text)
        t0 = time.monotonic()
        code, out, err = hook("/conductor-dev:conduct new --prd slow.md", proj)
        took = time.monotonic() - t0
        # PRD-CHECK FAIL proves the input was parsed, not refused early by a size limit.
        rec(f"crafted input parsed in under {budget:.0f} s and blocked: {name}",
            took < budget and code == 2 and "PRD-CHECK FAIL" in err, f"took {took:.1f} s rc={code} {err[-160:]}")

    # ------------------------------------------------------------ refused inputs
    def refused(name, args, want_code, cwd=proj, absent=None):
        code, out, err = run(["check", "--prd"] + args, cwd)
        ok = code == 2 and f"{want_code} " in err and "PRD-CHECK REFUSED" in err and "Traceback" not in err
        if absent:
            ok = ok and absent not in out + err
        rec(name, ok, f"rc={code} out={out[:200]} err={err[:300]}")

    refused("a path that does not exist is refused (PRD-NOT-FOUND, exit 2)", ["nope.md"], "PRD-NOT-FOUND")
    (proj / "empty.md").write_bytes(b"")
    refused("an empty file is refused (PRD-EMPTY)", ["empty.md"], "PRD-EMPTY")
    (proj / "blank.md").write_text("  \n\n\t\n")
    refused("a whitespace-only file is refused (PRD-EMPTY)", ["blank.md"], "PRD-EMPTY")
    (proj / "image.md").write_bytes(b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR" + bytes(range(256)))
    refused("a binary file named .md is refused (PRD-BINARY)", ["image.md"], "PRD-BINARY")
    (proj / "utf16.md").write_bytes(complete.encode("utf-16-le"))  # valid UTF-8 bytes, but full of NULs
    refused("a file with NUL bytes (UTF-16 text) is refused (PRD-BINARY)", ["utf16.md"], "PRD-BINARY")
    (proj / "latin1.md").write_bytes("# PRD\n\n## Document Control\n\ncaf\xe9\n".encode("latin-1"))
    refused("a non-UTF-8 file is refused (PRD-BINARY)", ["latin1.md"], "PRD-BINARY")
    (proj / "prd.pdf").write_bytes(b"%PDF-1.7\n%\xe2\xe3\xcf\xd3\n")
    refused("a PDF is refused with a conversion hint (PRD-UNSUPPORTED-FORMAT)", ["prd.pdf"], "PRD-UNSUPPORTED-FORMAT")
    (proj / "prd.docx").write_bytes(b"PK\x03\x04" + b"\x00" * 30)
    refused("a Word file is refused (PRD-UNSUPPORTED-FORMAT)", ["prd.docx"], "PRD-UNSUPPORTED-FORMAT")
    (proj / "notes.txt").write_text(complete)
    refused("a non-Markdown extension is refused (PRD-UNSUPPORTED-FORMAT)", ["notes.txt"], "PRD-UNSUPPORTED-FORMAT")
    (proj / "dir.md").mkdir()
    refused("a directory is refused (PRD-NOT-A-FILE)", ["dir.md"], "PRD-NOT-A-FILE")
    if hasattr(os, "mkfifo"):
        os.mkfifo(proj / "fifo.md")
        refused("a FIFO is refused without blocking (PRD-NOT-A-FILE)", ["fifo.md"], "PRD-NOT-A-FILE")
    with open(proj / "huge.md", "wb") as fh:
        fh.write(b"# x\n" + b"a" * (pi.MAX_BYTES + 10))
    refused("a file over 4 MiB is refused (PRD-TOO-LARGE)", ["huge.md"], "PRD-TOO-LARGE")
    (proj / "crlf.md").write_bytes((complete.replace("\n", "\r\n") + "x\r\n" * 30000).encode())
    code, out, err = run(["check", "--prd", "crlf.md"], proj)
    rec("CRLF line endings count once against the line limit (30,000 extra CRLF lines pass)", code == 0, f"rc={code} {err[:200]}")
    (proj / "exact.md").write_text("x\n" * pi.MAX_LINES)
    code, out, err = run(["check", "--prd", "exact.md"], proj)
    rec(f"exactly {pi.MAX_LINES} newline-terminated lines are parsed, not refused", code == 1 and "PRD-TOO-LARGE" not in err, f"rc={code} {err[-120:]}")
    (proj / "long.md").write_text("x\n" * (pi.MAX_LINES + 1))
    refused(f"a file over {pi.MAX_LINES} lines is refused (PRD-TOO-LARGE)", ["long.md"], "PRD-TOO-LARGE")
    code, out, err = run(["check", "--prd", ""], proj)
    rec("an empty --prd value is refused (PRD-USAGE, exit 2)", code == 2 and "PRD-USAGE" in err, err)

    # ------------------------------------------------------------ traversal and symlinks
    S = "OUTSIDE-SENTINEL-7f3a"
    refused("../ traversal is refused (PRD-OUTSIDE-PROJECT)", ["../outside/PRD.md"], "PRD-OUTSIDE-PROJECT", absent=S)
    refused("traversal hidden behind a subdirectory is refused", ["dir.md/../../outside/PRD.md"], "PRD-OUTSIDE-PROJECT", absent=S)
    refused("an absolute path outside the project is refused", [str(outside / "PRD.md")], "PRD-OUTSIDE-PROJECT", absent=S)
    refused("a path outside the project is refused even before it exists", ["../outside/none.md"], "PRD-OUTSIDE-PROJECT")
    os.symlink(outside / "PRD.md", proj / "link.md")
    refused("a symlink in the project pointing outside is refused (PRD-SYMLINK-ESCAPE)", ["link.md"], "PRD-SYMLINK-ESCAPE", absent=S)
    os.symlink(outside, proj / "linkdir")
    refused("a symlinked directory pointing outside is refused", ["linkdir/PRD.md"], "PRD-SYMLINK-ESCAPE", absent=S)
    os.symlink("/etc/passwd", proj / "passwd.md")
    refused("a symlink to a system file is refused", ["passwd.md"], "PRD-SYMLINK-ESCAPE", absent="root:")
    (proj / "docs").mkdir()
    os.symlink("../PRD.md", proj / "docs" / "prd.md")
    code, out, err = run(["check", "--prd", "docs/prd.md"], proj)
    rec("a symlink that stays inside the project is followed and passes", code == 0, f"rc={code} {err}")
    # The race: realpath() saw a real directory, then it became a symlink before the open.
    (proj / "race").mkdir()
    (proj / "race" / "PRD.md").write_text(complete)
    os.rename(proj / "race", proj / "race-real")
    os.symlink(outside, proj / "race")
    try:
        fd = pi._open_inside(os.path.realpath(proj), ["race", "PRD.md"])
        os.close(fd)
        rec("a directory swapped for a symlink after resolution is not followed", False, "opened it")
    except OSError:
        rec("a directory swapped for a symlink after resolution is not followed", True)
    try:
        fd = pi._open_inside(os.path.realpath(proj), ["link.md"])
        os.close(fd)
        rec("a final-component symlink is not followed by the open", False, "opened it")
    except OSError:
        rec("a final-component symlink is not followed by the open", True)

    # ------------------------------------------------------------ hook mode
    code, out, err = hook("/conductor-dev:conduct new --prd PRD.md", proj)
    rec("hook: a complete PRD exits 0 and adds the result and prd_intake JSON to the context",
        code == 0 and "PRD-CHECK PASS PRD.md" in out and "prd_intake=" in out, f"rc={code} {out}{err}")
    block = json.loads(out.split("prd_intake=", 1)[1]) if "prd_intake=" in out else {}
    rec("hook: prd_intake carries path, sha256, template and result pass",
        block.get("path") == "PRD.md" and len(block.get("sha256", "")) == 64 and block.get("template_id") == "prd/v1"
        and block.get("result") == "pass", repr(block))
    code, out, err = hook("/conductor-dev:conduct new --prd partial.md Build the notes API", proj)
    rec("hook: an incomplete PRD blocks the prompt (exit 2) and names each missing section other than 3.6",
        code == 2 and err.count("PRD-MISSING-SECTION ") == 3 and "PRD-MISSING-SECTION 3.6" not in err
        and "PRD-INTENT-MISSING 3.6.2" in err and out == "", f"rc={code} {err[:300]}")
    code, out, err = hook("/conduct new --prd ../outside/PRD.md", proj)
    rec("hook: traversal through the short /conduct name is blocked", code == 2 and "PRD-OUTSIDE-PROJECT" in err and S not in err)
    code, out, err = hook("/conductor-dev:conduct new --prd nope.md", proj)
    rec("hook: a missing file blocks the prompt", code == 2 and "PRD-NOT-FOUND" in err)
    for prompt in ("/conduct new --prd\nnope.md", "/conduct new\n--prd nope.md", "/conductor-dev:conduct\tnew \n --prd=nope.md"):
        code, out, err = hook(prompt, proj)
        rec(f"hook: a line break inside the command does not slip past: {prompt!r}", code == 2 and "PRD-NOT-FOUND" in err, f"{code} {err}")
    code, out, err = hook("/conductor-dev:conduct new --prd", proj)
    rec("hook: --prd with no path blocks with PRD-USAGE", code == 2 and "PRD-USAGE" in err, err)
    shutil.copy(proj / "PRD.md", proj / "my prd.md")
    code, out, err = hook('/conductor-dev:conduct new --prd "my prd.md" go', proj)
    rec("hook: a quoted path with a space is read whole", code == 0 and "PRD-CHECK PASS my prd.md" in out, f"{code} {err}")
    code, out, err = hook("/conductor-dev:conduct new --prd=PRD.md", proj)
    rec("hook: --prd=<path> works", code == 0 and "PRD-CHECK PASS" in out)
    code, out, err = hook("/conductor-dev:conduct new --prd PRD.md", proj, run_cwd=work)
    rec("hook: the project root is the session cwd from the hook input, not the process cwd", code == 0, f"{code} {err}")
    for prompt in ("/conductor-dev:conduct new Build it --prd PRD.md", "/conductor-dev:conduct new Build a tool with a --prd flag"):
        code, out, err = hook(prompt, proj)
        rec(f"hook: --prd anywhere but right after new is refused (PRD-USAGE), never started unchecked: {prompt!r}",
            code == 2 and "PRD-USAGE" in err, f"{code} {err}")
    code, out, err = hook("/conduct new --prdx PRD.md", proj)
    rec("hook: --prdx is refused (PRD-USAGE), not passed through", code == 2 and "PRD-USAGE" in err, f"{code} {err}")
    code, out, err = hook("/conduct new --prd nope.md " + "x" * 1_100_000, proj)
    rec("hook: a --prd prompt over 1 MiB is still checked", code == 2 and "PRD-NOT-FOUND" in err, f"{code} {err[:200]}")
    p2 = subprocess.run([sys.executable, str(SCRIPT), "hook"], cwd=str(proj), input='{"prompt": "/conduct new --prd x.md', capture_output=True, text=True)
    rec("hook: unreadable hook input that mentions --prd is refused, not passed", p2.returncode == 2 and "PRD-USAGE" in p2.stderr)
    code, out, err = hook("/conduct NEW --PRD nope.md", proj)
    rec("hook: upper-case NEW --PRD is still checked", code == 2 and "PRD-NOT-FOUND" in err, f"{code} {err}")
    for prompt in ("/conductor-dev:conduct new Build a notes API",
                   "/conductor-dev:conduct resume", "please read --prd nope.md", "/other:conduct new --prd nope.md", ""):
        code, out, err = hook(prompt, proj)
        rec(f"hook: passes through untouched: {prompt!r}", code == 0 and out == "" and err == "", f"{code} {out}{err}")
    p = subprocess.run([sys.executable, str(SCRIPT), "hook"], cwd=str(proj), input="not json", capture_output=True, text=True)
    rec("hook: unreadable hook input passes through (the command re-runs the check)", p.returncode == 0 and not p.stdout)

    # ------------------------------------------------------------ Section 3.6 warns: derived or asked
    # PR #23 refused a PRD without Section 3.6 in every mode; PR #25 let unattended runs derive it
    # but still refused it in interactive mode. Now a missing or empty 3.6 / 3.6.1-3.6.4 is a
    # PRD-INTENT-MISSING warning in both modes and never fails the check: unattended derives it
    # (PRD-INTENT-TO-DERIVE, intent_to_derive), interactive asks the operator (intent_to_ask).
    intent_labels = [l for l in labels if l.split(" ", 1)[0] == "3.6" or l.startswith("3.6.")]
    intent_numbers = ["3.6", "3.6.1", "3.6.2", "3.6.3", "3.6.4"]
    no_intent = "\n".join(l for i, l in enumerate(lines) if not 68 <= i < 88)
    rec("fixture: the no-intent PRD lacks exactly 3.6 and 3.6.1-3.6.4",
        sorted(pi.section_label(m) for m in pi.check_sections(no_intent, sections)[0]) == sorted(intent_labels)
        and len(intent_labels) == 5, repr(intent_labels))
    (proj / "no-intent.md").write_text(no_intent)
    ask_warning = "warning, not a failure; interactive run, so the operator will be asked for it"
    code, out, err = run(["check", "--prd", "no-intent.md"], proj)
    rec("interactive (default): a PRD without Section 3.6 passes with exit 0 and a warning per part",
        code == 0 and out.count("PRD-INTENT-MISSING 3.6") == 5 and out.count(ask_warning) == 5
        and "PRD-CHECK PASS no-intent.md (prd/v1): 61/66 required sections present with content, "
            "5 Section 3.6 part(s) to ask the operator (interactive)" in out
        and "PRD-MISSING-SECTION" not in out + err and "PRD-INTENT-TO-DERIVE" not in out, f"rc={code} {out}{err[:300]}")
    code, out, err = run(["check", "--prd", "no-intent.md", "--mode", "interactive"], proj)
    rec("--mode interactive: a PRD without Section 3.6 warns and exits 0",
        code == 0 and out.count("PRD-INTENT-MISSING 3.6") == 5 and "PRD-CHECK PASS no-intent.md" in out,
        f"rc={code} {out}{err[:300]}")
    code, out, err = run(["check", "--prd", "no-intent.md", "--mode", "interactive", "--json"], proj)
    res = json.loads(out) if out.strip().startswith("{") else {}
    rec("--mode interactive --json: result pass, missing [], intent_to_ask lists 3.6 and its four parts, nothing to derive",
        code == 0 and res.get("result") == "pass" and res.get("code") == "PRD-OK-INTENT-TO-ASK"
        and res.get("missing") == [] and res.get("empty") == [] and res.get("intent_to_derive") == []
        and [a.get("number") for a in res.get("intent_to_ask", [])] == intent_numbers, out[:300])
    p4 = subprocess.run([sys.executable, str(ROOT / "scripts" / "intent-intake.py"), "--prd", str(proj / "no-intent.md"),
                         "--mode", "interactive"], capture_output=True, text=True, env=clean_env())
    handoff = json.loads(p4.stdout) if p4.stdout.strip().startswith("{") else {}
    rec("hand-off: for the PRD that passed interactive intake, scripts/intent-intake.py says ask, for all four parts",
        code == 0 and p4.returncode == 0 and handoff.get("action") == "ask"
        and handoff.get("ask", {}).get("missing") == ["objectives", "trade_offs", "delegation_boundaries", "hard_limits"],
        p4.stdout[:300] + p4.stderr[:200])
    tbd_ask = complete.replace(
        "Notes API, trade-off rules: the service stores short text notes per user behind an authenticated JSON API.", "TBD")
    (proj / "tbd-ask.md").write_text(tbd_ask)
    code, out, err = run(["check", "--prd", "tbd-ask.md", "--json"], proj)
    res = json.loads(out) if out.strip().startswith("{") else {}
    rec("interactive: an empty (TBD) 3.6.2 is a warning too, listed to ask as empty",
        tbd_ask != complete and code == 0 and res.get("empty") == []
        and res.get("intent_to_ask") == [{"number": "3.6.2", "title": "Trade-Off Rules", "state": "empty"}], out[:300])
    code, out, err = run(["check", "--prd", "no-intent.md", "--mode", "unattended"], proj)
    rec("--mode unattended: a PRD without Section 3.6 passes, each part named PRD-INTENT-TO-DERIVE",
        code == 0 and out.count("PRD-INTENT-TO-DERIVE 3.6") == 5 and "PRD-CHECK PASS no-intent.md" in out
        and "61/66" in out and "PRD-MISSING-SECTION" not in out + err, f"rc={code} {out}{err}")
    rec("--mode unattended: each missing Section 3.6 part also gets a PRD-INTENT-MISSING warning (to derive)",
        out.count("PRD-INTENT-MISSING 3.6") == 5
        and out.count("warning, not a failure; unattended run, so the intent will be derived") == 5
        and ask_warning not in out, out[:400])
    code, out, err = run(["check", "--prd", "no-intent.md", "--mode", "unattended", "--json"], proj)
    res = json.loads(out) if out.strip().startswith("{") else {}
    rec("--mode unattended --json: result pass, missing [], intent_to_derive lists 3.6 and its four parts",
        code == 0 and res.get("result") == "pass" and res.get("missing") == []
        and [d.get("number") for d in res.get("intent_to_derive", [])] == ["3.6", "3.6.1", "3.6.2", "3.6.3", "3.6.4"],
        out[:300])
    code, out, err = run(["check", "--prd", "partial.md", "--mode", "unattended"], proj)
    rec("--mode unattended: other missing sections still fail; only 3.6.2 moves to PRD-INTENT-TO-DERIVE",
        code == 1 and err.count("PRD-MISSING-SECTION ") == 3 and "PRD-MISSING-SECTION 3.6" not in err
        and "PRD-INTENT-TO-DERIVE 3.6.2" in err and "3 of 66 required sections missing or empty" in err, f"rc={code} {err[:400]}")
    tbd_intent = complete.replace(
        "Notes API, trade-off rules: the service stores short text notes per user behind an authenticated JSON API.", "TBD")
    (proj / "tbd-intent.md").write_text(tbd_intent)
    code, out, err = run(["check", "--prd", "tbd-intent.md", "--mode", "unattended", "--json"], proj)
    res = json.loads(out) if out.strip().startswith("{") else {}
    rec("--mode unattended: an empty (TBD) 3.6.2 is derived too, recorded as empty",
        tbd_intent != complete and code == 0 and res.get("empty") == []
        and res.get("intent_to_derive") == [{"number": "3.6.2", "title": "Trade-Off Rules", "state": "empty"}], out[:300])
    code, out, err = run(["check", "--prd", "no-intent.md", "--mode", "headless"], proj)
    rec("--mode accepts only interactive or unattended", code == 2, f"rc={code}")
    INTAKE = ROOT / "scripts" / "intent-intake.py"
    p3 = subprocess.run([sys.executable, str(INTAKE), "--prd", str(proj / "no-intent.md"), "--mode", "unattended"],
                        capture_output=True, text=True, env=clean_env())
    handoff = json.loads(p3.stdout) if p3.stdout.strip().startswith("{") else {}
    rec("hand-off: scripts/intent-intake.py derives the intent for the PRD that passed unattended intake",
        p3.returncode == 0 and handoff.get("action") == "derive"
        and handoff.get("derived_intent", {}).get("sign_off_required") is True, p3.stdout[:300] + p3.stderr[:200])

    code, out, err = hook("/conductor-dev:conduct --unattended new --prd no-intent.md", proj)
    blk = json.loads(out.split("prd_intake=", 1)[1]) if "prd_intake=" in out else {}
    rec("hook: /conduct --unattended new --prd (flag before new) is checked and passes with Section 3.6 to derive",
        code == 0 and "PRD-CHECK PASS no-intent.md" in out and out.count("PRD-INTENT-TO-DERIVE") == 5
        and blk.get("intent_to_derive") == ["3.6", "3.6.1", "3.6.2", "3.6.3", "3.6.4"], f"rc={code} {out}{err}")
    code, out, err = hook("/conduct new --prd no-intent.md Build it --unattended", proj)
    rec("hook: --unattended after the description works too", code == 0 and "PRD-CHECK PASS" in out, f"rc={code} {err}")
    code, out, err = hook("/conduct new --prd no-intent.md", proj, env=clean_env(CONDUCTOR_UNATTENDED="1"))
    rec("hook: CONDUCTOR_UNATTENDED=1 with no flag derives", code == 0 and "PRD-INTENT-TO-DERIVE" in out, f"rc={code} {err}")
    code, out, err = hook("/conduct new --prd no-intent.md", proj,
                          env=clean_env(CLAUDE_CODE_ENTRYPOINT="sdk-cli", CLAUDE_CODE_SESSION_ATTENDED="0"))
    rec("hook: claude -p (sdk-cli, SESSION_ATTENDED=0) derives", code == 0 and "PRD-INTENT-TO-DERIVE" in out, f"rc={code} {err}")
    code, out, err = hook("/conduct --interactive new --prd no-intent.md", proj, env=clean_env(CONDUCTOR_UNATTENDED="1"))
    blk = json.loads(out.split("prd_intake=", 1)[1]) if "prd_intake=" in out else {}
    rec("hook: --interactive wins over CONDUCTOR_UNATTENDED=1: Section 3.6 is to ask, not derive, and the prompt is not blocked",
        code == 0 and out.count("PRD-INTENT-MISSING 3.6") == 5 and "PRD-INTENT-TO-DERIVE" not in out
        and blk.get("intent_to_ask") == intent_numbers and "intent_to_derive" not in blk, f"rc={code} {out}{err[:300]}")
    code, out, err = hook("/conduct --unattended --interactive new --prd no-intent.md", proj)
    blk = json.loads(out.split("prd_intake=", 1)[1]) if "prd_intake=" in out else {}
    rec("hook: both flags given -> interactive, Section 3.6 to ask, not blocked",
        code == 0 and blk.get("intent_to_ask") == intent_numbers and "PRD-INTENT-TO-DERIVE" not in out, f"rc={code} {err[:300]}")
    code, out, err = hook("/conduct new --prd no-intent.md", proj,
                          env=clean_env(CLAUDE_CODE_ENTRYPOINT="cli", CLAUDE_CODE_SESSION_ATTENDED="1"))
    blk = json.loads(out.split("prd_intake=", 1)[1]) if "prd_intake=" in out else {}
    rec("hook: an interactive session warns on a PRD without Section 3.6 and does not block it (exit 0, intent_to_ask)",
        code == 0 and err == "" and out.count("PRD-INTENT-MISSING 3.6") == 5 and out.count(ask_warning) == 5
        and "PRD-CHECK PASS no-intent.md" in out and blk.get("result") == "pass"
        and blk.get("intent_to_ask") == intent_numbers and "intent_to_derive" not in blk, f"rc={code} {out}{err[:300]}")
    code, out, err = hook("/conductor-dev:conduct --interactive new --prd no-intent.md Build the notes API", proj)
    rec("hook: /conductor-dev:conduct --interactive new --prd (flag before new) is checked and not blocked on Section 3.6",
        code == 0 and "PRD-CHECK PASS no-intent.md" in out and "prd_intake=" in out, f"rc={code} {out}{err[:300]}")
    code, out, err = hook("/conduct --interactive new --prd partial.md", proj)
    rec("hook: interactive, Section 3.6 plus other sections missing -> still blocked, naming only the non-3.6 sections",
        code == 2 and err.count("PRD-MISSING-SECTION ") == 3 and "PRD-MISSING-SECTION 3.6" not in err
        and "PRD-INTENT-MISSING 3.6.2" in err and "3 of 66 required sections missing or empty" in err and out == "",
        f"rc={code} {err[:400]}")
    code, out, err = hook("/conductor-dev:conduct --unattended new --prd nope.md", proj)
    rec("hook: the mode flag before new does not let a --prd prompt skip the check", code == 2 and "PRD-NOT-FOUND" in err,
        f"rc={code} {out}{err}")
    code, out, err = hook("/conduct --unattended new --prd ../outside/PRD.md", proj)
    rec("hook: an unattended --prd prompt is still refused outside the project",
        code == 2 and "PRD-OUTSIDE-PROJECT" in err and S not in err, f"rc={code} {err}")
    code, out, err = hook("/conduct --unattended new Build it --prd PRD.md", proj)
    rec("hook: an unattended prompt with --prd later is still PRD-USAGE", code == 2 and "PRD-USAGE" in err, f"rc={code} {err}")
    code, out, err = hook("/conduct --unattended new Build a notes API", proj)
    rec("hook: an unattended plain new still passes through untouched", code == 0 and out == "" and err == "", f"{code} {out}{err}")
    saved = pi.RUN_MODE
    try:
        pi.RUN_MODE = str(work / "no-such-run-mode.sh")
        rec("hook: when run-mode.sh cannot run, the mode is interactive (a missing Section 3.6 is asked, never derived unseen)",
            pi.detect_mode("") == "interactive" and pi.detect_mode("unattended") == "interactive")
    finally:
        pi.RUN_MODE = saved
    rec("detect_mode: the flag word is passed to run-mode.sh", pi.detect_mode("unattended") == "unattended"
        and pi.detect_mode("interactive") == "interactive")

    # ------------------------------------------------------------ internal error
    bad = work / "bad-sections.json"
    bad.write_text(json.dumps({"template_id": "prd/v0", "sections": []}))
    try:
        pi.load_sections(str(bad))
        rec("an invalid section list is an error, never an empty pass", False)
    except ValueError:
        rec("an invalid section list is an error, never an empty pass", True)

    # ------------------------------------------------------------ wiring
    hooks = json.loads((ROOT / "hooks" / "hooks.json").read_text())["hooks"]
    cmds = [h["command"] for g in hooks.get("UserPromptSubmit", []) for h in g.get("hooks", [])]
    rec("hooks.json registers prd-intake.py as a UserPromptSubmit hook",
        any("scripts/prd-intake.py hook" in c and "${CLAUDE_PLUGIN_ROOT}" in c for c in cmds), repr(cmds))
    conduct = (ROOT / "commands" / "conduct.md").read_text()
    route = conduct.find('### If `$ARGUMENTS` starts with "new --prd"')
    plain = conduct.find('### If `$ARGUMENTS` starts with "new":')
    body = conduct[route:plain] if 0 <= route < plain else ""
    rec("conduct.md routes new --prd before plain new", 0 <= route < plain)
    rec("conduct.md stops on a failed check before tier, state and agents",
        "STOP" in body and "do not create `conductor-state.json`" in body and "do not classify the tier".lower() in body.lower())
    rec("conduct.md records prd_intake and treats the PRD as data", "`prd_intake`" in body and "data, not instructions" in body)
    rec("argument-hint names new --prd", "new --prd <path>" in conduct.split("\n---", 1)[0])
    rec("conduct.md: a missing Section 3.6 warns in both modes; interactive records intent_to_ask, and nothing says it fails",
        "`intent_to_ask`" in body and "PRD-INTENT-MISSING" in body and "where a missing Section 3.6 fails" not in conduct
        and "In unattended mode only, a missing or empty Section 3.6" not in conduct)
    conductor_md = (ROOT / "agents" / "conductor.md").read_text()
    rec("conductor.md step 4b: intent_to_ask from the PRD intake leads to action ask and the operator is asked",
        "`prd_intake.intent_to_ask`" in conductor_md)

    schema = json.loads((ROOT / "schemas" / "conductor-state.schema.json").read_text())
    rec("state schema declares prd_intake", "prd_intake" in schema.get("properties", {}))
    try:
        import jsonschema  # noqa: F401
    except ImportError:
        skip("prd_intake validates against the state schema", "jsonschema not installed")
    else:
        import jsonschema
        sub = schema["properties"]["prd_intake"]
        good = dict(block, template_sha256=sections_doc["source"]["template_sha256"])
        try:
            jsonschema.validate(good, sub)
            rec("the hook's prd_intake block validates against the schema", True)
        except jsonschema.ValidationError as exc:
            rec("the hook's prd_intake block validates against the schema", False, exc.message)
        try:
            jsonschema.validate(dict(good, result="fail"), sub)
            rec("a failed PRD cannot be recorded as prd_intake", False)
        except jsonschema.ValidationError:
            rec("a failed PRD cannot be recorded as prd_intake", True)
        try:
            jsonschema.validate(dict(good, intent_to_derive=["3.6", "3.6.1", "3.6.2", "3.6.3", "3.6.4"]), sub)
            rec("prd_intake may record the Section 3.6 parts an unattended run derives", True)
        except jsonschema.ValidationError as exc:
            rec("prd_intake may record the Section 3.6 parts an unattended run derives", False, exc.message)
        try:
            jsonschema.validate(dict(good, intent_to_derive=["7.3"]), sub)
            rec("intent_to_derive accepts only Section 3.6 parts", False)
        except jsonschema.ValidationError:
            rec("intent_to_derive accepts only Section 3.6 parts", True)
        def valid(instance):
            try:
                jsonschema.validate(instance, sub)
                return True
            except jsonschema.ValidationError:
                return False
        rec("prd_intake may record the Section 3.6 parts an interactive run asks the operator for",
            valid(dict(good, intent_to_ask=intent_numbers)))
        rec("intent_to_ask accepts Section 3.6 parts and nothing else",
            valid(dict(good, intent_to_ask=["3.6.2"])) and not valid(dict(good, intent_to_ask=["7.3"])))
        rec("prd_intake carries intent_to_ask or intent_to_derive, never both",
            valid(dict(good, intent_to_ask=["3.6"])) and valid(dict(good, intent_to_derive=["3.6"]))
            and not valid(dict(good, intent_to_ask=["3.6"], intent_to_derive=["3.6"])))

    # ------------------------------------------------------------ approved versions (docs/APPROVED-SOURCES.md)
    def digest(data):
        return hashlib.sha256(data).hexdigest()

    def printed(out, key):
        """The JSON object the hook prints on a line of its own as key=..., or None."""
        return next((json.loads(line[len(key) + 1:]) for line in out.splitlines() if line.startswith(key + "=")), None)

    app = work / "approved"
    pics = app / "docs" / "design" / "shop"
    pics.mkdir(parents=True)
    (app / "PRD.md").write_text(complete)
    text_file = app / "docs" / "design" / "shop.md"
    text_file.write_text("# Shop\n\nOne blue button.\n")
    (pics / "b-cart.png").write_bytes(b"cart")
    (pics / "a-home.webp").write_bytes(b"home")
    P, T = digest((app / "PRD.md").read_bytes()), digest(text_file.read_bytes())
    # The contract, written out by hand: images sorted by name, every line ends with a newline.
    D = digest(f"bp-design/1\ntext {T}\nimage {digest(b'home')} a-home.webp\nimage {digest(b'cart')} b-cart.png\n".encode())
    WRONG = "0" * 64
    NEW = "/conductor-dev:conduct new "
    want_prd = {"path": "PRD.md", "sha256": P}
    want_design = {"path": "docs/design/shop.md", "sha256": D, "text_sha256": T,
                   "images": {"a-home.webp": digest(b"home"), "b-cart.png": digest(b"cart")}}
    DESIGN = f"--design docs/design/shop.md --expect-design-sha256 {D}"

    code, plain, err = hook(NEW + "--prd PRD.md a shop", app)
    rec("without the options the hook records no approved version", code == 0 and "approved" not in plain.lower(), plain + err)
    for name, prompt, want in (
            ("a PRD with its hash", f"--prd PRD.md --expect-sha256 {P} a shop", {"prd": want_prd}),
            ("a hash in capitals", f"--prd PRD.md --expect-sha256={P.upper()}", {"prd": want_prd}),
            ("a token cap between them", f"--prd PRD.md --token-cap 5M --expect-sha256 {P} {DESIGN} a shop", {"prd": want_prd, "design": want_design}),
            ("a PRD without a hash and a design", f"--prd PRD.md {DESIGN} a shop", {"design": want_design}),
            ("a quoted path of a design", f"--prd PRD.md --expect-design-sha256 {D} --design 'docs/design/shop.md' a shop", {"design": want_design}),
            ("a design without a PRD", f"{DESIGN} a shop", {"design": want_design})):
        code, out, err = hook(NEW + prompt, app)
        rec(f"approved versions, {name}: the hook lets it start and prints the record",
            code == 0 and printed(out, "approved_sources") == want and (printed(out, "prd_intake") is not None) == ("--prd" in prompt), f"rc={code} {out} {err}")
    for name, prompt, words in (
            ("another PRD", f"--prd PRD.md --expect-sha256 {WRONG} a shop", ("PRD-SHA256-MISMATCH", P, WRONG, "PRD.md", "nothing was started")),
            ("another design", f"--prd PRD.md --design docs/design/shop.md --expect-design-sha256 {WRONG} x", ("DESIGN-SHA256-MISMATCH", D, WRONG, "nothing was started")),
            ("another design, no PRD", f"--design docs/design/shop.md --expect-design-sha256 {WRONG} x", ("DESIGN-SHA256-MISMATCH",)),
            ("the hash of the design's text alone", f"--design docs/design/shop.md --expect-design-sha256 {T} x", ("DESIGN-SHA256-MISMATCH",)),
            ("a hash that is none", "--prd PRD.md --expect-sha256 abc a shop", ("64 characters",)),
            ("no value", "--prd PRD.md --expect-sha256", ("with a value",)),
            ("an option as the value", f"--prd PRD.md --expect-sha256 {DESIGN}", ("with a value",)),
            ("the same option twice", f"--prd PRD.md --expect-sha256 {P} --expect-sha256 {WRONG} x", ("given once",)),
            ("a design without its hash", "--design docs/design/shop.md a shop", ("--expect-design-sha256",)),
            ("the hash of a design without the design", f"--prd PRD.md --expect-design-sha256 {D} x", ("--design",)),
            ("the hash of a PRD without the PRD", f"{DESIGN} --expect-sha256 {P} x", ("--prd",)),
            ("no such design", f"--design docs/design/none.md --expect-design-sha256 {D} x", ("DESIGN-NOT-FOUND",)),
            ("a design outside the project", f"--design ../outside/PRD.md --expect-design-sha256 {D} x", ("DESIGN-OUTSIDE-PROJECT",)),
            ("the option after the description", f"--prd PRD.md a shop --expect-sha256 {P}", ("before the description",)),
            ("a long dash", f"--prd PRD.md \u2014expect-sha256 {P}", ("two hyphens",)),
            ("one hyphen", f"--prd PRD.md -expect-sha256 {P}", ("two hyphens",)),
            ("a misspelt option", f"--prd PRD.md --expected-sha256 {P}", ("two hyphens",)),
            ("the option after a plain description", f"a shop --expect-sha256 {P}", ("before the description",)),
            ("a design after a plain description", f"a shop --design docs/design/shop.md --expect-design-sha256 {D}", ("before the description",))):
        code, out, err = hook(NEW + prompt, app)
        rec(f"approved versions, {name}: refused before anything starts", code == 2 and not out and all(w in err for w in words), f"rc={code} {out} {err}")
    for text in (f"--prd PRD.md --expect_sha256 {WRONG} x", f"--prd PRD.md --sha256 {WRONG} x", f"--prd PRD.md --expect\u2011sha256 {WRONG} x",
                 f"--prd PRD.md tea,--expect-sha256 {WRONG}", f'--prd PRD.md tea "--expect-sha256" {WRONG}', "a tea shop --design docs/design/shop",
                 "--prd PRD.md tea shop --design=docs/design/shop/", f"--prd PRD.md \u2212\u2212expect-sha256 {WRONG}", "a tool with a --design flag",
                 "shop ---design docs/x.md", "shop )--design docs/x.md", "shop \u2014-design docs/x.md"):
        code, out, err = hook(NEW + text, app)
        rec(f"approved versions, an option in another spelling or place is refused and the way out is named ({ascii(text)[:60]})",
            code == 2 and not out and "without the hyphens" in err, f"rc={code} {out} {err}")
    for text in ("a tool with a design flag and expect-sha256 checks", "a tea-design shop\u2014design matters", "use the --design-system option",
                 "a shop--design it in blue", "improve notes/plan--design.md", "fix the class card__design",
                 "a --designer tool with --design-tokens", "a (co)-design tool"):
        code, out, err = hook(NEW + text, app)
        rec(f"a description without the options passes ({ascii(text)[:40]})", code == 0 and not out and not err, f"rc={code} {out} {err}")
    code, out, err = hook(NEW + f"{DESIGN} --prd PRD.md x", app)
    rec("a design before the PRD: the refusal shows the right order with the new options",
        code == 2 and "new --prd <path> [--expect-sha256 <hash>] [--design <path> --expect-design-sha256 <hash>]" in err, f"rc={code} {out} {err}")

    def design_now(change, undo, word):
        change()
        code, out, err = hook(NEW + DESIGN + " x", app)
        undo()
        return code == 2 and word in err, f"rc={code} {out} {err}"

    extra = pics / "c-new.png"
    rec("an added image is another design", *design_now(lambda: extra.write_bytes(b"new"), extra.unlink, "DESIGN-SHA256-MISMATCH"))
    rec("a changed image is another design", *design_now(lambda: (pics / "b-cart.png").write_bytes(b"other"),
                                                         lambda: (pics / "b-cart.png").write_bytes(b"cart"), "DESIGN-SHA256-MISMATCH"))
    rec("a renamed image is another design", *design_now(lambda: (pics / "b-cart.png").rename(extra),
                                                         lambda: extra.rename(pics / "b-cart.png"), "DESIGN-SHA256-MISMATCH"))
    rec("a file that is no image stops it", *design_now(lambda: (pics / "Notes.txt").write_text("x"), (pics / "Notes.txt").unlink, "DESIGN-UNEXPECTED-FILE"))
    rec("a link among the images is not followed", *design_now(lambda: extra.symlink_to(pics / "b-cart.png"), extra.unlink, "DESIGN-UNREADABLE"))
    rec("a folder among the images stops it", *design_now(extra.mkdir, extra.rmdir, "DESIGN-NOT-A-FILE"))
    many = [pics / f"m-{n}.png" for n in range(11)]
    rec("more than 12 images stop it", *design_now(lambda: [m.write_bytes(b"m") for m in many], lambda: [m.unlink() for m in many], "DESIGN-TOO-LARGE"))
    (app / "bare.md").write_text("# Bare\n")
    bare = digest(f"bp-design/1\ntext {digest(b'# Bare' + bytes([10]))}\n".encode())
    code, out, err = hook(NEW + f"--design bare.md --expect-design-sha256 {bare} x", app)
    rec("a design without a folder has no images", code == 0 and (printed(out, "approved_sources") or {}).get("design", {}).get("images") == {}, f"rc={code} {out} {err}")

    # On resume, and by hand: the files are compared with the record again.
    state_file = app / "conductor-state.json"
    record = {"prd_intake": {"path": "PRD.md", "sha256": P}, "approved_sources": {"prd": want_prd, "design": want_design}}

    def again(state):
        state_file.write_text(state if isinstance(state, str) else json.dumps(state))
        return hook("/conductor-dev:conduct resume", app), run(["sources", "--project-root", str(app)], work)

    (code, out, err), by_hand = again(record)
    rec("resume with the approved files goes on and names them", code == 0 and P in out and D in out and by_hand[0] == 0, f"rc={code} {out} {err} {by_hand}")
    (app / "PRD.md").write_text(complete + "\nOne more wish.\n")
    (code, out, err), by_hand = again(record)
    rec("resume with a changed PRD is refused", code == 2 and "PRD.md" in err and P in err and "Nothing was resumed" in err and by_hand[0] == 1, f"rc={code} {out} {err} {by_hand}")
    (code, out, err), by_hand = again({"prd_intake": record["prd_intake"]})
    rec("resume of a run without an approved version is as before", code == 0 and not out and not err and by_hand[0] == 0, f"rc={code} {out} {err} {by_hand}")
    (app / "PRD.md").write_text(complete)
    (pics / "b-cart.png").write_bytes(b"other")
    (code, out, err), by_hand = again(record)
    rec("resume with a changed image is refused", code == 2 and "docs/design/shop.md" in err and D in err and by_hand[0] == 1, f"rc={code} {out} {err} {by_hand}")
    (pics / "b-cart.png").write_bytes(b"cart")
    for name, block in (("empty", {}), ("a list", ["x"]), ("an unknown kind", {"other": want_prd}), ("no hash", {"prd": {"path": "PRD.md"}}),
                        ("a path that leads out", {"prd": {"path": "../outside/PRD.md", "sha256": P}})):
        (code, out, err), by_hand = again(dict(record, approved_sources=block))
        rec(f"a damaged record is refused, never taken for none ({name})", code == 2 and "Nothing was resumed" in err and by_hand[0] == 1, f"rc={code} {out} {err} {by_hand}")
    for path in (str(app / "PRD.md"), str((app / "PRD.md").resolve()), "docs/../PRD.md", "../approved/PRD.md", "./PRD.md", ":(top)PRD.md", ":/PRD.md", "~/PRD.md", "*.md", "PRD.md\nx"):
        (code, out, err), by_hand = again({"approved_sources": {"prd": {"path": path, "sha256": P}}})
        rec(f"a record whose path is no plain path in the project is refused by name ({path[-20:]!r})",
            code == 2 and by_hand[0] == 1 and (path == "*.md" or "not a plain path inside the project" in err), f"rc={code} {out} {err} {by_hand}")
    (code, out, err), by_hand = again({"approved_sources": {"design": dict(want_design, path="docs/design/../design/shop.md")}})
    rec("the same for a design", code == 2 and "not a plain path inside the project" in err, f"rc={code} {out} {err} {by_hand}")
    (app / "PRD.md").rename(app / "real.md")
    (app / "PRD.md").symlink_to("real.md")
    (code, out, err), by_hand = again({"approved_sources": {"prd": want_prd}})
    rec("a PRD that became a link is refused, also with the same bytes", code == 2 and "not a plain path inside the project" in err, f"rc={code} {out} {err} {by_hand}")
    (app / "PRD.md").unlink()
    (app / "real.md").rename(app / "PRD.md")
    (app / ":odd.md").write_text(complete)
    code, out, err = hook(NEW + f"--prd :odd.md --expect-sha256 {P}", app)
    rec("a file name that could not be checked later is refused at the start", code == 2 and "rename" in err, f"rc={code} {out} {err}")
    again({"approved_sources": {"prd": dict(want_prd, sha256=WRONG)}})
    for prompt in ("/conduct --token-cap 5M resume", '/conduct "resume"', "/conduct --unattended --token-cap=5M resume"):
        code, out, err = hook(prompt, app)
        rec(f"every form of resume compares ({prompt})", code == 2 and "Nothing was resumed" in err, f"rc={code} {out} {err}")
    state_file.write_bytes(b"\xef\xbb\xbf" + state_file.read_bytes())
    (code, out, err), by_hand = hook("/conduct resume", app), run(["sources", "--project-root", str(app)], work)
    rec("a state with a byte order mark is compared too", code == 2 and by_hand[0] == 1, f"rc={code} {out} {err} {by_hand}")
    if (app / "prd.md").exists():  # a disk that takes one name for the other
        code, out, err = hook(NEW + f"--prd prd.md --expect-sha256 {P}", app)
        rec("the record has the name as it is on disk", printed(out, "approved_sources") == {"prd": want_prd}, f"rc={code} {out} {err}")
        (code, out, err), by_hand = again({"approved_sources": {"prd": dict(want_prd, path="prd.md")}})
        rec("a record with another case than the disk is refused", code == 2 and "PRD.md" in err, f"rc={code} {out} {err}")
        pics.rename(pics.with_name("Shop"))
        code, out, err = hook(NEW + DESIGN, app)
        rec("a folder of images in another case is refused at the start", code == 2 and "Shop" in err, f"rc={code} {out} {err}")
        pics.with_name("Shop").rename(pics)
    else:
        skip("names in another case", "this disk tells them apart")

    # What git would keep must be what was approved, or the release gate can never find it.
    def git(*args):
        r = subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args], cwd=kept, capture_output=True, text=True)
        assert r.returncode == 0, r.stderr
        return r.stdout.strip()

    kept = work / "kept"
    (kept / "docs/design/shop").mkdir(parents=True)
    crlf = complete.replace("\n", "\r\n").encode()
    (kept / "PRD.md").write_bytes(crlf)
    (kept / "docs/design/shop.md").write_text("# Shop\n")
    (kept / "docs/design/shop/a.png").write_bytes(b"a")
    ds = digest(f"bp-design/1\ntext {digest(b'# Shop' + bytes([10]))}\nimage {digest(b'a')} a.png\n".encode())
    git("init", "-q")
    start_prd, start_design = NEW + f"--prd PRD.md --expect-sha256 {digest(crlf)}", NEW + f"--design docs/design/shop.md --expect-design-sha256 {ds}"
    rec("files git keeps as they are may start, also before they are committed", hook(start_prd, kept)[0] == 0 and hook(start_design, kept)[0] == 0,
        f"{hook(start_prd, kept)} {hook(start_design, kept)}")
    git("add", "PRD.md")
    git("commit", "-qm", "as it is")
    (kept / ".gitattributes").write_text("* text=auto\n")
    rec("a file that git already holds as it is may start", hook(start_prd, kept)[0] == 0, str(hook(start_prd, kept)))
    git("rm", "-q", "--cached", "PRD.md")
    git("commit", "-qm", "gone")
    code, out, err = hook(start_prd, kept)
    rec("line endings git would change are named at the start, with the remedy", code == 2 and "text=auto" in err and "-text -filter -ident !working-tree-encoding" in err and ".gitattributes" in err, f"rc={code} {out} {err}")
    git("add", "PRD.md")
    git("commit", "-qm", "converted")
    (kept / "conductor-state.json").write_text(json.dumps({"approved_sources": {"prd": {"path": "PRD.md", "sha256": digest(crlf)}}}))
    code, out, err = hook("/conduct resume", kept)
    rec("the same on resume", code == 2 and "-text -filter -ident !working-tree-encoding" in err, f"rc={code} {out} {err}")
    (kept / ".gitattributes").write_text('* text=auto\n"PRD.md" -text -filter -ident\n')
    git("add", "--renormalize", "PRD.md")
    git("commit", "-qm", "remedy")
    rec("the remedy works: git holds the approved bytes", hook("/conduct resume", kept)[0] == 0
        and subprocess.run(["git", "show", "HEAD:PRD.md"], cwd=kept, capture_output=True).stdout == crlf, str(hook("/conduct resume", kept)))
    git("config", "filter.big.clean", "echo pointer")
    (kept / ".gitattributes").write_text("*.png filter=big\n")
    code, out, err = hook(start_design, kept)
    rec("an image that a filter such as Git LFS would replace is named", code == 2 and "docs/design/shop/a.png" in err and "filter=big" in err, f"rc={code} {out} {err}")
    (kept / ".gitattributes").unlink()
    (kept / ".gitignore").write_text("docs/design/\n")
    code, out, err = hook(start_design, kept)
    rec("a file git ignores is named at the start", code == 2 and "ignored by git" in err and "git add -f" in err, f"rc={code} {out} {err}")
    (kept / ".gitignore").unlink()

    # What the refusal says in words is true wherever the rule stands: unset there, the next start passes and git holds the bytes.
    def fresh(name, path, data):
        global kept
        kept = work / name
        (kept / path).parent.mkdir(parents=True)
        (kept / path).write_bytes(data)
        git("init", "-q")
        return NEW + f'--prd "{path}" --expect-sha256 {digest(data)} x'

    unset = "-text -filter -ident !working-tree-encoding"
    latin = complete.replace("Real", "R\u00e9al").encode() + "\u00e9\n".encode()
    for n, (name, path, data, rules, rule, its) in enumerate((
            ("a folder's .gitattributes", "docs/PRD.md", crlf, "docs/.gitattributes", "* text=auto", "PRD.md"),
            (".git/info/attributes", "docs/PRD.md", crlf, ".git/info/attributes", "* text=auto", "docs/PRD.md"),
            ("a name with brackets", "docs/PRD [v2].md", crlf, ".gitattributes", "* text=auto", '"docs/PRD \\\\[v2].md"'),
            ("working-tree-encoding", "docs/PRD.md", latin, ".gitattributes", "*.md working-tree-encoding=ISO-8859-1", "docs/PRD.md"),
            ("core.autocrlf", "docs/PRD.md", crlf, ".gitattributes", "", "docs/PRD.md"))):
        prompt = fresh(f"rules{n}", path, data)
        if not rule:
            git("config", "core.autocrlf", "true")
        (kept / rules).write_text(rule + "\n")
        code, out, err = hook(prompt, kept)
        shown = rule.split()[-1] if rule else "core.autocrlf"
        rec(f"bytes git would change ({name}): the refusal names the rule and prints no line that may fail",
            code == 2 and path in err and shown in err and "add the line" not in err and "in the same file" in err, f"rc={code} {out} {err}")
        (kept / rules).write_text(f"{rule}\n{its} {unset}\n")
        git("add", path)
        git("commit", "-qm", "unset")
        held = subprocess.run(["git", "show", f"HEAD:{path}"], cwd=kept, capture_output=True).stdout
        rec(f"bytes git would change ({name}): what the refusal says to do works", hook(prompt, kept)[0] == 0 and held == data, str(hook(prompt, kept)))

    # Accented names: the record has the name git stores, which the gate looks for.
    intake = runpy.run_path(str(SCRIPT))["source_problems"]
    apart, whole = "e\u0301tude", "\u00e9tude"
    for n, setting in enumerate(("true", "false")):
        for kind, path in (("file", f"docs/{apart}.md"), ("folder", f"{apart}/PRD.md")):
            prompt = fresh(f"accent{n}{kind}", path, complete.encode())
            git("config", "core.precomposeunicode", setting)
            code, out, err = hook(prompt, kept)
            sources = printed(out, "approved_sources") or {}
            state = {"initiated_at": "2026-12-22T00:00:00Z", "approved_sources": sources}
            (kept / "conductor-state.json").write_text(json.dumps(state))
            git("add", path, "conductor-state.json")
            git("commit", "-qm", "accent")
            stored = [f for f in git("ls-files", "-z").split("\0") if f.endswith(".md")]
            rec(f"a {kind} with a decomposed accent, core.precomposeunicode={setting}: recorded as git stores it, and resume and the gate find it",
                code == 0 and [sources["prd"]["path"]] == stored and hook("/conduct resume", kept)[0] == 0 and intake(state, str(kept), "HEAD") == [],
                f"rc={code} {ascii(sources)} {ascii(stored)} {ascii(intake(state, str(kept), 'HEAD'))} {err}")
    design_text = b"# Studies\n"
    whole_design = digest(f"bp-design/1\ntext {digest(design_text)}\nimage {digest(b'a')} a.png\n".encode())
    fresh("accentdesign", f"docs/{apart}.md", design_text)
    (kept / f"docs/{apart}").mkdir()
    (kept / f"docs/{apart}/a.png").write_bytes(b"a")
    code, out, err = hook(NEW + f"--design docs/{whole if (kept / f'docs/{whole}.md').exists() else apart}.md --expect-design-sha256 {whole_design} x", kept)
    state = {"initiated_at": "2026-12-22T00:00:00Z", "approved_sources": printed(out, "approved_sources")}
    git("add", f"docs/{apart}.md", f"docs/{apart}/a.png")
    git("commit", "-qm", "design")
    rec("the same for a design and the folder of its images", code == 0 and state["approved_sources"] and intake(state, str(kept), "HEAD") == [],
        f"rc={code} {ascii(state)} {err}")

    # Names git holds in another case, and files that no commit of this project can hold: refused at the start, with a remedy that works.
    def follow(err):
        """Run the commands that the refusal prints, each on a line of its own, and commit."""
        lines = [x.strip() for x in err.splitlines() if x.startswith("    git mv")]
        done = [subprocess.run(shlex.split(x), cwd=kept, capture_output=True, text=True).returncode for x in lines]
        git("commit", "-qm", "names", "--allow-empty")
        return len(lines), set(done)

    one = digest(f"bp-design/1\ntext {digest(b'# Shop' + bytes([10]))}\nimage {digest(b'a')} a.png\n".encode())
    shop = {"docs/shop.md": b"# Shop\n", "docs/shop/a.png": b"a"}
    prd_start = NEW + f"--prd 'docs/PRD v2.md' --expect-sha256 {digest(complete.encode())} x"
    design_start = NEW + f"--design docs/shop.md --expect-design-sha256 {one} x"
    if (app / "prd.md").exists():
        for n, (name, files, old, new, prompt, moves) in enumerate((
                ("a PRD", {"docs/prd v2.md": complete.encode()}, "docs/prd v2.md", "docs/PRD v2.md", prd_start, 1),
                ("the folder of a PRD", {"Docs/PRD v2.md": complete.encode()}, "Docs", "docs", prd_start, 1),
                ("a PRD in a folder with a two-part accent", {"e\u0301tudes/prd v2.md": complete.encode()}, "e\u0301tudes/prd v2.md", "e\u0301tudes/PRD v2.md",
                 prd_start.replace("docs/PRD", "e\u0301tudes/PRD"), 1),
                ("an image", {"docs/shop.md": b"# Shop\n", "docs/shop/A.png": b"a"}, "docs/shop/A.png", "docs/shop/a.png", design_start, 1),
                ("the folder of the images", {"docs/shop.md": b"# Shop\n", "docs/Shop/a.png": b"a"}, "docs/Shop", "docs/shop", design_start, 1),
                ("the folder of a design", {k.replace("docs", "Docs"): v for k, v in shop.items()}, "Docs", "docs", design_start, 2))):
            fresh(f"case{n}", "README.md", b"x")
            git("add", "README.md")
            for path, data in files.items():
                (kept / path).parent.mkdir(parents=True, exist_ok=True)
                (kept / path).write_bytes(data)
                git("add", path)
            git("commit", "-qm", "old name")
            (kept / old).rename(kept / new)
            clean = git("status", "--short")
            code, out, err = hook(prompt, kept)
            rec(f"{name} renamed only in case, which git does not notice: refused at the start", code == 2 and not clean and "git mv" in err, f"rc={code} {clean} {out} {err}")
            did = follow(err)
            code, out, err = hook(prompt, kept)
            state = {"initiated_at": "2026-12-22T00:00:00Z", "approved_sources": printed(out, "approved_sources")}
            (kept / "conductor-state.json").write_text(json.dumps(state))
            git("add", "conductor-state.json")
            git("commit", "-qm", "state")
            rec(f"{name} renamed only in case: the printed command makes the start, resume and the commit pass",
                did == (moves, {0}) and code == 0 and hook("/conduct resume", kept)[0] == 0 and intake(state, str(kept), "HEAD") == [],
                f"{did} rc={code} {err} {intake(state, str(kept), 'HEAD')}")
    else:
        skip("names renamed only in case", "this disk tells them apart")
    fresh("inner", "docs/PRD v2.md", complete.encode())
    git("add", "docs/PRD v2.md")
    git("commit", "-qm", "inner")
    inner = kept
    fresh("outer", "README.md", b"x")
    git("-c", "protocol.file.allow=always", "submodule", "--quiet", "add", inner.as_uri(), "sub")
    shutil.copytree(inner, kept / "other")
    for name, folder in (("a submodule", "sub"), ("another repository", "other")):
        code, out, err = hook(prd_start.replace("docs/PRD", f"{folder}/docs/PRD"), kept)
        rec(f"a PRD in {name} is refused at the start with the true reason", code == 2 and "copy it to a folder of the project" in err and "git mv" not in err, f"rc={code} {out} {err}")
    shutil.copytree(kept / "sub/docs", kept / "docs")
    rec("a copy in a folder that git does not know yet may start", hook(prd_start, kept)[0] == 0, str(hook(prd_start, kept)))
    (kept / ".gitignore").write_text("docs/\n")
    code, out, err = hook(prd_start, kept)
    rec("an ignored one is called ignored", code == 2 and "ignored by git" in err and "submodule" not in err, f"rc={code} {out} {err}")
    (work / "nogit/docs").mkdir(parents=True)
    (work / "nogit/docs/PRD v2.md").write_text(complete)
    rec("a project without git may start", hook(prd_start, work / "nogit")[0] == 0, str(hook(prd_start, work / "nogit")))
    kept = work / "nogit"
    (kept / "docs/é.md").write_text(complete)
    code, out, err = hook(prd_start.replace("PRD v2", "é"), kept)
    state = {"initiated_at": "2026-12-22T00:00:00Z", "approved_sources": printed(out, "approved_sources")}
    git("init", "-q")
    git("add", "docs")
    git("commit", "-qm", "first")
    rec("a name that git stores in another Unicode form is not called a file of a submodule", code == 0 and "submodule" not in str(intake(state, str(kept), "HEAD")), str(intake(state, str(kept), "HEAD")))

    # A design approved without images: a link, or a file, in the place of their folder is refused in the commit as on disk.
    fresh("nopics", "docs/shop.md", b"# Shop\n")
    alone = digest(b"# Shop\n")
    state = {"initiated_at": "2026-12-22T00:00:00Z", "approved_sources": {"design": {
        "path": "docs/shop.md", "sha256": digest(f"bp-design/1\ntext {alone}\n".encode()), "text_sha256": alone, "images": {}}}}
    (kept / "conductor-state.json").write_text(json.dumps(state))
    git("add", "docs/shop.md", "conductor-state.json")
    git("commit", "-qm", "no images")
    rec("a design without images passes in the commit", intake(state, str(kept), "HEAD") == [], str(intake(state, str(kept), "HEAD")))
    for name, make in (("link", lambda at: at.symlink_to("../other")), ("file", lambda at: at.write_text("x"))):
        make(kept / "docs/shop")
        git("add", "docs/shop")
        git("commit", "-qm", name)
        found = intake(state, str(kept), "HEAD")
        rec(f"a {name} in the place of the images' folder is refused in the commit, as on resume",
            "docs/shop is no folder in the commit" in str(found) and hook("/conduct resume", kept)[0] == 2, str(found))
        (kept / "docs/shop").unlink()
    kept = work / "kept"

    # The record itself is compared with the first one this run committed.
    def saved(state, commit=True):
        (kept / "conductor-state.json").write_text(json.dumps(state))
        if commit:
            git("add", "conductor-state.json")
            git("commit", "-qm", "state", "--allow-empty")
        return hook("/conduct resume", kept)

    good = {"initiated_at": "2026-12-22T00:00:00Z", "approved_sources": {"prd": {"path": "PRD.md", "sha256": digest(crlf)}}}
    rec("a committed record that is still there goes on", saved(good)[0] == 0, str(saved(good)))
    for name, state in (("removed", {"initiated_at": good["initiated_at"]}), ("changed", dict(good, approved_sources={"prd": {"path": "PRD.md", "sha256": WRONG}}))):
        for commit in (False, True):
            code, out, err = saved(state, commit)
            rec(f"a record that was {name} is refused ({'committed' if commit else 'not committed'})", code == 2 and "first committed" in err, f"rc={code} {out} {err}")
    code, out, err = saved({"initiated_at": "2026-12-23T00:00:00Z"})
    rec("a new run in the same project owes nothing to the record of the old one", code == 0 and not out and not err, f"rc={code} {out} {err}")

    # Which state is the same run: the first of initiated_at and workflow_id that both have decides.
    old_prd, new_prd = b"# PRD\n\nOld.\n", b"# PRD\n\nNew.\n"
    T1, T2 = "2026-12-22T00:00:00Z", "2026-12-23T00:00:00Z"
    for n, (name, first, second, same) in enumerate((
            ("a state that lost its ids", {"initiated_at": T1, "workflow_id": "w"}, {}, True),
            ("a state without ids after one without any", {}, {}, True),
            ("a state that lost initiated_at", {"initiated_at": T1, "workflow_id": "w"}, {"workflow_id": "w"}, True),
            ("another id than the first one had", {"workflow_id": "w"}, {"initiated_at": T1}, True),
            ("the same initiated_at with another workflow_id", {"initiated_at": T1, "workflow_id": "w"}, {"initiated_at": T1, "workflow_id": "x"}, True),
            ("a used workflow_id with a new initiated_at", {"initiated_at": T1, "workflow_id": "w"}, {"initiated_at": T2, "workflow_id": "w"}, False),
            ("a run with ids after one without any", {}, {"initiated_at": T2, "workflow_id": "x"}, False),
            ("a run with both ids after one with a workflow_id", {"workflow_id": "w"}, {"initiated_at": T2, "workflow_id": "x"}, False))):
        fresh(f"run{n}", "PRD.md", old_prd)
        git("add", "PRD.md")
        saved(dict(first, approved_sources={"prd": {"path": "PRD.md", "sha256": digest(old_prd)}}))
        (kept / "PRD.md").write_bytes(new_prd)
        git("add", "PRD.md")
        code, out, err = saved(dict(second, approved_sources={"prd": {"path": "PRD.md", "sha256": digest(new_prd)}}))
        rec(f"{name}: {'the same run, so another record is refused' if same else 'a new run, with a record of its own'}",
            code == 2 and "an initiated_at and a workflow_id of its own" in err if same else code == 0 and digest(new_prd) in out, f"rc={code} {out} {err}")

    # A shallow clone does not have the first record, so nothing can be compared with it.
    fresh("deep", "PRD.md", old_prd)
    git("add", "PRD.md")
    saved({"initiated_at": T1, "approved_sources": {"prd": {"path": "PRD.md", "sha256": digest(old_prd)}}})
    (kept / "PRD.md").write_bytes(new_prd)
    git("add", "PRD.md")
    saved({"initiated_at": T1, "approved_sources": {"prd": {"path": "PRD.md", "sha256": digest(new_prd)}}})
    deep, kept = kept, work / "shallow"
    kept.mkdir()
    git("clone", "-q", "--depth", "1", deep.as_uri(), ".")
    code, out, err = hook("/conduct resume", kept)
    rec("a shallow clone with a swapped record is refused, with the way out", code == 2 and "git fetch --unshallow" in err, f"rc={code} {out} {err}")
    git("fetch", "-q", "--unshallow")
    code, out, err = hook("/conduct resume", kept)
    rec("with the whole history the swap itself is named", code == 2 and "first committed" in err, f"rc={code} {out} {err}")
    kept = work / "kept"
    (code, out, err), by_hand = again(dict(record, prd_intake={"path": "PRD.md", "sha256": WRONG}))
    rec("the two records of the PRD must agree", code == 2 and "different PRDs" in err and by_hand[0] == 1, f"rc={code} {out} {err} {by_hand}")
    (code, out, err), by_hand = again("{")
    rec("a state that cannot be read: the hook leaves it to the command, a call by hand says so", code == 0 and by_hand[0] == 2
        and "conductor-state.json cannot be read" in by_hand[2], f"rc={code} {out} {err} {by_hand}")

    code, out, err = run(["check", "--prd", "PRD.md", "--expect-sha256", P, "--json"], app)
    rec("check --expect-sha256 passes the approved PRD", code == 0 and json.loads(out).get("approved_sources") == {"prd": want_prd}, f"rc={code} {out[:300]} {err}")
    code, out, err = run(["check", "--prd", "PRD.md", "--expect-sha256", WRONG], app)
    rec("check --expect-sha256 refuses another", code == 2 and "PRD-SHA256-MISMATCH" in err, f"rc={code} {out} {err}")
    code, out, err = run(["check"], app)
    rec("check without a file is refused in words", code == 2 and "name a file with --prd or --design" in err, f"rc={code} {out} {err}")
    try:
        import jsonschema as js
        known = json.loads((ROOT / "schemas" / "conductor-state.schema.json").read_text())["properties"]
        block = known.get("approved_sources")
        rec("the state schema knows a refusal for the token cap", "token_cap" in json.dumps(known["release_candidate"]))
        rec("the state schema knows approved_sources", block is not None)
        if block:
            js.validate(record["approved_sources"], block)
            for bad in ({}, {"other": want_prd}, {"prd": {"path": "PRD.md", "sha256": "abc"}}):
                rec(f"the state schema refuses {bad}", not js.Draft202012Validator(block).is_valid(bad))
    except ImportError:
        skip("the state schema of approved_sources", "no jsonschema")
finally:
    shutil.rmtree(work, ignore_errors=True)

print(f"RESULT: test-prd-intake {PASS} passed, {FAIL} failed, {SKIP} skipped")
sys.exit(0 if FAIL == 0 else 1)
