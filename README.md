# Tiffin AI

**Your project's rules, checked on every agent edit.**

[![PyPI](https://img.shields.io/pypi/v/tiffinboxai?label=PyPI)](https://pypi.org/project/tiffinboxai/)
[![CI](https://github.com/tiffin-ai/tiffinai/actions/workflows/ci.yml/badge.svg)](https://github.com/tiffin-ai/tiffinai/actions/workflows/ci.yml)
[![License](https://img.shields.io/badge/license-Apache--2.0-blue)](https://github.com/tiffin-ai/tiffinai/blob/master/LICENSE)
[![M8ven Score](https://m8ven.ai/badge/mcp/tiffin-ai-tiffinai-c4nvva?v=0f108b9336813ab3d034c3078733ea85)](https://m8ven.ai/mcp/tiffin-ai-tiffinai-c4nvva?s=readme)

<!-- mcp-name: io.github.tiffin-ai/tiffinai -->

Write a rule once, in one Markdown file in your Git repository. Tiffin AI checks the lines a change adds and says what to change and why. Claude Code sees the finding right after an edit it makes with its editing tools, and can fix it before you review. Before it stops, only the rules about the whole change are checked, such as "a new model field needs a migration". In Codex, you see the findings at the end of each turn. The same check runs before you push and on pull requests.

The checker uses patterns and commands you approve. It runs without a model, API key or Tiffin AI account.

**Tested on real code:** on 1,027 merged pull requests of 16 well-known projects, against rules those projects wrote for coding agents, it flagged 7: 4 real breaks and 3 false alarms. [What that shows, and what it doesn't](#benchmarks).

**Try it without touching a project:** `uv tool install tiffinai`, then `tiffinai demo`. It builds a throwaway repository in a temporary folder, makes a change that breaks a rule, runs the real checker on it, fixes it and checks again, in a few seconds. It needs Git, and no agent, model, network or setup.

**See it working:** the [example project](https://github.com/tiffin-ai/tiffinai-example) turns one convention, *use `clock.now()`, not `datetime.now()`*, into a rule. Its [demo pull request](https://github.com/tiffin-ai/tiffinai-example/pull/1) repeats the mistake, and the check flags the exact line.

**Website:** [tiffinai.dev](https://tiffinai.dev) has the docs, every command, answered questions, and a playground where you can try a rule on a change in your browser.

## Inside the agent's loop

A `CLAUDE.md` tells an agent your rules and hopes it follows them. In Claude Code, Tiffin AI also checks each edit as it is made. When Claude writes a line that breaks a rule, this comes straight back to the agent:

```text
Tiffin AI found rule violations in your last edit. Fix them before continuing:
- app/billing/refunds.py:5: [use-clock] Use clock.now() from app/clock.py.
```

The agent can put it right in the same turn, before you see the diff. Only what Claude wrote counts: a problem in your own unfinished work is shown to you, and Claude is not asked to change it.

Some rules can't be judged after one edit: "a new model field needs a migration" only makes sense once the agent is done. So before Claude Code stops, Tiffin AI checks these rules, and only these, on the work so far as one change, and Claude keeps working if its own edits left something out:

```text
Tiffin AI checked your work so far as one change. The project's rules ask for more before you finish:
- app/models/user.py:3: [model-needs-migration] Changed a model? Add a migration in app/migrations/.
  Why: A model change without a migration breaks the next deploy.
```

[`tiffinai rework`](#coding-agents) counts how often agents break your rules and how often they fix it themselves. In Codex, you see the findings at the end of each turn, edits made through shell commands included. In Claude Code, the check after each edit doesn't see lines written through shell commands: `tiffinai check` catches them, and so does the check on pull requests.

In Claude Code, rules reach the agent when they matter, not all at once:

- **Just in time.** The rules for a file arrive when the agent opens or edits it, up to about 1,500 tokens per file, and only once. A rule is sent again only when its text changes.
- **After compaction.** Rules are sent again when next needed, so a long session doesn't lose them.
- **In helpers.** Subagents start without what hooks added to your conversation. Tiffin AI sends them your `core.md` once, and the rules for the files they open. Explore and Plan helpers stay lean and get only the rules for their files.

## Why not just CLAUDE.md, or a linter?

| | `CLAUDE.md` / `AGENTS.md` | Linter | Tiffin AI |
| --- | --- | --- | --- |
| Checks the agent's work | No | Only if you run it | In Claude Code after each edit, and before it stops for rules about the whole change; in Codex at the end of each turn |
| Blocks a pull request | No | Yes | Yes, or reports only in trial mode |
| What the agent reads | The whole file, every session | Nothing | A short `core.md`, then the rules for the files it touches |
| Existing code | Not checked | Flagged, unless you keep a baseline | Not flagged: only new lines, and moved lines don't count |
| Rules for your project | Prose | Plugins or config per tool | One Markdown file per rule, with the reason |
| What a change leaves out | Not checked | Not checked | "Changed a model, so add a migration" |

Keep your linter for syntax, types and data flow. Tiffin AI is for the project-specific comments a linter doesn't know about, and it can run your linter as one of its rules.

## What you get

- **Write a rule without learning the format.** `tiffinai rule add` asks what to stop, where, what to use instead and why, then writes the rule file, checks it like `tiffinai build` does, and replays it on your history. It starts on trial. `tiffinai rule add use-clock` starts from one of nine templates; `tiffinai rule list --templates` lists them.
- **Start from the rules you already wrote.** Ask your agent: "Run `tiffinai suggest` and follow it." It reads your `CLAUDE.md` or `AGENTS.md` and drafts a check for each rule that a check can decide. Tiffin AI tests every draft on its own examples and on your last 200 commits, and you pick which to keep. Expect a few: most rules need judgment, and stay guidance.
- **Rules that live in your repo.** One Markdown file per rule in `.context/rules/`: a regular expression, a command to run, or a file that must change too ("a new model field needs a migration"), with the message to show and *why* it matters. Reviewed and versioned like code.
- **Safe to adopt on day one.**
  - **Replay before you enforce.** `tiffinai replay` runs a rule over recent commits (200 by default) and shows where it would have fired, so you can look for false positives before anyone is blocked. It is optional: nothing requires a replay before a rule blocks. It only shows what the pattern matched in the past; you judge whether those were mistakes.
  - **Only new lines count.** Existing code isn't flagged, only what a change adds. Moving a block or reindenting it doesn't count as new.
  - **Trial mode.** Start a rule with `mode: trial` to report without blocking, then switch it on when you trust it.
- **One check everywhere.**
  - Locally: run `tiffinai check` before you push. `init` installs no Git hook, so this is a command you run (or put in your own pre-push hook).
  - On pull requests: a GitHub Action that annotates the changed line.
  - In coding agents: Claude Code hooks show the agent the rules for the files it works on, its mistakes right after it makes them, and what the whole change still lacks before it stops. Codex gets the rules with each prompt and shows you its findings each turn.
- **Rules a pull request can't weaken.** The Action checks a pull request against the base branch's rules, not the ones it brings. `tiffinai init --codeowner @you` makes you the code owner of `.context/`; with code owner review required on your default branch, no rule changes without your approval.
- **Works with your existing agent instructions.** `tiffinai init` reads `CLAUDE.md`, `AGENTS.md` and Cursor rules, and gives each agent only what it doesn't already read. `tiffinai import` splits them into rule drafts you can review.
- **Look for leads in your review comments.** `tiffinai mine` reads your pull requests' review comments and finds the ones that keep coming back, with the evidence: which pull requests, the reviewers' own words, and the files. When the comments name code, such as "use `clock.now()`, not `datetime.now()`", it drafts a rule and replays its pattern on your history. When they say the same thing in other words, such as "missing newline at end of file", it shows them as a theme and says what kind of rule might fit, without making up a pattern. No model is called. Treat what it finds as leads: in [our test on six large projects](https://github.com/tiffin-ai/tiffinai/blob/master/benchmarks/results/famous-projects-2026-12-23/README.md), its drafts caught none of the later comments. See [finding rules in your review comments](https://github.com/tiffin-ai/tiffinai/blob/master/docs/rules.md#finding-rules-in-your-review-comments).
- **Plays well with other tools.** A rule can run your linter or any script; its findings on lines the change didn't touch are shown but don't block. `tiffinai export` writes rules in Claude, Cursor and `AGENTS.md` formats, so they work without Tiffin AI too.
- **Safe by default.** Commands that rules run need each person's approval, stored outside the repository. `tiffinai build` scans rule files for secrets and prompt injection, and warns about paths that match no files. A broken rule is reported, never silently skipped. Checks call no model and no server. See [what stays on your computer](#what-stays-on-your-computer).
- **Made for scripts and CI.** Clear exit codes, `--format json` (with each rule's reason) and `--format github`, and `--fail-if-empty` when "nothing was checked" should fail.
- **See what agents get wrong.** `tiffinai rework` counts how often agents break your rules and whether they fix it in the same request.
- **Experiments in `tiffinai labs`.** Token and cost reports, a local dashboard, and an eval harness that replays real changes with and without Tiffin AI.

## Benchmarks

**The checks.** We ran 21 rules that 16 well-known projects wrote for coding agents on 1,027 of their merged pull requests. Tiffin AI flagged 7, 4 of them real, where a plain text search matches 20. These projects rarely break these rules, so this shows that the checks are quiet on real code, not that they catch much, and it doesn't show that agents do better work with them. The [rules, pull requests, findings and scripts](https://github.com/tiffin-ai/tiffinai/blob/master/benchmarks/results/famous-projects-2026-12-23/README.md) are there to run again.

**The map.** The [public benchmark board](https://github.com/tiffin-ai/tiffinai/blob/master/benchmarks/BOARD.md) records reproducible results and their limits. In the initial field test, Tiffin AI's repository map put at least one relevant file in its first eight suggestions for 260 of 300 historical changes across Flask, Express and Chi. The [full methodology and raw results](https://github.com/tiffin-ai/tiffinai/blob/master/benchmarks/BOARD.md) include the misses and the comparison baselines. This measures file discovery only. It does not claim token savings, cost reduction or better task completion. The results are also [on the website](https://tiffinai.dev/benchmarks).

## Install

Tiffin AI needs Python 3.10 or later and Git, and runs on Linux, Windows and macOS. The full tests run on Linux, with an install check on all three.

```bash
uv tool install tiffinai
tiffinai --version
```

The command is **tiffinai**. On PyPI the project is published as [**tiffinboxai**](https://pypi.org/project/tiffinboxai/), and [**tiffinai**](https://pypi.org/project/tiffinai/) installs it, so either name works. To pin a version, use `uv tool install tiffinboxai==0.16.0`. With pipx, use `pipx install tiffinboxai`, so `pipx upgrade` updates it. For a one-off check, `uvx tiffinai check`. From 0.15.1, `tiffinboxai` runs the same command, so `uvx tiffinboxai check` works too. Tiffin AI has nothing to do with TIFIN, a finance company, or with food delivery: [what each name is](https://tiffinai.dev/about).

**As a Claude Code plugin.** With the command installed, run `/plugin marketplace add tiffin-ai/tiffinai` and `/plugin install tiffinai@tiffin-ai` in Claude Code. The hooks and the MCP server then work in every project of yours that has a `.context/` folder, without `tiffinai init` adding them to each. In other projects they send and check nothing. [More about the plugin](https://github.com/tiffin-ai/tiffinai/blob/master/docs/agents.md#the-claude-code-plugin).

**Upgrading.** Run `uv tool upgrade` with the name you installed it by, `tiffinai` or `tiffinboxai`: the other one fails. `uv tool list` shows it. On Windows, close Claude Code and Codex first. While an agent is open, its hooks or MCP server keep `tiffinai.exe` in use, and the upgrade fails with "file in use" or "access denied". Close them, upgrade, then open the agent again.

## Quick start

New here? [Your first ten minutes](https://github.com/tiffin-ai/tiffinai/blob/master/docs/first-run.md) walks through trying it, a first rule, each agent, CI, mining and taking it out.

```bash
tiffinai demo                        # see it work on a throwaway project; nothing of yours changes
cd your-project
tiffinai init --dry-run              # which files init would create or change
tiffinai init                        # set up rules, Claude Code and Codex; says what is checked
tiffinai suggest                     # for your agent: it drafts checks from your CLAUDE.md or AGENTS.md
tiffinai rule add                    # or write a rule yourself, step by step
tiffinai check                       # check what your branch adds
tiffinai doctor                      # later: is everything still set up right?
```

`tiffinai rule add` asks its questions only in a terminal. In a script, give the answers as options; it never waits for input:

```bash
tiffinai rule add --literal 'datetime.now()' --instead 'clock.now()' --paths 'app/**/*.py' \
  --why 'Tests freeze the clock.' --owner '@ana' --dry-run
```

Then add the [GitHub Action](#check-pull-requests) so pull requests are checked too. No GitHub access is needed for any of the steps above; only `tiffinai mine` reads GitHub.

### What happens automatically

| | After `tiffinai init` |
| --- | --- |
| Claude Code | Automatic, once you approve the project's hooks and MCP server: rules for the files it opens, a check after each edit, and before it stops a check of the rules about the whole change (`change` rules) |
| Codex | Automatic, once you review the hooks with `/hooks`: rules with each prompt, findings shown to you at the end of each turn |
| Your own commits and pushes | Manual: run `tiffinai check`. No Git hook is installed |
| Pull requests | Only after you add the [GitHub Action](#check-pull-requests) or run `tiffinai check` in your CI |
| Review comment mining | Manual: `tiffinai mine` |

### Removing it

```bash
tiffinai uninstall --dry-run         # what it would take out
tiffinai uninstall                   # take out Tiffin AI's hooks and MCP servers; --index also deletes .tiffinai/
uv tool uninstall tiffinai           # then remove the program (use the name you installed it by)
```

`uninstall` takes out only the hook commands and MCP server entries that `init` wrote, and leaves other hooks, other servers and anything changed by hand. Your rules in `.context/` stay; delete the folder yourself if you want them gone. It is safe to run again. If you installed the program as `tiffinboxai`, remove it with `uv tool uninstall tiffinboxai`; `uv tool list` shows the name. Commands you allowed are kept in your home folder until `tiffinai approve --revoke`.

## Check your contribution

Run this in a clone that already has project rules:

```bash
tiffinai check
```

By default it compares with the project's default branch and checks the lines your work adds, including uncommitted changes. In a fork it prefers the remote named `upstream` over `origin`. For a local-only repository, pass a base explicitly, for example `tiffinai check --base HEAD` for uncommitted changes. Pass paths to narrow the check or `--all` to check entire files. The check itself leaves the repository untouched.

Exit status is 0 when there is nothing to fix, 1 for a blocking finding and 2 when the check cannot run. Read the summary to see what actually ran. “Nothing was checked” can also exit 0; add `--fail-if-empty` to make it exit 2 instead.

Useful options:

| Option | What it does |
| --- | --- |
| `--trial` | Report problems, but always succeed |
| `--format json` | Machine-readable result: the `outcome` in one word (only `passed` is a pass), each finding with file, line, message, the rule's `why`, its `owner` and its `fix` if it has one, and what was not checked |
| `--format github` | Annotations for GitHub Actions |
| `--rules-from base` | Use the rules from the base branch, as pull requests do |
| `--fail-if-empty` | Exit 2 when no rule applied to the change |
| `--fail-if-unchecked` | Exit 2 when there are no rules, or the rules about the change could not run; a change no rule is about passes |

## In VS Code

[Tiffin AI for VS Code](https://marketplace.visualstudio.com/items?itemName=tiffin-ai.tiffinai) runs the same checks as you save, and needs no coding agent. Search for Tiffin AI in the Extensions view, or run `code --install-extension tiffin-ai.tiffinai`.

- **Findings** in the editor and the Problems panel, with what to do, why the rule exists, and a quick fix where the rule defines one.
- **Check Changes** looks at everything your branch adds, as `tiffinai check` does, and says what was not checked.
- **Rules without YAML**: from a selection, a form or a template, tested on an example and on your past commits before you save them.
- **Set Up This Project** shows every file before anything changes, and a playground tries a rule without touching the project.

It runs the `tiffinai` on your computer and sends nothing anywhere by itself. If you use its Agent Session, your requests go to Claude Code, and from there to Anthropic. It does no checking of its own, so it can't disagree with `tiffinai check`. See [its README](https://github.com/tiffin-ai/tiffinai/blob/master/extensions/vscode/README.md).

## Turn a review comment into a rule

**The quickest way:** `tiffinai rule add`. It asks what to stop (a call such as `datetime.now()`, or a regular expression), where, what to use instead, and why; or which file must change too, such as a migration. It shows the rule file before saving it, refuses to overwrite one, and starts it on trial. The rest of this section is what it writes for you.

**Looking for leads?** Ask your pull requests. `tiffinai mine` reads their review comments and shows the ones that keep coming back. Here it is on made-up comments, shortened:

```text
$ tiffinai mine
Read 11 review comments from acme/app: 10 by maintainers, 3 about code on the line they were left on.

1. datetime.now(): 3 comments in 3 pull requests, 2026-03-01 to 2026-05-09 (#19, #15, #12)
   Reviewers said: "Please use clock.now() here."
   Pattern: (?<![\w.])datetime\.now\(   Paths: app/billing/**/*.py
   Replay: would have flagged 3 of the last 5 commits; 3 lines match today.

Came back in other words. These name no code, so no pattern was drafted:

1. newline end file: 4 comments in 3 pull requests, 2026-06-02 to 2026-07-08 (#47, #44, #41)
   Reviewers said: "No newline at EOF here."; "Same, newline at end of file"; ...
   Might fit: a `lint` or `script` rule: a command such as your formatter or linter, or a small script, ...
```

`tiffinai mine --write` saves each finding about code as a draft rule, which isn't used until you rename it. For a theme, write the rule yourself: the [rules guide](https://github.com/tiffin-ai/tiffinai/blob/master/docs/rules.md#from-a-theme-to-a-rule) turns the newline theme above into a check. See [finding rules in your review comments](https://github.com/tiffin-ai/tiffinai/blob/master/docs/rules.md#finding-rules-in-your-review-comments) for what counts.

To write a rule by hand, suppose your project asks contributors to use `format_label()` instead of `legacy_label()` for new labels. Replay the proposed pattern against recent commits to see where it would have fired:

```bash
tiffinai replay --pattern '(?<!def )legacy_label\(' --paths 'app/**'
```

Inspect the matched lines for false positives. Replay defaults to 200 non-merge commits and supports pattern and `change` rules. It reads Git history without running project commands.

Save the rule as `.context/rules/use-format-label.md`:

```markdown
---
id: use-format-label
description: Use format_label() for new labels
paths: ["app/**"]
why: format_label() keeps labels consistent across screens.
enforce:
  kind: grep
  pattern: '(?<!def )legacy_label\('
  message: Use format_label() for new labels.
  mode: trial
---
Call `format_label()` when adding a label. Keep `legacy_label()` for existing callers.
```

Run `tiffinai build` to validate the rule and `tiffinai replay use-format-label` to replay it by ID. Add a `legacy_label()` call under `app/`, then run `tiffinai check --base HEAD` to see the file, line, message and reason. Use `--base HEAD` here before committing the test call.

**Give each rule an owner.** Replay shows how often a rule fires, but someone still has to judge whether it is right, and one stale check teaches people to ignore the rest. Two optional fields say who that is and when to look again:

```markdown
owner: "@ana"          # a person or a team; quote a name that starts with @
review_by: 2027-06-30  # YYYY-MM-DD
```

`tiffinai check` puts the owner next to each finding, so the author knows who to ask. `tiffinai doctor` lists the rules whose `review_by` has passed, with their owners. A passed date is a reminder: it blocks nothing and doesn't change what `check` finds or how it exits.

**Trial mode** reports matches without blocking. Remove `mode: trial` when the findings are ready to enforce. To try all rules together, use `tiffinai check --trial` or set `trial: "true"` in the Action. See [rule syntax and examples](https://github.com/tiffin-ai/tiffinai/blob/master/docs/rules.md).

**When the comment is about what's missing,** such as "this needs a migration" or "add a release note", use a `change` rule. When files in its `paths` change, a file in `require` must change too:

```markdown
---
id: new-field-needs-migration
paths: ["app/**/models.py"]
why: A field without a migration breaks the next deploy.
enforce:
  kind: change
  require: ["app/**/migrations/**"]
  pattern: 'models\.\w+(Field|Key)\('
  message: Added a model field? Add its migration.
---
Add the migration in the same pull request as the field.
```

`pattern` is optional: without it, any change to those files counts. Replay works for these too, one past commit at a time. See [rules about the whole change](https://github.com/tiffin-ai/tiffinai/blob/master/docs/rules.md#rules-about-the-whole-change).

Besides `grep` and `change`, a rule's check can be `lint` or `script`: a command such as your linter. Its findings on lines the change didn't touch are shown but don't block; see [rule files](https://github.com/tiffin-ai/tiffinai/blob/master/docs/rules.md#checks) for the details.

## Check pull requests

```yaml
name: Project rules
on:
  pull_request:
permissions:
  contents: read
jobs:
  rules:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v7
        with:
          fetch-depth: 0
          persist-credentials: false
      - uses: tiffin-ai/tiffinai@v0.16.0
        with:
          trial: "true"
```

The Action annotates changed lines. By default it uses rules from the base branch, the branch the pull request goes to. A pull request can still change the workflow file, so review changes to `.github/`. Rules introduced by a pull request begin applying to later pull requests once merged. See the [Action guide](https://github.com/tiffin-ai/tiffinai/blob/master/docs/github-action.md).

| Input | Default | |
| --- | --- | --- |
| `trial` | `"false"` | `"true"`: report problems, but never fail the check |
| `fail-if-empty` | `"unchecked"` | Fail when there are no rules, or the rules about the changed files could not run. A pull request no rule is about, such as a README edit, passes. `"true"` fails that too; `"false"` for the pull request that adds your first rules |
| `allow-commands` | `"false"` | Let `lint` and `script` rules run their commands |
| `base` | the pull request's base | Branch or commit to compare with |
| `rules-from` | `base` | Whose rules: `base` (ones the pull request can't change), `here`, or a branch |

## Commands that rules run

Pattern checks read files. `lint` and `script` checks run commands supplied by the project. Locally, review them using `tiffinai approve` or the prompt from `tiffinai check`. Approvals live outside the repository. In a noninteractive session unapproved commands are reported as skipped. In GitHub Actions commands require `allow-commands: "true"` in the workflow. Review both the command and the code it invokes before approving it.

## Coding agents

Run `tiffinai init` once in the project. It sets up Claude Code and Codex, indexes existing instruction files and enables automatic refresh. Review and commit the generated project configuration so collaborators can use it in their clones. Each developer needs `tiffinai` on their agent's PATH and may have to approve the project hooks or MCP server in their agent.

| Agent | Available integration |
| --- | --- |
| Claude Code | `tiffinai init` configures project hooks and MCP, or you install the [plugin](https://github.com/tiffin-ai/tiffinai/blob/master/docs/agents.md#the-claude-code-plugin). Hooks deliver rules, give feedback on supported edits, and check the rules about the whole change before Claude stops. |
| Cursor | Export native rules with `tiffinai export -t cursor`. Configure the stdio MCP server separately to let Cursor call its tools. |
| Codex | `tiffinai init` configures project hooks and MCP. Hooks supply context with prompts and show you rule findings at the end of a turn. Codex asks you to review the hooks once with `/hooks`. |
| Other agents | Any agent with shell access can run `tiffinai check`. MCP clients that support local stdio can call the server if configured. |

What each integration does, in detail. *Automatic* means it happens without anyone asking once it is set up; *manual* means someone (you, or the agent) runs a command or calls a tool; *configurable* means you set it up yourself.

| | Claude Code | Codex | Cursor | Other MCP clients | CLI | GitHub Action | Other CI |
| --- | --- | --- | --- | --- | --- | --- | --- |
| Set up by `tiffinai init` | Yes | Yes | No | No | n/a | No: add the workflow | No |
| Project rules sent with the prompt | Automatic | Automatic | No | Manual (`get_context`) | n/a | n/a | n/a |
| Rules for a file when it is opened | Automatic | No | No | Manual | n/a | n/a | n/a |
| Check after each edit, told to the agent | Automatic, blocks on the agent's own new lines | No | No | Manual (`check`) | n/a | n/a | n/a |
| Whole-change check at the end of a turn | Automatic, `change` rules only; the agent keeps working | Automatic, shown to you; the agent is not told | No | No | n/a | n/a | n/a |
| Whole-change check of a contribution | Manual | Manual | Manual (terminal) | Manual | Manual: `tiffinai check` | Automatic on pull requests | Configurable: `tiffinai check` |
| Can block | The agent's turn | No | No | No | Exit code 1 | Fails the check unless `trial` | Exit code 1 |
| Native rule files | n/a | n/a | `tiffinai export -t cursor` | n/a | `tiffinai export` | n/a | n/a |
| `tiffinai rework` counts | Yes | No | No | No | No | No | No |

Tiffin AI can't make an agent follow a rule. It sends the rules and reports what breaks them; with Claude Code, the agent is asked to fix what its own edits broke.

**Automatic refresh.** Hooks and MCP also read the project's own instruction files, such as `CLAUDE.md`, `AGENTS.md` and Cursor rules, and follow their changes, branch switches included. Each agent gets only what it doesn't read itself: Codex gets `CLAUDE.md`, Claude Code every `AGENTS.md` it skips because there is a `CLAUDE.md` (in subfolders too), and both get Cursor's rules. The files themselves and anything you imported by hand stay as they are. See [agent setup](https://github.com/tiffin-ai/tiffinai/blob/master/docs/agents.md) for setup options and scope.

Imported instructions guide agents; they do not become executable checks by themselves. To report or block a violation, add a rule with a supported `enforce` check, or ask your agent to run `tiffinai suggest`, which drafts them. Use linters, Semgrep and tests for checks that need syntax, data flow or runtime behavior, and keep human review for judgment calls.

**Starting map.** `tiffinai map "<task>"` shows the files most likely to matter for a task, and why. It learns which files change together from your Git history, in a local index with no model or embeddings. During a session it follows the agent's edits and leaves out files the agent already has. For a vague prompt such as "continue with my tickets" it adds nothing rather than guess. Agents can get it with their prompt; turn that on or off with `tiffinai settings`. How much guidance the hooks send by themselves is a setting too, from `legacy` (the default) through `balanced` and `minimal` to `enforcement-only`, which sends none and still runs every check ([how much is sent](https://github.com/tiffin-ai/tiffinai/blob/master/docs/agents.md#how-much-is-sent)).

**MCP tools.** `get_context`, `map_files`, `expand`, `search` and `check`, plus the `context://core` resource, for agents that call tools rather than use hooks.

**Is it set up right?** `tiffinai doctor` says which hooks and MCP servers the project's settings have, whether agents can find `tiffinai`, and how many rules are guidance and how many are checks, and on trial, waiting for your approval or broken, and which rules are past their `review_by` date, with their owners. It reads and changes nothing, and it can't see whether an agent has run a hook: it says what is set up, and what each agent still asks you to trust. `--format json` for scripts; it exits 1 when something needs fixing.

**Rework reports.** `tiffinai rework` counts checked Claude Code edits, repeated rule violations and fixes observed within the same request. It starts collecting when the hooks are active. It stores local counts and hashes, with rule IDs and agent types; `tiffinai rework --stored` shows all of it and `--delete` removes it. See [what is recorded and how to disable it](https://github.com/tiffin-ai/tiffinai/blob/master/docs/measuring.md#rework).

Pattern rules are line-based.

## What stays on your computer

- **Rules** are files in your repository, `.context/`. The **index** (`.tiffinai/`, ignored by git) holds the rules, what git history says about which files change together, and, with the hooks on, what each agent session was already sent and the counts `tiffinai rework` keeps. `tiffinai rework --stored` shows those counts and `--delete` removes them; `tiffinai uninstall --index` deletes the folder.
- **Approvals** of rule commands, and your own switches such as whether `rework` counts, are kept in `.tiffinai/` in your home folder, never in the repository.
- **`tiffinai labs report` and `savings`** read the Claude Code and Codex transcripts already on your computer, and print what they find. They keep no copy.
- **Tiffin AI sends nothing anywhere.** There is no telemetry and no account. It calls no model and no server, except when you run `tiffinai mine`, which reads your pull requests' review comments from GitHub through `gh`, and `tiffinai labs eval outcome` (also from `labs dashboard`) and `labs bench`, which run Claude Code (and Docker) and so send code and prompts to Anthropic as any Claude Code session does. `labs launch` starts the coding agent you choose, and `labs session` and the VS Code extension's Agent Session start Claude Code: the agent sends your request to its provider as usual.
- **Your agents** receive the rules and, if you turn it on, the starting map, as part of their prompt. What they do with it, and where they send it, is up to the agent you use.
- **Commands in rules** (`lint` and `script`) run only after you allow each one, and can do whatever a program on your computer can.
- **In CI**, the GitHub Action checks out your code in GitHub's runner and runs the check there.

## Experimental: `tiffinai labs`

These commands measure usage, cost and results. They can change or go away between releases, and their numbers are estimates, not promises.

| Command | What it shows |
| --- | --- |
| `tiffinai labs report` | Where Claude Code's tokens went: file reads, search, command output, prompts |
| `tiffinai labs savings` | Where your Claude Code and Codex spend went, and which settings would have cost less |
| `tiffinai labs overhead` | How many tokens Tiffin AI itself adds to your sessions (estimated) |
| `tiffinai labs profile` | How long the hooks take on your project, and where the time goes |
| `tiffinai labs route` | Which model and effort a task needs, within your limits (advice; worked out locally) |
| `tiffinai labs providers` | Which coding agents are installed, and how each can be given a model |
| `tiffinai labs launch` / `labs session` | Start Claude Code, Codex, Copilot CLI or OpenCode with the model a task needs; Claude Code also for each request |
| `tiffinai labs engine` | Tiffin AI for an editor, over stdin and stdout ([protocol](https://github.com/tiffin-ai/tiffinai/blob/master/docs/engine.md)) |
| `tiffinai labs dashboard` | A local web page with your usage, to run and compare experiments |
| `tiffinai labs eval` | Replays recent changes with Claude Code, with and without Tiffin AI; `labs eval routing` scores routing against labelled tasks, locally |
| `tiffinai labs bench` | Runs that eval on other projects, judged by their own tests in Docker |

The [VS Code extension](#in-vs-code) has experimental parts too: its agent session, and advice on which model a task needs.

See the [measurement guide](https://github.com/tiffin-ai/tiffinai/blob/master/docs/measuring.md).

## Contributing

Tell us [which review comment you are tired of writing](https://github.com/tiffin-ai/tiffinai/issues/new?template=review-comment.yml). See the [contribution guide](https://github.com/tiffin-ai/tiffinai/blob/master/CONTRIBUTING.md), [changelog](https://github.com/tiffin-ai/tiffinai/blob/master/CHANGELOG.md) and [security policy](https://github.com/tiffin-ai/tiffinai/blob/master/SECURITY.md).

[Apache-2.0 license](https://github.com/tiffin-ai/tiffinai/blob/master/LICENSE)
