# Tiffin AI

**Stop repeating yourself in code reviews.**

Turn a recurring review comment into a rule in your Git repository. Tiffin AI checks the lines a contribution adds and tells the author what to change and why. The same check works locally and on pull requests, for people and for coding agents.

The checker uses patterns and commands you approve. It runs without a model, API key or Tiffin AI account.

## Install

You need Python 3.10 or later and Git. The [PyPI package](https://pypi.org/project/tiffinboxai/0.5.0/) is named **tiffinboxai**. The command is **tiffinai**.

```bash
uv tool install tiffinboxai==0.5.0
tiffinai --help
```

With pipx, use `pipx install tiffinboxai==0.5.0` instead. To run a one-off check, use `uvx --from tiffinboxai==0.5.0 tiffinai check`.

**Upgrading on Windows.** Close Claude Code and Codex before you run `uv tool upgrade tiffinboxai` (or install the new version). While an agent is open, its hooks or MCP server keep `tiffinai.exe` in use, and the upgrade fails with "file in use" or "access denied". Close them, upgrade, then open the agent again.

## Check your contribution

Run this in a clone that already has project rules:

```bash
tiffinai check
```

By default it compares with the project's default branch and checks the lines your work adds, including uncommitted changes. In a fork it prefers the remote named `upstream` over `origin`. For a local-only repository, pass a base explicitly, for example `tiffinai check --base HEAD` for uncommitted changes. Pass paths to narrow the check or `--all` to check entire files. The check itself leaves the repository untouched.

Exit status is 0 when there is nothing to fix, 1 for a blocking finding and 2 when the check cannot run. Read the summary to see what actually ran. “Nothing was checked” can also exit 0.

## Turn a review comment into a rule

Suppose your project asks contributors to use `format_label()` instead of `legacy_label()` for new labels. Replay the proposed pattern against recent commits to see where it would have fired:

```bash
tiffinai replay --pattern '(?<!def )legacy_label\(' --paths 'app/**'
```

Inspect the matched lines for false positives. Replay defaults to 200 non-merge commits and supports pattern rules. It reads Git history without running project commands.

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

**Trial mode** reports matches without blocking. Remove `mode: trial` when the findings are ready to enforce. To try all rules together, use `tiffinai check --trial` or set `trial: "true"` in the Action. See [rule syntax and examples](https://github.com/tiffin-ai/tiffinai/blob/master/docs/rules.md).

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
      - uses: tiffin-ai/tiffinai@v0.5.0
        with:
          trial: "true"
```

The Action annotates changed lines. By default it uses rules from the base branch, the branch the pull request goes to. A pull request can still change the workflow file, so review changes to `.github/`. Rules introduced by a pull request begin applying to later pull requests once merged. See the [Action guide](https://github.com/tiffin-ai/tiffinai/blob/master/docs/github-action.md).

## Commands that rules run

Pattern checks read files. `lint` and `script` checks run commands supplied by the project. Locally, review them using `tiffinai approve` or the prompt from `tiffinai check`. Approvals live outside the repository. In a noninteractive session unapproved commands are reported as skipped. In GitHub Actions commands require `allow-commands: "true"` in the workflow. Review both the command and the code it invokes before approving it.

## Coding agents

Run `tiffinai init` once in the project. It sets up Claude Code and Codex, indexes existing instruction files and enables automatic refresh. Review and commit the generated project configuration so collaborators can use it in their clones. Each developer needs `tiffinai` on their agent's PATH and may have to approve the project hooks or MCP server in their agent.

| Agent | Available integration |
| --- | --- |
| Claude Code | `tiffinai init` configures project hooks and MCP. Hooks deliver rules and give feedback on supported edits. |
| Cursor | Export native rules with `tiffinai export -t cursor`. Configure the stdio MCP server separately to let Cursor call its tools. |
| Codex | `tiffinai init` configures project hooks and MCP. Hooks supply context with prompts and show you rule findings at the end of a turn. Codex asks you to review the hooks once with `/hooks`. |
| Other agents | Any agent with shell access can run `tiffinai check`. MCP clients that support local stdio can call the server if configured. |

**Automatic refresh.** Hooks and MCP also read the project's own instruction files, such as `CLAUDE.md`, `AGENTS.md` and Cursor rules, and follow their changes, branch switches included. Each agent gets only what it doesn't read itself: Codex gets `CLAUDE.md`, Claude Code an `AGENTS.md` that its `CLAUDE.md` doesn't include, and both get Cursor's rules. The files themselves and anything you imported by hand stay as they are. See [agent setup](https://github.com/tiffin-ai/tiffinai/blob/master/docs/agents.md) for setup options and scope.

Imported instructions guide agents; they do not become executable checks. To report or block a violation, add a rule with a supported `enforce` check. Use linters, Semgrep and tests for checks that need syntax, data flow or runtime behavior, and keep human review for judgment calls.

**Rework reports.** `tiffinai rework` counts checked Claude Code edits, repeated rule violations and fixes observed within the same request. It starts collecting when the hooks are active. It stores local counts and hashes, with rule IDs and agent types. See [what is recorded and how to disable it](https://github.com/tiffin-ai/tiffinai/blob/master/docs/measuring.md#rework).

Pattern rules are line-based. Experimental local reports live under `tiffinai labs`; they can change between releases and are covered in the [measurement guide](https://github.com/tiffin-ai/tiffinai/blob/master/docs/measuring.md).

## Contributing

Tell us [which review comment you are tired of writing](https://github.com/tiffin-ai/tiffinai/issues/new?template=review-comment.yml). See the [contribution guide](https://github.com/tiffin-ai/tiffinai/blob/master/CONTRIBUTING.md), [changelog](https://github.com/tiffin-ai/tiffinai/blob/master/CHANGELOG.md) and [security policy](https://github.com/tiffin-ai/tiffinai/blob/master/SECURITY.md).

[Apache-2.0 license](https://github.com/tiffin-ai/tiffinai/blob/master/LICENSE)
