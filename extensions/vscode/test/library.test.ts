import assert from "node:assert/strict";
import { test } from "node:test";
import { EMPTY_RULE, readPlayground, Replay, RuleFields, RuleInfo, Suggestion, TemplateInfo } from "../src/engine/protocol";
import {
  cantTry, compareRuns, fieldsOf, guideStep, LIMITS, nameOf, NO_FILES_YET, Play, readId, readPath, readPlay, readRule, Run, sayPast, sayRule, sayVerdict, showRun,
    shownLines, showSuggestion, showTemplate, startOf, startOfRule,
  startOfTemplate, Tested,
} from "../src/webview/libraryModel";

const CLOCK: RuleFields = { ...EMPTY_RULE, id: "use-clock", why: "Tests freeze the clock.", paths: ["app/**/*.py"], literal: "datetime.now()", message: "Use clock.now().", trial: false };
const file = (path: unknown, after: unknown, before: unknown = null) => ({ path, before, after });
const asked = (files: unknown, rule: unknown = CLOCK) => readPlay({ rule, files });

/** An answer as the engine sends it. */
function answer(more: Record<string, unknown>): Tested {
  const result = readPlayground({ ok: true, outcome: "passed", would_block: false, summary: "", violations: [], new_lines: {}, matches: [], warnings: [], ...more });
  assert.ok(result.ok);
  return result;
}
const violation = (line: number | null, name = "app/a.py", trial = false) => ({ rule_id: "use-clock", message: "Use clock.now().", file: name, line, trial, why: "" });
const match = (line: number, text: string, flagged: boolean, reason = "", name = "app/a.py") => ({ file: name, line, text, flagged, reason });
const play = (after: Record<string, string>, before: Record<string, string> = {}, rule = CLOCK): Play => ({ rule, before, after });
const BROKEN: Run = { play: play({ "app/a.py": "a\nx = datetime.now()\n" }), result: answer({ outcome: "findings", would_block: true, violations: [violation(2)],
  new_lines: { "app/a.py": [1, 2] }, matches: [match(2, "x = datetime.now()", true, "a new line")] }) };

test("a test is read with its files, and a new file has no before", () => {
  const read = asked([file("app\\a.py", "x\r\ny\r\n", "x"), file("./b.py", "z")]);
  assert.ok(read.ok);
  assert.deepEqual(read.play.before, { "app/a.py": "x" });
  assert.deepEqual(read.play.after, { "app/a.py": "x\ny\n", "b.py": "z" });
  assert.equal(read.play.rule.literal, "datetime.now()");
});

test("what a test can't be says so next to the right control", () => {
  const field = (files: unknown, rule?: unknown) => { const read = asked(files, rule); return read.ok ? "ok" : read.field; };
  assert.equal(field([]), "files");
  assert.equal(field("a"), "files");
  assert.equal(field(Array.from({ length: LIMITS.files + 1 }, (_, i) => file(`${i}.py`, ""))), "files");
  assert.equal(field([file("a.py", ""), file("a.py", "")]), "files.1.path");
  assert.equal(field([file("", "x")]), "files.0.path");
  assert.equal(field([file("a.py", 5)]), "files.0.after");
  assert.equal(field([file("a.py", "", 5)]), "files.0.before");
  assert.equal(field([null]), "files.0.path");
  assert.equal(field([file("a.py", "x".repeat(LIMITS.file + 1))]), "files.0.after");
  assert.equal(field([file("a.py", "x".repeat(LIMITS.file)), file("b.py", "x".repeat(LIMITS.file))]), "files");
  assert.equal(field([file("a.py", "")], null), "");
  assert.equal(field([file("a.py", "")], { ...CLOCK, pattern: "x".repeat(LIMITS.text + 1) }), "pattern");
  assert.equal(field([file("a.py", "")], { ...CLOCK, paths: Array.from({ length: LIMITS.globs + 1 }, () => "a") }), "paths");
  assert.equal(field([file("constructor", ""), file("__proto__", "x")]), "ok");
});

test("a file's name stays inside the example", () => {
  for (const bad of ["../a.py", "a/../../b", "/etc/passwd", "C:\\x.py", "c:x", "a/", "a//b", "", "  ", "a\0b", "a\nb", 3, null,
    "x".repeat(LIMITS.path + 1)]) assert.equal(readPath(bad).ok, false, String(bad));
  assert.deepEqual(readPath(" .\\src\\a b.py "), { ok: true, path: "src/a b.py" });
});

test("a rule from the page keeps only what its kind has, and only what a rule can hold", () => {
  const read = readRule({ ...CLOCK, require: ["CHANGELOG.md"], paths: [" app/** ", ""], command: "rm -rf /", kind: "script" });
  assert.ok(read.ok);
  assert.deepEqual([read.rule.kind, read.rule.require, read.rule.paths, "command" in read.rule], ["grep", [], ["app/**"], false]);
  const change = readRule({ ...CLOCK, kind: "change", require: ["CHANGELOG.md", " "] });
  assert.deepEqual(change.ok && change.rule.require, ["CHANGELOG.md"]);
  assert.equal(readRule([]).ok, false);
  assert.deepEqual([readId("use-clock"), readId(4), readId("x".repeat(201))], ["use-clock", "", ""]);
});

test("after a fix it says that the finding is gone, and why", () => {
  const fixed: Run = { play: play({ "app/a.py": "a\nx = clock.now()\n" }), result: answer({ new_lines: { "app/a.py": [1, 2] } }) };
  assert.deepEqual(compareRuns(BROKEN, fixed), ["The finding is gone: line 2 no longer matches."]);
  const removed: Run = { play: play({ "app/a.py": "a\n" }), result: answer({}) };
  assert.deepEqual(compareRuns(BROKEN, removed), ["The finding is gone: the line it was about is not there any more."]);
  const old: Run = { play: play({ "app/a.py": "a\nx = datetime.now()\n" }, { "app/a.py": "x = datetime.now()\n" }),
    result: answer({ matches: [match(2, "x = datetime.now()", false, "was there before")] }) };
  assert.deepEqual(compareRuns(BROKEN, old), ["The finding is gone: line 2 still matches, but does not count (was there before)."]);
});

test("a finding is never called gone when the rule did not run", () => {
  for (const outcome of ["not_checked", "not_applicable", "no_changes", "no_rules", "approval_needed", "partial"]) {
    const now: Run = { play: play({ "docs/a.md": "x" }), result: answer({ outcome }) };
    assert.match(compareRuns(BROKEN, now).join(" "), /does not show that the finding is gone/, outcome);
    assert.equal(guideStep(2, now.result), 2, outcome);
    if (outcome !== "partial") assert.match(sayVerdict(now.result), /not a pass/);
    assert.notEqual(showRun(now).tone, "good", outcome);
  }
});

test("a finding that only moved is the same one, and new ones are named", () => {
  const moved: Run = { play: play({ "app/a.py": "a\nb\nx = datetime.now()\n" }), result: answer({ outcome: "findings", violations: [violation(3)] }) };
  assert.deepEqual(compareRuns(BROKEN, moved), ["The same as before: the finding is still there."]);
  const two: Run = { play: play({ "app/a.py": "a\nx = datetime.now()\n", "app/b.py": "y = datetime.now()\n" }),
    result: answer({ outcome: "findings", violations: [violation(2), violation(1, "app/b.py")] }) };
  assert.deepEqual(compareRuns(BROKEN, two), ["New finding: line 1 of app/b.py."]);
  const clean: Run = { play: play({ "app/a.py": "a\n" }), result: answer({}) };
  assert.deepEqual(compareRuns(clean, BROKEN), ["Now there is a finding: line 2."]);
  assert.deepEqual(compareRuns(clean, { ...clean, play: { ...clean.play, rule: { ...CLOCK, trial: true } } }),
    ["The same as before: no finding.", "The rule changed too since the last test."]);
});

test("a rule about another file says what the change has now", () => {
  const rule: RuleFields = { ...CLOCK, kind: "change", literal: "", require: ["CHANGELOG.md"], paths: ["src/**"] };
  const without: Run = { play: play({ "src/a.py": "x", "CHANGELOG.md": "#" }, { "CHANGELOG.md": "#" }, rule),
    result: answer({ outcome: "findings", violations: [violation(1, "src/a.py")] }) };
  const withIt: Run = { play: play({ "src/a.py": "x", "CHANGELOG.md": "# new" }, { "CHANGELOG.md": "#" }, rule), result: answer({}) };
  assert.deepEqual(compareRuns(without, withIt), ["The finding is gone. The change now also has CHANGELOG.md."]);
  assert.equal(showRun(without).findings[0].because, "The change has this file, and none that matches CHANGELOG.md.");
});

test("a result shows new and flagged lines, and why others don't count", () => {
  const run: Run = {
    play: play({ "app/a.py": "a\nx = datetime.now()\n", "app/old.py": "y = datetime.now()\n" }, { "app/old.py": "y = datetime.now()\n", "app/a.py": "a\n" }),
    result: answer({ outcome: "findings", would_block: true, violations: [violation(2)], new_lines: { "app/a.py": [2] },
      matches: [match(2, "x = datetime.now()", true, "a new line"), match(1, "y = datetime.now()", false, "was there before", "app/old.py")] }),
  };
  const shown = showRun(run);
  assert.deepEqual(shown.files.map((f) => [f.path, f.status]), [["app/a.py", "Changed"], ["app/old.py", "Not changed"]]);
  assert.deepEqual(shown.files[0].lines, [{ n: 1, text: "a", isNew: false, flagged: false, said: "" },
    { n: 2, text: "x = datetime.now()", isNew: true, flagged: true, said: "Use clock.now()." }]);
  assert.deepEqual(shown.files[1].lines[0], { n: 1, text: "y = datetime.now()", isNew: false, flagged: false, said: "matches, but does not count: was there before" });
  assert.deepEqual(shown.findings[0], { where: "app/a.py, line 2", because: "It matches: a new line.", message: "Use clock.now().", why: "Tests freeze the clock.", trial: false });
  assert.deepEqual(shown.ignored, [{ where: "app/old.py, line 1", text: "y = datetime.now()", reason: "was there before" }]);
  assert.match(shown.verdict, /would block/);
  assert.match(showRun({ ...run, result: answer({ outcome: "trial", violations: [violation(2, "app/a.py", true)] }) }).verdict, /nothing would be blocked/);
});

test("of a long file only what is around the new and flagged lines is shown", () => {
  const text = Array.from({ length: 1000 }, (_, i) => `line ${i + 1}`).join("\n");
  const lines = shownLines(text, new Set([500]), new Map());
  assert.deepEqual(lines.map((l) => ("skipped" in l ? `(${l.skipped})` : l.n)), ["(496)", 497, 498, 499, 500, 501, 502, 503, "(497)"]);
  assert.ok(shownLines(text, new Set(Array.from({ length: 1000 }, (_, i) => i + 1)), new Map()).length <= 601);
});

test("the demo's steps follow what the checker said", () => {
  assert.equal(guideStep(1, answer({})), 1); // nothing was found yet, so nothing can be gone
  assert.equal(guideStep(1, BROKEN.result), 2);
  assert.equal(guideStep(2, answer({})), 4);
  assert.equal(guideStep(4, BROKEN.result), 2);
});

test("examples, templates and rules of the project start with whole files", () => {
  const example = startOf({ id: "e", title: "E", rule: CLOCK, before: { "a.py": "1", "b.py": "2" }, after: { "a.py": "3" }, fixed: { "a.py": "4" }, limits: "" });
  assert.deepEqual([example.after, example.fixed], [{ "a.py": "3", "b.py": "2" }, { "a.py": "4", "b.py": "2" }]);
  const template = { id: "no-focused-tests", rule: CLOCK, before: {}, bad: { "a.ts": "it.only" }, good: {}, limits: "L" } as unknown as TemplateInfo;
  assert.deepEqual([startOfTemplate(template).title, startOfTemplate(template).rule.trial, startOfTemplate(template).fixed], ["No focused tests", true, null]);
  assert.deepEqual(startOfRule(CLOCK, { file: "app/x.py", text: "  y = 1" }).after, { "app/x.py": "  y = 1\n" });
  assert.deepEqual(startOfRule(CLOCK, { file: "app/x.py", text: "y" }).before, {});
  assert.deepEqual(Object.keys(startOfRule({ ...CLOCK, paths: ["src/**/*.{ts,tsx}"] }).after), ["src/example.ts"]);
});

const info = (more: Partial<RuleInfo>): RuleInfo => ({ id: "r", source: ".context/rules/r.md", kind: "grep", mode: "block", paths: [], owner: "", review_by: "",
  overdue: false, why: "", description: "", priority: "", message: "", pattern: "x", require: [], command: "", allowed: null, ...more });

test("rules that run a command, and guidance, can't be tried, and it says why", () => {
  assert.equal(cantTry(info({})), "");
  assert.equal(cantTry(info({ kind: "change" })), "");
  assert.match(cantTry(info({ kind: "lint", command: "ruff" })), /runs a command/);
  assert.match(cantTry(info({ kind: "script" })), /runs a command/);
  assert.match(cantTry(info({ kind: "guidance", mode: null })), /guidance/);
  assert.deepEqual([fieldsOf(info({})).pattern, fieldsOf(info({})).trial, fieldsOf(info({ mode: "trial" })).trial], ["x", false, true]);
});

test("a rule in words", () => {
  assert.equal(sayRule(CLOCK), 'Flags new lines with "datetime.now()" as written in app/**/*.py. Blocking: a finding has to be fixed.');
  assert.equal(sayRule({ ...CLOCK, kind: "change", literal: "", require: ["a", "b"], trial: true }),
    "Flags a change to app/**/*.py that comes without a change to a or b. On trial: it reports, and blocks nothing.");
  assert.equal(nameOf("no-console-log"), "No console log");
});

test("a template shows evidence of the project, never a guess, and nothing about a project that isn't there", () => {
  const t: TemplateInfo = { id: "use-clock", description: "d", stacks: ["Python"], why: "", limits: "", rule: CLOCK, before: {}, bad: { "a.py": "x" },
    good: { "a.py": "y" }, matches: 0, suggested: "18 files here match app/**/*.py.", inProject: "clock" };
  const here = showTemplate({ ...t, matches: 1 }, true), nowhere = showTemplate(t, false);
  assert.deepEqual([here.here, here.fits, here.inProject, here.why], ["1 file here matches its paths", true, "clock", "Tests freeze the clock."]);
  assert.deepEqual([nowhere.here, nowhere.suggested, nowhere.inProject], ["", "", ""]);
  assert.equal(showTemplate(t, true).here, "No file here matches its paths");
  assert.match(here.does, /On trial/); // whatever mode the template has, it is added on trial
  assert.match(NO_FILES_YET, /would check nothing now/);
});

test("past commits are evidence with numbers, and none are not called good", () => {
  const past: Replay = { rule: "r", asked: 200, commits: 200, relevant: 40, flaggedTotal: 3, linesTotal: 4,
    flagged: [{ commit: "abcdef0123456", day: "2026-12-01", subject: "Fix", hits: [{ file: "a.py", line: 3, text: "  x" }] }], today: 2, todayFiles: 1, whole: false, notes: ["A note."] };
  assert.deepEqual(sayPast(past), ["It would have flagged 3 of the last 200 commits. 40 touched files it is about.", "2 lines in 1 file match today.", "A note."]);
  assert.match(sayPast(null)[0], /Not tried/);
  assert.deepEqual(sayPast({ ...past, commits: 0, today: 0, notes: ["There are no commits to try it on yet."] }), ["There are no commits to try it on yet."]);
  const s: Suggestion = { id: "no-x", quote: "Never x", source: "CLAUDE.md", problem: "", flags: "", warnings: [], rule: CLOCK, text: "---", past, noisy: true };
  const shown = showSuggestion(s, new Set(["no-x"]));
  assert.deepEqual([shown.added, shown.noisy, shown.file, shown.examples], [true, true, ".context/rules/no-x.md", [{ commit: "abcdef012 2026-12-01 Fix", hits: ["a.py:3  x"] }]]);
  assert.equal(showSuggestion({ ...s, problem: "bad" }, new Set(["no-x"])).added, false);
  assert.match(showSuggestion({ ...s, rule: null }, new Set()).problem, /no rule/);
});
