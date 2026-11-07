---
name: agent-alias-empty
description: "Fixture. tools is an alias to an anchor holding an empty list."
model: sonnet
anchors: &empty []
tools: *empty
---

Expected FAIL: the tools key resolves to a value that grants no tool.
