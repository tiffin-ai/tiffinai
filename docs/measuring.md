# Measuring

These commands show how you use coding agents and whether a change makes a difference. You don't need them to check a project's rules. They read what Claude Code and Codex keep on your computer, and send nothing anywhere.

Apart from `rework`, these commands are experimental and live under `tiffinai labs`. They can change or go away between releases. The old top-level names (`tiffinai savings`, `tiffinai report` and so on) still work for now, hidden, and print a note to stderr.

`eval outcome` and `bench run` start Claude Code and use your account. Everything else is free to run.

## Rework

```bash
tiffinai rework               # the last 30 days; --days 90, --json
```

Shows how Claude Code's edits in this project did against the rules that have a [check](rules.md#checks):

| Number | Meaning |
| --- | --- |
| Edits | Edits that left new lines in a file a rule is about. Three rules about one edit still make one edit |
| Checked | Every rule about the edit ran. Where only some ran, the edit is listed apart and is neither right nor wrong as a whole. Each rule still keeps its own result |
| Right straight away | Of the first attempts among the checked edits, how many broke nothing. An edit that follows up on an open problem is not a first attempt |
| Problems | Each one counts once for as long as it stays, also when it moves, its line is edited or a later session finds it again |
| Fixed in the same request | A later edit was checked and no longer had it, before your next prompt |
| No fix seen | Everything else: still there, committed, gone with its file, or fixed in a way Tiffin AI didn't see |
| Broken in more than one request | What the same kind of agent keeps doing: the main conversation, or each type of helper |

**Rules on trial are shown apart.** They block nothing and the agent isn't told to fix them, so their fixes say nothing about the rules that block.

**Not checked is never a pass.** A rule whose command you haven't allowed, that can't be started or that timed out is listed under "not checked". Rules without a check are only named.

**What it can't see.** These are counts, not savings: they don't say what a correction would have cost you. Only edits made with Claude Code's edit tools count, from the day the hooks are there. A fix made by a shell command or by you shows up at the agent's next edit of that file. If a problem is replaced by another of exactly the same kind in one edit, that looks like the same one. For a `grep` rule, what was in the file before the edit isn't counted as the agent's; for a command that can't be told. If a command doesn't say where a problem is, it belongs to the file the command was given with `{files}`, or else to the whole project until the command passes. On Windows a command that doesn't exist looks like one that found a problem.

### What is kept

Numbers per day, rule and kind of agent, in `.tiffinai/rework.db` in the project. The names in it are your rules' ids and the types of helpers. Never code, file names, prompts or messages. To count a problem once, those still open are remembered as hashes made with a random key, until they are gone or for a week. The numbers stay until you delete them. Nothing is sent anywhere.

An agent doesn't wait for the counting. If the numbers are in use for more than about 50 milliseconds, the edit is not counted. Its day is added to `.tiffinai/rework.skipped`, so that the report can say how many it missed.

```bash
tiffinai rework --stored          # everything that is kept, as it is
tiffinai rework --delete          # delete it, for this project
tiffinai settings rework off      # stop counting, in every project on this computer
```

The setting is in your home folder (`~/.tiffinai/settings.json`), so a project can't turn it back on.

## Overhead

```bash
tiffinai labs overhead
```

Shows what Tiffin AI itself adds to your sessions: what a new session would get, and what earlier ones got according to Claude Code's transcripts. That includes the MCP server's instructions and tool names, and how often all of it was read again: what is added stays in the conversation, and every later turn reads it, mostly from the cache at a lower price. `tiffinai labs report` and the dashboard show the same.

**These are estimates**, at 4 characters per token. The definitions of the MCP tools are not in the transcripts, so they are only in the first part. Whether a session would have gone better or worse without Tiffin AI, these numbers can't say.

To compare two versions of Tiffin AI on the same made-up sessions, see [benchmarks/README.md](../benchmarks/README.md#what-tiffin-ai-adds-itself).

## Hook times

```bash
tiffinai labs profile hooks            # 10 runs of each hook on this project
tiffinai labs profile hooks -n 50 --json
tiffinai labs profile startup          # what the hooks load as they start
```

Claude Code waits for each hook. `profile hooks` runs them as it does, as new processes, on a made-up short session: a prompt, reading a file, an edit that changes nothing, and stopping. For each hook it shows the median, 95th percentile, fastest and slowest time (99th percentile from 100 runs), how much of it was Tiffin AI's own work and how much was starting Python, how many git processes and SQLite statements it took, and how much it sent the agent. Then the steps that took longest inside Tiffin AI.

`--prompt` sets the task and `--file` the file it reads; by default it picks a file one of your rules covers. The report holds times, counts and sizes, never the prompt, paths or rules. The runs' session files are removed afterwards, which rule notices had been said is put back, and the edits are not counted for `tiffinai rework`.

Times depend on the computer: compare runs made on the same one. Setting `TIFFINAI_PROFILE=<file>` makes any hook or command add its own steps to that file as one JSON line.

## Reports

`tiffinai labs report` shows where the tokens of your latest Claude Code session went. `tiffinai labs report --all` adds up every session of a project, and compares the work before Claude's first edit for prompts with and without the starting map. Sessions started in a folder above the project are counted with `--include-parents`, and `--days 30 --json` gives the last 30 days as JSON.

## Savings

```
tiffinai labs savings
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
tiffinai labs dashboard
```

This opens a local web page, for when you would rather look than type commands:

- **Overview:** tokens, sessions and prompts across every project you have used Claude Code in, over time.
- **Usage:** what the tokens were (cache reads and writes, input, output), which models and tools used them, what Tiffin AI added itself, and the work before Claude's first edit with and without the map.
- **Rules at work:** the numbers of `tiffinai rework`, with buttons to see all that is kept, delete it, or stop counting.
- **Experiment Lab:** set up an outcome eval, preview its tasks and likely cost, start it, watch it, stop or resume it, compare results side by side, and export them as JSON, CSV or HTML.

It shows the same numbers as `tiffinai labs report --all`, `tiffinai rework` and `tiffinai labs eval outcome`, because it calls the same code. It runs on your computer only: it listens on 127.0.0.1, loads nothing from the web and sends nothing anywhere. The address it prints holds a secret, so other sites can't start experiments with your Claude usage. To open quickly, it keeps counts from your transcripts (never their text) in `~/.tiffinai/dashboard.db`, which you can delete at any time.

Shell access and setup or test commands can't be set from the page; use `tiffinai labs eval outcome` for those. Its results show up in the page too.

## Does routing pick the right model? (routing eval)

```bash
tiffinai labs eval routing                      # 218 labelled tasks in benchmarks/routing/
tiffinai labs eval routing --set heldout --json
tiffinai labs eval routing --in-repo            # with this repository's map guesses added
```

It scores `labs route` against tasks labelled by hand with the outcomes acceptable for each. It reports the acceptable share, over- and underclassification, premium models for small tasks, sensitive tasks routed down, abstention on unclear tasks, a confusion matrix, and how often a long history changes the answer. It runs locally and asks no model. A label is a judgement of what a task needs; whether a cheaper model finishes it takes an outcome eval. Results: [benchmarks/routing/RESULTS.md](../benchmarks/routing/RESULTS.md); how routing decides: [routing](routing.md).

## Does it make a difference? (outcome eval)

`eval map` scores the map alone. `eval outcome` runs a real agent and compares what each task costs:

```bash
tiffinai labs eval outcome --dry-run          # list the tasks and what each condition gets
tiffinai labs eval outcome -n 10 --repeat 3 --model claude-sonnet-5-5
```

Each recent commit is a task, and its subject line is the prompt. For each task and condition, Tiffin AI clones the repo at the commit's parent into a temporary folder, with every later commit, branch and tag removed, so the agent doesn't come across the real fix. (With `--allow-bash` it could still dig it out of git's objects, which the copy shares with your repository.) It then runs Claude Code headless (`claude -p`) and records:

- cost, tokens, requests to the model and tool calls, from Claude Code's own report, and the time from start to end;
- the agent's change as a patch, and how long it waited for Tiffin AI's hooks;
- which files the agent changed, against the files the real commit changed;
- violations of your enforced rules, and whether `--test "<command>"` passes afterwards.

| Condition | The agent gets |
| --- | --- |
| `full` (default) | The repo's own `CLAUDE.md`, `AGENTS.md` and rule folders as they were at that commit: the baseline |
| `tiffin` (default) | Those files removed; instead, your current `.context/` rules, the history learned up to that commit, the hooks and the MCP server |
| `full+tiffin` | Both |
| `none` | Neither |
| `full+checks` | The repo's files, plus Tiffin AI sending no guidance (`enforcement-only`) but checking the benchmark's rules as the agent edits, and its `change` rules before it stops (benchmarks only, from the suite's `rules.yaml`) |
| `full+minimal`, `full+balanced` | The repo's files, plus Tiffin AI with that delivery, guidance only |
| `full+map` | The repo's files, plus the starting map, without other guidance |
| `full+tiffin+checks` | The repo's files, plus `balanced` guidance and the checks |
| `cut` | The repo's files, each cut to its first 500 tokens, without Tiffin AI: the simplest way to send less |

All conditions with Tiffin AI have its hooks and MCP server. What a condition changes is committed in the copy before the agent starts, under the same message in all of them, so that the repository looks equally clean to it.

`tiffin` gets what you would: the map goes along with the prompt only if the project [turned that on](agents.md#the-starting-map). `--map` and `--no-map` decide it for one eval.

Every run starts from the same place: your own Claude Code settings, plugins, skills and MCP servers don't load, only the copy's project settings and, for Tiffin AI, its server. The agent edits files in its own copy. Web tools are always blocked. Shell commands (Bash and PowerShell) are blocked unless you pass `--allow-bash`; the agent then runs commands on your machine, inside the copy. `--setup "<command>"` runs in each copy before the agent starts (for example `uv sync`).

**A run that fails.** One that hits a limit of turns or time counts, with its cost, and its work is judged like any other: left out, it would make the condition that runs out of time look cheap. So does one whose Tiffin AI broke. A run stopped at the time limit reports no cost, so it is worked out from its messages, about 7% too low. Failures that say nothing about the condition, such as the usage limit or a crash of Claude Code, are left out and listed.

**Is a difference real?** Agents vary from run to run. `--repeat 3` runs each task three times per condition and reports how much cost varies between repeats. With five or more finished tasks, each change comes with a 95% range, and is marked "no clear difference" when that range includes zero. The report names the model and Claude Code version that ran, and warns if either changed partway. Pass `--model` a full model name: an alias like `sonnet` moves to newer models over time.

**Usage.** Runs use your Claude account's usage. `-n 10 --repeat 3` with two conditions is 60 runs, so start with `--dry-run` and a small `-n`. If you reach your usage limit, the eval stops and keeps what it finished. Carry on later with `--resume <folder>`, which runs only what is missing. It refuses if `.context/` or the Tiffin AI version has changed since.

Results and each run's transcript are saved under `.tiffinai/eval/` as the eval goes; `tiffinai labs report --transcript <file>` breaks a run's tokens down by source. Use `--commit <hash>` (repeatable) to pick tasks yourself, for example to skip version bumps.

## Does it hold up on other repos? (benchmark)

`eval outcome` measures your own repo. `tiffinai labs bench` runs the same comparison on well-known open-source repos, and judges the work by the tests the real change came with:

```bash
tiffinai labs bench list
tiffinai labs bench run django-rest-framework -n 3 --repeat 1 --model claude-sonnet-5-5 --dry-run   # its tasks, and what they would cost
tiffinai labs bench report                                                                          # cost per solved task, failures included
tiffinai labs bench export results-to-publish                                                       # tasks, CSV, chart, transcripts
```

`bench run` says what each condition gives the agent, and asks before it starts, with an estimate from the runs you already made with that model. `--max-usd-per-run`, `--max-tokens-per-run` and `--max-spend` set limits; with `--yes`, `--max-spend` is required. A condition in which Tiffin AI has nothing to send or check is refused, unless you want to measure just what its hooks and tools cost (`--overhead`). `bench export` takes your user name, email and folders out of everything it writes, and refuses to finish if one is left. Read the result before you publish it all the same.

Other people's code never runs on your computer, only in Docker containers with no network and no access to your files. See [benchmarks/README.md](../benchmarks/README.md) for how it works and how to add a repo.
