// What the sidebar and the status bar say: above all, that nothing which was not checked looks like a success.

import assert from "node:assert/strict";
import { test } from "node:test";
import { Finding, FindingsStore, GroupBy } from "../src/checks/findings";
import type { FileStatus, LastCheck } from "../src/checks/service";
import { CheckReport, Insights, Outcome, readInsights, readReport, readRules } from "../src/engine/protocol";
import type { ProjectState } from "../src/workspace/project";
import {
  clock, FileFacts, filterChoices, filterRules, findingsTree, insightNodes, isFiltered, lineNotes, mostBroken, newestPass, Node, overview, overviewRows, ProjectFacts, RuleFilter, rulesTree,
  sayFile, sayFilter, sayNothingFound, sayProject, sayScope, skipped, statusLines, statusMenu, statusText, waiting,
} from "../src/views/model";

const NOW = new Date(2026, 11, 27, 14, 5, 30).getTime();
const RULES = readRules({
  rules: [
    {
      id: "use-clock", source: ".context/rules/use-clock.md", kind: "grep", mode: "block", paths: ["app/**/*.py"], owner: "@billing", review_by: "2026-01-01",
      why: "Tests freeze the clock.", description: "Use the project's clock", message: "Use clock.now().",
    },
    { id: "no-print", source: ".context/rules/no-print.md", kind: "grep", mode: "trial", paths: [], message: "Use the logger." },
    { id: "ruff", source: ".context/rules/ruff.md", kind: "lint", mode: "block", paths: ["**/*.py"], command: "ruff check {files}", allowed: false },
    { id: "migrations", source: ".context/rules/migrations.md", kind: "change", mode: "trial", paths: ["app/models.py"], require: ["migrations/**"], owner: "@data" },
    { id: "style", source: ".context/rules/style.md", kind: "guidance", mode: null, paths: [], description: "Prefer short functions" },
  ],
  broken: { ".context/rules/bad.md": "line 3: no message" },
}, "2026-12-27");

const report = (outcome: Outcome, more: Record<string, unknown> = {}): CheckReport =>
  readReport({
    outcome, complete: outcome !== "partial" && outcome !== "not_checked", violations: [], files: ["app/a.py"], rules: ["use-clock", "no-print"], unchecked: [],
    ...more,
  });
const NONE_RAN = { rules: [] };
const status = (r: CheckReport | undefined, more: Partial<FileStatus> = {}): FileStatus => ({
  state: "done", report: r, at: NOW - 12_000, error: "", outdated: false, ...more,
});
const last = (r: CheckReport | undefined, more: Partial<LastCheck> = {}): LastCheck => ({
  report: r, at: NOW - 60_000, state: "done", error: "", outdated: false, asked: {}, ...more,
});

const violation = (rule_id: string, file: string, line: number | null, trial = false, more: Record<string, unknown> = {}) => ({
  rule_id, message: `${rule_id} says no`, file, line, trial, why: "Because.", ...more,
});
function found(...violations: ReturnType<typeof violation>[]): Finding[] {
  const store = new FindingsStore(() => "grep", false);
  store.setChanges(readReport({ outcome: "findings", violations, files: ["x"], rules: ["use-clock"], unchecked: [] }));
  return store.all;
}
const TWO = found(violation("use-clock", "app/a.py", 42), violation("no-print", "app/b.py", 3, true));

const project = (more: Partial<ProjectFacts> = {}): ProjectFacts => ({
  name: "shop", folder: "/work/shop", state: "ready", problem: "", version: "0.15.0", rules: RULES.rules, broken: {}, findings: [], running: false, files: [],
  ...more,
});
const file = (more: Partial<FileFacts> = {}): FileFacts => ({ rel: "app/a.py", dirty: false, findings: [], ...more });
const text = (p: ProjectFacts | undefined, f?: FileFacts, window = p?.state ?? "idle") => statusText({ window: window as ProjectState, project: p, file: f }).text;
const labels = (nodes: Node[]) => nodes.map((n) => n.label);
const all = (nodes: Node[]): Node[] => nodes.flatMap((n) => [n, ...all(n.children ?? [])]);
const row = (nodes: Node[], label: string | RegExp): Node => {
  const got = all(nodes).find((n) => (typeof label === "string" ? n.label === label : label.test(n.label)));
  assert.ok(got, `there is a row ${label} in ${all(nodes).map((n) => n.label).join(" | ")}`);
  return got;
};
const tip = (n: Node) => (n.tooltip ?? []).map((l) => `${l.label ? `${l.label}: ` : ""}${l.text}`).join("\n");

// --- the status bar -----------------------------------------------------------------------------------------------

test("the status bar has a text for every state of the window and the project", () => {
  const said: Record<string, string> = {};
  for (const window of ["noFolder", "virtual", "untrusted"] as const) said[window] = statusText({ window }).text;
  for (const state of [
    "idle", "starting", "noCli", "incompatible", "failed", "notSetUp", "noRules", "noChecks", "ready",
  ] as const) said[state] = text(project({ state }), file());
  assert.deepEqual(said, {
    noFolder: "Tiffin AI", virtual: "Tiffin: Not checked", untrusted: "Tiffin: Not checked", idle: "Tiffin AI", starting: "Tiffin AI", noCli: "Tiffin: Setup required", incompatible: "Tiffin: Setup required",
    failed: "Tiffin: Offline", notSetUp: "Tiffin: Setup required", noRules: "Tiffin: Not checked", noChecks: "Tiffin: Not checked", ready: "Tiffin: Not checked",
  });
  assert.equal(text(project()), "Tiffin AI"); // ready, and no file of it is open
  assert.equal(statusText({ window: "ready", project: project() }).says, "Tiffin AI: no file of the project is open");
  assert.equal(statusText({ window: "untrusted", project: project() }).text, "Tiffin: Not checked"); // trust comes before what is known
});

test("only a file that passed, as it is on screen, is called checked", () => {
  const passed = status(report("passed"));
  assert.equal(text(project(), file({ status: passed })), "Tiffin: Checked");
  assert.equal(text(project(), file({ status: passed, dirty: true })), "Tiffin: Not checked");
  assert.equal(text(project(), file({ status: { ...passed, outdated: true } })), "Tiffin: Not checked");
  assert.equal(text(project(), file({ status: { ...passed, state: "checking" } })), "Tiffin: Checking…");
  assert.equal(text(project(), file({ status: { ...passed, state: "failed" } })), "Tiffin: Not checked");
  assert.equal(text(project(), file({ status: { ...passed, state: "tooBig" } })), "Tiffin: Not checked");
  assert.equal(text(project(), file()), "Tiffin: Not checked");
  for (const outcome of ["no_rules", "no_changes", "not_applicable", "approval_needed", "not_checked"] as const) {
    assert.equal(text(project(), file({ status: status(report(outcome, NONE_RAN)) })), "Tiffin: Not checked", outcome);
  }
  assert.equal(text(project(), file({ status: status(report("partial", { unchecked: [{ rule_id: "ruff", reason: "approval" }] })) })), "Tiffin: Partly checked");
});

test("a check of the changes says something about its files, but not that a rule is about them", () => {
  const passed = last(report("passed")), says = (p: Partial<ProjectFacts>, f: Partial<FileFacts> = {}) => {
    const s = sayFile(project(p), file(f));
    return [s.state, s.words, s.outcome];
  };
  assert.deepEqual(says({ last: passed }), ["covered", "no findings in the checked changes", undefined]);
  assert.equal(text(project({ last: passed }), file()), "Tiffin AI"); // neither checked nor not checked
  assert.equal(text(project({ last: passed }), file({ dirty: true })), "Tiffin: Not checked");
  assert.equal(text(project({ last: passed }), file({ rel: "app/other.py" })), "Tiffin: Not checked"); // it was not among them
  assert.equal(text(project({ last: { ...passed, outdated: true } }), file()), "Tiffin: Not checked");
  assert.equal(text(project({ last: { ...passed, state: "cancelled", outdated: true } }), file()), "Tiffin: Not checked");
  // Findings in other files are not this file's.
  const others = last(report("findings", { violations: [violation("use-clock", "app/b.py", 1)] }), { at: NOW });
  assert.deepEqual(says({ last: others }), ["covered", "no findings in the checked changes", undefined]);
  // A check of the file alone leaves commands out; the check of the changes after it ran them all.
  const partial = status(report("partial", { unchecked: [{ rule_id: "ruff", reason: "whole_change" }] }));
  assert.equal(says({ last: passed }, { status: partial })[2], "partial"); // that check was before
  assert.equal(says({ last: { ...passed, at: NOW } }, { status: partial })[2], "passed");
  assert.equal(says({ last: others }, { status: partial })[2], "passed");
  assert.equal(says({ last: last(report("partial", { unchecked: [{ rule_id: "ruff", reason: "did_not_finish" }] }), { at: NOW }) }, { status: partial })[2], "partial");
  const nothing = status(report("not_applicable", NONE_RAN));
  assert.equal(text(project({ last: { ...passed, at: NOW } }), file({ status: nothing })), "Tiffin: Not checked"); // no rule is about it, whatever ran on the others
});

test("a running check comes before issues, and issues before a file that passed", () => {
  const passed = file({ status: status(report("passed")) });
  assert.equal(text(project({ findings: TWO, running: true }), passed), "Tiffin: Checking…");
  assert.equal(text(project({ findings: TWO }), passed), "Tiffin: 2 issues");
  assert.equal(text(project({ findings: TWO.slice(0, 1) }), passed), "Tiffin: 1 issue");
  assert.equal(text(project({ findings: TWO, state: "failed" }), passed), "Tiffin: Offline");
  const trial = statusText({ window: "ready", project: project({ findings: TWO.slice(1) }) });
  assert.deepEqual([trial.icon, trial.says], ["warning", "Tiffin AI: 0 blocking findings and 1 trial finding in shop"]);
  assert.equal(statusText({ window: "ready", project: project({ findings: TWO }) }).icon, "error");
});

test("the tooltip has the file, the rules that ran, the last pass, the findings and what was skipped", () => {
  const partial = report("partial", { unchecked: [{ rule_id: "ruff", reason: "approval", detail: "ruff check" }] });
  const f = file({ status: status(partial) }), p = project({
    findings: TWO, files: [{ rel: "app/a.py", status: status(partial) }],
    last: last(report("findings", { base: { name: "main", commit: "abc" }, files: ["app/b.py"] })),
  });
  const said = Object.fromEntries(statusLines({ window: "ready", project: p, file: f }, { what: "b.py", at: NOW - 60_000 }, NOW).map((l) => [l.label, l.text]));
  assert.deepEqual(said, {
    "Current file": "app/a.py: partly checked", "Rules that ran on it": "2: use-clock, no-print", "Last check that passed": "b.py, at 14:04", "Blocking findings": "1, compared with main",
    "Trial findings": "1, compared with main", "Not checked": "1: ruff", Project: "shop, ready", Engine: "tiffinai 0.15.0, running",
  });
  const none = statusLines({ window: "ready", project: project() }, undefined, NOW).map((l) => `${l.label}: ${l.text}`);
  assert.ok(none.includes("Last check that passed: none since the window opened") && none.includes("Blocking findings: 0 in what was checked") && none.includes("Not checked: nothing was checked yet"));
  const failed = statusLines({ window: "failed", project: project({ state: "failed", problem: "It broke.", version: "" }) }, undefined, NOW);
  assert.deepEqual(failed.map((l) => l.text), ["shop, engine not running", "not running. It broke."]);
});

test("the newest pass is remembered, and a partial check is not one", () => {
  assert.equal(newestPass(project({ files: [{ rel: "app/a.py", status: status(report("partial")) }] })), undefined);
  const pass = newestPass(project({ files: [{ rel: "app/a.py", status: status(report("passed")) }], last: last(report("passed")) }));
  assert.deepEqual(pass, { what: "a.py", at: NOW - 12_000 });
  assert.deepEqual(newestPass(project(), pass), pass);
  assert.deepEqual(newestPass(project({ last: last(report("passed"), { at: NOW }) }), pass), { what: "your changes", at: NOW });
  assert.equal(clock(NOW, NOW), "at 14:05");
  assert.equal(clock(new Date(2026, 11, 24, 9, 1).getTime(), NOW), "on 2026-12-24 at 09:01");
});

test("the menu starts with what is needed, and offers only what can work", () => {
  const menu = (window: string, p?: ProjectFacts, f?: FileFacts) => statusMenu({ window: window as ProjectState, project: p, file: f }).map((i) => i.command.replace("tiffinai.", ""));
  assert.equal(menu("noFolder")[0], "vscode.openFolder");
  assert.equal(menu("untrusted")[0], "workbench.trust.manage");
  assert.equal(menu("noCli", project({ state: "noCli" }))[0], "install");
  assert.equal(menu("incompatible", project({ state: "incompatible" }))[0], "install");
  assert.equal(menu("failed", project({ state: "failed" }))[0], "retry");
  assert.equal(menu("notSetUp", project({ state: "notSetUp" }))[0], "initProject");
  assert.ok(!menu("notSetUp", project({ state: "notSetUp" })).includes("checkContribution"));
  const allowed = RULES.rules.map((r) => ({ ...r, allowed: r.command ? true : null }));
  assert.deepEqual(
    menu("ready", project({ rules: allowed }), file()),
    ["checkFile", "checkContribution", "showFindings", "showFileRules", "createRule", "inspectContext", "doctor", "openSettings"]
  );
  assert.deepEqual(menu("ready", project({ rules: allowed })), ["checkContribution", "showFindings", "createRule", "inspectContext", "doctor", "openSettings"]);
  assert.deepEqual(menu("ready", project({ running: true }), file()).slice(0, 3), ["cancelCheck", "approveCommands", "checkFile"]);
  assert.ok(!menu("ready", project({ running: true }), file()).includes("checkContribution"));
});

// --- one file -----------------------------------------------------------------------------------------------------

test("a file says how it stands, and since when that is not so any more", () => {
  const words = (f: Partial<FileFacts>, p: Partial<ProjectFacts> = {}) => sayFile(project(p), file(f)).words;
  const own = TWO.slice(0, 1), stale = own.map((f) => ({ ...f, stale: true }));
  assert.equal(words({}), "not checked yet");
  assert.equal(words({ dirty: true, status: status(report("passed")) }), "has unsaved changes");
  assert.equal(words({ dirty: true, findings: own }), "unsaved changes, 1 blocking before");
  assert.equal(words({ status: status(report("passed")) }), "checked, no findings");
  assert.equal(words({ status: status(report("findings")), findings: own }), "1 blocking");
  assert.equal(words({ status: status(report("passed")), findings: stale }), "1 blocking, out of date"); // from a check of the changes, before
  assert.equal(words({ status: status(report("findings"), { outdated: true }), findings: own }), "1 blocking, changed since");
  assert.equal(words({ status: status(report("passed"), { outdated: true }) }), "changed since it was checked");
  assert.equal(words({ findings: own }), "1 blocking, not checked since");
  assert.equal(words({ status: status(undefined, { state: "tooBig", at: 0 }) }), "too big to check on save");
  assert.equal(words({ status: status(undefined, { state: "failed", at: 0 }) }), "could not be checked");
  assert.equal(words({ status: status(report("not_applicable", NONE_RAN)) }), "no applicable rules");
  assert.equal(words({ status: status(report("no_changes", NONE_RAN)) }), "no new lines to check");
});

// --- without findings ---------------------------------------------------------------------------------------------

test("no findings is never called all good, and says what was looked at", () => {
  const say = (more: Partial<ProjectFacts>) => { const n = sayNothingFound(project(more)); return [n.label, n.tone]; };
  const checked = (r: CheckReport, more: Partial<FileStatus> = {}) => ({ files: [{ rel: "app/a.py", status: status(r, more) }] });
  assert.deepEqual(say({}), ["Nothing was checked yet", "neutral"]);
  assert.deepEqual(say(checked(report("passed"))), ["No findings in the checked files", "good"]);
  assert.deepEqual(say({ last: last(report("passed")) }), ["No findings in the checked changes", "good"]);
  assert.deepEqual(say({ last: last(report("passed"), { asked: { files: ["app/a.py"] } }) }), ["No findings in the checked files", "good"]); // picked files are not the change
  assert.deepEqual(say({ last: last(report("partial", { unchecked: [{ rule_id: "ruff", reason: "did_not_finish" }] })) }), ["No findings in the checked changes", "neutral"]);
  assert.deepEqual(say(checked(report("passed"), { outdated: true })), ["No findings in the last check", "neutral"]);
  assert.deepEqual(say({ last: last(report("passed"), { outdated: true }) }), ["No findings in the last check", "neutral"]);
  assert.deepEqual(say(checked(report("not_applicable", NONE_RAN))), ["No applicable checks", "neutral"]);
  assert.deepEqual(say(checked(report("no_changes", NONE_RAN))), ["No new lines to check", "neutral"]);
  assert.deepEqual(say(checked(report("approval_needed", NONE_RAN))), ["Commands need your approval", "warning"]);
  assert.deepEqual(say(checked(report("not_checked", NONE_RAN))), ["Not checked", "warning"]);
  assert.deepEqual(say({ last: last(undefined, { state: "failed", error: "no" }) }), ["The last check failed", "warning"]);
  assert.deepEqual(say({ last: last(undefined, { state: "cancelled" }) }), ["Nothing was checked yet", "neutral"]);
  assert.deepEqual(say({ state: "noChecks" }), ["No applicable checks", "neutral"]);
  // A pass of some files does not look like one while a rule is broken or another file could not be checked.
  assert.deepEqual(say({ ...checked(report("passed")), broken: RULES.broken }), ["No findings in the checked files", "neutral"]);
  const big = { rel: "big.py", status: status(undefined, { state: "tooBig" }) };
  assert.deepEqual(say({ files: [...checked(report("passed")).files, big] }), ["No findings in the checked files", "neutral"]);
  assert.match(sayNothingFound(project(checked(report("passed")))).detail, /^1 file checked, not the whole change$/);
});

test("what was not checked is listed once, with the way to have it checked", () => {
  const missed = { unchecked: [
    { rule_id: "ruff", reason: "approval", detail: "ruff check" }, { rule_id: "migrations", reason: "whole_change" },
    { source: ".context/rules/bad.md", reason: "unreadable", detail: "line 3" },
  ] };
  const files = [{ rel: "app/a.py", status: status(report("partial", missed)) }, { rel: "app/c.py", status: status(report("partial", missed)) }];
  const alone = skipped(project({ files }));
  assert.deepEqual(
    alone.map((s) => [s.label, "command" in s.action ? s.action.command : s.action.open]),
    [["ruff", "tiffinai.approveCommands"], ["migrations", "tiffinai.checkContribution"], ["bad.md", ".context/rules/bad.md"]]
  );
  assert.match(alone[0].why, /not allowed: ruff check/);
  // A check of the change since covered both files: only what it missed itself is left.
  assert.deepEqual(skipped(project({ files, last: last(report("passed", { files: ["app/a.py", "app/c.py"] }), { at: NOW }) })), []);
  // Older than the files' own checks: rules about the whole change were checked then, commands still wait.
  assert.deepEqual(skipped(project({ files, last: last(report("passed")) })).map((s) => s.label), ["ruff", "bad.md"]);
  assert.deepEqual(skipped(project({ files, last: last(report("passed"), { outdated: true }) })).map((s) => s.label), ["ruff", "migrations", "bad.md"]);
  const other = skipped(project({
    files: [{ rel: "big.py", status: status(undefined, { state: "tooBig" }) }, { rel: "c.py", status: status(undefined, { state: "failed", error: "It took longer." }) }],
    last: last(undefined, { state: "failed", error: "No answer." }),
  }));
  assert.deepEqual(
    other.map((s) => [s.label, s.why]),
    [["Check Changes failed", "No answer."], ["big.py", "Too big to check on save: Check Changes covers it"], ["c.py", "It took longer."]]
  );
  assert.deepEqual(skipped(project({ last: last(report("partial", { notes: ["ruff was not checked."] })) })).map((s) => [s.label, s.why]), [["Some rules did not run", "ruff was not checked."]]); // an older engine
  const quiet = skipped(project({ files: [{
    rel: "app/a.py", status: status(report("trial", { complete: false, violations: [violation("no-print", "app/a.py", 1, true)] })),
  }] }));
  assert.deepEqual(quiet.map((s) => s.label), ["Some rules did not run on a.py"]);
});

// --- the overview ---------------------------------------------------------------------------------------------------

test("the overview leaves its place to the welcome text when there is something to do first", () => {
  const one = (state: ProjectState) => overview(state, [project({ state })], "/work/shop", undefined, NOW);
  for (const state of ["noCli", "incompatible", "failed", "notSetUp"] as const) assert.deepEqual(one(state), [], state);
  for (const window of ["noFolder", "virtual", "untrusted"] as const) assert.deepEqual(overview(window, [], undefined, undefined, NOW), []);
  for (const state of ["idle", "starting"] as const) assert.deepEqual(labels(one(state)), ["Starting…"]);
});

test("the overview tells the file, the project and the last check apart", () => {
  const checkedFile = file({ status: status(report("passed")) });
  const p = project({
    findings: TWO, broken: RULES.broken,
    last: last(report("findings", { base: { name: "origin/main", commit: "abc" }, violations: [violation("use-clock", "app/b.py", 1)] })),
    files: [{ rel: "app/a.py", status: checkedFile.status as FileStatus }],
  });
  const rows = overviewRows(p, checkedFile, NOW);
  assert.deepEqual(rows.map((r) => [r.label, r.description]), [
    ["Project ready", "tiffinai 0.15.0"], ["a.py", "checked, no findings"], ["1 blocking finding", undefined], ["1 trial finding", undefined], ["4 executable rules", "2 blocking, 2 on trial"],
    ["1 broken rule", "not checked"], ["1 command waits for approval", "not run"], ["Last check: findings to fix", "1 minute ago"],
  ]);
  assert.ok(rows.every((r) => r.icon && r.action && (r.tooltip?.length || r.description)), "each row has an icon, a tooltip and does something");
  assert.ok(new Set(rows.map((r) => r.id)).size === rows.length);
  assert.deepEqual(row(rows, "1 broken rule").action, { open: ".context/rules/bad.md", folder: "/work/shop" });
  assert.ok(!tip(row(rows, "Project ready")).includes("passed"));
});

test("in the overview only a pass looks like one", () => {
  const good = (nodes: Node[]) => nodes.filter((n) => n.tint === "good" || n.icon === "pass").map((n) => n.label);
  assert.deepEqual(good(overviewRows(project(), file(), NOW)), []);
  assert.deepEqual(labels(overviewRows(project(), file(), NOW)).filter((l) => /check/i.test(l)), ["Changes not checked yet"], "said once, with one click");
  const passed = status(report("passed")), files = [{ rel: "app/a.py", status: passed }];
  assert.deepEqual(good(overviewRows(project({ files }), file({ status: passed }), NOW)), ["a.py", "No findings in the checked files"]);
  assert.deepEqual(good(overviewRows(project({ files }), file({ status: passed, dirty: true }), NOW)), ["No findings in the checked files"]);
  const partial = last(report("partial", { unchecked: [{ rule_id: "ruff", reason: "did_not_finish" }] }));
  const rows = overviewRows(project({ last: partial }), undefined, NOW);
  assert.deepEqual(good(rows), []);
  assert.equal(row(rows, "No findings in the checked changes").description, "1 not checked");
  const old = overviewRows(project({ last: last(report("passed"), { outdated: true }) }), undefined, NOW);
  assert.deepEqual(good(old), []);
  assert.equal(row(old, "Last check: passed").description, "out of date, 1 minute ago");
});

test("the last check is running, cancelled, failed or missing in words", () => {
  const lastly = (more: Partial<ProjectFacts>) => {
    const r = overviewRows(project({ rules: RULES.rules.slice(0, 2), ...more }), undefined, NOW).pop() as Node;
    return [r.label, r.action && "command" in r.action && r.action.command];
  };
  assert.deepEqual(lastly({}), ["Changes not checked yet", "tiffinai.checkContribution"]);
  assert.deepEqual(lastly({ running: true, last: last(report("passed")) }), ["Checking your changes…", "tiffinai.cancelCheck"]);
  assert.deepEqual(lastly({ last: last(undefined, { state: "failed", error: "x" }) }), ["Last check: failed", "tiffinai.checkContribution"]);
  assert.deepEqual(lastly({ last: last(undefined, { state: "cancelled" }) }), ["Last check: cancelled", "tiffinai.checkContribution"]);
  assert.deepEqual(lastly({ last: last(report("passed")) }), ["Last check: passed", "tiffinai.showLastCheck"]);
});

test("projects without rules or checks say so, and an older tiffinai is named", () => {
  assert.deepEqual(labels(overviewRows(project({ state: "noRules", rules: [] }), file(), NOW)), ["No rules yet"]);
  assert.deepEqual(
    labels(overviewRows(project({ state: "noChecks", rules: RULES.rules.slice(4) }), file(), NOW)),
    ["Rules, but none has a check", "1 guidance rule", "Changes not checked yet"]
  );
  assert.deepEqual(row(overviewRows(project({ version: "0.13.2" }), undefined, NOW), "Update tiffinai").action, { command: "tiffinai.install" });
  assert.ok(!labels(overviewRows(project(), undefined, NOW)).includes("Update tiffinai"));
  // Before 0.15 the rules don't say whether their command is allowed: the last check does.
  const silent = RULES.rules.map((r) => ({ ...r, allowed: null }));
  assert.deepEqual(waiting(project({ rules: silent })), []);
  assert.deepEqual(waiting(project({ rules: silent, last: last(report("partial", { unchecked: [{ rule_id: "ruff", reason: "approval" }] })) })), ["ruff"]);
  assert.deepEqual(waiting(project()), ["ruff"]);
});

test("several projects each have a row, and one that fails has a way out", () => {
  const projects = [
    project({ findings: TWO }), project({ name: "web", folder: "/work/web", state: "idle", rules: [] }), project({
      name: "api", folder: "/work/api", state: "failed", problem: "It kept stopping.",
    }),
    project({ name: "docs", folder: "/work/docs", state: "notSetUp" }), project({ name: "old", folder: "/work/old" }),
  ];
  const rows = overview("ready", projects, "/work/shop", file(), NOW);
  assert.deepEqual(
    rows.map((r) => [r.label, r.description, !!r.expanded]),
    [
      ["shop", "1 blocking, 1 trial", true], ["web", "not started", false], ["api", "engine not running", true], ["docs", "not set up", false],
      ["old", "nothing was checked yet", false],
    ]
  );
  assert.ok(labels(rows[0].children as Node[]).includes("a.py"));
  assert.ok(!labels(rows[4].children as Node[]).includes("a.py"), "the active file is in one project only");
  assert.equal((row(rows, "Retry").action as { command: string }).command, "tiffinai.retry");
  assert.equal((row(rows, "Set Up This Project").action as { command: string }).command, "tiffinai.initProject");
  assert.equal(new Set(all(rows).map((r) => r.id)).size, all(rows).length, "every id is used once");
  assert.deepEqual(rows[1].ref, { folder: "/work/web" });
  assert.deepEqual(overview("noCli", [project({ state: "noCli" }), project({ folder: "/b", state: "idle" })], "/work/shop", undefined, NOW), []);
  assert.equal(sayProject(project({ running: true })), "checking…");
});

// --- findings -------------------------------------------------------------------------------------------------------

const tree = (p: ProjectFacts, by: GroupBy = "severity", others: ProjectFacts[] = []) => findingsTree(
  [p, ...others], (folder) => [p, ...others].find((x) => x.folder === folder)?.findings ?? [], by
);

test("findings are grouped by severity, file or rule, and an old one says so", () => {
  const [a, b] = TWO, findings = [a, { ...b, stale: true }];
  const severity = tree(project({ findings }));
  assert.deepEqual(
    severity.map((g) => [g.label, (g.children as Node[]).map((n) => `${n.label} | ${n.description}`)]),
    [["Blocking (1)", ["a.py:42 | use-clock says no"]], ["Trial (1)", ["b.py:3 | out of date · no-print says no"]]]
  );
  const files = tree(project({ findings }), "file");
  assert.deepEqual(
    files.map((g) => [g.label, g.description, g.children?.[0].label, g.children?.[0].description]),
    [["a.py", "app · 1", "line 42", "use-clock says no"], ["b.py", "app · 1", "line 3", "out of date · no-print says no"]]
  );
  assert.deepEqual(tree(project({ findings }), "rule").map((g) => [g.label, g.description]), [["no-print", "1"], ["use-clock", "1"]]);
  const old = row(severity, "b.py:3");
  assert.equal(old.tint, "muted");
  assert.match(old.says as string, /^On trial: .*, b\.py:3, out of date$/);
  assert.match(tip(old), /Mode: On trial: it blocks nothing[\s\S]*Out of date:/);
});

test("a finding opens its line, carries its ref, and offers a fix only while the fix is about the line", () => {
  const [own] = found(violation("use-clock", "app/a.py", 42, false, { fix: { before: "x = now()", after: "x = clock.now()" }, owner: "@billing" }));
  const at = (f: Finding) => (tree(project({ findings: [f] }))[0].children as Node[])[0];
  const node = at(own);
  assert.deepEqual(
    [node.context, node.action, node.ref],
    ["finding.blocking.try.fix", { open: "app/a.py", folder: "/work/shop", line: 42 }, { folder: "/work/shop", rule: "use-clock", finding: own.key }]
  );
  assert.match(tip(node), /^What to do: use-clock says no\nWhy: Because\.\nWhere: app\/a\.py:42\nRule: use-clock\nMode: Blocking/);
  assert.equal(at({ ...own, stale: true }).context, "finding.blocking.try");
  assert.equal(at({ ...own, kind: "lint", fix: null }).context, "finding.blocking"); // the playground runs no commands
  const whole = at({ ...own, file: "", line: null, fix: null, severity: "trial" });
  assert.equal(whole.context, "finding.trial.try");
  assert.deepEqual([whole.label, whole.description], ["the change as a whole", "use-clock says no"]);
  assert.deepEqual(whole.action, { command: "tiffinai.explainRule", args: [{ ref: whole.ref }] });
});

test("without findings the view says what is true, and what was skipped with it", () => {
  assert.deepEqual(labels(tree(project())), ["Nothing was checked yet", "Check Changes"]);
  assert.deepEqual(labels(tree(project({ last: last(report("passed")) }))), ["No findings in the checked changes", "View what was checked"]);
  const partial = tree(project({
    broken: RULES.broken,
    last: last(report(
      "partial",
      { unchecked: [{ rule_id: "ruff", reason: "approval", detail: "ruff check" }, { source: ".context/rules/bad.md", reason: "unreadable", detail: "line 3" }] }
    )),
  }));
  assert.deepEqual(labels(partial), ["No findings in the checked changes", "View what was checked", "Broken rules (1)", "Not checked (1)"]);
  assert.ok(partial.slice(2).every((g) => g.expanded), "what was skipped is open when nothing else is there");
  assert.notEqual(partial[0].icon, "pass");
  assert.deepEqual(
    partial[3].children?.map((n) => [n.label, n.description, n.action && "command" in n.action && n.action.command]),
    [["ruff", "Runs a command you have not allowed: ruff check", "tiffinai.approveCommands"]]
  );
  assert.deepEqual(labels(tree(project({ state: "noChecks" }))).slice(0, 3), ["No applicable checks", "Review the project's rules", "Create Rule"]);
  assert.ok(!tree(project({ findings: TWO, broken: RULES.broken })).at(-1)?.expanded);
});

test("with several projects findings are below theirs, each listed once", () => {
  const shop = project({ findings: TWO }), app = project({ name: "app", folder: "/work/shop/app", findings: TWO }), idle = project({ name: "web", folder: "/work/web", state: "idle" });
  const nodes = findingsTree([shop, app, idle], (folder) => (folder === shop.folder ? TWO : []), "severity");
  assert.deepEqual(nodes.map((n) => [n.label, n.description]), [["shop", "1 blocking, 1 trial"], ["app", "listed under another folder"]]);
  assert.deepEqual(labels(nodes[1].children as Node[]), ["Listed under another folder"]);
  assert.equal(all(nodes).filter((n) => n.context?.startsWith("finding")).length, 2);
  assert.equal(new Set(all(nodes).map((r) => r.id)).size, all(nodes).length);
});

test("the scope of findings is the check they come from", () => {
  const files = TWO.map((f) => ({ ...f, from: "file" as const })), base = last(report("findings", { base: { name: "main", commit: "" } }));
  assert.equal(sayScope(TWO, base), "compared with main");
  assert.equal(sayScope(TWO, undefined), "in your changes");
  assert.equal(sayScope(files, base), "in files checked on their own");
  assert.equal(sayScope([TWO[0], files[1]], base), "in your changes and files saved since");
});

// --- rules ------------------------------------------------------------------------------------------------------------

const rules = (
  filter: RuleFilter = {}, more: Partial<ProjectFacts> = {}, current?: Parameters<typeof rulesTree>[2]
) => rulesTree([project({ broken: RULES.broken, ...more })], filter, current);

test("rules are in groups, with what the menus and the tooltips need", () => {
  const { nodes, message } = rules({}, { findings: TWO });
  assert.equal(message, "");
  assert.deepEqual(
    nodes.map((n) => [n.label, labels(n.children as Node[])]),
    [["Blocking (2)", ["ruff", "use-clock"]], ["On trial (2)", ["migrations", "no-print"]], ["Guidance (1)", ["style"]], ["Broken (1)", ["bad.md"]]]
  );
  assert.deepEqual(
    all(nodes).filter((n) => n.context?.startsWith("rule")).map((n) => n.context),
    ["rule.block.lint", "rule.block.grep", "rule.trial.change", "rule.trial.grep", "rule.guidance.guidance"]
  );
  const clockRule = row(nodes, "use-clock"), ruff = row(nodes, "ruff");
  assert.equal(clockRule.description, "1 finding · review overdue · text check · app/**/*.py");
  assert.equal(ruff.description, "needs approval · linter · **/*.py");
  assert.equal(row(nodes, "style").description, "every file");
  assert.match(
    tip(clockRule),
    /What to do: Use clock\.now\(\)\.\nWhy: Tests freeze the clock\.\nMode: Blocking[\s\S]*Owner: @billing\nReview by: 2026-01-01 \(overdue\)\nFindings now: 1/
  );
  assert.match(tip(ruff), /Command: ruff check \{files\}\nAllowed: no/);
  assert.deepEqual([clockRule.ref, clockRule.action], [{ folder: "/work/shop", rule: "use-clock" }, { open: ".context/rules/use-clock.md", folder: "/work/shop" }]);
  assert.deepEqual(rulesTree([project({ state: "noRules", rules: [] })], {}).nodes, []); // the welcome text
});

test("rules are filtered by text, file, type, state, owner and review, together", () => {
  const ids = (f: RuleFilter, about?: string[]) => filterRules(RULES.rules, RULES.broken, f, about && new Set(about)).rules.map((r) => r.id);
  assert.deepEqual(ids({ text: "CLOCK freeze" }), ["use-clock"]);
  assert.deepEqual(ids({ text: "@data" }), ["migrations"]);
  assert.deepEqual(ids({ kind: "grep" }), ["use-clock", "no-print"]);
  assert.deepEqual(ids({ kind: "grep", state: "trial" }), ["no-print"]);
  assert.deepEqual(ids({ state: "guidance" }), ["style"]);
  assert.deepEqual(ids({ state: "broken" }), []);
  assert.deepEqual(ids({ owner: "@billing" }), ["use-clock"]);
  assert.deepEqual(ids({ overdue: true }), ["use-clock"]);
  assert.deepEqual(ids({ file: true }, ["no-print", "style"]), ["no-print", "style"]);
  assert.deepEqual(ids({ file: true }), []); // a project the file is not in
  const broken = (f: RuleFilter) => Object.keys(filterRules(RULES.rules, RULES.broken, f, new Set()).broken).length;
  assert.deepEqual(
    [{}, { state: "broken" }, { file: true }, { text: "bad" }, { text: "clock" }, { kind: "grep" }, { state: "block" }].map((f) => broken(f as RuleFilter)),
    [1, 1, 1, 1, 0, 0, 0]
  );
  assert.equal(filterRules(RULES.rules, RULES.broken, { state: "trial" }).hidden, 4);
  assert.deepEqual([isFiltered({}), isFiltered({ text: "", file: false, kind: undefined }), isFiltered({ overdue: true })], [false, false, true]);
});

test("a filter stays in sight, with how much it hides", () => {
  assert.equal(rules({ state: "trial", kind: "grep" }).message, "1 of 6 rules: on trial, text check. 5 hidden.");
  const about = { folder: "/work/shop", rel: "app/a.py", ids: new Set(["use-clock"]) };
  assert.equal(rules({ file: true }, {}, about).message, "2 of 6 rules: about a.py. 4 hidden.");
  const none = rules({ text: "nothing like it" });
  assert.equal(none.message, "No rule matches: “nothing like it”. 6 rules hidden.");
  assert.deepEqual(none.nodes.map((n) => n.action), [{ command: "tiffinai.clearRuleFilter" }]);
  assert.match(rules({ file: true }).message, /^Open a file/);
  assert.match(rules({ file: true }, {}, { ...about, ids: new Set(), error: "It timed out." }).message, /a\.py could not be read: It timed out\.$/);
  assert.equal(sayFilter({ owner: "@data", overdue: true }), "owner @data, review overdue");
  const [group] = rules({ state: "guidance" }).nodes;
  assert.ok(group.expanded && group.id !== rules().nodes[2].id, "a filtered group is open, whatever was closed before");
});

test("the filter offers what the project has, and takes back what is on", () => {
  const choices = filterChoices(RULES.rules, RULES.broken, { state: "trial" }, "app/a.py");
  assert.deepEqual(choices.map((c) => `${c.section}: ${c.label} (${c.description})`), [
    "Current file: Rules About the Current File (a.py)", "State: Blocking (2)", "State: On trial (2 · on, choose to take it out)", "State: Guidance (1)", "State: Broken (1)",
    "Type of check: Looks for text in the lines you add (2)", "Type of check: Asks for another file to change too (1)", "Type of check: Runs a linter (1)",
    "Owner and review: Review Overdue (1)", "Owner and review: @billing (1)", "Owner and review: @data (1)",
  ]);
  assert.equal(isFiltered(choices[2].next), false);
  assert.deepEqual(choices[5].next, { state: "trial", kind: "grep" });
  assert.ok(!filterChoices(RULES.rules, {}, {}).some((c) => c.section === "Current file" || c.label === "Broken"));
});

test("rules of several projects are below their own", () => {
  const web = project({
    name: "web", folder: "/work/web", rules: RULES.rules.slice(1, 2),
  }), empty = project({ name: "docs", folder: "/work/docs", state: "noRules", rules: [] });
  const plain = rulesTree([project(), web, empty], {});
  assert.deepEqual(plain.nodes.map((n) => [n.label, n.description]), [["shop", "5 rules"], ["web", "1 rule"], ["docs", "no rules yet"]]);
  assert.equal(new Set(all(plain.nodes).map((n) => n.id)).size, all(plain.nodes).length);
  const about = rulesTree([project(), web, empty], { file: true }, { folder: "/work/web", rel: "a.py", ids: new Set(["no-print", "use-clock"]) });
  assert.deepEqual(about.nodes.map((n) => [n.label, n.description]), [["web", "1 rule"]]); // the same id in another project is another rule
  assert.equal(about.message, "1 of 6 rules: about a.py. 5 hidden.");
});

// --- insights -----------------------------------------------------------------------------------------------------------

const total = (more: Record<string, number> = {}) => ({ edits: 0, problems: 0, same_request: 0, ...more });
const numbers = (more: Record<string, unknown> = {}): Insights => readInsights({
  days: 30, rework: {
    counting: true,
    block: {
      total: total({ edits: 9, problems: 4, same_request: 3 }),
      rules: [
        { rule: "use-clock", agent: "main", mode: "block", problems: 3, same_request: 2 },
        { rule: "use-clock", agent: "Plan", mode: "block", problems: 1, same_request: 1 },
      ],
    },
    trial: { total: total({ edits: 2, problems: 1 }), rules: [{ rule: "no-print", agent: "main", mode: "trial", problems: 1 }] },
  },
  overhead: { start: 1234, by_file: { rules: 2, tokens: 300 }, by_task: { rules: 1, tokens: 50 } }, ...more,
});

test("insights are observed numbers, and an estimate is called one", () => {
  const nodes = insightNodes(numbers());
  assert.deepEqual(
    nodes.map((n) => [n.label, n.description]),
    [["Most broken rules", undefined], ["3 of 5 problems fixed", "in the same request"], ["4 blocking, 1 on trial", "problems"], ["1,234 tokens at the start", "estimated"]]
  );
  assert.deepEqual(nodes[0].children?.map((n) => [n.label, n.description]), [["use-clock", "4 problems"], ["no-print", "1 problem, on trial"]]);
  assert.ok(all(nodes).filter((n) => n.icon).every((n) => n.action && "command" in n.action && n.action.command === "tiffinai.viewInsights"));
  assert.deepEqual(mostBroken([]), []);
});

test("without numbers the insights say what it takes to get some", () => {
  const empty = insightNodes(numbers({ rework: { counting: true, block: { total: total(), rules: [] }, trial: { total: total(), rules: [] } }, overhead: null }));
  assert.deepEqual(labels(empty), ["Nothing was counted yet"]);
  assert.match(tip(empty[0]), /^Counted when Claude Code edits files a check is about/);
  assert.deepEqual(labels(insightNodes(numbers({ rework: null, overhead: null, errors: { rework: "locked" } }))), ["Broken rules could not be read"]);
  assert.deepEqual(labels(insightNodes(numbers({ rework: null, overhead: null }))), ["No numbers yet"]);
  const off = insightNodes(numbers({ rework: { counting: false, block: { total: total({ edits: 3 }), rules: [] }, trial: { total: total(), rules: [] } }, overhead: null }));
  assert.deepEqual(labels(off), ["Counting is off", "No problems counted"]);
});

// --- in the editor ------------------------------------------------------------------------------------------------------

test("one note a line, blocking first, and none for what is out of date", () => {
  const findings = found(
    violation("no-print", "app/a.py", 3, true), violation("use-clock", "app/a.py", 3), violation("no-print", "app/a.py", 9, true),
    violation("use-clock", "app/a.py", null)
  );
  assert.deepEqual(lineNotes(findings), [{ line: 3, text: "use-clock says no (and 1 more)" }, { line: 9, text: "On trial: no-print says no" }]);
  assert.deepEqual(lineNotes(findings.map((f) => ({ ...f, stale: true }))), []);
});
