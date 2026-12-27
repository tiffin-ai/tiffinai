---
name: draft-checks
description: Turn the rules in CLAUDE.md, AGENTS.md or similar files into checks that Tiffin AI runs on every change. Use when someone wants those rules enforced and not only read, says they are ignored, or asks for a new rule or check.
---

# Turn written rules into checks

1. If there is no `.context/` folder, or no `tiffinai` command, use the `setup` skill first.
2. For the rules the project already wrote down, run `tiffinai suggest` and follow what it prints. It explains what a check can do, what to leave out, and how to test each draft on past commits.
3. For one new rule the person describes, run `tiffinai rule add --help` and use its options with `--dry-run` first, which saves nothing. Show the rule, and save it with `--yes` once they agree.

The person picks which checks to keep: show each one with what it would have flagged, ask, and wait for the answer. Say plainly which rules can't be checked. Expect only a few that can.

New checks start on trial: they report and block nothing. Don't make one blocking, and don't commit, unless asked.
