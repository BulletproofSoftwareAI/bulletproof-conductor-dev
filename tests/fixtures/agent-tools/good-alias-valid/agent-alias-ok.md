---
name: agent-alias-ok
description: "Fixture. An alias resolving to a real list of tool names is legitimate."
model: sonnet
valid: &t ["Read", "Grep"]
tools: *t
---

Expected PASS: an alias that resolves to a real list of tool-name strings is a
valid declaration. This guards against the fix over-rejecting.
