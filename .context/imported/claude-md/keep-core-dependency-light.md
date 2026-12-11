---
# Imported from CLAUDE.md, bullet "Keep the core dependency-light" by `tiffinai import`. Check type, priority and paths.
# No paths: sent when the task's words match it. Set scope: global to send it every time.
id: keep-core-dependency-light
description: Keep the core dependency-light
type: rule
scope: path
priority: should
---
Keep the core dependency-light: stdlib (sqlite3 FTS5, subprocess git) plus PyYAML, Typer and the MCP SDK.
