---
id: example-no-breakpoints
description: No leftover debugger calls
type: rule
priority: must
paths: ["**/*.py"]
enforce:
  kind: grep
  pattern: "\\bbreakpoint\\(\\)|\\bpdb\\.set_trace\\("
  message: Remove debugger calls before finishing.
---
Never leave breakpoint() or pdb.set_trace() in code.
