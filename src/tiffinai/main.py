"""Where the `tiffinai` command starts.

Claude Code runs a hook on every prompt and for every file the agent opens, and waits for it. Loading the whole
command line takes longer than the hooks' own work, so they skip it.
"""

from __future__ import annotations

import sys


def main() -> None:
    if sys.argv[1:] == ["hook", "prompt"]:
        from .hooks import prompt_hook

        sys.exit(prompt_hook())
    if sys.argv[1:] == ["hook", "post-edit"]:
        from .hooks import file_hook

        sys.exit(file_hook())
    if sys.argv[1:] == ["hook", "subagent-start"]:
        from .hooks import helper_hook

        sys.exit(helper_hook())
    if sys.argv[1:] == ["hook", "stop"]:
        from .hooks import stop_hook

        sys.exit(stop_hook())
    if sys.argv[1:] == ["hook", "codex-prompt"]:
        from .hooks import prompt_hook

        sys.exit(prompt_hook(agent="codex"))
    if sys.argv[1:] == ["hook", "codex-stop"]:
        from .hooks import codex_stop_hook

        sys.exit(codex_stop_hook())
    if len(sys.argv) == 3 and sys.argv[1] == "hook" and not sys.argv[2].startswith("-"):
        # A hook from a newer version, committed by a teammate who upgraded first. An error here would
        # reach the agent, and exit 2 would block it: a hook this version doesn't know does nothing.
        sys.exit(0)

    from .cli import main as command_line

    command_line()
