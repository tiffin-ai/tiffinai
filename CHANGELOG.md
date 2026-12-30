# Changelog

## Unreleased

- **Rules in an `AGENTS.md` that Claude Code skips now reach it.** Claude Code reads no `AGENTS.md`, in any folder, once there is a `CLAUDE.md` at the top of the project. Tiffin AI took an `AGENTS.md` in a subfolder, such as `packages/pay/AGENTS.md`, for one that Claude reads by itself, so its rules came from neither side. Now they are sent when Claude opens a file in that folder, also in a project that was set up with an older version. An `AGENTS.md` that the `CLAUDE.md` includes is still not sent twice. See [what Claude Code reads](docs/rules.md#starting-from-an-existing-claudemd).
- A `CLAUDE.md` that git ignores, a `CLAUDE.local.md`, and a `CLAUDE.md` that can't be read as text count too: with one of those, Claude Code doesn't read `AGENTS.md` either. Tiffin AI uses a `CLAUDE.local.md` or an ignored `CLAUDE.md` only to tell what Claude already has, and sends its text to no agent.
- An `@file` counts for the file it names, seen from the folder it is in, wherever it stands in the text, and also when an included file has it. In a code block or code span it is only text, as in Claude Code. `@AGENTS.md` in the top `CLAUDE.md` doesn't include the `AGENTS.md` of a subfolder, and `@../AGENTS.md` in `.claude/CLAUDE.md` includes the one at the top.
- **The same rule in two folders is sent in both.** With one rule in `packages/pay/AGENTS.md` and in `packages/ship/AGENTS.md`, only the first folder counted, and opening a file in the other sent nothing. In the same way, a rule in the `CLAUDE.md` of one subfolder, in a `.claude/rules/` file with `paths`, or in a rule file of yours for another folder kept it from being sent in every other folder. See [what each agent gets](docs/rules.md#starting-from-an-existing-claudemd).
- **On Windows, rules no longer go missing behind a `CLAUDE.md` that is a link to `AGENTS.md`.** Where git can't make links, it writes a text file with the one line `AGENTS.md`, and Claude Code sees only that line. Tiffin AI took it for a link, so nobody sent the rules. Now it sends them. A real link works as before.
- Rules that differ only in case or symbols, such as `getUser` and `GetUser` or "> 5" and "< 5", are no longer taken for the same rule by the hooks. Only one of them was sent.
- The `paths` of a `.claude/rules/` file in a subfolder are seen from that folder, as Claude Code does.
- After an upgrade, an MCP server that still runs the older version no longer puts the old rules back for the hooks.
- A `CLAUDE.md` that you add to the `.gitignore` at the top of the project later stops going to Codex at the next prompt, not only after the next change to git's index.
- A second, smaller Claude Code plugin, in `extensions/claude-code-skills/`, for Anthropic's plugin directory. It has skills only: set up Tiffin AI, draft checks from the rules you already wrote, and check the current changes. It works with the released `tiffinai` command. See [the docs](docs/agents.md#the-claude-code-plugin).
- **`labs bench` says what a solved task costs.** `bench report` counts every run, failures included: solved, partly solved and failed, cost per solved task, medians, what Tiffin AI added itself, and whether solving fewer tasks can be ruled out. `bench export <folder>` writes the tasks, a CSV, a chart and the transcripts for publishing, without the names and folders of your computer. See [measuring](docs/measuring.md#does-it-hold-up-on-other-repos-benchmark).
- `labs bench run` says what the runs would cost before it asks, from runs you already made with that model. New options: `--max-usd-per-run`, `--max-tokens-per-run`, `--max-spend` (required with `--yes`), `--effort`, `--seed`, `--overhead` and `--redo-failed`. It says what each condition gives the agent, and refuses one in which Tiffin AI has nothing to send or check. Unless you say otherwise it compares `full` with `full+checks` where there are rules to check, and else with `full+map`; before, the second was `tiffin`, which also takes the project's own instructions away.
- The benchmark has Flask, Express and FastAPI, a condition `cut` that only shortens the instructions, seven tasks asked in our own words after their issue instead of the commit's message, and checks each task three times for flaky tests. `bench verify --commit` adds a commit you choose. What the next runs measure is in [benchmarks/PROTOCOL.md](benchmarks/PROTOCOL.md).
- **Fairer agent evals** (`labs eval outcome`, `labs bench`). Runs that hit the time limit count, with their cost; they were left out, which made a condition that runs out of time look cheap. A crash of Claude Code no longer counts as finished work. The agent sees an equally clean repository in every condition. "Model turns" was the number of tool calls plus one; the report now shows requests to the model. Settings and account details of the Claude Code session you start an eval from no longer reach its runs, stopping a run stops all it started, and copying a project with many branches and tags takes seconds, not minutes. An eval started with an earlier version can't be resumed.
- **Security:** in an eval, a repository with a top-level `yaml` folder or another module named like one Tiffin AI uses could run its code on your computer, through Tiffin AI's own hooks and MCP server. They no longer load modules from the folder they start in.
- `labs bench report` works again when projects were run with different settings: each is shown on its own.
- Corrected [benchmark results](benchmarks/RESULTS.md): the "read again" figures were about three times too high, and all runs made with `labs bench` so far are listed, also those that show nothing.

## 0.16.0

What the hooks and the MCP server send in a project set up with `tiffinai init` is unchanged.

- **A Claude Code plugin.** `/plugin marketplace add tiffin-ai/tiffinai`, then `/plugin install tiffinai@tiffin-ai`: the hooks and the MCP server that `tiffinai init` writes, in every project of yours with a `.context/` folder. A hook that the project already runs doesn't run twice, other projects get nothing, and without the `tiffinai` command the hooks do nothing and show no error. See [the docs](docs/agents.md#the-claude-code-plugin).
- `tiffinai doctor` says when the plugin runs the Claude Code hooks and the MCP server.

## 0.15.2

What the hooks and the MCP server send is unchanged. This release corrects what the README, the docs and the packages on PyPI say.

- The README and the docs suggested that every rule is checked before Claude Code stops. Only the rules about the whole change (`change` rules) are. Lines it writes through shell commands are caught by `tiffinai check` and on pull requests.
- The descriptions on PyPI said that every agent edit is checked. That goes for Claude Code's editing tools; in Codex, you see the findings at the end of each turn.
- The examples for the GitHub Action pinned v0.12.0, which passes a file it can't read, such as a UTF-16 one. They now pin this version. If you copied one, change the version in your workflow.
- `tiffinai uninstall` ends with how to remove the program under either name. uv knows it only by the name you installed it by, `tiffinai` or `tiffinboxai`, and `uv tool list` shows it. The same goes for `uv tool upgrade`.
- "What stays on your computer" names `labs launch`, `labs session` and the VS Code extension's Agent Session: they start a coding agent, which sends your request to its provider.
- Every link in the README works from PyPI too.
- The README says what Tiffin AI runs on. The install check of the published package now runs on macOS too.

## 0.15.1

What the hooks, `tiffinai check` and the MCP server do is unchanged. This release is about finding and starting Tiffin AI.

- `tiffinboxai` runs the same command as `tiffinai`. Before, `uvx tiffinboxai` and `tiffinboxai --help` failed, though that is the name of the package.
- The MCP server is described in `server.json`, and each release publishes it to the [MCP Registry](https://registry.modelcontextprotocol.io) as `io.github.tiffin-ai/tiffinai`.
- The `tiffinai` package on PyPI says what Tiffin AI does today. It still described version 0.5.0.

## 0.15.0

What the hooks and the MCP server send is unchanged.

- **VS Code extension 0.4.0.** It now covers the whole loop: a preview of what setup adds, a form for rules with a test and a replay, a playground, templates, a Findings view, Check Changes without a terminal, quick fixes, project health, insights, and several folders in one window. A check that didn't run, or ran in part, no longer looks like a clean one. See its [changelog](extensions/vscode/CHANGELOG.md).
- A `grep` rule can define a fix: `fix: {find: "datetime.now(", replace: "clock.now("}`, two literal texts. An editor offers it only where the text is on the flagged line exactly once and the rule no longer flags the line afterwards. Nothing applies it by itself, and it adds no imports. A fix that can't work is a `tiffinai build` warning and the check still runs; older versions ignore it. See [docs/rules.md](docs/rules.md).
- `tiffinai check --format json` says what came of the check in one word (`outcome`; only `passed` is a success), whether it was `complete`, a `summary`, and what could not be judged and why (`unchecked`). Each finding has its rule's `kind` and `fix`. All earlier keys are unchanged.
- `tiffinai labs engine` speaks protocol 1.1: rules read for a form, new text for a rule or its mode without writing it, replays, which rules are about a file, a check of the whole change, setup previews, templates, a playground, suggestions and insights. It runs a project's commands only when asked and only those you allowed, and nothing in it can allow one. It starts in about 0.2 s instead of 0.7. `$/cancel` stops `session/escalate` too, which also asks before going over your budget. Asking for routing advice no longer creates `.tiffinai/` in a project that was never set up. See [docs/engine.md](docs/engine.md).
- **On Windows, a program in the project is never run in place of the real one.** Windows looks for a program in the current folder before the PATH. So a repository with a `git.exe`, `claude.exe` or `gh.exe` at its top could have it run by any `tiffinai` command, a hook or the VS Code extension. Now only the PATH counts, also for the commands of rules. A rule's command that names a batch file or program at the top of the project, such as `lint.cmd`, still works: you saw that name when you allowed it.
- A file that can't be read as text is no longer taken for one without problems. A UTF-16 file (PowerShell writes them), or one that another program has locked, is reported as not checked.
- `tiffinai check` no longer lets Git refresh its index while it looks, so it can't get in the way of a commit you make at the same moment. Without Git, commands say so instead of "The system cannot find the file specified".
- Files with accents or other non-ASCII letters in their names are matched by a rule's `paths` in warnings, templates and the map, like any other file.
- `tiffinai rule add --paths 'src/**/*.{js,ts}'` keeps the glob whole. Before, it was cut at the comma into two that match no file.

## 0.14.0

What the hooks and the MCP server send is unchanged.

- `tiffinai suggest` turns the rules in your `CLAUDE.md`, `AGENTS.md`, Cursor or Copilot instructions into checks. Your own agent drafts them (ask it: "Run `tiffinai suggest` and follow it"), so it needs no API key. `--drafts FILE` tests every draft and saves nothing: the rule must be in the instructions word for word, the check must catch its own example of a broken line and leave a good one alone, and you see which of the last 200 commits it would have flagged. `--add ID` saves the ones you pick, on trial.
- `tiffinai init`, `check`, `rule list` and `doctor` point to it when the project has instructions and no rule has a check. Before, `init` on a project with a `CLAUDE.md` left nothing checked, and `check` could only say so.
- `tiffinai replay` notices binary files in past commits, such as a new font for a rule that asks for a licence entry. `tiffinai check` already did.
- `tiffinai rule add` refuses a path that starts with `!`. Before, it was saved and left nothing out.

## 0.13.2

The hooks, `tiffinai check` and the MCP server are unchanged.

- Added a public benchmark board for the repository map, with 300 historical-change results across Flask, Express and Chi, the comparison baselines, raw case records and reproducible commands. The board states that this experiment measures file discovery only and does not establish token savings, cost reduction or task completion.
- Added a test of the checks on 1,027 merged pull requests of 16 well-known projects, against rules those projects wrote for coding agents: 7 flagged, 4 of them real and 3 false alarms. It also records that rules drafted by `tiffinai mine` caught none of 2,096 later review comments. The pinned pull requests, rules, findings and scripts are in `benchmarks/results/famous-projects-2026-12-23`.
- `tiffinai labs bench` with `full+checks` or `full+tiffin+checks` now also enforces the suite's "a change needs a test" rule while the agent works, as a `change` rule checked before it stops. Before, only line patterns were enforced, which the agents in the pilot never broke with the project's own instructions.

## 0.13.1

- Routing no longer drops what a task says happens *without* something. 0.13.0 left out every clause after "without", "don't" or "never", taking it for an instruction about what not to touch. So "Fix the bug that lets users view other accounts without authentication" and "…place orders without payment" were standard with no risk, and a cheaper model was recommended. Now only instructions about what not to edit are left out: "don't touch/change/modify…", "without changing…", "leave … as it is". Sensitive work described with "without", "don't" or "never" keeps your selection.
- A secret named in two words ("API key", "access token", "private key") is sensitive.
- `benchmarks/routing/heldout3.jsonl`: 16 tasks written before the fix. 0.13.0 routed 4 of the 10 sensitive ones down; 0.13.1 none. On all 218 tasks: 99.1% acceptable, no sensitive task routed down.
- `labs eval routing` shows "n/a" for abstention when a set has no unclear tasks, instead of 0%.

## 0.13.0

Routing is more accurate and weighs what a model switch costs. All of it is still under `tiffinai labs`. The hooks' default delivery is unchanged.

- `tiffinai labs route` no longer lets history make a task bigger. Before, the map's guesses counted as the task's files: "Fix a typo in README.md" in this repository was "complex" (six predicted files in two folders) and recommended Opus. Now it is "trivial", recommending Haiku. Predicted files are shown, and count only when the task names no files and a guess is in a protected path; then your selection is kept. Files the task names and files the session already edited still count.
- Other routing fixes:
  - What a task says not to do ("…; don't touch the auth code") is left out.
  - A task with several requests is sized by the biggest.
  - A task that names a model ("use Opus to…") keeps your selection.
  - A documentation file named in the task makes it documentation, in any language.
  - Text edits (labels, strings, the copyright year) are trivial, and tidying (unused imports, type hints, logging) is simple.
  - Tasks that say what to do but not to what ("fix it", "resolve the issue", "something is wrong with checkout") keep your selection.
  - More sign-in wording is sensitive: "session token", "JWT", "CSRF", "sign in" written as two words.
  - `--json` shows each dimension separately: intent, scope, implementation, reasoning, risk, ambiguity, context files and verification.
- `tiffinai labs eval routing` scores routing against 202 hand-labelled tasks in `benchmarks/routing/`, including held-out sets and adversarial cases. It reports the acceptable share, over- and underclassification, premium models for small tasks, sensitive tasks routed down, abstention, a confusion matrix and the effect of history. `--in-repo` adds the repository's real map guesses. Against the old code: 74.8% to 99.0% acceptable on all tasks (held-out, scored blind: 75.0% to 95.5% and 90.6%); with Django's history, 52.0% to 94.1%, and premium models for small tasks 48.8% to 0%; no sensitive task routed down (6 before). See benchmarks/routing/RESULTS.md. These are labels, not outcomes: they don't show that a cheaper model finishes the task.
- `tiffinai labs session --auto` moves to a cheaper model only when that is likely to cost less for this request than staying. It counts the conversation the new model must write into its cache, and the way back when the last requests needed the current model. It says why it stays. `benchmarks/switching.py` simulates this at list prices. Following every recommendation cost 30% more than staying when request sizes alternated; weighing never cost more than staying in the simulated sequences.
- VS Code extension 0.2.1:
  - Findings are checked again when a rule file changes.
  - The engine starts again if it stopped (at most once every ten seconds).
  - A folder whose name starts like the project's, such as `shop-old` beside `shop`, is no longer taken as part of it.
  - Findings are cleared when the workspace's first folder changes.
  - Files over 2 MB are left to `tiffinai check`.
- The VS Code extension is on the Visual Studio Marketplace: `tiffin-ai.tiffinai` 0.2.0 is its first release (0.1.0 was a pre-release), published from a `vscode-v*` tag by Trusted Publishing. An even minor version is a release, an odd one a pre-release. The README says how to install it.

## 0.12.0

Most of this release is experimental, under `tiffinai labs`, and can change or go away. The hooks' default delivery is unchanged, byte for byte; they are faster, and the benchmark's Tiffin AI setup is corrected.

- `tiffinai labs launch --agent codex|copilot|opencode` starts each with the model and effort a task needs, with the options its own `--help` lists (checked without signing in: Codex 0.179.0, Copilot CLI 1.0.129, OpenCode 1.19.6). Copilot gets an effort only with a named model, as its `auto` model refuses one. `tiffinai labs routing set model.<agent>.<tier> <model>` names your own models, for accounts whose models Tiffin AI can't know.
- `tiffinai labs session --verify "<check>" --auto-escalate` runs your check after each request, tells the agent's failures from a missing tool, a refused permission, a flaky test or a provider outage, and tries the agent's own failures once more one tier up. Each request's outcome is recorded as counts in the project. A complexity whose recommendation failed half or more of at least 8 checked requests is then recommended one tier higher there; never lower (`labs routing set learning off`). `labs routing set budget-daily` and `budget-monthly` set budgets at API prices for sessions Tiffin AI starts; the session asks before going over (not a hard cap).
- `tiffinai labs bench` and `labs eval outcome` have conditions that change one thing on top of the repository's own instructions: `full+checks` (the suite's rules checked while the agent works, no guidance), `full+minimal`, `full+balanced`, `full+map` and `full+tiffin+checks`.
- An experimental VS Code extension, in `extensions/vscode` (not published): findings on save from the project's rules, a rules view, rules from a selection (on trial, never overwriting), a context inspector, routing advice, launching Claude Code with the right model and an agent session view. It talks to `tiffinai labs engine` and does no checking of its own; it stays off in untrusted folders, takes the `tiffinai` path only from your own settings, and runs commands without a shell.
- `tiffinai labs engine` serves Tiffin AI to an editor over stdin and stdout: JSON-RPC 2.0, one UTF-8 message per line, versioned with a handshake, with rules, validation, checking a file, a context preview, routing, providers, doctor and sessions that stream and can be cancelled. Every answer comes from the same code as the CLI. See `docs/engine.md`.
- `tiffinai labs launch "<task>"` starts Claude Code (or Codex, from its docs) as usual with the model and effort the task needs, after showing the command and asking. `tiffinai labs session` is an experimental Claude Code conversation where each request gets the model it needs, in one conversation (`claude -p --resume`), showing the model Claude Code confirms, the cost so far at API prices and anything refused for want of permission; `/escalate` tries once more one tier up within your ceiling. No permission mode is passed. A model change re-reads the conversation (measured: $0.25 against $0.01 for a two-line one), so it changes only when the tier does.
- Experimental model routing, advice only. `tiffinai labs route "<task>"` says how big a task is likely to be (trivial, simple, standard, complex, critical or unknown, with the signals behind it) and which model tier and effort it needs, within the limits you set with `tiffinai labs routing set` (kept in your home folder: a repository can only add protected paths). Sensitive work (sign-in, payments, deleting data, secrets, production, protected paths) and vague tasks keep your selection. It is worked out locally; no model is asked. `tiffinai labs routing set mode shadow` records each prompt's recommendation as counts (`labs routing report`), and `advisory` also shows it to you; both are off unless you turn them on, and no hook changes the model. `tiffinai labs providers` lists the installed agents and how each takes a model and effort, saying which claims were checked.
- A prompt that only says to go on, such as "keep going", "carry on", "do the above" or "make it better", gets no map. Before, words like "keep" matched real commit subjects and brought a map of guesses.
- `tiffinai settings delivery` sets how much guidance the hooks send by themselves: `legacy` (the default, unchanged), `comprehensive`, `balanced`, `minimal` (rules of priority `must` only) or `enforcement-only` (no guidance; every check still runs). Except in `legacy`, an agent that has had a file's rules gets nothing new when it opens or edits that file again, until those rules change; a helper and a compacted conversation start again. `benchmarks/context_overhead.py --delivery <name>` measures one, and `benchmarks/replay_hooks.py` replays the hook events of saved benchmark runs under each.
- The hooks do less: the stop hook asks git nothing when no rule is about the change as a whole (about 1 s less on Windows), a git worktree remembers its instruction files as a checkout does instead of listing every file on each hook, finding the project doesn't start git at the top of a checkout, and the hooks load fewer modules. Measured with `tiffinai labs profile`; see benchmarks/RESULTS.md.
- `tiffinai labs profile hooks` times the hooks on your project as Claude Code runs them, and shows where the time goes: starting Python, loading Tiffin AI, finding the project, git processes, SQLite statements and each step, with median, p95, fastest and slowest. `tiffinai labs profile startup` lists what the hooks load. Nothing private is in the report, and the runs leave nothing behind. Any hook or command writes its steps to a file when `TIFFINAI_PROFILE` names one.
- `tiffinai labs bench`: the `full+tiffin` condition now starts as `tiffinai init` leaves a repo. The repo's instruction files stay, and automatic import sends only what the agent doesn't already load. Before, they were also copied into `.context/`, so every rule in them went to the agent a second time: on Saleor, 86% of what the hooks sent. The `tiffin` condition, which removes the files, still imports them. The size the prompt hook adds is now estimated for Claude Code, as the hook sends it.

## 0.11.0

- `tiffinai demo` shows the checker at work without a project: in a temporary folder it makes a small repository with two rules, writes a change that calls `datetime.now()` where the project asks for `clock.now()`, runs the same checker as `tiffinai check` (the file, the line, the message and why), fixes it and checks again; then the same for a model change without its migration. It needs Git, and no agent, model, network or setup; it says that the edits are written by the demo, not by an agent. Your settings and Git configuration are not used, and the folder is removed afterwards (`--keep` keeps it). Exit 0 when every step came out as expected.
- `tiffinai rule add` writes a rule from answers: a literal such as `datetime.now()` (escaped, and matched as a whole name), a regular expression, a file that must change too, or guidance. In a terminal it asks; in a script it takes options (`--literal`, `--pattern`, `--paths`, `--require`, `--instead`, `--message`, `--why`, `--owner`, `--review-by`, `--block`, `--dry-run`, `--yes`, `--replay`) and never waits for input; `--yes` asks nothing in a terminal too. It shows the file first, validates it as `tiffinai build` does, refuses an id another rule has and never overwrites a file, starts new checks on trial, and replays the rule on your history after saving.
- `tiffinai rule add <template>` starts from one of nine templates, the most asked-for rules of the tiffinai.dev rule library: `use-clock`, `no-breakpoints`, `no-focused-tests`, `no-console-log`, `no-print`, `new-field-needs-migration`, `prisma-schema-needs-migration`, `new-code-needs-test` and `changelog-entry`. `tiffinai rule list --templates` lists them, with `--json` for their example changes and limits.
- `tiffinai rule list` lists the project's rules: what each checks, whether it blocks or is on trial, its paths and owner, and broken files. With none, it says what to try.
- `tiffinai init --dry-run` lists the files `init` would create or change, and changes nothing. `init` ends by saying how to take it out again.
- `tiffinai uninstall` takes out Tiffin AI's hooks and MCP servers, and only those: other hooks and servers, and entries changed by hand, stay. Rules stay; `--index` also deletes `.tiffinai/`. `--dry-run` shows what it would do. It doesn't remove the program.
- When no rule has a check, `tiffinai check` suggests `tiffinai demo` and `tiffinai rule add`, and `init` suggests `tiffinai rule add` instead of copying an example file.
- A short guide, `docs/first-run.md`: try it, set up a project, write a first check, each agent, CI, mining, rolling a rule out, taking it out, and what it can't do.
- The README says what happens automatically after `init` and what you run yourself, what stays on your computer, and what each integration does, agent by agent. Replay is described as optional.

## 0.10.0

- Rules can name an `owner` and a `review_by` date (`YYYY-MM-DD`) in their frontmatter: who answers for the rule, and when someone should look at it again. Both are optional. `tiffinai build` warns about an empty owner, an unquoted `owner: @ana` (YAML needs the quotes) or a date that isn't real, and ignores that field: the rule and its check still work. `tiffinai doctor` lists them as something to fix.
- `tiffinai check` shows the owner next to each finding, `(owner: @ana)`, in its text and on the GitHub Action's summary page. `--format json` has `owner` in each violation, `null` when the rule has none.
- `tiffinai doctor` lists the rules whose `review_by` date has passed, with their owners, and counts them as something to fix (exit 1). `--format json` lists them under the "Review overdue" item's `rules`. A passed date blocks nothing and doesn't change what `check` finds or its exit code.
- Dates in rule frontmatter are read as the text they were written as. The index is built again once after the upgrade.

## 0.9.1

- The docs say what `tiffinai mine` finds and what to do with it: the rules guide shows its output on made-up comments, compares findings about code with themes in prose, and turns the end-of-file newline theme into a `script` rule and another theme into guidance for agents. The README's "Turn a review comment into a rule" starts with `tiffinai mine`. No code changes.

## 0.9.0

- No changes from 0.8.1: the same code under a new version number.

## 0.8.1

- The `core.md` starter file that `init` writes is no longer sent to agents until you fill it in. Its "Stack: (fill in, e.g. Python 3.12 + FastAPI + PostgreSQL)" went with every first prompt, and could point an agent at the wrong stack. `init` and `doctor` say when `core.md` is still the starter file. The index is built again once after the upgrade.
- `init` and `doctor` count as guidance only what an agent is sent. Sections of `CLAUDE.md` or `AGENTS.md` that every agent already reads by itself are listed apart, as "already read by agents": counting them made a long `AGENTS.md` look like a lot of guidance from Tiffin AI.
- `tiffinai mine` finds review comments that keep coming back in other words and name no code, such as "missing newline at end of file" and "add a newline at EOF". Comments that share two words or more, stop words left out, in 2 pull requests or more are shown as themes: the shared words, the pull requests, the reviewers' first lines, the files, and what kind of rule might fit (a `lint` or `script` command, `.gitignore`, a `change` rule, or guidance in `.context/`). Themes get no pattern and `--write` saves nothing for them. `--json` lists them under `themes`. Findings about code are unchanged.
- When `tiffinai mine` finds nothing, it says how many comments it read and what to try next, such as `--everyone`, `--limit`, or writing the first rule by hand, instead of only suggesting `--limit`.

## 0.8.0

- Claude Code is asked to fix only its own work. The `Stop` hook keeps Claude working only for what files it edited in this turn left out: if you changed a model yourself and asked Claude for a CSS fix, you are shown the missing migration, and Claude is not asked to touch your model. Earlier turns' work, and files changed through shell commands, are shown to you the same way. The edit hook blocks only on lines the edit wrote; a problem elsewhere in the file, such as in your unsaved work, is shown but blocks nothing. `tiffinai check` and the GitHub Action still check the whole contribution.
- A hook that a newer version added does nothing in this and later versions, instead of exiting with an error that Claude Code treats as blocking. Teammates on 0.8.0 or later can stay on their version when someone commits a newer hook.
- `tiffinai init` ends with a summary: which agents are set up, and what the rules amount to, guidance for agents apart from checks, blocking or on trial, with rules waiting for your approval, drafts and broken files. With no checks yet, it says so: agents get your instructions, but nothing is checked. It suggests one next step, such as `tiffinai mine` in a GitHub project. It no longer prints "indexed N rules", which counted guidance as if it were checks.
- `tiffinai doctor` says whether Tiffin AI is set up right in this project: its version, the hooks and MCP servers in the project's settings (missing, from an older version, or there twice), whether agents can find `tiffinai`, the index, and the rules as `init` counts them. It changes nothing, runs no rule's command and asks no server. `--format json`; exit 1 when something needs fixing.
- `tiffinai check --fail-if-unchecked` exits 2 when there are no rules, or the rules about the changed files could not run, and lets a change that no rule is about pass.
- The GitHub Action's `fail-if-empty` takes `"unchecked"`, now its default. A pull request that no rule is about, such as a README edit, passes, and its summary still says nothing was checked. **To keep the old behaviour, set `fail-if-empty: "true"`.**
- The README's opening says plainly that in Codex, you see the findings at the end of each turn; the agent itself is not told.

## 0.7.0

- `change` rules check what a change leaves out: when a rule's `paths` change, a file in `require` must change too ("a model field needs a migration", "a new API function needs a release note"). An optional `pattern` limits it to new lines that match. They run in `tiffinai check`, the GitHub Action and at the end of a Claude Code or Codex turn, and `tiffinai replay` replays them. The Claude Code edit hook leaves them for the whole change, and a check of named files says it could not judge them. `tiffinai build` warns when `require` matches no files.
- Claude Code gets a `Stop` hook: before Claude stops, the work so far is checked as one change against the `change` rules, and Claude keeps working to put right what is missing. Each finding is said once in a session. Run `tiffinai init` again to add it.

### Upgrading from 0.6

- **Upgrade everyone before you commit the new hook.** `tiffinai init` adds `tiffinai hook stop` to `.claude/settings.json`. Tiffin AI 0.6 and older don't have it, so teammates on an older version would see an error each time Claude stops.

## 0.6.0

- `tiffinai mine` finds the review comments that keep coming back and drafts a rule for each, with its evidence: how many comments in which pull requests, the reviewers' own words, a pattern from the code they were left on, and what that pattern would have flagged in past commits. It reads GitHub through the GitHub CLI (`gh`), or a file saved from its API with `--from`. It keeps reviewers' first comments, not replies or bots, and calls no model. `--write` saves drafts as `.context/rules/_<id>.md`, in trial mode, which are not loaded until you rename them.
- `pip install tiffinai` installs Tiffin AI too: the `tiffinai` name on PyPI now installs `tiffinboxai`.
- The license names its copyright holder, and the wheels include a `NOTICE` file.
- The README leads with what happens inside the agent's loop, compares Tiffin AI with `CLAUDE.md` and linters, and covers features it left out before.

## 0.5.0

- The default `tiffinai --help` shows only the core: `init`, `check`, `replay`, `approve`, `build`, `export`, `import`, `map`, `rework`, `settings` and `version`. The experimental measuring commands (`report`, `savings`, `overhead`, `dashboard`, `eval`, `bench`) moved under `tiffinai labs`.
- `tiffinai --version` prints the version, like `tiffinai version`.
- `check --format json` includes the rule's `why` for each violation (`null` if the rule has none).
- `check --fail-if-empty` exits 2 when nothing was checked. A run with no changes at all still passes. The GitHub Action has a matching `fail-if-empty` input, on by default.
- The README explains the Windows "file in use" failure when upgrading while Claude Code or Codex is open.
- Tests: `pytest -m "not slow"` runs a quick subset in under 2 minutes.

### Upgrading from 0.4

- **`tiffinai labs`.** Use `tiffinai labs savings`, `tiffinai labs report` and so on. The old names still work, hidden from `--help`, and print a note to stderr. They will be removed in a later release, so update scripts now.
- **`fail-if-empty` is on by default in the Action.** A run where nothing was checked, for example because no rule is about the changed files, now fails with exit 2 instead of passing. Set `fail-if-empty: "false"` to keep the old behaviour, which you will want for the pull request that adds your first rules. `trial: "true"` still never fails. The command-line flag is off by default.
- On Windows, close Claude Code and Codex before `uv tool upgrade tiffinboxai`.

## 0.4.3

- One `tiffinai init` sets up Claude Code and Codex: hooks and MCP for both, without replacing other settings.
- Hooks and MCP read the project's instruction files themselves, such as `CLAUDE.md`, `AGENTS.md` and Cursor rules, and follow their changes. Each agent gets only what it doesn't read by itself. Files imported by hand stay as they are. `--no-auto-import` turns it off.
- A `.claude/rules/` file without `paths` is imported as a rule for every task, as Claude Code reads it.
- At the end of a Codex turn, Tiffin AI shows you what the project's rules found, once until it changes.

## 0.4.2

- Documented how to turn recurring review comments into rules, replay them against Git history and roll them out in trial mode.
- Added contributor and security guides, issue forms and a pull request template.
- Added Windows and Linux clean-install checks for the published package.

## 0.4.1

- Hooks and MCP refresh checked-out rules automatically, including on first use in a fresh clone. The starting map reads new Git history when needed.
- Agents can receive edited or restored rules again. Hook delivery is recorded after the output is written and flushed.
- Broken or unsafe rules are reported and excluded from checking. Imports track changes in their source files and can be refreshed explicitly.

## 0.4.0

- Added contribution checks for newly added lines, historical replay for pattern rules, trial mode and pull request annotations.
- Added approval for project commands and local rework reporting for Claude Code edits.
- Made the starting map opt-in for automatic prompt delivery.

For projects upgrading from 0.3, `check` now defaults to the project's default branch and checks added lines. Use `--base HEAD` to compare against your last commit or `--all` to check whole files. Run `tiffinai init` again to update Claude Code hooks and use `tiffinai settings map on` to restore automatic map delivery.

See [tagged versions](https://github.com/tiffin-ai/tiffinai/tags) for earlier history.
