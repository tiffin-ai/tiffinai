# Field-test source package

This directory contains the reproducible source for the Tiffin AI repository-map board. The three JSON files contain the original case records. `run.py` downloads fresh public Git histories, pins each clone, runs the evaluator and compares the new records with the published ones. `summary.py` reads the published records offline.

The source checkout used for the original run was Tiffin AI commit `fb32a58f738ffe25d9bb64773bfbff571ad1a339`. The repositories were pinned to the revisions recorded in each JSON file.

```powershell
uv sync --frozen
$env:PYTHONPATH = (Resolve-Path src).Path
uv run --no-sync python benchmarks/results/field-test-2026-12-19/run.py
uv run --no-sync python benchmarks/results/field-test-2026-12-19/summary.py
```

No model or paid API was used. The runner uses Git history only.
