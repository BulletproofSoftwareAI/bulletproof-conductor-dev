#!/usr/bin/env python3
"""prd-intake.py: accept a PRD for `/conduct new --prd <path>` and check its sections.

The conductor builds from a BRD/PRD written to the template the research agent ships
(conductor-kernel `agents/research.md`, "### BRD Template"). This script is the deterministic
gate in front of that: it reads a Markdown PRD from inside the project, compares its headings
with the template's required sections (`schemas/prd-v1.sections.json`, extracted from that
template), and refuses the PRD before any tier classification or state write when a required
section is missing or empty. Section 3.6 (Intent Engineering) is the one exception: a missing or
empty 3.6 part is a warning, never a failure, in either run mode.

Subcommands
  check --prd <path> [--project-root DIR] [--mode interactive|unattended] [--json]
        Check one PRD. The path is resolved inside the project root (default: the current
        directory) and may not leave it, through `..`, an absolute path or a symlink.
        --mode is the run mode (docs/UNATTENDED.md; default interactive). A missing or empty
        Section 3.6 part (3.6 and 3.6.1-3.6.4) never fails the check, in either mode: each part
        gets a PRD-INTENT-MISSING warning line, and the check exits 0 if nothing else is missing.
        In unattended mode each part is also named on a PRD-INTENT-TO-DERIVE line and listed in
        `intent_to_derive`; the conductor derives it at Phase 1 step 4b with
        scripts/intent-intake.py (marked derived: true, for human sign-off). In interactive mode
        each part is listed in `intent_to_ask`; at step 4b scripts/intent-intake.py returns
        action "ask" and the conductor asks the operator for it. Every other section is required
        in both modes.
  hook  Run as a Claude Code UserPromptSubmit hook. Reads the hook JSON on stdin. Acts only on
        `/conductor-dev:conduct new --prd <path> ...` (or `/conduct new --prd ...`), with or
        without an `--unattended` / `--interactive` word anywhere in the arguments (removed
        before matching, as commands/conduct.md does): a passing PRD (including one whose only
        gap is Section 3.6, in either mode) adds its check result to the context; a failing or
        refused one blocks the prompt (a JSON block decision, exit 0) so no model turn and no Phase 0 runs. Every other prompt passes through. The run mode comes from
        scripts/run-mode.sh, given the flag word when one was typed (both typed: interactive);
        if it cannot run, the mode is interactive.
  sections [--json]
        Print the required sections.
  extract --template <research.md>
        Print the section list extracted from the kernel template, in the format of
        `schemas/prd-v1.sections.json`. The test suite uses it to detect drift.

Exit codes (check)
  0  the PRD has every required section, each with content, except possibly Section 3.6, whose
     missing or empty parts are warnings (listed to derive in unattended mode, to ask the
     operator in interactive mode)
  1  one or more required sections other than Section 3.6 are missing or empty (each is named
     on its own line)
  2  the input was refused or the call was malformed: no such file, outside the project,
     symlink escape, not a regular file, empty, binary or not UTF-8, over 4 MiB or 50,000 lines,
     or not Markdown
  3  internal error: the section list is missing or invalid

Only the Python standard library is used.
"""

from __future__ import annotations

import argparse
import errno
import hashlib
import json
import os
import re
import stat
import subprocess
import sys

PLUGIN_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SECTIONS_FILE = os.path.join(PLUGIN_ROOT, "schemas", "prd-v1.sections.json")
RUN_MODE = os.path.join(PLUGIN_ROOT, "scripts", "run-mode.sh")
MODES = ("interactive", "unattended")
INTENT_NUMBER = "3.6"  # Section 3.6 Intent Engineering and its parts 3.6.1-3.6.4

MAX_BYTES = 4 * 1024 * 1024
MAX_LINES = 50_000  # a real PRD is hundreds of lines; this bounds the check to well under a second
MARKDOWN_SUFFIXES = (".md", ".markdown")
CONVERTIBLE_SUFFIXES = (".pdf", ".docx", ".doc", ".odt", ".rtf", ".pages")

EXIT_PASS, EXIT_FAIL, EXIT_REFUSED, EXIT_INTERNAL = 0, 1, 2, 3

TEMPLATE_START = "### BRD Template"
TEMPLATE_END = "### BRD Creation Process"

# Every pattern here runs in linear time on any input: no nested or overlapping quantifiers.
# The PRD comes from outside the project's authors, and the hook has a 15-second budget.
_ATX_OPEN = re.compile(r" {0,3}(#{1,6})(?=[ \t]|$)")
_FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})(.*)$")
_NUMBERED = re.compile(r"^(\d+(?:\.\d+)*)\.?[ \t]+(\S.*)$")
_HR = re.compile(r"^ {0,3}([-*_])(?:[ \t]*\1){2,}[ \t]*$")
_PLACEHOLDER_LINE = re.compile(r"^(?:\[[^\]]*\]|tbd|todo|tba|\.\.\.|…)[.!?:;]*$", re.I)
_COMMENT_BLOCK = re.compile(r" {0,3}<!--")
_LIST_NUMBER = re.compile(r"\d{1,9}[.)](?=[ \t]|$)")
# A bracket or parenthesis class that also excludes its own opener: each match attempt stops at
# the next opener, so a title of 500 `[` or `(` costs one pass, not one pass per character.
_LINK = re.compile(r"!?\[([^\[\]]*)\]\([^()]*\)")
_PAREN = re.compile(r"\([^()]*\)")
MAX_TITLE = 512  # longer heading titles are cut before matching; every template title is far shorter


class Refused(Exception):
    """The input cannot be read safely; `code` is the PRD-* token printed to the operator."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


# ---------------------------------------------------------------- Markdown headings

def _strip_inline(text: str) -> str:
    text = text[:MAX_TITLE]
    text = _LINK.sub(r"\1", text)  # [text](url) -> text
    return re.sub(r"[*_`]", "", text).strip()


def normalize_title(title: str) -> str:
    """Comparison key for a heading title: case, parentheticals and punctuation do not count."""
    t = _strip_inline(title).lower()
    t = _PAREN.sub(" ", t)
    t = t.replace("&", " and ")
    t = re.sub(r"[^a-z0-9]+", " ", t)
    return " ".join(t.split())


def split_number(title: str):
    """'3.6 Intent Engineering' -> ('3.6', 'Intent Engineering'); unnumbered -> (None, title)."""
    title = _strip_inline(title)
    m = _NUMBERED.match(title)
    if m:
        return m.group(1), m.group(2).strip()
    return None, title


def _atx(line: str):
    """(level, title) for an ATX heading line, else None. Linear: no backtracking regex."""
    m = _ATX_OPEN.match(line)
    if not m:
        return None
    rest = line[m.end():].strip(" \t")
    closed = rest.rstrip("#")
    if closed != rest and (not closed or closed[-1] in " \t"):
        rest = closed.rstrip(" \t")  # optional closing sequence: `## Title ##`
    return len(m.group(1)), rest


def _strip_inline_comments(text: str) -> str:
    """Remove `<!-- ... -->` pairs that open and close on this line. An unclosed `<!--` in the
    middle of a line is literal text, as in CommonMark. One left-to-right pass."""
    out, pos = [], 0
    while True:
        open_ = text.find("<!--", pos)
        close = text.find("-->", open_ + 2) if open_ >= 0 else -1  # `<!-->` closes itself
        if close < 0:
            out.append(text[pos:])
            return "".join(out)
        out.append(text[pos:open_])
        pos = close + 3


def _is_placeholder(text: str) -> bool:
    return bool(_PLACEHOLDER_LINE.match(text.replace("*", "").replace("_", "").replace("`", "").strip()))


def _is_content(text: str) -> bool:
    """Visible text that says something: not blank, a rule, a bare list marker, a placeholder
    (TBD, TODO, [..], ...), or a table row whose cells are all blank, placeholders or `---`."""
    s = text.strip()
    if not s or _HR.match(text):
        return False
    s = s.lstrip("> \t")
    if s[:1] in ("-", "*", "+") and (len(s) == 1 or s[1] in " \t"):
        s = s[1:].strip()
    else:
        m = _LIST_NUMBER.match(s)
        if m:
            s = s[m.end():].strip()
    if not s:
        return False
    if "|" in s:
        cells = [c.strip() for c in s.strip("|").split("|")]
        return not all(not c.strip(":- ") or _is_placeholder(c) for c in cells)
    return not _is_placeholder(s)


def scan_markdown(lines):
    """One linear pass over the PRD. Returns (headings, content) where content[i] says whether
    line i (0-based) is section content.

    Follows CommonMark where it matters here: headings are ATX (`#`) headings; a fenced code block
    and an HTML comment block (a line starting with `<!--`, through the line holding `-->`) hide
    every heading inside them. Code counts as content; comments do not.
    """
    headings, content = [], [False] * len(lines)
    fence = None  # (char, length) of the open fence
    in_block_comment = False
    for i, line in enumerate(lines):
        if fence is not None:
            fm = _FENCE.match(line)
            if fm and fm.group(1)[0] == fence[0] and len(fm.group(1)) >= fence[1] and not fm.group(2).strip():
                fence = None
            else:
                content[i] = bool(line.strip())
            continue
        if in_block_comment:
            close = line.find("-->")
            if close >= 0:
                in_block_comment = False
                content[i] = _is_content(_strip_inline_comments(line[close + 3:]))
            continue
        fm = _FENCE.match(line)
        if fm and not (fm.group(1)[0] == "`" and "`" in fm.group(2)):
            fence = (fm.group(1)[0], len(fm.group(1)))
            continue
        if _COMMENT_BLOCK.match(line):
            close = line.find("-->", line.find("<!--") + 2)
            if close < 0:
                in_block_comment = True
            else:
                content[i] = _is_content(_strip_inline_comments(line[close + 3:]))
            continue
        visible = _strip_inline_comments(line)
        h = _atx(visible)
        if h is not None:
            raw = h[1][:MAX_TITLE]
            number, title = split_number(raw)
            headings.append({"level": h[0], "number": number, "title": title, "raw": raw, "line": i + 1})
            continue
        content[i] = _is_content(visible)
    return headings, content


def parse_headings(lines):
    """ATX headings outside fenced code and HTML comments: dicts with level, number, title, line (1-based)."""
    return scan_markdown(lines)[0]


def section_spans(headings, n_lines):
    """For each heading, the 0-based [start, end) line range of its body, children included.

    A child is a deeper heading that, when both are numbered, extends the parent's number
    (`3.6.1` under `3.6`). A deeper numbered heading that does not (`#### 3.6` after `### 3.5`)
    ends the section, so an empty `3.5` is not filled by the next section's text.
    """
    def ends(parent, h):
        if parent["level"] >= h["level"]:
            return True
        return parent["number"] is not None and h["number"] is not None \
            and not h["number"].startswith(parent["number"] + ".")

    spans, stack = [None] * len(headings), []
    for idx, h in enumerate(headings):
        while stack and ends(headings[stack[-1]], h):
            j = stack.pop()
            spans[j] = (headings[j]["line"], h["line"] - 1)
        stack.append(idx)
    for j in stack:
        spans[j] = (headings[j]["line"], n_lines)
    return spans


# ---------------------------------------------------------------- the template's section list

def _is_placeholder_title(title: str) -> bool:
    return title.startswith("[") and title.endswith("]")


def extract_template_sections(research_md: str):
    """Required sections of the kernel's built-in BRD template.

    Rule: every level-2 heading, and every numbered heading below it, except headings whose title
    is a bracketed placeholder such as `4.2.1 [Feature Area 1]`. The level-1 document title and
    unnumbered example headings (`Persona 1: [Name]`, `Appendix A: Glossary`) are not required.
    """
    lines = research_md.split("\n")
    try:
        start = next(i for i, l in enumerate(lines) if l.strip() == TEMPLATE_START)
        opener = next(i for i in range(start + 1, len(lines)) if lines[i].startswith("```"))
        stop = next(i for i in range(opener + 1, len(lines)) if lines[i].strip() == TEMPLATE_END)
        closer = max(i for i in range(opener + 1, stop) if lines[i].strip() == "```")
    except (StopIteration, ValueError):
        raise ValueError(f"template block not found: expected '{TEMPLATE_START}', a ``` fence, and '{TEMPLATE_END}'")
    block = lines[opener + 1:closer]
    sections = []
    for h in parse_headings(block):
        if h["level"] < 2 or _is_placeholder_title(h["title"]):
            continue
        if h["level"] == 2 or h["number"] is not None:
            sections.append({"number": h["number"], "title": h["title"], "level": h["level"]})
    if not sections:
        raise ValueError("template block has no headings")
    digest = hashlib.sha256("\n".join(block).encode("utf-8")).hexdigest()
    return sections, digest


def load_sections(path: str = SECTIONS_FILE):
    with open(path, encoding="utf-8") as fh:
        doc = json.load(fh)
    secs = doc.get("sections")
    if doc.get("template_id") != "prd/v1" or not isinstance(secs, list) or not secs:
        raise ValueError(f"{path}: not a prd/v1 section list")
    for s in secs:
        if not isinstance(s, dict) or not isinstance(s.get("title"), str) or not s["title"] \
                or not (s.get("number") is None or isinstance(s.get("number"), str)):
            raise ValueError(f"{path}: malformed section entry {s!r}")
    return doc


def _num(number: str) -> str:
    """Top-level numbers print as the template writes them: `1.`, while `3.6` stays `3.6`."""
    return number + "." if "." not in number else number


def section_label(sec) -> str:
    return f"{_num(sec['number'])} {sec['title']}" if sec.get("number") else sec["title"]


def _heading_label(h) -> str:
    return f"{_num(h['number'])} {h['title']}" if h["number"] else h["title"]


# ---------------------------------------------------------------- the check

def check_sections(text: str, sections):
    """Return (missing, empty): each a list of dicts naming the template section.

    Linear in the PRD size: one scan, prefix sums over the content flags, and a title index.
    """
    lines = text.split("\n")
    headings, content = scan_markdown(lines)
    prefix = [0]
    for flag in content:
        prefix.append(prefix[-1] + flag)
    spans = section_spans(headings, len(lines))
    filled = [prefix[b] - prefix[a] > 0 for a, b in spans]
    by_title, by_number = {}, {}
    for idx, h in enumerate(headings):
        by_title.setdefault(normalize_title(h["title"]), []).append(idx)
        if h["number"] is not None:
            by_number.setdefault(h["number"], []).append(idx)
    missing, empty = [], []
    for sec in sections:
        matches = [idx for idx in by_title.get(normalize_title(sec["title"]), [])
                   if sec.get("number") is None or headings[idx]["number"] is None
                   or headings[idx]["number"] == sec["number"]]
        if not matches:
            entry = {"number": sec.get("number"), "title": sec["title"], "level": sec.get("level", 2)}
            same_number = by_number.get(sec.get("number") or "", [])
            if same_number:
                first = headings[same_number[0]]
                entry["found"] = {"heading": _heading_label(first), "line": first["line"]}
            missing.append(entry)
        elif not any(filled[idx] for idx in matches):
            empty.append({"number": sec.get("number"), "title": sec["title"], "line": headings[matches[0]]["line"]})
    return missing, empty


def _within(path: str, root: str) -> bool:
    return path == root or path.startswith(root.rstrip(os.sep) + os.sep)


def _open_inside(root_real: str, rel_parts):
    """Open root_real/rel_parts one component at a time, refusing a symlink at every step.

    realpath() already resolved the path, so any symlink met here appeared after it ran: the
    open fails with ELOOP/ENOTDIR instead of following it out of the project.
    """
    nofollow = getattr(os, "O_NOFOLLOW", 0)
    directory = getattr(os, "O_DIRECTORY", 0)
    nonblock = getattr(os, "O_NONBLOCK", 0)
    cloexec = getattr(os, "O_CLOEXEC", 0)
    dfd = os.open(root_real, os.O_RDONLY | directory | cloexec)
    try:
        for part in rel_parts[:-1]:
            nfd = os.open(part, os.O_RDONLY | directory | nofollow | cloexec, dir_fd=dfd)
            os.close(dfd)
            dfd = nfd
        return os.open(rel_parts[-1], os.O_RDONLY | nofollow | nonblock | cloexec, dir_fd=dfd)
    finally:
        os.close(dfd)


def read_prd(path_arg: str, project_root: str):
    """Read the PRD bytes safely. Returns (display_path, data). Raises Refused."""
    if not path_arg or not path_arg.strip():
        raise Refused("PRD-USAGE", "no PRD path given: use --prd <path>")
    if "\x00" in path_arg:
        raise Refused("PRD-USAGE", "the PRD path contains a NUL byte")
    root_abs = os.path.abspath(project_root)
    root_real = os.path.realpath(project_root)
    if not os.path.isdir(root_real):
        raise Refused("PRD-USAGE", f"project root is not a directory: {project_root}")
    candidate = os.path.normpath(os.path.join(root_abs, os.path.expanduser(path_arg)))
    lexically_inside = _within(candidate, root_abs) or _within(candidate, root_real)
    if not lexically_inside:
        raise Refused("PRD-OUTSIDE-PROJECT",
                      f"{path_arg}: the PRD must be inside the project ({root_real}); copy it into the project first")
    real = os.path.realpath(candidate)
    if not _within(real, root_real):
        raise Refused("PRD-SYMLINK-ESCAPE",
                      f"{path_arg}: a symlink on this path leads outside the project; copy the PRD into the project instead")
    if real == root_real:
        raise Refused("PRD-NOT-A-FILE", f"{path_arg}: is the project directory, not a file")
    if not os.path.lexists(real):
        raise Refused("PRD-NOT-FOUND", f"{path_arg}: no such file in {root_real}")
    display = os.path.relpath(real, root_real)

    suffix = os.path.splitext(path_arg)[1].lower()
    if suffix in CONVERTIBLE_SUFFIXES:
        raise Refused("PRD-UNSUPPORTED-FORMAT",
                      f"{display}: {suffix} is not accepted; convert the PRD to Markdown first "
                      f"(for example `pandoc {os.path.basename(path_arg)} -t gfm -o PRD.md`) and pass the .md file")
    if suffix not in MARKDOWN_SUFFIXES:
        raise Refused("PRD-UNSUPPORTED-FORMAT",
                      f"{display}: only Markdown PRDs (.md, .markdown) are accepted")

    try:
        fd = _open_inside(root_real, display.split(os.sep))
    except OSError as exc:
        if exc.errno in (errno.ELOOP, errno.ENOTDIR, getattr(errno, "EMLINK", -1)):
            raise Refused("PRD-SYMLINK-ESCAPE", f"{display}: the path changed to a symlink while it was being opened")
        if exc.errno == errno.ENOENT:
            raise Refused("PRD-NOT-FOUND", f"{display}: no such file in {root_real}")
        if exc.errno in (errno.EACCES, errno.EPERM):
            raise Refused("PRD-UNREADABLE", f"{display}: permission denied")
        raise Refused("PRD-UNREADABLE", f"{display}: {exc.strerror}")
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise Refused("PRD-NOT-A-FILE", f"{display}: not a regular file")
        if st.st_size > MAX_BYTES:
            raise Refused("PRD-TOO-LARGE", f"{display}: {st.st_size} bytes; the limit is {MAX_BYTES}")
        chunks, total = [], 0
        while total <= MAX_BYTES:
            chunk = os.read(fd, 65536)
            if not chunk:
                break
            chunks.append(chunk)
            total += len(chunk)
        data = b"".join(chunks)
    finally:
        os.close(fd)
    if len(data) > MAX_BYTES:
        raise Refused("PRD-TOO-LARGE", f"{display}: larger than {MAX_BYTES} bytes")
    return display, data


def decode_prd(display: str, data: bytes) -> str:
    if not data:
        raise Refused("PRD-EMPTY", f"{display}: the file is empty")
    if b"\x00" in data:
        raise Refused("PRD-BINARY", f"{display}: binary content (NUL bytes); a PRD must be Markdown text")
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise Refused("PRD-BINARY", f"{display}: not UTF-8 text (invalid byte at offset {exc.start})")
    if not text.strip():
        raise Refused("PRD-EMPTY", f"{display}: the file has only whitespace")
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    if text.count("\n") + (0 if text.endswith("\n") else 1) > MAX_LINES:
        raise Refused("PRD-TOO-LARGE", f"{display}: more than {MAX_LINES} lines; the limit is {MAX_LINES}")
    return text


def _is_intent(sec) -> bool:
    number = sec.get("number") or ""
    return number == INTENT_NUMBER or number.startswith(INTENT_NUMBER + ".")


def run_check(path_arg: str, project_root: str, sections_doc, mode: str = "interactive"):
    """Full intake. Returns (exit_code, result dict).

    A missing or empty Section 3.6 part is a warning in both modes, never a failure: it is moved
    from `missing`/`empty` to `intent_to_derive` (unattended: no one can write it, and
    scripts/intent-intake.py derives it at step 4b) or to `intent_to_ask` (interactive: at step 4b
    scripts/intent-intake.py returns action "ask" and the conductor asks the operator).
    """
    sections = sections_doc["sections"]
    base = {"template_id": sections_doc["template_id"], "prd_path": path_arg,
            "required_sections": len(sections), "run_mode": mode}
    try:
        display, data = read_prd(path_arg, project_root)
        base["prd_path"] = display
        base["sha256"] = hashlib.sha256(data).hexdigest()
        text = decode_prd(display, data)
    except Refused as r:
        return EXIT_REFUSED, dict(base, result="refused", code=r.code, message=r.message)
    missing, empty = check_sections(text, sections)
    state = {}
    for sec in missing:
        if _is_intent(sec):
            state[sec["number"]] = "missing"
    for sec in empty:
        if _is_intent(sec):
            state[sec["number"]] = "empty"
    intent = [{"number": sec["number"], "title": sec["title"], "state": state[sec["number"]]}
              for sec in sections if _is_intent(sec) and sec["number"] in state]
    missing = [m for m in missing if not _is_intent(m)]
    empty = [e for e in empty if not _is_intent(e)]
    derive = intent if mode == "unattended" else []
    ask = intent if mode != "unattended" else []
    title = next((h["raw"] for h in parse_headings(text.split("\n")) if h["level"] == 1), None)
    res = dict(base, title=title, missing=missing, empty=empty, intent_to_derive=derive, intent_to_ask=ask,
               template_sha256=sections_doc.get("source", {}).get("template_sha256"))
    if missing or empty:
        return EXIT_FAIL, dict(res, result="fail", code="PRD-INCOMPLETE")
    code = "PRD-OK-INTENT-TO-DERIVE" if derive else "PRD-OK-INTENT-TO-ASK" if ask else "PRD-OK"
    return EXIT_PASS, dict(res, result="pass", code=code)


def _expected_heading(sec) -> str:
    return "#" * int(sec.get("level") or 2) + " " + section_label(sec)


def format_text(res) -> str:
    tid, path = res["template_id"], res["prd_path"]
    if res["result"] == "refused":
        return f"{res['code']} {res['message']}\nPRD-CHECK REFUSED {path} ({tid}): nothing was started."
    derive = res.get("intent_to_derive") or []
    ask = res.get("intent_to_ask") or []
    out = [f"PRD-INTENT-MISSING {section_label(d)} ({d['state']}): warning, not a failure; unattended run, "
           "so the intent will be derived at Phase 1 step 4b" for d in derive]
    out += [f"PRD-INTENT-TO-DERIVE {section_label(d)} ({d['state']}): unattended run; Phase 1 step 4b derives it "
            "with scripts/intent-intake.py, marked derived: true for human sign-off" for d in derive]
    out += [f"PRD-INTENT-MISSING {section_label(a)} ({a['state']}): warning, not a failure; interactive run, "
            "so the operator will be asked for it at Phase 1 step 4b unless scripts/intent-intake.py can read it from the PRD text" for a in ask]
    if res["result"] == "pass":
        n = res["required_sections"]
        if derive:
            out.append(f"PRD-CHECK PASS {path} ({tid}): {n - len(derive)}/{n} required sections present with content, "
                       f"{len(derive)} Section 3.6 part(s) to derive (unattended), sha256={res['sha256']}")
        elif ask:
            out.append(f"PRD-CHECK PASS {path} ({tid}): {n - len(ask)}/{n} required sections present with content, "
                       f"{len(ask)} Section 3.6 part(s) to ask the operator (interactive), sha256={res['sha256']}")
        else:
            return f"PRD-CHECK PASS {path} ({tid}): {n}/{n} required sections present with content, sha256={res['sha256']}"
        return "\n".join(out)
    for m in res["missing"]:
        line = f"PRD-MISSING-SECTION {section_label(m)}: add a heading `{_expected_heading(m)}` with its content"
        if "found" in m:
            line += f" (line {m['found']['line']} has `{m['found']['heading']}`, which does not match the title)"
        out.append(line)
    for e in res["empty"]:
        out.append(f"PRD-EMPTY-SECTION {section_label(e)} (line {e['line']}): the heading is there but has no content")
    bad = len(res["missing"]) + len(res["empty"])
    out.append(f"PRD-CHECK FAIL {path} ({tid}): {bad} of {res['required_sections']} required sections "
               f"missing or empty ({len(res['missing'])} missing, {len(res['empty'])} empty). "
               "Nothing was started. Fix the PRD and run the command again.")
    return "\n".join(out)


# ---------------------------------------------------------------- hook mode

_PROMPT = re.compile(r"\s*/(?:conductor-dev:)?conduct\s+new\s+--prd(?:=|\s+)(.*)\Z", re.S | re.I)
_PROMPT_NO_PATH = re.compile(r"\s*/(?:conductor-dev:)?conduct\s+new\s+--prd=?\s*\Z", re.I)
# `new ... --prd` with the flag anywhere later: refused, so it can never start unchecked.
_PROMPT_PRD_LATER = re.compile(r"\s*/(?:conductor-dev:)?conduct\s+new\s.*?(?<!\S)--prd", re.S | re.I)
_PATH_TOKEN = re.compile(r"^(?:\"([^\"]*)\"|'([^']*)'|(\S+))")
_CONDUCT_CMD = re.compile(r"\s*/(?:conductor-dev:)?conduct(?=\s|\Z)", re.I)
_MODE_FLAG = re.compile(r"(?<!\S)--(unattended|interactive)(?!\S)", re.I)


def split_mode_flag(prompt: str):
    """Remove `--unattended` / `--interactive` words from a /conduct prompt, as commands/conduct.md
    does before routing, so `/conduct --unattended new --prd X` is checked like `/conduct new --prd X`.
    Returns (prompt, flag): flag is 'unattended', 'interactive' (also when both were typed) or ''."""
    m = _CONDUCT_CMD.match(prompt)
    if not m:
        return prompt, ""
    rest = prompt[m.end():]
    flags = {f.lower() for f in _MODE_FLAG.findall(rest)}
    if not flags:
        return prompt, ""
    return prompt[:m.end()] + _MODE_FLAG.sub(" ", rest), "interactive" if "interactive" in flags else "unattended"


def detect_mode(flag: str) -> str:
    """The run mode from scripts/run-mode.sh (flag, then the environment). Only the fixed flag word is
    passed to it. If it cannot run or prints anything unexpected, the mode is interactive, so a missing
    Section 3.6 is asked of the operator rather than derived without a person to sign it off."""
    cmd = ["bash", RUN_MODE] + (["--flag", flag] if flag in MODES else [])
    try:
        if not os.path.isfile(RUN_MODE):
            return "interactive"
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=5)
        mode = json.loads(p.stdout).get("mode") if p.returncode == 0 else None
    except (OSError, ValueError, subprocess.SubprocessError, AttributeError):
        return "interactive"
    return mode if mode in MODES else "interactive"


def parse_prd_prompt(prompt: str):
    """Return the --prd path for `/conduct new --prd <path> ...`, '' if --prd has no value or is
    not right after `new`, or None when the prompt is not a --prd intake at all."""
    if _PROMPT_NO_PATH.match(prompt):
        return ""
    m = _PROMPT.match(prompt)
    if not m:
        return "" if _PROMPT_PRD_LATER.match(prompt) else None
    tm = _PATH_TOKEN.match(m.group(1).strip())
    if not tm:
        return ""
    return next(g for g in tm.groups() if g is not None)


def _hook_check(payload, prompt: str):
    """Return (context, refusal) for a prompt; both are empty when it is not a --prd intake."""
    prompt, flag = split_mode_flag(prompt)
    path_arg = parse_prd_prompt(prompt)
    if path_arg is None:
        return "", ""
    if not path_arg:
        return "", ("PRD-USAGE --prd must come right after `new` and name a path: "
                    "use /conductor-dev:conduct new --prd <path> [description]")
    cwd = payload.get("cwd") if isinstance(payload.get("cwd"), str) and payload.get("cwd") else os.getcwd()
    code, res = run_check(path_arg, cwd, load_sections(), detect_mode(flag))
    text = format_text(res)
    if code != EXIT_PASS:
        return "", text
    return text + "\nprd_intake=" + json.dumps(_state_block(res), sort_keys=True), ""


def hook_main() -> int:
    """Refuse with a JSON block decision and exit 0. Exit 2 is no refusal: a headless Claude Code
    (seen in 2.1.355) reports it as a hook error and goes on with the prompt."""
    context = refusal = ""
    prompt = None
    raw = sys.stdin.buffer.read().decode("utf-8", "replace")
    try:
        payload = json.loads(raw or "{}")
        prompt = payload.get("prompt") if isinstance(payload, dict) else None
        if not isinstance(prompt, str):
            prompt = None
            raise ValueError("the hook input holds no prompt")
        context, refusal = _hook_check(payload, prompt)
        context.encode(sys.stdout.encoding or "utf-8")  # an unprintable result is an error too
    except Exception as exc:  # a --prd intake never proceeds on a check that did not run
        if prompt is None and "--prd" in raw.lower():  # cannot tell whether this is a --prd intake: refuse, never pass unchecked
            refusal = "PRD-USAGE the hook input could not be read; run the command again"
        elif prompt and _CONDUCT_CMD.match(prompt):
            refusal = f"PRD-INTERNAL-ERROR the PRD check could not run: {exc}"
    if refusal:
        print(json.dumps({"decision": "block", "reason": refusal}))
    elif context:
        print(context)
    return 0


def _state_block(res):
    """The `prd_intake` object the conductor records in conductor-state.json."""
    block = {"path": res["prd_path"], "sha256": res["sha256"], "template_id": res["template_id"],
             "template_sha256": res.get("template_sha256"), "required_sections": res["required_sections"],
             "result": res["result"]}
    if res.get("intent_to_derive"):
        block["intent_to_derive"] = [d["number"] for d in res["intent_to_derive"]]
    if res.get("intent_to_ask"):
        block["intent_to_ask"] = [a["number"] for a in res["intent_to_ask"]]
    return block


# ---------------------------------------------------------------- CLI

def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="prd-intake.py", description="Check a PRD against the conductor's prd/v1 sections.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("check", help="check one PRD")
    c.add_argument("--prd", required=True, help="path to the PRD, inside the project")
    c.add_argument("--project-root", default=None, help="project directory (default: current directory)")
    c.add_argument("--mode", choices=MODES, default="interactive",
                   help="run mode (default interactive); a missing Section 3.6 warns and exits 0 in both "
                        "modes: unattended lists it to derive, interactive lists it to ask the operator")
    c.add_argument("--json", action="store_true", help="print the result as JSON")
    sub.add_parser("hook", help="run as a UserPromptSubmit hook (reads hook JSON on stdin)")
    s = sub.add_parser("sections", help="print the required sections")
    s.add_argument("--json", action="store_true")
    e = sub.add_parser("extract", help="extract the section list from the kernel's agents/research.md")
    e.add_argument("--template", required=True)
    args = ap.parse_args(argv)

    if args.cmd == "hook":
        return hook_main()
    if args.cmd == "extract":
        try:
            with open(args.template, encoding="utf-8") as fh:
                sections, digest = extract_template_sections(fh.read())
        except (OSError, ValueError) as exc:
            sys.stderr.write(f"PRD-INTERNAL-ERROR {exc}\n")
            return EXIT_INTERNAL
        doc = {
            "template_id": "prd/v1",
            "source": {"repo": "bulletproof-conductor-kernel", "path": "agents/research.md",
                       "block": TEMPLATE_START, "template_sha256": digest},
            "rule": "Every level-2 heading of the template, and every numbered heading below it, except "
                    "headings whose title is a bracketed placeholder. Generated by `scripts/prd-intake.py extract`.",
            "sections": sections,
        }
        sys.stdout.write(json.dumps(doc, indent=2) + "\n")
        return EXIT_PASS
    try:
        doc = load_sections()
    except (OSError, ValueError) as exc:
        sys.stderr.write(f"PRD-INTERNAL-ERROR cannot load the section list: {exc}\n")
        return EXIT_INTERNAL
    if args.cmd == "sections":
        if args.json:
            sys.stdout.write(json.dumps(doc["sections"], indent=2) + "\n")
        else:
            for sec in doc["sections"]:
                sys.stdout.write(_expected_heading(sec) + "\n")
        return EXIT_PASS
    code, res = run_check(args.prd, args.project_root or os.getcwd(), doc, args.mode)
    if args.json:
        sys.stdout.write(json.dumps(res, indent=2, sort_keys=True) + "\n")
    else:
        (sys.stdout if code == EXIT_PASS else sys.stderr).write(format_text(res) + "\n")
    return code


if __name__ == "__main__":
    sys.exit(main())
