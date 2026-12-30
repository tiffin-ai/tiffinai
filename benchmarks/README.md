# External benchmark

For the current public results, see the [benchmark board](BOARD.md). The self-contained [HTML board](board.html) can be mirrored into the website.

Does Tiffin AI help on repos it was not built on? `tiffinai labs bench` gives Claude Code real past tasks from open-source repos, with and without Tiffin AI, and checks the work with the tests the real change came with.

```bash
tiffinai labs bench list
tiffinai labs bench verify django-rest-framework -n 10                    # find good tasks; uses Docker, not Claude
tiffinai labs bench run django-rest-framework -n 3 --repeat 1 --model claude-sonnet-5-5 --dry-run    # the tasks and what they would cost
tiffinai labs bench run django-rest-framework -n 3 --repeat 1 --model claude-sonnet-5-5 --max-usd-per-run 1 --max-spend 5
tiffinai labs bench run django-rest-framework --resume                    # after a usage limit
tiffinai labs bench report
tiffinai labs bench export results-to-publish                             # tasks, CSV, chart and transcripts, cleaned
```

You need:

- **Docker**, set to Linux containers, with 4 GB of memory and 2 processors free for each container. `bench verify` runs up to three at a time.
- **Disk space** for the images (0.2 to 2 GB each) and the full history of each repo, up to a few hundred MB.
- **Claude Code**, signed in. Runs use your Claude account: tasks x conditions x repeats. Listing, verifying, dry runs and reports don't.
- **This repository**, with `uv sync`. So far run on Windows 11 only; nothing in it is meant to need Windows.

Downloads and results are kept in `~/.tiffinai/bench/`. The images are built from base images pinned by digest and packages pinned by date or lock file. Debian packages, in Django's and Saleor's, are not pinned.

What the next runs will measure, and how, is written down before they are made: [PROTOCOL.md](PROTOCOL.md).

## How a task works

1. A task is a past commit that changed both source and tests. The agent gets the commit's message, or what was wrong in our own words (`prompt` in `tasks.yaml`), and the code from just before it with no later history.
2. Claude Code edits a private copy. It has file tools only: no shell and no web.
3. All test code is then replaced with the real commit's version, so editing the tests gains nothing, and the test files that commit touched are run. If they pass, the task is **solved**. Where the suite has an `all_tests` command, the project's other tests are run too, and reported apart.

`bench verify` picks the tasks, newest first, and keeps one only if its tests fail on the old code and pass on the real change, 3 times out of 3. The result is `tasks.yaml`, which is committed so that everyone runs the same tasks. Verifying again keeps a `prompt` that somebody wrote. `--commit <id>` verifies a commit of your choice and adds it.

## Limits and what counts

| Option of `bench run` | What it does |
| --- | --- |
| `--max-turns`, `--timeout` | Stop a run after 40 turns or 20 minutes, unless you say otherwise |
| `--max-usd-per-run`, `--max-tokens-per-run` | Stop a run after the request that passes it |
| `--max-spend` | Start no run that is likely to take all of them together past it, over all the repos of the command. Likely goes by the dearest earlier runs; with `--max-usd-per-run` as well, no run can. `--yes` needs it. With a model that has no earlier runs here, it needs `--max-usd-per-run` too |
| `--overhead` | Allow a condition in which Tiffin AI has nothing to send or check |
| `--effort` | The same effort for every run. Without it, the model's own default |
| `--seed` | Draws which condition goes first on each task: random, but each equally often |
| `--resume` | Finish the newest unfinished benchmark with its own settings. The spending limit is for one command: give `--max-spend` again |
| `--resume --redo-failed` | Repeat the tasks where a run failed through no doing of the agent, in every condition |

One run at a time. A run that hits a limit **counts**, with its cost: leaving it out would make the condition that runs out of time look cheap. Its work is judged like any other. If the tests can't be run, such as when Docker stops, the benchmark stops too, and `--resume` judges that run from its saved change without paying for a new one.

`bench report` shows, for every condition, solved, partly solved and failed runs, the cost per solved task with the failures in it, medians, and what Tiffin AI added itself. Then it compares each condition with the first (`--baseline` picks another), task by task, and says whether solving fewer tasks can be ruled out. With under 30 tasks it can't.

## What the files are

| A usual layout | Here |
| --- | --- |
| `tasks.jsonl` | `suite.yaml` and `<repo>/tasks.yaml`; `bench export` writes them as `tasks.jsonl` |
| `runner.py` | `src/tiffinai/bench.py` and `outcome.py` |
| `adapters/` | The conditions in `outcome.py` |
| `logs/<run>/` | `~/.tiffinai/bench/repos/<repo>/.tiffinai/eval/<run>/`: for each run its transcript, its change as a patch, and the test output |
| `results.csv` | `bench export`, one row per run |
| `analyze.py` | `src/tiffinai/study.py`: `bench report` and the chart in `bench export` |

## Repeat it, or add to it

Run the command at the end of an export's `README.md`, and [open an issue](https://github.com/tiffin-ai/tiffinai/issues) with your `results.csv`, whatever it shows. Results that differ from ours are the most useful. New repositories are welcome too, above all ones with written rules: see [adding a repo](#adding-a-repo).

## Are the project's rules followed?

Passing the tests is not the only aim of a rulebook. If a repo has a `rules.yaml` here, each change is also checked against rules from that repo's own instructions: "imports at the top", "use `pk`, not `id`", "given/when/then tests". Only lines the change adds count, and each rule counts once per run. The report shows them as "rules broken".

Only rules a script can check are scored, so this is a sample of the rulebook. `tiffinai labs bench rules saleor` shows how often the repo's own commits break each one. A rule its authors often break isn't fair to score.

## Conditions that change one thing

Without `-c`, a benchmark compares `full` with `full+checks` if every repo has rules to check, and with `full+map` otherwise. `full+tiffin`, what `tiffinai init` sets up, sends the agent nothing in any repo here: Claude Code loads the instruction files itself, and Tiffin AI doesn't send them twice. `bench run` says what each condition gets before it starts.

Every condition with Tiffin AI has its hooks and its MCP server, with up to five tools the agent sees. Beyond that, on top of the repository's own instructions, `-c full+checks` adds only the checks: the suite's `rules.yaml` rules that a hook can check (`forbid` patterns, and `needs_new_test` as a `change` rule) are installed as blocking checks, so the hooks stop the agent when an edit breaks one or its work has no test, and Tiffin AI sends no guidance. `new_tests_have` rules are only scored afterwards, in every condition. The same rules score the run afterwards, which is what tells correction during the work apart from scoring after it. `full+minimal` and `full+balanced` add guidance only, with that delivery; `full+map` adds only the starting map; `full+tiffin+checks` adds `balanced` guidance and the checks. `cut` has no Tiffin AI: it keeps the first 500 tokens of each instruction file, to tell what Tiffin AI adds from what any shortening would do.

A repository without a `rules.yaml` refuses the conditions with checks, and one without instruction files gives Tiffin AI no rules to send: there, only `full+map` tells the agent anything, and `full+tiffin` adds just its tools and the time of its hooks.

## Replaying what the hooks sent

`replay_hooks.py` takes the transcripts of a finished run, and plays each Tiffin AI run's prompt and the files its agent read and changed against the hooks again, under each delivery (`tiffinai settings delivery`). No agent runs, so it costs nothing:

```bash
uv run python benchmarks/replay_hooks.py ~/.tiffinai/bench/repos/saleor/.tiffinai/eval/<run>             # instruction files copied into .context/
uv run python benchmarks/replay_hooks.py ~/.tiffinai/bench/repos/saleor/.tiffinai/eval/<run> --setup init
```

## What to keep in mind

- **The agent can't run tests**, in any condition. Scores are lower than for an agent that can.
- **Some repos have no `CLAUDE.md` or `AGENTS.md`**: all here but Saleor. There, the `full` condition adds nothing, and `tiffin` gives only the MCP tools, or with `--map` also the starting map, but no rules. The command says so.
- **Rules are imported, not reviewed.** Where a repo has instructions, `tiffin` gets what `tiffinai import` makes of them as they were at that commit. A person would improve them.
- **`full+tiffin` starts as `tiffinai init` leaves a repo.** The instruction files stay, and automatic import sends only what the agent doesn't load by itself. Up to 0.11.0 they were also copied into `.context/`, so the agent got all of them twice; results from those runs overstate what Tiffin AI adds.
- **A commit's message is written after the fix**, and some say where it goes. That makes tasks easier in every condition, and differences smaller.
- **The prompt cache.** Conditions with Tiffin AI show the agent more tools, so they share no cache with the others. The first run after a pause pays about $0.02 more; the report counts such runs.
- **A model may have seen the real change** in its training data. That helps every condition alike. Newer commits are safer.

## Safety

These repos are other people's code.

- It runs only in Docker, as the image's own user, with no network, no folders or settings of this computer, no extra privileges, and limits on memory, processor and time. Only building the image uses the network.
- Claude Code itself runs on your computer, so the copy it works in is stripped first: the repo's `.claude/` settings, hooks, skills and agents are deleted (hooks are commands), and so is any `.context/`. Its instruction files and rules stay, in the conditions that use them.
- The download has no git hooks and no Git LFS, and is never checked out.

## What Tiffin AI adds itself

`context_overhead.py` plays fixed, made-up sessions against the hooks and the MCP server, and counts what they send. It runs no AI, so it is free and gives the same numbers every time. Run it on two versions when you change what is sent:

```bash
uv run python benchmarks/context_overhead.py --rev 9541f23   # an older version, with the same examples
uv run python benchmarks/context_overhead.py                 # the code as it is
```

Estimated tokens, before (`9541f23`) and after the map stopped going along with every prompt:

| Example | Sent before | Sent after | Read again before | Read again after |
| --- | ---: | ---: | ---: | ---: |
| One request | 830 | 529 | 2,119 | 1,216 |
| Five requests | 2,505 | 956 | 30,091 | 14,006 |
| Five requests, compacted halfway | 3,290 | 1,755 | 18,856 | 11,168 |
| Two helpers | 1,261 | 1,144 | 2,410 | 1,875 |
| This repository, ten of its commit subjects as prompts | 4,561 | 366 | 21,296 | 2,330 |
| MCP instructions and tool names | 119 | 121 | | |

The main conversation got exactly the same rules both times. The general-purpose helper got two more, which it had been missing.

**This is not a saving on your bill.** It is only what Tiffin AI adds, which is a small part of a session. Whether an agent without the map reads more files to find its way is not measured here: that takes `tiffinai labs eval outcome` with `--map` and `--no-map`.

## Adding a repo

Add an entry to `suite.yaml`:

| Field | Meaning |
| --- | --- |
| `name`, `url` | A short name, also its folder here, and the https address |
| `rev` | The full id of the newest commit to use |
| `kind` | What it stands for, such as Laravel |
| `source` | Globs for the files an agent should change |
| `tests` | Globs for all test code |
| `runnable` | Globs for test files the command can be given, if not all of `tests` |
| `run` | The test command. `{tests}` becomes the task's test files |
| `all_tests` | Optional: the command for the whole suite, if it takes seconds. Leave out by name what can't pass in the container |

Add `<name>/rules.yaml` if the repo has written rules worth scoring. Then write `<name>/Dockerfile` with the tools and packages the tests need. Its build sees the repo at `rev`. Pin versions, end with a non-root `USER` and a `WORKDIR` that user can write to, and don't copy the code in: it arrives when the tests run. Then run `tiffinai labs bench verify <name>`.

Good repos have a long history, tests that finish within a minute or two, and no need for outside services.
