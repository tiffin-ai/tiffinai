# The review comment you keep writing

> Please use `clock.now()` here, not `datetime.now()`.

Write it down once, as a rule. From then on Tiffin AI checks the lines you add, as you save:

> **refunds.py, line 5:** Use clock.now() from app/clock.py.
>
> Why: Tests freeze the clock; datetime.now() makes them flaky.

**Only new lines count.** Code that was there before the rule is left alone, and so is code you only move.

**A rule is one Markdown file** in your repository, reviewed like code:

```yaml
id: use-clock
paths: ["app/**/*.py"]
why: Tests freeze the clock.
enforce:
  kind: grep
  pattern: '(?<![\w.])datetime\.now\('
  message: Use clock.now().
```

You don't have to know this format: a form writes it for you.

**It works by itself.** No AI assistant, account or API key is needed. If you use Claude Code or Codex, they can get the same rules.
