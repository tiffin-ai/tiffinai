"""How long the commands and hooks take, on a small project made for the purpose.

    uv run python benchmarks/latency.py            # 30 runs of each; prints a table
    uv run python benchmarks/latency.py -n 100 --json results.json

Each run is a new process, as when Claude Code runs a hook, so the times include starting Python. The first
run of each fills the index and caches and is reported apart ("cold"); the rest are "warm". Nothing here
calls a model or the network; it uses Git and the tiffinai on this environment's PATH.
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path

RULE = """---
id: use-clock
paths: ["app/**/*.py"]
why: Tests freeze the clock.
enforce: {kind: grep, pattern: '(?<![\\w.])datetime\\.now\\(', message: Use clock.now().}
---
Call clock.now() for timestamps.
"""
MIGRATION = """---
id: model-needs-migration
paths: ["app/models/**"]
why: Deploys break without it.
enforce: {kind: change, require: ["app/migrations/**"], message: Add a migration.}
---
Add the migration with the model.
"""


def git(root: Path, *args: str) -> None:
    env = dict(os.environ, GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1", GIT_AUTHOR_NAME="b",
               GIT_AUTHOR_EMAIL="b@b", GIT_COMMITTER_NAME="b", GIT_COMMITTER_EMAIL="b@b")
    subprocess.run(["git", *args], cwd=root, env=env, check=True, capture_output=True)


def project(root: Path, files: int) -> None:
    git(root, "init", "-q")
    for i in range(files):
        path = root / "app" / f"mod{i // 50}" / f"m{i}.py"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"def f{i}():\n    return {i}\n", encoding="utf-8")
    for rel, text in {".context/rules/use-clock.md": RULE, ".context/rules/model-needs-migration.md": MIGRATION,
                      ".context/core.md": "# Project core\n\nRun tests with pytest.\n"}.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text, encoding="utf-8")
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", "start")


def timed(cmd: list[str], cwd: Path, payload: dict | None) -> float:
    start = time.perf_counter()
    subprocess.run(cmd, cwd=cwd, input=json.dumps(payload) if payload else None, capture_output=True, text=True)
    return time.perf_counter() - start


def pct(values: list[float], p: float) -> float:
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, round(p / 100 * (len(ordered) - 1)))]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("-n", type=int, default=30, help="Warm runs of each command.")
    parser.add_argument("--files", type=int, default=500, help="Python files in the made-up project.")
    parser.add_argument("--json", type=Path, help="Also write the raw times here.")
    args = parser.parse_args()
    exe = shutil.which("tiffinai")
    if not exe:
        sys.exit("tiffinai is not on PATH: run this with `uv run`.")
    root = Path(tempfile.mkdtemp(prefix="tiffinai-latency-")).resolve()
    try:
        project(root, args.files)
        subprocess.run([exe, "init", "--no-auto-import"], cwd=root, capture_output=True)
        edited = root / "app" / "mod0" / "m0.py"
        edited.write_text("def f0():\n    return datetime.now()\n", encoding="utf-8")
        base = {"session_id": "bench", "cwd": str(root)}
        cases = {
            "tiffinai --version": ([exe, "--version"], None),
            "hook prompt": ([exe, "hook", "prompt"], {**base, "hook_event_name": "UserPromptSubmit", "prompt": "Record when each refund was issued in billing"}),
            "hook post-edit (Read)": ([exe, "hook", "post-edit"], {**base, "tool_name": "Read", "tool_input": {"file_path": str(edited)}}),
            "hook post-edit (Edit)": ([exe, "hook", "post-edit"], {**base, "tool_name": "Edit", "tool_input": {"file_path": str(edited), "old_string": "return 0", "new_string": "return datetime.now()"}}),
            "hook stop": ([exe, "hook", "stop"], {**base, "hook_event_name": "Stop", "stop_hook_active": False}),
            "check --base HEAD": ([exe, "check", "--base", "HEAD"], None),
            "doctor": ([exe, "doctor"], None),
        }
        results = {}
        for name, (cmd, payload) in cases.items():
            cold = timed(cmd, root, payload)
            warm = [timed(cmd, root, payload) for _ in range(args.n)]
            results[name] = {"cold_s": cold, "warm_s": warm}
        demo = [timed([exe, "demo"], root, None) for _ in range(max(3, args.n // 10))]
        results["demo"] = {"cold_s": demo[0], "warm_s": demo[1:]}
    finally:
        shutil.rmtree(root, ignore_errors=True)

    env = {"python": platform.python_version(), "platform": platform.platform(), "machine": platform.machine(),
           "cpus": os.cpu_count(), "tiffinai": subprocess.run([exe, "--version"], capture_output=True, text=True).stdout.strip(),
           "git": subprocess.run(["git", "--version"], capture_output=True, text=True).stdout.strip(), "files": args.files}
    print(f"{env['tiffinai']}, Python {env['python']}, {env['platform']}, {env['cpus']} CPUs, {args.files} files")
    print(f"{'command':<24}{'cold':>8}{'p50':>8}{'p95':>8}{'p99':>8}{'runs':>6}   (milliseconds)")
    for name, r in results.items():
        w = r["warm_s"]
        print(f"{name:<24}{r['cold_s'] * 1000:>8.0f}{statistics.median(w) * 1000:>8.0f}{pct(w, 95) * 1000:>8.0f}{pct(w, 99) * 1000:>8.0f}{len(w):>6}")
    if args.json:
        args.json.write_text(json.dumps({"environment": env, "results": results}, indent=2), encoding="utf-8")


if __name__ == "__main__":
    main()
