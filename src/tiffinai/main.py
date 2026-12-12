"""Where the `tiffinai` command starts.

Claude Code runs a hook on every prompt and after every edit, and waits for it. Loading the whole
command line takes longer than the hooks' own work, so they skip it.
"""

from __future__ import annotations

import sys


def main() -> None:
    if sys.argv[1:] == ["hook", "prompt"]:
        from .hooks import prompt_hook

        sys.exit(prompt_hook())
    if sys.argv[1:] == ["hook", "post-edit"]:
        from .hooks import post_edit_hook

        sys.exit(post_edit_hook())

    from .cli import main as command_line

    command_line()
