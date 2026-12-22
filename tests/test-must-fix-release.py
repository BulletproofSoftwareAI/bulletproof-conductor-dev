#!/usr/bin/env python3
"""test-must-fix-release.py - a must-fix finding keeps the release refused until a review closes it.

conductor-kernel's review-budget.py keeps a security finding that an unattended run went on with twice: in
the state (review_budget.open_items, must_fix) and in .conductor/runs/must-fix.json. The release gate reads
both (rc-gate.py must_fix_problems). Unit cases only; tests/test-rc-gate.py runs the whole gate on it.

Usage: python3 tests/test-must-fix-release.py      Exit 0 = all pass.
"""
import copy
import importlib.util
import json
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("rc_gate", ROOT / "scripts/rc-gate.py")
gate = importlib.util.module_from_spec(spec)
sys.modules["rc_gate"] = gate
spec.loader.exec_module(gate)
failed = 0
ENTRY = {"id": "QA-1", "id_digest": "a" * 64, "severity": "HIGH", "title": "t", "gate": "2:qa_tests", "workflow": "wf-1",
         "found_at": "2026-12-22T00:00:00Z", "found_round": 2, "repair_round": 3, "closing_review": None}
CLOSED = {**ENTRY, "closing_review": {"round": 3, "reviewer": "critic", "at": "2026-12-22T01:00:00Z"}}
ITEM = {"id": "QA-1", "id_digest": "a" * 64, "severity": "HIGH", "phase": "2", "gate": "qa_tests", "must_fix": True,
        "status": "blocks_run"}
DONE = {**ITEM, "status": "resolved", "resolved_round": 3}


def case(what, entries, items, *needles, workflow="wf-1", raw=None, state=True):
    """`needles`: what the refusals must say; none means not refused. entries None: no file."""
    global failed
    with tempfile.TemporaryDirectory() as d:
        path = Path(d) / ".conductor/runs/must-fix.json"
        if entries is not None or raw is not None:
            path.parent.mkdir(parents=True)
            path.write_text(raw if raw is not None else json.dumps({"format": "bulletproof.must-fix.v1", "findings": entries}))
        said = gate.must_fix_problems(Path(d), {"workflow_id": workflow, "review_budget": {"open_items": copy.deepcopy(items)}}
                                      if state else None)
    text = " | ".join(said)
    good = all(n in text for n in needles) if needles else not said
    failed += not good
    print(f"{'ok  ' if good else 'FAIL'} {what}" + ("" if good else f"\n     {text or 'not refused'}"))


FILE = "must-fix.json"
case("neither the file nor the mark: nothing changes", None, [{k: v for k, v in ITEM.items() if k != "must_fix"}])
case("an open finding is refused, with its name, the file and the way out", [ENTRY], [ITEM], "2:qa_tests:QA-1", FILE, "HIGH",
     'lists "QA-1" under "resolved"', "phase 2, gate qa_tests")
case("a finding a review closed passes", [CLOSED], [DONE])
case("an item gone from the state is refused", [CLOSED], [], "2:qa_tests:QA-1", FILE, "disagree")
case("a lower severity in the state is refused", [CLOSED], [{**DONE, "severity": "MEDIUM"}], "disagree")
case("a severity in other letters is the same", [{**CLOSED, "severity": "high"}], [DONE])
case("a state that calls it resolved, alone, is refused", [ENTRY], [DONE], "disagree")
case("a file that calls it closed, alone, is refused", [CLOSED], [ITEM], "disagree")
case("a missing file is refused when the state marks a finding", None, [DONE], FILE, "2:qa_tests:QA-1", "missing")
case("a file without the marked finding is refused", [], [ITEM], "disagree", "2:qa_tests:QA-1")
for raw in ("{", "[]", '{"format": "x", "findings": []}', '{"format": "bulletproof.must-fix.v1"}',
            '{"format": "bulletproof.must-fix.v1", "findings": [7]}', '{"format": "bulletproof.must-fix.v1", "findings": [{"id": "X"}]}'):
    case(f"a file that is not what the kernel writes is refused: {raw}", None, [], FILE, raw=raw)
case("and also without a state", None, [], FILE, raw="{", state=False)
case("an open finding of an earlier run is refused", [ENTRY], [], "run wf-1", 'lists "wf-1:2:qa_tests:QA-1" under "resolved"', workflow="wf-2")
case("a closed one of an earlier run passes", [CLOSED], [], workflow="wf-2")
case("an open finding without any state is refused", [ENTRY], [], "2:qa_tests:QA-1", state=False)
case("a closed one without any state passes this check", [CLOSED], [], state=False)
case("two occurrences are counted, not merged", [CLOSED, CLOSED], [DONE], "disagree")
case("a control character in a name cannot write a line", [{**ENTRY, "id": "A\nB"}], [{**ITEM, "id": "A\nB"}], "A?B")
print("all pass" if not failed else f"{failed} failed")
sys.exit(1 if failed else 0)
