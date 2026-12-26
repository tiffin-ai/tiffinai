import assert from "node:assert/strict";
import { test } from "node:test";
import { CODES, EngineError } from "../src/engine/client";
import * as p from "../src/engine/protocol";

const malformed = (e: unknown) => e instanceof EngineError && e.code === CODES.malformed;

/** A check as 0.15 answers it. */
const report = (over: Record<string, unknown> = {}) => ({
  outcome: "passed", complete: true, nothing_checked: "", base: { name: "main", commit: "abc" }, rules_from: "this folder", files: ["app/a.py"], rules: ["no-print"],
  violations: [], on_unchanged_lines: [], not_checked: [], unchecked: [], notes: [], untracked: [], ...over,
});
/** The same from 0.12 to 0.14, word for word as they say it. */
const old = (over: Record<string, unknown> = {}) => ({
  failed: false, nothing_checked: "", base: { name: "your last commit", commit: "abc" }, rules_from: "this folder", files: ["app/a.py"], rules: ["no-print"],
  violations: [], on_unchanged_lines: [], not_checked: [], notes: [], ...over,
});
const violation = (over: Record<string, unknown> = {}) => ({ rule_id: "no-print", message: "No print.", file: "app/a.py", line: 3, trial: false, why: null, owner: null, ...over });

test("every reader refuses an answer that is not what it should be", () => {
  const readers: Record<string, (raw: unknown) => unknown> = {
    readInfo: p.readInfo, readRules: p.readRules, readFileRules: p.readFileRules, readReport: p.readReport, readApprovals: p.readApprovals, readFields: p.readFields,
    readDraft: p.readDraft, readSaved: p.readSaved, readRuleFile: p.readRuleFile, readModeChange: p.readModeChange, readReplay: p.readReplay, readTemplates: p.readTemplates,
    readExamples: p.readExamples, readPlayground: p.readPlayground, readSuggestBrief: p.readSuggestBrief, readSuggestions: p.readSuggestions, readAdded: p.readAdded,
    readInitPreview: p.readInitPreview, readHealth: p.readHealth, readContext: p.readContext, readInsights: p.readInsights, readRoute: p.readRoute, readTurn: p.readTurn,
  };
  const all = Object.keys(p).filter((name) => name.startsWith("read"));
  assert.deepEqual(Object.keys(readers).sort(), all.sort(), "every reader is tested here");
  for (const [name, read] of Object.entries(readers)) {
    for (const raw of [undefined, null, 7, "text", true, []]) assert.throws(() => read(raw), malformed, `${name}(${JSON.stringify(raw)})`);
  }
});

test("an answer with a part missing or of the wrong kind is refused, not shown by half", () => {
  const cases: [string, () => unknown][] = [
    ["info without a root", () => p.readInfo({ initialized: true })],
    ["rules that are no list", () => p.readRules({ rules: { a: 1 } })],
    ["a rule that is text", () => p.readRules({ rules: ["no-print"] })],
    ["a rule without an id", () => p.readRules({ rules: [{ id: "a", source: "a.md" }, { source: "b.md" }] })],
    ["a rule without a file", () => p.readRules({ rules: [{ id: "a" }] })],
    ["a file's rule without an id", () => p.readFileRules({ path: "a.py", rules: [{ applies: true }] })],
    ["a file without rules", () => p.readFileRules({ path: "a.py" })],
    ["a check without findings", () => p.readReport({ outcome: "passed", rules: ["a"] })],
    ["a finding without a message", () => p.readReport(report({ violations: [violation(), { rule_id: "x" }] }))],
    ["a finding without a rule", () => p.readReport(report({ violations: [{ message: "x" }] }))],
    ["an odd problem on an old line", () => p.readReport(report({ on_unchanged_lines: [null] }))],
    ["an odd unchecked rule", () => p.readReport(report({ unchecked: ["lint"] }))],
    ["an odd unchecked rule, before 0.15", () => p.readReport(old({ not_checked: ["lint"] }))],
    ["commands that are no list", () => p.readApprovals({})],
    ["a command without its text", () => p.readApprovals({ commands: [{ id: "lint", state: "waiting" }] })],
    ["a draft without a path", () => p.readDraft({ ok: true, text: "x" })],
    ["a replay without commits", () => p.readReplay({ ok: true, commits: 3 })],
    ["a commit that is text", () => p.readReplay({ flagged: ["abc"] })],
    ["a template without a rule", () => p.readTemplates({ templates: [{ id: "a" }] })],
    ["a template without an id", () => p.readTemplates({ templates: [{ rule: {} }] })],
    ["an example without an id", () => p.readExamples({ examples: [{ rule: {} }] })],
    ["a test without findings", () => p.readPlayground({ ok: true, outcome: "passed" })],
    ["suggestions that are no list", () => p.readSuggestions({ ok: true })],
    ["a preview without changes", () => p.readInitPreview({ ok: true, root: "/x" })],
    ["health without sections", () => p.readHealth({ version: "1" })],
    ["a section without items", () => p.readHealth({ sections: [{ name: "CLI" }] })],
    ["context with an odd rule", () => p.readContext({ rules: [3] })],
    ["rework without its totals", () => p.readInsights({ rework: { block: { rules: [] }, trial: { rules: [] } } })],
    ["a route without its reasons", () => p.readRoute({ recommended: {} })],
  ];
  for (const [what, read] of cases) assert.throws(read, malformed, what);
});

test("what did not work is said, with the field it is about", () => {
  assert.deepEqual(p.readDraft({ ok: false, error: "The pattern is not valid.", field: "pattern" }), { ok: false, error: "The pattern is not valid.", field: "pattern" });
  assert.deepEqual(p.readSaved({ ok: false }), { ok: false, error: "The rule was not saved.", field: "" });
  assert.equal(p.readSaved({ ok: true }).ok, false, "saved, but where? then it is not said to be saved");
  assert.equal(p.readModeChange({ ok: true, before: "x" }).ok, false, "no empty file is written over a rule");
  assert.equal(p.readRuleFile({}).ok, false);
  assert.equal(p.readReplay({ ok: false, error: "No such rule." }).ok, false);
  assert.equal(p.readPlayground({}).ok, false);
  assert.equal(p.readSuggestions({}).ok, false);
  assert.equal(p.readAdded({ saved: ["a"] }).ok, false);
  assert.equal(p.readInitPreview({ error: "x" }).ok, false);
});

test("the project and its rules, also from an engine that says less", () => {
  assert.deepEqual(p.readInfo({ root: "/shop", set_up: true, delivery: "legacy", routing: { mode: "off" } }), { root: "/shop", initialized: true, git: null, delivery: "legacy", routing: "off" });
  assert.deepEqual(p.readInfo({ root: "/shop", set_up: true, initialized: false, git: false }), { root: "/shop", initialized: false, git: false, delivery: "", routing: "" });
  // What 0.13.2 answers.
  const listed = { id: "no-print", source: ".context\\rules\\g.md", kind: "grep", mode: "block", paths: ["app/**", 7], owner: null, review_by: "2026-01-31", why: "", description: "d", priority: "should" };
  const { rules, broken } = p.readRules({ rules: [listed], broken: { ".context/rules/b.md": "invalid rule frontmatter", x: 7 } }, "2026-02-01");
  assert.deepEqual(rules[0], {
    id: "no-print", source: ".context/rules/g.md", kind: "grep", mode: "block", paths: ["app/**"], owner: "", review_by: "2026-01-31", overdue: true, why: "", description: "d", priority: "should",
    message: "", pattern: "", require: [], command: "", allowed: null,
  });
  assert.deepEqual(broken, { ".context/rules/b.md": "invalid rule frontmatter" });
  const one = (over: object) => p.readRules({ rules: [{ id: "a", source: "a.md", ...over }] }, "2026-02-01").rules[0];
  assert.equal(one({ review_by: "2026-02-01" }).overdue, false);
  assert.equal(one({ review_by: "soon" }).overdue, false);
  assert.equal(one({ review_by: "2026-01-01", overdue: false }).overdue, false, "the engine knows better");
  assert.deepEqual([one({}).mode, one({ mode: "BLOCK" }).mode, one({ mode: "trial" }).mode, one({ kind: "llm" }).kind], [null, null, "trial", "guidance"]);
  assert.deepEqual([one({}).allowed, one({ allowed: true }).allowed, one({ allowed: "yes" }).allowed], [null, true, null]);
});

test("a check is read as it is", () => {
  const r = p.readReport(report({
    outcome: "findings", complete: false, files: ["app/a.py", "app/b.py"], untracked: ["app/b.py"], notes: ["The rules here differ."],
    violations: [violation({ file: "app\\a.py", why: "Logs go to logging.", owner: "ana", kind: "grep", fix: { before: "print(x)", after: "log(x)" } }), violation({ line: null, file: null, trial: true })],
    on_unchanged_lines: [violation({ line: 9 })],
    unchecked: [{ rule_id: "lint", source: ".context/rules/l.md", reason: "approval", detail: "ruff check" }, { rule_id: "x", reason: "asleep" }],
  }));
  assert.deepEqual(r.violations[0], { rule_id: "no-print", message: "No print.", file: "app/a.py", line: 3, trial: false, why: "Logs go to logging.", owner: "ana", kind: "grep", fix: { before: "print(x)", after: "log(x)" } });
  assert.deepEqual([r.violations[1].file, r.violations[1].line, r.violations[1].trial], ["", null, true]);
  assert.equal(r.onUnchangedLines[0].line, 9);
  assert.deepEqual(r.unchecked.map((u) => u.reason), ["approval", "invalid"]);
  assert.deepEqual([r.outcome, r.complete, r.untracked, r.base], ["findings", false, ["app/b.py"], { name: "main", commit: "abc" }]);
});

test("a fix is only read when it is one whole line for another", () => {
  const fix = (f: unknown) => p.readReport(report({ violations: [violation({ fix: f })] })).violations[0].fix;
  assert.deepEqual(fix({ before: "a", after: "" }), { before: "a", after: "" });
  for (const bad of [null, "x", {}, { before: "a" }, { before: "a", after: "a" }, { before: "a", after: "b\nc" }, { before: "a\r", after: "b" }, { before: 1, after: 2 }]) assert.equal(fix(bad), null, JSON.stringify(bad));
  for (const line of [0, -1, "3", NaN]) assert.equal(p.readReport(report({ violations: [violation({ line })] })).violations[0].line, null);
});

test("a success has to be earned, whatever the engine calls it", () => {
  const outcome = (over: Record<string, unknown>) => p.readReport(report(over)).outcome;
  assert.equal(outcome({}), "passed");
  assert.equal(outcome({ rules: [] }), "not_checked");
  assert.equal(outcome({ unchecked: [{ rule_id: "lint", reason: "approval" }] }), "partial");
  assert.equal(outcome({ complete: false }), "partial");
  assert.equal(outcome({ violations: [violation()] }), "findings");
  assert.equal(outcome({ violations: [violation({ trial: true })] }), "trial");
  assert.equal(outcome({ outcome: "partial", violations: [violation()] }), "findings");
  assert.equal(outcome({ outcome: "splendid" }), "not_checked", "a word from a newer engine is no success");
  assert.equal(outcome({ outcome: "" }), "not_checked");
  for (const word of ["partial", "no_rules", "no_changes", "not_applicable", "approval_needed", "not_checked"]) assert.equal(outcome({ outcome: word, complete: false }), word);
});

test("what 0.12 to 0.14 say in a sentence is the same outcome", () => {
  const read = (over: Record<string, unknown>) => { const r = p.readReport(old(over)); return [r.outcome, r.complete]; };
  const only = "the only rule is not about the changed files", waiting = "every rule about these files runs a command, and none of them may run yet";
  const none = "no rule in .context/ has a check (rules from this folder)", broken = { source: ".context/rules/b.md", reason: "invalid rule frontmatter" };
  const whole = "[needs-doc] is about the whole change, so it was not checked: name no files to check it.";
  assert.deepEqual(read({}), ["passed", true]);
  assert.deepEqual(read({ violations: [violation()] }), ["findings", true]);
  assert.deepEqual(read({ violations: [violation({ trial: true })] }), ["trial", true]);
  assert.deepEqual(read({ nothing_checked: only, rules: [] }), ["not_applicable", false]);
  assert.deepEqual(read({ nothing_checked: "none of the 12 rules is about the changed files", rules: [] }), ["not_applicable", false]);
  assert.deepEqual(read({ nothing_checked: "there are no changes compared with your last commit", rules: [], files: [] }), ["no_changes", false]);
  assert.deepEqual(read({ nothing_checked: "there are no changes", rules: [], files: [] }), ["no_changes", false]);
  assert.deepEqual(read({ nothing_checked: none, rules: [] }), ["no_rules", false]);
  assert.deepEqual(read({ nothing_checked: none, rules: [], not_checked: [broken] }), ["not_checked", false], "the one that can't be read may have a check");
  assert.deepEqual(read({ nothing_checked: waiting, rules: [], not_checked: [{ rule_id: "lint", command: "ruff check" }] }), ["approval_needed", false]);
  assert.deepEqual(read({ nothing_checked: waiting, rules: [], not_checked: [{ rule_id: "lint", command: "ruff check" }, broken] }), ["not_checked", false]);
  assert.deepEqual(read({ not_checked: [{ rule_id: "lint", command: "ruff check" }] }), ["partial", false]);
  assert.deepEqual(read({ not_checked: [broken] }), ["partial", false]);
  assert.deepEqual(read({ notes: [whole] }), ["partial", false]);
  assert.deepEqual(read({ notes: [whole], nothing_checked: only, rules: [] }), ["not_checked", false], "it is about the file, only not checked");
  assert.deepEqual(read({ notes: ["[bad] was not checked: grep enforcement needs a pattern (.context/rules/bad.md)"] }), ["partial", false]);
  assert.deepEqual(read({ notes: ["The rules here differ from those on main, which a pull request is checked with: add --rules-from base to use those."] }), ["passed", true]);
  // When it can't check at all it sends this and nothing else.
  const git = p.readReport({ violations: [], note: "This folder is not a git repository, so there is nothing to compare with. Name files and add --all." });
  assert.deepEqual([git.outcome, git.complete, git.reason.slice(0, 20)], ["not_checked", false, "This folder is not a"]);
  assert.equal(p.readReport({ violations: [] }).outcome, "not_checked");
});

test("the rules that old engines only mention in a note are listed as not checked", () => {
  const r = p.readReport(old({ notes: ["[needs-doc] is about the whole change, so it was not checked: name no files to check it.", "[bad] was not checked: grep enforcement needs a pattern (.context/rules/bad.md)", "Look out."] }));
  assert.deepEqual(r.unchecked.map((u) => [u.rule_id, u.reason]), [["needs-doc", "whole_change"], ["bad", "invalid"]]);
  assert.equal(r.unchecked[1].detail, "grep enforcement needs a pattern (.context/rules/bad.md)");
  assert.deepEqual(r.notes, ["Look out."], "and not said twice");
  // An engine that lists them itself is believed.
  assert.deepEqual(p.readReport(report({ notes: ["[a] was not checked: x"] })).unchecked, []);
});

test("commands, forms and files are read whole", () => {
  assert.deepEqual(p.readApprovals({ commands: [{ id: "lint", command: "ruff check", files: ["ruff.toml"], state: "changed", description: "Lint" }, { id: "t", command: "pytest", state: "sure" }] }),
    [{ id: "lint", description: "Lint", command: "ruff check", files: ["ruff.toml"], state: "changed" }, { id: "t", description: "", command: "pytest", files: [], state: "waiting" }]);
  assert.deepEqual(p.readFields({}), p.EMPTY_RULE, "a new rule starts on trial");
  assert.equal(p.readFields({ trial: false }).trial, false);
  assert.equal(p.readFields({ kind: "script" }).kind, "grep");
  assert.deepEqual(p.readFileRules({ path: "a.py", rules: [{ id: "x", applies: "yes", why: "its paths don't match" }] }).rules, [{ id: "x", applies: false, why: "its paths don't match" }]);
  assert.deepEqual(p.readDraft({ ok: true, path: ".context\\rules\\no-now.md", text: "x" }), { ok: true, path: ".context/rules/no-now.md", id: "no-now", text: "x", warnings: [], pattern: "", files: null });
  const file = p.readRuleFile({ ok: true, source: "a.md", text: "x", editable: true });
  assert.ok(file.ok && !file.editable, "without its fields there is nothing to edit in the form");
});

test("a replay, a test in the playground and a session's answer are read", () => {
  const replay = p.readReplay({ rule: "a", commits: 40, flagged: [{ commit: "abc", day: "2026-01-01", subject: "s", hits: [{ file: "a.py", line: 2, text: "x" }, { file: "a.py", line: 3, text: "y" }] }] });
  assert.ok(replay.ok);
  assert.deepEqual([replay.flaggedTotal, replay.linesTotal, replay.today], [1, 2, 0]);
  const played = p.readPlayground({ ok: true, outcome: "wow", violations: [violation()], new_lines: { "a.py": [1, "2", 3] }, matches: [{ file: "a.py", line: 1, text: "x", flagged: true, reason: "new" }], would_block: 1 });
  assert.ok(played.ok);
  assert.deepEqual([played.outcome, played.wouldBlock, played.newLines["a.py"], played.matches.length], ["not_checked", false, [1, 3], 1]);
  assert.deepEqual(p.readTurn({ observed_model: "m", model_confirmed: "true", spent: "3", denied: ["Bash", "Bash"] }), { observedModel: "m", requestedModel: "", confirmed: false, spent: 0, denied: ["Bash"], error: "", sessionId: "" });
  const health = p.readHealth({ version: "1", status: "great", sections: [{ name: "CLI", items: [{ label: "x", status: "ok" }, { label: "y", status: "fine" }] }] });
  assert.deepEqual([health.status, health.sections[0].items.map((i) => i.status)], ["note", ["ok", "note"]], "an unknown word is not called ok");
  const insights = p.readInsights({ days: 30, errors: { usage: "No transcripts." } });
  assert.deepEqual([insights.rework, insights.overhead, insights.usage, insights.errors], [null, null, null, { usage: "No transcripts." }]);
});
