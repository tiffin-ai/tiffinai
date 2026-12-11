---
# Imported from CLAUDE.md, bullet "Hooks (hooks.py) must never break a user's session" by `tiffinai import`. Check type, priority and paths.
id: hooks-break-user-session
description: Hooks (hooks.py) must never break a user's session
type: rule
scope: path
priority: must
paths: [src/tiffinai/hooks.py]
---
Hooks (`hooks.py`) must never break a user's session: swallow errors and exit 0; only real violations exit 2.
