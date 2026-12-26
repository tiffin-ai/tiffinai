// The rule form without VS Code: what its messages may say, the fields it sends, the first values it suggests, the order
// of answers, and results in words that claim no more than they know.

import assert from "node:assert/strict";
import { test } from "node:test";
import { EMPTY_RULE, readPlayground, readReplay, Replay, RuleFields } from "../src/engine/protocol";
import {
  commandRule, ENFORCE, exampleFile, fieldsOf, filesOf, Form, formOf, freeId, LIMITS, lineOfProblem, lineOfSetting, minimalEdit, Newest, normal, pathsFor, readBuilderMessage, readForm, readKept, sameCheck, tooLong,
  replayView, sayChange, SETTINGS, settingAt, SKELETONS, splitList, spotAt, suggestId, takenIds, testOf, testView,
} from "../src/webview/builderModel";

const FORM: Form = formOf({ kind: "grep", literal: "datetime.now()", message: "Use clock.now().", why: "Tests freeze the clock.", paths: ["app/**/*.py"] });
const TEST = { file: "app/a.py", before: "", after: "x = datetime.now()", others: "" };

test("a message with a whole form is read, and nothing else of it is kept", () => {
  const read = readBuilderMessage({ type: "change", seq: 3, round: 1, form: { ...FORM, extra: "<script>" }, test: { ...TEST, more: 1 }, other: true });
  assert.deepEqual(read, { type: "change", seq: 3, round: 1, form: FORM, test: TEST });
  for (const type of ["stop", "restore", "discard", "handWritten", "docs", "openFile"]) assert.deepEqual(readBuilderMessage({ type, form: 1 }), { type });
});

test("messages with wrong types are dropped", () => {
  const good = { type: "save", seq: 1, round: 0, form: FORM, test: TEST };
  assert.ok(readBuilderMessage(good));
  for (const bad of [null, undefined, "save", 7, [], {}, { type: "run" }, { type: 5 }, { type: "__proto__" }]) assert.equal(readBuilderMessage(bad), undefined);
  for (const seq of [undefined, "1", -1, 1.5, NaN, Infinity, 2 ** 60]) assert.equal(readBuilderMessage({ ...good, seq }), undefined, String(seq));
  for (const form of [undefined, null, "x", [], { ...FORM, kind: "lint" }, { ...FORM, kind: 1 }, { ...FORM, find: "glob" }, { ...FORM, trial: "false" }, { ...FORM, idTyped: undefined }, { ...FORM, paths: ["a"] }, { ...FORM, why: null }]) {
    assert.equal(readBuilderMessage({ ...good, form }), undefined, JSON.stringify(form));
  }
  for (const t of [undefined, { ...TEST, after: 5 }, { file: "a" }]) assert.equal(readBuilderMessage({ ...good, test: t }), undefined);
});

test("huge texts are dropped, and the longest ones allowed are not", () => {
  for (const name of ["literal", "pattern", "require", "message", "why", "paths", "id", "description", "text", "owner", "review_by", "fix_find", "fix_replace"] as const) {
    assert.ok(readForm({ ...FORM, [name]: "x".repeat(LIMITS[name]) }), name);
    assert.equal(readForm({ ...FORM, [name]: "x".repeat(LIMITS[name] + 1) }), undefined, name);
  }
  const long = { type: "test", seq: 0, round: 1, form: FORM, test: { ...TEST, after: "x".repeat(LIMITS.after + 1) } };
  assert.equal(readBuilderMessage(long), undefined);
  assert.deepEqual([tooLong(long)?.field, tooLong(long)?.type, tooLong(long)?.seq], ["after", "test", 0]); // the page is told, and doesn't wait
  assert.match(tooLong(long)!.text, /200,000 characters/);
  assert.equal(tooLong({ ...long, test: TEST }), undefined);
  assert.equal(tooLong({ type: "stop" }), undefined);
});

test("work kept from a closed form is checked like a message", () => {
  const kept = { form: FORM, test: TEST, at: 5, base: "" };
  assert.deepEqual(readKept(kept), kept);
  for (const bad of [undefined, null, 1, { ...kept, at: "5" }, { ...kept, form: {} }, { ...kept, base: undefined }]) assert.equal(readKept(bad), undefined);
});

test("only what the chosen kind uses is sent", () => {
  const everything: Form = { ...FORM, pattern: "x+", require: "migrations/**", fix_find: "a", fix_replace: "b", text: "Read this." };
  const literal = fieldsOf(everything);
  assert.deepEqual([literal.literal, literal.pattern, literal.require, literal.fix_find], ["datetime.now()", "", [], "a"]);
  const regex = fieldsOf({ ...everything, find: "regex" });
  assert.deepEqual([regex.literal, regex.pattern], ["", "x+"]);
  const change = fieldsOf({ ...everything, kind: "change" });
  assert.deepEqual([change.require, change.fix_find, change.fix_replace, change.literal], [["migrations/**"], "", "", "datetime.now()"]);
  const guidance = fieldsOf({ ...everything, kind: "guidance" });
  assert.deepEqual([guidance.literal, guidance.pattern, guidance.message, guidance.require, guidance.text], ["", "", "", [], "Read this."]);
});

test("a rule goes through the form and back unchanged", () => {
  const rule: RuleFields = {
    ...EMPTY_RULE, id: "no-print", kind: "grep", pattern: "^\\s*print\\(", paths: ["src/**/*.{py,pyi}", "tools/*.py"], message: "Use the logger.", why: "Nobody reads stdout.\nReally.",
    text: "Get a logger.", description: "No print()", trial: false, owner: "@ana", review_by: "2027-06-30", fix_find: "print(", fix_replace: "log.info(",
  };
  assert.deepEqual(fieldsOf(formOf(rule)), rule);
  assert.equal(formOf(rule).find, "regex");
  assert.equal(formOf({ ...rule, literal: "print()" }).find, "literal");
  assert.equal(formOf({}).trial, true); // new rules start on trial
  assert.equal(formOf({}).idTyped, false);
});

test("globs are split at lines and commas, but not inside braces", () => {
  assert.deepEqual(splitList("app/**/*.py, tests/**\r\n\n src/**/*.{ts,tsx} ,app/**/*.py"), ["app/**/*.py", "tests/**", "src/**/*.{ts,tsx}"]);
  assert.deepEqual(splitList("a{b,c\nd"), ["a{b,c", "d"]); // a brace that is never closed ends with its line
  assert.deepEqual(splitList(" , \n"), []);
});

test("paths for a rule from a file: its kind, in its top folder", () => {
  assert.equal(pathsFor("app/billing/refunds.py"), "app/**/*.py");
  assert.equal(pathsFor("src/cart/cart.test.ts"), "src/**/*.ts");
  assert.equal(pathsFor("manage.py"), "**/*.py");
  assert.equal(pathsFor("deploy/Dockerfile"), "deploy/Dockerfile");
  assert.equal(pathsFor(".env"), ".env");
  assert.equal(pathsFor("{a,b}/x.py"), "**/*.py"); // its folder would mean something else in a glob
  assert.equal(pathsFor(""), "");
});

test("a file to test with comes from the rule's first path", () => {
  for (const [glob, file] of [["app/**/*.py", "app/example.py"], ["**/*.{test,spec}.{js,ts}", "example.test.js"], ["src/**", "src/example"], ["app/**/models.py", "app/models.py"], ["./CHANGELOG.md", "CHANGELOG.md"], ["src/file?.c", "src/filex.c"]]) {
    assert.equal(exampleFile([glob]), file);
  }
  assert.equal(exampleFile([]), "src/example.py");
});

test("a name is suggested from what the rule says, and is free", () => {
  assert.equal(suggestId(FORM), "no-datetime-now");
  assert.equal(suggestId({ ...FORM, find: "regex", pattern: "(?<!x)y" }), "use-clock-now");
  assert.equal(suggestId({ ...FORM, kind: "change", paths: "app/**/models.py", require: "app/**/migrations/**" }), "models-needs-migrations");
  assert.equal(suggestId({ ...FORM, kind: "change", paths: "", require: "CHANGELOG.md" }), "needs-changelog");
  assert.equal(suggestId({ ...FORM, kind: "guidance", text: "Keep the functions small, please." }), "keep-functions-small");
  assert.equal(suggestId({ ...formOf({}), kind: "guidance" }), "new-rule");
  assert.match(suggestId({ ...FORM, literal: "é".repeat(80) + "x".repeat(200) }), /^[a-z0-9][a-z0-9-]{0,62}$/);

  assert.equal(freeId("use-clock", []), "use-clock");
  assert.equal(freeId("use-clock", ["use-clock"]), "use-clock-2");
  assert.equal(freeId("use-clock", ["Use-Clock", "use-clock-2"]), "use-clock-3");
  assert.equal(freeId("python-3", ["python-3"]), "python-4");
  assert.ok(freeId("x".repeat(63), ["x".repeat(63)]).length <= 63);
  assert.deepEqual(takenIds([{ id: "a", source: ".context/rules/b.md" }], { ".context/rules/c.md": "broken" }), ["a", "b", "c"]);
});

test("an example becomes a test, however its files are given", () => {
  assert.deepEqual(testOf({ before: "", after: "  x()", file: "app/a.py" }, []), { file: "app/a.py", before: "", after: "  x()", others: "" });
  assert.deepEqual(testOf({ before: { "m.py": "a\n", "same.py": "s\n" }, after: { "m.py": "b\n", "same.py": "s\n", "log.md": "new\n" } }, []), { file: "m.py", before: "a\n", after: "b\n", others: "log.md" });
  assert.deepEqual(testOf(undefined, ["app/**/*.py"]), { file: "app/example.py", before: "", after: "", others: "" });
  assert.deepEqual(testOf({ after: "x" }, ["app/**/*.py"]), { file: "app/example.py", before: "", after: "x", others: "" });
});

test("a test is sent as whole files", () => {
  assert.deepEqual(filesOf({ file: " .\\app\\a.py ", before: "", after: "x", others: "db/1.sql, app/a.py" }), { before: {}, after: { "app/a.py": "x\n", "db/1.sql": "changed\n" } });
  assert.deepEqual(filesOf({ file: "a.py", before: "old\n", after: "new\n", others: "" }), { before: { "a.py": "old\n" }, after: { "a.py": "new\n" } });
});

test("only the newest of what was asked for meanwhile runs, and an older answer says that it is out of date", async () => {
  const ran: number[] = [], late: number[] = [], go: (() => void)[] = [];
  const queue = new Newest<number>(async (n, outdated) => {
    ran.push(n);
    await new Promise<void>((resolve) => go.push(resolve));
    if (outdated()) late.push(n);
  });
  const settle = () => new Promise((r) => setImmediate(r));
  for (const n of [1, 2, 3, 4]) queue.push(n);
  await settle();
  assert.deepEqual(ran, [1]); // 2 and 3 are never asked
  go.shift()?.();
  await settle();
  assert.deepEqual([ran, late], [[1, 4], [1]]);
  go.shift()?.();
  await settle();
  assert.deepEqual(late, [1]); // 4 is the newest: its answer counts
  queue.push(5);
  await settle();
  queue.clear(); // the form was closed
  go.shift()?.();
  await settle();
  assert.deepEqual([ran, late], [[1, 4, 5], [1, 5]]);
});

test("an answer that fails does not stop the ones after it", async () => {
  const ran: number[] = [];
  const queue = new Newest<number>(async (n) => { ran.push(n); if (n === 1) throw new Error("no"); });
  queue.push(1);
  queue.push(2);
  await new Promise((r) => setImmediate(r));
  assert.deepEqual(ran, [1, 2]);
});

test("the smallest edit turns one text into the other", () => {
  const pairs = [["", "a"], ["abc", "abc"], ["aaa", "aa"], ["a\r\nb\r\n", "a\r\nc\r\n"], ["a\r\nb", "a\r\n\r\nb"], ["mode: trial\n---\n", "mode: block\n---\n"], ["x\r\n", "x\r\ny\r\n"]];
  for (const [before, after] of pairs) {
    const { start, end, text } = minimalEdit(before, after);
    assert.equal(before.slice(0, start) + text + before.slice(end), after, JSON.stringify([before, after]));
    assert.ok(!(before[start - 1] === "\r" && before[start] === "\n") && !(before[end - 1] === "\r" && before[end] === "\n"), "never between \\r and \\n");
  }
  const edit = minimalEdit("  mode: trial\n---\nText.\n", "  mode: block\n---\nText.\n");
  assert.ok(edit.start >= 8 && edit.end <= 13);
  assert.equal(normal("\uFEFFa\r\nb\r"), "a\nb\n");
});

test("a change that weakens a rule says so before it is saved", () => {
  const rule: RuleFields = { ...EMPTY_RULE, id: "x", kind: "grep", trial: false };
  assert.match(sayChange(rule, { ...rule, trial: true }), /blocks today.*stops nobody/);
  assert.match(sayChange(rule, { ...rule, kind: "guidance" }), /nothing is checked/);
  assert.match(sayChange({ ...rule, trial: true }, rule), /fails tiffinai check/);
  assert.equal(sayChange(rule, { ...rule, message: "Other words." }), "");
});

const played = (more: object) => {
  const result = readPlayground({ ok: true, outcome: "passed", would_block: false, summary: "", violations: [], new_lines: {}, matches: [], warnings: [], ...more });
  assert.ok(result.ok);
  return testView(result, "app/a.py");
};

test("a test says what was flagged, what was not and why, and never that the project is fine", () => {
  const violation = { rule_id: "x", message: "Use clock.now().", file: "app/a.py", line: 2, trial: false };
  const flagged = played({ outcome: "findings", would_block: true, violations: [violation], matches: [{ file: "app/a.py", line: 1, text: "old", flagged: false, reason: "was there before" }, { file: "app/a.py", line: 2, text: "new", flagged: true, reason: "a new line" }] });
  assert.deepEqual([flagged.state, flagged.marks], ["problem", { 2: "Use clock.now()." }]);
  assert.match(flagged.headline, /would be blocked/);
  assert.deepEqual(flagged.rows.map((r) => [r.label, r.stateText, r.hint]), [["app/a.py:2", "flagged", undefined], ["app/a.py:1", "matched, not flagged", "was there before"]]);
  assert.match(played({ outcome: "trial", violations: [{ ...violation, trial: true }] }).headline, /on trial.*block nothing/);
  assert.deepEqual(played({ summary: "Said by the engine.", warnings: ["path 'x' matches no files"] }).warnings, ["In this example: path 'x' matches no files"]);
  assert.equal(played({ outcome: "not_checked", summary: "Said by the engine." }).summary, "Said by the engine.");
  for (const outcome of ["passed", "not_applicable", "no_changes", "no_rules", "not_checked", "approval_needed", "partial"]) assert.notEqual(played({ outcome }).state, "good", outcome);
  for (const outcome of ["not_applicable", "no_changes", "no_rules", "not_checked"]) assert.match(played({ outcome }).headline, /^Not checked/, outcome);
});

const replayed = (more: object): Replay => {
  const result = readReplay({ rule: "x", asked: 200, commits: 200, relevant: 40, flagged: [], today: 0, today_files: 0, whole: false, ...more });
  assert.ok(result.ok);
  return result;
};
const commit = (n: number, hits = 1) => ({ commit: `${n}`.padStart(40, "a"), day: "2026-05-01", subject: `Change ${n}`, hits: Array.from({ length: hits }, (_, i) => ({ file: "app/a.py", line: i + 1, text: "  x = datetime.now()" })) });

test("a replay shows the engine's numbers, and what they can't tell", () => {
  const view = replayView(replayed({ flagged: [commit(1), commit(2, 9)], today: 3, today_files: 2 }));
  assert.equal(view.headline, "It would have flagged 2 of the last 200 commits (10 lines).");
  assert.deepEqual(view.stats.map((s) => s.value), ["200", "2", "10", "40", "3"]);
  assert.match(view.examples[1].detail ?? "", /app\/a\.py:1: x = datetime\.now\(\)\n[\s\S]*and 4 more$/);
  assert.match(view.notes.join(" "), /not proven mistakes/); // an engine before 0.15 sends no notes
  assert.doesNotMatch(JSON.stringify(view), /%|false[- ]positive/);

  const many = replayView(replayed({ flagged: Array.from({ length: 60 }, (_, i) => commit(i)), flagged_total: 70, lines_total: 90, notes: ["From the engine."] }));
  assert.deepEqual([many.examples.length, many.more, many.notes], [50, "20 older commits are not listed.", ["From the engine."]]);
});

test("a replay that says nothing about the rule is not a good sign", () => {
  const nothing = replayView(replayed({ relevant: 0 }));
  assert.equal(nothing.state, "neutral");
  assert.match(nothing.notes[0], /says nothing about the rule/);
  assert.match(replayView(replayed({})).notes[0], /or the rule misses it/);
  assert.match(replayView(replayed({ commits: 0, relevant: 0 })).headline, /no past commits/);
  assert.equal(replayView(replayed({ asked: 200, commits: 1, relevant: 1, flagged: [commit(1)], whole: true })).stats.length, 3); // no lines for a rule about whole changes
});

const FILE = ["---", "id: use-clock", "type: rule", "paths:", '  - "app/**"', "enforce:", "  kind: grep", "  ", "  fix:", "    find: a", "why: x", "", "---", "Text: more"];

test("what belongs at a place in a rule file", () => {
  assert.equal(spotAt(FILE, 0, 3), undefined);
  assert.equal(spotAt(FILE, 13, 5), undefined); // below the settings
  assert.equal(spotAt(FILE, 4, 6), undefined); // a list
  assert.equal(spotAt(FILE, 9, 4), undefined); // inside fix:
  const top = spotAt(FILE, 11, 0);
  assert.deepEqual([top?.settings, top?.key, top?.used], [SETTINGS, "", ["id", "type", "paths", "enforce", "why"]]);
  const inner = spotAt(FILE, 7, 2);
  assert.deepEqual([inner?.settings, inner?.key, inner?.used], [ENFORCE, "", ["kind", "fix"]]);
  assert.deepEqual([spotAt(FILE, 6, 10)?.key, spotAt(FILE, 6, 10)?.prefix, spotAt(FILE, 6, 10)?.settings], ["kind", "gr", ENFORCE]);
  assert.deepEqual([spotAt(FILE, 2, 6)?.key, spotAt(FILE, 2, 6)?.prefix], ["type", ""]);
  const flow = ["---", "enforce: {kind: grep, mo", "---"];
  assert.deepEqual([spotAt(flow, 1, 24)?.key, spotAt(flow, 1, 24)?.prefix, spotAt(flow, 1, 24)?.used], ["", "mo", ["kind"]]);
  assert.deepEqual([spotAt(flow, 1, 16)?.key, spotAt(flow, 1, 16)?.prefix], ["kind", ""]);
  assert.equal(spotAt(["---", 'enforce: {pattern: "a, b', "---"], 1, 24), undefined);
  assert.ok(spotAt(["---", "id: x", ""], 2, 0)); // the closing --- isn't written yet
  assert.equal(spotAt(["Just text"], 0, 4), undefined);
});

test("a problem is shown on the setting it names, else on the first line", () => {
  assert.equal(lineOfSetting(FILE, "enforce.kind"), 6);
  assert.equal(lineOfSetting(["---", "enforce: {kind: grep, mode: trial}", "---"], "enforce.mode"), 1);
  assert.equal(lineOfSetting(FILE, "enforce.mode"), -1);
  assert.equal(lineOfProblem(FILE, "type must be one of rule, concept, procedure, reference"), 2);
  assert.equal(lineOfProblem(FILE, "enforce.kind must be one of grep, lint, script, change"), 6);
  assert.equal(lineOfProblem(FILE, "chunk id is used 2 times"), 1);
  assert.equal(lineOfProblem(FILE, "grep enforcement needs a pattern"), 6);
  for (const other of ["invalid rule frontmatter", "chunk has no body", "constructor", "scope must be one of path, global"]) assert.equal(lineOfProblem(FILE, other), 0, other);
  assert.deepEqual([settingAt(FILE, 6, 3)?.name, settingAt(FILE, 6, 3)?.start, settingAt(FILE, 6, 9)], ["kind", 2, undefined]);
  assert.equal(settingAt(FILE, 13, 1), undefined);
});

test("rule files to fill in start on trial", () => {
  assert.match(commandRule("linter-passes"), /^---\nid: linter-passes\n[\s\S]*kind: lint[\s\S]*mode: trial\n---\n/);
  for (const s of SKELETONS) assert.ok(s.body.startsWith("---\nid: ") && (!s.body.includes("enforce:") || s.body.includes("mode: trial")), s.label);
});

test("what was found on past commits holds only for the rule that was tried", () => {
  assert.ok(sameCheck(FORM, { ...FORM, message: "other", why: "other", trial: !FORM.trial, id: "x" }));
  for (const change of [{ literal: "x" }, { pattern: "x" }, { paths: "x" }, { require: "x" }, { kind: "guidance" as const }]) assert.ok(!sameCheck(FORM, { ...FORM, ...change }), JSON.stringify(change));
});
