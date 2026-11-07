---
name: agent-crlf
description: "Fixture. Every line is CRLF-terminated."
model: sonnet
tools: ["Read", "Grep"]
---

Expected verdict: PASS. A CRLF-terminated agent file must parse identically
to an LF-terminated one, or the gate false-FAILs on a foreign repo whose
line endings are not ours to assume. Critic finding #1.
