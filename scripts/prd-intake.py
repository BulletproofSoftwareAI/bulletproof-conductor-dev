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
        --expect-sha256 <hash>: refuse a PRD whose bytes do not have this SHA-256.
        --design <path> --expect-design-sha256 <hash>: also (or, without --prd, only) check a
        design and its images. The hashes are recorded as `approved_sources`; what they cover
        and what they do not prove: docs/APPROVED-SOURCES.md.
  sources [--project-root DIR] [--json]
        Compare the files that `approved_sources` of conductor-state.json names with the hashes
        recorded there. Exits 0 when they match or the run has none, 1 when one differs, 2 when
        the state cannot be read.
  hook  Run as a Claude Code UserPromptSubmit hook. Reads the hook JSON on stdin. Acts only on
        `/conductor-dev:conduct new --prd <path> ...` (or `/conduct new --prd ...`), with or
        without an `--unattended` / `--interactive` word anywhere in the arguments (removed
        before matching, as commands/conduct.md does): a passing PRD (including one whose only
        gap is Section 3.6, in either mode) adds its check result to the context; a failing or
        refused one blocks the prompt (exit 2) so no model turn and no Phase 0 runs.
        `new --design ...` is checked in the same way, and `resume` does what `sources` does.
        Every other prompt passes through, unless one of these options stands where it is not
        read: that is refused. The run mode comes from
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
import shlex
import stat
import subprocess
import sys
import unicodedata

PLUGIN_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SECTIONS_FILE = os.path.join(PLUGIN_ROOT, "schemas", "prd-v1.sections.json")
RUN_MODE = os.path.join(PLUGIN_ROOT, "scripts", "run-mode.sh")
MODES = ("interactive", "unattended")
INTENT_NUMBER = "3.6"  # Section 3.6 Intent Engineering and its parts 3.6.1-3.6.4

MAX_BYTES = 4 * 1024 * 1024
MAX_IMAGES = 12
_SHA256 = re.compile(r"[0-9a-f]{64}")
_IMAGE = re.compile(r"[a-z0-9][a-z0-9-]{0,55}\.(?:png|jpg|webp)")  # the image names of contract bp-design/1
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


def _read_regular(fd: int, display: str) -> bytes:
    """The bytes of an open regular file of at most MAX_BYTES; closes fd."""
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
    return data


def read_prd(path_arg: str, project_root: str, what: str = "PRD"):
    """Read the bytes of the PRD (or of the design) safely. Returns (display_path, data). Raises Refused."""
    if not path_arg or not path_arg.strip():
        raise Refused("PRD-USAGE", f"no {what} path given: use --{what.lower()} <path>")
    if "\x00" in path_arg:
        raise Refused("PRD-USAGE", f"the {what} path contains a NUL byte")
    root_abs = os.path.abspath(project_root)
    root_real = os.path.realpath(project_root)
    if not os.path.isdir(root_real):
        raise Refused("PRD-USAGE", f"project root is not a directory: {project_root}")
    candidate = os.path.normpath(os.path.join(root_abs, os.path.expanduser(path_arg)))
    lexically_inside = _within(candidate, root_abs) or _within(candidate, root_real)
    if not lexically_inside:
        raise Refused("PRD-OUTSIDE-PROJECT",
                      f"{path_arg}: the {what} must be inside the project ({root_real}); copy it into the project first")
    real = os.path.realpath(candidate)
    if not _within(real, root_real):
        raise Refused("PRD-SYMLINK-ESCAPE",
                      f"{path_arg}: a symlink on this path leads outside the project; copy the {what} into the project instead")
    if real == root_real:
        raise Refused("PRD-NOT-A-FILE", f"{path_arg}: is the project directory, not a file")
    if not os.path.lexists(real):
        raise Refused("PRD-NOT-FOUND", f"{path_arg}: no such file in {root_real}")
    display = _as_on_disk(root_real, os.path.relpath(real, root_real))

    suffix = os.path.splitext(path_arg)[1].lower()
    if suffix in CONVERTIBLE_SUFFIXES:
        raise Refused("PRD-UNSUPPORTED-FORMAT",
                      f"{display}: {suffix} is not accepted; convert the {what} to Markdown first "
                      f"(for example `pandoc {os.path.basename(path_arg)} -t gfm -o {what}.md`) and pass the .md file")
    if suffix not in MARKDOWN_SUFFIXES:
        raise Refused("PRD-UNSUPPORTED-FORMAT",
                      f"{display}: only Markdown {what}s (.md, .markdown) are accepted")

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
    return display, _read_regular(fd, display)


def decode_prd(display: str, data: bytes, what: str = "PRD") -> str:
    if not data:
        raise Refused("PRD-EMPTY", f"{display}: the file is empty")
    if b"\x00" in data:
        raise Refused("PRD-BINARY", f"{display}: binary content (NUL bytes); a {what} must be Markdown text")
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


# ---------------------------------------------------------------- approved versions (docs/APPROVED-SOURCES.md)

def _expected(value: str, option: str) -> str:
    if not _SHA256.fullmatch(value.strip().lower()):
        raise Refused("PRD-USAGE", f"{option} needs a SHA-256: 64 characters, 0-9 and a-f")
    return value.strip().lower()


def _must_be(expected: str, actual: str, display: str, code: str) -> None:
    if actual != expected:
        raise Refused(code, f"{display} is not the approved version: approved is SHA-256 {expected}, this is {actual}. "
                            "Put the approved version back, or start a new run with the version that is approved now")


def design_sha256(text_sha256: str, images: dict) -> str:
    """The one hash of a design (contract `bp-design/1`): its text and the names and bytes of all its images."""
    lines = ["bp-design/1", f"text {text_sha256}", *(f"image {images[name]} {name}" for name in sorted(images))]
    return hashlib.sha256(("\n".join(lines) + "\n").encode("ascii")).hexdigest()


def _git(root: str, *args: str, given: bytes | None = None):
    """What git prints, or None when it fails or is not there."""
    try:
        r = subprocess.run(["git", "-c", "core.fsmonitor=false", *args], cwd=root, input=given, capture_output=True,
                           timeout=10, env={**os.environ, "GIT_NO_REPLACE_OBJECTS": "1"})
    except (OSError, subprocess.SubprocessError):
        return None
    return r.stdout if r.returncode == 0 else None


def _as_on_disk(root: str, rel: str) -> str:
    """rel with the names the disk has: some disks take docs/prd.md for docs/PRD.md, and git does not. Where git stores an
    accented name in another form than the disk (core.precomposeunicode), with the name git stores."""
    def same(name):
        return unicodedata.normalize("NFC", name).casefold()
    real = []
    for part in rel.split(os.sep):
        try:
            names = os.listdir(os.path.join(root, *real))
        except OSError:
            names = []
        real.append(part if part in names else next((n for n in names if same(n) == same(part)), part))
    stored = os.fsdecode(_git(root, "--literal-pathspecs", "ls-files", "-z", "-c", "-o", "--", os.sep.join(real)) or b"").split("\0")[0]
    return "/".join(stored.split("/")[:len(real)]) or os.sep.join(real)


def _from_commit(root: str, commit: str, path: str):
    """(the bytes of the file path, {name: bytes or None for no file} of the folder of its images), as the commit holds them.
    The name "" stands for a link or a file in the place of that folder."""
    folder, found = os.path.splitext(path)[0] + "/", {}
    for item in filter(None, os.fsdecode(_git(root, "--literal-pathspecs", "ls-tree", "-z", commit, "--", path, folder[:-1], folder) or b"").split("\0")):
        meta, _, name = item.partition("\t")
        mode, _, oid = meta.split()
        found[name] = _git(root, "cat-file", "blob", oid) if mode.startswith("100") else None
    if found.get(path) is None:
        raise Refused("PRD-NOT-FOUND", f"{path}: no such file in the commit (a link does not count); it has to be committed under this name")
    return found[path], {n[len(folder):]: data for n, data in found.items() if f"{n}/".startswith(folder)}


def _from_disk(root: str, display: str) -> dict:
    """The images of the design display, as they are in the project."""
    folder = os.path.splitext(display)[0]
    if _as_on_disk(root, folder) != folder:
        raise Refused("PRD-UNEXPECTED-FILE", f"{_as_on_disk(root, folder)}/ must be named exactly like {display}")
    try:
        fd = _open_inside(root, folder.split(os.sep))
    except FileNotFoundError:
        return {}  # a design without images
    try:
        names = sorted(os.listdir(fd))
    finally:
        os.close(fd)
    _check_names(folder, names)
    return {n: _read_regular(_open_inside(root, [*folder.split(os.sep), n]), f"{folder}/{n}") for n in names}


def _check_names(folder: str, names) -> None:
    for name in names:
        if not _IMAGE.fullmatch(name):
            raise Refused("PRD-UNEXPECTED-FILE", f"{folder}/ holds {ascii(name)}, which is no image of a design; move it elsewhere")
    if len(names) > MAX_IMAGES:
        raise Refused("PRD-TOO-LARGE", f"{folder}/ holds {len(names)} images; the limit is {MAX_IMAGES}")


def read_source(kind: str, path_arg: str, project_root: str, commit: str | None = None) -> dict:
    """What approved_sources records of a PRD or design, as it is in the project now or in a commit. Raises Refused."""
    root, display = os.path.realpath(project_root), path_arg
    try:
        if commit:
            data, images = _from_commit(root, commit, path_arg)
        else:
            display, data = read_prd(path_arg, project_root, "PRD" if kind == "prd" else kind)
        sha = hashlib.sha256(data).hexdigest()
        if kind == "prd":
            return {"path": display, "sha256": sha}
        decode_prd(display, data, kind)
        if "" in (images if commit else ()):
            raise Refused("PRD-UNEXPECTED-FILE", f"{os.path.splitext(display)[0]} is no folder in the commit; images are in a folder of that name")
        if commit:
            _check_names(os.path.splitext(display)[0], images)
        else:
            images = _from_disk(root, display)
        if None in images.values():
            raise Refused("PRD-NOT-A-FILE", f"the images of {display}: one is not a regular file in the commit")
    except Refused as r:
        raise Refused(r.code.replace("PRD-", f"{kind.upper()}-", 1), r.message)
    except OSError as exc:
        raise Refused("DESIGN-UNREADABLE", f"the images of {display}: {exc.strerror} (a link is not followed)")
    images = {n: hashlib.sha256(d).hexdigest() for n, d in images.items()}
    return {"path": display, "sha256": design_sha256(sha, images), "text_sha256": sha, "images": images}


def _files(entry: dict) -> list:
    return [entry["path"], *(f"{os.path.splitext(entry['path'])[0]}/{n}" for n in entry.get("images", {}))]


def not_kept(root: str, names: list) -> list:
    """Why a commit would not hold these files as they are here, so that no release gate could find the approved version."""
    raw, kept = _git(root, "hash-object", "--no-filters", "--", *names), _git(root, "hash-object", "--", *names)
    if raw is None:
        return []  # no git, or a file is not there, which the other checks name
    ignored = os.fsdecode(_git(root, "check-ignore", "-z", "--stdin", given=os.fsencode("\0".join(names))) or b"").split("\0")
    held = os.fsdecode(_git(root, "--literal-pathspecs", "ls-tree", "-z", "HEAD", "--", *names) or b"").split("\0")
    raw, kept, problems = raw.decode().split(), (kept or b"").decode().split() or [""] * len(names), []
    listed = _git(root, "ls-files", "-z", "-t", "-c", "-o", "--", *(f":(icase,literal){n}" for n in names))
    listed = None if listed is None else [x for x in os.fsdecode(listed).split("\0") if x]
    tracked = [x[2:] for x in listed or [] if x[0] != "?"]
    one_name = (_git(root, "config", "--bool", "core.ignorecase") or b"").strip() == b"true"  # git takes docs/prd.md for docs/PRD.md
    for name, a, b in zip(names, raw, kept):
        own = name if name in tracked else unicodedata.normalize("NFC", name)  # git on macOS holds an accent as one character
        other = next((t for t in tracked if one_name and own not in tracked and t.casefold() == own.casefold()), None)
        if other:
            problems.append(f"git holds {own} as {other} and does not notice the new name: run\n    git mv -- {shlex.quote(other)} {shlex.quote(own)}\nand commit")
        elif listed is not None and not {name, unicodedata.normalize("NFC", name)} & {x[2:] for x in listed}:
            problems.append(f"{name} is in a submodule, in another repository or in .git, so no commit of this project holds it: copy it to a folder of the project itself")
        elif name in ignored:
            problems.append(f"{name} is ignored by git, so no release could hold it: commit it all the same (git add -f)")
        elif a != b and not any(h.endswith(f" {a}\t{name}") for h in held):
            rules = os.fsdecode(_git(root, "check-attr", "-z", "-a", "--", name) or b"").split("\0")
            rules = ", ".join(f"{k}={v}" for k, v in zip(rules[1::3], rules[2::3])) or "none, so core.autocrlf does it"
            problems.append(f"git would store {name} with other bytes than the approved ones. Its git attributes: {rules}. Give this file "
                            "`-text -filter -ident !working-tree-encoding`, after the rule that sets them and in the same file (.gitattributes in "
                            "the project or in a folder of it, or .git/info/attributes), then add it again (git add, with --renormalize if git has it) and commit")
    return problems


def first_record(root: str, commit: str, state: dict):
    """(approved_sources, commit) of the first commit up to `commit` in which the state of this same run has them, or (None, "").
    The state is a file an agent can write; what it was committed with is harder to change unseen."""
    commits = (_git(root, "rev-list", "--reverse", "--topo-order", "--full-history", commit, "--", "conductor-state.json") or b"").decode().split()
    out = _git(root, "cat-file", "--batch", given="".join(f"{c}:./conductor-state.json\n" for c in commits).encode()) or b"" if commits else b""
    for c in commits:
        head, _, out = out.partition(b"\n")
        if not head.split()[-1:] or not head.split()[-1].isdigit():
            continue  # this commit removed the file
        size = int(head.split()[-1])
        data, out = out[:size], out[size + 1:]
        try:
            old = json.loads(data.decode("utf-8-sig"))
        except (ValueError, RecursionError):
            continue
        if isinstance(old, dict) and old.get("approved_sources") is not None:
            ids = [(old.get(k), state.get(k)) for k in ("initiated_at", "workflow_id")]
            # The first id that both have decides. A state that lost its ids is not taken for a new run.
            if next((a == b for a, b in ids if a and b), any(a for a, _ in ids) or not any(b for _, b in ids)):
                return old["approved_sources"], c
    return None, ""


def is_plain(path: str) -> bool:
    """A relative path that every later check can use as it is: git reads a leading `:` as pathspec magic, `~` is a home
    folder, and `..` can lead out of the project."""
    return path.isprintable() and not path.startswith(("/", ":", "~")) and ".." not in path.split("/")


def source_problems(state: dict, project_root: str, commit: str | None = None) -> list:
    """Why the files in the project (or in a commit) are not the approved versions this run was started from; [] when they
    are, or when it was started without any. Used on resume, by scripts/rc-gate.py and by scripts/build-dossier.py."""
    block = state.get("approved_sources")
    first, where = first_record(project_root, commit or "HEAD", state)
    if first is not None and block != first:
        return [f"approved_sources in the state of this run is not what it was first committed with ({where[:12]}): put that back "
                "from this commit, or start a new run, with an initiated_at and a workflow_id of its own"]
    if block is None:
        return []
    if (_git(project_root, "rev-parse", "--is-shallow-repository") or b"").strip() == b"true":
        return ["this clone is shallow, so the first record of this run may be missing: run\n    git fetch --unshallow"]
    unreadable = "in the state of the run is not what prd-intake.py printed at its start"
    if not isinstance(block, dict) or not block or set(block) - {"prd", "design"}:
        return [f"approved_sources {unreadable}"]
    problems = []
    for kind, entry in sorted(block.items()):
        path, sha = (entry.get("path"), entry.get("sha256")) if isinstance(entry, dict) else (None, None)
        if not isinstance(path, str) or not isinstance(sha, str) or not _SHA256.fullmatch(sha):
            problems.append(f"approved_sources.{kind} {unreadable}")
            continue
        named = f"{ascii(path)} in approved_sources.{kind} is not a plain path inside the project"
        if not is_plain(path):
            problems.append(named)
            continue
        names = [path]
        try:
            now = read_source(kind, path, project_root, commit)
            if now["path"] != path:  # what the start records is the file itself, so a link has taken its place
                raise Refused("PRD-SYMLINK", f"{named}; on this disk it is {ascii(now['path'])}")
            names = _files(now)
            _must_be(sha, now["sha256"], path + (" with its images" if kind == "design" else ""), "PRD-SHA256-MISMATCH")
            problems += [] if commit else not_kept(project_root, names)
        except Refused as r:
            problems.append("; ".join([r.message, *(not_kept(project_root, names) if commit else [])]))
    intake = state.get("prd_intake")
    if "prd" in block and not problems and isinstance(intake, dict) and intake.get("sha256") != block["prd"]["sha256"]:
        problems.append("prd_intake and approved_sources.prd in the state of the run name different PRDs")
    return problems


def format_sources(sources: dict) -> str:
    return "\n".join(f"APPROVED-SOURCE {kind} {e['path']} sha256={e['sha256']}"
                     + (f" (the text and {len(e['images'])} image(s))" if isinstance(e.get("images"), dict) else "")
                     for kind, e in sorted(sources.items(), reverse=True))


def run_intake(prd, expect, design, expect_design, project_root: str, sections_doc, mode: str):
    """run_check, with the approved versions that were asked for. Returns (exit_code, result dict). Without the
    options the result is run_check's own."""
    result, sources = {}, {}
    try:
        if prd is None and design is None:
            raise Refused("PRD-USAGE", "name a file with --prd or --design")
        if expect is not None and prd is None:
            raise Refused("PRD-USAGE", "--expect-sha256 needs --prd <path>")
        if (design is None) != (expect_design is None):
            raise Refused("DESIGN-USAGE", "--design <path> and --expect-design-sha256 <hash> go together")
        expect = None if expect is None else _expected(expect, "--expect-sha256")
        expect_design = None if expect_design is None else _expected(expect_design, "--expect-design-sha256")
        if prd is not None:
            code, result = run_check(prd, project_root, sections_doc, mode, expect)
            if code != EXIT_PASS:
                return code, result
            if expect is not None:
                sources["prd"] = {"path": result["prd_path"], "sha256": expect}
        if design is not None:
            sources["design"] = read_source("design", design, project_root)
            _must_be(expect_design, sources["design"]["sha256"], sources["design"]["path"] + " with its images",
                     "DESIGN-SHA256-MISMATCH")
        for kind, entry in sources.items():
            if not is_plain(entry["path"]):
                raise Refused(f"{kind.upper()}-USAGE", f"{ascii(entry['path'])}: rename it; its path starts with `:` or `~`, or holds a control character")
            if lost := not_kept(project_root, _files(entry)):
                raise Refused(f"{kind.upper()}-NOT-KEPT", "; ".join(lost))
    except Refused as r:
        return EXIT_REFUSED, {"template_id": sections_doc["template_id"], "result": "refused", "code": r.code, "message": r.message,
                              "prd_path": (design if r.code.startswith("DESIGN-") else prd) or "(no file)"}
    return EXIT_PASS, dict(result or {"result": "pass", "code": "DESIGN-OK", "run_mode": mode},
                           **({"approved_sources": sources} if sources else {}))


def _is_intent(sec) -> bool:
    number = sec.get("number") or ""
    return number == INTENT_NUMBER or number.startswith(INTENT_NUMBER + ".")


def run_check(path_arg: str, project_root: str, sections_doc, mode: str = "interactive", expect: str | None = None):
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
        if expect is not None:
            _must_be(expect, base["sha256"], display, "PRD-SHA256-MISMATCH")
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
    if res["result"] == "pass" and res.get("approved_sources"):
        checked = [format_text(dict(res, approved_sources=None))] if "prd_path" in res else []
        return "\n".join([*checked, format_sources(res["approved_sources"])])
    if res["code"].startswith("DESIGN-"):
        return f"{res['code']} {res['message']}\nDESIGN-CHECK REFUSED {res['prd_path']}: nothing was started."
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
_PROMPT_DESIGN = re.compile(r"\s*/(?:conductor-dev:)?conduct\s+new\s+(?=--design(?:[=\s]|\Z))", re.I)
_PROMPT_RESUME = re.compile(r"\s*/(?:conductor-dev:)?conduct\s+(?:--token-cap(?:=|\s+)\S+\s+)*[\"']?resume(?=[\"'\s]|\Z)", re.I)
_SOURCE_OPTION = re.compile(r"--(expect-sha256|design|expect-design-sha256|token-cap)(?:=|\s+|\Z)", re.I)
# One of these options where it is not read. no_source_option first makes every kind of dash and `_` a hyphen and drops quotes.
_SOURCE_ELSEWHERE = re.compile(r"(?:--|(?<![\w)])-)(?:expect|sha-?256)|(?<![\w-])(?:-{2,}|(?<!\))-)design(?![\w-])", re.I)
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
    """Return (path, the text after it) for `/conduct new --prd <path> ...`. The path is '' if --prd has no
    value or is not right after `new`, and None when the prompt is not a --prd intake at all."""
    if _PROMPT_NO_PATH.match(prompt):
        return "", ""
    m = _PROMPT.match(prompt)
    if not m:
        return ("" if _PROMPT_PRD_LATER.match(prompt) else None), ""
    after = m.group(1).strip()
    tm = _PATH_TOKEN.match(after)
    if not tm:
        return "", ""
    return next(g for g in tm.groups() if g is not None), after[tm.end():]


def no_source_option(text: str) -> None:
    text = "".join("-" if unicodedata.category(c) == "Pd" or c in "_\u2212" else c for c in text
                   if unicodedata.category(c) != "Cf" and c not in "\"'`")
    if _SOURCE_ELSEWHERE.search(text):
        raise Refused("PRD-USAGE", "--expect-sha256 <hash>, --design <path> and --expect-design-sha256 <hash> come right after `new`, or "
                                   "after the path of --prd, and before the description; type each with two hyphens. In a description, name such an option "
                                   "without the hyphens (`a design option`)")


def take_options(text: str) -> dict:
    """The options at the start of text, up to the first word of the description (--token-cap may stand between
    them; commands/conduct.md reads it). Raises Refused for one that is given twice or without a value."""
    found, text = {}, text.lstrip()
    while m := _SOURCE_OPTION.match(text):
        name, value = m.group(1).lower(), _PATH_TOKEN.match(text[m.end():])
        if name != "token-cap" and (name in found or not value or value.group().startswith("--")):
            raise Refused("PRD-USAGE", f"--{name} must be given once, with a value")
        if value:
            found[name] = next(g for g in value.groups() if g is not None)
        text = text[m.end() + (value.end() if value else 0):].lstrip()
    no_source_option(text)
    return found


def resume_check(cwd: str) -> int:
    """On `resume`: the approved versions this run was started from must still be the files in the project."""
    try:
        with open(os.path.join(cwd, "conductor-state.json"), encoding="utf-8-sig") as fh:
            state = json.load(fh)
    except (OSError, ValueError, RecursionError):
        return 0  # commands/conduct.md says what a missing or damaged state means
    if not isinstance(state, dict):
        return 0
    problems = source_problems(state, cwd)
    if problems:
        sys.stderr.write("".join(f"APPROVED-SOURCE-CHANGED {p}\n" for p in problems) + "Nothing was resumed.\n")
        return 2
    if state.get("approved_sources"):
        sys.stdout.write(format_sources(state["approved_sources"]) + "\n")
    return 0


def hook_main() -> int:
    try:
        raw = sys.stdin.read()
        payload = json.loads(raw or "{}")
    except ValueError:
        if any(o in raw.lower() for o in ("--prd", "--design", "--expect-")):  # cannot tell whether this is an intake: refuse, never pass unchecked
            sys.stderr.write("PRD-USAGE the hook input could not be read; run the command again\n")
            return 2
        return 0
    prompt = payload.get("prompt") if isinstance(payload, dict) else None
    if not isinstance(prompt, str):
        return 0
    prompt, flag = split_mode_flag(prompt)
    path_arg, rest = parse_prd_prompt(prompt)
    if path_arg == "":
        sys.stderr.write("PRD-USAGE --prd must come right after `new` and name a path: "
                         "use /conductor-dev:conduct new --prd <path> [--expect-sha256 <hash>] "
                         "[--design <path> --expect-design-sha256 <hash>] [description]\n")
        return 2
    options, design, command = {}, _PROMPT_DESIGN.match(prompt), _CONDUCT_CMD.match(prompt)
    try:
        if path_arg is not None or design:
            options = take_options(prompt[design.end():] if design else rest)
        elif command:
            no_source_option(prompt[command.end():])
    except Refused as r:
        sys.stderr.write(f"{r.code} {r.message}\nNothing was started.\n")
        return 2
    cwd = payload.get("cwd") if isinstance(payload.get("cwd"), str) and payload.get("cwd") else os.getcwd()
    try:
        if _PROMPT_RESUME.match(prompt):
            return resume_check(cwd)
        if path_arg is None and not design:
            return 0
        code, res = run_intake(path_arg, options.get("expect-sha256"), options.get("design"), options.get("expect-design-sha256"),
                               cwd, load_sections(), detect_mode(flag))
    except Exception as exc:  # a --prd intake never proceeds on a check that did not run
        sys.stderr.write(f"PRD-INTERNAL-ERROR the PRD check could not run: {exc}\n")
        return 2
    if code == EXIT_PASS:
        sources = res.get("approved_sources")
        sys.stdout.write(format_text(res) + "\n" + (f"approved_sources={json.dumps(sources, sort_keys=True)}\n" if sources else "")
                         + (f"prd_intake={json.dumps(_state_block(res), sort_keys=True)}\n" if path_arg is not None else ""))
        return 0
    sys.stderr.write(format_text(res) + "\n")
    return 2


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
    c.add_argument("--prd", help="path to the PRD, inside the project")
    c.add_argument("--expect-sha256", metavar="HASH", help="refuse a PRD with any other SHA-256")
    c.add_argument("--design", help="path to a design, inside the project; its images are in the folder of the same name beside it")
    c.add_argument("--expect-design-sha256", metavar="HASH", help="refuse a design with any other hash (docs/APPROVED-SOURCES.md)")
    c.add_argument("--project-root", default=None, help="project directory (default: current directory)")
    c.add_argument("--mode", choices=MODES, default="interactive",
                   help="run mode (default interactive); a missing Section 3.6 warns and exits 0 in both "
                        "modes: unattended lists it to derive, interactive lists it to ask the operator")
    c.add_argument("--json", action="store_true", help="print the result as JSON")
    a = sub.add_parser("sources", help="compare the approved versions this run was started from with the project's files")
    a.add_argument("--project-root", default=None, help="project directory (default: current directory)")
    a.add_argument("--json", action="store_true", help="print the result as JSON")
    sub.add_parser("hook", help="run as a UserPromptSubmit hook (reads hook JSON on stdin)")
    s = sub.add_parser("sections", help="print the required sections")
    s.add_argument("--json", action="store_true")
    e = sub.add_parser("extract", help="extract the section list from the kernel's agents/research.md")
    e.add_argument("--template", required=True)
    args = ap.parse_args(argv)

    if args.cmd == "hook":
        return hook_main()
    if args.cmd == "sources":
        root = args.project_root or os.getcwd()
        try:
            with open(os.path.join(root, "conductor-state.json"), encoding="utf-8-sig") as fh:
                state = json.load(fh)
            if not isinstance(state, dict):
                raise ValueError("not a JSON object")
        except (OSError, ValueError, RecursionError) as exc:
            sys.stderr.write(f"PRD-USAGE conductor-state.json cannot be read: {exc}\n")
            return EXIT_REFUSED
        sources, problems = state.get("approved_sources"), source_problems(state, root)
        if args.json:
            sys.stdout.write(json.dumps({"approved_sources": sources, "problems": problems}, indent=2, sort_keys=True) + "\n")
        elif problems:
            sys.stderr.write("".join(f"APPROVED-SOURCE-CHANGED {p}\n" for p in problems))
        else:
            sys.stdout.write((format_sources(sources) if sources else "This run was started without an approved version to check.") + "\n")
        return EXIT_FAIL if problems else EXIT_PASS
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
    code, res = run_intake(args.prd, args.expect_sha256, args.design, args.expect_design_sha256,
                           args.project_root or os.getcwd(), doc, args.mode)
    if args.json:
        sys.stdout.write(json.dumps(res, indent=2, sort_keys=True) + "\n")
    else:
        (sys.stdout if code == EXIT_PASS else sys.stderr).write(format_text(res) + "\n")
    return code


if __name__ == "__main__":
    sys.exit(main())
