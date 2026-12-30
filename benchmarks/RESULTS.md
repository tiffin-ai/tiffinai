# Benchmark results

What has been measured, how, and what has not been. Every number here can be run again with the command next to it. Nothing marked *pending* has a result yet: don't quote it.

## Summary (2026-12-19)

| Question | Status | Result |
| --- | --- | --- |
| How long do the hooks and commands take? | Measured, one Windows machine | Hooks 0.5-1.3 s per call (p50), `check` 2.1 s, `demo` 5-6 s. See below |
| Does the map find the right files? | Measured on Django, DRF and Saleor (100 changes each), and earlier on one TypeScript repository | 53-74% of a change's files in the top 8, against 12-33% for code search. See below |
| How many tokens does Tiffin AI add? | Measured by `benchmarks/context_overhead.py` on each change to what is sent | Not changed by 0.11.0: no hook or MCP output changed |
| Do agents finish tasks better, or for less, with it? | Not shown. 92 runs on 3 projects, all small, see [every agent run so far](#every-agent-run-so-far). The largest comparison, Saleor, had a **flawed setup** | No difference in outcome, and no saving in any of them |
| Do the rules flag the right lines? | Measured on Saleor and Django history, and on merged pull requests of 16 well-known projects | No false alarms on 1,000 commits; the migration rule found 39 of 51 field additions (76%). On 1,027 pull requests, 7 flagged: 4 real, 3 false alarms. See below |
| Do mined rules catch later review comments? | Measured on 6 well-known projects | No: 0 of 2,096. See below |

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

**Again with 0.13.0 (2026-12-20)**, same machine, same benchmark, 20 runs each (raw times: results/latency-2026-12-20.json). The table above is the historical baseline, before the 0.12 hook work; this is the current code:

| Command | Cold | p50 | p95 | p99 | p50 against 0.10 |
| --- | ---: | ---: | ---: | ---: | ---: |
| `tiffinai --version` | 714 | 727 | 781 | 807 | −34% |
| `hook prompt` | 387 | 338 | 377 | 384 | −39% |
| `hook post-edit` (Read) | 311 | 325 | 375 | 387 | −38% |
| `hook post-edit` (Edit, with a finding) | 538 | 527 | 585 | 605 | −37% |
| `hook stop` | 814 | 773 | 814 | 913 | −40% |
| `check --base HEAD` | 1358 | 1352 | 1518 | 1529 | −36% |
| `doctor` | 978 | 990 | 1069 | 1123 | −29% |
| `demo` | 3056 | 2956 | 2959 | 2959 | −50% |

Part of the difference is Python itself: this run had byte-code caching on, as an installed tiffinai has; the 0.10 run's environment is not recorded. Routing a task (`complexity.assess` and `routing.recommend`, without the map) takes about 0.1 ms; the hooks only route in advisory or shadow mode.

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

**Vague prompts.** In 0.11.0, `tiffinai map` listed nothing for "continue with my tickets" and "fix it" on DRF, Saleor and Django, but listed files for "keep going" on all three, because "keep" is in real commit subjects. Since then a prompt made only of words that say to go on ("keep going", "carry on", "do the above", "make it better", "next one") gets no map. Of the last 1,000 commit subjects of each of the three, none is changed by this: the 3 it holds back ("Fix #7706 (#7724)" and the like) have no words to search for, and got no map before either, so the scores above stand without a new run.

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

**On well-known projects (2026-12-23).** 21 rules that 16 projects wrote for coding agents, on 1,027 of their merged pull requests that changed files a rule was about: 7 flagged, of which 4 were real and 3 false alarms. A plain search of the added lines matches 20. None was broken in a first commit and put right before the merge. So the checks are quiet on real code, but these projects rarely break these rules, and this doesn't show that the checks catch much. In a second test, rules that `tiffinai mine` drafted from older review comments of 6 projects caught 0 of 2,096 later ones. Method, limits and how to run both again: [results/famous-projects-2026-12-23](results/famous-projects-2026-12-23/README.md).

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

**Corrected on 2026-12-30:** the "read again" figures here and [below](#how-much-guidance-the-hooks-send-deliveries) were about three times too high, because the script counted each part of a model's answer as a request of its own. And the time was put down to the duplicate instructions, which most of it wasn't.

**The Tiffin AI setup in this pilot was wrong.** The benchmark copied Saleor's `AGENTS.md` into `.context/` as rules. Claude Code already loads that file (Saleor's `CLAUDE.md` is a link to it), so the agent got most of it twice: 86% of the rule text the hooks sent was already in its instructions. `tiffinai init` doesn't do this: it reads the instruction files and leaves out what the agent loads itself. On the same commit, prompt and file reads, the hooks sent 5,752 tokens in the benchmark's setup and 0 in `init`'s. The benchmark now starts as `init` does; the pilot has not been run again. So the cost row shows mostly what sending an agent its instructions twice costs. The time row is another matter: see below.

Two more things the transcripts show: the agent never asked for the map (`map_files` was offered in all 10 Tiffin AI runs and called in none, and the starting map is off by default), so these runs say nothing about it; and Saleor has no rules with checks, so Tiffin AI had nothing to enforce.

What it shows:

- **No difference in outcome.** Every setup solved every task, so these tasks were too easy to separate them. Edited files: 90% against 87%, within noise.
- **Sending the instructions twice made the agent more expensive.** Against Saleor's own files alone: 24% more cost (18% to 35%) and 46% more tokens. The duplicate text, about 6,500 tokens a run and read again by each later request, comes to about 49,000 of the 133,000 extra tokens and $0.030 of the $0.052. Most of the rest goes with the agent making more requests to the model, 10.9 a run against 9.1. Whether that has to do with the text, these runs can't say.
- **The hooks took time.** A run took 11 seconds longer (24%), and waiting for the hooks was 9 of them. That is Tiffin AI's own cost on this Windows computer, and a corrected setup would not remove all of it. The hooks have become faster since ([above](#hook-and-command-latency)).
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

It uses Claude Code credits (tasks x conditions x repeats), and says how much before it starts. Report the model and Claude Code versions, the commit of each repository, every run including failures, and the spread across repeats; with 10 tasks, a difference of a task or two is noise.

## Every agent run so far

All comparisons and single runs ever made with `labs bench`, also those that show nothing or were set up wrong. None is evidence that Tiffin AI helps or harms: each has too few tasks. `tiffin` before 0.10 always sent the starting map.

| Date, version | Project and model | Tasks x repeats | Solved | Cost of a run | Why it is no result |
| --- | --- | ---: | --- | --- | --- |
| 2026-12-12, 0.3.2 | Django REST Framework, claude-sonnet-5-5 | 3 x 1 | `full` 3/3, `tiffin` 3/3 | $0.108, $0.122 | 3 tasks; its folder was set aside, and why isn't recorded |
| 2026-12-12, 0.3.2 | the same | 3 x 1 | 3/3, 3/3 | $0.104, $0.119 | 3 tasks |
| 2026-12-12, 0.3.2 | the same | 3 x 1 | 3/3, 3/3 | $0.111, $0.115 | 3 tasks |
| 2026-12-12, 0.3.2 | Django, claude-sonnet-5-5 | 10 x 1 | `full` 6/10, `tiffin` 7/10 | $0.264, $0.279 | One run each. The task that differs is a fault of the harness: the agent of `full` copied its folder's odd name wrongly and gave up |
| 2026-12-13, 0.3.2 | Django, claude-opus-5-5 | 10 x 1 | `full` 7/10 | $0.632 | Nothing to compare it with |
| 2026-12-13, 0.3.2 | Django, claude-haiku-5-5 | 10 x 1 | `full` 5/10 | $0.011 | Nothing to compare it with |
| 2026-12-19, 0.10.0 | Saleor, claude-sonnet-5-5 | 5 x 2 | `none` 10/10, `full` 10/10, `full+tiffin` 10/10 | $0.153, $0.219, $0.270 | [Above](#agent-outcomes): instructions sent twice, tasks too easy |
| 2026-12-30, after 0.16.0 | Saleor, claude-sonnet-5-5 | 2 x 1 | `full` 2/2, `full+checks` 2/2 | $0.176, $0.212 | 2 tasks, one run each, and nothing for the checks to catch: [below](#four-runs-with-the-checks-on-2026-12-30) |

92 runs, $21.08 at list prices. The two Django projects have no instruction files, so there `tiffin` had only the map and the MCP tools to give. An eval on this repository itself (2026-12-11, 22 runs, $3.89) was made with an early version that didn't record what it ran, and one of its runs failed after $3.27. Not in the list either: three trial runs on Saleor with other lengths of its instructions (2026-12-22, about $0.17), made without `labs bench`.

### Four runs with the checks on (2026-12-30)

The two-task step of [the protocol](PROTOCOL.md#steps), to see whether the instruments work. They do: every run was judged and has a cost, every hook ran without an error, and the four cost $0.77 against an estimate of $0.86. Claude Code 2.1.345, at most $1 a run.

| Task | Condition | Solved | Cost | Time | Requests | Live-checked rules broken | Other scored rules broken |
| --- | --- | --- | ---: | ---: | ---: | ---: | ---: |
| `ada0e0c11` | `full` | yes | $0.247 | 42 s | 9 | 0 | 0 |
| `ada0e0c11` | `full+checks` | yes | $0.312 | 64 s | 14 | 0 | 0 |
| `a500e153f` | `full` | yes | $0.104 | 13 s | 4 | 0 | 1 |
| `a500e153f` | `full+checks` | yes | $0.112 | 28 s | 6 | 0 | 1 |

**They don't test the checks.** No run broke one of the 13 rules that are checked as the agent works, with or without them, so there was nothing to correct. The one broken in both conditions, given/when/then in tests, is only scored afterwards. With the checks a run cost and took more on both tasks. The hooks were 4 of the 18 extra seconds, on average; what the rest comes from, one run each can't say.

**Saleor alone won't test them either.** With Saleor's own instructions, 2 of the 10 runs of 2026-12-19 broke a rule that can be checked live, both times by adding no test. A study with 20 runs per condition would have about four such slips to prevent: too few for a clear answer, even if the checks prevented all of them.

```bash
tiffinai labs bench run saleor -n 2 --repeat 1 -c full -c full+checks --model claude-sonnet-5-5 --max-usd-per-run 1 --max-spend 3
```

What a real answer takes is in [PROTOCOL.md](PROTOCOL.md).

## How much guidance the hooks send (deliveries)

`tiffinai settings delivery` chooses how much guidance the hooks send by themselves ([docs](../docs/agents.md#how-much-is-sent)). Measured without any agent, 2026-12-19.

**Made-up sessions** (`benchmarks/context_overhead.py --delivery <name>`), total estimated tokens added by the hooks:

| Session | legacy | comprehensive | balanced | minimal | enforcement-only |
| --- | ---: | ---: | ---: | ---: | ---: |
| one request | 529 | 529 | 529 | 323 | 0 |
| five requests | 956 | 956 | 956 | 479 | 0 |
| five requests, compacted halfway | 1,755 | 1,755 | 1,755 | 888 | 0 |
| two helpers | 1,144 | 1,144 | 1,144 | 737 | 0 |
| this repository, ten requests | 366 | 366 | 366 | 255 | 0 |

Its rules are short and few, so every budget holds them: `balanced` and `comprehensive` change nothing there. `legacy` gives exactly what it gave before the setting existed (the same output as `--rev e2dc055`).

**Real sessions, many rules** (`benchmarks/replay_hooks.py`): the hook events of the 10 Tiffin AI runs of the Saleor pilot above, played again at each task's commit. With Saleor's `AGENTS.md` copied into `.context/` as rules, as the pilot's setup did, `legacy` gives 6,463 tokens a run, against 6,464 measured from the pilot's transcripts. Tokens per run:

| Delivery | Prompt | Files first opened | Opened again | Edits | Total | Read again by later requests |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| legacy | 1,005 | 3,720 | 912 | 826 | 6,463 | 39,524 |
| comprehensive | 1,777 | 4,777 | 0 | 0 | 6,554 | 44,842 |
| balanced | 1,005 | 2,628 | 0 | 130 | 3,763 (−42%) | 24,420 (−38%) |
| minimal | 597 | 1,509 | 0 | 33 | 2,139 (−67%) | 14,083 (−64%) |
| enforcement-only | 0 | 0 | 0 | 0 | 0 | 0 |

With `--setup init`, as `tiffinai init` leaves the repo, every delivery sends 0 here: all of Saleor's guidance is in the `AGENTS.md` Claude Code loads itself. Not measured: whether agents do as well with less. That needs agent runs, and a repository whose rules matter to its tasks.

## Rule precision (pending)

To measure: for each rule in a real repository, replay it (`tiffinai replay <id> -n 200 --json`), and label each flagged line by hand as a real mistake or not. Precision is real mistakes over flagged lines. Recall needs the mistakes the rule missed, from review comments that name the same problem (`tiffinai mine --json`). Raw replay counts are not mistakes, and are not to be published as such.
