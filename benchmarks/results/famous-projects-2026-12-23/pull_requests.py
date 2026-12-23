"""Tiffin AI's own checker on 1,520 merged pull requests of 16 well-known projects, against rules those projects wrote.

    uv run python benchmarks/results/famous-projects-2026-12-23/pull_requests.py                 # reads GitHub through `gh`, 3-5 minutes
    uv run python benchmarks/results/famous-projects-2026-12-23/pull_requests.py --cache FOLDER  # keeps what it read there, and reuses it

Only reads. `pull-requests.json` pins the pull requests, and `rules.json` the rules. Each pull request is checked as it was
merged and as its first commit had it, and only against rules that were written down before it was opened. The result is
compared with `findings.json`.
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import sys
import threading
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from tiffinai.changes import FileChange, Hunk
from tiffinai.checks import check
from tiffinai.chunk import Chunk
from tiffinai.project import Project
from tiffinai.text import any_glob

HERE = Path(__file__).resolve().parent
READS_A_MINUTE = 800  # GitHub allows 900
_HUNK = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)")
_lock, _next = threading.Lock(), [0.0]

# The exploratory rule: "changed source? change a test too".
CODE = re.compile(r"\.(py|ts|tsx|js|jsx|mjs|rs|cs|java|cc|cpp|h|mm|zig|go|kt)$")
TEST = re.compile(
    r"(^|/)(tests?|specs?|__tests__|testing|testdata|mdtest|e2e|fixtures|qa|unit_tests|integration_tests)(/|$)|(^|/)(test_|conftest)"
    r"|[._-](test|spec|tests)\.\w+$|Tests?\.(java|cs|kt)$|IT\.java$", re.IGNORECASE,
)


def read(path: str) -> object | None:
    """One GET, paced to stay under GitHub's limit. None if it can't be read."""
    for attempt in range(3):
        with _lock:
            wait = _next[0] - time.time()
            _next[0] = max(time.time(), _next[0]) + 60 / READS_A_MINUTE
        if wait > 0:
            time.sleep(wait)
        proc = subprocess.run(
            [shutil.which("gh") or "gh", "api", path], stdin=subprocess.DEVNULL, capture_output=True, text=True, encoding="utf-8", errors="replace"
        )
        if proc.returncode == 0:
            return json.loads(proc.stdout)
        time.sleep(1 + attempt)
    return None


def slim(files: list[dict] | None) -> list[dict]:
    return [{"path": f["filename"], "status": f["status"], "was": f.get("previous_filename"), "patch": f.get("patch")} for f in files or []]


def download(repo: str, pull: dict) -> dict:
    """The first 100 files of the merged pull request, and of its first commit if it had more than one."""
    out = {"merged": slim(read(f"repos/{repo}/pulls/{pull['number']}/files?per_page=100"))}
    if pull["first_commit"]:
        out["first"] = slim((read(f"repos/{repo}/commits/{pull['first_commit']}") or {}).get("files"))
    return out


def changes(files: list[dict]) -> list[FileChange]:
    """GitHub's patches as the changes Tiffin AI checks: only added and removed lines, without the context around them."""
    out = []
    for f in files:
        change = FileChange("" if f["status"] == "removed" else f["path"], old="" if f["status"] == "added" else f["was"] or f["path"])
        n, hunk = 0, None
        for line in (f["patch"] or "").split("\n"):
            if m := _HUNK.match(line):
                n, hunk = int(m[1]), None
            elif line[:1] in ("+", "-"):
                if hunk is None:
                    hunk = Hunk(n)
                    change.hunks.append(hunk)
                if line[0] == "+":
                    hunk.added.append(line[1:])
                    n += 1
                else:
                    hunk.removed.append(line[1:])
            elif not line.startswith("\\"):
                hunk, n = None, n + 1
        out.append(change)
    return out


def broken(files: list[dict], rules: list[dict]) -> tuple[dict[str, list[str]], set[str]]:
    """Where Tiffin AI finds each rule broken, and which rules were about these files at all."""
    chunks = [Chunk(r["id"], "", "", paths=r["paths"], enforce={"kind": "grep", "pattern": r["pattern"]}) for r in rules]
    result = check(Project(HERE), chunks, changes(files), lambda _rule: False)
    found = defaultdict(list)
    for v in result.violations:
        found[v.rule_id].append(f"{v.file}:{v.line}")
    return dict(found), {c.id for c in result.applied}


def plain_search(files: list[dict], rule: dict) -> bool:
    """What a search of every added line finds, without leaving out lines that were moved or edited in place."""
    pattern = re.compile(rule["pattern"])
    return any(
        line.startswith("+") and pattern.search(line[1:])
        for f in files if any_glob(f["path"], rule["paths"]) for line in (f["patch"] or "").split("\n")
    )


def source(files: list[dict]) -> bool:
    return any(CODE.search(f["path"]) and not TEST.search(f["path"]) and f["status"] in ("added", "modified") for f in files)


def tested(files: list[dict]) -> bool:
    return any(TEST.search(f["path"]) and f["status"] != "removed" for f in files)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--cache", type=Path, help="keep what was read from GitHub in this folder, and reuse it")
    args = parser.parse_args()
    rules = json.loads((HERE / "rules.json").read_text(encoding="utf-8"))
    projects = json.loads((HERE / "pull-requests.json").read_text(encoding="utf-8"))

    flagged, rows, lines = [], [], 0
    about_any, search_any, agents = set(), set(), set()
    left = defaultdict(int)
    for repo, project in projects.items():
        saved = args.cache / (repo.replace("/", "__") + ".json") if args.cache else None
        if saved and saved.is_file():
            patches = json.loads(saved.read_text(encoding="utf-8"))
        else:
            with ThreadPoolExecutor(12) as pool:
                got = list(pool.map(lambda p: download(repo, p), project["pulls"]))
            patches = {str(p["number"]): g for p, g in zip(project["pulls"], got)}
            if saved:
                saved.parent.mkdir(parents=True, exist_ok=True)
                saved.write_text(json.dumps(patches), encoding="utf-8")
        count = defaultdict(lambda: [0, 0, 0])
        for pull in project["pulls"]:
            merged, first = patches[str(pull["number"])]["merged"], patches[str(pull["number"])].get("first") or []
            live = [r for r in rules if r["repo"] == repo and pull["opened"] > project["rule_dates"][r["id"]]]
            lines += sum(line.startswith("+") for f in merged for line in (f["patch"] or "").split("\n"))
            at_end, about = broken(merged, live)
            at_start, about_first = broken(first, live)
            for r in live:
                if r["id"] not in about | about_first:
                    continue
                about_any.add((repo, pull["number"]))
                if pull["agent"]:
                    agents.add((repo, pull["number"]))
                if plain_search(merged, r):
                    search_any.add((repo, pull["number"]))
                end, start = at_end.get(r["id"], []), at_start.get(r["id"], [])
                count[r["id"]][0] += 1
                count[r["id"]][1] += bool(end)
                count[r["id"]][2] += bool(start) and not end
                if end or start:
                    flagged.append({"repo": repo, "rule": r["id"], "pull": pull["number"], "merged": end, "first": start})
            if first and source(first):
                left["changes"] += 1
                left["no test at first"] += not tested(first)
                left["test came later"] += not tested(first) and tested(merged)
        rows += [(repo, rule, *n) for rule, n in count.items()]
        print(f"  read {repo}", file=sys.stderr, flush=True)

    print(f"{'project':26}{'rule':22}{'pull requests':>14}{'merged with it':>16}{'fixed before merge':>20}")
    for repo, rule, n, end, gone in rows:
        print(f"{repo:26}{rule:22}{n:>14}{end:>16}{gone:>20}")
    ours = {(f["repo"], f["pull"]) for f in flagged if f["merged"]}
    known = json.loads((HERE / "findings.json").read_text(encoding="utf-8"))
    print(f"\n{len(about_any):,} pull requests changed files a rule was about, {len(agents)} of them saying that an agent helped. {lines:,} added lines read.")
    print(f"Tiffin AI flagged {len(ours)}. A plain search of the added lines matches {len(search_any)}.")
    real = sum(f["verdict"] == "real" for f in known)
    print(f"Read by hand: {real} real, {len(known) - real} false alarms.")
    print(
        f"Exploratory, \"changed source? change a test too\": of {left['changes']} pull requests with more than one commit, {left['no test at first']} "
        f"had no test in the first, and {left['test came later']} of those got one before they were merged."
    )
    key = lambda f: (f["repo"], f["rule"], f["pull"], f["merged"], f["first"])  # noqa: E731
    same = sorted(map(key, flagged)) == sorted(map(key, known))
    print("\nExact match with findings.json" if same else "\nDIFFERENT from findings.json: " + json.dumps(flagged, indent=1))
    return 0 if same else 1


if __name__ == "__main__":
    raise SystemExit(main())
