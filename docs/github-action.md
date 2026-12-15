# The GitHub Action

It runs `tiffinai check` on a pull request, puts each problem on the line it is about, and writes a summary page for the run. It uses no AI, and needs no secrets.

```yaml
name: Project rules
on:
  pull_request:
permissions:
  contents: read
jobs:
  rules:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v7
        with:
          fetch-depth: 0
          persist-credentials: false
      - uses: tiffin-ai/tiffinai@v0.6.0
```

`fetch-depth: 0` is needed: to know what a pull request adds, git has to know where it started.

Like any action, this one runs code from another repository in yours. Put a full commit hash after the `@` to decide yourself when it changes.

## Settings

| Setting | Default | What it does |
| --- | --- | --- |
| `trial` | `"false"` | `"true"` reports findings without blocking. Setup and execution errors can still fail the run |
| `allow-commands` | `"false"` | `"true"` also runs `lint` and `script` rules |
| `fail-if-empty` | `"true"` | `"true"` fails the run (exit 2) when nothing was checked, for example when no rule applies to the changed files, so a check that checks nothing can't pass unnoticed. A pull request with no changes at all still passes. `trial` wins over it |
| `rules-from` | the base branch | Whose rules: `base`, `here` (the pull request's own) or a branch |
| `base` | the base branch | What to compare with |

On a push instead of a pull request, it checks what the push added, with the rules as they are now.

## Introducing it

1. Add the workflow with `trial: "true"`. Problems show up as warnings.
2. Watch a few pull requests. Fix rules that flag good code, or put single ones on trial with `mode: trial`.
3. Remove `trial`. If you want, make the check required in your branch protection.

The pull request that brings in your first rules is checked with the rules of the branch it goes to, which has none yet. It says "Nothing was checked", which fails the run unless you set `fail-if-empty: "false"` (or `trial: "true"`) for that one pull request.

## Security

**The rules come from the base branch.** A pull request can't weaken the rules it is checked with. It can still change the workflow file, as with every check on the `pull_request` event, so look at changes to `.github/` and `.context/` yourself. `tiffinai init --codeowner @you` adds a CODEOWNERS entry for `.context/`.

**Commands are off unless you turn them on.** With `allow-commands`, the rules' commands run on the pull request's code. Use the `pull_request` event with `contents: read` and keep secrets out of the job.

- With `pull_request_target`, `workflow_run` or `issue_comment`, where the code of strangers would run with your repository's rights, `allow-commands` is refused.
- The command itself comes from the base branch, but a script it runs, such as `tools/lint.py`, is the pull request's copy. If the pull request edits a file the command names, the result says so, and you have to look at it yourself.

**Nothing from a pull request gets into a shell.** File names and settings are passed as data. File names and messages are escaped in annotations and on the summary page.

## Without the action

Any CI system can run the same check:

```bash
git fetch origin main
uvx --from tiffinboxai==0.6.0 tiffinai check --base origin/main --rules-from base
```

`--format json` prints the result for other tools. Each entry in `violations` and `on_unchanged_lines` has the rule's `rule_id`, `file`, `line` and `message`, and its `why`: the reason the rule exists, or `null` if the rule gives none. `--allow-commands` works only where the `CI` environment variable is set.
