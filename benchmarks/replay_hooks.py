"""What the hooks would have sent in sessions that really happened, under each delivery.

    uv run python benchmarks/replay_hooks.py ~/.tiffinai/bench/repos/saleor/.tiffinai/eval/outcome-20261219-004627
    uv run python benchmarks/replay_hooks.py <eval folder> --setup import --json

It reads the transcripts an outcome eval or benchmark saved (`tiffinai labs eval outcome`, `tiffinai labs bench run`),
takes from each Tiffin AI run its prompt and the files the agent read and changed, in order, and plays those
events against the hooks, in a git worktree of the repository at the task's parent commit. No agent runs. The
edits are not made again, so the checks find nothing: this measures guidance only.

`--setup init` starts each worktree as `tiffinai init` leaves a repo (automatic import). `--setup import` copies the
repository's instruction files into .context/ as rules, as the benchmark did up to 0.11.0: many rules, and the
agent's own instructions sent again, a high-overhead workload.

A token is taken as 4 characters. "Read again" counts what was added once for each later model turn of the run.
"""

from __future__ import annotations

import argparse
import io
import json
import shutil
import subprocess
import sys
import tempfile
import uuid
from pathlib import Path

DELIVERIES = ("legacy", "comprehensive", "balanced", "minimal", "enforcement-only")
FILE_TOOLS = ("Read", "Edit", "Write", "MultiEdit")


def events_of(transcript: Path) -> tuple[str, list[tuple[str, str, int]]]:
    """The run's prompt, and (tool, file as the agent named it, request) for each file it read or changed. One request
    to the model comes as several assistant lines with the same message id: what is read again is read once per request."""
    prompt, events, requests = "", [], []
    for line in transcript.read_text(encoding="utf-8").splitlines():
        message = json.loads(line)
        if message.get("type") == "user" and not prompt:
            content = message["message"]["content"]
            prompt = content if isinstance(content, str) else next((c.get("text", "") for c in content if isinstance(c, dict) and c.get("type") == "text"), "")
        if message.get("type") == "assistant":
            if message["message"].get("id") not in requests:
                requests.append(message["message"].get("id"))
            for c in message["message"].get("content", []):
                if c.get("type") == "tool_use" and c.get("name") in FILE_TOOLS and (path := (c.get("input") or {}).get("file_path")):
                    events.append((c["name"], path, len(requests)))
    return prompt, events


def relative(path: str, task: str) -> str | None:
    """The file within the repository: the eval's copy was a temporary folder named after the run."""
    parts = Path(path).as_posix().split("/")
    for i, part in enumerate(parts):
        if part.startswith(task):
            return "/".join(parts[i + 1 :]) or None
    return None


def git(root: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=root, capture_output=True, text=True, check=True).stdout


def prepare(repo: Path, task: str, folder: Path, setup: str, delivery: str) -> Path:
    from tiffinai.importer import apply_import, plan_import
    from tiffinai.project import Project
    from tiffinai.settings import configure_auto_import, set_delivery

    git(repo, "worktree", "add", "-q", "--detach", str(folder), f"{task}^")
    project = Project(folder.resolve())
    shutil.rmtree(project.context_dir, ignore_errors=True)
    project.context_dir.mkdir()
    if setup == "import":
        apply_import(project, plan_import(project))
    else:
        configure_auto_import(project, True)
    set_delivery(project, delivery)
    return project.root


def play(root: Path, prompt: str, events: list[tuple[str, str, int]], task: str, turns: int) -> dict:
    from tiffinai.hooks import file_hook, prompt_hook

    session = f"replay-{uuid.uuid4().hex[:10]}"
    sent = {"prompt": 0, "first open": 0, "opened again": 0, "edit": 0}
    again, seen = 0, set()

    def answer(out: io.StringIO, err: io.StringIO) -> int:
        text = out.getvalue()
        if text.strip():
            text = json.loads(text).get("hookSpecificOutput", {}).get("additionalContext", "")
        return len(text + err.getvalue()) // 4

    out = io.StringIO()
    prompt_hook(io.StringIO(json.dumps({"prompt": prompt, "cwd": str(root), "session_id": session})), out)
    sent["prompt"] = answer(out, io.StringIO())
    again += sent["prompt"] * turns
    for tool, path, turn in events:
        rel = relative(path, task)
        if not rel or not (root / rel).is_file():
            continue
        event = {"tool_name": tool, "tool_input": {"file_path": str(root / rel)}, "cwd": str(root), "session_id": session}
        out, err = io.StringIO(), io.StringIO()
        file_hook(io.StringIO(json.dumps(event)), err, out)
        n = answer(out, err)
        kind = "edit" if tool != "Read" else ("opened again" if rel in seen else "first open")
        seen.add(rel)
        sent[kind] += n
        again += n * max(turns - turn, 1)
    return {**sent, "total": sum(sent.values()), "again": again}


def main() -> None:
    args = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    args.add_argument("folder", type=Path, help="An eval's folder of transcripts, under .tiffinai/eval/ of the repository it ran on.")
    args.add_argument("--setup", choices=("init", "import"), default="import")
    args.add_argument("--delivery", action="append", choices=DELIVERIES, help="Repeatable. Default: all of them.")
    args.add_argument("--json", action="store_true")
    chosen = args.parse_args()
    folder = chosen.folder.expanduser().resolve()
    repo = folder.parents[2]  # <repo>/.tiffinai/eval/<run>
    runs = sorted(p for p in folder.glob("*.jsonl") if "tiffin" in p.name and "full-tiffin" in p.name or p.name.split("-", 1)[1].startswith("tiffin"))
    if not runs:
        sys.exit(f"No Tiffin AI runs in {folder}")
    results: dict[str, dict] = {}
    with tempfile.TemporaryDirectory(prefix="tiffinai-replay-", ignore_cleanup_errors=True) as tmp:
        for delivery in chosen.delivery or DELIVERIES:
            totals: dict[str, int] = {}
            for n, transcript in enumerate(runs):
                task = transcript.name.split("-", 1)[0]
                prompt, events = events_of(transcript)
                if not prompt:  # `claude -p` takes the prompt as an argument: the benchmark's is the commit message
                    prompt = git(repo, "log", "-1", "--format=%s%n%n%b", task).strip()
                turns = max([t for *_, t in events] + [1])
                root = prepare(repo, task, Path(tmp) / f"{delivery}-{n}", chosen.setup, delivery)
                try:
                    for key, value in play(root, prompt, events, task, turns).items():
                        totals[key] = totals.get(key, 0) + value
                finally:
                    git(repo, "worktree", "remove", "--force", str(root))
            results[delivery] = {key: round(value / len(runs)) for key, value in totals.items()}
    if chosen.json:
        print(json.dumps({"runs": len(runs), "setup": chosen.setup, "per_run": results}, indent=2))
        return
    print(f"{len(runs)} runs from {folder.name}, setup: {chosen.setup}. Estimated tokens per run:")
    keys = ("prompt", "first open", "opened again", "edit", "total", "again")
    print(f"  {'delivery':18}" + "".join(f"{k:>14}" for k in keys))
    for delivery, r in results.items():
        print(f"  {delivery:18}" + "".join(f"{r[k]:>14,}" for k in keys))
    print('"again": what was added, read again on each later turn of the run.')


if __name__ == "__main__":
    main()
