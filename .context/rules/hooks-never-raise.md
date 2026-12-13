---
id: hooks-never-raise
description: A hook never raises an error into someone's session
type: rule
priority: must
tags: [hooks]
paths: ["src/tiffinai/hooks.py"]
why: Claude Code runs the hooks on every prompt and edit. An error of ours must not stop somebody's work.
enforce:
  kind: grep
  pattern: '^\s*raise\b'
  message: Swallow the error and return 0. Only a broken rule returns 2.
---
Hooks swallow their own errors and exit 0. Only a rule violation exits 2.
