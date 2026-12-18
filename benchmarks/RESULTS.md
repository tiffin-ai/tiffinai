# Benchmark results

What has been measured, how, and what has not been. Every number here can be run again with the command next to it. Nothing marked *pending* has a result yet: don't quote it.

## Summary (2026-12-18)

| Question | Status | Result |
| --- | --- | --- |
| How long do the hooks and commands take? | Measured, one Windows machine | Hooks 0.5-1.3 s per call (p50), `check` 2.1 s, `demo` 5-6 s. See below |
| Does the map find the right files? | Measured earlier, one 127-commit TypeScript repository | 70.1% of a change's files in the top 8, against 41.1% for code search ([method](../docs/agents.md#how-good-is-the-map-on-your-repo)). One repository: not a general result |
| How many tokens does Tiffin AI add? | Measured by `benchmarks/context_overhead.py` on each change to what is sent | Not changed by 0.11.0: no hook or MCP output changed |
| Do agents finish tasks better with it? | **Pending**: the harness exists (`labs eval outcome`, `labs bench`), and paid agent runs need authorization | None |
| How precise are the rules? | **Pending**: needs hand-labelled findings from real repositories | None. Replay counts are matches, not verified mistakes |

## Hook and command latency

```bash
uv run python benchmarks/latency.py -n 20 --json latency.json   # raw times of the run below: latency-2026-12-18.json
```

Each run is a new process, as when an agent runs a hook, on a made-up Git project with 500 Python files, two rules (`grep` and `change`) and one changed file. "Cold" is the first run, which fills the index; the rest are warm.

tiffinai 0.10.0 working tree (the 0.11.0 changes), Python 3.12.14, Windows 11 (10.0.26300), 12 CPUs, run while nothing else heavy ran. Milliseconds:

| Command | Cold | p50 | p95 | p99 | Runs |
| --- | ---: | ---: | ---: | ---: | ---: |
| `tiffinai --version` | 1067 | 1108 | 1378 | 1596 | 20 |
| `hook prompt` | 576 | 555 | 570 | 574 | 20 |
| `hook post-edit` (Read) | 525 | 528 | 608 | 614 | 20 |
| `hook post-edit` (Edit, with a finding) | 848 | 836 | 986 | 1251 | 20 |
| `hook stop` | 1239 | 1286 | 1615 | 1837 | 20 |
| `check --base HEAD` | 2273 | 2126 | 2426 | 2501 | 20 |
| `doctor` | 1411 | 1391 | 1467 | 1526 | 20 |
| `demo` | 4611 | 5922 | 6062 | 6062 | 2 |

With 20 runs, p95 and p99 are close to the slowest run, not true percentiles. Process start and Git dominate on Windows: the hooks skip loading the command line (`main.py`), which is why they are about half as long as `--version`. Not measured: Linux and macOS, large repositories (10,000+ files), memory use, MCP server start-up. Those are the next runs to do.

**Time to a first result.** `uv tool install tiffinai` then `tiffinai demo`: the demo's first finding prints within its 5-6 seconds here. The install time depends on the network and uv's cache, and was not measured.

## Agent outcomes (pending)

The comparison the product needs, agents with and without Tiffin AI on the same tasks, is built but has not been run for this release:

```bash
tiffinai labs bench verify django-rest-framework -n 10                     # picks tasks; Docker, no agent
tiffinai labs bench run django-rest-framework -n 10 --repeat 3 --model claude-sonnet-5-5 --dry-run
tiffinai labs bench run django-rest-framework -n 10 --repeat 3 --model claude-sonnet-5-5
tiffinai labs bench report
```

It uses Claude Code credits (tasks x conditions x repeats), so it waits for the maintainer to authorize the spend. Report the model and Claude Code versions, the commit of each repository, every run including failures, and the spread across repeats; with 10 tasks, a difference of a task or two is noise.

## Rule precision (pending)

To measure: for each rule in a real repository, replay it (`tiffinai replay <id> -n 200 --json`), and label each flagged line by hand as a real mistake or not. Precision is real mistakes over flagged lines. Recall needs the mistakes the rule missed, from review comments that name the same problem (`tiffinai mine --json`). Raw replay counts are not mistakes, and are not to be published as such.
