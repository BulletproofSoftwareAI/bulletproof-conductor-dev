---
name: agent-hash
description: "Fixture. A hash # inside a quoted value is part of the value, not a comment."
model: sonnet
tools: ["Read", "Grep"] # a hash OUTSIDE quotes IS a comment and must not join the list
---

Expected verdict is encoded in the containing directory name.

This file proves both directions of comment handling in one parse: the quoted
hash in `description` is retained as value (the document still parses), and the
unquoted hash after the list is discarded as a comment (the list resolves to
exactly two items, not to a syntax error and not to a third item).
