---
# Imported from CLAUDE.md, bullet "Release" by `tiffinai import`. Check type, priority and paths.
id: release
description: Release
type: procedure
scope: path
priority: must
paths: [pyproject.toml, src/tiffinai/__init__.py, server.json, extensions/claude-code/.claude-plugin/plugin.json, .github/workflows/release.yml]
---
Release: set the new version in `pyproject.toml`, `src/tiffinai/__init__.py`, `server.json` and `extensions/claude-code/.claude-plugin/plugin.json`, and in the pins in `README.md` and `docs/github-action.md` (a test checks them), run `uv lock`, commit, then push a `vX.Y.Z` tag. `.github/workflows/release.yml` tests, builds and publishes to PyPI by trusted publishing; don't upload by hand. The skills-only plugin (`extensions/claude-code-skills/`) has a version of its own: raise it when that folder changes.
