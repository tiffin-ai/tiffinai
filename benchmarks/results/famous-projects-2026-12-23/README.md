# Tiffin AI on well-known projects, 2026-12-23

Three tests on public projects that don't use Tiffin AI. No model, no agent runs and no cost: only reads from GitHub through `gh`. Code at Tiffin AI 0.13.1.

## 1. Do the checks flag the right lines? (`pull_requests.py`)

21 rules that 16 projects wrote in their own instructions for coding agents, each made a pattern check, were run by Tiffin AI's own checker on up to 100 of each project's newest merged pull requests. The rules were chosen before any pull request was read. A rule counts only for pull requests opened after the project last changed that line of its instructions.

| | |
| --- | ---: |
| Pull requests read | 1,520 |
| Pull requests that changed files a rule was about | 1,027 |
| Flagged | 7 |
| Real, read by hand | 4 (dotnet/runtime 3, calcom/cal.com 1) |
| False alarms | 3 (prisma/prisma 2, oven-sh/bun 1) |
| Matched by a plain search of the added lines | 20 |
| Broken in the first commit and put right before the merge | 0 |

The 13 pull requests that only a plain search matches are lines that were moved or edited in place, which Tiffin AI doesn't count as new. `findings.json` has each finding and why it was judged as it was.

**What it shows:** on real code the checks are quiet, and mostly right when they speak. **What it doesn't show:** that they catch much. These projects rarely break these rules, and some check them already: the instructions of Airflow and Next.js name checks of their own. Seven findings are too few to give a precision, or to compare pull requests that say an agent helped (354) with the rest.

**Limits.** Merged pull requests have been through review. First commits may have been rewritten before anyone saw them. GitHub leaves out the patch of very large files (341 of 17,722 files), and only the first 100 files of a pull request were read (39 had more). One person judged the findings.

**Exploratory, tried after the result above was known:** "changed source? change a test too". Of 583 pull requests with more than one commit, 114 had no test in the first, and 19 of those got one before they were merged. As a rule for everyone it would mostly flag changes that reviewers accepted without a test.

## 2. Do mined rules catch later review comments? (`mining.py`)

No. From the older half of the newest 2,000 review comments of each of 6 projects (Django, Home Assistant, Airflow, pandas, Saleor, Grafana), `tiffinai mine` drafted 6 rules. They caught 0 of 2,096 later comments, and flagged 281 of the later pull requests' new lines, none with a comment about it. Most drafts were for common words such as `app` and `values`. Comments that keep coming back and that a pattern can check are rare in these projects. Smaller projects without linters may differ; that was not measured. The comments aren't kept here, and a later run reads newer ones.

## 3. Do projects write rules for agents? (`instructions.py`)

48 of 60 well-known projects had an `AGENTS.md`, `CLAUDE.md` or `copilot-instructions.md`; in 3 of them the longest is under 500 bytes. The 60 were picked by hand, not sampled. `instructions.json` has the sizes.

## Run it again

```bash
uv run python benchmarks/results/famous-projects-2026-12-23/pull_requests.py   # 3-5 minutes; prints "Exact match with findings.json"
uv run python benchmarks/results/famous-projects-2026-12-23/instructions.py
uv run python benchmarks/results/famous-projects-2026-12-23/mining.py
```
