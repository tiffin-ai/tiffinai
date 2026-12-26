# The engine protocol (experimental)

`tiffinai labs engine` serves Tiffin AI to an editor over stdin and stdout. The VS Code extension uses it. Any other client can too. Everything it answers comes from the same code as the command line: an editor never checks, routes or prices anything on its own, so it can't disagree with `tiffinai check`.

- **Messages.** JSON-RPC 2.0, one message per line, UTF-8, at most 1,000,000 bytes. stdout carries protocol messages only; anything meant for people goes to stderr.
- **Version.** The protocol is 1.1. The client first calls `initialize` with the version it speaks, such as `{"protocolVersion": "1.1"}`. A client that asks for another major version is refused with code -32003.
- **What there is.** `initialize` answers with `methods`: every method this engine has. Ask that list, not the version of Tiffin AI, whether something is there. Methods and fields may be added within 1.x, so ignore fields you don't know. Engines of protocol 1.0 (Tiffin AI 0.12 to 0.14) have fewer methods, and send only the older fields of `rules/list`, `rules/draft`, `rules/save` and `check/file`; what they sent is still sent.
- **Order.** Requests are answered one after the other, in order. Only `session/send` and `session/escalate` run alongside, so that `$/cancel` (`{"id": <request id>}`) can stop them.
- **Slow work.** There is no cancelling a check or a replay inside an engine. A client that wants to stop slow work, or to keep quick answers quick while it runs, starts a second engine for it and ends that process. The VS Code extension does this for `check/changes`, `rules/replay`, `playground/test` and the like. An engine keeps nothing that would be lost, but for its sessions.
- **Network.** The engine opens no network port. It runs as you, in the project folder it was started in.

## What it may do

- **Commands.** Only `check/changes` with `runCommands: true` runs the commands of a project's rules, and only those you allowed on this computer with `tiffinai approve`. Change a command, or a file it names, and it doesn't run until you allow it again. No method allows a command: that is for a person in a terminal, who has read it. In CI, where nobody is there to ask, none runs.
- **Files.** Only `rules/save` and `suggest/add` write in the project: new files in `.context/rules/`, never over one that is there. To change a rule, a client asks `rules/draft` or `rules/mode` for the new text and changes the file itself, so that people can undo it in their editor. `context/preview`, `insights/get` and `route/recommend` may refresh the index in `.tiffinai/` of a project that has one; before `tiffinai init` they use a temporary folder. `rules/validate` builds that index, as `tiffinai build` does.
- **Paths.** Files are named from the project's root, with `/`. A client may also send absolute paths. A path outside the project, also through a link, is refused with -32602. Rule files are read only from `.context/`, and never through a link.
- **Text.** Rules, file names, messages and the output of commands come from the project. Show them as text, never as markup.

## Methods

### The project

| Method | Params | Answer |
| --- | --- | --- |
| `initialize` | `protocolVersion` | `protocolVersion`, `engine` (Tiffin AI version), `methods` |
| `project/info` | | `root`, `initialized` (it has a `.context/`), `git`, `delivery`, `map_with_prompts`, and your `routing` limits (`mode`, `max_model`, `max_effort`). `set_up`: it has rules or an index |
| `init/preview` | `hooks`, `mcp`, `codex` (each true unless false), `autoImport` | what `tiffinai init` would do, as `init --dry-run`: `ok`, `root`, `changes` (`action` create or change, `path`, `why`) and `notes`; or `ok: false` and `error`. Writes nothing |
| `doctor/run` | | the same as `tiffinai doctor --format json`: `version`, `status`, and `sections` of `items` (`label`, `status`, `detail`, `fix`, sometimes `rules`) |
| `insights/get` | `days` (30) | what was counted on this computer in the last days: `rework` (as `tiffinai rework --json`), `overhead` (estimated tokens a session gets, and what transcripts say it got), `usage` (totals of Claude Code's transcripts), and `errors` for a part that can't be read. Numbers and rule ids only: no prompt, no code, no file names |
| `shutdown` | | stops running requests; the engine exits after answering |

### Rules

| Method | Params | Answer |
| --- | --- | --- |
| `rules/list` | | `rules` in `.context/`, and `broken`: files that can't be read, each with its reason. A rule has `id`, `source`, `kind` (guidance, grep, change, lint or script), `mode` (block, trial, or null for guidance), `paths`, `owner`, `review_by`, `overdue`, `why`, `description`, `priority`, `message`, `pattern`, `require`, `command`, and `allowed`: whether you allowed its command here, null without one |
| `rules/validate` | | `errors` and `warnings`, as `tiffinai build` |
| `rules/forFile` | `path` | `rules`: every rule's `id`, whether it `applies` to the file by the test the checks use, and `why`, such as "matches app/**/*.py" |
| `rules/read` | `source` | one rule file for a form: `source`, `text`, `fields` ([below](#a-rule-as-a-form)), `editable`, and `reason`. `editable` is true only if the form can write the file again and lose nothing. Otherwise `reason` names what it would lose, such as a comment or `priority`: open the file instead. `fields` is null for what a form can't show at all, such as a rule that runs a command |
| `rules/draft` | the fields of a rule, `replaces` | the rule file `tiffinai rule add` would write, and what is worth knowing first: `ok`, `id`, `path`, `text`, `pattern`, `warnings`, and `files` (`matched` of `of` project files, some as `examples`). With `replaces`, a rule file: its new text, with the same id. When it can't be a rule: `ok: false`, `error`, and `field`, the one it is about or "". Writes nothing |
| `rules/save` | the fields of a rule | writes a new rule file, on trial unless `trial` is false: `ok` and `path`, or `ok: false`, `error` and `field`. Never over a file that exists |
| `rules/mode` | `source`, `mode` (block or trial) | the rule file's `text` with only its mode changed, and the text `before`; comments, quotes and line endings stay. `ok: false` and `error` where that can't be done safely. Writes nothing |
| `rules/replay` | `id`, or `rule` (the fields of one that isn't saved), `n` (200, at most 1000) | the rule against the last `n` commits, as `tiffinai replay`: `commits` read, `relevant` ones that touched its files, `flagged` (the newest 50, with 5 lines each), `flagged_total`, `lines_total`, `today` and `today_files` (matches in the code as it is), `whole` (one finding for each commit, not lines), and `notes` on what this can't tell. Matches are not proven mistakes |
| `approvals/list` | | `commands`: every rule that runs one, with `id`, `description`, `command`, `files` (of the project, that decide what it does) and `state`: allowed, waiting, or changed since you allowed it. Hidden characters are written out |

### Checks

| Method | Params | Answer |
| --- | --- | --- |
| `check/file` | `path` | what `tiffinai check <path>` finds on the file's new lines, as it is on disk. No command runs, so it is safe on every save |
| `check/changes` | `paths`, `base`, `rulesFrom` (here, base or a branch), `whole` (all of each file, not only new lines), `runCommands` | what `tiffinai check` finds in the whole change, or in the files and folders named, and `untracked`: those of its `files` that git doesn't track yet |

Both answer with [a report](#a-report). When there is nothing to compare with (no git repository, no such branch, no common history), that is a report too: `not_checked`, with the reason in `note`.

### Templates, trying a rule, suggestions

| Method | Params | Answer |
| --- | --- | --- |
| `templates/list` | | `templates` of `tiffinai rule add`: `id`, `description`, `stacks`, `why`, `limits`, `rule` (its fields), `before`, `bad` and `good` (files by path), `matches` (files here that its paths match), `suggested` (what was counted that speaks for it, or ""), and `in_project`: the rule that does this here already |
| `playground/examples` | | `examples`: `id`, `title`, `rule`, and the files `before`, `after` (a change that breaks the rule) and `fixed`, with `limits` |
| `playground/test` | `rule` (its fields), `before`, `after` (files by path) | the real checker on that change in a throwaway repository: `ok`, `outcome`, `would_block`, `summary`, `violations`, `new_lines`, `matches` (every line the pattern finds, `flagged` or not, and the `reason`) and `warnings`; or `ok: false`, `error` and `field`. It is stopped when a pattern takes too long. Nothing of your project is read or changed |
| `suggest/brief` | | for "ask your agent to draft checks": the instruction `files` it would read, the `existing` checks, `drafts_file`, `drafts_exist`, and the `prompt` to give it |
| `suggest/test` | `text` or `file`, `n` | the drafts, tested as `tiffinai suggest --drafts` does: `suggestions` (`id`, `quote`, `source`, `problem`, `flags`, `warnings`, `rule`, `text`, `past`, `noisy`) and `guidance`. Saves nothing |
| `suggest/add` | `ids`, `text` or `file` | saves the drafts a person picked, on trial, all or none: `saved` |

### Context and routing

| Method | Params | Answer |
| --- | --- | --- |
| `context/preview` | `task` | what the prompt hook would send for it under the project's delivery: `delivery`, `text`, `tokens`, `budget`, `core_tokens`, the `rules` picked, those `left_out` for the budget and those `not_sent`, each with `why`, and the `map`. A preview: nothing was sent to an agent |
| `route/recommend` | `task`, `agent`, `model`, `effort`, `map` | the same as `tiffinai labs route --json` |
| `providers/list` | | the same as `tiffinai labs providers --json` |

### Sessions with Claude Code

| Method | Params | Answer |
| --- | --- | --- |
| `session/start` | `auto`, `model`, `effort`, `verify` (your check command), `autoEscalate` | `session` id, `automatic` |
| `session/send` | `session`, `prompt`, `override` (go on over budget) | the request's result (model asked for and confirmed, cost so far at API prices, refused actions); `session/event` notifications with `text` while it runs |
| `session/escalate` | `session`, `override` | as `session/send`, the last request one tier up |
| `session/close` | `session` | `resume`: the Claude Code session id, to go on with `claude --resume` |

## A rule as a form

`rules/draft`, `rules/save`, `rules/replay` and `playground/test` take a rule as flat fields, and `rules/read` gives them. The client never has to know the file format.

| Field | |
| --- | --- |
| `kind` | `grep`, `change` or `guidance`. Rules that run a command are written by hand |
| `literal` or `pattern` | the text to find, as written, or a Python regular expression. Send one of them. `rules/read` gives both when the pattern was made from a text |
| `require` | for `change`: globs of which one must change too |
| `paths` | globs from the project's root; none: every file |
| `id`, `description`, `why`, `message`, `text` | `text` is what agents are told. Without an `id`, one is made up; without a `description` or `text`, the message is used |
| `trial` | true unless false: a new check blocks nothing until someone says so |
| `owner`, `review_by` | optional |
| `fix_find`, `fix_replace` | optional, for `grep`: [a fix for the line](rules.md#a-fix-for-the-line) |

## A report

`tiffinai check --format json` prints the same, without `untracked`.

| Field | |
| --- | --- |
| `outcome` | what came of it, in one word: see below |
| `complete` | every rule about these files ran to its end, and there was one |
| `summary` | the outcome in a sentence, as the command line says it |
| `violations` | the findings on new lines: `rule_id`, `kind`, `message`, `file`, `line`, `trial`, `why`, `owner`, and `fix` (`before` and `after`, the whole line without its line break) or null |
| `on_unchanged_lines` | what a command reported on lines that were there before. It blocks nothing |
| `unchecked` | the rules that could not be judged: `rule_id`, `source`, `reason` and `detail`. Reasons: `approval` (its command is not allowed here), `whole_change` (it can't be judged on a part), `did_not_finish` (its command stopped early, or this check runs none), `invalid`, and `unreadable` (a broken rule file, which has no id) |
| `files`, `rules` | what was looked at, and the ids of the rules that did |
| `base`, `rules_from` | what it was compared with (`name`, `commit`; null when whole files were named), and whose rules |
| `nothing_checked` | why nothing was checked, or "" |
| `failed`, `not_checked`, `notes` | whether something blocks; `unchecked` as it was before 0.15; and what else is worth knowing |

**Only `passed` is a success.** Show nothing else as one.

| Outcome | |
| --- | --- |
| `findings` | A rule that blocks found something |
| `trial` | Only rules on trial did. Nothing is blocked |
| `passed` | Every rule about these files ran, and none found anything on the new lines |
| `partial` | Nothing was found, but some rules could not run, a rule file can't be read, or a file that was named could not be looked at |
| `no_rules` | No rule has a check |
| `no_changes` | Nothing is new, so there was nothing to check |
| `not_applicable` | No rule is about these files |
| `approval_needed` | Every rule about them runs a command you have not allowed |
| `not_checked` | It could not be checked: see `nothing_checked` and `unchecked`. Also for a file git ignores, as nobody can tell which of its lines are new |

## Errors

What can go wrong with a rule or a check is an ordinary answer (`ok: false`, or `not_checked`). These are for requests that could not be answered:

| Code | Meaning |
| --- | --- |
| -32700 | Not JSON |
| -32600 | Not a JSON-RPC 2.0 request |
| -32601 | No such method |
| -32602 | Bad params, such as a path outside the project |
| -32603 | The method failed (details on stderr) |
| -32001 | `initialize` first |
| -32002 | Message too big |
| -32003 | Another major protocol version |
| -32004 | Cancelled |
| -32005 | No such session |
| -32006 | Over your daily or monthly budget (send again with `override`) |
