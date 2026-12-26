# Tiffin AI for VS Code

**Catch repeated coding mistakes before code review.**

"Please use `clock.now()` here, not `datetime.now()`." If you keep writing the same review comment, write it down once as a rule. Tiffin AI checks the lines you add as you save, and says what to do instead and why.

![A finding under a line in the editor and in the Problems panel, with why the rule exists, and the Tiffin AI view with the project's findings and rules](media/screenshots/findings-dark.png)

It works by itself, on your computer: no account, no API key, no AI subscription, no telemetry. If you use Claude Code or Codex, the same rules reach them too.

## Start

1. Install the extension and open the Tiffin AI view. The checks run in the `tiffinai` command. If you don't have it, **Install tiffinai…** runs the installer in a terminal you can see: `uv tool install tiffinai`, or with pipx or pip `tiffinboxai`.
2. Choose **Try a Demo** (also in the Command Palette). A rule catches a mistake, you apply the fix, and the real checker says that it is gone. Your files are not touched.
3. **Set Up This Project** lists every file it would add, and changes nothing until you confirm.

## Make a rule from what you see

Select something like `datetime.now()`, right-click and choose **Create Rule From Selection**. Say what to do instead and why it matters. You don't have to know YAML or regular expressions.

![The rule form, filled in: what to look for, what to do instead and why, with the rule file it makes](media/screenshots/rule-form-dark.png)

- **Test it before you save it**, on an example and on your last 200 commits: you see what it would have flagged.
- **New checks start on trial.** They report, and block nothing, until you choose **Make Rule Blocking**.
- **Start from a template**: debug statements, migrations, changelog entries, focused tests. Each is tested with the example it shows.
- **You already have a `CLAUDE.md` or `AGENTS.md`?** **Suggest Checks From Instructions** lets your own coding agent draft checks from it. Each draft is tested, and you accept, edit or discard it.

A rule is one Markdown file in `.context/rules/`, reviewed like code. It never overwrites a file.

## Put a finding right

Only new lines count: nobody is asked to fix what was there before the rule.

- The editor, the Problems panel and the **Findings** view show the same findings, each once: what is wrong, why the rule exists, and whether it blocks.
- The lightbulb has **Explain This Rule**, **Copy Fix Instructions**, **Copy Prompt to Fix** and **Test This Rule**. Copying sends nothing anywhere; you choose whether the line of code goes along.
- If the rule defines an exact fix, the lightbulb offers it. It is applied only when you choose it, only if the line still says what was checked, and you can undo it.

![The lightbulb on a finding, with the rule's own fix first](media/screenshots/quick-fix-dark.png)

## Check everything before you commit

**Check Changes** looks at everything your branch adds, as a pull request would be checked, and finds what is missing too, such as a model change without its migration.

![The result of a check: compared with what, which rules ran, the findings, and what was not checked](media/screenshots/check-dark.png)

It says what was checked and what was not. A rule that could not run, a file with unsaved changes or a result from before your last edit is never shown as a pass.

## Try things out

The **Rule Playground** runs the real checker on an example: change the rule, the code before or the code after, and see which lines match, which are left alone, and why. It never touches your project.

![The rule playground with the demo's steps](media/screenshots/playground-light.png)

## Also there

| | |
| --- | --- |
| **Show Rules for Current File** | Which rules are about this file and why: checks and guidance apart |
| **Project Health** | What is set up, what needs attention, and a button for each thing that can be fixed |
| **Insights** | How often Claude Code's edits broke each rule and whether that was put right, counted on your computer. No scores, no savings claims |
| **Inspect Context** | What a coding agent would be sent for a task, what is left out and why |
| **Agent Session** (experimental) | A Claude Code conversation where each request can get the model it needs. Optional: hide it with `tiffinai.agentSession` |

Several folders in one window each have their own rules, findings and engine.

## Settings

| Setting | Default | |
| --- | --- | --- |
| `tiffinai.executable` | | Full path to `tiffinai`, if it isn't found by itself. Only your own settings can set it, never a workspace's |
| `tiffinai.checkOnSave` | on | Check a file when it is saved |
| `tiffinai.checkOnSaveDelay` | 400 | Milliseconds to wait after a save |
| `tiffinai.findings.groupBy` | `severity` | Or `file`, or `rule` |
| `tiffinai.statusBar` | on | Show the state in the status bar |
| `tiffinai.editorDecorations` | off | Also show a finding at the end of its line |
| `tiffinai.notifications` | `all` | `important`: only problems and questions |
| `tiffinai.agentSession` | on | Show the experimental Agent Session view |

## What runs, and what is sent

- **Your project's commands never run by themselves.** A rule can run a command, such as your linter. It runs only when you start a check, and only after you allowed that exact command with `tiffinai approve` in a terminal. **Review Commands That Rules Run** shows each one. Nothing runs on save.
- **Nothing leaves your computer** because of the extension. It talks to `tiffinai labs engine` over stdin and stdout; every check comes from there, by the same code as `tiffinai check`. If you use the Agent Session, your requests go to Claude Code, and from there to Anthropic, as when you use Claude Code yourself.
- **In Restricted Mode nothing is started** until you trust the folder.

## What it needs

- VS Code 1.95 or later, and Git for comparing changes.
- `tiffinai` 0.15 or later for everything above. With 0.12 to 0.14 checks on save, Check Changes, rules from a selection and the agent session work, and the rest says which version it needs.

## What it can't do

- Follow code. A pattern check reads new lines, not types or imports. A rule can run your linter or tests for that.
- Check what you haven't saved. The checker reads files from disk, and the extension says so when a file has unsaved changes.
- Check a file over 2 MB as you save. **Check Changes** covers it.
- Check files that aren't on disk, such as a virtual workspace.
- Change the model of a Claude Code, Codex or Cursor chat you started elsewhere.

## Accessibility

Every page is checked with axe-core inside VS Code, in the dark, light and both high-contrast themes. What was and wasn't checked: [ACCESSIBILITY.md](ACCESSIBILITY.md).

## Development

```bash
cd extensions/vscode
npm install
npm test                                  # type checks, then the unit tests
npm run test:integration                  # every scenario inside a VS Code test build, with the real engine
npm run screens -- <output folder>        # screenshots and axe-core on every page, four themes
npm run package                           # builds tiffinai-<version>.vsix
code --install-extension tiffinai-<version>.vsix
```

`src/engine` talks to the engine and checks its answers, `src/workspace` keeps one project per folder, `src/checks` decides what a result may replace, `src/views` and `src/webview` show it. The extension decides nothing about rules itself. The protocol is described in [the engine docs](https://tiffinai.dev/docs/engine).

**Publishing.** Push a tag `vscode-v<version>` matching `package.json`: `.github/workflows/vscode-publish.yml` tests and publishes it to the Marketplace through Trusted Publishing (no token). An even minor version (0.4.x) is a release, an odd one (0.5.x) a pre-release.
