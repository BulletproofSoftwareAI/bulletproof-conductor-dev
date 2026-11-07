---
name: agent-int-item
description: "Fixture. tools is a list of integers, not tool-name strings."
model: sonnet
tools: [1, 2]
---

Expected FAIL: the tools key resolves to a value that grants no tool.
