# Contributing to Tiffin AI

Use the [issue chooser](https://github.com/tiffin-ai/tiffinai/issues/new/choose) for bugs, feature requests and recurring review comments. Share a minimal example with invented data or code you have permission to share. Use the [security policy](SECURITY.md) for vulnerability reports.

## Develop locally

Install Python 3.10 or later, Git and uv, then run:

```bash
git clone https://github.com/tiffin-ai/tiffinai.git
cd tiffinai
uv sync --locked
uv run pytest -q
uv run tiffinai check
```

`uv run pytest -q` runs everything and takes about 10 minutes; CI runs it too. For a quick run while you work (about 2 minutes), use `uv run pytest -q -m "not slow"`.

Read the check summary for skipped rules. Review command rules with `uv run tiffinai approve` if the check reports missing approval.

## Open a pull request

- Branch from `master` and describe the problem and verification in the pull request.
- Add a test for every behavior change. The small Git repo fixture in [tests/conftest.py](tests/conftest.py) is available for repository tests.
- Keep core dependencies to PyYAML, Typer and the MCP SDK alongside the standard library.
- Follow [AGENTS.md](AGENTS.md) for hook and MCP delivery measurements and ranking evaluations when those areas change.
