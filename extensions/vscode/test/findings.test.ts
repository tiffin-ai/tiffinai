import assert from "node:assert/strict";
import { test } from "node:test";
import { applicable, BROKEN, Finding, FindingsStore, fixPrompt, group, neighbour } from "../src/checks/findings";
import { CheckReport, readReport } from "../src/engine/protocol";

type V = { rule: string; file?: string; line?: number | null; trial?: boolean; message?: string; kind?: string; why?: string; fix?: object };
const violation = ({ rule, file = "app/a.py", line = 3, trial = false, message = `${rule} says no.`, ...rest }: V) => ({ rule_id: rule, message, file, line, trial, ...rest });

/** A check that ran ``rules`` on ``files``, and what it left out. */
function report(found: V[], { files = ["app/a.py"], rules = ["use-clock", "no-print"], ...rest }: { files?: string[]; rules?: string[]; outcome?: string; unchecked?: object[] } = {}): CheckReport {
  return readReport({ outcome: "passed", complete: !rest.unchecked, files, rules, violations: found.map(violation), ...rest });
}
const NOT_CHECKED = report([], { outcome: "not_checked", rules: [], files: [] });
const shown = (s: FindingsStore) => s.all.map((f) => `${f.ruleId} ${f.file}:${f.line ?? "-"}${f.stale ? " stale" : ""}`);

test("findings are on the right line, and trial rules only warn", () => {
  const s = new FindingsStore(undefined, true);
  s.setFile("app/a.py", report([{ rule: "use-clock", file: "app\\a.py", why: "Tests freeze the clock.", kind: "grep" }, { rule: "no-print", line: null, trial: true }, { rule: "other", file: "app/b.py" }]));
  assert.deepEqual(s.of("app/a.py").map((f) => [f.ruleId, f.line, f.severity, f.why, f.kind, f.from]), [["no-print", null, "trial", "", "", "file"], ["use-clock", 3, "blocking", "Tests freeze the clock.", "grep", "file"]]);
  assert.deepEqual(s.of("App/A.py").length, 2, "the same file, on a disk that ignores case");
  assert.deepEqual(s.counts(), { blocking: 1, trial: 1, stale: 0 });
  assert.deepEqual(s.counts("app/b.py"), { blocking: 0, trial: 0, stale: 0 });
  const strict = new FindingsStore(undefined, false);
  strict.setFile("app/a.py", report([{ rule: "no-print" }]));
  assert.equal(strict.of("App/a.py").length, 0);
});

test("a finding is there once, whichever check saw it", () => {
  const s = new FindingsStore(undefined, true);
  s.setFile("app/a.py", report([{ rule: "no-print" }, { rule: "no-print" }]));
  assert.equal(s.all.length, 1);
  s.setChanges(report([{ rule: "no-print" }, { rule: "use-clock", file: "app/b.py" }], { files: ["app/a.py", "app/b.py"] }));
  s.setFile("App/a.py", report([{ rule: "no-print", file: "App/a.py" }]));
  assert.deepEqual(s.counts(), { blocking: 2, trial: 0, stale: 0 });
  assert.equal(s.files.length, 2);
});

test("a check of a file replaces what its rules found, and tells", () => {
  const s = new FindingsStore();
  let told = 0;
  const off = s.onDidChange(() => told++);
  s.setFile("app/a.py", report([{ rule: "use-clock" }, { rule: "no-print", line: 9 }]));
  s.setFile("app/a.py", report([{ rule: "no-print", line: 8 }]));
  assert.deepEqual(shown(s), ["no-print app/a.py:8"]);
  s.setFile("app/a.py", report([]));
  assert.deepEqual(shown(s), []);
  assert.equal(told, 3);
  off.dispose();
  s.setFile("app/a.py", report([{ rule: "no-print" }]));
  assert.equal(told, 3);
});

test("a finding does not go away because nobody looked", () => {
  const s = new FindingsStore();
  s.setFile("app/a.py", report([{ rule: "no-print" }]));
  s.setFile("app/a.py", NOT_CHECKED);
  assert.deepEqual(shown(s), ["no-print app/a.py:3 stale"]);
  s.setChanges(report([{ rule: "no-print" }, { rule: "no-print", file: "app/b.py" }], { files: ["app/a.py", "app/b.py"] }));
  s.setChanges(NOT_CHECKED, ["app/b.py"]);
  assert.deepEqual(shown(s), ["no-print app/a.py:3", "no-print app/b.py:3 stale"]);
  s.setChanges(report([], { outcome: "not_checked", rules: [] })); // also when it names files
  assert.deepEqual(shown(s), ["no-print app/a.py:3 stale", "no-print app/b.py:3 stale"]);
  s.setFile("app/a.py", report([{ rule: "no-print" }]));
  s.setFile("app/a.py", report([], { rules: ["use-clock"], unchecked: [{ rule_id: "no-print", reason: "invalid" }] }));
  assert.deepEqual(shown(s)[0], "no-print app/a.py:3 stale", "its rule could not run");
});

test("what a check of one file can't see stays, marked as from before", () => {
  const kinds: Record<string, string> = { "needs-doc": "change", ruff: "lint", "no-print": "grep" };
  const s = new FindingsStore((id) => kinds[id] ?? "");
  const all: V[] = [{ rule: "needs-doc" }, { rule: "ruff", line: 5 }, { rule: "no-print", line: 7 }];
  s.setChanges(report(all, { rules: ["needs-doc", "ruff", "no-print"] }));
  assert.deepEqual(s.all.map((f) => f.kind), ["change", "lint", "grep"], "the kind comes from the rule when the engine doesn't say");
  s.setFile("app/a.py", report([], { rules: ["no-print"], unchecked: [{ rule_id: "ruff", reason: "approval" }] }));
  assert.deepEqual(shown(s), ["needs-doc app/a.py:3 stale", "ruff app/a.py:5 stale"]);
  // The rule ran after all, in a check of only some files: then it does say.
  s.setChanges(report([], { rules: ["no-print", "ruff"], unchecked: [{ rule_id: "needs-doc", reason: "whole_change" }] }), ["app/a.py"]);
  assert.deepEqual(shown(s), ["needs-doc app/a.py:3 stale"]);
  // It started, and did not get to the end.
  s.setChanges(report([{ rule: "ruff", line: 5 }], { rules: ["ruff"] }));
  s.setChanges(report([], { rules: ["ruff"], unchecked: [{ rule_id: "ruff", reason: "did_not_finish" }] }), ["app/a.py"]);
  assert.deepEqual(shown(s), ["ruff app/a.py:5 stale"]);
  // The rule was deleted: its findings go with it.
  delete kinds.ruff;
  s.setFile("app/a.py", report([]));
  assert.deepEqual(shown(s), []);
});

test("findings of a rule file that broke stay until it can be read again", () => {
  const kinds: Record<string, string> = { "no-print": "grep" };
  const s = new FindingsStore((id) => kinds[id] ?? "");
  s.setFile("app/a.py", report([{ rule: "no-print" }]));
  kinds["no-print"] = BROKEN;
  const unreadable = { rules: ["use-clock"], unchecked: [{ source: ".context/rules/no-print.md", reason: "unreadable" }] };
  s.setFile("app/a.py", report([], unreadable));
  s.setChanges(report([], unreadable));
  assert.deepEqual(shown(s), ["no-print app/a.py:3 stale"]);
  kinds["no-print"] = "grep";
  s.setFile("app/a.py", report([]));
  assert.deepEqual(shown(s), []);
});

test("a file without new lines has no findings", () => {
  const s = new FindingsStore(() => "lint");
  s.setChanges(report([{ rule: "ruff" }], { rules: ["ruff"] }));
  s.setFile("app/a.py", report([], { outcome: "no_changes", rules: [], files: [] }));
  assert.deepEqual(shown(s), []);
});

test("a check of the whole change replaces everything it could look at", () => {
  const s = new FindingsStore();
  s.setChanges(report([{ rule: "no-print" }, { rule: "ruff", file: "app/b.py" }, { rule: "ruff", file: "app/gone.py" }, { rule: "ruff", file: "", line: null }], { files: ["app/a.py", "app/b.py", "app/gone.py"], rules: ["no-print", "ruff"] }));
  assert.equal(s.of("").length, 1);
  s.setChanges(report([{ rule: "use-clock" }], { files: ["app/a.py", "app/b.py"], unchecked: [{ rule_id: "ruff", reason: "approval" }] }));
  assert.deepEqual(shown(s), ["ruff :- stale", "use-clock app/a.py:3", "ruff app/b.py:3 stale"], "not what is about a file that is no longer part of the change");
  s.setChanges(report([]));
  assert.deepEqual(shown(s), []);
  s.setFile("app/a.py", report([{ rule: "no-print" }]));
  s.setChanges(report([], { outcome: "no_changes", rules: [], files: [] }));
  assert.deepEqual(shown(s), []);
});

test("a check of some files loses nothing it found, and leaves the other files alone", () => {
  const s = new FindingsStore(undefined, true);
  s.setChanges(report([{ rule: "no-print", file: "app/b.py" }, { rule: "needs-doc", file: "", line: null, kind: "change" }], { files: ["app/b.py"] }));
  s.setChanges(report([{ rule: "ruff", file: "", line: null, message: "exit code 2" }, { rule: "ruff", file: "app/c.py" }, { rule: "no-print", file: "app/a.py" }], { rules: ["ruff", "no-print"] }), ["App/a.py"]);
  assert.deepEqual(shown(s), ["needs-doc :- stale", "ruff :-", "no-print app/a.py:3", "no-print app/b.py:3", "ruff app/c.py:3"]);
  assert.ok(s.of("app/a.py").every((f) => f.from === "changes"));
});

test("marks for findings that are out of date come and go", () => {
  const s = new FindingsStore(undefined, true);
  let told = 0;
  s.onDidChange(() => told++);
  s.markStale();
  assert.equal(told, 0, "nothing to say");
  s.setChanges(report([{ rule: "no-print" }, { rule: "no-print", file: "app/b.py" }], { files: ["app/a.py", "app/b.py"] }));
  s.staleIn(["APP/a.py"]);
  s.staleIn(["app/a.py"]);
  assert.equal(told, 2, "said once");
  assert.deepEqual(s.counts(), { blocking: 2, trial: 0, stale: 1 });
  s.setFile("app/a.py", report([{ rule: "no-print" }]));
  assert.equal(s.counts().stale, 0);
  s.markStale();
  assert.equal(s.counts().stale, 2);
  s.remove("app/a.py");
  s.remove("app/none.py");
  assert.deepEqual(shown(s), ["no-print app/b.py:3 stale"]);
  s.remove("app"); // a folder
  assert.equal(s.all.length, 0);
  s.setFile("apple.py", report([{ rule: "no-print", file: "apple.py" }]));
  s.remove("app");
  assert.equal(s.all.length, 1, "a name that starts the same is another file");
  const before = told;
  s.clear();
  s.clear();
  assert.equal(told, before + 1);
});

const make = (found: V[]): Finding[] => {
  const s = new FindingsStore(undefined, true);
  s.setChanges(report(found, { files: found.map((f) => f.file ?? "app/a.py") }));
  return s.all;
};

test("findings are grouped in an order that stays", () => {
  const found = make([{ rule: "b", file: "z.py" }, { rule: "a", file: "z.py", line: 1, trial: true }, { rule: "a", file: "a.py" }, { rule: "a", file: "", line: null }]);
  assert.deepEqual(group(found, "severity").map((g) => [g.label, g.items.length]), [["Blocking", 3], ["Trial", 1]]);
  assert.deepEqual(group(found, "file").map((g) => [g.label, g.items.length]), [["The change as a whole", 1], ["a.py", 1], ["z.py", 2]]);
  assert.deepEqual(group(found, "rule").map((g) => [g.key, g.items.map((f) => f.file)]), [["a", ["", "a.py", "z.py"]], ["b", ["z.py"]]]);
  assert.deepEqual(group([], "file"), []);
});

test("the next and the previous finding, round at the end", () => {
  const found = make([{ rule: "x", file: "app/a.py", line: 3 }, { rule: "x", file: "app/a.py", line: 9 }, { rule: "x", file: "app/b.py", line: 2 }, { rule: "x", file: "", line: null }]);
  const go = (file: string, line: number, step: 1 | -1) => { const f = neighbour(found, file, line, step, true); return f && `${f.file}:${f.line}`; };
  assert.equal(go("app/a.py", 1, 1), "app/a.py:3");
  assert.equal(go("app/a.py", 3, 1), "app/a.py:9");
  assert.equal(go("App/A.py", 3, 1), "app/a.py:9");
  assert.equal(go("app/a.py", 9, 1), "app/b.py:2");
  assert.equal(go("app/b.py", 2, 1), "app/a.py:3");
  assert.equal(go("app/a.py", 3, -1), "app/b.py:2");
  assert.equal(go("app/a.py", 5, -1), "app/a.py:3");
  assert.equal(go("app/aa.py", 1, 1), "app/b.py:2"); // a file without findings, between the two
  assert.equal(go("", 0, 1), "app/a.py:3");
  assert.equal(neighbour(make([{ rule: "x", file: "", line: null }]), "app/a.py", 1, 1), undefined);
  assert.equal(neighbour([], "app/a.py", 1, 1), undefined);
});

test("instructions for a fix have no code of the project's unless it was asked for", () => {
  const [f] = make([{ rule: "use-clock", message: "Use clock.now().", why: "Tests freeze the clock.", fix: { before: "secret = now()", after: "secret = clock.now()" } }]);
  const plain = fixPrompt(f);
  for (const wanted of ["use-clock (blocking)", "app/a.py:3", "Use clock.now().", "Tests freeze the clock.", "tiffinai check"]) assert.ok(plain.includes(wanted), wanted);
  assert.ok(!plain.includes("secret") && !plain.includes("```"));
  assert.ok(fixPrompt(f, { line: "secret = now()", paths: ["app/**"] }).includes("secret = now()"));
  assert.ok(fixPrompt(f, { paths: ["app/**"] }).includes("The rule is about: app/**"));
  const [whole] = make([{ rule: "x", file: "", line: null, trial: true }]);
  assert.ok(fixPrompt(whole).includes("Where: the change as a whole") && fixPrompt(whole).includes("on trial, it blocks nothing"));
});

test("a fix is only for the line it was made for", () => {
  const [f] = make([{ rule: "x", fix: { before: "a = now()", after: "a = clock.now()" } }]);
  assert.deepEqual(applicable(f, "a = now()"), { before: "a = now()", after: "a = clock.now()" });
  for (const text of ["a = now() ", " a = now()", "", undefined]) assert.equal(applicable(f, text), undefined);
  assert.equal(applicable({ ...f, stale: true }, "a = now()"), undefined);
  assert.equal(applicable({ ...f, line: null }, "a = now()"), undefined);
  assert.equal(applicable({ ...f, fix: null }, "a = now()"), undefined);
});
