# Tiffin AI

Python 3.10+ package and CLI (`tiffinai`), managed with uv. Published on PyPI as `tiffinboxai`; the command and import package stay `tiffinai`. Source in `src/tiffinai/`, tests in `tests/`.

- Setup: `uv sync`. Run tests: `uv run pytest -q`. Run the CLI: `uv run tiffinai --help`.
- Keep the core dependency-light: stdlib (sqlite3 FTS5, subprocess git) plus PyYAML, Typer and the MCP SDK.
- Hooks (`hooks.py`) must never break a user's session: swallow errors and exit 0; only real violations exit 2.
- Every behaviour change needs a test; `tests/conftest.py` has a small git repo fixture.
- Module map: `history.py` task map and learning/refresh, `evaluate.py` map scoring, `outcome.py` agent replay eval (`eval outcome`), `bench.py` external benchmark (other repos, tests in Docker; suite in `benchmarks/`), `dashboard.py` + `dashboard.html` local web page (shows what `report.py` and `outcome.py` return; no measuring of its own), `savings.py` replay of past usage under other settings (`savings`; every cost rule has a hand-worked test), `prices.py` list prices and compaction sizes with the date they were checked, `session.py` per-session edits and what was already sent, `route.py` context assembly, `checks.py` rules as code, `compile.py` rule build, `importer.py` import, `index.py` SQLite, `main.py` entry point (runs hooks without loading the command line), `cli.py` commands.
- Ranking changes to the map must be checked with `tiffinai eval map` on a real repo with history (the 1-5 commit test fixture can't show ranking quality). Keep a change only if the score improves.
- Release: set the new version in `pyproject.toml` and `src/tiffinai/__init__.py`, run `uv lock`, commit, then push a `vX.Y.Z` tag. `.github/workflows/release.yml` tests, builds and publishes to PyPI by trusted publishing; don't upload by hand.
