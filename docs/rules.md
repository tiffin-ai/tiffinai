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
| `kind: change` | When the rule's `paths` change, a file in `require` must change too. Optional `pattern`: only when new lines in those files match it. See [rules about the whole change](#rules-about-the-whole-change) |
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

### Rules about the whole change

Many review comments are about what a change leaves out: "this needs a migration", "add a release note", "update the docs". A `change` rule checks that:

```markdown
---
id: new-field-needs-migration
paths: ["app/**/models.py"]
why: A field without a migration breaks the next deploy.
enforce:
  kind: change
  require: ["app/**/migrations/**"]
  pattern: 'models\.\w+(Field|Key)\('
  message: Added a model field? Add its migration.
---
Add the migration in the same pull request as the field.
```

- It applies when a file in `paths` changes. With `pattern`, only when a new line in those files matches it, as in a `grep` rule. Without `paths`, any change counts, e.g. "every pull request needs a `CHANGELOG.md` entry".
- It is met when any file matching `require` (a glob or a list) is added or edited. Deleting one doesn't count.
- The problem is shown on the first matching line, or on the first changed file.
- It is judged on the whole change: in `tiffinai check`, the GitHub Action, and at the end of a Claude Code or Codex turn. Claude Code keeps working to put it right when its own edits in that turn set the rule off; for anything else, you are told instead (see [what Claude Code is asked to fix](agents.md#setting-up)). The edit hook doesn't apply it after each edit, since the other file may simply not be written yet. When you name files, as in `tiffinai check app/models.py`, it says it could not be checked.
- `tiffinai replay` judges each past commit as a change of its own. If the other file often comes in a later commit of the same pull request, replay shows more than a pull request check would.

Start without `pattern` and replay it. If it flags commits that were fine, such as model changes that only touched methods, add a pattern for the lines that really need the other file.

### Writing a good pattern

1. Replay it: `tiffinai replay --pattern '...' --paths 'src/**'`. Read what it flags, not only how often.
2. Narrow it until what is left are real problems. `(?<!def )name\(` skips the definition, `name\((?!.*safe=True)` skips a correct call.
3. If it flags nothing, try it on a line you know is wrong. A pattern that never matches looks just like a rule nobody breaks.
4. Put it in a file with `mode: trial`, and take that out later.

Quote patterns with single quotes in YAML: in double quotes every backslash has to be doubled.

`tiffinai replay` reads the last 200 commits that aren't merges, checks each on the lines it added, and shows no author names: it is about the rule, not about people. `change` rules are replayed too. Commands can't be replayed.

## What agents are sent

Rules without `enforce` are text for coding agents.

`.context/core.md` is sent with the first prompt of a session. Keep it under ~300 tokens. The starter file `init` writes is not sent until you fill it in: its "(fill in, e.g. ...)" lines would only mislead an agent. `tiffinai doctor` says when it is still the starter file.

Other rules are sent in two cases:

- the agent opens or edits a file that matches their `paths`. `must` rules come first, then those about that part of the repo, up to about 1,500 tokens per file; the rest come with the next file they match;
- the task's words match them: two words shared with the rule, or one in its description, id or tags.

The `get_context` tool, `route` and `explain` have no open files to go by, so they use the files you name and the map's top three instead.

A rule with neither `paths` nor `scope` counts as `global` and is sent on every task. Instruction files (CLAUDE.md, AGENTS.md and similar) never appear on the map, since the agent already has them.

Files whose names start with `_` are never loaded, which is handy for drafts. `tiffinai init` writes two samples this way (`_example-small-functions.md`, `_example-no-breakpoints.md`): copy one to a name without the `_` to use it.

## Finding rules in your review comments

```bash
tiffinai mine                 # this clone's GitHub repository: upstream, else origin
tiffinai mine --write         # also save each finding as a draft rule
tiffinai mine --repo acme/app --limit 3000
```

`mine` reads the newest inline review comments on the repository's pull requests (1,000 by default) with the GitHub CLI, so `gh` must be installed and signed in. To work offline or with a saved export, pass `--from comments.json`, a file saved from `gh api --paginate repos/OWNER/NAME/pulls/comments`.

It counts a comment when:

- it is the first in its thread, not a reply, and not from a bot;
- a reviewer wrote it: a maintainer, as GitHub says, or someone who commented on 3 pull requests or more (GitHub calls an organisation's members whose membership is private contributors). `--everyone` counts all comments;
- it names code that is on the line it was left on, in backticks or as a call: "use `clock.now()`, not `datetime.now()`" on a line that calls `datetime.now()`. A comment with a suggested change also counts for the call the change takes away. Snippets and words every language has (`if`, `None`, `self`) don't count.

Comments about the same code in 2 pull requests or more (`--min-prs`) are one finding. For each, `mine` shows the pull requests and dates, the reviewers' shortest comment, the code they named alongside it, a pattern and the folder and file type the comments were in. When the comments are about this clone's repository, it also replays the pattern on the last 200 commits.

Findings are leads, not rules: the pattern is literal and may be too wide or too narrow. `--write` saves each as `.context/rules/_<id>.md`, in trial mode, with the evidence and up to three quotes under it. Files that start with `_` are never loaded, so nothing reaches an agent until you have read the draft, written its `why`, and renamed it. Quotes are other people's words, which is one more reason to read them first.

### Themes: the same comment in other words

Most comments name no code: "missing newline at end of file", "please add a newline at the end", "no newline at EOF". The comments that are not in a finding are compared by their first line's words, with stop words such as "the", "please" and "this" left out, plurals made singular, and a few spellings made one ("EOF" is "end of file", "directory" is "folder"). Comments that share two words or more, in 2 pull requests or more (`--min-prs`), are one theme. Each comment is in one theme at most. Nothing calls a model.

For each theme, `mine` shows the words its comments share, the pull requests and dates, up to three of the reviewers' first lines, the files they were left on, and what kind of rule might fit:

- formatting, such as newlines, whitespace or typos: a `lint` or `script` rule that runs your formatter or linter, or a small script such as an end-of-file newline check;
- files that shouldn't be committed: `.gitignore`, or a `script` rule whose command fails when such files are in `{files}`;
- something missing, such as tests, docs or a changelog entry: a `change` rule;
- anything else: guidance in `.context/rules/`, a rule without `enforce` whose `paths` cover those files, so agents are told before they write them.

A theme gets no pattern, because there is no code to match, and `--write` saves nothing for it: write the rule by hand, as in [turn a review comment into a rule](../README.md#turn-a-review-comment-into-a-rule). Two shared words can be a coincidence, so read the quotes first. `--top` limits findings and themes alike, and `--json` lists themes under `themes`, with `"pattern": null`.

When nothing comes back, `mine` says how many comments it read and how many were reviewers' first comments, and suggests a next step: `--everyone` if none were, `--limit` if it stopped at the limit, and writing the first rule by hand.

Many comments ask for something no check can do. On busy open-source projects, bots now write many of the inline comments. Expect a few findings from a thousand comments, more on a team's own repositories.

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
