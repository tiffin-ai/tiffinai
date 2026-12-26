import assert from "node:assert/strict";
import { test } from "node:test";
import { commandLink, findingText, fixInstructions, judge, plan, sayLeftOut, sayRefusal, Text, visible } from "../src/checks/edits";
import { Finding } from "../src/checks/findings";

const found = (more: Partial<Finding> = {}): Finding => {
  const f: Finding = {
    key: "", ruleId: "use-clock", message: "Use clock.now() from app/clock.py.", file: "app/a.py", line: 2, severity: "blocking", why: "Tests freeze the clock.", owner: "",
    kind: "grep",
    fix: { before: "    x = datetime.now()", after: "    x = clock.now()" }, from: "file", stale: false, ...more,
  };
  return { ...f, key: more.key ?? `${f.ruleId}\0${f.file}\0${f.line}\0${f.message}` };
};
const text = (lines: string[], changed = false): Text => ({ lines: lines.length, line: (n) => lines[n - 1], changed });
const FILE = ["def f():", "    x = datetime.now()", "    return x"];

test("a fix is applied where the line still is what was checked", () => {
  assert.deepEqual(judge(found(), text(FILE)), { fix: found().fix });
  assert.deepEqual(judge(found(), text(FILE, true)), { fix: found().fix }, "an edit elsewhere in the file changes nothing about this line");
});

test("a line that changed, moved or is gone is left alone", () => {
  assert.equal(judge(found(), text(["def f():", "    y = datetime.now()"])).refused, "changed");
  assert.equal(judge(found(), text(["import x", ...FILE], true)).refused, "changed", "a line was added above it");
  assert.equal(judge(found(), text(["def f():", "    x = datetime.now()  "])).refused, "changed", "also a space counts");
  assert.equal(judge(found(), text(["def f():"])).refused, "changed", "the file is shorter now");
  assert.equal(judge(found(), text(["def f():", "    x = clock.now()"])).refused, "done");
});

test("in an edited file an equal line can have moved to that place, so it is not touched", () => {
  const twice = ["def f():", "    x = datetime.now()", "    x = datetime.now()"];
  assert.equal(judge(found(), text(twice, true)).refused, "unsure");
  assert.ok(judge(found(), text(twice)).fix, "as it was checked, each line is where the engine saw it");
});

test("nothing is applied for an old finding, outside the project, or without a fix", () => {
  assert.equal(judge(found({ stale: true }), text(FILE)).refused, "stale");
  assert.equal(judge(found(), "outside").refused, "outside");
  assert.equal(judge(found(), "unreadable").refused, "unreadable");
  assert.equal(judge(found({ fix: null }), text(FILE)).refused, "noFix");
  assert.equal(judge(found({ line: null }), text(FILE)).refused, "noLine");
  assert.equal(judge(found({ file: "" }), text(FILE)).refused, "noLine");
  for (const why of ["noFix", "noLine", "outside", "unreadable", "stale", "done", "changed", "unsure", "sameLine"] as const) assert.match(sayRefusal(why), /\.$/);
});

test("fix all: each finding once, one edit for each line, in the order of the files", () => {
  const b = found({ file: "app/b.py", line: 1, fix: { before: "a", after: "b" } });
  const files: Record<string, Text> = { "app/a.py": text(FILE), "app/b.py": text(["a"]) };
  const { edits, leftOut } = plan([b, found(), found()], (file) => files[file]);
  assert.deepEqual(edits.map((e) => [e.finding.file, e.fix.after]), [["app/a.py", "    x = clock.now()"], ["app/b.py", "b"]]);
  assert.deepEqual(leftOut, []);
  assert.equal(sayLeftOut(leftOut), "");
});

test("fix all: two fixes for one line are a conflict, unless they are the same edit", () => {
  const trial = found({ ruleId: "a-rule", severity: "trial", fix: { before: FILE[1], after: "    x = now()" } });
  const { edits, leftOut } = plan([trial, found()], () => text(FILE));
  assert.deepEqual(edits.map((e) => e.finding.ruleId), ["use-clock"], "the blocking rule goes first, whatever its name");
  assert.deepEqual(leftOut.map((l) => [l.finding.ruleId, l.why]), [["a-rule", "sameLine"]]);
  assert.equal(sayLeftOut(leftOut), "Left out: 1 finding on a line that another fix changes.");

  const same = plan([found({ ruleId: "a-rule" }), found()], () => text(FILE));
  assert.equal(same.edits.length, 1);
  assert.deepEqual(same.leftOut, []);
});

test("fix all: what is left out is counted by its reason", () => {
  const all = [found(), found({ line: 3, stale: true }), found({ line: 1, fix: null }), found({ line: 9 }), found({ file: "../b.py" }), found({ line: 7, fix: null })];
  const { edits, leftOut } = plan(all, (file) => (file.startsWith("..") ? "outside" : text(FILE)));
  assert.equal(edits.length, 1);
  assert.equal(sayLeftOut(leftOut), "Left out: 5 findings (2 whose rule defines no fix, 1 outside the project, 1 out of date, 1 on a line that changed since the check).");
});

test("fix all: a file is only looked at when a rule defines a fix for it", () => {
  plan([found({ fix: null }), found({ file: "", line: null })], () => assert.fail("nothing to read"));
});

test("a copied finding says what, where, why and whether it blocks", () => {
  assert.equal(findingText(found(), { title: "Use the project clock helper", found: "    x = datetime.now()" }), [
    "Use the project clock helper", "", "app/a.py:2", "", "Found:", "x = datetime.now()", "", "Expected:", "Use clock.now() from app/clock.py.", "", "Why:", "Tests freeze the clock.", "",
    "Rule: use-clock", "Mode: Blocking",
  ].join("\n"));
  const bare = findingText(found({ file: "", line: null, why: "", severity: "trial", stale: true, owner: "ana" }), { title: "Use clock.now() from app/clock.py." });
  assert.equal(bare, [
    "the change as a whole", "", "What to do:", "Use clock.now() from app/clock.py.", "", "Rule: use-clock", "Mode: On trial, it blocks nothing", "Owner: ana",
    "Out of date: something changed since this was checked.",
  ].join("\n"));
});

test("fix instructions hold nothing of the project's code", () => {
  const said = fixInstructions(found());
  assert.match(said, /^app\/a\.py:2: Use clock\.now\(\) from app\/clock\.py\.\nWhy: Tests freeze the clock\.\nRule: use-clock \(blocking\)\n/);
  assert.ok(!said.includes("datetime") && !said.includes("x ="));
});

test("a link keeps whatever a rule says inside its argument", () => {
  const ref = { folder: "C:\\work\\a b", finding: "r\x00a.py\x003\x00100% [x](command:evil) \"%41\" ')" };
  const link = commandLink("tiffinai.explainRule", ref);
  const query = link.slice("command:tiffinai.explainRule?".length);
  assert.ok(link.startsWith("command:tiffinai.explainRule?") && !/[()[\]\s"'<>]/.test(query), "nothing in it can end the link");
  const once = decodeURIComponent(query);
  assert.deepEqual(JSON.parse(once), [ref]);
  assert.deepEqual(JSON.parse(decodeURIComponent(once)), [ref], "VS Code decodes it twice");
});

test("a command is shown with what would hide or reorder it", () => {
  assert.equal(visible("npm test\n\tok é 漢"), "npm test\n\tok é 漢");
  assert.equal(visible("echo \u202eevil\u200b\x1b[2K\r"), "echo \\u202eevil\\u200b\\u001b[2K\\u000d");
});
