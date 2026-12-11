---
# Imported from CLAUDE.md, bullet "Release" by `tiffinai import`. Check type, priority and paths.
id: release
description: Release
type: procedure
scope: path
priority: must
paths: [pyproject.toml, src/tiffinai/__init__.py, .github/workflows/release.yml]
---
Release: set the new version in `pyproject.toml` and `src/tiffinai/__init__.py`, run `uv lock`, commit, then push a `vX.Y.Z` tag. `.github/workflows/release.yml` tests, builds and publishes to PyPI by trusted publishing; don't upload by hand.
