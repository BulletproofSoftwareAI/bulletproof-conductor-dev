#!/usr/bin/env python3
"""test-adoption-default.py — adopting or updating existing software defaults to tier MINOR.

THE HOLE. The 5-signal matrix scores adoption work (installing, upgrading or reviving a third-party
or existing codebase) on the size of the code that arrives, not on the work left to do, so such a
run scores STANDARD and runs the full phase ladder. Rescoring the Type signal alone moves it by
about 0.4, which rarely leaves STANDARD.

THE FIX UNDER TEST. The dev-domain Adoption Default:
  1. agents/conductor.md carries an "Adoption Default" section between "Tier Thresholds" and
     "Tier Classification Protocol" that sets MINOR for adoption work, still shows the score, lets
     only the operator raise the tier through one AskUserQuestion, records the choice as
     `tier_override: true` with the operator's words in `tier_rationale`, and forbids raising it
     on the conductor's own initiative.
  2. commands/conduct.md applies it where `/conduct new` classifies the tier: init step 3a, before
     the state file is created (3b), and outside the canonical block (which is synced from the
     kernel and must not carry dev-domain rules).
  3. schemas/conductor-state.schema.json declares `tier_rationale` (the schema forbids unknown
     properties), and a state recording an operator override validates against it when
     jsonschema is importable.

Controls: a conductor.md without the section, a conduct.md whose step 3a does not apply it, and a
schema without `tier_rationale` each fail their check.

Usage: python3 tests/test-adoption-default.py
Exit 0 = all pass.
"""

import copy
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PASS = FAIL = 0

REQUIRED = {
    "names adoption work": r"adopts or updates existing software",
    "sets MINOR whatever the score says": r"tier is \*\*MINOR\*\* whatever the weighted score says",
    "still shows the weighted score": r"Still compute and display the 5-signal score",
    "only the operator raises it": r"Only the operator raises it",
    "asks once with AskUserQuestion": r"Ask once with AskUserQuestion",
    "records tier_override: true": r"`tier_override: true`",
    "records the operator's words in tier_rationale": r"words in `tier_rationale`",
    "never raised on the conductor's own initiative": r"Never raise it on your own",
}


def rec(name, ok, detail=""):
    global PASS, FAIL
    if ok:
        PASS += 1
        print(f"PASS: {name}")
    else:
        FAIL += 1
        print(f"FAIL: {name}{(' -- ' + detail) if detail else ''}")


def section_problems(text):
    """Problems with the Adoption Default section of a conductor.md text."""
    heads = [m for m in re.finditer(r"^### (.+)$", text, re.M)]
    titles = [m.group(1) for m in heads]
    idx = next((i for i, t in enumerate(titles) if t.startswith("Adoption Default")), None)
    if idx is None:
        return ["no '### Adoption Default' section"]
    out = []
    if idx == 0 or titles[idx - 1] != "Tier Thresholds" or idx + 1 >= len(titles) \
            or titles[idx + 1] != "Tier Classification Protocol":
        out.append("section is not between 'Tier Thresholds' and 'Tier Classification Protocol'")
    end = heads[idx + 1].start() if idx + 1 < len(heads) else len(text)
    body = text[heads[idx].start():end]
    for label, pat in REQUIRED.items():
        if not re.search(pat, body):
            out.append(f"section does not say it {label}")
    return out


def init_step_problems(text):
    """Problems with where /conduct new applies the Adoption Default."""
    begin = re.search(r"^<!-- BEGIN_CANONICAL", text, re.M)
    end = re.search(r"^<!-- END_CANONICAL -->", text, re.M)
    out = []
    if begin and end and "Adoption Default" in text[begin.start():end.end()]:
        out.append("Adoption Default appears inside the canonical block")
    head = text[:begin.start()] if begin else text
    m = re.search(r"^### If `\$ARGUMENTS` starts with \"new\":\n(.*?)(?=^### )", head, re.M | re.S)
    if not m:
        return out + ["no '/conduct new' routing section before the canonical block"]
    block = m.group(1)
    a = re.search(r"^\s+a\. .*$", block, re.M)
    b = re.search(r"^\s+b\. .*$", block, re.M)
    if not a or "Adoption Default" not in a.group(0) or "MINOR" not in a.group(0):
        out.append("init step 3a does not apply the Adoption Default (MINOR)")
    if not b or "conductor-state.json" not in b.group(0):
        out.append("init step 3b no longer creates conductor-state.json after classification")
    return out


def schema_problems(schema, state):
    out = []
    prop = schema.get("properties", {}).get("tier_rationale")
    if not isinstance(prop, dict) or "string" not in (prop.get("type") if isinstance(prop.get("type"), list)
                                                      else [prop.get("type")]):
        out.append("schema does not declare tier_rationale as a string")
    try:
        import jsonschema
    except ImportError:
        print("SKIP: jsonschema not importable; the override state was not validated")
        return out
    try:
        jsonschema.validate(instance=state, schema=schema)
    except jsonschema.ValidationError as exc:
        out.append(f"override state does not validate: {exc.message}")
    return out


conductor = (ROOT / "agents" / "conductor.md").read_text(encoding="utf-8")
conduct = (ROOT / "commands" / "conduct.md").read_text(encoding="utf-8")
schema = json.loads((ROOT / "schemas" / "conductor-state.schema.json").read_text(encoding="utf-8"))
state = json.loads((ROOT / "tests" / "fixtures" / "gates" / "phase2-gates-pass.json").read_text(encoding="utf-8"))
state.update({"tier": "STANDARD", "tier_score": 2.2, "tier_override": True,
              "tier_rationale": "Operator: raise it, this upgrade touches the auth flow."})

got = section_problems(conductor)
rec("agents/conductor.md: Adoption Default section sets MINOR and only the operator raises it",
    not got, "; ".join(got))
got = init_step_problems(conduct)
rec("commands/conduct.md: /conduct new step 3a applies the Adoption Default, outside the canonical block",
    not got, "; ".join(got))
got = schema_problems(schema, state)
rec("schemas/conductor-state.schema.json: an operator override with tier_rationale is a valid state",
    not got, "; ".join(got))

# Controls: each check must catch the pre-fix shape.
no_section = re.sub(r"^### Adoption Default.*?(?=^### Tier Classification Protocol)", "", conductor,
                    flags=re.M | re.S)
rec("control: conductor.md without the section fails", bool(section_problems(no_section)))
good = ("### Tier Thresholds\n\n### Adoption Default\n\n"
        "If the request adopts or updates existing software, the tier is **MINOR** whatever the weighted score says.\n"
        "- Still compute and display the 5-signal score.\n"
        "- Only the operator raises it. Ask once with AskUserQuestion and record `tier_override: true` with "
        "their own words in `tier_rationale`. Never raise it on your own.\n\n"
        "### Tier Classification Protocol\n")
weak = good.replace("Only the operator raises it.", "The conductor may raise it.")
rec("control: a synthetic section with every element passes, and the same section letting the "
    "conductor raise the tier fails",
    not section_problems(good) and any("operator" in p for p in section_problems(weak)),
    f"good={section_problems(good)} weak={section_problems(weak)}")
old_step = re.sub(r"(^\s+a\. Run tier classification using the 5-signal weighted matrix \(canonical block §1\)).*$",
                  r"\1", conduct, count=1, flags=re.M)
rec("control: a step 3a that does not apply it fails", bool(init_step_problems(old_step)))
old_schema = copy.deepcopy(schema)
old_schema["properties"].pop("tier_rationale", None)
rec("control: a schema without tier_rationale fails", bool(schema_problems(old_schema, state)))

print(f"test-adoption-default: {PASS} passed, {FAIL} failed")
sys.exit(0 if FAIL == 0 else 1)
