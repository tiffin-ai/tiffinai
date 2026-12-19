# Changelog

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
