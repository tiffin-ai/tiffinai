# Model routing (experimental)

Tiffin AI can say how big a task is likely to be, and which model and effort it needs, within limits you set. It works this out on your computer from the task's words, the files it names or the map predicts, the rules for those files and the paths you protect. No model is asked, and nothing leaves your computer.

**It only recommends.** A hook can add context to a prompt and can block, but it can't change the model of a conversation that is already running, so Tiffin AI never changes a model behind your back. Applying a recommendation needs an agent that takes a model when it starts, such as `claude --model <model> --effort <level>`; see [What each agent supports](#what-each-agent-supports).

```bash
tiffinai labs route "Add pagination to the users endpoint"
tiffinai labs route "Modify payment authorization" --model claude-opus-5-5 --json
```

```text
Tiffin AI: routing recommendation

  Agent              Claude Code
  Your ceiling       maximum model, max effort (mode: off)
  Complexity         standard (certainty medium, a heuristic)
  Risk               none found
  Recommended        standard: claude-sonnet-5-5, effort medium

  Why:
    Feature (endpoint, pagination) suggests standard.

  Recommendation only: nothing was changed.
```

## How big is the task?

| Complexity | Model tier | Effort | Examples |
| --- | --- | --- | --- |
| trivial | economy | low | fix a typo, rename a variable |
| simple | economy | low | update the docs, add a test |
| standard | standard | medium | add pagination, add an endpoint, fix a bug |
| complex | advanced | high | refactor connected modules, investigate a race condition, many files in many folders |
| critical | keep your selection | keep | sign-in, permissions, payments, secrets, cryptography, production, deleting data, protected paths |
| unknown | keep your selection | keep | "keep going", "do the above": nothing to go on |

- **Short is not small.** "fix authentication" is three words and critical.
- **Narrow words need company.** "session" alone is not sign-in work ("fix the session timeout in the UI" is standard); "session password" is.
- **The task's subject decides over its verbs.** "Fix the README typo" is trivial, though "fix" usually means a bug.
- **The certainty is a heuristic**: how many signals agreed. It has not been checked against outcomes, so it is not a probability.
- **When unsure, your selection stays.**

For Claude Code the tiers are, by list price: economy `claude-haiku-5-5`, standard `claude-sonnet-5-5`, advanced `claude-opus-5-5`, maximum `claude-fable-5-2` (checked against Claude Code 2.1.345). For the Codex CLI (`--agent codex`) they are `gpt-6-luna`, `gpt-6.2-sol` and `gpt-6.3-astra`, with the effort given as `-c model_reasoning_effort=<level>`: taken from OpenAI's documentation, not run, as Codex wasn't installed where this was written. For any other agent the tier is advice, and no model is named.

## Your limits

```bash
tiffinai labs routing show
tiffinai labs routing set max-model advanced     # economy, standard, advanced or maximum
tiffinai labs routing set max-effort high        # minimal, low, medium, high, xhigh or max
tiffinai labs routing set mode advisory          # off, advisory, shadow, automatic or locked
```

They are kept in your home folder (`~/.tiffinai/settings.json`), for all your projects. **A repository can't change them.** In its `.context/settings.json` it can only add protected paths (`"routing": {"protected_paths": ["**/vault/**"]}`), which make routing more careful. A recommendation never goes above your ceiling.

| Mode | What happens |
| --- | --- |
| `off` (default) | Nothing, unless you run `tiffinai labs route` |
| `advisory` | Each prompt gets a recommendation, shown to you in one line (not to the model), and recorded as counts |
| `shadow` | Recorded as counts only, nothing shown: to collect evidence without changing anything |
| `locked` | Always keep your selection |
| `automatic` | Reserved for sessions Tiffin AI starts itself; the hooks treat it like `off` |

**What is recorded:** for each prompt, the time, the complexity, the risk categories, the recommended tier and effort, and how many files and rules were involved. Never the prompt, file names or rules. It stays in `.tiffinai/routing.db` in the project. `tiffinai labs routing report` sums it up; `tiffinai labs routing reset` deletes it.

## Starting the agent with the right model

A recommendation becomes a choice only when the agent is started with it. Two commands do that, both on Claude Code's documented options, checked against Claude Code 2.1.345.

**Once, for a session:**

```bash
tiffinai labs launch "Fix the typo in the README"     # claude --model claude-haiku-5-5 --effort low "Fix the typo in the README"
tiffinai labs launch --agent codex "Refactor checkout"      # codex -m gpt-6.3-astra -c model_reasoning_effort=high "Refactor checkout"
tiffinai labs launch --agent copilot "Add pagination"       # copilot --model <yours> --reasoning-effort medium -i "Add pagination"
tiffinai labs launch --agent opencode "Add pagination"      # opencode -m <yours> --prompt "Add pagination"
```

It shows the recommendation and the exact command, asks, then starts the agent as usual. From there it is the agent's own session: its screen, permissions, hooks and `--resume`.

**For each request (experimental):**

```bash
tiffinai labs session --auto                # choose the model for each request
tiffinai labs session                       # ask before changing the model
tiffinai labs session --model claude-opus-5-5 --budget-usd 2
```

Each request runs `claude -p`, and the next one goes on with the same conversation (`--resume`), so the agent keeps what was said. After each request it shows the model Claude Code reports it started with ("as asked" when it is the one chosen), the cost so far at API prices, and any action Claude Code refused because it needed your permission. `/escalate` asks the last request again one tier up, once, within your ceiling; `/model <name>` locks a model; `/auto` turns automatic routing on or off; `/usage` shows the cost so far. When you end it, it prints `claude --resume <id>` to go on in Claude Code itself.

Checked by hand on 2026-12-19, in an empty repository: a trivial request ran on `claude-haiku-5-5` at low effort, a standard one in the same conversation on `claude-sonnet-5-5` at medium effort, and the second still knew the first. What it can't do:

- **Ask for your permission mid-request.** In `-p` mode Claude Code refuses anything that would ask (`--permission-prompts none`), and the session lists what was refused. Allow such tools in Claude Code's settings, or use `launch`, which keeps Claude Code's own prompts. No permission mode is ever passed.
- **Change model for free.** A new model can't use the old one's cache, so it reads the whole conversation again. In the check above, the switch cost $0.25 at API prices against $0.01 for the first request: Claude Code's own instructions and tools were 57,000 tokens. So the session changes model only when the task needs another tier, and only in long conversations is it likely to pay off. Whether it does hasn't been measured.
- **Show what you pay.** The cost is what Claude Code reports at API list prices. On a subscription your usage counts against your plan instead.

### Checking each request, and trying again higher

```bash
tiffinai labs session --auto --verify "pytest -q" --auto-escalate
```

With `--verify`, your check runs after each request. A check that fails is run once more: if it passes then, the test is flaky and nothing else happens. Otherwise Tiffin AI decides whose failure it is:

| Outcome | When | Tried again higher? |
| --- | --- | --- |
| agent | the check failed, or the agent ran out of turns or stopped on its own error | yes, with `--auto-escalate`: once, one tier up, within your ceiling |
| environment | the check couldn't run: exit 126 or 127, a missing command, package or file, no network | no |
| permission | Claude Code refused an action it needed | no: allow it, or use `launch` |
| flaky | the check passed on its second run | no |
| provider | a rate limit, an outage or a sign-in problem | no |
| cancelled | you stopped it | no |

A second try is told to look at what is already done. Your changes stay as they are, and no git command is run. Nothing that already happened, such as a command the agent ran, is undone or repeated by Tiffin AI. The cost of every try is counted, the failed one included.

### What it learns

Every request in a session Tiffin AI starts is recorded in the project: its complexity, the model tier it ran on, the outcome, and whether it was tried again higher. Categories and counts only, never the request. Only outcomes your check judged, and only the agent's own failures, count as evidence. Once at least 8 requests of one complexity have run on its recommended tier, and half or more of them failed the check or had to be tried again higher, that complexity is recommended one tier higher in this project, with a note that says why. It never recommends lower, and your ceiling still wins. These are fixed rules, not a trained model, and they haven't been checked against tasks held out from the evidence. `tiffinai labs routing set learning off` turns it off. `tiffinai labs routing report` shows the outcomes and what was learned. `tiffinai labs routing reset` deletes both.

### Budgets

```bash
tiffinai labs routing set budget-daily 5        # US dollars at API list prices; off to remove
tiffinai labs routing set budget-monthly 50
```

What sessions Tiffin AI starts cost, as Claude Code reports it at API list prices, is added up in your home folder. Before each request in `labs session`, or in the VS Code session, Tiffin AI checks your budgets. Once one is used up, the session asks before going on, and the editor gets error -32006. It is not a hard cap: a request that is already running finishes, and can take the total over. Sessions you start yourself aren't counted. On a subscription the figure is not what you pay: your use counts against your plan instead.

### Codex, Copilot CLI and OpenCode

Each command line is built from the options the agent's own `--help` lists. Each was run without signing in, and each accepted the options and stopped only at sign-in: Codex 0.179.0, Copilot CLI 1.0.129 and OpenCode 1.19.6, on 2026-12-19. Signed-in runs haven't been made. What was learned on the way:

- **Codex** takes the model as `-m`, and the effort as the config key `model_reasoning_effort` with `-c`. That key is from OpenAI's documentation; Codex only checks it once signed in. The model names are by list price: `gpt-6-luna`, `gpt-6.2-sol` and `gpt-6.3-astra`.
- **Copilot CLI** takes `--reasoning-effort none|minimal|low|medium|high|xhigh|max`. Its default model, `auto`, refuses an effort, so the effort is given only with a model you have named.
- **OpenCode** takes `-m provider/model`. Its interactive start takes no effort; `opencode run --variant` does.

Which models a Copilot or OpenCode account has depends on the account, so name them yourself, per tier. Until you do, only the effort is given, where the agent takes one:

```bash
tiffinai labs routing set model.copilot.standard claude-sonnet-5.5
tiffinai labs routing set model.opencode.advanced anthropic/claude-opus-5-5
tiffinai labs routing set model.codex.standard off       # back to Tiffin AI's choice
```

The names are kept in your home folder, and checked to be letters, digits and `. _ / : # @ -` only. A repository can't name a model. Only Claude Code has the per-request session (`labs session`): the event formats the others print when signed in haven't been seen yet.

## What each agent supports

```bash
tiffinai labs providers
```

lists the coding agents installed on this computer, their versions, and how each can be given a model and an effort. Each claim says whether it was **verified** against the agent itself or taken from its official **documented** behaviour. Billing (subscription or API key) is shown as unknown: Tiffin AI can't see it, and never guesses.

## What it can't do yet

- Change the model of a running Claude Code or Codex conversation. No supported hook allows it.
- Show that routing saves money. A cheaper model is only cheaper if it finishes the task without extra tries. That needs measured runs, and none have been done.
