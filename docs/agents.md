# With coding agents

Besides checking rules, Tiffin AI can give a coding agent context: the text of a rule when the agent first opens a file it is about, and, if you ask for it, a starting map of files that similar past changes touched, learned from your git history. It uses no AI for this, only git and a local index.

**What to expect.** In our tests on open-source projects, the map listed more of the right files than searching the code for the task's words. We have not seen that make an agent's work cheaper, so it is no longer sent with every prompt. Use `tiffinai labs eval map` and `tiffinai labs eval outcome` to see for your own project ([measuring](measuring.md)).

## Setting up

In the repo you want to use it with:

```bash
tiffinai init      # sets up Claude Code and Codex, imports context, and indexes the rules
tiffinai map "users get logged out after the session times out"
```

One setup per repository is enough. Share the generated configuration with teammates who have `tiffinai` on their PATH. Start the agent in the checkout and follow its project trust or hook review prompt if it shows one. Claude Code can list the hooks and MCP server with `/hooks` and `/mcp`. Codex also shows project hook review and MCP status in its client.

Example output of `map`:

```
Files most likely to matter for this task (from git history and code search):
- `app/auth/session.py` (session_expired): changed in 2 similar past changes (e.g. "Fix session timeout bug in login flow")
- `app/auth/login.py` (login_user): changed in 2 similar past changes (e.g. "Fix login redirect after session expiry")
```

To see first which files `init` would create or change, run `tiffinai init --dry-run`. It runs the same setup on copies of those files in a temporary folder, and changes nothing.

After `init`, Claude Code gets the rules automatically. Run `tiffinai init` again to upgrade an earlier setup. Use `--no-codex` to omit Codex configuration, or `--no-auto-import` to use only the rules you maintain in `.context/`.

| When | What is sent | Hook |
| --- | --- | --- |
| You send a prompt | `core.md`, the rules for the whole project and those about the task | `UserPromptSubmit` |
| Claude first opens a file | The rules for such files | `PostToolUse` |
| Claude edits a file | What the enforced rules found on the lines the edit wrote. Problems on other lines of the file are shown too, but block nothing | `PostToolUse` |
| A helper starts | `core.md` and the rules for the whole project | `SubagentStart` |
| Claude is about to stop | What [`change` rules](rules.md#rules-about-the-whole-change) found in the work so far, such as a missing migration. If this turn's edits caused it, Claude keeps working to put it right | `Stop` |

**Only Claude's own work keeps Claude working.** Each prompt starts a turn. When Claude stops, a finding keeps it working only if files Claude edited in this turn set it off: Claude changed a model and wrote no migration. If you changed a model yourself and then asked Claude to change the CSS, Claude is not asked to touch your model. You are shown the finding instead, once in a session. The same goes for an earlier turn's work, and for files changed through shell commands, which no hook sees. When Claude's turn has a finding of its own, it is also told about the others, and asked to leave them to you.

After an edit, the same idea applies to lines: a finding blocks only on a line the edit wrote, as Claude Code reports it (`new_string`, `content`, or the edit's patch). A problem elsewhere in the file, such as one in your unsaved work, is shown but blocks nothing. `Write` replaces the whole file, so every line it writes counts as Claude's.

`tiffinai check` and the GitHub Action are not affected: they check the whole contribution, whoever wrote it.

The `Stop` hook says each finding once in a turn, and never while Claude is already going on because of a stop hook, so an agent that can't put it right can still stop. Everyone with the project's `.claude/settings.json` needs Tiffin AI 0.7.0 or later: older versions don't have this hook, and Claude Code would show their error. From 0.8.0, a hook that a newer version added does nothing in an older one, so later hooks won't need everyone to upgrade first.

## The Claude Code plugin

The plugin has the same hooks and MCP server as `tiffinai init` writes, but you install it once for yourself, not in each project. It needs Tiffin AI 0.16.0 or later: install the command first, with `uv tool install tiffinboxai`. Then, in Claude Code:

```
/plugin marketplace add tiffin-ai/tiffinai
/plugin install tiffinai@tiffin-ai
```

| | `tiffinai init` | The plugin |
| --- | --- | --- |
| Where the hooks are | In the project's `.claude/settings.json`, shared through git | In your own Claude Code |
| Who gets them | Everyone who works on the project and has `tiffinai` | Only you |
| Which projects | The one you run it in | Every project with a `.context/` folder |

You still need rules. `tiffinai init --no-hooks --no-mcp` adds the `.context/` folder and leaves the hooks and the server to the plugin.

- **Both is fine.** Claude Code starts a plugin's hooks as well as the project's own, so the plugin's look first: a hook that the project's `.claude/settings.json` or `.claude/settings.local.json`, or your own `~/.claude/settings.json`, already runs is left to it. Of two servers started with the same command, Claude Code connects only the project's.
- **A project without `.context/`** gets nothing: no rules, no checks, and a server without tools or instructions. The hooks still start and stop again there, which takes a moment on each prompt and file.
- **Without `tiffinai` on the PATH**, the hooks do nothing and show no error, and `/mcp` lists the server as failed. After you install the command, choose Reconnect there: Claude Code otherwise waits 15 minutes before it tries a failed server again.
- **With a version before 0.16.0**, the plugin's hooks do nothing (before 0.8.0, they show an error). Upgrade the command.
- **On Windows**, the hooks need Git Bash, which comes with Git for Windows.

`/plugin uninstall tiffinai@tiffin-ai` takes it out. `tiffinai uninstall` doesn't: it only changes the project.

There is also a smaller plugin, in [`extensions/claude-code-skills/`](../extensions/claude-code-skills/README.md). It has three skills and no hooks or server: `/tiffinai:setup` adds the `.context/` folder once you agree (`tiffinai init --no-hooks --no-mcp`), `/tiffinai:draft-checks` turns your written rules into checks, and `/tiffinai:check` checks the current changes when you ask. It is meant for Anthropic's plugin directory, which takes hooks and local servers only from Verified organizations. If you have the plugin above, you don't need it.

## Taking it out

`tiffinai uninstall` takes out what `init` added for agents: the hook commands in `.claude/settings.json` and `.codex/hooks.json`, and the `tiffinai` MCP server in `.mcp.json` and `.codex/config.toml`, as `init` wrote them. Other hooks, other servers and an entry you changed by hand stay, and it says which. A file left empty is deleted. `--dry-run` shows it first. Your rules in `.context/` stay, and so does the index in `.tiffinai/` unless you add `--index`. It is safe to run again.

It doesn't remove the program: `uv tool uninstall tiffinai` (or `pipx uninstall tiffinboxai`) does. With uv, use the name you installed it by, `tiffinai` or `tiffinboxai`: `uv tool list` shows it. Allowed commands are kept in your home folder until `tiffinai approve --revoke`.

By hand: delete the entries whose command starts with `tiffinai hook` from `.claude/settings.json` and `.codex/hooks.json`, the `tiffinai` server from `.mcp.json` and the `[mcp_servers.tiffinai]` table from `.codex/config.toml`, then `.tiffinai/`.

## Is it working?

`tiffinai init` ends with what it set up, and what the project's rules amount to: how many are guidance for agents, from your instruction files and from `.context/rules/`, and how many are checks, blocking or on trial. Guidance counts only what an agent is sent: sections of `CLAUDE.md` or `AGENTS.md` that every agent already reads by itself are listed apart, as "already read by agents". A long `CLAUDE.md` gives agents a lot of guidance, but checks nothing until you write a rule with a check.

`tiffinai doctor` says it again at any time, with what needs fixing:

- Claude Code and Codex hooks, and the MCP servers, as the project's settings have them: missing, set up by an older version, or there twice. For Claude Code, also whether the [plugin](#the-claude-code-plugin) runs them.
- Whether `tiffinai` is on the PATH, where agents look for it.
- Rules waiting for you to allow their commands (`tiffinai approve`), drafts not in use, and rule files that can't be read.
- Rules whose `review_by` date has passed, with their `owner`, oldest first: each wants someone to keep it with a later date, change it or delete it. `--format json` lists them under the "Review overdue" item's `rules`. An `owner` or `review_by` that can't be used, such as `2027-02-30`, is listed under "Owner or review date ignored". See [who owns a rule](rules.md#who-owns-a-rule).
- Whether the index is up to date with the rule files, and whether automatic refresh is on.

It reads, and changes nothing. It can't tell whether an agent has actually run a hook or trusted the project: "set up" means the settings are there. Claude Code asks you to trust project hooks and approve the MCP server; Codex runs project hooks after you review them with `/hooks`. It exits 0 when nothing needs fixing and 1 otherwise; `--format json` gives the same for scripts.

## The starting map

The agent can ask for the map at any time, with the `map_files` and `get_context` tools. To send it along with every prompt:

```bash
tiffinai settings map on     # or off; kept in .context/settings.json, so it goes for everyone on the project
```

It takes 200 to 500 tokens per prompt. When it is off, its room stays empty: no other rules are sent instead.

## What is sent, and when it is sent again

- **Each agent gets a rule again when its text changes.** This also applies to `core.md` and to restored text after an edit or branch switch. Rules whose text matches what the agent last received stay out of the next message.
- **Removing a rule does not send a notice.** An agent may still have the earlier text in its conversation.
- **Only fully written and flushed output counts as sent.** If a hook stops or its output fails, the next eligible hook retries the rules. Claude Code passes on at most 10,000 characters per hook, so text that exceeds the available room can come in a later hook. A read hint for a long rule counts as delivery of the hint alone.
- **After a compaction** it is all sent again when next needed. `core.md` and the rules for the whole project come back with the next file Claude opens, without waiting for your next prompt.
- **Going back in a conversation** (`/rewind`) is not noticed: a rule that was sent after the point you go back to is not sent again until the next compaction or session.

**Helpers.** [Claude Code starts a helper](https://code.claude.com/docs/en/sub-agents#what-loads-at-startup) with a context of its own. It loads your `CLAUDE.md` there, but not what hooks added to your prompts, so it would know nothing of `core.md`. Tiffin AI sends it that, once. There are two exceptions:

- A **fork** starts with the whole conversation, so it gets only what came after.
- **Explore and Plan** start without `CLAUDE.md`, to keep looking things up cheap. Tiffin AI follows that. They still get the rules for the files they open.

There is nothing to keep up by hand:

- **History is read when the starting map is needed.** The prompt hook (with the map on), MCP's `get_context` and `map_files`, and the CLI map commands then pick up new commits. A rebase or a switch to an unrelated branch triggers a full relearn. `tiffinai learn` still forces one.
- **The map follows the agent's edits.** Once the agent has edited files in a session, later prompts favour files that changed alongside them in the past, and leave out the files it already has.
- **Rules follow the checked-out files.** Hooks and MCP compare `.context/` and, after `init`, supported native instructions. Edits, additions, deletions, pulls, merges and branch switches take effect on the next use. A fresh clone builds its local index on first use. `tiffinai build` is available for manual validation.
- **Broken or unsafe rule files are skipped.** The agent is asked to tell you about each problem once per checkout. Helpers are not told, as you don't see what they read. Until the file is mended, no edit counts as fully checked in `tiffinai rework`, because nobody can say which files the rule is about. `tiffinai check` lists skipped rules in its “Not checked” results, and `tiffinai build` reports validation errors each time you run it.

**With the map on, describe the change in your prompt.** The map is built from your words, so "the jobs page still shows removed vacancies" gets a good one. "Continue with my Jira tickets", "keep going" or "do the above" have nothing to go on: Tiffin AI then adds no map, rather than guessing from words like "remaining", "parts" or "keep". For ticket-driven work, paste the ticket's title and summary, or tell the agent to call the `get_context` tool with each ticket's summary once it has read it.

## How much is sent

```bash
tiffinai settings delivery balanced   # kept in .context/settings.json, so it goes for everyone on the project
```

The checks run the same whichever you choose, and the MCP tools still answer what the agent asks. Only what the hooks send by themselves changes. Budgets are in tokens, at 4 characters each.

| Delivery | With a prompt | When a file is opened | A file opened again |
| --- | --- | --- | --- |
| `legacy` (default) | 1,500: `core.md`, the map if it's on, and the rules (500 of it kept for the map even when it's off) | 1,500 of rules for that file | Brings rules for it that didn't fit before |
| `comprehensive` | 3,000 | 3,000 | Nothing new |
| `balanced` | 1,000 | 600 | Nothing new |
| `minimal` | 600, and only rules of priority `must` | 300, `must` only | Nothing new |
| `enforcement-only` | Nothing (the map, if it's on) | Nothing | Nothing |

"Nothing new" means: once an agent has had a file's rules, opening or editing that file again sends nothing until those rules change. Rules that didn't fit come with the next file they cover, and the agent can ask for any rule with `expand`. A helper, and the agent after its conversation was compacted, start again.

`legacy` stays the default until measurements show another does as well. On the sessions in `benchmarks/context_overhead.py` the rules fit every budget, so `balanced` and `comprehensive` send what `legacy` does; `minimal` sends about half. Where there are many rules for the files an agent opens, the difference is larger: replaying the hook events of 10 real Saleor benchmark runs (`benchmarks/replay_hooks.py`), with Saleor's `AGENTS.md` copied into `.context/` as rules, `balanced` sent 42% less than `legacy` and `minimal` 67% less. Whether the agents did as well with less has not been measured.

## How good is the map on your repo?

```bash
tiffinai labs eval map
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

On Django REST Framework, Saleor and Django, 100 changes each, the map's top 8 held 53-74% of each change's files, against 12-33% for code search: see [the benchmark results](../benchmarks/RESULTS.md#file-prediction-the-map), with how they were measured and their limits.

Options: `-n` (how many changes, default 40), `-k` (map size), `--full-message` (use the whole commit message, an easier test), `--json` (every case, for analysis).

## MCP tools

`get_context`, `map_files`, `expand`, `search`, `check`, and the `context://core` resource.

`check` is available for the whole MCP session, including when enforced rules are first added after the server started. Tiffin AI only recommends calling it at startup if the project already has enforced rules.

### Cursor and Codex

For Codex, `init` registers the server in `.codex/config.toml` and project hooks in `.codex/hooks.json`. Codex runs project hooks only in a trusted project, after you have reviewed them with `/hooks`, and again after they change. Then each prompt gets the rules, as in Claude Code. At the end of a turn, Tiffin AI checks what the work so far adds, and shows you what it found. Codex itself is not told, and the same findings are shown once until they change. Commands that rules run still need your approval with `tiffinai approve`. Feedback after each edit and rework counting are for Claude Code only, and rules are not sent again after Codex compacts a conversation.

For a manual MCP setup, run the server from the checkout and make sure `tiffinai` is on the client's PATH, or set `command` to its absolute executable path. Merge the entry into the existing configuration.

The server is in the [MCP Registry](https://registry.modelcontextprotocol.io) as `io.github.tiffin-ai/tiffinai`, for clients that install servers from there. They start it with `uvx tiffinboxai serve`, which works without installing Tiffin AI first (from 0.15.1). It answers for the project it is started in, once `tiffinai init` has set that project up.

For Cursor, in `.cursor/mcp.json`:

```json
{
  "mcpServers": {
    "tiffinai": { "command": "tiffinai", "args": ["serve"] }
  }
}
```

For manual Codex setup, in a trusted project's `.codex/config.toml`:

```toml
[mcp_servers.tiffinai]
command = "tiffinai"
args = ["serve"]
```

These MCP configurations expose tools the client can choose to call. To write a snapshot in an agent's native instruction format, use `tiffinai export -t cursor` or `tiffinai export -t agents`.

## Security

The text in `.context/` becomes instructions for every agent that works on the repository, so review changes to it like code (`tiffinai init --codeowner @you` adds a CODEOWNERS entry). `tiffinai build` refuses rules that look like they contain secrets or try to override the agent's instructions.
