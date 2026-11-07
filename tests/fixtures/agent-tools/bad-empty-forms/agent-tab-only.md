---
name: agent-tab-only
description: "Fixture. The tools value is a single literal tab character."
model: sonnet
tools:	
---

Expected verdict: FAIL. YAML forbids a tab in this position, so the
frontmatter does not parse at all. The gate must fail CLOSED on
unparseable frontmatter rather than treat it as a valid declaration.
