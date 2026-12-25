#!/usr/bin/env python3
"""Who did an independent validation is recorded, and every report names it.

    python3 tests/test-reviewer-named.py     # offline; the schema test needs jsonschema
"""
import importlib.util
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SAME = "same model family as the builder"
CLAUDE = {"validation_id": "gv_1", "agent_validated": "conductor-builder", "validator": "claude", "validator_model": "claude-test-1",
          "independence": SAME, "verdict": "PASS", "validated_at": "2026-01-01T00:00:00Z"}
AGY = {**CLAUDE, "validation_id": "gv_2", "validator": "agy", "validator_model": "not reported by agy",
       "independence": "another program than the builder"}


def gate(state):
    spec = importlib.util.spec_from_file_location("rc_gate", ROOT / "scripts" / "rc-gate.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules["rc_gate"] = module
    spec.loader.exec_module(module)
    it = object.__new__(module.Gate)
    it.state, it.notes = state, []
    it.note_reviewers()
    return it.notes


class Named(unittest.TestCase):
    def test_schema(self):
        import jsonschema
        schema = json.loads((ROOT / "schemas" / "conductor-state.schema.json").read_text())
        check = jsonschema.Draft202012Validator(schema["properties"]["gemini_validations"])
        for entry in (CLAUDE, AGY, {**AGY, "validator": "gemini-cli"}):
            self.assertEqual([e.message for e in check.iter_errors([entry])], [])
        self.assertTrue(list(check.iter_errors([{**CLAUDE, "validator": "nobody"}])))

    def test_release_evidence(self):
        notes = gate({"gemini_validations": [CLAUDE, CLAUDE, AGY, {"verdict": "PASS"}, "odd"]})
        self.assertEqual(len(notes), 1)
        self.assertIn(f"2 by claude (claude-test-1), {SAME}", notes[0])
        self.assertIn("1 by agy (not reported by agy)", notes[0])
        self.assertIn("1 by a reviewer that is not recorded", notes[0])
        self.assertEqual(notes[0].count(SAME), 1)
        for state in (None, {}, {"gemini_validations": "odd"}, {"gemini_validations": []}):
            self.assertEqual(gate(state), [])

    def test_compliance_prefill(self):
        with tempfile.TemporaryDirectory() as folder:
            Path(folder, "conductor-state.json").write_text(json.dumps({"gemini_validations": [CLAUDE, AGY, {**AGY, "validator_model": "a|b\nc"}]}))
            r = subprocess.run([sys.executable, str(ROOT / "templates" / "conductor-prefill.py"), folder], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        row = next((x for x in r.stdout.splitlines() if x.startswith("| Reviewer |")), "")
        self.assertIn(f"claude, claude-test-1, {SAME}: 1", row)
        self.assertIn("agy, a/b c: 1", row)

    def test_final_report_rule(self):
        self.assertIn(SAME, (ROOT / "agents" / "conductor.md").read_text())
        self.assertIn(SAME, (ROOT / "commands" / "conduct.md").read_text())


if __name__ == "__main__":
    unittest.main()
