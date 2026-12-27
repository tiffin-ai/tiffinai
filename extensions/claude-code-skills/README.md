# Tiffin AI

A `CLAUDE.md` tells Claude your rules and hopes it follows them. [Tiffin AI](https://tiffinai.dev) turns the rules that can be checked into checks, one Markdown file per rule in your repository, and runs them on the lines a change adds. This plugin teaches Claude to set that up and use it.

## Before you start

The skills use the `tiffinai` command, which you install yourself. It needs Python 3.10 or later, and Git:

```bash
uv tool install tiffinboxai
```

## The skills

| Skill | What Claude does |
| --- | --- |
| `/tiffinai:setup` | Shows which files the setup would add to your project, asks, and sets it up |
| `/tiffinai:draft-checks` | Drafts checks from the rules you already wrote, tries them on your past commits, and lets you pick |
| `/tiffinai:check` | Checks the current changes, fixes what it wrote itself, and tells you about the rest |

You can also ask in your own words, such as "enforce the rules in our CLAUDE.md".

## Checks after every edit

This plugin has no hooks and no server. The setup skill runs `tiffinai init` once you agree, and that adds Claude Code hooks and a local MCP server to the project's own settings. From the next session on, and once you approve them, Claude hears about a broken rule right after the edit that broke it. `tiffinai uninstall` takes them out again.

## What it runs and what leaves your computer

- The skills run `tiffinai` and no other program, and write drafts of checks to a temporary file. `tiffinai` reads your project's files and Git history. It asks no AI model and sends no telemetry.
- What it prints becomes part of your conversation with Claude, like anything else Claude reads.
- A rule can run a command of your project, such as a linter, but only after you allowed it with `tiffinai approve`. The skills tell Claude to leave that to you.
- The setup writes only the files it showed you, and keeps an index in `.tiffinai/`, which Git ignores.

The source is in [tiffin-ai/tiffinai](https://github.com/tiffin-ai/tiffinai), under the Apache License 2.0.
