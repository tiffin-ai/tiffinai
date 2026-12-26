import assert from "node:assert/strict";
import { test } from "node:test";
import { sayOutcome, sayUnchecked, summary } from "../src/checks/describe";
import { CheckQueue } from "../src/checks/queue";
import { Outcome, readReport, Unchecked } from "../src/engine/protocol";
import { sleep, until } from "./fakes";

const OUTCOMES: Outcome[] = ["findings", "trial", "passed", "partial", "no_rules", "no_changes", "not_applicable", "approval_needed", "not_checked"];
const report = (over: Record<string, unknown> = {}) => readReport({ outcome: "passed", complete: true, files: ["a.py", "b.py"], rules: ["a", "b", "c"], violations: [], base: { name: "main", commit: "" }, ...over });
const violation = (trial = false, line = 1) => ({ rule_id: "a", message: "m", file: "a.py", line, trial });
const left = (reason: string, n = 1) => Array.from({ length: n }, (_, i) => ({ rule_id: `r${i}`, reason, detail: "" }));

// --- in words ------------------------------------------------------------------------------------------------------

test("only a check that passed looks like a success", () => {
  assert.deepEqual(OUTCOMES.filter((o) => sayOutcome(o).tone === "good"), ["passed"]);
  assert.deepEqual(OUTCOMES.filter((o) => /pass|check$/.test(sayOutcome(o).icon)), ["passed"]);
  assert.deepEqual(OUTCOMES.filter((o) => /pass|success|clean|\bok\b/i.test(sayOutcome(o).label)), ["passed"]);
  assert.equal(sayOutcome("findings").tone, "problem");
  for (const o of ["partial", "approval_needed", "not_checked"] as const) assert.equal(sayOutcome(o).tone, "warning", o);
  assert.equal(new Set(OUTCOMES.map((o) => sayOutcome(o).label)).size, OUTCOMES.length, "each has its own words");
});

test("a summary says what was checked and what came of it", () => {
  assert.equal(summary(report()), "Checked 2 changed files compared with main with 3 applicable rules. No findings.");
  assert.equal(summary(report({ base: null, files: ["a.py"], rules: ["a"] })), "Checked 1 changed file with 1 applicable rule. No findings.");
  assert.equal(summary(report({ violations: [violation(), violation(false, 2), violation(true, 3)] })), "Checked 2 changed files compared with main with 3 applicable rules. 2 blocking findings. 1 trial warning.");
  assert.equal(summary(report({ on_unchanged_lines: [violation()] })), "Checked 2 changed files compared with main with 3 applicable rules. No findings. 1 problem on lines you did not change.");
});

test("a summary of a partial check says what is missing from it", () => {
  const text = summary(report({ complete: false, unchecked: [...left("approval", 2), ...left("whole_change"), ...left("did_not_finish"), ...left("invalid"), ...left("unreadable")] }));
  assert.equal(text, "Checked 2 changed files compared with main with 3 applicable rules. No findings from the rules that ran. 2 command-based rules were not run. 1 rule about the whole change was not checked here. 1 rule did not run to the end here. 2 broken rules could not be checked.");
  assert.match(summary(report({ unchecked: left("approval") })), /No findings from the rules that ran\. 1 command-based rule was not run\.$/);
});

test("a summary of a check that checked nothing says so, and why", () => {
  const nothing = (outcome: string, over: Record<string, unknown> = {}) => summary(report({ outcome, complete: false, rules: [], ...over }));
  assert.equal(nothing("no_changes"), "Nothing is new compared with main, so there was nothing to check.");
  assert.equal(nothing("not_applicable"), "No rule is about these 2 files, so nothing was checked.");
  assert.equal(nothing("not_applicable", { files: ["a.py"] }), "No rule is about this file, so nothing was checked.");
  assert.equal(nothing("not_applicable", { files: [] }), "No rule is about these files, so nothing was checked.");
  assert.equal(nothing("no_rules"), "No rule of this project has a check, so nothing was checked.");
  assert.equal(nothing("approval_needed", { unchecked: left("approval", 2) }), "Nothing was checked: every rule about these files runs a command that you have not allowed.");
  assert.equal(nothing("not_checked", { nothing_checked: "this folder is not a git repository." }), "Nothing was checked: this folder is not a git repository.");
  assert.equal(nothing("not_checked"), "Nothing was checked.");
  for (const o of OUTCOMES.filter((x) => x !== "passed")) assert.doesNotMatch(nothing(o), /No findings\./, o);
});

test("why a rule was not checked", () => {
  const say = (reason: Unchecked["reason"], detail = "") => sayUnchecked({ rule_id: "a", source: "", reason, detail });
  assert.equal(say("approval", "ruff check"), "Runs a command you have not allowed: ruff check");
  assert.match(say("whole_change", "x"), /Check Changes/);
  assert.equal(say("did_not_finish", "It timed out."), "It timed out.");
  assert.equal(say("unreadable", "invalid rule frontmatter"), "invalid rule frontmatter");
  for (const reason of ["did_not_finish", "invalid", "unreadable"] as const) assert.ok(say(reason), "never without words");
});

// --- the queue -----------------------------------------------------------------------------------------------------

/** A queue whose checks take ``ms``, and what it did. */
function queue(ms = 0) {
  const ran: string[] = [];
  const state = { now: 0, most: 0 };
  const q = new CheckQueue(async (key) => {
    ran.push(key);
    state.most = Math.max(state.most, ++state.now);
    await sleep(ms);
    state.now--;
    if (key.startsWith("bad")) throw new Error("this one fails");
  });
  return { q, ran, state, done: () => until("the queue", () => q.waiting === 0) };
}

test("saves of a file in quick succession are checked once, after the last", async () => {
  const { q, ran, done } = queue();
  for (let i = 0; i < 5; i++) {
    q.schedule("a", 60);
    await sleep(10);
  }
  assert.deepEqual(ran, []);
  assert.ok(q.has("a"));
  await done();
  assert.deepEqual(ran, ["a"]);
  assert.ok(!q.has("a"));
});

test("one check at a time, each file in its turn, also after one that failed", async () => {
  const { q, ran, state, done } = queue(15);
  for (const key of ["bad", "a", "b", "c"]) q.schedule(key, 0);
  await done();
  assert.deepEqual(ran, ["bad", "a", "b", "c"]);
  assert.equal(state.most, 1);
});

test("a file saved while it is being checked is checked once more, after the others", async () => {
  const { q, ran, state, done } = queue(60);
  q.schedule("a", 0);
  await until("the first", () => ran.length === 1);
  q.schedule("b", 0);
  q.schedule("a", 5);
  await sleep(15);
  q.schedule("a", 5);
  await done();
  assert.deepEqual(ran, ["a", "b", "a"]);
  assert.equal(state.most, 1);
});

test("a deleted file is not checked, a closed one at once", async () => {
  const { q, ran, done } = queue(30);
  q.schedule("deleted", 20);
  q.schedule("closed", 5_000);
  q.schedule("open", 40);
  q.drop("deleted");
  q.hurry("closed");
  q.hurry("nothing known about it");
  assert.equal(q.waiting, 2);
  await done();
  assert.deepEqual(ran, ["closed", "open"]);
  q.schedule("a", 0);
  await until("the check", () => ran.includes("a"));
  q.schedule("a", 0);
  await sleep(5);
  q.drop("a"); // deleted while it is checked: not again
  await done();
  assert.equal(ran.filter((k) => k === "a").length, 1);
});

test("nothing runs after it was closed", async () => {
  const { q, ran } = queue(30);
  q.schedule("a", 0);
  q.schedule("b", 0);
  q.schedule("c", 20);
  await until("the first", () => ran.length === 1);
  q.schedule("a", 0);
  q.dispose();
  q.schedule("d", 0);
  await sleep(80);
  assert.deepEqual(ran, ["a"]);
  assert.equal(q.waiting, 0);
});
