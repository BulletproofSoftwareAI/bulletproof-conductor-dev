#!/usr/bin/env python3
"""prd-intake.py: accept a PRD for `/conduct new --prd <path>` and check its sections.

The conductor builds from a BRD/PRD written to the template the research agent ships
(conductor-kernel `agents/research.md`, "### BRD Template"). This script is the deterministic
gate in front of that: it reads a Markdown PRD from inside the project, compares its headings
with the template's required sections (`schemas/prd-v1.sections.json`, extracted from that
template), and refuses the PRD before any tier classification or state write when a required
section is missing or empty.

Subcommands
  check --prd <path> [--project-root DIR] [--json]
        Check one PRD. The path is resolved inside the project root (default: the current
        directory) and may not leave it, through `..`, an absolute path or a symlink.
  hook  Run as a Claude Code UserPromptSubmit hook. Reads the hook JSON on stdin. Acts only on
        `/conductor-dev:conduct new --prd <path> ...` (or `/conduct new --prd ...`): a passing
        PRD adds its check result to the context; a failing or refused one blocks the prompt
        (exit 2) so no model turn and no Phase 0 runs. Every other prompt passes through.
  sections [--json]
        Print the required sections.
  extract --template <research.md>
        Print the section list extracted from the kernel template, in the format of
        `schemas/prd-v1.sections.json`. The test suite uses it to detect drift.

Exit codes (check)
  0  the PRD has every required section, each with content
  1  one or more required sections are missing or empty (each is named on its own line)
  2  the input was refused or the call was malformed: no such file, outside the project,
     symlink escape, not a regular file, empty, binary or not UTF-8, too large, or not Markdown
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
import sys

PLUGIN_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SECTIONS_FILE = os.path.join(PLUGIN_ROOT, "schemas", "prd-v1.sections.json")

MAX_BYTES = 4 * 1024 * 1024
MARKDOWN_SUFFIXES = (".md", ".markdown")
CONVERTIBLE_SUFFIXES = (".pdf", ".docx", ".doc", ".odt", ".rtf", ".pages")

EXIT_PASS, EXIT_FAIL, EXIT_REFUSED, EXIT_INTERNAL = 0, 1, 2, 3

TEMPLATE_START = "### BRD Template"
TEMPLATE_END = "### BRD Creation Process"

_ATX = re.compile(r"^ {0,3}(#{1,6})(?:[ \t]+(.*?))?(?:[ \t]+#+)?[ \t]*$")
_FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})(.*)$")
_NUMBERED = re.compile(r"^(\d+(?:\.\d+)*)\.?[ \t]+(.+)$")
_HR = re.compile(r"^ {0,3}([-*_])(?:[ \t]*\1){2,}[ \t]*$")
_PLACEHOLDER_LINE = re.compile(r"^(?:\[[^\]]*\]|tbd|todo|tba|\.\.\.|…)\.?$", re.I)


class Refused(Exception):
    """The input cannot be read safely; `code` is the PRD-* token printed to the operator."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


# ---------------------------------------------------------------- Markdown headings

def _strip_inline(text: str) -> str:
    text = re.sub(r"!?\[([^\]]*)\]\([^)]*\)", r"\1", text)  # [text](url) -> text
    return re.sub(r"[*_`]", "", text).strip()


def normalize_title(title: str) -> str:
    """Comparison key for a heading title: case, parentheticals and punctuation do not count."""
    t = _strip_inline(title).lower()
    t = re.sub(r"\([^)]*\)", " ", t)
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


def parse_headings(lines):
    """ATX headings outside fenced code blocks: list of dicts with level, number, title, line (1-based)."""
    out = []
    fence = None  # (char, length) of the open fence
    for i, line in enumerate(lines):
        fm = _FENCE.match(line)
        if fence is None:
            if fm and not (fm.group(1)[0] == "`" and "`" in fm.group(2)):
                fence = (fm.group(1)[0], len(fm.group(1)))
                continue
        else:
            if fm and fm.group(1)[0] == fence[0] and len(fm.group(1)) >= fence[1] and not fm.group(2).strip():
                fence = None
            continue
        hm = _ATX.match(line)
        if hm:
            raw = (hm.group(2) or "").strip()
            number, title = split_number(raw)
            out.append({"level": len(hm.group(1)), "number": number, "title": title, "raw": raw, "line": i + 1})
    return out


def _is_content(line: str) -> bool:
    s = line.strip()
    if not s or _HR.match(line) or _ATX.match(line):
        return False
    return not _PLACEHOLDER_LINE.match(s)


def section_has_content(lines, headings, idx) -> bool:
    """True when heading idx has content before the next heading of the same or a higher level.

    Child headings belong to the section, so a parent whose text sits in its subsections counts
    as filled. HTML comments, horizontal rules and a bare placeholder (TBD, TODO, [..], ...) do not.
    """
    h = headings[idx]
    end = len(lines)
    for nxt in headings[idx + 1:]:
        if nxt["level"] <= h["level"]:
            end = nxt["line"] - 1
            break
    body = "\n".join(lines[h["line"]:end])
    body = re.sub(r"<!--.*?-->", "", body, flags=re.S)
    return any(_is_content(line) for line in body.split("\n"))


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
    """Return (missing, empty): each a list of dicts naming the template section."""
    lines = text.split("\n")
    headings = parse_headings(lines)
    missing, empty = [], []
    for sec in sections:
        want = normalize_title(sec["title"])
        matches = []
        for idx, h in enumerate(headings):
            if normalize_title(h["title"]) != want:
                continue
            if sec.get("number") is None or h["number"] is None or h["number"] == sec["number"]:
                matches.append(idx)
        if not matches:
            entry = {"number": sec.get("number"), "title": sec["title"], "level": sec.get("level", 2)}
            if sec.get("number"):
                same_number = [h for h in headings if h["number"] == sec["number"]]
                if same_number:
                    entry["found"] = {"heading": _heading_label(same_number[0]), "line": same_number[0]["line"]}
            missing.append(entry)
        elif not any(section_has_content(lines, headings, idx) for idx in matches):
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
    return text.replace("\r\n", "\n").replace("\r", "\n")


def run_check(path_arg: str, project_root: str, sections_doc):
    """Full intake. Returns (exit_code, result dict)."""
    sections = sections_doc["sections"]
    base = {"template_id": sections_doc["template_id"], "prd_path": path_arg,
            "required_sections": len(sections)}
    try:
        display, data = read_prd(path_arg, project_root)
        base["prd_path"] = display
        base["sha256"] = hashlib.sha256(data).hexdigest()
        text = decode_prd(display, data)
    except Refused as r:
        return EXIT_REFUSED, dict(base, result="refused", code=r.code, message=r.message)
    missing, empty = check_sections(text, sections)
    title = next((h["raw"] for h in parse_headings(text.split("\n")) if h["level"] == 1), None)
    res = dict(base, title=title, missing=missing, empty=empty,
               template_sha256=sections_doc.get("source", {}).get("template_sha256"))
    if missing or empty:
        return EXIT_FAIL, dict(res, result="fail", code="PRD-INCOMPLETE")
    return EXIT_PASS, dict(res, result="pass", code="PRD-OK")


def _expected_heading(sec) -> str:
    return "#" * int(sec.get("level") or 2) + " " + section_label(sec)


def format_text(res) -> str:
    tid, path = res["template_id"], res["prd_path"]
    if res["result"] == "refused":
        return f"{res['code']} {res['message']}\nPRD-CHECK REFUSED {path} ({tid}): nothing was started."
    if res["result"] == "pass":
        n = res["required_sections"]
        return f"PRD-CHECK PASS {path} ({tid}): {n}/{n} required sections present with content, sha256={res['sha256']}"
    out = []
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

_PROMPT = re.compile(r"^\s*/(?:conductor-dev:)?conduct[ \t]+new[ \t]+--prd(?:=|[ \t]+)(.*)$", re.S)
_PROMPT_NO_PATH = re.compile(r"^\s*/(?:conductor-dev:)?conduct[ \t]+new[ \t]+--prd[ \t]*$")
_PATH_TOKEN = re.compile(r"^(?:\"([^\"]*)\"|'([^']*)'|(\S+))")


def parse_prd_prompt(prompt: str):
    """Return the --prd path for `/conduct new --prd <path> ...`, '' if --prd has no value,
    or None when the prompt is not a --prd intake at all."""
    if _PROMPT_NO_PATH.match(prompt):
        return ""
    m = _PROMPT.match(prompt)
    if not m:
        return None
    tm = _PATH_TOKEN.match(m.group(1).strip())
    if not tm:
        return ""
    return next(g for g in tm.groups() if g is not None)


def hook_main() -> int:
    try:
        payload = json.loads(sys.stdin.read(1024 * 1024) or "{}")
    except ValueError:
        return 0  # not a prompt we can read; the command itself runs the check again
    prompt = payload.get("prompt") if isinstance(payload, dict) else None
    if not isinstance(prompt, str):
        return 0
    path_arg = parse_prd_prompt(prompt)
    if path_arg is None:
        return 0
    if not path_arg:
        sys.stderr.write("PRD-USAGE no PRD path after --prd: use /conductor-dev:conduct new --prd <path> [description]\n")
        return 2
    cwd = payload.get("cwd") if isinstance(payload.get("cwd"), str) and payload.get("cwd") else os.getcwd()
    try:
        doc = load_sections()
        code, res = run_check(path_arg, cwd, doc)
    except Exception as exc:  # a --prd intake never proceeds on a check that did not run
        sys.stderr.write(f"PRD-INTERNAL-ERROR the PRD check could not run: {exc}\n")
        return 2
    if code == EXIT_PASS:
        sys.stdout.write(format_text(res) + "\nprd_intake=" + json.dumps(_state_block(res), sort_keys=True) + "\n")
        return 0
    sys.stderr.write(format_text(res) + "\n")
    return 2


def _state_block(res):
    """The `prd_intake` object the conductor records in conductor-state.json."""
    return {"path": res["prd_path"], "sha256": res["sha256"], "template_id": res["template_id"],
            "template_sha256": res.get("template_sha256"), "required_sections": res["required_sections"],
            "result": res["result"]}


# ---------------------------------------------------------------- CLI

def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="prd-intake.py", description="Check a PRD against the conductor's prd/v1 sections.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("check", help="check one PRD")
    c.add_argument("--prd", required=True, help="path to the PRD, inside the project")
    c.add_argument("--project-root", default=None, help="project directory (default: current directory)")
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
    code, res = run_check(args.prd, args.project_root or os.getcwd(), doc)
    if args.json:
        sys.stdout.write(json.dumps(res, indent=2, sort_keys=True) + "\n")
    else:
        (sys.stdout if code == EXIT_PASS else sys.stderr).write(format_text(res) + "\n")
    return code


if __name__ == "__main__":
    sys.exit(main())
