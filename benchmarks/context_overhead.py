"""How many tokens does Tiffin AI itself add to a Claude Code session?

    uv run python benchmarks/context_overhead.py                  # the code as it is here
    uv run python benchmarks/context_overhead.py --rev 9541f23    # the code at a commit, same examples
    uv run python benchmarks/context_overhead.py --hook-timing   # wall time in separate hook processes
    uv run python benchmarks/context_overhead.py --delivery balanced   # with `tiffinai settings delivery balanced`

It plays fixed sessions against the hooks and the MCP server, and adds up what they answer. No AI runs and
nothing is downloaded, so it costs nothing and gives the same numbers every time. The sessions and the
project are made up and written out below. The last example is this repository, with the subject lines of
its own public commits as prompts.

A token is taken as 4 characters. "Read again" assumes one model turn for each file opened or changed, and
one to finish each request; what was added stays in the context, and is read again on every later turn.
Real sessions take more turns, so the absolute numbers say little. The same examples on two versions do.
"""

from __future__ import annotations

import argparse
import io
import json
import os
import re
import shutil
import statistics
import subprocess
import sys
import tarfile
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parents[1]
FIXED_REV = "9541f23"  # the history the last example uses, so that later commits don't change it

CORE = """# Project core
A web shop: Python 3.12, FastAPI, SQLAlchemy and PostgreSQL. Code in `shop/`, tests in `tests/`.

- Run the tests with `pytest -q`. Run the linter with `ruff check`.
- Money is always an integer number of cents. Never use floats for it.
- Keep changes small, and run the tests before you finish.
"""

# id, frontmatter, text
RULES = [
    ("plain-errors", "scope: global\npriority: must", "Errors shown to customers say what happened and what to do next, in one plain sentence. Never show an exception's text, an id or a stack trace. Log those instead, with the order number."),
    ("no-new-packages", "scope: global\npriority: should", "Don't add a package without asking. Look in `shop/common/` first: retries, money formatting, pagination and date handling are all there already."),
    ("auth-sessions", 'paths: ["shop/auth/**"]\npriority: must', "Sessions live in Redis and expire after 30 minutes without use. Read and write them through `SessionStore` only, so that the expiry is renewed. Signing out removes the session on the server, not only the cookie. Never put personal data in a session: keep the customer's id and look the rest up."),
    ("auth-passwords", 'paths: ["shop/auth/**"]', "Hash passwords with `hash_password()`. Compare them with `verify_password()`, which takes the same time whether they match or not. A failed sign-in always answers with the same message, whether the account exists or not."),
    ("payments-idempotent", 'paths: ["shop/payments/**"]\npriority: must', "Every call to the payment provider carries an idempotency key made from the order number and the attempt. A webhook can arrive twice and out of order, so each handler first looks up the event's id in `payment_events` and stops if it is there."),
    ("payments-refunds", 'paths: ["shop/payments/**"]', "A refund never changes the order's total. It adds a row to `refunds`, and the invoice shows both. Partial refunds are allowed until the amount paid is reached. Refund through `RefundService`, which also puts stock back."),
    ("orders-states", 'paths: ["shop/orders/**"]\npriority: must', "An order moves through draft, placed, paid, packed, sent and closed, and only `OrderFlow.move()` may change its state: it checks the step is allowed, writes the history row and sends the mail. Don't set `order.state` yourself, not even in a migration or a test."),
    ("orders-totals", 'paths: ["shop/orders/**", "shop/cart/**"]', "Work totals out with `price_lines()`, which rounds tax per line as the law here asks. Adding up in SQL rounds differently, and the invoice then differs from the order by a cent."),
    ("api-shape", 'paths: ["shop/api/**"]', "A list endpoint takes `limit` and `cursor` and answers with `items` and `next`. Give every new field a default in the response model, so that older apps keep working. Leave a field out of the model before you remove its column."),
    ("api-permissions", 'paths: ["shop/api/**"]\npriority: must', "Every endpoint declares who may call it with `Depends(allow(...))`. A new endpoint comes with a test that a customer can't reach another customer's data."),
    ("db-migrations", 'paths: ["migrations/**"]\npriority: must', "A migration runs while the old code is still serving. Add a column as nullable, fill it in batches, and make it required in a later release. Every migration has a working `downgrade()`. Never edit one that has been merged."),
    ("tests-style", 'paths: ["tests/**"]', "Build test data with the factories in `tests/factories.py`. Freeze time with `at()` instead of patching `datetime`. A test for a fixed bug names the bug in its docstring."),
    ("money-in-cents", 'paths: ["shop/**"]\npriority: must\nenforce: {kind: grep, pattern: "float\\\\(", message: "Money is an integer number of cents."}', "Never use floats for money."),
    ("release-notes", "type: procedure\nscope: path\ntags: [release, changelog]\ndescription: How to write release notes", "When a change is visible to customers, add a line to `CHANGELOG.md` under Unreleased. Say what they can do now, not what the code does."),
    ("mail-templates", "type: procedure\nscope: path\ntags: [mail, template, receipt]\ndescription: How to change a mail or receipt template", "Mail templates are in `shop/mail/templates/`, one folder per language. Change all of them in the same commit. Preview with `python -m shop.mail.preview order_paid`, and check the plain-text version too: some customers only see that one."),
    ("search-index", "type: concept\nscope: path\ntags: [search, index, products]\ndescription: How the product search index is kept up to date", "The search index follows the `products` table through a queue. A change shows up after about ten seconds, so a test that searches for a new product has to call `drain_search_queue()` first. Rebuild it with `python -m shop.search.rebuild`."),
    ("stock-counts", "type: concept\nscope: path\ntags: [stock, order, refund]\ndescription: How stock is counted when an order is placed, paid or refunded", "Placing an order reserves stock for 20 minutes, paying takes it, and a refund puts it back only if the goods came back undamaged. The number a customer sees is what is on the shelf minus what is reserved."),
]

AREAS = {
    "auth": ("login", "session", "passwords"), "payments": ("provider", "refunds", "webhooks"), "orders": ("flow", "totals", "history"),
    "cart": ("cart", "lines"), "api": ("orders", "products", "customers"), "mail": ("send", "preview"), "search": ("index", "rebuild"),
}
COMMITS = [
    ("Add sign-in and sessions", ["auth/login", "auth/session", "auth/passwords"]), ("Add products and search", ["api/products", "search/index", "search/rebuild"]),
    ("Add the cart", ["cart/cart", "cart/lines", "api/products"]), ("Place an order from the cart", ["orders/flow", "cart/cart", "api/orders"]),
    ("Pay for an order", ["payments/provider", "payments/webhooks", "orders/flow"]), ("Send a receipt by mail when an order is paid", ["mail/send", "orders/flow", "payments/webhooks"]),
    ("Fix session expiry not renewed on use", ["auth/session", "auth/login"]), ("Refund an order", ["payments/refunds", "orders/history", "api/orders"]),
    ("Round tax per line in order totals", ["orders/totals", "cart/lines"]), ("Show refunds in the order history", ["orders/history", "payments/refunds", "api/orders"]),
    ("Handle a payment webhook that arrives twice", ["payments/webhooks", "payments/provider"]), ("Sign out on the server too", ["auth/session", "auth/login", "api/customers"]),
    ("List a customer's orders with a cursor", ["api/orders", "api/customers"]), ("Fix partial refund above the amount paid", ["payments/refunds", "orders/totals"]),
    ("Preview mails in every language", ["mail/preview", "mail/send"]), ("Rebuild the search index in batches", ["search/rebuild", "search/index"]),
    ("Keep the cart when a session expires", ["cart/cart", "auth/session"]), ("Fix the order state after a failed payment", ["orders/flow", "payments/webhooks", "orders/history"]),
    ("Limit failed sign-ins", ["auth/login", "auth/passwords"]), ("Show tax per line on the receipt", ["mail/send", "orders/totals"]),
]


def f(name: str) -> str:
    return f"shop/{name}.py"


# One step: ("prompt", text), ("read" or "edit", file[, helper]), ("helper", its id, its type) or ("compact",)
SHORT = [
    ("prompt", "Fix partial refunds: the order total is wrong when stock comes back"),
    ("read", f("payments/refunds")), ("read", f("orders/totals")), ("edit", f("payments/refunds")),
]
LONG = SHORT + [
    ("prompt", "Now show the refund on the receipt mail as its own line"),
    ("read", f("mail/send")), ("edit", f("mail/send")), ("read", f("orders/history")),
    ("prompt", "The session expires while a customer is paying, please renew it there"),
    ("read", f("auth/session")), ("read", f("payments/webhooks")), ("edit", f("auth/session")), ("edit", f("payments/webhooks")),
    ("prompt", "Add an endpoint that lists the refunds of an order, with a cursor"),
    ("read", f("api/orders")), ("edit", f("api/orders")), ("read", f("api/customers")),
    ("prompt", "Write the release notes for these changes and check the order states again"),
    ("read", f("orders/flow")), ("edit", f("orders/flow")),
]
SESSIONS = {
    "one request": SHORT,
    "five requests": LONG,
    "five requests, compacted halfway": LONG[:11] + [("compact",)] + LONG[11:],
    "two helpers": SHORT[:2] + [
        ("helper", "a1", "Explore"), ("read", f("payments/provider"), "a1"), ("read", f("orders/flow"), "a1"),
        ("helper", "b2", "general-purpose"), ("read", f("orders/totals"), "b2"), ("edit", f("orders/totals"), "b2"),
    ] + SHORT[2:],
}


def git(root: Path, *args: str, when: int = 1_700_000_000) -> str:
    stamp = f"{when} +0000"
    env = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@t", GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@t", GIT_AUTHOR_DATE=stamp, GIT_COMMITTER_DATE=stamp)
    return subprocess.run(["git", *args], cwd=root, check=True, capture_output=True, text=True, encoding="utf-8", env=env).stdout


def write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


AGENTS_MD = """# Working on the shop

- Run `pytest -q` before you finish, and `ruff check` on what you changed.
- Never log a customer's address or card number, not even while debugging.
- A new endpoint gets a test that another customer can't read its data.
- Prices shown to customers include tax. Totals in the database don't.
"""
CLAUDE_MD = """# Notes for Claude Code

- Use the staging database for manual tests. Ask before running a migration.
"""
PAYMENTS_MD = """# Payments

- Amounts sent to the provider are in the order's currency, never converted.
- Write what the provider answered to the payment log before acting on it.
"""
# What Claude Code itself reads besides: the same AGENTS.md through CLAUDE.md, or a CLAUDE.md of its own, which
# also keeps it from reading an AGENTS.md in a folder
INSTRUCTIONS = {
    "CLAUDE.md that includes AGENTS.md": {"AGENTS.md": AGENTS_MD, "CLAUDE.md": "@AGENTS.md\n"},
    "CLAUDE.md and AGENTS.md apart": {"AGENTS.md": AGENTS_MD, "CLAUDE.md": CLAUDE_MD},
    "CLAUDE.md, AGENTS.md in a folder": {"shop/payments/AGENTS.md": PAYMENTS_MD, "CLAUDE.md": CLAUDE_MD},
    # The session opens files in shop/payments/, and none in shop/cart/
    "The same AGENTS.md in two folders": {"shop/cart/AGENTS.md": PAYMENTS_MD, "shop/payments/AGENTS.md": PAYMENTS_MD, "CLAUDE.md": CLAUDE_MD},
    # What git writes for a link to AGENTS.md where it can't make links
    "CLAUDE.md, a link as text": {"AGENTS.md": AGENTS_MD, "CLAUDE.md": "AGENTS.md"},
}


def make_shop(root: Path) -> None:
    root.mkdir()
    git(root, "init", "-q")
    times: dict[str, int] = {}
    for n, (subject, files) in enumerate(COMMITS):
        for name in files:
            times[name] = times.get(name, 0) + 1
            stem = name.split("/")[1]
            write(root / f(name), "".join(f"def {stem}_step_{k}(order):\n    return order\n\n\n" for k in range(times[name] + 2)))
        git(root, "add", "-A")
        git(root, "commit", "-q", "-m", subject, when=1_700_000_000 + n * 86_400)
    write(root / ".context/core.md", CORE)
    for name, meta, text in RULES:
        write(root / f".context/rules/{name}.md", f"---\nid: {name}\n{meta}\n---\n{text}\n")


def tokens(text: str) -> int:
    return -(-len(text) // 4)


class Version:
    """One version of Tiffin AI, run from its source."""

    def __init__(self, src: Path):
        self.env = dict(os.environ, PYTHONPATH=str(src), PYTHONIOENCODING="utf-8")
        self.env.pop("CI", None)

    def run(self, root: Path, *args: str, stdin: str = "") -> subprocess.CompletedProcess:
        return subprocess.run([sys.executable, "-m", "tiffinai", *args], cwd=root, input=stdin, capture_output=True, text=True, encoding="utf-8", env=self.env)

    def hook(self, root: Path, event: dict) -> str:
        """What the agent gets from the hooks ``init`` installed for an event, as Claude Code would run them."""
        kind = event["hook_event_name"]
        about = event.get("tool_name") or event.get("agent_type") or event.get("source") or ""
        said = []
        settings = json.loads((root / ".claude/settings.json").read_text(encoding="utf-8"))
        for entry in settings["hooks"].get(kind, []):
            if entry.get("matcher") and not re.fullmatch(entry["matcher"], about):
                continue
            for hook in entry["hooks"]:
                done = self.run(root, *hook["command"].split()[1:], stdin=json.dumps(event))
                if done.returncode == 2:
                    said.append(done.stderr)
                elif done.stdout.strip():
                    said.append(json.loads(done.stdout)["hookSpecificOutput"]["additionalContext"])
        return "\n".join(said)

    def mcp(self, root: Path) -> dict[str, int]:
        """What the MCP server puts in the context: its instructions, and its tools' definitions."""
        hello = {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "overhead", "version": "0"}}
        proc = subprocess.Popen([sys.executable, "-m", "tiffinai", "serve"], cwd=root, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, encoding="utf-8", env=self.env)
        try:
            def ask(n: int, method: str, params: dict) -> dict:
                proc.stdin.write(json.dumps({"jsonrpc": "2.0", "id": n, "method": method, "params": params}) + "\n")
                proc.stdin.flush()
                while True:
                    answer = json.loads(proc.stdout.readline())
                    if answer.get("id") == n:
                        return answer["result"]

            started = ask(1, "initialize", hello)
            proc.stdin.write(json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}) + "\n")
            tools = ask(2, "tools/list", {})["tools"]
        finally:
            proc.kill()
            proc.wait()
        names = "\n".join(f"mcp__tiffinai__{t['name']}" for t in tools)
        full = [{"name": f"mcp__tiffinai__{t['name']}", "description": t.get("description", ""), "input_schema": t["inputSchema"]} for t in tools]
        return {"start": tokens(started.get("instructions") or "") + tokens(names), "all": tokens(json.dumps(full))}


def play(version: Version, root: Path, name: str, steps: list[tuple]) -> dict[str, int]:
    """The tokens one session's hooks add, per kind of event, and how often they are read again."""
    session = name.replace(" ", "-").replace(",", "")
    home = root.parent / "transcripts"
    home.mkdir(exist_ok=True)
    transcript = home / f"{session}.jsonl"
    transcript.write_text('{"type":"user"}\n', encoding="utf-8")
    out = {"prompts": 0, "files": 0, "helpers": 0, "again": 0}
    rules: dict[str, set[str]] = {"": set()}  # the rules each agent was sent in full
    kept: dict[str, int] = {"": 0}  # what is in each agent's context
    request = 0
    common = {"session_id": session, "transcript_path": str(transcript), "cwd": str(root)}

    def add(kind: str, agent: str, event: dict) -> None:
        text = version.hook(root, {**common, "prompt_id": f"{session}-{request}", **event})
        rules.setdefault(agent, set()).update(re.findall(r"^- \[([\w-]+)\]", text, re.MULTILINE))
        said = tokens(text)
        out["helpers" if agent else kind] += said
        out["again"] += kept[agent]  # this step's turn reads what was there before it
        kept[agent] += said

    for step in steps:
        kind, rest = step[0], step[1:]
        if kind == "prompt":
            request += 1
            add("prompts", "", {"hook_event_name": "UserPromptSubmit", "prompt": rest[0]})
        elif kind == "compact":
            kept[""] = 0
            with transcript.open("a", encoding="utf-8") as fh:
                fh.write('{"type":"system","subtype":"compact_boundary"}\n')
            add("files", "", {"hook_event_name": "SessionStart", "source": "compact"})
        elif kind == "helper":
            kept[rest[0]] = 0
            add("files", rest[0], {"hook_event_name": "SubagentStart", "agent_id": rest[0], "agent_type": rest[1]})
        else:
            agent = rest[1] if len(rest) > 1 else ""
            who = {"agent_id": agent, "agent_type": next(s[2] for s in steps if s[:2] == ("helper", agent))} if agent else {}
            add("files", agent, {"hook_event_name": "PostToolUse", "tool_name": "Read" if kind == "read" else "Edit", "tool_input": {"file_path": str(root / rest[0])}, **who})
    return {**out, "rules": {agent or "main": sorted(sent) for agent, sent in rules.items()}}


def source_of(rev: str, into: Path) -> Path:
    packed = subprocess.run(["git", "archive", rev, "src"], cwd=HERE, check=True, capture_output=True).stdout
    with tarfile.open(fileobj=io.BytesIO(packed)) as tar:
        tar.extractall(into, filter="data") if hasattr(tarfile, "data_filter") else tar.extractall(into)  # noqa: S202 - our own commit
    return into / "src"


def hook_timing(version: Version, work: Path, samples: int = 25) -> None:
    """Measure a configured checkout and a first read in a checkout with rules but without a cache."""
    shop = work / "shop"
    make_shop(shop)
    assert (done := version.run(shop, "init")).returncode == 0, done.stdout + done.stderr
    paths = ("shop/payments/refunds.py", ".context/rules/payments-refunds.md")
    changed = shop / paths[1]
    original = changed.read_text(encoding="utf-8")
    scenarios = {
        "Prompt, unchanged rules": [],
        "Read, unchanged rules": [],
        "Read, edited rule": [],
        "Read, no index": [],
    }

    def measure(name: str, root: Path, i: int, hook: str, **event) -> None:
        payload = json.dumps({"cwd": str(root), "session_id": f"{name}-{i}", **event})
        start = time.perf_counter()
        done = version.run(root, "hook", hook, stdin=payload)
        elapsed = (time.perf_counter() - start) * 1000
        assert done.returncode == 0, done.stderr
        if i >= 0:
            scenarios[name].append(elapsed)

    git(shop, "add", "-f", "--", ".context")
    git(shop, "commit", "-q", "-m", "Add checked-in rules")
    for i in range(-2, samples):
        read = {"tool_name": "Read", "tool_input": {"file_path": paths[0]}}
        measure("Prompt, unchanged rules", shop, i, "prompt", prompt=SHORT[0][1])
        measure("Read, unchanged rules", shop, i, "post-edit", **read)
        write(changed, original + f"Timing edit {i}.\n")
        measure("Read, edited rule", shop, i, "post-edit", **read)
        clone = work / f"clone-{i}"
        git(work, "clone", "-q", str(shop), str(clone))
        measure("Read, no index", clone, i, "post-edit", **read)
        shutil.rmtree(clone, ignore_errors=True)

    print(f"{'Hook wall time (ms)':27}{'median':>9}{'p95':>9}  ({samples} subprocesses per row)")
    for name, timings in scenarios.items():
        p95 = statistics.quantiles(timings, n=20, method="inclusive")[18]
        print(f"{name:27}{statistics.median(timings):9.1f}{p95:9.1f}")


def main() -> None:
    args = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    args.add_argument("--rev", help="Measure the code at this commit of this repository. Default: the code here.")
    args.add_argument("--json", action="store_true", help="Print the numbers as JSON.")
    args.add_argument("--hook-timing", action="store_true", help="Measure wall time for hooks instead of their output.")
    args.add_argument("--delivery", help="Set `tiffinai settings delivery` to this in every example (versions that have it).")
    chosen = args.parse_args()

    def set_up(version: "Version", root: Path) -> None:
        assert (done := version.run(root, "init")).returncode == 0, done.stdout + done.stderr
        if chosen.delivery:
            assert (done := version.run(root, "settings", "delivery", chosen.delivery)).returncode == 0, done.stdout + done.stderr
    results: dict[str, dict] = {}
    with tempfile.TemporaryDirectory(prefix="tiffinai-eval-overhead-", ignore_cleanup_errors=True) as tmp:
        work = Path(tmp).resolve()
        version = Version(source_of(chosen.rev, work / "code") if chosen.rev else HERE / "src")
        if chosen.hook_timing:
            hook_timing(version, work)
            return
        shop = work / "shop"
        make_shop(shop)
        set_up(version, shop)
        for name, steps in SESSIONS.items():
            results[name] = play(version, shop, name, steps)

        own = work / "tiffinai"
        git(work, "clone", "-q", "--no-local", str(HERE), str(own))
        git(own, "checkout", "-q", "-B", "example", FIXED_REV)
        (own / ".claude/settings.json").unlink(missing_ok=True)
        set_up(version, own)
        subjects = git(own, "log", "--no-merges", "-n", "10", "--format=%s", FIXED_REV).splitlines()
        results["this repository, ten requests"] = play(version, own, "own", [("prompt", s) for s in subjects])

        for n, (name, files) in enumerate(INSTRUCTIONS.items()):
            shop = work / f"shop-{n}"
            make_shop(shop)
            for rel, text in files.items():
                write(shop / rel, text)
            git(shop, "add", "-A")
            git(shop, "commit", "-q", "-m", "Add instructions")
            set_up(version, shop)
            results[f"{name}, five requests"] = play(version, shop, f"files-{n}", LONG)
        mcp = version.mcp(shop)
    if chosen.json:
        print(json.dumps({"sessions": results, "mcp": mcp}, indent=2))
        return
    print(f"{'Estimated tokens added by the hooks':45}{'with prompts':>13}{'with files':>12}{'to helpers':>12}{'total':>9}{'read again':>12}{'rules sent':>12}")
    for name, r in results.items():
        print(f"{name:45}{r['prompts']:>13,}{r['files']:>12,}{r['helpers']:>12,}{r['prompts'] + r['files'] + r['helpers']:>9,}{r['again']:>12,}{'+'.join(str(len(x)) for x in r['rules'].values()):>12}")
    print("Rules sent: how many different ones the main conversation got, and each helper after it.")
    print(f"\nMCP server: {mcp['start']:,} tokens when a session starts (instructions and tool names), {mcp['all']:,} for all tool definitions.")


if __name__ == "__main__":
    main()
