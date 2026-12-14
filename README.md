# Tiffin AI

**Tiffin AI helps contributors get it right before maintainers have to ask.**

Every project has rules that live in its maintainers' heads: use this function, not that one; a new endpoint needs a permission test. Contributors find out in review, and maintainers type the same comment again.

With Tiffin AI you write the rule down once, in a small file in the repository. From then on a check says it, on the contributor's own computer or on the pull request, with the reason. It works the same for code written by people and by AI agents.

- **No AI inside.** Checks are patterns and your own commands. No API key, no account, no subscription. Nothing is sent anywhere.
- **Only what is new.** A contribution is checked on the lines it adds. Nobody has to fix what was there before them.
- **Tried on your history first.** See which past commits a rule would have flagged before it can stop anyone.

```text
$ tiffinai check
  app/wishlist.py:5: [use-sign-in] Use sign_in() instead of old_login().
Why [use-sign-in]: old_login() skips the rate limit. It only stays until the mobile app has moved off it.
1 problem to fix. Checked the new lines of 1 file compared with origin/main, with 1 rule from this folder.
```

> **Status: early.** Expect changes. If you used version 0.3, see [what is different](#coming-from-03).

## Install

```bash
uv tool install tiffinboxai    # or: pipx install tiffinboxai
tiffinai --help
```

You need Python 3.10 or later and git. The package is called `tiffinboxai`, the command `tiffinai`.

## For contributors

In your clone of a project that has rules:

```bash
tiffinai check
```

That compares your work, committed or not, with the project's main branch and checks what you added. It **changes nothing in the repository**: no setup, no config, no files to keep out of your pull request. You can also run it without installing anything:

```bash
uvx --from tiffinboxai tiffinai check
```

| Command | Checks |
| --- | --- |
| `tiffinai check` | Everything you added since you left the main branch |
| `tiffinai check src/app.py docs/` | The same, in these files and folders only |
| `tiffinai check --all` | All of each file you changed, old lines too |
| `tiffinai check --all src/` | All of these files, changed or not |
| `tiffinai check --base release-2` | What you added since another branch or commit |
| `tiffinai check --rules-from base` | Your work against the main branch's rules, as the pull request check does |

In a fork, the main branch is the original project's if you have a remote called `upstream`, else `origin`'s.

A line that already broke a rule stays your predecessor's problem when you move it, indent it or edit another part of it. If nothing was checked, because the project has no rules or none is about your files, it says so. It never calls that a pass.

Code you move to a place where a rule newly applies is checked there, all of it, also when you rename a whole file. Moving it within the area a rule covers, or out of it, changes nothing.

**If a rule runs a command,** such as the project's linter, Tiffin AI shows it to you and asks first. See [Commands](#commands-that-rules-run).

## For maintainers

### 1. Try the rule on your history

Think of the review comment you are tired of writing. Before you write a rule, see what it would have said:

```text
$ tiffinai replay --pattern 'old_login\(' --paths 'app/**'
1aeb976dd  2026-10-02  Add profile page
    app/profile.py:5: return old_login(user)
8ed23f848  2026-09-14  Add checkout
    app/checkout.py:5: old_login(user)
23b35cb5b  2026-09-01  Start
    app/auth.py:5: def old_login(user):

[this pattern] would have flagged 3 of the last 4 commits (3 lines). 3 of them touched files it is about.
3 lines in 3 files match today. Nobody is asked to fix those: only new lines are checked.
Were these real problems? If some were fine, make the pattern narrower, or start with `mode: trial`.
```

The last one is the function itself, not a use of it. `(?<!def )old_login\(` leaves it out. Look at 200 commits by default, or more with `-n 1000`.

### 2. Write it down

Put it in a file in `.context/rules/`, for example `.context/rules/use-sign-in.md`:

```markdown
---
id: use-sign-in
description: Use sign_in() for new code
paths: ["app/**"]
why: old_login() skips the rate limit. It only stays until the mobile app has moved off it.
enforce:
  kind: grep
  pattern: '(?<!def )old_login\('
  message: Use sign_in() instead of old_login().
  mode: trial
---
Call `sign_in()` to log someone in. `old_login()` is only there for the mobile app.
```

Contributors see the `message` at the line and the `why` below it. `tiffinai build` checks your rule files for mistakes, and `tiffinai replay use-sign-in` replays the finished rule. Everything a rule can hold is in [docs/rules.md](docs/rules.md).

Hooks and MCP pick up the checked-out `.context/` files automatically, including on first use in a fresh clone. Git history is read when the starting map is needed. Use `tiffinai build` to validate the rule files and manually rebuild the index.

### 3. Start on trial

`mode: trial` reports what the rule finds and blocks nothing. Delete the line when you trust the rule. To put every rule on trial at once, use `tiffinai check --trial` or the action's `trial` setting.

### 4. Check pull requests

```yaml
# .github/workflows/project-rules.yml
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
          fetch-depth: 0               # the whole history, to see what the pull request adds
          persist-credentials: false
      - uses: tiffin-ai/tiffinai@master  # better: a commit you have looked at
        with:
          trial: "true"                # remove to make problems fail the check
```

Problems show up on the changed lines, with a summary page for the run. The rules come from the **branch the pull request goes to**, so nobody can switch off a rule in the same change that breaks it. A pull request can still change the workflow file itself, and with it whether the check runs at all, so look at changes to `.github/` yourself. A rule added in a pull request counts from the moment it is merged. Settings and security notes are in [docs/github-action.md](docs/github-action.md).

## Commands that rules run

`grep` rules only read. `lint` and `script` rules run a command that comes with the project, and in a repository you don't know that is someone else's command.

- **On your computer**, none runs before you have seen it and said yes: `tiffinai check` asks when it needs to, and `tiffinai approve` shows all of them. You are asked again when the command changes, or a project file it names. Your answers are kept in `~/.tiffinai/approvals.json`, outside the project, so a repository can't approve its own commands. `tiffinai approve --revoke` takes them back.
- **Without a terminal**, as for an AI agent or a script, the rule is listed as not checked. Only you can say yes.
- **In GitHub Actions**, only the workflow file can allow them, with `allow-commands: "true"`.

What a yes covers is the command and the files it names, such as `tools/lint.py`, a `Makefile` or the scripts in `package.json`. It doesn't follow what those files load in turn. In a project you don't trust, say no: the other rules still work.

## With AI coding agents

The same rules reach agents in three ways:

```bash
tiffinai init                                  # Claude Code: hooks and MCP server, for maintainers
tiffinai export -t claude -t cursor -t agents  # each tool's own rule format, and AGENTS.md
tiffinai check                                 # any agent that can run a command
```

With the Claude Code hooks, an edit that breaks a rule is answered right away, and a rule's text is sent when the agent first opens a file it is about. Each rule is sent once. Helpers (subagents) get the rules for the whole project too, which Claude Code doesn't pass on to them. `init` is for people who look after a project: it writes to the repository. Contributors never need it.

It can also give the agent a starting map of files that similar past changes touched. That is off unless you turn it on with `tiffinai settings map on`. See [docs/agents.md](docs/agents.md).

**Are the rules followed?** `tiffinai rework` shows how often agents got an edit right the first time, which rules they keep breaking, and whether they fixed it in the same request. It keeps counts on your computer, never code, prompts or file names, and you can [look at them, turn them off or delete them](docs/measuring.md#rework).

## Also in the box

These came first and still work. They are for looking at how you use coding agents, and you don't need them to check rules.

| Command | What it shows |
| --- | --- |
| `tiffinai map`, `route`, `explain` | Which files and rules fit a task, and why |
| `tiffinai report`, `savings` | What your Claude Code and Codex sessions spent tokens on |
| `tiffinai overhead` | How many of those tokens Tiffin AI added itself (estimated) |
| `tiffinai dashboard` | The same, and your experiments, in a local web page |
| `tiffinai eval`, `bench` | Whether the map, the rules or another model make a difference, measured on real changes |

All of it runs on your computer. Details and limits are in [docs/measuring.md](docs/measuring.md).

## All commands

| Command | What it does |
| --- | --- |
| `tiffinai check [files]` | Check your changes against the project's rules |
| `tiffinai replay <rule>` | Show which past commits a rule would have flagged |
| `tiffinai approve` | Decide which of the project's commands may run on your computer |
| `tiffinai init` | Set a project up: `.context/`, Claude Code hooks and the MCP server |
| `tiffinai import [files]` | Split an existing `CLAUDE.md`, `AGENTS.md` or rules folder into rule files for review |
| `tiffinai build` | Check the rule files for mistakes, secrets and prompt injection, and index them |
| `tiffinai export` | Write the rules in each agent's own format |
| `tiffinai learn`, `map`, `route`, `explain` | Project history, and the context a task would get |
| `tiffinai rework` | How often agents break the rules, and whether they put it right |
| `tiffinai settings` | Turn the map with every prompt, or the counting for `rework`, on or off |
| `tiffinai eval`, `bench`, `report`, `overhead`, `savings`, `dashboard` | Measuring |
| `tiffinai serve` | Run the MCP server |

`check` ends with exit code 0 when there is nothing to fix, 1 when a rule was broken, and 2 when it could not check.

## What it can't do

- **Judge design.** It finds what a pattern or a command can find. "Keep it clean" is not a rule it can check.
- **Understand code.** A `grep` rule looks at one line at a time, and can be fooled. Use a linter for anything that needs to parse the code, and let a `lint` rule run it.
- **Replace review.** It is meant to take the repeated comments off a reviewer's hands. We have not measured how much time that saves.

## Coming from 0.3

**The starting map no longer goes along with every prompt.** It took 200 to 500 tokens each time, and we have not seen it make an agent's work cheaper. `tiffinai map`, the MCP tools and the dashboard are as they were, and `tiffinai settings map on` brings it back for a project. Run `tiffinai init` again to add the new hook for helpers.

Two things `tiffinai check` does have changed on purpose:

- **It checks new lines, not whole files.** It used to look at all of every changed file. `--all` does that. It also compares with the main branch now, not with your last commit: `--base HEAD` does that.
- **It asks before running a `lint` or `script` command.** Rules that ran silently before are now listed as "not checked" until you allow them: run `tiffinai approve` once per project. In CI, add `--allow-commands`.

Also: with nothing to check it says "Nothing was checked" where it used to say "All checks passed". It no longer needs `tiffinai build` first, and reads `.context/` as it is. The Claude Code hook and the MCP `check` tool follow the same rules.

## This repository as an example

Tiffin AI checks itself. Its rules are in [.context/rules/](.context/rules): a forbidden pattern ([text-encoding](.context/rules/text-encoding.md)), one for a single file ([hooks-never-raise](.context/rules/hooks-never-raise.md)), one on trial ([new-dependency](.context/rules/new-dependency.md)) and one that runs a command ([lockfile-in-step](.context/rules/lockfile-in-step.md)). The workflow is [standards.yml](.github/workflows/standards.yml).

## Contributing

```bash
git clone https://github.com/tiffin-ai/tiffinai && cd tiffinai
uv sync
uv run pytest -q
uv run tiffinai check
```

A change in behaviour needs a test. The dependencies stay few: PyYAML, Typer and the MCP SDK.

The most useful thing you can send us is a review comment you are tired of writing, and whether a rule could have said it.

## License

Apache-2.0
