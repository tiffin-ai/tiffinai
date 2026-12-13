# Tiffin AI

**A context layer for AI coding agents.** For each task, Tiffin AI gives the agent a starting map of the files that matter, learned from your git history, plus only the rules that apply, and then checks the work as it goes.

> Status: early development (pre-alpha). The pieces below work; the eval that proves the savings is next.

## Why

Agents like Claude Code, Cursor and Codex load a big `CLAUDE.md` / `AGENTS.md` every session, then spend most of their tokens exploring: reading files, searching and reading long command output. Tiffin AI aims to cut that exploration:

- **Task map from git history.** Before the agent starts, it gets the 5-10 files and functions that similar past changes touched, with a reason for each.
- **Rules when they are needed.** Rules live as small markdown files. The agent gets a rule when it first opens a file the rule is about, such as the testing rules with the first test file, and never twice in a session.
- **Rules as code.** Rules with an `enforce` check are run on every edit instead of being sent as text, so they hold even when the agent forgets them.
- **Measurement.** `tiffinai report` shows where a session's tokens went. `tiffinai report --all` adds up every session and compares the work before Claude's first edit (turns, searches, tokens) for prompts with and without Tiffin AI's map. Sessions started in a folder above the repo are counted with `--include-parents`.

## Install

```bash
uv tool install tiffinboxai     # or: pipx install tiffinboxai
tiffinai --help                 # the package is tiffinboxai; the command is tiffinai
```

From source:

```bash
git clone https://github.com/tiffin-ai/tiffinai && cd tiffinai
uv sync
uv run tiffinai --help
```

## Quick start

In the repo you want to use it with:

```bash
tiffinai init      # creates .context/, hooks and the MCP server, indexes the rules, learns the git history
tiffinai import    # optional: bring in an existing CLAUDE.md or AGENTS.md (see below)
tiffinai map "users get logged out after the session times out"
```

Example output:

```
Files most likely to matter for this task (from git history and code search):
- `app/auth/session.py` (session_expired): changed in 2 similar past changes (e.g. "Fix session timeout bug in login flow")
- `app/auth/login.py` (login_user): changed in 2 similar past changes (e.g. "Fix login redirect after session expiry")
```

After `init`, Claude Code gets this context automatically: the map with each prompt (a `UserPromptSubmit` hook), and the rules for a file when Claude first opens it (a `PostToolUse` hook), which also runs enforced rules after every edit. If you set up an earlier version, run `tiffinai init` again to update the hook. There is nothing to keep up by hand:

- **New commits are picked up on their own.** The prompt hook, the MCP tools and `map`/`route`/`explain` read any commits added since the last run. A rebase or a switch to an unrelated branch triggers a full relearn. `tiffinai learn` still forces one.
- **The map follows the agent's edits.** Once the agent has edited files in a session, later prompts favour files that changed alongside them in the past, and leave out the files it already has.
- **Nothing is repeated.** Each rule, and `core.md`, is sent once per session. If Claude Code compacts the conversation, they are sent again when next needed.
- **Rules are the exception:** run `tiffinai build` after you change `.context/`.

**Describe the change in your prompt.** The map is built from your words, so "the jobs page still shows removed vacancies" gets a good one. "Continue with my Jira tickets" has nothing to go on: Tiffin AI then adds no map, rather than guessing from words like "remaining" or "parts". For ticket-driven work, paste the ticket's title and summary, or tell the agent to call the `get_context` tool with each ticket's summary once it has read it.

### How good is the map on your repo?

```bash
tiffinai eval map
```

This scores the map on your own history. Each recent commit is a test: its subject line is the task, and the files it edited are the answer. The map sees only what existed before that commit: earlier history, and the code at its parent. On one 127-commit TypeScript repo:

```text
                                files found   at least one
  Tiffin AI map, top 8                70.1%          90.0%
  code search alone, top 8            41.1%          47.5%

After the agent has edited one of the files (17 changes of 2+ files), share of the rest it lists:
  using what the agent is working on       41.1%
  from the task text alone                 36.3%
```

Options: `-n` (how many changes, default 40), `-k` (map size), `--full-message` (use the whole commit message, an easier test), `--json` (every case, for analysis).

### Does it pay off? (outcome eval)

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

### Does it hold up on other repos? (benchmark)

`eval outcome` measures your own repo. `tiffinai bench` runs the same comparison on well-known open-source repos, and judges the work by the tests the real change came with:

```bash
tiffinai bench list
tiffinai bench run django-rest-framework -n 3 --repeat 1 --model claude-sonnet-5-5 --dry-run
```

Other people's code never runs on your computer, only in Docker containers with no network and no access to your files. See [benchmarks/README.md](benchmarks/README.md) for how it works and how to add a repo.

## Savings

```
tiffinai savings
```

Replays the Claude Code work already on your computer, in every project, as if Claude Code had compacted the conversation at another size, and tells you whether that would have cost less. It reads Claude Code's own transcripts and your user settings, sends nothing anywhere, and adds nothing to Claude's context.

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

## Rule files

Each file in `.context/` holds one idea:

```markdown
---
id: db-migrations
description: How to write and change database migrations
type: rule            # rule | concept | procedure | reference
scope: path           # path | global
priority: must        # must | should | info
tags: [database, migrations]
paths: ["app/migrations/**"]
links: [db-schema-overview]
why: Rollbacks depend on every migration having a working down step.
enforce: {kind: grep, pattern: "DROP TABLE", message: "Migrations must be reversible"}
---
Write reversible migrations. Never edit a migration that is already merged to main.
```

`enforce` kinds: `grep` (a regex that must not appear), `lint` and `script` (a command; non-zero exit is a violation; `{files}` is replaced with the files to check).

`.context/core.md` is sent with the first prompt of a session. Keep it under ~300 tokens.

Other rules are sent in two cases:

- the agent opens or edits a file that matches their `paths`. `must` rules come first, then those about that part of the repo, up to about 1,500 tokens per file; the rest come with the next file they match;
- the task's words match them: two words shared with the rule, or one in its description, id or tags.

The `get_context` tool, `route` and `explain` have no open files to go by, so they use the files you name and the map's top three instead.

A rule with neither `paths` nor `scope` counts as `global` and is sent on every task. Instruction files (CLAUDE.md, AGENTS.md and similar) never appear on the map, since the agent already has them.

Files whose names start with `_` are never loaded, which is handy for drafts. `tiffinai init` writes two samples this way (`_example-small-functions.md`, `_example-no-breakpoints.md`): copy one to a name without the `_` to use it.

### Starting from an existing CLAUDE.md

```bash
tiffinai import --dry-run   # show what it would write
tiffinai import             # write the chunks under .context/imported/
```

`import` reads `CLAUDE.md`, `AGENTS.md`, `.cursorrules`, `.cursor/rules/` and `.claude/rules/` (or the files you name) and splits them without calling a model:

- One chunk per section. A section over ~300 tokens is split at its sub-headings, then between paragraphs and bullets.
- In a file with no sections, one chunk per bullet.
- The opening text and short setup or test notes go into `core.md`, but only while it is still the starter file.
- Type, priority and `paths` are guessed. Headings say most: rules under "Testing" go with the repo's test files, "GraphQL" with its `graphql` folders, "Code style" with its source files. Rules about commits or reviews fit no file, so they get no paths. A file the text names, such as `hooks.py`, becomes a path when the file exists. A nested `packages/api/CLAUDE.md` applies to `packages/api/**`. Cursor `globs` and `alwaysApply` carry over.
- Duplicate text across files is imported once. Files that `tiffinai export` wrote are skipped, and so are lines that only point to another instruction file ("All guidance lives in AGENTS.md. Read it first."), which would send the agent back to the whole file.

The output is a draft: review each file, then run `tiffinai build`. Running `import` again leaves files you have already reviewed alone (`--force` overwrites them). When the chunks look right, cut the imported text out of `CLAUDE.md`, or the agent reads it twice.

## Commands

| Command | What it does |
| --- | --- |
| `tiffinai init` | Create `.context/`, add Claude Code hooks (`.claude/settings.json`) and the MCP server (`.mcp.json`), index the rules and learn the git history |
| `tiffinai import [files]` | Split an existing `CLAUDE.md`, `AGENTS.md`, `.cursorrules`, `.cursor/rules` or `.claude/rules` into chunks for review |
| `tiffinai build` | Validate rules, flag secrets and prompt-injection text, index them |
| `tiffinai learn` | Learn the git history again from scratch (new commits are picked up automatically) |
| `tiffinai map "<task>"` | Show the starting map for a task |
| `tiffinai route "<task>"` | Show the full context a task would get |
| `tiffinai explain "<task>"` | Show why each file and rule was picked or left out |
| `tiffinai check [files]` | Run enforced rules on changed files |
| `tiffinai export -t claude -t cursor -t agents` | Write rules in each tool's native format |
| `tiffinai eval map` | Score the starting map on this repo's own history |
| `tiffinai eval outcome` | Replay recent changes with Claude Code, with and without Tiffin AI, and compare cost, time and results |
| `tiffinai bench list`, `verify`, `run`, `report` | The same comparison on other people's repos, judged by their tests in Docker |
| `tiffinai report` | Token breakdown of the latest Claude Code session |
| `tiffinai report --all` | Every session added up, with the work before Claude's first edit compared with and without the map |
| `tiffinai report --all --days 30 --json` | The same for the last 30 days, as JSON |
| `tiffinai savings` | Replay your past Claude Code work under other settings, and show which would have cost less (`--days 30`, `--json`) |
| `tiffinai dashboard` | Open the local web page: usage, and running and comparing experiments |
| `tiffinai serve` | Run the MCP server (stdio) |

## MCP tools

`get_context`, `map_files`, `expand`, `search`, `check`, and the `context://core` resource.

`check` is offered only when the project has enforced rules. Claude is also told not to call `get_context` for a prompt that already came with the map. Both exist because every needless call costs a turn.

## Security

Everything in `.context/` becomes instructions for every agent working on the repo, and `lint`/`script` rules run commands. Review changes to `.context/` like code (`tiffinai init --codeowner @you` adds a CODEOWNERS entry). `tiffinai build` refuses rules that look like they contain secrets or try to override the agent's instructions.

## Roadmap

1. MVP (this release): task map, rule routing, hooks, checks, export, report
2. Pilot eval: `tiffinai eval` comparing a full context file with Tiffin AI on real tasks
3. Embeddings, ablation of each feature, public benchmark
4. Compact tools (`read_symbol`, `run`), model-routing configs
5. Learning from mistakes (`suggest`), memory of past fixes (`recall`)

## License

Apache-2.0
