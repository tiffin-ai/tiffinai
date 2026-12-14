"""Smoke-test the PyPI CLI from CI or an isolated local tool installation."""

import os
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory


def run(cwd, *args, status=0, contains=None):
    result = subprocess.run(
        args, cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        text=True, encoding="utf-8", errors="replace", timeout=60,
    )
    print(result.stdout, end="")
    if result.returncode != status or (contains and contains not in result.stdout):
        raise AssertionError(f"{args} returned {result.returncode}; expected {status} and {contains!r}")
    return result.stdout


def smoke():
    expected_version = os.environ["TIFFINAI_SMOKE_VERSION"]
    bin_dir = os.environ.get("UV_TOOL_BIN_DIR")
    exe_name = "tiffinai.exe" if os.name == "nt" else "tiffinai"
    cli = str(Path(bin_dir).resolve() / exe_name) if bin_dir else exe_name

    with TemporaryDirectory(prefix="tiffinai-pypi-") as folder:
        repo = Path(folder)
        run(repo, cli, "--help", contains="replay")
        actual_version = run(repo, cli, "version").strip()
        assert actual_version == f"tiffinai {expected_version}", actual_version
        run(repo, "git", "init", "-b", "main")
        run(repo, "git", "config", "user.name", "Smoke Test")
        run(repo, "git", "config", "user.email", "smoke@example.invalid")
        app = repo / "app"
        app.mkdir()
        labels = app / "labels.py"
        baseline = "def format_label():\n    return 'Done'\n"
        labels.write_text(baseline, encoding="utf-8")
        run(repo, "git", "add", "app")
        run(repo, "git", "commit", "-m", "Add label helper")
        run(repo, cli, "check", "--base", "HEAD", contains="Nothing was checked")

        labels.write_text(baseline + "\nold = legacy_label()\n", encoding="utf-8")
        run(repo, "git", "commit", "-am", "Add old label")
        run(repo, cli, "replay", "--pattern", r"(?<!def )legacy_label\(", "--paths", "app/**",
            contains="Add old label")

        rules = repo / ".context" / "rules"
        rules.mkdir(parents=True)
        rule = rules / "use-format-label.md"
        block = """---
id: use-format-label
description: Use format_label() for new labels
paths: ["app/**"]
why: format_label() keeps labels consistent across screens.
enforce:
  kind: grep
  pattern: '(?<!def )legacy_label\\('
  message: Use format_label() for new labels.
---
Call format_label() when adding a label.
"""
        rule.write_text(block.replace("\n---\n", "\n  mode: trial\n---\n"), encoding="utf-8")
        run(repo, cli, "build")
        run(repo, cli, "replay", "use-format-label", contains="Add old label")
        labels.write_text(labels.read_text(encoding="utf-8") + "new = legacy_label()\n", encoding="utf-8")
        before = run(repo, "git", "status", "--porcelain", "--untracked-files=all")
        run(repo, cli, "check", "--base", "HEAD", contains="Use format_label() for new labels.")

        rule.write_text(block, encoding="utf-8")
        run(repo, cli, "check", "--base", "HEAD", "--trial", contains="Use format_label() for new labels.")
        run(repo, cli, "check", "--base", "HEAD", status=1, contains="Use format_label() for new labels.")
        assert run(repo, "git", "status", "--porcelain", "--untracked-files=all") == before
        labels.write_text(baseline + "\nold = legacy_label()\nnew = format_label()\n", encoding="utf-8")
        run(repo, cli, "check", "--base", "HEAD", contains="No new problems")


if __name__ == "__main__":
    smoke()
