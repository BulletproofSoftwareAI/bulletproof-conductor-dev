#!/usr/bin/env python3
"""test-schema-sink.py — the state schema's audit_sink block agrees with the emitter.

conductor-dev's schemas/conductor-state.schema.json validates every state write
(warn-only). Its audit_sink block once disagreed with
hooks/scripts/lib/audit_emitter.py in three ways:
  - transport "default" was "file" while the emitter falls back to "syslog-udp"
    when transport is omitted, so a sink relying on the documented default with a
    file path was sent as UDP syslog to a host named after the path;
  - the transport enum lacked "substrate", which the emitter supports and
    CONFIGURATION.md documents, so every write using it raised a schema warning;
  - the events_to_emit enum lacked event types the hook and emitter emit
    (gate_cold_start, gate_shed, domain_initiator_mismatch, phase_unparseable,
    tier_reclassified, phase_rollback).

Cases:
  1. the schema's transport default equals the emitter's fallback literal;
  2. every transport the emitter dispatches on is in the schema enum;
  3. every event type the emitter or hook can emit is in the events_to_emit enum;
  4. a sink with transport "substrate" and the enforcement-visibility events
     validates clean (needs python jsonschema; SKIP otherwise);
  5. control: an unknown transport is still rejected by the schema.

Exit 0 = all pass, 1 = any failure.
"""
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCHEMA = json.loads((ROOT / "schemas" / "conductor-state.schema.json").read_text())
EMITTER = (ROOT / "hooks" / "scripts" / "lib" / "audit_emitter.py").read_text()
HOOK = (ROOT / "hooks" / "scripts" / "post-state-write.sh").read_text()
SINK = SCHEMA["properties"]["audit_sink"]

PASS = 0
FAIL = 0


def rec(name, ok, detail=""):
    global PASS, FAIL
    if ok:
        PASS += 1
        print(f"PASS: {name}")
    else:
        FAIL += 1
        print(f"FAIL: {name} {detail}")


# 1. default literal
defaults = set(re.findall(r'sink(?:_config)?\.get\("transport", "([a-z-]+)"\)', EMITTER))
rec("schema transport default equals the emitter's fallback",
    defaults == {SINK["properties"]["transport"].get("default")},
    f"emitter={defaults} schema={SINK['properties']['transport'].get('default')}")

# 2. transports
emitter_transports = set(re.findall(r'transport (?:==|in) \(?"([a-z-]+)"', EMITTER))
for tup in re.findall(r'transport in \(([^)]*)\)', EMITTER):
    emitter_transports |= set(re.findall(r'"([a-z-]+)"', tup))
enum_t = set(SINK["properties"]["transport"]["enum"])
rec("every emitter transport is in the schema enum", emitter_transports <= enum_t,
    f"missing={sorted(emitter_transports - enum_t)}")

# 3. events
emitted = set(re.findall(r'"event_type": "([a-z_]+)"', EMITTER))
emitted |= set(re.findall(r'^\s+"([a-z_]+)":\s+"(?:critical|error|warning|notice|info)",', EMITTER, re.M))
emitted |= set(re.findall(r'_emit_adhoc_audit "\$STATE_FILE" ([a-z_]+)', HOOK))
enum_e = set(SINK["properties"]["events_to_emit"]["items"]["enum"])
rec("every emitted event type is in the events_to_emit enum", emitted <= enum_e,
    f"missing={sorted(emitted - enum_e)}")

# 4/5. live validation
try:
    from jsonschema import Draft202012Validator
except ImportError:
    print("SKIP: jsonschema not installed (cases 4-5)")
else:
    sub = {"type": "object", "properties": {"audit_sink": SINK}}
    v = Draft202012Validator(sub)
    good = {"audit_sink": {"enabled": True, "transport": "substrate",
                           "events_to_emit": ["phase_transition", "gate_cold_start", "gate_shed",
                                              "domain_initiator_mismatch", "phase_unparseable"]}}
    errs = [e.message for e in v.iter_errors(good)]
    rec("a substrate sink with the enforcement-visibility events validates clean", not errs,
        f"errors={errs}")
    bad = {"audit_sink": {"enabled": True, "transport": "carrier-pigeon"}}
    rec("control: an unknown transport is rejected", any(True for _ in v.iter_errors(bad)))

print(f"test-schema-sink: {PASS} passed, {FAIL} failed")
sys.exit(0 if FAIL == 0 else 1)
