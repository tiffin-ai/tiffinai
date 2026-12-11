# Project core
<!-- Always sent to the agent. Keep it under ~300 tokens: stack, how to run tests, top rules. -->

Python 3.10+ package and CLI (`tiffinai`), managed with uv. Published on PyPI as `tiffinboxai`; the command and import package stay `tiffinai`. Source in `src/tiffinai/`, tests in `tests/`.

- Setup: `uv sync`. Run tests: `uv run pytest -q`. Run the CLI: `uv run tiffinai --help`.
