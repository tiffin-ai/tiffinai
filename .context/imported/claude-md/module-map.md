---
# Imported from CLAUDE.md, bullet "Module map" by `tiffinai import`, then shortened. A test checks that it names every module.
# No paths: sent when the task's words match it.
id: module-map
description: Module map
type: concept
scope: path
priority: info
---
Module map of `src/tiffinai/`:
- Rules: `chunk.py` rule files, `compile.py` validation and refresh, `importer.py` import, `provenance.py` source fingerprints, `scope.py` which files a rule's text is about, `export.py` other tools' formats, `index.py` SQLite, `authoring.py` `rule add`, `templates.py` rule templates, `suggest.py` checks an agent drafts.
- Checks: `contribution.py` the `check` command, `changes.py` what was added, `checks.py` rules as code, `approval.py` allowed commands, `replay.py` past commits, `mine.py` review comments as draft rules, `doctor.py` what is set up.
- Agents: `hooks.py` the hooks, `install.py` setting them up, `plugin.py` the Claude Code plugin's, `route.py` what is sent, `complexity.py` task size, `routing.py` model and effort advice, `providers.py` installed agents, `managed.py` sessions started with a model, `engine.py` editor protocol: `editor.py` rules and checks, `panels.py` pages, `playground.py` trying rules; `session.py` what was sent, `mcp_server.py` MCP tools, `history.py` starting map, `settings.py` switches.
- Measuring: `rework.py` broken rules, `overhead.py` our own tokens, `perf.py` and `profiling.py` hook times, `report.py` and `codex_usage.py` transcripts, `savings.py` and `prices.py` cost, `evaluate.py` map score, `routing_eval.py` routing score, `outcome.py` agent evals, `bench.py` other repos, `dashboard.py` web page.
- Base: `cli.py` commands, `main.py` entry point, `project.py` folders and git, `text.py` tokens and globs, `scaffold.py` starter files, `footprint.py` `init --dry-run` and `uninstall`, `demo.py` the demo.
