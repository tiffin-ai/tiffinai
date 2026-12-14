# Changelog

## 0.4.1

- Hooks and MCP refresh checked-out rules automatically, including on first use in a fresh clone. The starting map reads new Git history when needed.
- Agents can receive edited or restored rules again. Hook delivery is recorded after the output is written and flushed.
- Broken or unsafe rules are reported and excluded from checking. Imports track changes in their source files and can be refreshed explicitly.

## 0.4.0

- Added contribution checks for newly added lines, historical replay for pattern rules, trial mode and pull request annotations.
- Added approval for project commands and local rework reporting for Claude Code edits.
- Made the starting map opt-in for automatic prompt delivery.

For projects upgrading from 0.3, `check` now defaults to the project's default branch and checks added lines. Use `--base HEAD` to compare against your last commit or `--all` to check whole files. Run `tiffinai init` again to update Claude Code hooks and use `tiffinai settings map on` to restore automatic map delivery.

See [tagged versions](https://github.com/tiffin-ai/tiffinai/tags) for earlier history.
