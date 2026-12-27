# Tiffin AI

**Your project's rules, checked as your coding agent works, before you push and on pull requests.**

[Tiffin AI](https://tiffinai.dev) is a free, open source command-line tool. You write each project rule once, in a Markdown file in your Git repository. Tiffin AI gives Claude Code and Codex the rules, and checks the lines each change adds: after each edit Claude Code makes with its editing tools, at the end of each Codex turn, before you push, and on pull requests. The checks need no model, API key or account.

This package installs it. The code is published as [`tiffinboxai`](https://pypi.org/project/tiffinboxai/), and this one only depends on it, so either name works:

```bash
uv tool install tiffinai
# same as
uv tool install tiffinboxai
```

The command is `tiffinai`. To see a rule catch a mistake, without touching a project:

```bash
tiffinai demo
```

**You get the latest version of the tool**, whatever this package's own version number says: `tiffinai --version` shows it. See [getting started](https://tiffinai.dev/docs/start), the [source code](https://github.com/tiffin-ai/tiffinai), and [what each name is](https://tiffinai.dev/about).
