# Rule files

Each file in `.context/` holds one idea:

```markdown
---
id: db-migrations
description: How to write and change database migrations
type: rule            # rule | concept | procedure | reference
scope: path           # path | global
priority: must        # must | should | info
tags: [database, migrations]
paths: ["app/migrations/**"]
links: [db-schema-overview]
why: Rollbacks depend on every migration having a working down step.
enforce: {kind: grep, pattern: "DROP TABLE", message: "Migrations must be reversible", mode: trial}
---
Write reversible migrations. Never edit a migration that is already merged to main.
```

## Checks

With `enforce`, a rule is checked by code instead of being sent to agents as text.

| Field | |
| --- | --- |
| `kind: grep` | `pattern` is a regular expression that new lines must not match, one line at a time |
| `kind: lint` or `script` | `cmd` is a command; any exit code but 0 is a problem. `{files}` becomes the changed files it is about |
| `message` | What to do about it. Shown at the line |
| `mode: trial` | Report, block nothing. Default: `block` |

The rule's `why` is shown with the problem, so write it for someone who has never seen the project.

**Only new lines count.** For `grep` rules that covers moved, re-indented and edited lines that matched before. Code that comes from a place the rule is not about is new to it: a block moved in is checked, and a file renamed in is checked as a whole. Moves within the rule's `paths`, or out of them, are not flagged.

**When a command fails,** everything it reported is shown:

| The error is | Then |
| --- | --- |
| on a new line | It blocks |
| in a changed file, on a line that was there before or was only moved within the rule's `paths` | It is listed under "On lines you did not change, please look", and doesn't block |
| anywhere else, or has no place: another file, a crash, no output | It blocks. Nobody can tell that the change didn't cause it |

With `mode: trial` nothing blocks. An error can be placed if its line starts with `file:12: message` or `file(12): message`, so let your linter print that (for ruff: `--output-format concise`). Indented lines below an error, such as the code it is about, are shown with it, unless they start with a file and a line number of their own. Lines that only count, such as "Found 3 errors", are left out. A wrapper such as `make` or `npm run` adds lines of its own that can't be placed, so name the tool itself in `cmd`.

**Which files.** `paths` are globs with `**`, `*`, `?` and `{a,b}`. A check without `paths` is about every text file except `.context/` itself.

**Commands need a yes** from each person on their own computer, and from the workflow file in CI. See [the README](../README.md#commands-that-rules-run).

### Writing a good pattern

1. Replay it: `tiffinai replay --pattern '...' --paths 'src/**'`. Read what it flags, not only how often.
2. Narrow it until what is left are real problems. `(?<!def )name\(` skips the definition, `name\((?!.*safe=True)` skips a correct call.
3. If it flags nothing, try it on a line you know is wrong. A pattern that never matches looks just like a rule nobody breaks.
4. Put it in a file with `mode: trial`, and take that out later.

Quote patterns with single quotes in YAML: in double quotes every backslash has to be doubled.

`tiffinai replay` reads the last 200 commits that aren't merges, checks each on the lines it added, and shows no author names: it is about the rule, not about people. Commands can't be replayed.

## What agents are sent

Rules without `enforce` are text for coding agents.

`.context/core.md` is sent with the first prompt of a session. Keep it under ~300 tokens.

Other rules are sent in two cases:

- the agent opens or edits a file that matches their `paths`. `must` rules come first, then those about that part of the repo, up to about 1,500 tokens per file; the rest come with the next file they match;
- the task's words match them: two words shared with the rule, or one in its description, id or tags.

The `get_context` tool, `route` and `explain` have no open files to go by, so they use the files you name and the map's top three instead.

A rule with neither `paths` nor `scope` counts as `global` and is sent on every task. Instruction files (CLAUDE.md, AGENTS.md and similar) never appear on the map, since the agent already has them.

Files whose names start with `_` are never loaded, which is handy for drafts. `tiffinai init` writes two samples this way (`_example-small-functions.md`, `_example-no-breakpoints.md`): copy one to a name without the `_` to use it.

## Starting from an existing CLAUDE.md

After `tiffinai init`, hooks and MCP read the project's instruction files themselves and follow their changes. They leave the files alone, skip unsafe ones, and give each agent only what it doesn't read by itself: Claude Code reads `CLAUDE.md`, `.claude/rules/`, and `AGENTS.md` where no `CLAUDE.md` is beside it or the `CLAUDE.md` includes it (`@AGENTS.md`, or a link). Codex reads the `AGENTS.md` at the top of the project. MCP tools and the commands see all of it. Use `tiffinai init --no-auto-import` to turn this off.

To create editable `.context/` drafts, use the explicit import commands:

```bash
tiffinai import --dry-run   # show what it would write
tiffinai import             # write the chunks under .context/imported/
```

`import` reads `CLAUDE.md`, `AGENTS.md`, `.cursorrules`, `.cursor/rules/` and `.claude/rules/` (or the files you name) and splits them without calling a model:

- One chunk per section. A section over ~300 tokens is split at its sub-headings, then between paragraphs and bullets.
- In a file with no sections, one chunk per bullet.
- The opening text and short setup or test notes go into `core.md`, but only while it is still the starter file.
- Type, priority and `paths` are guessed. Headings say most: rules under "Testing" go with the repo's test files, "GraphQL" with its `graphql` folders, "Code style" with its source files. Rules about commits or reviews fit no file, so they get no paths. A file the text names becomes a path only if the rule is clearly about it: "Hooks (`hooks.py`) must never raise", "When you change `money.py`, ...", "Never edit `schema.py`". A file that is only mentioned, as in "Every change needs a test; `conftest.py` has a fixture", does not. When that isn't clear, the rule gets no paths, and the output and the file say which files it names. Without paths a rule comes with prompts about its subject: add paths if it is about those files, or `scope: global` if it always applies. A nested `packages/api/CLAUDE.md` applies to `packages/api/**`. Cursor `globs` and `alwaysApply` carry over.
- Duplicate text across files is imported once. Files that `tiffinai export` wrote are skipped, and so are lines that only point to another instruction file ("All guidance lives in AGENTS.md. Read it first."), which would send the agent back to the whole file.

The output is a draft. Review each file and use `tiffinai build` to validate it. Hooks and MCP refresh the rule index on their next use.

Imports record a fingerprint of the source alongside the generated draft. If that source changes or goes missing, Tiffin AI reports it once. Preview a refresh with `tiffinai import --dry-run --force -- AGENTS.md`, then remove `--dry-run` to apply it. Regular import keeps existing chunks. With `--force`, review the overwritten chunks and any old drafts whose source sections were removed or renamed. An imported core can be regenerated when it is still as written and all of its sources are included. Update a hand-edited core yourself. Imports from older versions get a fingerprint when you explicitly reimport them.

If you cut imported text out of `CLAUDE.md` to avoid sending it twice, you will also get the source change notice. Keep the reviewed rules that now live in `.context/`.
