---
name: agent-dup-tools
description: "Fixture. A later duplicate tools key silently voids the earlier honest one."
model: sonnet
tools: ["Read", "Grep"]
tools:
---

Expected FAIL: the tools key resolves to a value that grants no tool.
