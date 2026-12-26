# The checks run on your computer

The extension shows what the `tiffinai` command finds. The command is free and open source. Your code is not sent anywhere.

With [uv](https://docs.astral.sh/uv/), which brings its own Python if yours is too old:

```bash
uv tool install tiffinai
```

With pip, on Python 3.10 or later:

```bash
pip install tiffinboxai
```

For pip and pipx the package is called `tiffinboxai`; the command it installs is `tiffinai`. You also need Git.

If pip answers `externally-managed-environment`, as on many Linux systems and with Homebrew, use uv or `pipx install tiffinboxai`.

**Afterwards** the extension finds the command by itself. You don't have to reload VS Code.

**Not found?**

- In a virtual environment, the command is only on that environment's PATH, and VS Code doesn't look there. Install it with uv, or set its path: run **Tiffin AI: Install or Update tiffinai** and choose the file.
- Check in a terminal with `tiffinai --version`. This extension needs 0.12 or later; 0.15 shows everything.
