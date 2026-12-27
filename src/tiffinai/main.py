"""Where the `tiffinai` command starts.

Claude Code runs a hook on every prompt and for every file the agent opens, and waits for it. Loading the whole
command line takes longer than the hooks' own work, so they skip it.
"""

from __future__ import annotations

import sys
from typing import Callable

from .profiling import step
from .project import trust_only_the_path


def _hook(args: list[str]) -> Callable[[], int] | None:
    """The function for a hook command, loading only its own module."""
    if args == ["hook", "prompt"]:
        from .hooks import prompt_hook

        return prompt_hook
    if args == ["hook", "post-edit"]:
        from .hooks import file_hook

        return file_hook
    if args == ["hook", "subagent-start"]:
        from .hooks import helper_hook

        return helper_hook
    if args == ["hook", "stop"]:
        from .hooks import stop_hook

        return stop_hook
    if args == ["hook", "codex-prompt"]:
        from .hooks import prompt_hook

        return lambda: prompt_hook(agent="codex")
    if args == ["hook", "codex-stop"]:
        from .hooks import codex_stop_hook

        return codex_stop_hook
    if len(args) == 2 and args[0] == "hook" and args[1].startswith("plugin-"):
        from .plugin import EVENTS, PREFIX, plugin_hook

        if (name := args[1].removeprefix(PREFIX)) in EVENTS:
            return lambda: plugin_hook(name)
    if len(args) == 2 and args[0] == "hook" and not args[1].startswith("-"):
        # A hook from a newer version, committed by a teammate who upgraded first. An error here would
        # reach the agent, and exit 2 would block it: a hook this version doesn't know does nothing.
        return lambda: 0
    return None


def main() -> None:
    trust_only_the_path()
    with step("import"):
        hook = _hook(sys.argv[1:])
    if hook is not None:
        sys.exit(hook())
    if sys.argv[1:] == ["labs", "engine"]:  # an editor waits for it, and it needs none of the command line either
        from .engine import start

        start()
        return

    from .cli import main as command_line

    command_line()
