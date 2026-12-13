# With coding agents

Besides checking rules, Tiffin AI can give a coding agent context: the text of a rule when the agent first opens a file it is about, and, if you ask for it, a starting map of files that similar past changes touched, learned from your git history. It uses no AI for this, only git and a local index.

**What to expect.** In our tests on open-source projects, the map listed more of the right files than searching the code for the task's words. We have not seen that make an agent's work cheaper, so it is no longer sent with every prompt. Use `tiffinai eval map` and `tiffinai eval outcome` to see for your own project ([measuring](measuring.md)).

## Setting up

In the repo you want to use it with:

```bash
tiffinai init      # creates .context/, hooks and the MCP server, indexes the rules, learns the git history
tiffinai import    # optional: bring in an existing CLAUDE.md or AGENTS.md
tiffinai map "users get logged out after the session times out"
```

`import` is described in [rules.md](rules.md#starting-from-an-existing-claudemd). Example output of `map`:

```
Files most likely to matter for this task (from git history and code search):
- `app/auth/session.py` (session_expired): changed in 2 similar past changes (e.g. "Fix session timeout bug in login flow")
- `app/auth/login.py` (login_user): changed in 2 similar past changes (e.g. "Fix login redirect after session expiry")
```

After `init`, Claude Code gets the rules automatically. If you set up an earlier version, run `tiffinai init` again to update the hooks.

| When | What is sent | Hook |
| --- | --- | --- |
| You send a prompt | `core.md`, the rules for the whole project and those about the task | `UserPromptSubmit` |
| Claude first opens a file | The rules for such files | `PostToolUse` |
| Claude edits a file | What the enforced rules found | `PostToolUse` |
| A helper starts | `core.md` and the rules for the whole project | `SubagentStart` |

## The starting map

The agent can ask for the map at any time, with the `map_files` and `get_context` tools. To send it along with every prompt:

```bash
tiffinai settings map on     # or off; kept in .context/settings.json, so it goes for everyone on the project
```

It takes 200 to 500 tokens per prompt. When it is off, its room stays empty: no other rules are sent instead.

## What is sent, and when it is sent again

- **Everything is sent once** to each agent. What it already has takes no room from what it doesn't.
- **Only what went out counts as sent.** If a hook is stopped or fails halfway, its rules come next time. Claude Code passes on at most 10,000 characters per hook, so what doesn't fit comes with the next file, and a rule of more than about 5,000 characters is replaced by a line that says where to read it.
- **After a compaction** it is all sent again when next needed. `core.md` and the rules for the whole project come back with the next file Claude opens, without waiting for your next prompt.
- **Going back in a conversation** (`/rewind`) is not noticed: a rule that was sent after the point you go back to is not sent again until the next compaction or session.

**Helpers.** [Claude Code starts a helper](https://code.claude.com/docs/en/sub-agents#what-loads-at-startup) with a context of its own. It loads your `CLAUDE.md` there, but not what hooks added to your prompts, so it would know nothing of `core.md`. Tiffin AI sends it that, once. There are two exceptions:

- A **fork** starts with the whole conversation, so it gets only what came after.
- **Explore and Plan** start without `CLAUDE.md`, to keep looking things up cheap. Tiffin AI follows that. They still get the rules for the files they open.

There is nothing to keep up by hand:

- **New commits are picked up on their own.** The prompt hook (with the map on), the MCP tools and `map`/`route`/`explain` read any commits added since the last run. A rebase or a switch to an unrelated branch triggers a full relearn. `tiffinai learn` still forces one.
- **The map follows the agent's edits.** Once the agent has edited files in a session, later prompts favour files that changed alongside them in the past, and leave out the files it already has.
- **Rules are the exception:** run `tiffinai build` after you change `.context/`.

**With the map on, describe the change in your prompt.** The map is built from your words, so "the jobs page still shows removed vacancies" gets a good one. "Continue with my Jira tickets" has nothing to go on: Tiffin AI then adds no map, rather than guessing from words like "remaining" or "parts". For ticket-driven work, paste the ticket's title and summary, or tell the agent to call the `get_context` tool with each ticket's summary once it has read it.

## How good is the map on your repo?

```bash
tiffinai eval map
```

This scores the map on your own history. Each recent commit is a test: its subject line is the task, and the files it edited are the answer. The map sees only what existed before that commit: earlier history, and the code at its parent. On one 127-commit TypeScript repo:

```text
                                files found   at least one
  Tiffin AI map, top 8                70.1%          90.0%
  code search alone, top 8            41.1%          47.5%

After the agent has edited one of the files (17 changes of 2+ files), share of the rest it lists:
  using what the agent is working on       41.1%
  from the task text alone                 36.3%
```

Options: `-n` (how many changes, default 40), `-k` (map size), `--full-message` (use the whole commit message, an easier test), `--json` (every case, for analysis).

## MCP tools

`get_context`, `map_files`, `expand`, `search`, `check`, and the `context://core` resource.

`check` is offered only when the project has enforced rules. Claude is also told not to call `get_context` for rules that the hooks send anyway. Both exist because every needless call costs a turn.

## Security

The text in `.context/` becomes instructions for every agent that works on the repository, so review changes to it like code (`tiffinai init --codeowner @you` adds a CODEOWNERS entry). `tiffinai build` refuses rules that look like they contain secrets or try to override the agent's instructions.
