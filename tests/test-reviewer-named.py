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
        self.assertIn(f"claude (claude-test-1), {SAME}: 2 PASS;", notes[0])
        self.assertIn("agy (not reported by agy): 1 PASS;", notes[0])
        self.assertIn("a reviewer that is not recorded: 1 PASS, 1 unknown verdict", notes[0])
        self.assertEqual(notes[0].count(SAME), 1)
        for state in (None, {}, {"gemini_validations": "odd"}, {"gemini_validations": []}):
            self.assertEqual(gate(state), [])

    def test_release_evidence_counts_each_verdict(self):
        def note(*verdicts):
            return gate({"gemini_validations": [{**CLAUDE, "verdict": v} for v in verdicts]})[0]
        self.assertTrue(note("ERROR", "ERROR").endswith(f"{SAME}: 2 no verdict (ERROR)"), note("ERROR", "ERROR"))
        self.assertTrue(note("FAIL").endswith(f"{SAME}: 1 FAIL"), note("FAIL"))
        mixed = note("ERROR", "PASS", "FAIL", "PARTIAL", "PASS")
        self.assertTrue(mixed.endswith(": 2 PASS, 1 PARTIAL, 1 FAIL, 1 no verdict (ERROR)"), mixed)
        for odd in (None, "", "pass", "APPROVED", ["PASS"], {"PASS": 1}, True):
            with self.subTest(odd):
                self.assertTrue(note(odd).endswith(": 1 unknown verdict"), note(odd))
                self.assertNotIn("PASS", note(odd))
        for text in (note("ERROR"), note("FAIL"), mixed):
            self.assertNotIn("independent validation", text)

    def test_release_evidence_leaves_no_reviewer_out_unsaid(self):
        many = [{**CLAUDE, "validator_model": f"m{n}"} for n in range(12)] + [{**AGY, "verdict": "FAIL", "validator_model": "a\nb"}]
        text = gate({"gemini_validations": many})[0]
        self.assertTrue(text.endswith("; 3 more reviewers: 2 PASS, 1 FAIL"), text)

    def row(self, *entries):
        with tempfile.TemporaryDirectory() as folder:
            Path(folder, "conductor-state.json").write_text(json.dumps({"gemini_validations": entries}))
            r = subprocess.run([sys.executable, str(ROOT / "templates" / "conductor-prefill.py"), folder], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        return next((x for x in r.stdout.splitlines() if x.startswith("| Reviewer |")), "")

    def test_the_family_is_named_however_the_reviewer_is_written(self):
        for name in ("claude", "Claude", " claude", "CLAUDE\n", "anthropic-claude", "x" * 300 + "-claude"):
            for model in ("claude-test-1", "m" * 300):
                entry = {**CLAUDE, "validator": name, "validator_model": model}
                with self.subTest((name[-20:], model[:9])):
                    self.assertTrue(gate({"gemini_validations": [entry]})[0].endswith(f", {SAME}: 1 PASS"))
                    self.assertTrue(self.row(entry).endswith(f", {SAME}: 1 PASS |"), self.row(entry))
        self.assertNotIn(SAME, gate({"gemini_validations": [AGY]})[0] + self.row(AGY))
        self.assertIn(f"| claude, claude-test-1, {SAME}: 2 PASS |", self.row(CLAUDE, {**CLAUDE, "validator": " claude "}))

    def test_compliance_prefill(self):
        row = self.row(CLAUDE, AGY, {**CLAUDE, "verdict": "ERROR"}, {**AGY, "validator_model": "a|b\nc", "verdict": "FAIL"},
                       {**AGY, "validator_model": "d", "verdict": "ok | PASS"})
        self.assertIn(f"claude, claude-test-1, {SAME}: 1 PASS, 1 no verdict (ERROR);", row)
        self.assertIn("agy, not reported by agy: 1 PASS;", row)
        self.assertIn("agy, a/b c: 1 FAIL;", row)
        self.assertIn("agy, d: 1 unknown verdict |", row)

    def test_final_report_rule(self):
        self.assertIn(SAME, (ROOT / "agents" / "conductor.md").read_text())
        self.assertIn(SAME, (ROOT / "commands" / "conduct.md").read_text())


if __name__ == "__main__":
    unittest.main()
