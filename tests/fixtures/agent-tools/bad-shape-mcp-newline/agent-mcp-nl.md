---
name: agent-mcp-nl
description: "Fixture: both patterns shared the anchor defect, so the MCP pattern needs its own trailing-newline case. This item is 'mcp__claude-memory__memory_recall\\n'."
tools:
  - |
    mcp__claude-memory__memory_recall
model: sonnet
---

Expected verdict is encoded in the containing directory name.

NOTE ON FIXTURE SHAPE: the `model:` key after the block scalar is LOAD-BEARING.
split_frontmatter() joins the lines BETWEEN the two `---` markers, which drops
the final newline of the block. If the block scalar were the last frontmatter
line, the clip newline would be trimmed away by that join and the item would
parse as a clean name. A following key keeps the scalar interior, which is
where the newline actually lives -- and is the realistic case, since agent
frontmatter carries name/description/model around the tools key.
