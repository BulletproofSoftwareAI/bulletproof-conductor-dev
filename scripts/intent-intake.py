#!/usr/bin/env python3
"""intent-intake.py: decide how the conductor fills conductor-state.json's intent block.

Usage: intent-intake.py --prd PATH --mode unattended|interactive

Reads the PRD/BRD (Markdown), looks for Section 3.6 Intent Engineering and its four
parts (objectives, trade-offs, delegation boundaries, hard limits), and prints one JSON
object on stdout:

  action "parse"   Section 3.6 is complete. Both modes: read the intent from it.
  action "ask"     Interactive mode, Section 3.6 missing or incomplete: ask the operator
                   for the parts listed in "missing" (the behaviour before this script).
  action "derive"  Unattended mode, Section 3.6 missing or incomplete: never ask. Use
                   "derived_intent", built from the PRD's own goals, users and
                   constraints. It carries derived: true, derived_from (the PRD sections
                   it came from), derived_fields and sign_off_required: true, so the
                   final report flags it for human sign-off.

When Section 3.6 carries the research agent's marker line
  > Derived in an unattended run from sections <list>; needs human sign-off.
it was written by an agent, not a person. "derived_marker" then gives the flags to
record with the parsed intent (derived: true, derived_from, sign_off_required: true),
so the final report still lists it for sign-off.

The derivation is deterministic: the same PRD always gives the same block. The PRD is
untrusted input. It is only read as text, never executed or interpolated into a command,
and every item copied from it is truncated to ITEM_MAX characters.

Exit 0 on success, 2 on a usage error or an unreadable PRD.
"""
import argparse
import json
import re
import sys
from pathlib import Path

ITEM_MAX = 300
HEADING_MAX = 500          # a heading line longer than this is cut before any regex sees it
PRD_MAX_BYTES = 2_000_000  # a PRD larger than this is refused (exit 2) rather than parsed
MAX_OBJECTIVES = 10
MAX_LIST = 20
PARTS = ("objectives", "trade_offs", "delegation_boundaries", "hard_limits")
PART_PATTERNS = {
    "objectives": re.compile(r"objective|goal", re.I),
    "trade_offs": re.compile(r"trade[\s-]?off", re.I),
    "delegation_boundaries": re.compile(r"delegation", re.I),
    "hard_limits": re.compile(r"hard[\s-]?limit|inviolable", re.I),
}

HEADING = re.compile(r"^(#{1,6})[ \t]+(.*)$")
NUMBERING = re.compile(r"^(?:§\s*)?((?:\d+\.)*\d+)\.?\s+")
FENCE = re.compile(r"^\s*(```|~~~)")
INTENT_HEADING = re.compile(r"intent\s+engineering", re.I)

GOAL_HEADING = re.compile(r"\b(objectives?|goals?)\b", re.I)
SUCCESS_HEADING = re.compile(r"success\s+(metrics?|criteria)|\bkpis?\b|key\s+performance", re.I)
PURPOSE_HEADING = re.compile(r"\b(purpose|vision|overview|executive\s+summary|problem\s+statement)\b", re.I)
USER_HEADING = re.compile(r"\b(personas?|users?|stakeholders?|audiences?|actors?|customers?|roles?)\b", re.I)
USER_EXCLUDE = re.compile(
    r"journey|stor(y|ies)|interface|experience|\bui\b|\bux\b|acceptance|testing|requirement|management|document"
    r"|flows?\b|accounts?\b|guide|manual|feedback|data|authenticat|permission", re.I)
CONSTRAINT_HEADING = re.compile(
    r"constraints?|hard[\s-]?limits?|security\s+requirements?|compliance|regulat|privacy|limitations?", re.I)
OUT_OF_SCOPE_HEADING = re.compile(r"out[\s-]+of[\s-]+scope|non[\s-]?goals?", re.I)

# Defaults the derivation adds. They are generic engineering policy, never operator-specific.
BASELINE_HARD_LIMITS = [
    "No hardcoded secrets",
    "No force push to main",
    "No placeholder or stub implementations",
]
DEFAULT_TRADE_OFFS = [
    {"dimension_a": "speed", "dimension_b": "security",
     "resolution": "Security wins.", "fallback": "Security wins."},
    {"dimension_a": "velocity", "dimension_b": "thoroughness",
     "resolution": "Thoroughness wins for authentication, authorization, data handling and anything a hard "
                   "limit names; velocity wins elsewhere.",
     "fallback": "Thoroughness wins."},
    {"dimension_a": "scope", "dimension_b": "schedule",
     "resolution": "Deliver every requirement the PRD states; never add scope the PRD does not ask for.",
     "fallback": "Keep to the PRD's scope."},
]
DEFAULT_DELEGATION = {
    "autonomous": ["code generation", "test creation", "documentation", "linting fixes",
                   "refactoring inside the PRD's scope"],
    "human_in_loop": ["dependency additions", "API contract changes", "database migrations"],
    "human_only": ["production deployments", "security policy changes", "license decisions"],
}


class Section:
    def __init__(self, level, raw_title, line_no):
        self.level = level
        self.raw_title = raw_title
        m = NUMBERING.match(raw_title)
        self.number = m.group(1) if m else ""
        self.title = raw_title[m.end():].strip() if m else raw_title.strip()
        self.line_no = line_no
        self.body = []
        self.children = []
        self.parent = None

    def label(self):
        return self.raw_title.strip()

    def subtree(self):
        yield self
        for c in self.children:
            yield from c.subtree()

    def subtree_text(self):
        return "\n".join("\n".join(s.body) for s in self.subtree())


def strip_comments(text):
    """Remove <!-- ... --> in one linear pass. An unclosed comment runs to the end, as in Markdown.
    (A lazy regex for this was quadratic on many unclosed openers: 200 KB took ~25 s.)"""
    out, pos = [], 0
    while True:
        start = text.find("<!--", pos)
        if start < 0:
            out.append(text[pos:])
            break
        out.append(text[pos:start])
        end = text.find("-->", start + 4)
        if end < 0:
            break
        pos = end + 3
    return "".join(out)


def parse_sections(text):
    root = Section(0, "", 0)
    stack = [root]
    in_fence = False
    text = strip_comments(text)
    for n, line in enumerate(text.splitlines(), 1):
        if FENCE.match(line):
            in_fence = not in_fence
            stack[-1].body.append(line)
            continue
        m = None if in_fence else HEADING.match(line[:HEADING_MAX])
        if not m:
            stack[-1].body.append(line)
            continue
        # Trailing closing hashes and spaces are stripped with rstrip, not a regex:
        # a backtracking pattern here took ~30 s on one 2,000-space heading line.
        sec = Section(len(m.group(1)), m.group(2).rstrip().rstrip("#").rstrip(), n)
        while stack[-1].level >= sec.level:
            stack.pop()
        sec.parent = stack[-1]
        stack[-1].children.append(sec)
        stack.append(sec)
    return root


def clean(item):
    item = re.sub(r"^\s*(?:[-*+]|\d+[.)])\s+", "", item)
    item = re.sub(r"^\[[ xX]\]\s*", "", item)
    item = re.sub(r"[*_`]+", "", item)
    item = re.sub(r"\s+", " ", item).strip(" |")
    if len(item) > ITEM_MAX:
        item = item[:ITEM_MAX - 1].rstrip() + "…"
    return item


def is_placeholder(item):
    stripped = re.sub(r"\[[^\]]*\]", "", item)
    return not re.search(r"[A-Za-z0-9]", stripped) or bool(re.fullmatch(r"(TBD|TODO|N/?A|-+)", item.strip(), re.I))


def table_rows(lines):
    """Yield (header, row) dicts for each Markdown table in lines."""
    header = None
    for line in lines:
        s = line.strip()
        if not (s.startswith("|") and s.count("|") >= 2):
            header = None
            continue
        cells = [c.strip() for c in s.strip("|").split("|")]
        if header is None:
            header = [clean(c).lower() for c in cells]
            continue
        if all(re.fullmatch(r":?-{2,}:?", c) for c in cells if c):
            continue
        yield header, dict(zip(header, (clean(c) for c in cells)))


def pick(row, header, pattern, exclude_first_id=True):
    for h in header:
        if re.search(pattern, h) and row.get(h):
            return row[h]
    for i, h in enumerate(header):
        v = row.get(h, "")
        if exclude_first_id and i == 0 and (re.fullmatch(r"[A-Za-z]{1,4}-?\d+", v) or h in ("id", "#")):
            continue
        if v:
            return v
    return ""


def list_items(lines):
    items = []
    for line in lines:
        if re.match(r"^\s*(?:[-*+]|\d+[.)])\s+\S", line):
            items.append(clean(line))
    return items


def paragraphs(lines):
    paras, cur = [], []
    for line in lines:
        s = line.strip()
        if not s or s.startswith("|") or s.startswith(">") or FENCE.match(s) or re.match(r"^(?:[-*+]|\d+[.)])\s", s):
            if cur:
                paras.append(clean(" ".join(cur)))
                cur = []
            continue
        cur.append(s)
    if cur:
        paras.append(clean(" ".join(cur)))
    return [p for p in paras if p]


def items_of(section, value_pattern):
    """Items of one section's own body: table cells, then bullets, then paragraphs."""
    out = []
    for header, row in table_rows(section.body):
        v = pick(row, header, value_pattern)
        if v and not is_placeholder(v):
            out.append((v, row, header))
    if not out:
        out = [(i, None, None) for i in list_items(section.body) if not is_placeholder(i)]
    if not out:
        out = [(p, None, None) for p in paragraphs(section.body) if not is_placeholder(p)]
    return out


def subtree_items(section, value_pattern):
    """items_of for a section and every sub-section under it."""
    out = []
    for s in section.subtree():
        out += items_of(s, value_pattern)
    return out


def dedupe(seq):
    seen, out = set(), []
    for x in seq:
        k = x.lower()
        if k not in seen:
            seen.add(k)
            out.append(x)
    return out


def find_intent_section(root):
    for s in root.subtree():
        if s is root:
            continue
        if INTENT_HEADING.search(s.title) or (s.number == "3.6" and re.search(r"intent", s.title, re.I)):
            return s
    return None


# Instruction sentences of the BRD template's Section 3.6, which are not content.
TEMPLATE_PROSE = re.compile(r"must never be violated regardless|this section is mandatory|include any organization-wide",
                            re.I)


def filled_items(section):
    """Content of one section of Section 3.6. A table row counts only when none of its cells is a
    template placeholder ([...]); list items and paragraphs count unless they are placeholders or
    the template's own instructions."""
    out = []
    for header, row in table_rows(section.body):
        cells = [v for v in row.values() if v]
        if cells and not any(is_placeholder(v) for v in cells):
            out.append(" | ".join(cells))
    out += [i for i in list_items(section.body) if not is_placeholder(i)]
    out += [p for p in paragraphs(section.body) if not is_placeholder(p) and not TEMPLATE_PROSE.search(p)]
    return out


def intent_parts_found(sec):
    """Which of the four parts the Section 3.6 subtree really fills (placeholders do not count)."""
    found = []
    for part, pat in PART_PATTERNS.items():
        holders = [c for c in sec.subtree() if c is not sec and pat.search(c.title)]
        if holders:
            if any(filled_items(x) for h in holders for x in h.subtree()):
                found.append(part)
        elif not sec.children:
            # A flat Section 3.6 with no sub-headings: look for the part's name in its text.
            if pat.search("\n".join(sec.body)) and filled_items(sec):
                found.append(part)
    return found


# Intent fields outside the four required parts that a Section 3.6 may fill under its own heading.
EXTRA_PATTERNS = {
    "users": USER_HEADING,
    "prohibited_behaviors": re.compile(r"prohibit", re.I),
}


def extras_found(sec):
    """Which of users / prohibited_behaviors the Section 3.6 subtree fills under its own heading (a
    heading that also names one of the four parts does not count). These are kept as written."""
    found = []
    for key, pat in EXTRA_PATTERNS.items():
        holders = [c for c in sec.subtree() if c is not sec and pat.search(c.title)
                   and not any(p.search(c.title) for p in PART_PATTERNS.values())]
        if any(filled_items(x) for h in holders for x in h.subtree()):
            found.append(key)
    return found


def outside(sec, excluded):
    p = sec
    while p is not None:
        if p is excluded:
            return False
        p = p.parent
    return True


def top_matches(sections, pred):
    """Sections matching pred whose ancestors do not also match (a match covers its subtree)."""
    hits = [s for s in sections if pred(s)]
    ids = {id(s) for s in hits}
    out = []
    for s in hits:
        p, nested = s.parent, False
        while p is not None:
            if id(p) in ids:
                nested = True
                break
            p = p.parent
        if not nested:
            out.append(s)
    return out


def derive(root, intent_sec, prd_name):
    # A single level-1 heading is the document title ("# PRD: User management") and is not a section.
    # With two or more, the document uses level 1 for its sections.
    min_level = 1 if sum(1 for c in root.children if c.level == 1) >= 2 else 2
    sections = [s for s in root.subtree() if s is not root and s.level >= min_level and outside(s, intent_sec)]
    used, notes = [], []

    # Objectives: goal/objective sections first, then success criteria, then purpose/overview.
    objectives = []
    goal_secs = top_matches(sections, lambda s: GOAL_HEADING.search(s.title) and not USER_HEADING.search(s.title))
    for s in goal_secs:
        got = subtree_items(s, r"objective|goal|description")
        if got:
            used.append(s.label())
        for value, row, header in got:
            signals = []
            if row is not None:
                for h in header:
                    if re.search(r"metric|signal|target|measure|kpi", h) and row.get(h) and not is_placeholder(row[h]):
                        signals.append(f"{h}: {row[h]}")
            objectives.append((value, signals))
    if not objectives:
        for s in sections:
            if SUCCESS_HEADING.search(s.title):
                got = items_of(s, r"criteri|kpi|metric|description")
                if got:
                    used.append(s.label())
                objectives += [(v, []) for v, _, _ in got]
        if objectives:
            notes.append("No objectives or goals section; objectives come from the success criteria.")
    if not objectives:
        for s in sections:
            if PURPOSE_HEADING.search(s.title):
                paras = paragraphs(s.body)
                if paras:
                    used.append(s.label())
                    objectives.append((paras[0], []))
                    break
        if objectives:
            notes.append("No objectives, goals or success criteria; the objective comes from the overview.")
    if not objectives:
        objectives.append((f"Deliver every requirement stated in {prd_name}, passing all conductor quality gates", []))
        notes.append("The PRD states no goals, success criteria or overview; a generic delivery objective was used.")
    seen, obj_out = set(), []
    for value, signals in objectives:
        if value.lower() in seen:
            continue
        seen.add(value.lower())
        if len(value) < 5:
            continue
        obj_out.append({"id": f"obj-{len(obj_out) + 1}", "goal": value,
                        "signals": signals, "priority": len(obj_out) + 1, "constraints": []})
        if len(obj_out) >= MAX_OBJECTIVES:
            break

    # Users: persona / user / stakeholder sections.
    users = []
    for s in top_matches(sections, lambda s: USER_HEADING.search(s.title) and not USER_EXCLUDE.search(s.title)):
        got = []
        for c in s.children:
            if is_placeholder(c.title) or USER_EXCLUDE.search(c.title):
                continue
            name = clean(re.sub(r"^persona\s*\d*\s*:\s*", "", c.title, flags=re.I))
            paras = paragraphs(c.body)
            got.append(f"{name}: {paras[0]}" if paras else name)
        for value, row, header in items_of(s, r"role|persona|user|group|description"):
            if row is not None:
                for h in header:
                    if re.search(r"^name$|group", h) and row.get(h) and not is_placeholder(row[h]) \
                            and row[h].lower() not in value.lower():
                        value = f"{value} ({row[h]})"
                        break
            got.append(value)
        got = [g for g in got if g and not is_placeholder(g)]
        if got:
            used.append(s.label())
            users += got
    users = dedupe(users)[:MAX_LIST]
    if not users:
        notes.append("The PRD names no users, personas or stakeholders.")

    # Hard limits: the PRD's own constraints, security, compliance and privacy sections.
    limits = []
    for s in top_matches(sections, lambda s: CONSTRAINT_HEADING.search(s.title) and not OUT_OF_SCOPE_HEADING.search(s.title)):
        got = subtree_items(s, r"constraint|requirement|limit|description|rule")
        rendered = []
        for value, row, header in got:
            kind = row.get(header[0], "") if row is not None and header and header[0] in ("type", "category") else ""
            rendered.append(f"{kind}: {value}" if kind and kind.lower() not in value.lower() else value)
        if rendered:
            used.append(s.label())
            limits += rendered
    if not limits:
        notes.append("The PRD states no constraints; only the baseline hard limits apply.")
    hard_limits = dedupe(limits)[:MAX_LIST] + [b for b in BASELINE_HARD_LIMITS
                                               if b.lower() not in {x.lower() for x in limits}]

    # Prohibited behaviours: building what the PRD puts out of scope.
    prohibited = []
    for s in top_matches(sections, lambda s: OUT_OF_SCOPE_HEADING.search(s.title)):
        got = subtree_items(s, r"item|feature|capabilit|description")
        if got:
            used.append(s.label())
        prohibited += [f"Building out-of-scope item: {v}" for v, _, _ in got]
    prohibited = dedupe(prohibited)[:MAX_LIST]

    intent = {
        "objectives": obj_out,
        "trade_offs": [dict(t) for t in DEFAULT_TRADE_OFFS],
        "delegation_boundaries": {k: list(v) for k, v in DEFAULT_DELEGATION.items()},
        "hard_limits": hard_limits,
        "users": users,
    }
    if prohibited:
        intent["prohibited_behaviors"] = prohibited
    derived_from = dedupe(used) + ["unattended defaults: trade_offs, delegation_boundaries, baseline hard_limits"]
    return intent, derived_from, notes


DERIVED_MARKER = re.compile(
    r"^[ \t]*>[ \t]*Derived in an unattended run from sections?[ \t]+([^;\n]{1,%d});[ \t]*needs human sign-off"
    % ITEM_MAX, re.I | re.M)


def derived_marker(sec):
    """The research agent's 'derived in an unattended run' marker in Section 3.6, if any."""
    m = DERIVED_MARKER.search("\n".join(sec.body)[:20000])
    if not m:
        return None
    sources = [clean(x) for x in re.split(r",|\band\b", m.group(1)) if clean(x)][:MAX_LIST]
    return {
        "derived": True,
        "derived_from": sources or ["Section 3.6 (written by the research agent in an unattended run)"],
        "sign_off_required": True,
        "derivation_notes": ["Section 3.6 was written by the research agent in an unattended run, "
                             "not by a stakeholder."],
    }


def main(argv):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--prd", required=True, help="path to the PRD/BRD Markdown file")
    ap.add_argument("--mode", required=True, choices=("unattended", "interactive"))
    args = ap.parse_args(argv)

    path = Path(args.prd)
    try:
        if path.stat().st_size > PRD_MAX_BYTES:
            print(f"intent-intake.py: PRD {path} is larger than {PRD_MAX_BYTES} bytes", file=sys.stderr)
            return 2
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError as e:
        print(f"intent-intake.py: cannot read PRD {path}: {e.strerror}", file=sys.stderr)
        return 2

    root = parse_sections(text)
    sec = find_intent_section(root)
    found = intent_parts_found(sec) if sec else []
    missing = [p for p in PARTS if p not in found]
    also_filled = extras_found(sec) if sec else []
    out = {
        "prd": str(path),
        "mode": args.mode,
        "section_3_6": {"present": sec is not None, "heading": sec.label() if sec else None,
                        "found": found, "missing": missing},
    }
    if also_filled:
        out["section_3_6"]["also_filled"] = also_filled
    marker = derived_marker(sec) if sec else None
    if marker:
        out["derived_marker"] = marker
    if not missing:
        out["action"] = "parse"
    elif args.mode == "interactive":
        out["action"] = "ask"
        out["ask"] = {"missing": missing,
                      "reason": "Section 3.6 Intent Engineering is missing" if sec is None
                      else "Section 3.6 Intent Engineering does not fill: " + ", ".join(missing)}
    else:
        intent, derived_from, notes = derive(root, sec, path.name)
        # Keep what Section 3.6 fills: derive only its missing parts, and users / prohibited_behaviors
        # only when it does not provide them.
        derived = {k: v for k, v in intent.items()
                   if (k in missing or k not in PARTS) and k not in also_filled}
        if "users" in also_filled:
            notes = [n for n in notes if not n.startswith("The PRD names no users")]
        if also_filled:
            notes.append("Section 3.6 fills " + ", ".join(also_filled) + "; kept as written, not derived.")
        derived.update({
            "derived": True,
            "derived_from": derived_from,
            "derived_fields": [k for k in derived if k in PARTS or k in ("users", "prohibited_behaviors")],
            "sign_off_required": True,
            "derivation_notes": notes,
        })
        out["action"] = "derive"
        out["derived_intent"] = derived
    json.dump(out, sys.stdout, indent=2, ensure_ascii=False)
    sys.stdout.write("\n")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
