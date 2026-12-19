# The engine protocol (experimental)

`tiffinai labs engine` serves Tiffin AI to an editor over stdin and stdout. The VS Code extension uses it. Any other client can too. Everything it answers comes from the same code as the command line: an editor never checks, routes or prices anything on its own, so it can't disagree with `tiffinai check`.

- **Messages.** JSON-RPC 2.0, one message per line, UTF-8, at most 1,000,000 bytes. stdout carries protocol messages only; anything meant for people goes to stderr.
- **Version.** The client first calls `initialize` with `{"protocolVersion": "1.0"}`. The engine answers with its own version and the methods it has. A client that asks for another major version is refused with code -32003.
- **Order.** Requests are answered in order, except `session/send` and `session/escalate`. Those run alongside, so that `$/cancel` (`{"id": <request id>}`) can stop them.
- **Network.** The engine opens no network port. It runs as you, in the project folder it was started in.

## Methods

| Method | Params | Answer |
| --- | --- | --- |
| `initialize` | `protocolVersion` | `protocolVersion`, `engine` (Tiffin AI version), `methods` |
| `project/info` | | root, whether it is set up, delivery, map setting, your routing limits |
| `rules/list` | | the rules in `.context/` (id, source, kind, mode, paths, owner, review_by, why) and broken files |
| `rules/validate` | | errors and warnings, as `tiffinai build` |
| `rules/draft` | `literal` or `pattern`, `message`, `why`, `paths`, `instead`, `id`, `trial` | the rule file `tiffinai rule add` would write, and its warnings; writes nothing |
| `rules/save` | the same | writes it, on trial unless `trial` is false; never over a file that exists |
| `check/file` | `path` | what `tiffinai check <path> --format json` finds on the file's new lines; no command runs |
| `context/preview` | `task` | what the prompt hook would send for it under the project's delivery, with the rules picked and left out |
| `route/recommend` | `task`, `agent`, `model`, `effort`, `map` | the same as `tiffinai labs route --json` |
| `providers/list` | | the same as `tiffinai labs providers --json` |
| `doctor/run` | | the same as `tiffinai doctor --format json` |
| `session/start` | `auto`, `model`, `effort`, `verify` (your check command), `autoEscalate` | `session` id |
| `session/send` | `session`, `prompt`, `override` (go on over budget) | the request's result (model asked for and confirmed, cost so far at API prices, refused actions); `session/event` notifications with `text` while it runs |
| `session/escalate` | `session` | as `session/send`, the last request one tier up |
| `session/close` | `session` | `resume`: the Claude Code session id, to go on with `claude --resume` |
| `shutdown` | | stops running requests; the engine exits after answering |

## Errors

| Code | Meaning |
| --- | --- |
| -32700 | Not JSON |
| -32600 | Not a JSON-RPC 2.0 request |
| -32601 | No such method |
| -32602 | Bad params |
| -32603 | The method failed (details on stderr) |
| -32001 | `initialize` first |
| -32002 | Message too big |
| -32003 | Another major protocol version |
| -32004 | Cancelled |
| -32005 | No such session |
| -32006 | Over your daily or monthly budget (send again with `override`) |
