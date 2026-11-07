---
name: agent-double-newline
description: "Fixture: whitespace boundary case TWO trailing newlines -- rejected even before the fix, since $ allows exactly one. Written as a double-quoted YAML scalar so the exact character is unambiguous in the source rather than implied by indentation."
tools: ["Read\n\n"]
---

Expected verdict is encoded in the containing directory name.

The five boundary values -- "Read ", "Read\\t", " Read", "Read\\n" and
"Read\\n\\n" -- are each asserted in their own fixture directory so no case can
be masked by another in the same run. Before the anchors became \\A and \\Z,
exactly one of the five passed: "Read\\n". The minimal pair against "Read " is
the whole finding -- same base name, one whitespace character different, and
only one of them was rejected.
