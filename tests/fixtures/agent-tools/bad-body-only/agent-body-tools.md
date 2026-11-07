---
name: agent-body-tools
description: "Fixture — tools: appears only in body prose, never in frontmatter."
model: sonnet
---

The frontmatter above declares no tools:. The fenced block below must NOT satisfy
the check — that is the whole point of this fixture.

```yaml
tools: ["Read"]
```

Expected verdict: FAIL (missing tools: in frontmatter). Proves frontmatter scoping.
