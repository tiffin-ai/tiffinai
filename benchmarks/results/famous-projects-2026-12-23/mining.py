"""Would the rules `tiffinai mine` drafts from older review comments have caught newer ones?

    uv run python benchmarks/results/famous-projects-2026-12-23/mining.py

Reads each project's newest 2,000 review comments through `gh`, drafts rules from the older half, and tries them on the newer
half, without pull requests that are in both. The comments are other people's words, so they are not kept here, and a later run
reads newer ones: the counts will differ from the README's.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from concurrent.futures import ThreadPoolExecutor

from tiffinai.mine import _pr, group, parse, terms
from tiffinai.text import any_glob

REPOS = ("django/django", "home-assistant/core", "apache/airflow", "pandas-dev/pandas", "saleor/saleor", "grafana/grafana")
PAGES = 20


def page(job: tuple[str, int]) -> list[dict]:
    repo, n = job
    path = f"repos/{repo}/pulls/comments?per_page=100&page={n}&sort=created&direction=desc"
    out = subprocess.run([shutil.which("gh") or "gh", "api", path], stdin=subprocess.DEVNULL, capture_output=True, text=True, encoding="utf-8", check=True)
    return json.loads(out.stdout)


def score(raw: list[dict]) -> dict[str, int]:
    raw = sorted({c["id"]: c for c in raw}.values(), key=lambda c: c["created_at"])
    older, newer = raw[: len(raw) // 2], raw[len(raw) // 2 :]
    seen = {_pr(c) for c in older}
    newer = [c for c in newer if _pr(c) not in seen]
    rules, _ = group(parse(older)[0])
    later, _ = parse(newer)

    def hits(path: str, line: str) -> list:
        return [r for r in rules if re.search(r.pattern, line) and (not r.paths or any_glob(path, r.paths))]

    added = {(_pr(c), c["path"], line[1:].strip()) for c in newer for line in (c.get("diff_hunk") or "").splitlines() if line.startswith("+")}
    return {
        "rules": len(rules), "later comments": len(later),
        "caught": sum(any(r.term in terms(c.body) for r in hits(c.path, c.line)) for c in later),
        "new lines": len(added), "flagged": sum(len(hits(path, line)) for _, path, line in added),
    }


def main() -> None:
    with ThreadPoolExecutor(12) as pool:
        pages = list(pool.map(page, [(r, n) for r in REPOS for n in range(1, PAGES + 1)]))
    total: dict[str, int] = {}
    for i, repo in enumerate(REPOS):
        result = score([c for p in pages[i * PAGES : (i + 1) * PAGES] for c in p])
        print(f"{repo:22}", result)
        total = {k: total.get(k, 0) + v for k, v in result.items()}
    print(f"{'all':22}", total)


if __name__ == "__main__":
    main()
