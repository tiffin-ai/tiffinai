"""Which of 60 well-known projects hold written instructions for coding agents, read from GitHub through `gh`.

    uv run python benchmarks/results/famous-projects-2026-12-23/instructions.py          # compare with instructions.json
    uv run python benchmarks/results/famous-projects-2026-12-23/instructions.py --save

The projects were picked by hand for being well known, before looking at any of them. Projects change: a later run may differ.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
FILES = {"a": "AGENTS.md", "c": "CLAUDE.md", "d": ".claude/CLAUDE.md", "p": ".github/copilot-instructions.md"}


def ask(repos: list[str]) -> dict[str, dict[str, int]]:
    """The size in bytes of each instruction file a project has."""
    files = " ".join(f'{k}:object(expression:"HEAD:{path}"){{...on Blob{{byteSize}}}}' for k, path in FILES.items())
    parts = [f'r{i}:repository(owner:"{r.split("/")[0]}",name:"{r.split("/")[1]}"){{{files}}}' for i, r in enumerate(repos)]
    out = subprocess.run(
        [shutil.which("gh") or "gh", "api", "graphql", "-f", "query=query{" + " ".join(parts) + "}"],
        stdin=subprocess.DEVNULL, capture_output=True, text=True, encoding="utf-8", check=True,
    ).stdout
    data = json.loads(out)["data"]
    return {r: {FILES[k]: v["byteSize"] for k, v in data[f"r{i}"].items() if v} for i, r in enumerate(repos)}


def main() -> int:
    path = HERE / "instructions.json"
    known = json.loads(path.read_text(encoding="utf-8"))
    repos = list(known)
    now = {}
    for i in range(0, len(repos), 10):
        now.update(ask(repos[i : i + 10]))
    if "--save" in sys.argv:
        known = now
        path.write_text("{\n" + ",\n".join(f" {json.dumps(r)}: {json.dumps(f)}" for r, f in now.items()) + "\n}\n", encoding="utf-8", newline="\n")
    short = [r for r, f in now.items() if f and max(f.values()) < 500]
    print(f"{sum(map(bool, now.values()))} of {len(now)} have instructions for coding agents; in {len(short)} the longest file is under 500 bytes: {', '.join(short)}")
    changed = [r for r in repos if known[r] != now[r]]
    print("Same as instructions.json" if not changed else f"Different from instructions.json: {', '.join(changed)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
