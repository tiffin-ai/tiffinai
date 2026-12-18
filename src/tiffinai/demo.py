"""`tiffinai demo`: the real checker on a small project of its own, in a temporary folder.

Nothing here is staged: the edits are written by this code, not by an agent, and every finding comes from
`contribution.make_plan` and `run_plan`, the same calls `tiffinai check` makes. The folder is removed at the
end, and nothing outside it is read or written: no settings, no approvals, no network.
"""

from __future__ import annotations

import os
import shutil
import stat
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable
from pathlib import Path

from .contribution import Report, make_plan, run_plan, summary
from .project import Project

USE_CLOCK = """\
---
id: use-clock
description: Use clock.now() for timestamps, not datetime.now()
paths: ["app/**/*.py"]
why: Tests freeze the clock; datetime.now() makes them flaky.
enforce:
  kind: grep
  pattern: '(?<![\\w.])datetime\\.now\\('
  message: Use clock.now() from app/clock.py.
---
Call `clock.now()` for every timestamp in app code.
"""

NEEDS_MIGRATION = """\
---
id: model-needs-migration
description: A model change comes with its migration
paths: ["app/models/**"]
why: A model change without a migration breaks the next deploy.
enforce:
  kind: change
  require: ["app/migrations/**"]
  message: Changed a model? Add a migration in app/migrations/.
---
Add the migration in the same change as the model.
"""

START = {
    ".context/rules/use-clock.md": USE_CLOCK,
    ".context/rules/model-needs-migration.md": NEEDS_MIGRATION,
    "app/clock.py": "from datetime import datetime\n\n\ndef now():\n    return datetime.now()\n",
    "app/billing/invoices.py": "from datetime import datetime\n\n\ndef stamp(invoice):\n    invoice.sent_at = datetime.now()  # written before the rule\n",
    "app/models/user.py": "class User:\n    name: str\n",
    "app/migrations/0001_users.py": "# creates the users table\n",
}

REFUND_BROKEN = "from datetime import datetime\n\n\ndef issue(refund):\n    refund.issued_at = datetime.now()\n    refund.done = True\n"
REFUND_FIXED = "from app import clock\n\n\ndef issue(refund):\n    refund.issued_at = clock.now()\n    refund.done = True\n"
USER_WITH_EMAIL = "class User:\n    name: str\n    email: str\n"
MIGRATION = "# adds users.email\n"


class DemoError(RuntimeError):
    """The demo could not run on this computer."""


def _git(root: Path, *args: str) -> None:
    """Git for the demo's own commits only, with no global or system settings: a signing key or a hook of
    yours must not run on a throwaway folder, and a missing user.name must not stop it."""
    env = dict(
        os.environ,
        GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1",
        GIT_AUTHOR_NAME="Tiffin AI demo", GIT_AUTHOR_EMAIL="demo@example.invalid",
        GIT_COMMITTER_NAME="Tiffin AI demo", GIT_COMMITTER_EMAIL="demo@example.invalid",
    )
    try:
        proc = subprocess.run(["git", *args], cwd=root, env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True)
    except OSError as error:
        raise DemoError("The demo needs Git. Install it, then run `tiffinai demo` again.") from error
    if proc.returncode:
        raise DemoError(f"git {args[0]} failed: {proc.stderr.strip()}")


def _write(root: Path, files: dict[str, str]) -> None:
    for rel, text in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(text.encode("utf-8"))  # \n on every system, as the rules' patterns expect


def _remove(folder: Path) -> None:
    """Git marks its objects read-only, which stops a plain rmtree on Windows."""

    def again(func, path, _info):
        os.chmod(path, stat.S_IWRITE)
        func(path)

    if sys.version_info >= (3, 12):
        shutil.rmtree(folder, onexc=again)
    else:
        shutil.rmtree(folder, onerror=again)


def _check(project: Project) -> Report:
    """`tiffinai check --base HEAD`: what the change adds, compared with the last commit."""
    plan = make_plan(project, base="HEAD")
    return run_plan(plan, lambda _rule: False)  # the demo's rules run no commands


Say = Callable[..., None]


def _show(say: Say, report: Report) -> None:
    why = {c.id: c.why for c in report.plan.chunks}
    for v in report.result.violations:
        say(f"    {v}", fg="red")
        if why.get(v.rule_id):
            say(f"      Why: {why[v.rule_id]}")
    say(f"    {summary(report)}", fg="red" if report.failed else "green")


def run(say: Say, keep: bool = False) -> int:
    """Run both scenarios and return the exit code: 0 when every step came out as it should."""
    started = time.perf_counter()
    folder = Path(tempfile.mkdtemp(prefix="tiffinai-demo-"))
    ok = True
    try:
        root = folder / "shop"
        root.mkdir()
        project = Project(root.resolve())
        _git(root, "init", "-q")
        _write(root, START)
        _git(root, "add", "-A")
        _git(root, "commit", "-q", "-m", "A small shop with two project rules")

        say("Tiffin AI demo: a throwaway project in a temporary folder. Your files and settings are not touched.")
        say("No agent or model is used: the edits below are written by the demo, and checked by the real checker.\n")

        say("1. A review comment that kept coming back", bold=True)
        say('   "Please use clock.now() here, not datetime.now()." It is now a rule in .context/rules/use-clock.md:\n')
        for line in USE_CLOCK.strip().splitlines():
            say(f"     {line}", dim=True)
        say("\n   app/billing/invoices.py already calls datetime.now(). It was written before the rule, so it is left alone.")

        say("\n2. A new change calls datetime.now() in app/billing/refunds.py", bold=True)
        _write(root, {"app/billing/refunds.py": REFUND_BROKEN})
        say("   $ tiffinai check", dim=True)
        broken = _check(project)
        _show(say, broken)
        say("    app/billing/invoices.py:5 still calls datetime.now(), and is not flagged: that line is not new.", dim=True)
        ok &=broken.failed and [(v.file, v.line) for v in broken.result.violations] == [("app/billing/refunds.py", 5)]

        say("\n3. The change uses clock.now() instead", bold=True)
        _write(root, {"app/billing/refunds.py": REFUND_FIXED})
        say("   $ tiffinai check", dim=True)
        fixed = _check(project)
        _show(say, fixed)
        ok &= not fixed.failed and not fixed.result.violations and not fixed.nothing

        say("\n4. A rule about what a change leaves out: a model change needs a migration", bold=True)
        _write(root, {"app/models/user.py": USER_WITH_EMAIL})
        say("   app/models/user.py gets a new field, and no migration.", dim=True)
        say("   $ tiffinai check", dim=True)
        missing = _check(project)
        _show(say, missing)
        ok &= missing.failed and [v.rule_id for v in missing.result.violations] == ["model-needs-migration"]

        say("\n5. The migration is added", bold=True)
        _write(root, {"app/migrations/0002_user_email.py": MIGRATION})
        say("   $ tiffinai check", dim=True)
        done = _check(project)
        _show(say, done)
        ok &= not done.failed and not done.result.violations and not done.nothing
    except (DemoError, OSError, RuntimeError, ValueError) as error:
        say(f"The demo could not run: {error}", fg="red")
        return 2
    finally:
        if keep:
            say(f"\nThe demo project is kept in {folder}. Delete it when you are done.")
        else:
            try:
                _remove(folder)
            except OSError:
                say(f"\nCould not remove {folder}; delete it yourself.", fg="yellow")

    if not ok:
        say("\nThe checker did not answer as the demo expected. Please report it: "
            "https://github.com/tiffin-ai/tiffinai/issues", fg="red")
        return 1
    say(f"\nDone in {time.perf_counter() - started:.1f}s. Every finding above came from the same checker as `tiffinai check`.")
    say("\nReady to try this in your repository?", bold=True)
    say("  cd your-project")
    say("  tiffinai init        # set up rules and agent hooks; says what it adds")
    say("  tiffinai rule add    # write your first rule, step by step")
    say("  tiffinai check       # check what your branch adds")
    return 0
