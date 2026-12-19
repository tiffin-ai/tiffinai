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

## What each agent supports

```bash
tiffinai labs providers
```

lists the coding agents installed on this computer, their versions, and how each can be given a model and an effort. Each claim says whether it was **verified** against the agent itself or taken from its official **documented** behaviour. Billing (subscription or API key) is shown as unknown: Tiffin AI can't see it, and never guesses.

## What it can't do yet

- Change the model of a running Claude Code or Codex conversation. No supported hook allows it.
- Show that routing saves money. A cheaper model is only cheaper if it finishes the task without extra tries. That needs measured runs, and none have been done.
- Learn from outcomes. The recommendations come from fixed rules, the same every time.
