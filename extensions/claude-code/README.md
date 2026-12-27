# Tiffin AI for Claude Code

[Tiffin AI](https://tiffinai.dev) checks what Claude changes against your project's own rules, one Markdown file per rule in `.context/rules/`. When an edit breaks a rule, Claude is told what to change and why, and can fix it before you review. Claude also gets the rules for a file when it first opens it.

## Install

The plugin runs the `tiffinai` command on your computer, so install that first (Python 3.10 or newer, and Git):

```bash
uv tool install tiffinboxai
```

Then, in Claude Code:

```
/plugin marketplace add tiffin-ai/tiffinai
/plugin install tiffinai@tiffin-ai
```

In a project that has no rules yet, run `tiffinai init --no-hooks --no-mcp`. It adds the `.context/` folder and leaves the hooks and the MCP server to this plugin. Without those two options, `tiffinai init` also puts them in the project's settings, so that people without the plugin get them.

## What it runs

| When | Command | What it does |
| --- | --- | --- |
| You send a prompt | `tiffinai hook plugin-prompt` | Gives Claude the rules about the task |
| Claude opens or edits a file | `tiffinai hook plugin-post-edit` | Gives Claude the rules for that file, and checks the lines an edit wrote |
| A subagent starts | `tiffinai hook plugin-subagent-start` | Gives it the rules for the whole project |
| Claude is about to stop | `tiffinai hook plugin-stop` | Checks the rules about the whole change, such as a missing migration |
| A session starts | `tiffinai serve` | A local MCP server with tools to search the rules and to check the change |

- In a project without a `.context/` folder, nothing is sent to Claude and nothing is checked.
- If the project's own settings already run one of these hooks, the plugin's copy does nothing, so no hook does its work twice.
- Without the `tiffinai` command, the hooks do nothing and show no error, and `/mcp` lists the server as failed. If you install the command later, choose Reconnect there. With a version from before the plugin, the hooks do nothing until you upgrade.
- On Windows, the hooks need Git Bash, which comes with [Git for Windows](https://git-scm.com/downloads/win).

## What stays on your computer

Everything the plugin does. The hooks and the server read your project's files and Git history, and keep an index and notes about the session in `.tiffinai/` in the project. They ask no AI model, contact no server, and send no telemetry. A rule can run a command of your project, such as a linter, but only after you allowed that command with `tiffinai approve`.

What the hooks and tools answer becomes part of your conversation with Claude, like anything else Claude reads.

The source is in [tiffin-ai/tiffinai](https://github.com/tiffin-ai/tiffinai), under the Apache License 2.0.
