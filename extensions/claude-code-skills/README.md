# Tiffin AI

A `CLAUDE.md` tells Claude your rules and hopes it follows them. [Tiffin AI](https://tiffinai.dev) turns the rules that can be checked into checks, one Markdown file per rule in your repository, and runs them on the lines a change adds. This plugin teaches Claude to draft those checks with you, and to run them when you ask.

## Before you start

The skills use `tiffinai`, a separate open source program that you install yourself. The plugin never installs or downloads it. It needs Python 3.10 or later, and Git:

```bash
uv tool install tiffinboxai==0.16.0
```

Later versions work too. The program's source is in the same repository as this plugin.

## The skills

| Skill | What Claude does |
| --- | --- |
| `/tiffinai:setup` | Shows which files the setup would add to your project, asks, and adds a `.context/` folder for your rules |
| `/tiffinai:draft-checks` | Drafts checks from the rules you already wrote, tries them on your past commits, and lets you pick |
| `/tiffinai:check` | Checks the current changes when you ask, fixes what it wrote itself, and tells you about the rest |

You can also ask in your own words, such as "turn the rules in our CLAUDE.md into checks".

## What it runs and what leaves your computer

- The plugin has no hooks, no MCP server and no scripts. Its skills are plain instructions, and all of them are in this folder.
- The skills run only `tiffinai`: `init --no-hooks --no-mcp`, `suggest`, `check` and `--version`. It reads your project's files and Git history on your computer. It asks no AI model, contacts no server and sends no telemetry.
- `setup` writes `.context/` and a line in `.gitignore`, after you agree. `draft-checks` writes its drafts to `.tiffinai/`, which Git ignores, and saves the checks you pick to `.context/rules/`. Nothing is committed unless you ask.
- What the program prints becomes part of your conversation with Claude, like anything else Claude reads.
- A rule can run a command of your project, such as a linter, but only after you allowed it yourself with `tiffinai approve`.

The source is in [tiffin-ai/tiffinai](https://github.com/tiffin-ai/tiffinai), under the Apache License 2.0.
