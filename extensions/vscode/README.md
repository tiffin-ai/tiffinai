# Tiffin AI for VS Code

Install it from the [Visual Studio Marketplace](https://marketplace.visualstudio.com/items?itemName=tiffin-ai.tiffinai): search for Tiffin AI in VS Code's Extensions view, or run `code --install-extension tiffin-ai.tiffinai`. The agent session view is experimental and can change.

![The rules view, a finding in the editor and the Problems panel, and the agent session view](media/screenshots/vscode-dark.png)

Your project's rules in the editor, from the `tiffinai` command on your computer:

- **Checks on the lines you add.** When you save, the file is checked with the project's rules, as `tiffinai check` does: only new lines count. Findings show in the editor and the Problems panel, with why the rule exists. A rule on trial is a warning; it blocks nothing. Click a finding's rule name to open the rule.
- **Project rules.** The Tiffin AI view lists the rules that block, those on trial, guidance and broken rule files, with owners and review dates. Replay a check on past commits from its row.
- **Rules from a selection.** Select something like `datetime.now()`, right-click, **Create Rule From Selection**, say what to do instead and why. You see the rule file before it's saved; it starts on trial and never overwrites a file.
- **What an agent would be sent.** **Inspect Context** shows what the prompt hook would send for a task: the rules included, the ones left out and the token budget.
- **Which model a task needs.** **Explain Routing Decision** shows the task's complexity and the model and effort it needs, within the limits you set with `tiffinai labs routing set`. It only recommends.
- **Claude Code with the right model.** **Start Claude Code With the Right Model** opens a terminal with `tiffinai labs launch`. The **Agent session** view is an experimental Claude Code conversation where each request can get the model it needs. It shows the model only once Claude Code has confirmed it.

## What it needs

- `tiffinai` 0.12 or later: `uv tool install tiffinboxai` or `pip install tiffinboxai`. If it isn't on your PATH, set **Tiffin AI: Executable** in your user settings. A workspace can't set it.
- A trusted folder. In Restricted Mode the extension stays off, because it runs `tiffinai` in your project.
- For the agent session and launch: Claude Code (`claude`) on your PATH, signed in as you normally are. Tiffin AI never reads or copies its credentials.

## What it sends where

Nothing leaves your computer because of the extension itself. It talks to `tiffinai labs engine` over stdin and stdout, and every check, recommendation and price comes from there, the same code as the command line. When you use the agent session, your requests go to Claude Code, and from there to Anthropic, as when you use Claude Code yourself. No telemetry.

## What it can't do

- Change the model of a Claude Code, Codex or Cursor chat you started elsewhere. No supported interface allows it.
- Ask for your permission in the middle of a request in the agent session. Claude Code refuses what would need it, and the session lists it. Use **Start Claude Code With the Right Model** for Claude Code's own prompts.
- Offer quick fixes. A rule says what to do instead, not how to rewrite your code.
- Work on more than one folder. In a multi-root workspace it uses the first folder; reload the window after that changes.
- Check files over 2 MB as you save. `tiffinai check` covers them.

## Accessibility

Checked with axe-core inside VS Code in the dark, light and high-contrast themes: no WCAG 2.2 A or AA violations. What was and wasn't checked: [ACCESSIBILITY.md](ACCESSIBILITY.md).

## Development

```bash
cd extensions/vscode
npm install
npm test          # compiles, then runs the client and helper tests with node --test
npm run package   # builds tiffinai-<version>.vsix
npm run test:integration -- <workspace> <user-data-dir> <result.json>   # in a VS Code test build
npm run screens -- <workspace> <user-data-dir> <folder>                  # screenshots and axe, three themes
code --install-extension tiffinai-0.1.0.vsix
```

The engine protocol is described in [the engine docs](https://tiffinai.dev/docs/engine).

**Publishing.** Push a tag `vscode-v<version>` matching `package.json`: `.github/workflows/vscode-publish.yml` tests and publishes it to the Marketplace through Trusted Publishing (no token). An even minor version (0.2.x) is a release, an odd one (0.3.x) a pre-release.
