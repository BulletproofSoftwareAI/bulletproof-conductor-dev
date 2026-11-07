---
name: agent-skills
description: "Fixture — declares tools: correctly but also carries a skills: key."
model: sonnet
skills: [some-skill]
tools: ["Read", "Grep"]
---

Expected verdict: FAIL. A-SYNTAX-1: a file carrying skills: was measured to have its
declared tool set silently widened by the harness, so the declaration cannot be relied
upon without re-measurement. CISO condition 4.
