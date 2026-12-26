# You see every file first

Setup is `tiffinai init`. The preview runs it on copies of your files and lists what it would create or change. Nothing is written until you confirm, and what is in your files stays.

| File | What for |
| --- | --- |
| `.context/` | Your rules, a short `core.md` for agents, and the settings |
| `.gitignore` | Leaves out `.tiffinai/`, the local index |
| `.claude/settings.json`, `.mcp.json` | Optional: Claude Code |
| `.codex/` | Optional: Codex |

**Leave out what you don't use.** The checks in VS Code work without any agent.

A new project has no checks yet: until you add a rule with one, nothing is checked, and Tiffin AI says so.

Changed your mind? `tiffinai uninstall` takes out the hooks and the MCP server. Your rules stay until you delete them.
