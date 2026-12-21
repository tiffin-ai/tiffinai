# Tiffin AI benchmark board

## File discovery on 300 historical changes

Initial field test recorded on 2026-12-19 with Tiffin AI v0.13.1. The test asks a narrow question.

> When a coding agent receives a short task description, does Tiffin AI's repository map put a relevant file in its first eight suggestions?

| Method | Relevant file in first 8 | Mean file recall | Cases |
| --- | ---: | ---: | ---: |
| Tiffin AI repository map | **260 / 300 (86.7%)** | **76.25%** | 300 |
| Eight most frequently changed files | 159 / 300 (53.0%) | 36.82% | 300 |
| Tiffin AI code search | 88 / 300 (29.3%) | 26.77% | 300 |

The map found at least one relevant file in 260 cases. It missed every relevant file in 40 cases. It beat the frequency baseline on mean recall in 167 cases, tied it in 112 and lost in 21.

### By repository

| Repository and pinned revision | Tiffin AI hit rate | Frequency hit rate | Search hit rate | Tiffin AI mean recall |
| --- | ---: | ---: | ---: | ---: |
| [Flask](https://github.com/pallets/flask/tree/49943b5a94413a530761350f04e896f76e8d620e) | 80 / 100 (80%) | 53% | 19% | 62.35% |
| [Express](https://github.com/expressjs/express/tree/43fca52d28a422c8be48fd489cbd4f2d6152bab6) | 93 / 100 (93%) | 55% | 32% | 89.23% |
| [Chi](https://github.com/go-chi/chi/tree/7a71d40988a63728d8a700c0667325ed29fd3933) | 87 / 100 (87%) | 51% | 37% | 77.17% |

## What this does and does not show

This is a repository-navigation benchmark. It does not measure token savings, API cost, task completion, correctness, latency or developer adoption. The task description is each commit's retrospective subject, so the next experiment must use real requests written before the answer is known. The frequency baseline is strong enough that it belongs in future comparisons.

The evaluator uses the parent tree and historical features available before each change. It selects 100 recent eligible non-merge changes per repository, limited to changes touching 1–15 existing files. New files and excluded instruction files are not targets. A hit means at least one correct path appears in the first eight suggestions. Recall is the fraction of eligible changed paths returned, averaged over cases. The code-search baseline uses Tiffin AI's search without historical ranking. It is not a comparison with an IDE or commercial coding agent.

## Reproduce it

The raw records, CSV, runner and pinned revisions are in [`results/field-test-2026-12-19/`](results/field-test-2026-12-19/). The runner uses public Git history, makes no model calls and prints `Exact match` when a fresh run matches the published records.

```powershell
uv sync --frozen
$env:PYTHONPATH = (Resolve-Path src).Path
uv run --no-sync python benchmarks/results/field-test-2026-12-19/run.py
uv run --no-sync python benchmarks/results/field-test-2026-12-19/summary.py
```

## Help us test the next board entry

Send a public repository and one issue linked to its merged pull request. The next run will compare the issue text with the files changed by the pull request and publish the misses as well as the hits.

[Open a benchmark request](https://github.com/tiffin-ai/tiffinai/issues/new?title=Benchmark%20my%20repository&body=Repository%3A%20%5Blink%5D%0A%0AIssue%20linked%20to%20a%20merged%20pull%20request%3A%20%5Blink%5D%0A%0APermission%20to%20publish%20the%20aggregate%20result%3A%20yes)
