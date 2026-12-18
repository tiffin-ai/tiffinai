"""Rule templates for `tiffinai rule add <name>`: the most asked-for rules of the website's rule library.

Each one is the library's rule (same id, paths, why, check and message), so the website and the command
can't drift apart: tiffinai.dev's `scripts/check-templates.mjs` compares them with `tiffinai rule list
--templates --json`. Each also carries a change that breaks it and the same change put right, and
tests/test_rule_add.py runs both through the real checker.
"""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class Template:
    id: str
    description: str
    stacks: tuple[str, ...]
    paths: tuple[str, ...]
    why: str
    body: str
    kind: str  # grep or change
    message: str
    pattern: str = ""
    require: tuple[str, ...] = ()
    mode: str = ""  # "trial" where the library starts it on trial
    before: dict[str, str] = field(default_factory=dict)  # files the project has already
    bad: dict[str, str] = field(default_factory=dict)  # a change that breaks the rule
    good: dict[str, str] = field(default_factory=dict)  # the same change, put right
    limits: str = ""

    def to_json(self) -> dict:
        return {
            "id": self.id, "description": self.description, "stacks": list(self.stacks), "paths": list(self.paths),
            "why": self.why, "body": self.body, "kind": self.kind, "pattern": self.pattern or None,
            "require": list(self.require), "message": self.message, "mode": self.mode or None, "limits": self.limits,
            "example": {"violation": self.bad, "correction": self.good},
        }


TEMPLATES: tuple[Template, ...] = (
    Template(
        id="use-clock",
        description="Use clock.now() for timestamps, not datetime.now()",
        stacks=("Python",),
        paths=("app/**/*.py",),
        why="Tests freeze the clock; datetime.now() makes them flaky.",
        body="Call `clock.now()` for every timestamp in app code.",
        kind="grep",
        pattern=r"(?<![\w.])datetime\.now\(",
        message="Use clock.now() from app/clock.py.",
        before={"app/billing/refunds.py": "def issue(refund):\n    refund.done = True\n"},
        bad={"app/billing/refunds.py": "def issue(refund):\n    refund.issued_at = datetime.now()\n    refund.done = True\n"},
        good={"app/billing/refunds.py": "def issue(refund):\n    refund.issued_at = clock.now()\n    refund.done = True\n"},
        limits="Change clock.now() and app/clock.py to your project's own time helper. A line-based pattern: "
        "`from datetime import datetime as dt; dt.now()` is not caught.",
    ),
    Template(
        id="no-breakpoints",
        description="No breakpoint() or pdb left in Python code",
        stacks=("Python",),
        paths=("**/*.py",),
        why="A breakpoint left in stops the program the next time that line runs, in CI or in production.",
        body="Use the debugger while you work, and take it out before the change is pushed.",
        kind="grep",
        pattern=r"\bbreakpoint\(\)|\bpdb\.set_trace\(\)|^\s*import pdb\b",
        message="Remove the debugger call before you push.",
        before={"app/orders.py": "def total(order):\n    return sum(i.price for i in order.items)\n"},
        bad={"app/orders.py": "def total(order):\n    breakpoint()\n    return sum(i.price for i in order.items)\n"},
        good={"app/orders.py": "def total(order):\n    return sum(i.price for i in order.items)\n\n\ndef count(order):\n    return len(order.items)\n"},
        limits="Linters such as Ruff (T100) catch this too; use this rule where no linter runs.",
    ),
    Template(
        id="no-focused-tests",
        description="No .only or fit/fdescribe left in tests",
        stacks=("JavaScript", "TypeScript"),
        paths=("**/*.{test,spec}.{js,jsx,ts,tsx}",),
        why="One focused test makes the whole suite run only that test, and pass.",
        body="Focus tests while you work; never push them focused.",
        kind="grep",
        pattern=r"\b(describe|it|test)\.only\(|\bf(describe|it)\(",
        message="Remove .only: it skips every other test.",
        before={"src/cart/cart.test.ts": "it('adds an item', () => {\n  expect(add([], 1)).toEqual([1]);\n});\n"},
        bad={"src/cart/cart.test.ts": "it.only('adds an item', () => {\n  expect(add([], 1)).toEqual([1]);\n});\n"},
        good={"src/cart/cart.test.ts": "it('adds an item', () => {\n  expect(add([], 1)).toEqual([1]);\n});\n\nit('adds two', () => {\n  expect(add([1], 2)).toEqual([1, 2]);\n});\n"},
        limits="Only these spellings; a test runner's own flag (such as --forbid-only in Mocha) is stricter.",
    ),
    Template(
        id="no-console-log",
        description="No console.log in application code",
        stacks=("JavaScript", "TypeScript"),
        paths=("src/**/*.{js,jsx,ts,tsx}",),
        why="Stray console output shows internal data in every visitor's browser and buries real errors.",
        body="Use the project's logger. Remove console.log calls added while debugging.",
        kind="grep",
        pattern=r"\bconsole\.log\(",
        message="Remove console.log, or use the logger.",
        mode="trial",
        before={"src/orders.ts": "export async function load(id: string) {\n  return db.orders.get(id);\n}\n"},
        bad={"src/orders.ts": "export async function load(id: string) {\n  const order = await db.orders.get(id);\n  console.log('order', order);\n  return order;\n}\n"},
        good={"src/orders.ts": "export async function load(id: string) {\n  const order = await db.orders.get(id);\n  log.debug('order loaded', { id });\n  return order;\n}\n"},
        limits="Starts on trial: some projects log on purpose. ESLint's no-console does the same with configuration.",
    ),
    Template(
        id="no-print",
        description="Use the logger, not print()",
        stacks=("Python",),
        paths=("src/**/*.py",),
        why="print() output never reaches the logs in production.",
        body="Get a logger with `logging.getLogger(__name__)` and use it.",
        kind="grep",
        pattern=r"^\s*print\(",
        message="Use the logger, not print().",
        mode="trial",
        before={"src/reports/monthly.py": "def build(rows):\n    return sum(r.amount for r in rows)\n"},
        bad={"src/reports/monthly.py": "def build(rows):\n    total = sum(r.amount for r in rows)\n    print('total', total)\n    return total\n"},
        good={"src/reports/monthly.py": "def build(rows):\n    total = sum(r.amount for r in rows)\n    log.info('total %s', total)\n    return total\n"},
        limits="Starts on trial: command-line tools print on purpose; narrow `paths` to code that should log.",
    ),
    Template(
        id="new-field-needs-migration",
        description="A new Django model field comes with its migration",
        stacks=("Python", "Django"),
        paths=("**/models.py",),
        why="A field without a migration breaks the next deploy.",
        body="Run `python manage.py makemigrations` and add the migration in the same pull request as the field.",
        kind="change",
        pattern=r"models\.\w+(Field|Key)\(",
        require=("**/migrations/**",),
        message="Added a model field? Add its migration.",
        before={
            "app/billing/models.py": "class Refund(models.Model):\n    amount = models.IntegerField()\n",
            "app/billing/migrations/0001_initial.py": "# initial\n",
        },
        bad={"app/billing/models.py": "class Refund(models.Model):\n    amount = models.IntegerField()\n    issued_at = models.DateTimeField(null=True)\n"},
        good={
            "app/billing/models.py": "class Refund(models.Model):\n    amount = models.IntegerField()\n    issued_at = models.DateTimeField(null=True)\n",
            "app/billing/migrations/0002_refund_issued_at.py": "# adds issued_at\n",
        },
        limits="Any change under a migrations folder satisfies it; it can't tell whether the migration is the right one.",
    ),
    Template(
        id="prisma-schema-needs-migration",
        description="A Prisma schema change comes with a migration",
        stacks=("TypeScript", "Prisma"),
        paths=("prisma/schema.prisma",),
        why="The database only changes through migrations; a schema edit without one does nothing in production.",
        body="Every change to `schema.prisma` comes with the migration `prisma migrate dev` writes.",
        kind="change",
        require=("prisma/migrations/**",),
        message="Changed the schema? Run prisma migrate dev and add the migration.",
        before={"prisma/schema.prisma": "model Order {\n  id Int @id @default(autoincrement())\n}\n"},
        bad={"prisma/schema.prisma": "model Order {\n  id Int @id @default(autoincrement())\n  note String?\n}\n"},
        good={
            "prisma/schema.prisma": "model Order {\n  id Int @id @default(autoincrement())\n  note String?\n}\n",
            "prisma/migrations/20270105_order_note/migration.sql": "ALTER TABLE \"Order\" ADD COLUMN \"note\" TEXT;\n",
        },
        limits="Any schema edit counts, a comment included.",
    ),
    Template(
        id="new-code-needs-test",
        description="A new function comes with a test",
        stacks=("Python",),
        paths=("src/**/*.py",),
        why="Every behaviour change needs a test, or the next change breaks it without anyone noticing.",
        body="Add or change a test in `tests/` in the same pull request as new code.",
        kind="change",
        pattern=r"^\s*def [a-z]\w*\(",
        require=("tests/**",),
        message="Added a function? Add a test in tests/.",
        mode="trial",
        before={"src/shop/discounts.py": "RATE = 10\n", "tests/test_shop.py": "def test_rate():\n    assert True\n"},
        bad={"src/shop/discounts.py": "RATE = 10\n\n\ndef discount(total):\n    return total * RATE // 100\n"},
        good={
            "src/shop/discounts.py": "RATE = 10\n\n\ndef discount(total):\n    return total * RATE // 100\n",
            "tests/test_discounts.py": "def test_discount():\n    assert discount(100) == 10\n",
        },
        limits="Starts on trial. Any change under tests/ satisfies it, whether or not it tests the new function.",
    ),
    Template(
        id="changelog-entry",
        description="A code change comes with a changelog entry",
        stacks=("Any",),
        paths=("src/**",),
        why="People learn what changed from the changelog, not from the commits.",
        body="Say what changed for the people who use it, under the next version in `CHANGELOG.md`.",
        kind="change",
        require=("CHANGELOG.md",),
        message="Add a line to CHANGELOG.md under the next version.",
        mode="trial",
        before={"src/export/csv.py": "def export(rows):\n    return to_csv(rows)\n", "CHANGELOG.md": "# Changelog\n"},
        bad={"src/export/csv.py": "def export(rows):\n    return to_csv(rows, header=True)\n"},
        good={
            "src/export/csv.py": "def export(rows):\n    return to_csv(rows, header=True)\n",
            "CHANGELOG.md": "# Changelog\n\n- CSV exports have a header row.\n",
        },
        limits="Starts on trial: internal changes and refactors don't need an entry.",
    ),
)


def find(name: str) -> Template | None:
    return next((t for t in TEMPLATES if t.id == name), None)
