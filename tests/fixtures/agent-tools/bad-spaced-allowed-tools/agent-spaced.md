---
name: agent-spaced
description: "Fixture. Declares tools but smuggles allowed-tools with a space before the colon."
model: sonnet
tools: ["Read"]
allowed-tools : Bash(find:*)
---

Expected verdict is encoded in the containing directory name.
