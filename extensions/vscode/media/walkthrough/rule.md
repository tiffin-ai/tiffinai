# A rule in three answers

1. **What to stop**, such as `datetime.now()`
2. **What to do instead**, such as "Use `clock.now()`"
3. **Why**, such as "Tests freeze the clock"

Select the code in the editor, right-click, and choose **Create Rule From Selection**. You see the rule file before it is saved.

**It starts on trial.** It reports what it finds and blocks nothing. Watch it for a while, or replay it on past commits to see where it would have fired. When the findings are right, make it blocking.

**Rules can also be about what is missing**, such as "a new model field needs a migration".

**Other ways to start:**

- A template, such as `no-console-log` or `new-code-needs-test`
- Your `CLAUDE.md` or `AGENTS.md`: **Suggest Checks From Instructions** lets your own agent draft checks from it, and you pick which to keep

Some rules need judgment and can't be checked. Write those as guidance: agents get them, and nothing is checked.
