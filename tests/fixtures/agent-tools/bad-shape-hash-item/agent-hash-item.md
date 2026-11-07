---
name: agent-hash-item
description: "Fixture: a quoted hash SURVIVES parsing as part of the item, and the resulting item is still not a tool name."
model: sonnet
tools: ["Read", "a#b"]
---

Expected verdict is encoded in the containing directory name.

An earlier version of the gate accepted this fixture (it lived under
good-hash-in-value): quoting was enough to keep `a#b` intact, and an intact non-empty string was accepted.
The parsing property it demonstrates is unchanged and still correct. What
changed is that surviving the parser is no longer sufficient -- the item must
also match the shape of a tool name, and no tool name contains a hash.
