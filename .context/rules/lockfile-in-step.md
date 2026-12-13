---
id: lockfile-in-step
description: uv.lock matches pyproject.toml
type: rule
priority: must
tags: [dependencies, release]
paths: ["pyproject.toml", "uv.lock"]
why: The release workflow installs with --locked, and stops if the two disagree.
enforce:
  kind: lint
  cmd: uv lock --check
  message: Run `uv lock` and commit uv.lock.
---
After changing `pyproject.toml`, run `uv lock` and commit the result.
