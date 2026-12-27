---
name: setup
description: Set up Tiffin AI in this project, so that Claude's edits are checked against the project's own rules. Use when someone asks to install, set up or turn on Tiffin AI. In a project that has a .context/ folder it is set up already.
---

# Set up Tiffin AI in this project

1. Run `tiffinai --version`. If there is no such command, stop. Tell the person that Tiffin AI needs Python 3.10 or later and Git, and that they can install it with `uv tool install tiffinboxai` in their own terminal. Don't install it for them. Go on once they say it is there.
2. Run `tiffinai init --dry-run`. It changes nothing, and lists the files that setup would create or change. Tell the person in a few lines what it adds: a `.context/` folder for the rules, and hooks and an MCP server for Claude Code and for Codex. Ask whether to go ahead, and wait for the answer. Without Codex, add `--no-codex` to the next command.
3. Run `tiffinai init`.
4. Run `tiffinai doctor`. Lines marked with two exclamation marks need fixing: say what they are.
5. Tell the person two things:
   - The hooks start with the next Claude Code session in this project, once they approve the hooks and the server.
   - Nothing is checked until a rule has a check. Offer to draft some from the instructions the project already has, with the `draft-checks` skill.

Don't commit anything unless asked. `tiffinai uninstall` takes the setup out again.
