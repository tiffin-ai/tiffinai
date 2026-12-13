---
id: new-dependency
description: A new dependency needs a reason
type: rule
priority: should
tags: [dependencies]
paths: ["pyproject.toml"]
why: People run this in repositories they don't know. Every package we pull in is one more they have to trust.
enforce:
  kind: grep
  mode: trial
  pattern: '^\s*"[A-Za-z0-9._-]+(\[[^\]]+\])?\s*[<>=~!]'
  message: Say in the pull request why the standard library, PyYAML, Typer or the MCP SDK can't do this.
---
Keep the core to the standard library plus PyYAML, Typer and the MCP SDK.
