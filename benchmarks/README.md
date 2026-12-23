# External benchmark

For the current public results, see the [benchmark board](BOARD.md). The self-contained [HTML board](board.html) can be mirrored into the website.

Does Tiffin AI help on repos it was not built on? `tiffinai labs bench` gives Claude Code real past tasks from open-source repos, with and without Tiffin AI, and checks the work with the tests the real change came with.

```bash
tiffinai labs bench list
tiffinai labs bench verify django-rest-framework -n 10                    # find good tasks; uses Docker, not Claude
tiffinai labs bench run django-rest-framework -n 3 --repeat 1 --model claude-sonnet-5-5 --dry-run
tiffinai labs bench run django-rest-framework -n 3 --repeat 1 --model claude-sonnet-5-5
tiffinai labs bench run django-rest-framework --resume                    # after a usage limit
tiffinai labs bench report
```

You need Docker, set to Linux containers, and Claude Code. Runs use your Claude account: tasks x conditions x repeats. Downloads and results are kept in `~/.tiffinai/bench/`.

## How a task works

1. A task is a past commit that changed both source and tests. The agent gets the commit's message, and the code from just before it with no later history.
2. Claude Code edits a private copy. It has file tools only: no shell and no web.
3. All test code is then replaced with the real commit's version, so editing the tests gains nothing, and the test files that commit touched are run. If they pass, the task is **solved**.

`bench verify` picks the tasks, newest first, and keeps one only if its tests fail on the old code and pass on the real change. The result is `tasks.yaml`, which is committed so that everyone runs the same tasks.

## Are the project's rules followed?

Passing the tests is not the only aim of a rulebook. If a repo has a `rules.yaml` here, each change is also checked against rules from that repo's own instructions: "imports at the top", "use `pk`, not `id`", "given/when/then tests". Only lines the change adds count, and each rule counts once per run. The report shows them as "rules broken".

Only rules a script can check are scored, so this is a sample of the rulebook. `tiffinai labs bench rules saleor` shows how often the repo's own commits break each one. A rule its authors often break isn't fair to score.

## Conditions that change one thing

On top of the repository's own instructions, `-c full+checks` adds only the checks: the suite's `rules.yaml` rules that a hook can check (`forbid` patterns, and `needs_new_test` as a `change` rule) are installed as blocking checks, so the hooks stop the agent when an edit breaks one or its work has no test, and Tiffin AI sends no guidance. `new_tests_have` rules are only scored afterwards, in every condition. The same rules score the run afterwards, which is what tells correction during the work apart from scoring after it. `full+minimal` and `full+balanced` add guidance only, with that delivery; `full+map` adds only the starting map; `full+tiffin+checks` adds `balanced` guidance and the checks.

### The next run, and what it would cost

Not run yet. It needs agent runs, and they count against a Claude plan or an API budget.

- **Tasks.** Chosen before any run, by rule: Saleor commits whose change adds Python lines under `saleor/`, where the `rules.yaml` checks apply, with tests that fail before the change and pass after it (`tiffinai labs bench verify`). The first 10 that pass verification, in commit order, are kept, whatever they turn out to favour.
- **Conditions.** `full`, `full+checks`, `full+balanced`, `full+tiffin+checks`. Each isolates one thing against `full`.
- **Size.** 10 tasks x 4 conditions x 2 repeats = 80 runs, in random order per task. The report pairs each condition with `full` on the same task.
- **Cost.** The pilot averaged $0.15-0.27 a run at API list prices with claude-sonnet-5-5, so about $15-22, and about 7 hours at 5-6 minutes a run (most of it Docker). On a subscription it would use a large share of a week's allowance.
- **Command.**

```bash
tiffinai labs bench run saleor -n 10 --repeat 2 -c full -c full+checks -c full+balanced -c full+tiffin+checks --model claude-sonnet-5-5 --dry-run
```

## Replaying what the hooks sent

`replay_hooks.py` takes the transcripts of a finished run, and plays each Tiffin AI run's prompt and the files its agent read and changed against the hooks again, under each delivery (`tiffinai settings delivery`). No agent runs, so it costs nothing:

```bash
uv run python benchmarks/replay_hooks.py ~/.tiffinai/bench/repos/saleor/.tiffinai/eval/<run>             # instruction files copied into .context/
uv run python benchmarks/replay_hooks.py ~/.tiffinai/bench/repos/saleor/.tiffinai/eval/<run> --setup init
```

## What to keep in mind

- **The agent can't run tests**, in any condition. Scores are lower than for an agent that can.
- **Some repos have no `CLAUDE.md` or `AGENTS.md`**, such as both Django ones here. There, the `full` condition adds nothing, and `tiffin` gives only the MCP tools, or with `--map` also the starting map, but no rules. The command says so.
- **Rules are imported, not reviewed.** Where a repo has instructions, `tiffin` gets what `tiffinai import` makes of them as they were at that commit. A person would improve them.
- **`full+tiffin` starts as `tiffinai init` leaves a repo.** The instruction files stay, and automatic import sends only what the agent doesn't load by itself. Up to 0.11.0 they were also copied into `.context/`, so the agent got all of them twice; results from those runs overstate what Tiffin AI adds.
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

Add `<name>/rules.yaml` if the repo has written rules worth scoring. Then write `<name>/Dockerfile` with the tools and packages the tests need. Its build sees the repo at `rev`. Pin versions, end with a non-root `USER` and a `WORKDIR` that user can write to, and don't copy the code in: it arrives when the tests run. Then run `tiffinai labs bench verify <name>`.

Good repos have a long history, tests that finish within a minute or two, and no need for outside services.
