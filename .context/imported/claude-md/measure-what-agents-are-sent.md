---
# Imported from CLAUDE.md, then reviewed. It is about the code that decides what is sent, not about the script that measures it.
id: measure-what-agents-are-sent
description: Measure what the hooks and the MCP server send
type: rule
scope: path
priority: must
paths: [src/tiffinai/hooks.py, src/tiffinai/mcp_server.py, src/tiffinai/route.py, src/tiffinai/session.py]
---
A change to what the hooks or the MCP server send must be measured with `uv run python benchmarks/context_overhead.py`, before (`--rev`) and after.
