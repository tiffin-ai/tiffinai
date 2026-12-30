# Protocol: does Tiffin AI help an agent?

What the next agent runs measure, decided before they are made. **Status: draft. Step 2 was done on 2026-12-30. Paid runs are on hold until the suite has more repositories with rules.** It is frozen by the commit that sets this line to "frozen", before the first paid run of the main study. After that, a change starts a new study.

## The question

Does an agent with Tiffin AI solve as many tasks for less, or break fewer of the project's rules at what extra cost? Nothing measured so far says it does: see [every agent run so far](RESULTS.md#every-agent-run-so-far).

- **Guardrail.** It must not solve fewer tasks. "Materially fewer" is 10 percentage points. The report says *held*, *broken* or *not shown*, and with fewer than 30 tasks it can't say *held*.
- **Main measure.** Cost per solved task: everything a condition spent on its runs, failures included, divided by the number of runs that solved their task. Without one, it is endless, not left out.
- **With rules.** Rules broken per run, on the repositories that have a `rules.yaml`.
- **What a conclusion may rest on**, in this order: tasks solved, cost per solved task, time, tokens. Fewer tokens alone is no result.
- **How small a difference it can see.** If both conditions solve the same tasks, *n* tasks rule out a drop of about 3/*n*: 10 points with 30 tasks, 6 with 50.
- **Also reported.** All spending, tokens, time, requests to the model, tool calls, the largest prompt, whether the project's other tests still pass (Flask, Express and Django REST Framework, whose suites take seconds), runs that hit a limit, and what Tiffin AI added itself: tokens, seconds and disk space. Medians with quartiles, each task's difference, and 95% ranges.

## Conditions

| Name | The agent gets |
| --- | --- |
| `full` | The repository as it is, with its own instruction files. The baseline |
| `full+checks` | The same, with the rules in `rules.yaml` checked by Tiffin AI as the agent works |
| `full+map` | The same, with Tiffin AI's starting map |
| `cut` | Each instruction file cut to its first 500 tokens, without Tiffin AI. The simplest way to send less |

**Not `full+tiffin`**, the setup `tiffinai init` leaves. It sends the agent 0 tokens in every repository here: Flask, Express and FastAPI have no rules to send, and Saleor's are in files that Claude Code already loads by itself. Its runs would be the baseline, plus Tiffin AI's tools in every request and the time of its hooks. `bench run` says what each condition gets, and refuses one that gets nothing unless you ask for the overhead alone (`--overhead`).

So `full+checks` is for repositories with rules and `full+map` for the others. Results from Flask, Express and FastAPI say nothing about rules, and `cut` equals `full` there.

## Tasks

A past commit that changed source and tests. The newest ones are taken, in order, that pass `bench verify`: the commit's tests fail before the change and pass after it, 3 times out of 3 on each side. No task is dropped for its result.

What the agent is asked is the commit's message without its last lines of names and thanks, or, where the linked issue or pull request says better what is wrong, that in our own words without where to fix it (`prompt` and `issue` in `tasks.yaml`: the seven tasks of Flask and Express). Every condition is asked the same.

| Repositories | Tasks | Instruction files | For |
| --- | ---: | --- | --- |
| Flask, Express, FastAPI | 3, 4, 3 | none | The pilot: do the instruments work? |
| Saleor | 10 | yes; 14 rules are scored, 13 of them checked as the agent works | Rules |
| Django, Django REST Framework | 10, 10 | none | The map |

A commit that somebody chooses by hand (`bench verify <repo> --commit <id>`) is allowed in the pilot, not in the main study.

That is 40 tasks in 6 repositories, enough for the map. For rules it is one repository: at least two more with rules of their own come first. Candidates: [modelcontextprotocol/python-sdk](https://github.com/modelcontextprotocol/python-sdk), [axios](https://github.com/axios/axios) and [ESLint](https://github.com/eslint/eslint), which have an `AGENTS.md` with rules a pattern can check, and quick tests.

**The rules must be broken often enough to see a difference.** A check can only prevent what would have gone wrong. On Saleor, 2 of 10 runs of the baseline broke a rule that is checked live ([results](RESULTS.md#four-runs-with-the-checks-on-2026-12-30)): with 20 runs per condition, about four slips. So how often the baseline breaks the rules of a new repository is measured on a few tasks before it goes into the main study. The repositories are chosen by that, never by what Tiffin AI makes of them, and those left out are listed with their numbers.

Not used: **SWE-bench**. Its tasks date from 2012 to 2023, before projects had instruction files, [models can repeat some of its fixes from memory](https://openai.com/index/why-we-no-longer-evaluate-swe-bench-verified/), and its datasets state no licence. **pytest** and **ripgrep** have no instruction files either.

## A run

- Claude Code, headless, with file tools only: no shell, no web. It is the agent whose edits Tiffin AI can check as they are made. The result holds for that agent, version and model only. The pilot uses claude-sonnet-5-5, because all earlier comparisons did and its cost is known.
- The same model by full name, effort, and limits of turns, time and dollars in every condition: 40 turns and 20 minutes for the agent, 10 minutes for the tests. Temperature and seed can't be set in Claude Code: repeats stand in for them.
- It works in its own copy of the commit before the change. Later commits are gone, and the repository's own settings, hooks and skills are removed. The agent runs on this computer; other people's code runs only in Docker, without a network. Nothing it does can reach a production system.
- Started as from a plain terminal: nothing of a Claude Code session or its account goes along, except how to sign in.
- Each condition's setup is committed under the same message, so the repository looks equally clean to the agent in all of them.
- One run at a time. Which condition goes first is drawn, each equally often (`--seed`).
- The real commit's tests judge the work, in a fresh container. The agent never sees them.

## How a run ends

| Result | When | Counts |
| --- | --- | --- |
| Solved | All of the task's tests pass | yes |
| Partial | More pass than before the real change, but not all | yes, as not solved |
| Failed | Anything else | yes, with its cost |
| Infrastructure | The usage limit, a crash of Claude Code or of the setup, or tests that could not be run | no, but listed with its cost |

A run that hit a limit, or whose Tiffin AI broke, is judged by the work it left, so it can be any of the first three. A run stopped at the time limit reports no cost, so it is rebuilt from its messages and marked: about 7% too low on 82 finished runs. Only infrastructure failures are repeated: those of the usage limit by `--resume`, the others with `--redo-failed` too. Then that repeat of the task is done again in every condition, and the first tries stay in the results.

## Steps

1. **Dry run.** `tiffinai labs bench run ... --dry-run` lists the tasks and says what they would cost. Free.
2. **Two tasks.** One run per condition, to check the instruments and the estimate. *Done on 2026-12-30 with Saleor, `full` and `full+checks`: four runs, $0.77 of an estimated $0.86. The instruments work; the checks had nothing to catch.* [Results](RESULTS.md#four-runs-with-the-checks-on-2026-12-30).
3. **Pilot.** 10 tasks on Flask, Express and FastAPI, 2 runs per condition. Its results are not evidence for or against Tiffin AI.
4. **Freeze** this page. Then the main study: 30 to 50 tasks, 3 or more repositories, 3 runs per condition. That is 180 to 300 runs, one at a time: days, not hours. Turn off Claude Code's updates first, as a benchmark can't be resumed with another version.
5. **Publish** `bench export` whole: tasks, one row per run, each task's difference, transcripts, chart, failures. With it, a short report: question, method, result, limits, everything left out. And one task shown under both conditions: the first in the list where they end differently, or else the first. Somebody outside the project repeats a few tasks before any number is used in public.

Every paid step needs a yes from the maintainer to its estimate, `--max-spend` and `--max-usd-per-run`. What the hooks and the MCP server send doesn't change between the runs of one study, and no change to them is made to improve its scores.
