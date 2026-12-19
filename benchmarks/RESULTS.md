# Benchmark results

What has been measured, how, and what has not been. Every number here can be run again with the command next to it. Nothing marked *pending* has a result yet: don't quote it.

## Summary (2026-12-19)

| Question | Status | Result |
| --- | --- | --- |
| How long do the hooks and commands take? | Measured, one Windows machine | Hooks 0.5-1.3 s per call (p50), `check` 2.1 s, `demo` 5-6 s. See below |
| Does the map find the right files? | Measured on Django, DRF and Saleor (100 changes each), and earlier on one TypeScript repository | 53-74% of a change's files in the top 8, against 12-33% for code search. See below |
| How many tokens does Tiffin AI add? | Measured by `benchmarks/context_overhead.py` on each change to what is sent | Not changed by 0.11.0: no hook or MCP output changed |
| Do agents finish tasks better with it? | Pilot: Saleor, 5 tasks, 30 Claude Code runs | No: all three setups passed every task's tests. With Tiffin AI the agent cost 23% more than with Saleor's own files alone. See below |
| Do the rules flag the right lines? | Measured on Saleor and Django history | No false alarms on 1,000 commits; the migration rule found 39 of 51 field additions (76%). See below |

## Hook and command latency

```bash
uv run python benchmarks/latency.py -n 20 --json latency.json   # raw times of the run below: results/latency-2026-12-18.json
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

### Hook work since 0.11.0 (`tiffinai labs profile hooks`)

```bash
tiffinai labs profile hooks -n 8       # in this repository, and in a git worktree of it
```

Medians of 8 runs on the machine above (2026-12-19), before and after the changes that skip work whose answer is known: the stop hook asks git nothing when no rule is about the whole change, a worktree remembers its instruction files as a checkout does, finding the project doesn't start git at the top of a checkout, and the hooks load less. "Inside" is Tiffin AI's own time, without starting Python, which varied between the two runs (132 ms before, 113 ms after), so compare it first. This repository has 204 files, 14 rules, 4 with checks, none about the whole change.

| Hook | Checkout before | after | Worktree before | after | git processes before → after |
| --- | ---: | ---: | ---: | ---: | --- |
| prompt | 508 ms (282 inside) | 407 ms (228) | 599 ms (379) | 399 ms (224) | worktree 1 → 0 |
| read | 452 ms (247) | 376 ms (192) | 584 ms (355) | 371 ms (181) | worktree 1 → 0 |
| edit | 668 ms (436) | 557 ms (379) | 871 ms (657) | 660 ms (464) | 4-5 → 4 |
| stop | 1,090 ms (860) | 352 ms (176) | 1,050 ms (815) | 366 ms (195) | 7 → 0 |

What is left is mostly starting Python (110-130 ms here) and loading Tiffin AI's code (about 140 ms, most of it Python's own `dataclasses`, `json`, `re`, `pathlib` and `sqlite3`). The edit hook's git processes stay: it compares the file with the last commit, and keeps lines removed elsewhere so moved code isn't taken for new code. The spec's targets (prompt under 150 ms, read under 75 ms) can't be met by a hook that starts Python at all; a long-running helper process could get closer, and is not built.

**Time to a first result.** `uv tool install tiffinai` then `tiffinai demo`: the demo's first finding prints within its 5-6 seconds here. The install time depends on the network and uv's cache, and was not measured.

## File prediction (the map)

```bash
cd <a clone at the revision below>
tiffinai init --no-hooks --no-mcp --no-codex --no-auto-import
tiffinai labs eval map -n 100 --json      # and -k 5
```

Each of the last 100 commits that edited 1 to 15 existing files is a test. Its subject line is the task, the files it edited are the answer, and the map sees only the history and code from before that commit, so nothing from the future leaks in. The baseline is code search for the task's words alone. Run on 2026-12-19 with this branch (0.11.0, map code unchanged since 0.10.0), at the revisions the `labs bench` suite pins.

| Project (revision, commits) | Top 8: files found | Baseline | At least one right | Baseline | Top 5: files found | Baseline |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Django REST Framework (`4edaac7e`, 9,117) | 73.9% | 33.4% | 85% | 42% | 67.6% | 25.8% |
| Saleor (`7131a970`, 22,738) | 53.3% | 12.1% | 79% | 19% | 50.3% | 9.8% |
| Django (`56b3b1bf`, 35,199) | 57.4% | 14.9% | 78% | 24% | 51.9% | 13.8% |
| One TypeScript repository (earlier, 127 commits) | 70.1% | 41.1% | 90% | 47.5% | | |

"Files found" is recall: the share of a change's files that the map listed, averaged over changes. Precision is low by design, because a change touches 2 or 3 files on average and the map lists 8: at least 15.9-18.9% of the listed files were right at 8 (21.8-27.0% at 5), against 4.0-8.4% for code search. These are lower bounds: when the map listed fewer files, precision was higher. Mean reciprocal rank could not be computed: the eval records which files were found, not their rank.

After the agent has edited one of a change's files, the map lists 58.5-72.3% of the rest, against 48.8-63.3% from the task text alone.

**Vague prompts.** `tiffinai map` lists nothing for "continue with my tickets" and "fix it" on DRF, Saleor and Django, and lists files for "keep going" on all three. That is a known gap, not abstention.

**Limits.** A commit subject is a short, after-the-fact task description; real tasks say more, or less. Refactors (more than 15 files) are left out. The map is off by default, and whether it makes an agent's work better is a separate question (below). Raw results: `benchmarks/results/map-*.json`.

## Rule quality

**False alarms.** Replay of the templates on real history, where every flagged line would be a false alarm or a real slip:

| Rule | Project | Commits | Touched its files | Flagged |
| --- | --- | ---: | ---: | ---: |
| `no-breakpoints` | Saleor (`saleor/**/*.py`) | 300 | 171 | 0 |
| `no-print` | Saleor (`saleor/**/*.py`) | 300 | 171 | 0 |
| `new-field-needs-migration` | Saleor (`saleor/**/models.py`) | 1,000 | 107 | 0 |
| `no-print` pattern | Django (`django/**/*.py`) | 1,000 | 470 | 0 |
| `no-breakpoints` pattern | Django (`**/*.py`) | 1,000 | 648 | 0 |

No false alarms, and no true ones either: merged history of well-reviewed projects has had these slips removed in review. This shows the rules stay quiet on real code; it can't show they catch anything.

**Catching what was left out.** For the migration rule, the 41 past Saleor commits that added a `models.X(...)` field all came with a migration, and the rule passed them. With their migration files taken out of the change, it flagged all 41, each on the field's line. Measured the other way, from the migrations: 51 commits added a field (`migrations.AddField`), and for 12 of them the rule's pattern saw no field line in `models.py`, because the field used a project class such as `ExternalReferenceField(...)` or was added elsewhere. Recall: 39 of 51, 76%. A project should widen the pattern to its own field classes.

How it was measured: `tiffinai replay <id> -n 300` (or `--pattern`), and a short script over `changes.past_changes` with `checks._change`, on the clones above.

## Agent outcomes

A pilot, not a verdict: 5 past Saleor changes, each replayed from its parent commit by Claude Code 2.1.345 with claude-sonnet-5-5, 2 times in each of three setups (30 runs, 2026-12-19). "Solved" means the real commit's own tests pass on the agent's work, run in Docker. Full output: [results/agents-saleor-2026-12-19.txt](results/agents-saleor-2026-12-19.txt).

| Per task, average of 10 runs | No instruction files | Saleor's own `CLAUDE.md`/`AGENTS.md` | Those plus Tiffin AI |
| --- | ---: | ---: | ---: |
| Tests passed | 10/10 | 10/10 | 10/10 |
| Edited the right files | 87% | 87% | 90% |
| Cost (API list price) | $0.153 | $0.219 | $0.270 |
| Tokens, including cache | 192,304 | 289,105 | 422,583 |
| Time | 43 s | 46 s | 57 s |
| Tool calls | 17.2 | 16.9 | 19.6 |
| Rules broken, all 10 runs | 7 | 4 | 5 |

What it shows:

- **No difference in outcome.** Every setup solved every task, so these tasks were too easy to separate them. Edited files: 90% against 87%, within noise.
- **Tiffin AI made the agent more expensive.** Against Saleor's own files alone: 23% more cost, 46% more tokens, 24% more time. Against no files at all: +77% cost (95% range +46% to +145%) and +32% time (+7% to +72%).
- **Rules broken:** 7 with no files, 4 with Saleor's files, 5 with Tiffin AI. Too few to tell apart; against no files the range for Tiffin AI includes no change (-75% to +0%).
- Cost varied by 21% between two runs of the same task. With 5 tasks, any difference smaller than that is noise.

What it doesn't show: whether Tiffin AI helps on harder tasks, on tasks where a project rule matters, on other repositories or with other models. A credible answer needs 50+ tasks on several repositories. The cost figures are what Claude Code reports at API prices; these runs used a subscription.

To run it again:

```bash
tiffinai labs bench verify django-rest-framework -n 10                     # picks tasks; Docker, no agent
tiffinai labs bench run django-rest-framework -n 10 --repeat 3 --model claude-sonnet-5-5 --dry-run
tiffinai labs bench run django-rest-framework -n 10 --repeat 3 --model claude-sonnet-5-5
tiffinai labs bench report
```

It uses Claude Code credits (tasks x conditions x repeats). Report the model and Claude Code versions, the commit of each repository, every run including failures, and the spread across repeats; with 10 tasks, a difference of a task or two is noise.

## Rule precision (pending)

To measure: for each rule in a real repository, replay it (`tiffinai replay <id> -n 200 --json`), and label each flagged line by hand as a real mistake or not. Precision is real mistakes over flagged lines. Recall needs the mistakes the rule missed, from review comments that name the same problem (`tiffinai mine --json`). Raw replay counts are not mistakes, and are not to be published as such.
