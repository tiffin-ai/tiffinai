# Your first ten minutes

Ten short paths. Each says what to run and what you should see. Start with the first; pick the others you need.

Would you rather not use a terminal? Install [Tiffin AI for VS Code](https://marketplace.visualstudio.com/items?itemName=tiffin-ai.tiffinai): it has the demo, the setup with a preview of every file, a form for rules and the checks. It shows how to install `tiffinai` too.

## 1. Try it without touching a project (1 minute)

```bash
uv tool install tiffinai
tiffinai demo
```

You see a rule, a change that breaks it (`app/billing/refunds.py:5: [use-clock] Use clock.now() from app/clock.py.`, with the reason), the fix, and "No new problems". Then the same for a model change without its migration. It runs in a temporary folder that is removed afterwards, and uses Git but no agent, model or network: the demo writes the edits itself.

## 2. Set up a project, and see what it changes

```bash
cd your-project
tiffinai init --dry-run   # the files it would create or change; changes nothing
tiffinai init
```

`init` ends with a summary: which agents are set up, and how many rules are guidance and how many are checks. A new project has no checks yet, so it says so. Commit what it created (`.context/`, and the agent settings) so teammates get it.

## 3. Use the instructions you already have

`init` reads `CLAUDE.md`, `AGENTS.md` and Cursor rules, and gives each agent only what it doesn't already read. Nothing in them becomes a check by itself: they stay guidance.

To get checks from them, ask your agent, in Claude Code, Codex or another one that can run commands:

> Run `tiffinai suggest` and follow it.

It drafts a check for each rule that a check can decide, and `tiffinai suggest` tests the drafts on your last 200 commits. You pick which to keep, and those start on trial. Expect a few: most rules need judgment. See [checks from the rules you already wrote](rules.md#checks-from-the-rules-you-already-wrote).

`tiffinai import` splits them into rule files you can edit, and add a check to. See [starting from an existing CLAUDE.md](rules.md#starting-from-an-existing-claudemd).

## 4. Write a check yourself

```bash
tiffinai rule add                 # asks what to stop, where, and why
tiffinai rule add use-clock       # or start from a template: tiffinai rule list --templates
```

You see the rule file before it is saved. It starts on trial: it reports and blocks nothing. Then make a change that breaks it and run `tiffinai check`: you see the file, the line, the message and why. See [writing a rule with `tiffinai rule add`](rules.md#writing-a-rule-with-tiffinai-rule-add).

## 5. Claude Code

After `init`, open Claude Code in the project and approve the project's hooks and MCP server when it asks (`/hooks` and `/mcp` show them). From then on, Claude gets the rules for each file it opens, a finding right after an edit that breaks a check, and before it stops a check of the rules about the whole change, such as "a new model field needs a migration". `tiffinai doctor` says whether it is set up. See [with coding agents](agents.md).

## 6. Codex

After `init`, review the project hooks once with `/hooks` in Codex. Codex gets the rules with each prompt, and you see the findings at the end of each turn; Codex itself is not told about them.

## 7. Cursor

`init` does not set up Cursor. Write your rules in Cursor's own format with `tiffinai export -t cursor`, and add the MCP server to `.cursor/mcp.json` if you want Cursor to call `check`. See [Cursor and Codex](agents.md#cursor-and-codex).

## 8. Check pull requests

Add the [GitHub Action](github-action.md) with `trial: "true"` first. It annotates the changed lines, and uses the rules of the branch the pull request goes to, so a pull request can't weaken them. In other CI, run `tiffinai check --base origin/main`; it exits 1 for a blocking finding and 2 when it could not check. Fetch the whole history (`fetch-depth: 0`).

## 9. Find rules in your review comments

```bash
tiffinai mine
```

It reads your pull requests' review comments through `gh` (so it needs GitHub and `gh auth login`) and shows the comments that keep coming back. Nothing comes back? Use `--everyone` or a larger `--limit`, or write the rule yourself with `tiffinai rule add`. No GitHub at all? Everything else works without it.

## 10. Roll a rule out safely, or take Tiffin AI out

- `tiffinai replay <id>` shows which of your last 200 commits the rule would have flagged. It is optional, and it shows matches, not mistakes: look at each one.
- Keep `mode: trial` until the findings are right; then take the line out, and the rule blocks.
- Give it an `owner` and a `review_by` date, so someone looks after it.
- To take Tiffin AI out: `tiffinai uninstall --dry-run`, then `tiffinai uninstall`. Your rules stay. `uv tool uninstall tiffinai` removes the program; use the name you installed it by, which `uv tool list` shows.

## When something doesn't work

`tiffinai doctor` says what is set up and what is not. In VS Code, **Tiffin AI: Project Health** shows the same with a button for each thing.

| What you see | What to do |
| --- | --- |
| `tiffinai` is not found right after you installed it | The terminal or editor still has the PATH from before. Close every window of it and open it again. If that doesn't help, run `uv tool update-shell` (or `pipx ensurepath`), then open a new terminal |
| VS Code doesn't find a `tiffinai` that you have | Set `tiffinai.executable` in your own VS Code settings to its full path: `where tiffinai` on Windows, `which tiffinai` elsewhere. VS Code doesn't look in virtual environments |
| pip says `externally-managed-environment` | The Python of many Linux systems, and Homebrew's, takes no packages from pip. Use `uv tool install tiffinai` or `pipx install tiffinboxai` |
| "Too old for this extension" | The extension needs `tiffinai` 0.12, and 0.15 for everything: `uv tool upgrade tiffinai`, `pipx upgrade tiffinboxai` or `pip install --upgrade tiffinboxai`, whichever installed it. With uv, use the name you installed it by: `uv tool list` shows it |
| The upgrade says "file in use" or "access denied" (Windows) | Claude Code, Codex or VS Code is running it. Close them, upgrade, and open them again |
| "Git was not found on the PATH" | Install [Git](https://git-scm.com). Tiffin AI needs it to see which lines are new |
| "Nothing was checked" | The sentence after it says why: no rule has a check, no rule is about those files, or a command waits for you to allow it with `tiffinai approve`. It is never a pass |
| The engine stops in VS Code | **Tiffin AI: Show Output** has its last words. A rule with a slow pattern is a common cause: a repetition inside a repetition, such as `(\w+ ?)+` |

Still stuck? [Open an issue](https://github.com/tiffin-ai/tiffinai/issues) with what `tiffinai doctor` says.

## What it can't do

- Pattern checks read lines, not code: they can't follow imports, types or data flow. Use your linter, Semgrep or tests for that; a rule can run them.
- It can't make an agent follow a rule, and Codex, Cursor and other agents get less than Claude Code: see [what each integration does](../README.md#coding-agents).
- A replay that finds nothing doesn't prove a rule right, and one that finds a lot doesn't prove it wrong.
- Judgement calls ("is this name clear?") stay with reviewers.
