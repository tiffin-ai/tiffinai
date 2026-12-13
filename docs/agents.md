# With coding agents

Besides checking rules, Tiffin AI can give a coding agent context: a starting map of files that similar past changes touched, learned from your git history, and the text of a rule when the agent first opens a file it is about. It uses no AI for this, only git and a local index.

**What to expect.** In our tests on open-source projects, the map listed more of the right files than searching the code for the task's words. We have not seen that make an agent's work cheaper. Use `tiffinai eval map` and `tiffinai eval outcome` to see for your own project ([measuring](measuring.md)).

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

After `init`, Claude Code gets this context automatically: the map with each prompt (a `UserPromptSubmit` hook), and the rules for a file when Claude first opens it (a `PostToolUse` hook), which also runs enforced rules after every edit. If you set up an earlier version, run `tiffinai init` again to update the hook. There is nothing to keep up by hand:

- **New commits are picked up on their own.** The prompt hook, the MCP tools and `map`/`route`/`explain` read any commits added since the last run. A rebase or a switch to an unrelated branch triggers a full relearn. `tiffinai learn` still forces one.
- **The map follows the agent's edits.** Once the agent has edited files in a session, later prompts favour files that changed alongside them in the past, and leave out the files it already has.
- **Nothing is repeated.** Each rule, and `core.md`, is sent once per session. If Claude Code compacts the conversation, they are sent again when next needed.
- **Rules are the exception:** run `tiffinai build` after you change `.context/`.

**Describe the change in your prompt.** The map is built from your words, so "the jobs page still shows removed vacancies" gets a good one. "Continue with my Jira tickets" has nothing to go on: Tiffin AI then adds no map, rather than guessing from words like "remaining" or "parts". For ticket-driven work, paste the ticket's title and summary, or tell the agent to call the `get_context` tool with each ticket's summary once it has read it.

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

`check` is offered only when the project has enforced rules. Claude is also told not to call `get_context` for a prompt that already came with the map. Both exist because every needless call costs a turn.

## Security

The text in `.context/` becomes instructions for every agent that works on the repository, so review changes to it like code (`tiffinai init --codeowner @you` adds a CODEOWNERS entry). `tiffinai build` refuses rules that look like they contain secrets or try to override the agent's instructions.
