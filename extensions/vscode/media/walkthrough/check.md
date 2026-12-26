# Before you commit

**When you save**, the file is checked and findings show under the line, in the Problems panel and in the Tiffin AI view.

**Check Changes** looks at everything your branch adds compared with the main branch, also what you haven't committed. It covers what one file can't answer, such as a missing migration. The same check in a terminal, or in your CI:

```bash
tiffinai check
```

**What the results mean**

| Result | |
| --- | --- |
| Findings to fix | A blocking rule found something |
| Trial findings | Reported, and nothing is blocked |
| Passed | Every rule about these files ran, and found nothing |
| Partly checked | Some rules could not run, and it says which |
| Not checked | Nothing ran, and it says why. That is not a pass |

**Rules that run a command**, such as your linter, never run on save. They run only when you start a check, after you allowed the command with `tiffinai approve`.
