# Measuring

These commands show how you use coding agents and whether a change makes a difference. You don't need them to check a project's rules. They read what Claude Code and Codex keep on your computer, and send nothing anywhere.

`eval outcome` and `bench run` start Claude Code and use your account. Everything else is free to run.

## Reports

`tiffinai report` shows where the tokens of your latest Claude Code session went. `tiffinai report --all` adds up every session of a project, and compares the work before Claude's first edit for prompts with and without the starting map. Sessions started in a folder above the project are counted with `--include-parents`, and `--days 30 --json` gives the last 30 days as JSON.

## Savings

```
tiffinai savings
```

Shows what your Claude Code and Codex sessions of the last 30 days spent tokens on, at list prices: reading the conversation again, new input and output.

For Claude Code it also replays the work already on your computer, in every project, as if it had compacted the conversation at another size, and tells you whether that would have cost less. It reads the transcripts and your user settings, sends nothing anywhere, and adds nothing to the agent's context. It looks at your prompts only to count them, and keeps none of their text.

- **What you spent is the yardstick.** Requests, sizes, cache use and prices are real. Two things are estimated: the requests that write summaries, which transcripts leave out, and what follows an added compaction, which is learned from your own compactions on the same model.
- **It only suggests one change:** going back to "auto", the size Anthropic tunes for each model, if you set a bigger one. And only when every check agrees: the whole 95% range shows a saving, so does a recovery far worse than yours was, and so do the numbers without any one of your sessions. Otherwise it says why not.
- **With fewer than 5 compactions in 3 separate sessions there is no estimate.** Forked sessions count as one.
- **It checks itself.** Each run remembers your setting and the forecast in `~/.tiffinai/savings.json`. After you change the setting, later runs show the cost, requests and context per prompt before and after, next to the forecast as it was first made.

**How accurate is it? Rough.** In our own testing the replay missed the accuracy limits we had set for it. Take the suggestion as something to try and check, not as a promise.

It also shows what your sessions start with, and what the same tokens would cost on the next cheaper model. It can't tell whether Claude's work would have been as good.

## Dashboard

```bash
tiffinai dashboard
```

This opens a local web page, for when you would rather look than type commands:

- **Overview:** tokens, sessions and prompts across every project you have used Claude Code in, over time.
- **Usage:** what the tokens were (cache reads and writes, input, output), which models and tools used them, and the work before Claude's first edit with and without the map.
- **Experiment Lab:** set up an outcome eval, preview its tasks and likely cost, start it, watch it, stop or resume it, compare results side by side, and export them as JSON, CSV or HTML.

It shows the same numbers as `tiffinai report --all` and `tiffinai eval outcome`, because it calls the same code. It runs on your computer only: it listens on 127.0.0.1, loads nothing from the web and sends nothing anywhere. The address it prints holds a secret, so other sites can't start experiments with your Claude usage. To open quickly, it keeps counts from your transcripts (never their text) in `~/.tiffinai/dashboard.db`, which you can delete at any time.

Shell access and setup or test commands can't be set from the page; use `tiffinai eval outcome` for those. Its results show up in the page too.

## Does it make a difference? (outcome eval)

`eval map` scores the map alone. `eval outcome` runs a real agent and compares what each task costs:

```bash
tiffinai eval outcome --dry-run          # list the tasks and what each condition gets
tiffinai eval outcome -n 10 --repeat 3 --model claude-sonnet-5-5
```

Each recent commit is a task, and its subject line is the prompt. For each task and condition, Tiffin AI clones the repo at the commit's parent into a temporary folder, with every later commit, branch and tag removed, so the agent can't look up the real fix. It then runs Claude Code headless (`claude -p`) and records:

- cost, tokens, time, model turns and tool calls, from Claude Code's own report;
- which files the agent changed, against the files the real commit changed;
- violations of your enforced rules, and whether `--test "<command>"` passes afterwards.

| Condition | The agent gets |
| --- | --- |
| `full` (default) | The repo's own `CLAUDE.md`, `AGENTS.md` and rule folders as they were at that commit: the baseline |
| `tiffin` (default) | Those files removed; instead, your current `.context/` rules, the history learned up to that commit, the hooks and the MCP server |
| `full+tiffin` | Both |
| `none` | Neither |

Every run starts from the same place: your own Claude Code settings, plugins, skills and MCP servers don't load, only the copy's project settings and, for Tiffin AI, its server. The agent edits files in its own copy. Web tools are always blocked. Shell commands (Bash and PowerShell) are blocked unless you pass `--allow-bash`; the agent then runs commands on your machine, inside the copy. `--setup "<command>"` runs in each copy before the agent starts (for example `uv sync`).

**Is a difference real?** Agents vary from run to run. `--repeat 3` runs each task three times per condition and reports how much cost varies between repeats. With five or more finished tasks, each change comes with a 95% range, and is marked "no clear difference" when that range includes zero. The report names the model and Claude Code version that ran, and warns if either changed partway. Pass `--model` a full model name: an alias like `sonnet` moves to newer models over time.

**Usage.** Runs use your Claude account's usage. `-n 10 --repeat 3` with two conditions is 60 runs, so start with `--dry-run` and a small `-n`. If you reach your usage limit, the eval stops and keeps what it finished. Carry on later with `--resume <folder>`, which runs only what is missing. It refuses if `.context/` or the Tiffin AI version has changed since.

Results and each run's transcript are saved under `.tiffinai/eval/` as the eval goes; `tiffinai report --transcript <file>` breaks a run's tokens down by source. Use `--commit <hash>` (repeatable) to pick tasks yourself, for example to skip version bumps.

## Does it hold up on other repos? (benchmark)

`eval outcome` measures your own repo. `tiffinai bench` runs the same comparison on well-known open-source repos, and judges the work by the tests the real change came with:

```bash
tiffinai bench list
tiffinai bench run django-rest-framework -n 3 --repeat 1 --model claude-sonnet-5-5 --dry-run
```

Other people's code never runs on your computer, only in Docker containers with no network and no access to your files. See [benchmarks/README.md](benchmarks/README.md) for how it works and how to add a repo.
