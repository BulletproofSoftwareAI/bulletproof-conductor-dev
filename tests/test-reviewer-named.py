#!/usr/bin/env python3
"""Who did an independent validation is recorded, and every report names it.

    python3 tests/test-reviewer-named.py     # offline; the schema test needs jsonschema
"""
import hashlib
import importlib.util
import json
import re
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


def module():
    spec = importlib.util.spec_from_file_location("rc_gate", ROOT / "scripts" / "rc-gate.py")
    loaded = importlib.util.module_from_spec(spec)
    sys.modules["rc_gate"] = loaded
    spec.loader.exec_module(loaded)
    return loaded


GATE = module()


def gate(state):
    it = object.__new__(GATE.Gate)
    it.state, it.notes = state, []
    it.note_reviewers()
    return it.notes


def second(entries, tier="STANDARD", **state):
    """(what the gate refuses under second_review or "", its notes) for a run with these validations."""
    it = object.__new__(GATE.Gate)
    it.state = {"initiated_at": "2026-01-01T00:00:00Z", "tier": tier, "gemini_validations": entries, **state}
    if entries is None:
        del it.state["gemini_validations"]
    it.state_file, it.notes, it.missing, it.checks, it.dropped = "conductor-state.json", [], [], {}, None
    it.check_second_review()
    assert {m["item"] for m in it.missing} <= {"second_review"}, it.missing
    return "\n".join(m["detail"] for m in it.missing), it.notes


def said(verdict, step="4.2", **more):
    return {**CLAUDE, "phase": "4", "step": step, "verdict": verdict, **more}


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

    def scan_row(self, hardening, said=None, tier="STANDARD"):
        with tempfile.TemporaryDirectory() as folder:
            Path(folder, "conductor-state.json").write_text(json.dumps({"tier": tier, "hardening": hardening}))
            Path(folder, ".conductor").mkdir()
            Path(folder, ".conductor/rc-gate.json").write_text(json.dumps({"no_scan": said}) if said != "broken" else "{")
            r = subprocess.run([sys.executable, str(ROOT / "templates" / "conductor-prefill.py"), folder], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        return next((x for x in r.stdout.splitlines() if x.startswith("| Code Hardener |")), "")

    def test_compliance_prefill_says_that_no_scan_took_place(self):
        said = {"version": "1.2.3", "reason": "a|b\nc\u202e", "confirmed_by": "B. Person"}
        self.assertEqual(self.scan_row(None, said), "| Code Hardener | No Code Hardener scan took place. For version 1.2.3 skipped by B. Person: a/b c |")
        for odd in (None, "broken", [], "x", {**said, "reason": 1}, {"version": "1.2.3"},
                    {**said, "version": ""}, {**said, "reason": ""}, {**said, "reason": "\u200b"}, {**said, "confirmed_by": " \n"}):
            with self.subTest(odd):
                self.assertEqual(self.scan_row({"status": "skipped_operator_override"}, odd), "| Code Hardener | No Code Hardener scan took place. No person's reason is recorded |")
        self.assertEqual(self.scan_row({"status": "completed", "lastScanId": "s-1"}, said), "| Code Hardener | scan s-1, completed |")
        self.assertEqual(self.scan_row({"status": "failed"}, said), "| Code Hardener | no scan that counts, failed |")

    def test_compliance_prefill_takes_a_missing_record_from_the_manifest_of_the_release(self):
        entry = {"finding": "run_state:missing@0123456789ab", "reason": "again", "confirmed_by": "C. Person"}
        none, gone = "| Reviewer | (not recorded) |", "| Reviewer | the record is missing, and C. Person released without it: a/b c |"
        said = {"run_record": "the record is missing, and C. Person released without it: a|b\nc\u202e"}
        cases = {  # name: (the manifest, what is changed after the tag, the state file, the row)
            "released": (said, {}, None, gone), "and an outcome in the state": (said, {}, {"release_candidate": {"status": "tagged"}}, gone),
            "nobody released without it": ({}, {}, None, none), "only the settings": (None, {}, None, none),
            "a later run that has validations": (said, {}, {"workflow_id": "w", "tier": "STANDARD", "gemini_validations": [AGY, AGY]}, "| Reviewer | agy, not reported by agy: 2 PASS |"),
            "a later run without one yet": (said, {}, {"workflow_id": "w"}, none), "only validations, of no run": (said, {}, {"gemini_validations": [AGY]}, gone[:-2] + "; in the state file, of no named run: agy, not reported by agy: 1 PASS |"),
            **{f"a later run with only {key} {value!r}": (said, {}, {key: value}, none) for key, value in (("session_started_at", "x"), ("current_phase", 1), ("current_phase", 0), ("review_budget", {}))},
            "a run that only began": ({}, {}, {"session_started_at": "x", "current_phase": 1, "review_budget": {}}, none),
            "changed after the tag": ({}, said, None, none), "of another tag": ({**said, "tag": "v0.9.0-rc.1"}, {}, None, none), "no text": ({"run_record": {"a": 1}}, {}, None, none)}
        for name, (manifest, later, state, wanted) in cases.items():
            for final in (False, True):
                with self.subTest(name, final=final), tempfile.TemporaryDirectory() as folder:
                    def git(*args):
                        subprocess.run(["git", "-C", folder, "-c", "user.name=t", "-c", "user.email=t@example.invalid", "-c", "tag.gpgSign=false",
                                        "-c", "commit.gpgSign=false", *args], check=True, capture_output=True)
                    out = Path(folder, ".conductor/rc/v1.0.0-rc.1")
                    out.mkdir(parents=True)
                    Path(folder, ".conductor/rc-gate.json").write_text(json.dumps({"exceptions": [entry]}))
                    git("init", "-q")
                    git("commit", "-q", "--allow-empty", "-m", "c")
                    raw = json.dumps({"tag": "v1.0.0-rc.1", **(manifest or {})}).encode()
                    if manifest is not None:
                        (out / "rc-manifest.json").write_bytes(json.dumps({"tag": "v1.0.0-rc.1", **later}).encode() if later else raw)
                    git("tag", "-a", "v1.0.0-rc.1", "-m", f"x\n\nmanifest: m sha256 {hashlib.sha256(raw).hexdigest()}")
                    if final:
                        git("tag", "-a", "v1.0.0", "-m", "final")
                    if state is not None:
                        Path(folder, "conductor-state.json").write_text(json.dumps(state))
                    r = subprocess.run([sys.executable, str(ROOT / "templates" / "conductor-prefill.py"), folder], capture_output=True, text=True)
                    self.assertEqual(r.returncode, 0, r.stderr)
                    self.assertEqual(next((x for x in r.stdout.splitlines() if x.startswith("| Reviewer |")), ""), wanted)

    def test_compliance_prefill_and_gate_agree_on_what_names_a_run(self):
        lists = [re.findall(r"^RUN_KEYS = .*$", (ROOT / rel).read_text(), re.MULTILINE) for rel in ("templates/conductor-prefill.py", "scripts/rc-gate.py")]
        self.assertEqual((lists[0], len(lists[0])), (lists[1], 1))

    def test_compliance_prefill(self):
        row = self.row(CLAUDE, AGY, {**CLAUDE, "verdict": "ERROR"}, {**AGY, "validator_model": "a|b\nc", "verdict": "FAIL"},
                       {**AGY, "validator_model": "d", "verdict": "ok | PASS"})
        self.assertIn(f"claude, claude-test-1, {SAME}: 1 PASS, 1 no verdict (ERROR);", row)
        self.assertIn("agy, not reported by agy: 1 PASS;", row)
        self.assertIn("agy, a/b c: 1 FAIL;", row)
        self.assertIn("agy, d: 1 unknown verdict |", row)

    def test_a_step_without_a_verdict_blocks_the_release(self):
        for tier in ("STANDARD", "MAJOR", "CRITICAL", None, "", "odd", ["MINOR"]):
            with self.subTest(tier):
                text = second([said("PASS", "4.1"), said("ERROR")], tier)[0]
                self.assertIn("conductor-builder, phase 4, step 4.2: ERROR", text)
                self.assertNotIn("4.1", text)
        text = second([said("ERROR")])[0]
        for needle in ("conductor-kernel:gemini-validator", "gemini_validations in conductor-state.json", "same agent_validated, phase and step", "/conduct rc"):
            self.assertIn(needle, text)
        self.assertNotIn("decimal point", text)
        text = second([{**said("ERROR"), "step": 4.1}])[0]
        self.assertLess(-1, text.find("First write each phase and step"))
        self.assertLess(text.find("First write each phase and step"), text.find("Run conductor-kernel:gemini-validator"))
        for tier in ("TRIVIAL", "MINOR"):
            self.assertEqual(second([said("ERROR")], tier)[0], "")
            self.assertEqual(second("odd", tier)[0], "")
        self.assertEqual(second([said("ERROR")], None, governance={"conductor_tier": "MINOR"})[0], "")
        for odd in (None, "", "pass", "APPROVED", ["PASS"], {"PASS": 1}, True, 0):
            with self.subTest(odd):
                self.assertIn("step 4.2", second([said(odd)])[0])
        entry = said("x")
        del entry["verdict"]
        self.assertIn("step 4.2", second([entry])[0])

    def test_only_a_verdict_that_lets_the_run_go_on_closes_the_step(self):
        for last in (said("PASS"), said("PARTIAL", completion_pct=70), said("PARTIAL", completion_pct=100)):
            self.assertEqual(second([said("ERROR"), said("FAIL"), last])[0], "", last)
        for last in (said("FAIL"), said("ERROR"), said("PARTIAL"), said("PARTIAL", completion_pct=69), said("PARTIAL", completion_pct=True),
                     said("PARTIAL", completion_pct="90"), said("PARTIAL", completion_pct=900), said("PASS", "4.3"), said("PASS", phase="5"),
                     said("PASS", agent_validated="conductor-qa"), said("PASS", "4.2 "), said("ok", action_taken="proceed")):
            with self.subTest(last):
                self.assertIn("step 4.2", second([said("ERROR"), last])[0])
        self.assertIn("step 4.2", second([said("PASS"), said("ERROR")])[0])  # the list's order decides, not the best verdict
        for verdict in ("FAIL", "PARTIAL"):  # as before: the protocol stops on these itself
            self.assertEqual(second([said(verdict)])[0], "")

    def test_what_cannot_be_matched_stays_open(self):
        for key in ("agent_validated", "phase", "step"):
            for odd in ("missing", None, "", " ", True, 4.2, 4.0, float("nan"), float("inf"), ["4"], {}, *([4] if key == "agent_validated" else [])):
                a, b = said("ERROR"), said("PASS")
                for entry in (a, b):
                    entry.pop(key)
                    if odd != "missing":
                        entry[key] = odd
                with self.subTest((key, odd)):
                    text = second([a, b])[0]
                    self.assertIn("entry 1", text)
                    self.assertIn("cannot be matched", text)
        self.assertNotIn("cannot be matched", second([said("ERROR")])[0])

    def test_a_list_that_cannot_be_read_refuses(self):
        for odd in ("odd", {}, {"a": 1}, 0, False, ["odd"], [said("PASS"), None], [[]]):
            with self.subTest(odd):
                self.assertIn("is not a list of validations", second(odd)[0])
        self.assertIn("is not a list of validations", second([], gemini_validations=None)[0])
        text, notes = second(None)
        self.assertEqual((text, len(notes)), ("", 1))
        self.assertIn("no independent validation is recorded", notes[0])
        self.assertEqual(second([])[0], "")

    def test_hostile_words_stay_on_one_short_line(self):
        evil = "a\nREFUSED\x1b[2J\u2028" + "x" * 5000
        text = second([said(evil, evil, agent_validated=evil, phase=evil)])[0]
        self.assertTrue(all(c.isprintable() or c == "\n" for c in text))
        self.assertNotIn("\nREFUSED", text)
        self.assertLess(len(text), 1500)
        text = second([said("ERROR", str(n)) for n in range(5000)])[0]
        self.assertIn("5000 step(s)", text)
        self.assertLess(len(text), 3000)

    def test_the_item_is_known_everywhere(self):
        schema = json.loads((ROOT / "schemas" / "conductor-state.schema.json").read_text())
        self.assertIn("second_review", GATE.ITEMS)
        self.assertEqual(set(GATE.ITEMS), set(schema["properties"]["release_candidate"]["properties"]["missing"]["items"]["enum"]))
        guide = (ROOT / "commands" / "conduct.md").read_text()
        self.assertIn("| `second_review` |", guide)
        self.assertIn("`second_review` \u2192 ", guide)

    def test_final_report_rule(self):
        self.assertIn(SAME, (ROOT / "agents" / "conductor.md").read_text())
        self.assertIn(SAME, (ROOT / "commands" / "conduct.md").read_text())


if __name__ == "__main__":
    unittest.main()
