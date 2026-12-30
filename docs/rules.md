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
owner: "@ana"         # optional: who answers for the rule
review_by: 2027-06-30 # optional: when someone should look at it again
enforce: {kind: grep, pattern: "DROP TABLE", message: "Migrations must be reversible", mode: trial}
---
Write reversible migrations. Never edit a migration that is already merged to main.
```

## Writing a rule with `tiffinai rule add`

`tiffinai rule add` writes the file for you. In a terminal it asks:

```text
What should the rule do?
  1. Stop a call or a piece of text, such as datetime.now()
  2. Stop anything that matches a regular expression
  3. Ask for another file to change too: a migration, a test, a changelog entry
  4. Guide agents only: nothing is checked
  5. Start from a template
```

then what to stop, where (globs such as `app/**/*.py`), what to use instead, why it matters, an id, an optional owner and review date, and whether to start on trial (the default). It shows the file before saving it, saves it only if you say yes, and offers to [replay](#writing-a-good-pattern) it on your last 200 commits.

- **A literal is matched as written.** `datetime.now()` becomes `(?<![\w.])datetime\.now\(`: regular-expression characters are escaped, a call written `name()` is found with any arguments, and a name at either end must be the whole name, so `mydatetime.now()` and `x.datetime.now()` are not found. Use `--pattern` for a regular expression of your own.
- **It is checked before it is saved**, by the same validation as `tiffinai build`: an invalid regular expression, one that matches an empty line (and so every line), an id another rule has, a date that isn't real, paths outside the project, and secrets or text aimed at agents are refused. A path or `require` that matches no file is a warning.
- **It never overwrites a file.** It writes nothing until you say yes, so stopping it with Ctrl+C leaves nothing behind.
- **It only writes `grep`, `change` and guidance rules.** A rule that runs a command needs a person to read that command: write it by hand and allow it with `tiffinai approve`.

In a script, or anywhere without a terminal, it asks nothing: give the answers as options, and it stops with exit code 2 and the missing option's name if one is missing.

| Option | |
| --- | --- |
| `--literal TEXT` / `--pattern REGEX` | What to find in new lines |
| `--paths GLOB` | Which files it is about (repeatable) |
| `--require GLOB` | Makes a `change` rule: these files must change too (repeatable). `--literal` or `--pattern` then limits it to new lines that match |
| `--guidance --text TEXT` | Guidance for agents, nothing checked |
| `--instead TEXT` / `--message TEXT` | What to use instead, or the whole message of a finding |
| `--why TEXT` | Why it matters: shown with each finding (required) |
| `--id`, `--description`, `--owner`, `--review-by` | |
| `--block` | Block from the start instead of starting on trial |
| `--dry-run` | Show the file, save nothing |
| `--yes` | Ask nothing, even in a terminal: use the options given, and save |
| `--replay N` | Replay on N past commits after saving (200 by default; 0 skips it) |

### Checks from the rules you already wrote

Your `CLAUDE.md`, `AGENTS.md`, Cursor or Copilot instructions hold rules, and some of them can be checked. Tiffin AI has no model, so your own agent finds them. Ask it:

> Run `tiffinai suggest` and follow it.

1. `tiffinai suggest` prints what to do: which files to read, what a check can and can't decide, and the format. It is the same for every agent, and is sent only when you ask for it.
2. The agent writes its drafts to a file that git ignores and runs `tiffinai suggest --drafts FILE`. **Nothing is saved.** For each draft you see what it flags, how many of your last 200 commits it would have flagged, and the lines.
3. You pick. `tiffinai suggest --drafts FILE --add ID` saves those, on trial: they report, and block nothing.

A draft is refused, with the reason, when:

- its `quote` isn't in the project's instructions word for word, so an agent can't add rules of its own;
- the check misses its own example of a broken line (`bad`), or flags its example of a good one (`good`);
- its paths match no file, its id is taken, or another rule checks the same;
- it would run a command: those are written by hand and allowed with `tiffinai approve`.

| Draft field | |
| --- | --- |
| `id`, `quote`, `message` | Required. `quote` is the rule, copied from the instructions |
| `pattern` or `literal` | What new lines must not contain |
| `require` | Files that must change too when `paths` do: a `change` rule |
| `frozen: true` | No new line at all in `paths`, for files nobody edits here. Not for files that a command builds and people commit: a check can't tell a rebuild from an edit |
| `paths` | Which files it is about. Required, except with `require`. Globs can't leave files out |
| `bad`, `good` | Lines that break the rule and lines that don't. Required with a `pattern` or `literal` |
| `why` | Shown with each finding. Default: the quote |

`-n` sets how many past commits to try (0 for none), and `--drafts -` reads the drafts from stdin.

**What to expect.** Most rules need judgment and stay guidance; many are about commands, commits or pull requests, which these checks don't see. Read what the drafts flag in your history before you keep one: a pattern can be right in its two examples and still wrong in your code.

### Templates

`tiffinai rule add <name>` starts from a template and asks only where it should apply (`--paths` in a script). It always starts on trial. `tiffinai rule list --templates` lists them; `--json` adds each one's example change, the fix and its limits.

| Template | For | What it asks |
| --- | --- | --- |
| `use-clock` | Python | `clock.now()`, not `datetime.now()` |
| `no-breakpoints` | Python | no `breakpoint()` or `pdb` left in |
| `no-focused-tests` | JavaScript, TypeScript | no `.only` or `fit` left in tests |
| `no-console-log` | JavaScript, TypeScript | no `console.log` in application code |
| `no-print` | Python | the logger, not `print()` |
| `new-field-needs-migration` | Django | a new model field comes with its migration |
| `prisma-schema-needs-migration` | Prisma | a schema change comes with a migration |
| `new-code-needs-test` | Python | a new function comes with a change in `tests/` |
| `changelog-entry` | Any | a code change comes with a `CHANGELOG.md` line |

They are the rules of the same name in the [rule library](https://tiffinai.dev/rules), which is checked against them, and each is tested on its own example change and fix.

`tiffinai rule list` lists the project's rules: what each checks, whether it blocks or is on trial, its paths and owner, and the files that can't be read.

## Who owns a rule

A check that nobody looks after goes stale, and a stale check teaches people to ignore the others. Two optional fields name who looks after a rule and when:

| Field | |
| --- | --- |
| `owner` | Who answers for the rule: a person such as `"@ana"`, or a team such as `payments`. YAML keeps `@` for itself, so quote a name that starts with it |
| `review_by` | The date, written `YYYY-MM-DD`, by which someone should look at the rule again: keep it and set a later date, change it, or delete it |

`tiffinai build` warns when either is wrong: an empty or list `owner`, an unquoted `owner: @ana`, or a `review_by` that isn't a real date, such as `2027-02-30`. The warning names the rule, the field and the value. A wrong field is ignored, as if it weren't there, and the rule and its check still work: a typo in a reminder shouldn't switch a check off. `tiffinai doctor` lists these too, under "Owner or review date ignored", until they are fixed.

`tiffinai check` puts the owner after each finding, as `(owner: @ana)`, and in the summary page of the GitHub Action. `--format json` has `owner` in each violation, `null` for a rule without one.

`tiffinai doctor` lists the rules whose `review_by` date has passed, oldest first, with their owners, and counts them as something to fix, so it exits 1, as it does for an owner or date it had to ignore. `--format json` lists them under the "Review overdue" item's `rules`, each with `id`, `owner`, `review_by` and `source`. A passed date changes nothing else: `check`, the Action and the hooks find and block what they did before.

## Checks

With `enforce`, a rule is checked by code instead of being sent to agents as text.

| Field | |
| --- | --- |
| `kind: grep` | `pattern` is a regular expression that new lines must not match, one line at a time |
| `kind: lint` or `script` | `cmd` is a command; any exit code but 0 is a problem. `{files}` becomes the changed files it is about |
| `kind: change` | When the rule's `paths` change, a file in `require` must change too. Optional `pattern`: only when new lines in those files match it. See [rules about the whole change](#rules-about-the-whole-change) |
| `message` | What to do about it. Shown at the line |
| `mode: trial` | Report, block nothing. Default: `block` |
| `fix` | Optional, for `kind: grep`: what an editor may offer to put there instead. See [a fix for the line](#a-fix-for-the-line) |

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

**Commands need a yes** from each person on their own computer, and from the workflow file in CI. On Windows a command's program is looked for on the PATH only, never in the project's folder, unless the command names a batch file or program at the top of the project, such as `lint.cmd`. See [the README](../README.md#commands-that-rules-run).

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

### A fix for the line

A `grep` rule can say exactly what to put in place of what it finds:

```yaml
enforce:
  kind: grep
  pattern: '(?<![\w.])datetime\.now\('
  message: Use clock.now() from app/clock.py.
  fix: {find: "datetime.now(", replace: "clock.now("}
```

`find` and `replace` are two texts, taken as written: no regular expression, no line breaks. An empty `replace` takes the text out.

- **It is offered only where it is certain.** The text is on the flagged line exactly once, and the rule no longer flags the line afterwards. Otherwise the finding comes without a fix, and `message` says what to do.
- **Nobody applies it but you.** The VS Code extension offers it on the finding, and you can undo it there. `tiffinai check`, the hooks, the MCP server and the GitHub Action change no code and don't mention it. `--format json` has it with each finding, as `"fix": {"before": ..., "after": ...}` with the whole line, or `null`.
- **It changes that text and nothing else.** It adds no import, so `clock.now(` may still need one.
- **A fix that can't work never costs you the check.** `tiffinai build` warns that it "is ignored; the check still runs" when it isn't two texts, has a line break, replaces a text with itself or, as far as it can tell without trying a slow pattern, with something the rule still flags, or is on a rule of another kind.
- **Older versions** of Tiffin AI (before 0.15) ignore the field and check the rule as before.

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

The best first rule is a comment your reviewers have already written three times. `tiffinai mine` finds those comments for you. It reads your pull requests' inline review comments, groups the ones that keep coming back, and shows the evidence for each: which pull requests, when, on which files, and the reviewers' own words.

```bash
tiffinai mine                         # this clone's GitHub repository: upstream, else origin
tiffinai mine --write                 # also save each finding about code as a draft rule
tiffinai mine --repo acme/app --limit 3000
tiffinai mine --from comments.json    # comments saved earlier, e.g. to work offline
tiffinai mine --json                  # findings and themes for a script
```

`mine` reads the newest inline review comments on the repository's pull requests (1,000 by default) with the GitHub CLI, so `gh` must be installed and signed in. A saved export for `--from` comes from `gh api --paginate repos/OWNER/NAME/pulls/comments`. After that, everything happens on your computer. Nothing calls a model, so the same comments always give the same result.

### What it shows

Here is `mine` on a small project, with made-up comments:

```text
Read 11 review comments from acme/app: 10 by maintainers, 3 about code on the line they were left on.

1. datetime.now(): 3 comments in 3 pull requests, 2026-03-01 to 2026-05-09 (#19, #15, #12)
   Reviewers said: "Please use clock.now() here."
   Named instead: clock.now()
   Pattern: (?<![\w.])datetime\.now\(   Paths: app/billing/**/*.py
   Replay: would have flagged 3 of the last 5 commits; 3 lines match today.

These are leads, not rules. `--write` saves each as a draft in .context/rules/_<id>.md,
which is never loaded until you rename it. Read the quotes, narrow the pattern, then replay it.

Came back in other words. These name no code, so no pattern was drafted:

1. newline end file: 4 comments in 3 pull requests, 2026-06-02 to 2026-07-08 (#47, #44, #41)
   Reviewers said: "No newline at EOF here."; "Same, newline at end of file"; "Please add a newline at the end of this file"
   Files: app/billing/totals.py, web/package.json, docs/setup.md, config/app.yml
   Might fit: a `lint` or `script` rule: a command such as your formatter or linter, or a small script, e.g. one that checks each file ends with a newline.

2. agent note commit: 2 comments in 2 pull requests, 2026-06-25 to 2026-07-15 (#49, #45)
   Reviewers said: "Agent notes again: don't commit these"; "These are your local agent notes, please don't commit them"
   Files: notes/agent-scratch.md, notes/agent-plan.md
   Might fit: add these files to `.gitignore`, or a `script` rule whose command fails when such files are in `{files}`.
```

It found two kinds of result:

| | Findings | Themes |
| --- | --- | --- |
| What they are | Comments that name the same code, such as `datetime.now()` | Comments that say the same thing in other words, such as "missing newline at end of file" |
| Pattern | Drafted from that code, and replayed on your history | None: there is no code to match |
| `--write` | Saves a draft rule in trial mode | Saves nothing. `mine` says what kind of rule might fit |

The "Thanks, looks good" comment and a reply were also read. Neither came back, so neither is shown.

### Which comments count

A comment counts when:

- it is the first in its thread, not a reply, and not from a bot;
- a reviewer wrote it: a maintainer, as GitHub says, or someone who commented on 3 pull requests or more (GitHub calls an organisation's members whose membership is private contributors). `--everyone` counts all comments, but never replies or bots.

A finding or theme needs comments from 2 pull requests or more (`--min-prs`). The same comment written five times on one pull request still counts as one pull request.

### Findings: comments about the same code

A comment is about code when it names code that is on the line it was left on, in backticks or as a call: "use `clock.now()`, not `datetime.now()`" on a line that calls `datetime.now()`. A comment with a suggested change also counts for the call the change takes away. Snippets and words every language has (`if`, `None`, `self`) don't count.

For each finding, `mine` shows the pull requests and dates, the reviewers' shortest comment, the code they named alongside it, a pattern, and the folder and file type the comments were in. When the comments are about this clone's repository, it also replays the pattern on the last 200 commits (`-n`; `--no-replay` to skip it).

Findings are leads, not rules: the pattern is literal and may be too wide or too narrow. `--write` saves each as `.context/rules/_<id>.md`, in trial mode, with the evidence and up to three quotes under it. Files that start with `_` are never loaded, so nothing reaches an agent until you have read the draft, written its `why`, and renamed it. Quotes are other people's words, which is one more reason to read them first.

### Themes: the same comment in other words

Most review comments name no code. They are prose: "missing newline at end of file", "please add a newline at the end", "no newline at EOF".

`mine` compares the first lines of the comments that are not in a finding. It leaves out stop words such as "the", "please" and "this", makes plurals singular, and makes a few spellings one: "EOF" is "end of file", "directory" is "folder". Comments that share two words or more are one theme. The pair of words said in the most pull requests is taken first, with every comment that says it, then the next, so each comment is in one theme at most.

A theme shows the words its comments share, the pull requests and dates, up to three of the reviewers' first lines, the files they were left on, and what kind of rule might fit:

| The comments are about | Might fit |
| --- | --- |
| formatting: newlines, whitespace, indentation, typos | a `lint` or `script` rule that runs your formatter or linter, or a small script |
| files that shouldn't be committed | `.gitignore`, or a `script` rule whose command fails when such files are in `{files}` |
| something missing: tests, docs, a changelog entry | a `change` rule |
| anything else | guidance in `.context/rules/`: a rule without `enforce` whose `paths` cover those files, so agents are told before they write them |

A theme never gets a pattern, because there is no code to match, and `--write` saves nothing for it. Two shared words can be a coincidence, so read the quotes before you write the rule.

### From a theme to a rule

Take the newline theme above. A small script checks what the reviewers kept asking for. Save it as `scripts/check_newline.py`:

```python
"""Fail for each file that doesn't end with a newline, on its last line."""
import sys

bad = 0
for path in sys.argv[1:]:
    with open(path, "rb") as f:
        data = f.read()
    if data and not data.endswith(b"\n"):
        print(f"{path}:{len(data.splitlines())}: no newline at the end of the file")
        bad += 1
sys.exit(1 if bad else 0)
```

Then the rule, `.context/rules/files-end-with-newline.md`:

```markdown
---
id: files-end-with-newline
description: Text files end with a newline
paths: ["**/*.{py,md,yml,yaml,json,toml}"]
why: Without it, the next line added to the file shows as a change to the last line too.
enforce:
  kind: script
  cmd: python scripts/check_newline.py {files}
  message: Add a newline at the end of the file.
  mode: trial
---
Reviewers asked for this in 3 pull requests (#41, #44, #47), found with `tiffinai mine`.
```

`{files}` becomes the changed files that match `paths`. The script prints `file:line: message`, so the problem is shown on the file's last line. Once you take out `mode: trial`, it blocks only when the change wrote that line: a file that already had no newline at the end is shown, not blocked. Run `tiffinai approve` to allow the command on your computer, and see [commands that rules run](../README.md#commands-that-rules-run) for CI. If your formatter already does this, such as Prettier or ruff, run it instead.

For the files that shouldn't be committed, add them to `.gitignore` first: that stops the mistake before anyone makes it. For a theme that no command can check, such as "name new files after their folder", write guidance that agents get when they work on those files:

```markdown
---
id: file-names-match-folder
description: Name new files after the folder they are in
paths: ["src/components/**"]
why: People find a component by its folder name, and an index.tsx in every folder makes editor tabs and search results hard to tell apart.
---
Name a component's main file after its folder: `src/components/Button/Button.tsx`, not `src/components/Button/index.tsx`.
```

### When nothing comes back

`mine` says how many comments it read, how many reviewers wrote, and what to try next: `--everyone` if no comment was a reviewer's first one, `--limit` if it stopped at the limit, and otherwise writing the first rule by hand, from a comment you keep writing. [Turn a review comment into a rule](../README.md#turn-a-review-comment-into-a-rule) shows how.

Expect a few findings and themes from a thousand comments. Many comments ask for something no check can do, and on busy open-source projects bots now write many of the inline comments.

### JSON

`--json` prints `source`, `read` (comments read), `kept` (by reviewers), `about_code`, and two lists:

- `findings`: each with `id`, `code`, `pattern`, `paths`, `comments`, `pull_requests`, `instead`, `first`, `last`, `message`, `quotes` and `replay`;
- `themes`: each with `words`, `comments`, `pull_requests`, `files`, `first`, `last`, `said` (the reviewers' first lines), `pattern` (always `null`), `might_fit` (`lint`, `script`, `change` or `guidance`), `suggestion` and `quotes`.

## Starting from an existing CLAUDE.md

After `tiffinai init`, hooks and MCP read the project's instruction files themselves and follow their changes. They leave the files alone, skip unsafe ones, and give each agent only what it doesn't read by itself. MCP tools and the commands see all of it. Use `tiffinai init --no-auto-import` to turn this off.

- Claude Code reads `CLAUDE.md` and `.claude/rules/`. It [reads an `AGENTS.md`](https://code.claude.com/docs/en/memory#agents-md) only if there is no `CLAUDE.md`, `.claude/CLAUDE.md` or `CLAUDE.local.md` beside it or at the top of the project, or if one of those includes it (`@AGENTS.md` anywhere in its text, or through another `CLAUDE.md` or `AGENTS.md` it includes, or a link). So with a `CLAUDE.md` at the top, it skips `packages/pay/AGENTS.md`, and Tiffin AI sends those rules when Claude opens a file in `packages/pay/`. This goes by Claude Code's default: if you set its "Project instructions" to read both kinds of file, it gets such rules twice. Tiffin AI doesn't see everything Claude Code looks at. A `CLAUDE.md` in a folder above the project, or in the subfolder you start a session in, also stops Claude Code from reading `AGENTS.md`: those rules are not sent. An `AGENTS.md` included through some other file, such as `docs/ai.md`, is sent although Claude has it.
- A rule that stands in several folders goes to each of them. Claude Code reads the `CLAUDE.md` of a subfolder only when it works there, and a file in `.claude/rules/` with `paths` only for those. So a rule it has from `packages/ship/CLAUDE.md` is still sent for `packages/pay/` if the `AGENTS.md` there has it too. In one session each rule is sent once. Two rules are the same if their text and their reason are, but for bullets, heading levels, bold, backticks, line breaks and a final full stop.
- Only a real link to `AGENTS.md` counts as one. Where git can't make links, as on Windows without Developer Mode, it writes `CLAUDE.md` as a text file with the one line `AGENTS.md`, and that line is [all Claude Code sees](https://code.claude.com/docs/en/memory#share-one-file-with-other-coding-tools). Tiffin AI then sends the rules, and doesn't take the line for one. An `@AGENTS.md` in `CLAUDE.md` works everywhere.
- Codex reads the `AGENTS.md` at the top of the project.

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
- Duplicate text across files is imported once, with the `paths` of the first file that has it: if other folders have the rule too, add theirs. Files that `tiffinai export` wrote are skipped, and so are lines that only point to another instruction file ("All guidance lives in AGENTS.md. Read it first."), which would send the agent back to the whole file.

The output is a draft. Review each file and use `tiffinai build` to validate it. Hooks and MCP refresh the rule index on their next use.

Imports record a fingerprint of the source alongside the generated draft. If that source changes or goes missing, Tiffin AI reports it once. Preview a refresh with `tiffinai import --dry-run --force -- AGENTS.md`, then remove `--dry-run` to apply it. Regular import keeps existing chunks. With `--force`, review the overwritten chunks and any old drafts whose source sections were removed or renamed. An imported core can be regenerated when it is still as written and all of its sources are included. Update a hand-edited core yourself. Imports from older versions get a fingerprint when you explicitly reimport them.

If you cut imported text out of `CLAUDE.md` to avoid sending it twice, you will also get the source change notice. Keep the reviewed rules that now live in `.context/`.
