# Changelog

## 0.4.0

The extension, made new around the everyday loop: see a finding, understand it, put it right, get back to work. Commands, settings and rule files from 0.2 keep working. Everything works with `tiffinai` 0.15; with 0.12 to 0.14 the parts that need more say so.

**Results you can trust**

- A check that could not run, or ran only in part, no longer looks like a clean one. Every result has one of nine outcomes, and only "Passed" looks like a success.
- Unsaved, outdated and still running are shown as what they are. Checking a file with unsaved changes asks whether to save it; nothing is saved without asking.
- Late answers about an older version of a file are dropped, and a file's size is measured in bytes. Files written by other programs, such as a coding agent, are checked again while they are open or have findings.
- Windows: a `git.exe` or `claude.exe` that lies in a project is never run in place of the real one, also with an older `tiffinai`.
- The engine starts again when it stopped, later each time, and a check that hangs or is cancelled is ended together with the command it runs.

**New**

- **Overview** and **Findings** views, a status bar item that opens a menu, and **Check Changes** without a terminal: also against another branch, or for selected files.
- **Rule form**: create, edit and duplicate rules without YAML, with the file as it will be, a test on an example and on past commits. **Put on Trial** and **Make Blocking** change only that line of the file.
- **Rule Playground**, **Rule Templates** and **Suggest Checks From Instructions**.
- **Quick fixes** for rules that define an exact fix, and Explain Rule, Copy Fix Instructions, Copy Prompt to Fix, Related Findings and Next/Previous Finding.
- **Set Up This Project** with a preview of every file, **Project Health**, **Insights**, **Rules for Current File**, a walkthrough, and help with installing `tiffinai` that needs no reload.
- **Several folders** in one window, each with its own engine, rules and findings.
- In rule files: completions, explanations, problems on the right line, and actions at the top of the file.
- The agent session has code blocks and answers you can copy, a Stop that keeps the conversation, and a way to go on in a terminal when Claude Code needs your permission. It starts collapsed, and a setting hides it.
- Settings: `checkOnSaveDelay`, `findings.groupBy`, `editorDecorations`, `notifications`, `agentSession`.

**Changed**

- The status bar item opens a menu; it used to open the doctor's JSON, which is now a page (**Project Health**, with **View Raw JSON**).
- **Run the Demo** opens in the playground; **Run the Demo in Terminal** is the one from before.
- A finding's message starts with what to do. The rule's id is still there, as a link to its file.
- In Restricted Mode the view explains why nothing is checked. As before, nothing is started until you trust the folder.

## 0.2.1

- **Re-checks after a rule change.** When a rule file changes, files that had findings are checked again, so findings from the old rules don't linger.
- **Restarts the engine.** If the Tiffin AI engine stopped, it is started again on the next check or command, at most once every ten seconds.
- **Project folder check fixed.** A file is taken as part of the project only when it is inside the project folder: a sibling folder whose name starts the same way (`shop-old` beside `shop`) no longer counts. On Windows the drive letter's case doesn't matter.
- **Folder changes clear findings.** When the workspace's first folder changes, its findings are cleared and the extension offers to reload.
- **Large files skipped.** Files over 2 MB aren't checked on save; `tiffinai check` covers them.
- **Better routing advice.** Routing advice comes from tiffinai 0.13 when that is installed: history no longer makes small tasks look big.

## 0.2.0

The first release; 0.1.0 was a pre-release. Nothing in the extension changed. Checked end to end in VS Code 1.151.1 with tiffinai 0.12.0: activation, its commands, a finding on save; and with axe-core in the dark, light and high-contrast themes. The agent session view stays experimental.

## 0.1.0

First version, published as a pre-release: checks on save, the rules view, rules from a selection, the context inspector, routing advice, launching Claude Code with the right model, and an experimental agent session. Needs tiffinai 0.12 or later.
