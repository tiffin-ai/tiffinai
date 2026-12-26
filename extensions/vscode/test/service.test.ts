// The project manager and the checks together, with a fake VS Code and a fake engine that finds the lines saying "bad".

import * as fake from "./fake-vscode"; // first: it stands in for "vscode"
import assert from "node:assert/strict";
import * as fs from "node:fs";
import * as path from "node:path";
import { test, TestContext } from "node:test";
import type { Uri } from "vscode";
import { allFindings, App } from "../src/app";
import { CheckService, MAX_CHECK_BYTES } from "../src/checks/service";
import { readRef, refTo } from "../src/shared/refs";
import { ProjectManager, uriOf } from "../src/workspace/manager";
import { Project } from "../src/workspace/project";
import { folder, sleep, until, write } from "./fakes";

const { user, workspace } = fake;
const at = (...parts: string[]) => fake.Uri.file(path.join(...parts)) as unknown as Uri;
const NODE = process.execPath;

/** The engine of these tests. `node labs engine` runs the labs.js of the folder it is started in: this one. What it
 * finds is in the files, and what it is told to do in engine.json at the top of the project. */
const ENGINE = `
const fs = require("node:fs"), path = require("node:path");
let root = process.cwd();
while (!fs.existsSync(path.join(root, "engine.json")) && path.dirname(root) !== root) root = path.dirname(root);
root = fs.realpathSync.native(root);
const say = () => { for (;;) try { return JSON.parse(fs.readFileSync(path.join(root, "engine.json"), "utf8")); } catch { /* it is being written */ } };
const send = (m) => process.stdout.write(JSON.stringify(m) + "\\n");
const lines = (rel) => (fs.existsSync(path.join(root, rel)) ? fs.readFileSync(path.join(root, rel), "utf8") : "").split("\\n");
const found = (rel) => lines(rel).flatMap((text, i) => (text.includes("bad") ? [{ rule_id: "no-bad", message: "No bad.", file: rel, line: i + 1, trial: false }] : []));
const files = (dir = "") => fs.readdirSync(path.join(root, dir), { withFileTypes: true })
  .filter((f) => /^(app|lib|packages|one|two)$|\\.py$/.test(f.name)).flatMap((f) => (f.isDirectory() ? files(dir + f.name + "/") : [dir + f.name]));
const report = (names) => {
  const violations = names.flatMap(found);
  return { outcome: violations.length ? "findings" : "passed", complete: true, files: names, rules: ["no-bad"], violations, unchecked: [], base: { name: "main", commit: "" } };
};
require("node:readline").createInterface({ input: process.stdin }).on("line", async (line) => {
  const m = JSON.parse(line), s = say();
  const answer = (result) => send({ jsonrpc: "2.0", id: m.id, result });
  fs.appendFileSync(path.join(root, "asked.txt"), m.method + " " + (m.params && m.params.path ? path.basename(m.params.path) : "") + "\\n");
  if (m.method === "initialize") answer({ protocolVersion: "1.0", engine: "9.9.9", methods: ["check/file", ...(s.old ? [] : ["check/changes"])] });
  if (m.method === "project/info") answer({ root, initialized: fs.existsSync(path.join(root, ".context")), git: true });
  if (m.method === "rules/list") answer({ rules: [{ id: "no-bad", source: ".context/rules/no-bad.md", kind: "grep", mode: "block", paths: [] }], broken: {} });
  if (m.method === "shutdown") process.exit(0);
  if (!m.method.startsWith("check/")) return;
  const before = m.method === "check/file" ? report([path.relative(root, fs.realpathSync.native(m.params.path)).replace(/\\\\/g, "/")]) : report(m.params.paths || files());
  await new Promise((r) => setTimeout(r, m.method === "check/file" ? s.slow || 0 : s.slowChanges || 0)); // it has read them, and thinks
  if (s.fail) send({ jsonrpc: "2.0", id: m.id, error: { code: -32603, message: s.fail } });
  else answer(s.report || before);
});
`;

function makeProject(at = folder()): { at: string; tell: (what?: object) => void; asked: (method?: string) => string[] } {
  write(path.join(at, "labs.js"), ENGINE);
  write(path.join(at, "engine.json"), "{}");
  write(path.join(at, ".context", "rules", "no-bad.md"), "x");
  write(path.join(at, "app", "a.py"), "fine\n");
  write(path.join(at, "app", "b.py"), "fine\n");
  return {
    at, tell: (what = {}) => fs.writeFileSync(path.join(at, "engine.json"), JSON.stringify(what)),
    asked: (method = "check/") => fs.readFileSync(path.join(at, "asked.txt"), "utf8").split("\n").filter((l) => l.startsWith(method)).map((l) => l.replace(/^\S+ ?/, "")),
  };
}

/** A window with these folders open. */
function open(t: TestContext, ...folders: string[]) {
  fake.reset();
  fake.settings.set("tiffinai.executable", NODE);
  fake.settings.set("tiffinai.checkOnSaveDelay", 100);
  user.folders(...folders);
  const logs: string[] = [];
  let closed = false;
  const manager = new ProjectManager((line) => { assert.ok(!closed, `said after it was closed: ${line}`); logs.push(line); });
  const service = new CheckService(manager, (line) => { assert.ok(!closed); logs.push(line); });
  const end = async () => {
    service.dispose();
    manager.dispose();
    closed = true;
    await sleep(50);
  };
  t.after(end);
  return { manager, service, logs, end, p: manager.projects[0] };
}
const shown = (p: Project) => p.findings.all.map((f) => `${f.file}:${f.line}${f.stale ? " stale" : ""}`);
const settled = (service: CheckService, uri: Uri) => until("a check", () => { const s = service.status(uri); return s?.state === "done" && !s.outdated && s; });

// --- one file ------------------------------------------------------------------------------------------------------

test("saving a file checks it, once for quick saves, and a corrected file has no findings", async (t) => {
  const { at: root, asked } = makeProject(), { service, p } = open(t, root);
  const file = path.join(root, "app", "a.py"), doc = user.open(file);
  assert.equal(service.status(at(file)), undefined, "nothing is said before it was checked");
  for (const text of ["bad\n", "bad\nbad\n", "fine\nbad\n"]) user.save(doc, text);
  const status = await settled(service, at(file));
  assert.equal(status.report?.outcome, "findings");
  assert.deepEqual(shown(p), ["app/a.py:2"]);
  assert.deepEqual(asked(), ["a.py"]);
  user.save(doc, "fine\n");
  assert.ok(service.status(at(file))?.outdated, "what is known is about the version before");
  await until("no findings", () => !p.findings.all.length);
  assert.equal((await settled(service, at(file))).report?.outcome, "passed");
});

test("a file that is written again while it is checked is not judged by the old version", async (t) => {
  const { at: root, tell, asked } = makeProject(), { service, p } = open(t, root);
  const file = path.join(root, "app", "a.py"), doc = user.open(file);
  await p.ensure();
  tell({ slow: 300 });
  user.save(doc, "bad\n");
  await until("the check", () => asked().length === 1);
  const seen: string[] = [];
  p.findings.onDidChange(() => seen.push(shown(p).join()));
  user.save(doc, "fine\n");
  await settled(service, at(file));
  assert.deepEqual([shown(p), asked().length, seen.filter(Boolean)], [[], 2, []], "the old version's finding was never shown");
});

test("an edited document is never called checked", async (t) => {
  const { at: root, tell } = makeProject(), { service, p } = open(t, root);
  const file = path.join(root, "app", "a.py"), doc = user.open(file);
  user.save(doc, "fine\n# saved\n");
  await settled(service, at(file));
  user.type(doc, "bad\n");
  assert.ok(service.status(at(file))?.outdated);
  const report = await service.checkFile(at(file)); // on request, the saved version
  assert.equal(report?.outcome, "passed");
  assert.ok(service.status(at(file))?.outdated, "that says nothing about what is on the screen");
  user.type(doc, "fine\n# saved\n"); // undone
  await settled(service, at(file));
  tell({ slow: 200 });
  const checking = service.checkFile(at(file));
  await until("the check", () => service.status(at(file))?.state === "checking");
  user.type(doc, "typed meanwhile\n");
  await checking;
  assert.ok(service.status(at(file))?.outdated);
  assert.equal(p.findings.all.length, 0);
});

test("what another program writes is not passed over", async (t) => {
  const { at: root, asked } = makeProject(), { service, p } = open(t, root);
  const file = path.join(root, "app", "a.py"), other = path.join(root, "app", "b.py");
  user.open(file);
  await service.checkFile(at(file));
  user.outside(file, "bad\n"); // an agent, while it is open
  await until("the finding", () => shown(p).length === 1);
  user.write(other, "bad\n");
  await service.checkChanges(p);
  assert.deepEqual(shown(p), ["app/a.py:1", "app/b.py:1"]);
  const last = service.last(p)!;
  await sleep(20);
  user.outside(other, "fine\n"); // one that is not open
  await until("the finding to go", () => shown(p).length === 1);
  assert.ok(last.outdated);
  const before = asked().length;
  user.outside(path.join(root, "app", "new.py"), "bad\n"); // nothing is known about this one, so nothing is out of date
  user.seen("change", file); // and this is the write we know
  await sleep(300);
  assert.equal(asked().length, before);
});

test("closing a document right after saving it still checks what was saved", async (t) => {
  const { at: root } = makeProject(), { service, p } = open(t, root);
  fake.settings.set("tiffinai.checkOnSaveDelay", 5_000);
  const file = path.join(root, "app", "a.py"), doc = user.open(file);
  user.write(file, "bad\n");
  await service.checkFile(at(file));
  assert.equal(shown(p).length, 1);
  const started = Date.now();
  user.save(doc, "fine\n");
  user.language(doc, "plaintext");
  assert.ok(service.status(at(file)), "changing the language is not closing");
  user.close(doc);
  await until("no findings", () => !p.findings.all.length);
  assert.ok(Date.now() - started < 4_000, "no timer waits for a closed document");
  await until("its status to go", () => !service.status(at(file)));
});

test("a file is measured in bytes, and one that is too big is not called checked", async (t) => {
  const { at: root, asked } = makeProject(), { service, p } = open(t, root);
  const file = path.join(root, "app", "a.py");
  user.write(file, "bad\n");
  await service.checkFile(at(file));
  user.write(file, "é".repeat(MAX_CHECK_BYTES / 2 + 1)); // fewer characters than bytes allowed
  assert.equal(await service.checkFile(at(file)), undefined);
  assert.deepEqual([service.status(at(file))?.state, service.status(at(file))?.outdated, shown(p), asked().length], ["tooBig", true, ["app/a.py:1 stale"], 1]);
});

test("a check that fails says so, and what was found before is marked", async (t) => {
  const { at: root, tell } = makeProject(), { service, p, logs } = open(t, root);
  const file = path.join(root, "app", "a.py");
  user.write(file, "bad\n");
  await service.checkFile(at(file));
  for (const [what, error] of [[{ fail: "check/file failed: disk full" }, /disk full/], [{ report: { outcome: "passed" } }, /can't read/]] as const) {
    tell(what);
    assert.equal(await service.checkFile(at(file)), undefined);
    const status = service.status(at(file))!;
    assert.deepEqual([status.state, status.outdated, shown(p)], ["failed", true, ["app/a.py:1 stale"]]);
    assert.match(status.error, error);
    tell();
    await service.checkFile(at(file));
    assert.deepEqual(shown(p), ["app/a.py:1"]);
  }
  assert.ok(logs.some((l) => l.includes("disk full")));
});

test("deleted and renamed files take their findings with them", async (t) => {
  const { at: root } = makeProject(), { service, p } = open(t, root);
  const a = path.join(root, "app", "a.py"), b = path.join(root, "app", "b.py"), c = path.join(root, "app", "c.py");
  user.write(a, "bad\n");
  user.write(b, "bad\n");
  await service.checkChanges(p);
  user.rename(a, c);
  assert.deepEqual(shown(p), ["app/b.py:1"]);
  await until("the finding under its new name", () => shown(p).length === 2);
  assert.deepEqual(shown(p), ["app/b.py:1", "app/c.py:1"]);
  assert.ok(service.last(p)?.outdated);
  user.rename(path.join(root, "app"), path.join(root, "lib"));
  await until("both in the new folder", () => shown(p).join() === "lib/b.py:1,lib/c.py:1");
  user.delete(path.join(root, "lib", "b.py"));
  assert.deepEqual(shown(p), ["lib/c.py:1"]);
  fs.rmSync(path.join(root, "lib", "c.py")); // deleted by git, say
  user.seen("delete", path.join(root, "lib", "c.py"));
  await until("no findings", () => !p.findings.all.length);
  assert.equal(await service.checkFile(at(root, "lib", "c.py")), undefined);
  assert.equal(service.status(at(root, "lib", "c.py")), undefined);
});

test("with check on save off nothing runs by itself, and old findings are marked", async (t) => {
  const { at: root, asked } = makeProject(), { service, p, manager } = open(t, root);
  fake.settings.set("tiffinai.checkOnSave", false);
  const file = path.join(root, "app", "a.py"), doc = user.open(file);
  user.write(file, "bad\n");
  await service.checkFile(at(file));
  user.save(doc, "fine\n");
  assert.deepEqual([shown(p), service.status(at(file))?.outdated], [["app/a.py:1 stale"], true]);
  let read = 0;
  manager.onDidChangeRules(() => read++);
  user.seen("change", path.join(root, ".context", "rules", "no-bad.md"));
  await until("the rules", () => read);
  await sleep(200);
  assert.equal(asked().length, 1);
});

test("a rule that changed marks its findings and checks those files again", async (t) => {
  const { at: root, asked } = makeProject(), { service, p } = open(t, root);
  const file = path.join(root, "app", "a.py"), rule = path.join(root, ".context", "rules", "no-bad.md");
  user.open(file);
  user.write(file, "bad\n");
  user.write(path.join(root, "app", "b.py"), "bad\n");
  await service.checkChanges(p);
  await service.checkFile(at(file));
  const seen: string[] = [];
  p.findings.onDidChange(() => seen.push(shown(p).join()));
  user.outside(rule, "changed");
  await until("the check of both", () => asked("check/file").length === 3);
  await until("no marks", () => p.findings.counts().stale === 0);
  assert.equal(seen[0], "app/a.py:1 stale,app/b.py:1 stale");
  assert.ok(service.last(p)?.outdated);
  assert.deepEqual(shown(p), ["app/a.py:1", "app/b.py:1"]);
});

// --- the whole change ------------------------------------------------------------------------------------------------

test("checking the change finds everything, can be cancelled, and does not run twice at once", async (t) => {
  const { at: root, tell } = makeProject(), { service, p } = open(t, root);
  user.write(path.join(root, "app", "b.py"), "bad\n");
  const last = await service.checkChanges(p);
  assert.deepEqual([last?.state, last?.report?.outcome, last?.outdated, shown(p)], ["done", "findings", false, ["app/b.py:1"]]);
  tell({ slowChanges: 60_000 });
  const running = service.checkChanges(p);
  assert.ok(service.running(p));
  assert.equal(await service.checkChanges(p), undefined);
  await sleep(300);
  service.cancel(p);
  const cancelled = await running;
  assert.deepEqual([cancelled?.state, service.running(p), shown(p)], ["cancelled", false, ["app/b.py:1"]]);
  assert.deepEqual([service.last(p)?.outdated, service.last(p)?.report?.outcome], [true, "findings"], "the last result is kept, and called out of date");
  const abort = new AbortController();
  abort.abort();
  assert.equal((await service.checkChanges(p, {}, abort.signal))?.state, "cancelled");
  tell({ fail: "no such branch" });
  assert.deepEqual([(await service.checkChanges(p, { base: "x" }))?.error, service.last(p)?.state], ["no such branch", "failed"]);
});

test("a file saved while the change is checked is not judged by what was read before", async (t) => {
  const { at: root, tell, asked } = makeProject(), { service, p } = open(t, root);
  const file = path.join(root, "app", "a.py"), doc = user.open(file);
  user.save(doc, "bad\n");
  await until("the finding", () => shown(p).length);
  tell({ slowChanges: 700 });
  const running = service.checkChanges(p);
  await until("the check", () => asked("check/changes").length);
  user.save(doc, "fine\n");
  const last = await running;
  assert.equal(last?.report?.violations.length, 1, "it was read before the save");
  assert.ok(service.last(p)?.outdated);
  await until("the finding to go", () => !p.findings.all.length);
});

test("an engine that can't check the change leaves that to the command", async (t) => {
  const { at: root, tell } = makeProject(), { service, p } = open(t, root);
  tell({ old: true });
  const calls: string[][] = [];
  const violations = [{ rule_id: "no-bad", message: "No bad.", file: "app/a.py", line: 1, trial: false }];
  let done = { code: 1, stdout: JSON.stringify({ failed: true, nothing_checked: "", files: ["app/a.py"], rules: ["no-bad"], violations, not_checked: [], notes: [] }), stderr: "" };
  p.runCli = async (args) => { calls.push(args); return done; };
  const last = await service.checkChanges(p, { files: ["app/a.py", "--all"], base: "main" });
  assert.equal(last?.report?.outcome, "findings");
  assert.deepEqual(calls, [["check", "--format", "json", "--base", "main", "--", "app/a.py", "--all"]], "a file's name is never an option");
  done = { code: 2, stdout: "", stderr: "Nothing was checked. No such branch: main\n" };
  assert.match((await service.checkChanges(p))!.error, /No such branch/);
  done = { code: 1, stdout: "Traceback", stderr: "" };
  assert.match((await service.checkChanges(p))!.error, /can't read/);
  assert.deepEqual(shown(p), ["app/a.py:1"]);
});

test("checking again looks at what has findings", async (t) => {
  const { at: root, asked } = makeProject(), { service, p } = open(t, root);
  const a = path.join(root, "app", "a.py");
  user.write(a, "bad\n");
  await service.checkFile(at(a));
  user.write(a, "fine\n");
  assert.equal(await service.recheck(p), 1);
  assert.deepEqual([shown(p), asked("check/changes").length], [[], 0]);
  user.write(a, "bad\n");
  await service.checkFile(at(a));
  const stop = new AbortController();
  stop.abort();
  assert.equal(await service.recheck(p, stop.signal), 0); // and says so, not that it checked them
});

test("a folder that another program deletes takes its files' findings with it", async (t) => {
  const { at: root } = makeProject(), { service, p } = open(t, root);
  write(path.join(root, "app", "one", "x.py"), "bad\n");
  write(path.join(root, "app", "keep.py"), "bad\n");
  await service.checkChanges(p);
  assert.deepEqual(shown(p), ["app/keep.py:1", "app/one/x.py:1"]);
  fs.rmSync(path.join(root, "app", "one"), { recursive: true });
  user.seen("delete", path.join(root, "app", "one")); // VS Code tells about the folder only
  await until("its finding to go", () => shown(p).join() === "app/keep.py:1");
  assert.ok(service.last(p)?.outdated);
});

test("a program that writes everything does not start a check for each file", async (t) => {
  const { at: root, asked } = makeProject(), { service, p } = open(t, root);
  const many = Array.from({ length: 120 }, (_, i) => path.join(root, "app", `f${i}.py`));
  many.forEach((file, i) => user.write(file, i < 80 ? "bad\n" : "fine\n"));
  await service.checkChanges(p);
  assert.equal(shown(p).length, 80);
  await sleep(20);
  many.forEach((file) => user.outside(file, "fine\n")); // a formatter, or git checkout
  await sleep(200);
  await until("the checks to end", () => !shown(p).some((f) => !f.endsWith(" stale")) && asked("check/file").length >= 50 && shown(p).length === 30);
  await sleep(300);
  assert.equal(asked("check/file").length, 50); // some of those with findings, and none of the others
  assert.equal(shown(p).length, 30); // the rest is marked: Check Changes looks at all of it
  assert.ok(service.last(p)?.outdated);
});

test("Retry starts an engine that was given up on", async (t) => {
  const { at: root } = makeProject(), { service, p } = open(t, root);
  await p.ensure();
  const worker = (p as unknown as { hosts: { worker: { failures: number; blockedUntil: number; gaveUp: boolean } } }).hosts.worker;
  Object.assign(worker, { failures: 5, blockedUntil: Date.now() + 60_000 });
  assert.ok(worker.gaveUp);
  assert.equal((await service.checkChanges(p))?.state, "failed");
  p.forgive();
  assert.equal((await service.checkChanges(p))?.state, "done");
});

// --- more than one folder ------------------------------------------------------------------------------------------

test("folders are apart: an engine, rules and findings of their own", async (t) => {
  const one = makeProject(), two = makeProject(), { manager, service } = open(t, one.at, two.at);
  const [a, b] = manager.projects;
  user.write(path.join(one.at, "app", "a.py"), "bad\n");
  await Promise.all([service.checkFile(at(one.at, "app", "a.py")), service.checkFile(at(two.at, "app", "a.py"))]);
  assert.deepEqual([shown(a), shown(b), a.state, b.state], [["app/a.py:1"], [], "ready", "ready"]);
  two.tell({ fail: "x" });
  await service.checkFile(at(two.at, "app", "a.py"));
  assert.deepEqual([service.status(at(one.at, "app", "a.py"))?.state, service.status(at(two.at, "app", "a.py"))?.state], ["done", "failed"]);
  user.folders(two.at);
  await until("its end", () => !service.status(at(one.at, "app", "a.py")));
  assert.deepEqual([manager.projects.length, manager.projects[0], a.findings.all.length], [1, b, 0]);
  assert.equal(await service.checkFile(at(one.at, "app", "a.py")), undefined);
});

test("a check that is running when its folder is closed leaves nothing behind", async (t) => {
  const one = makeProject(), two = makeProject(), { service, manager, p } = open(t, one.at, two.at);
  one.tell({ slow: 60_000, slowChanges: 60_000 });
  const file = at(one.at, "app", "a.py");
  const checks = [service.checkFile(file), service.checkChanges(p)];
  await until("both", () => fs.existsSync(path.join(one.at, "asked.txt")) && one.asked().length === 2);
  user.folders(two.at);
  const [single, change] = await Promise.all(checks);
  assert.equal(single, undefined);
  assert.notEqual((change as { state: string }).state, "done");
  assert.deepEqual([service.status(file), service.last(p), manager.projects.length], [undefined, undefined, 1]);
});

test("a file belongs to the innermost folder it is in", async (t) => {
  const outer = makeProject(), inner = makeProject(path.join(outer.at, "packages", "shop")), { manager } = open(t, outer.at, inner.at);
  const of = (...parts: string[]) => manager.forUri(at(...parts))?.folder;
  const [a, b] = manager.projects.map((p) => p.folder);
  assert.deepEqual([of(outer.at, "app", "a.py"), of(inner.at, "app", "a.py"), of(`${inner.at}-old`, "a.py"), of(path.dirname(outer.at), "a.py")], [a, b, a, undefined]);
  assert.equal(manager.forUri({ scheme: "git", fsPath: path.join(outer.at, "a.py") } as unknown as Uri), undefined);
  assert.equal(uriOf(manager.projects[0], "../a.py"), undefined);
});

test("two folders of one checkout agree on what is found in a file", async (t) => {
  const { at: root } = makeProject();
  for (const name of ["one", "two"]) write(path.join(root, "packages", name, "a.py"), "bad\n");
  for (const name of ["one", "two"]) fs.copyFileSync(path.join(root, "labs.js"), path.join(root, "packages", name, "labs.js"));
  const { manager, service } = open(t, path.join(root, "packages", "one"), path.join(root, "packages", "two"));
  const [one, two] = manager.projects;
  await service.checkChanges(one);
  assert.deepEqual(shown(one), ["packages/one/a.py:1", "packages/two/a.py:1"]);
  await two.ensure();
  const file = path.join(root, "packages", "two", "a.py");
  await service.checkFile(at(file));
  assert.deepEqual([shown(one).length, shown(two).length, allFindings({ manager } as App).length], [2, 1, 2], "each is counted once");
  user.save(user.open(file), "fine\n");
  await settled(service, at(file));
  assert.deepEqual([shown(one), shown(two)], [["packages/one/a.py:1"], []], "it is put right in both");
  assert.ok(service.last(one)?.outdated);
});

test("files behind a link are found under their own name", async (t) => {
  const { at: root } = makeProject();
  fs.symlinkSync(path.join(root, "app"), path.join(root, "linked"), "junction");
  user.write(path.join(root, "app", "a.py"), "bad\n");
  const { service, p } = open(t, root);
  const report = await service.checkFile(at(root, "linked", "a.py"));
  assert.equal(report?.outcome, "findings");
  assert.deepEqual(shown(p), ["app/a.py:1"], "the finding is not lost because the names differ");
});

test("a command gets the names of a rule and a finding, whatever it was started with", async (t) => {
  const { at: root } = makeProject(), { service, p } = open(t, root);
  user.write(path.join(root, "app", "a.py"), "bad\n");
  await service.checkFile(at(root, "app", "a.py"));
  const [finding] = p.findings.all, ref = refTo(p, { finding });
  assert.deepEqual(ref, { folder: p.folder, rule: "no-bad", finding: finding.key });
  assert.deepEqual(readRef({ label: "a tree item", ref }), ref);
  assert.deepEqual(readRef({ ...ref, rule: 7, more: "x" }), { folder: p.folder, finding: finding.key });
  for (const odd of [undefined, null, "no-bad", 7, {}, { rule: "no-bad" }, { ref: "x" }, at(root)]) assert.equal(readRef(odd), undefined);
});

// --- the window ----------------------------------------------------------------------------------------------------

test("without a folder, or without trust, nothing starts and the reason is known", async (t) => {
  const { at: root } = makeProject(), { manager, service } = open(t);
  assert.deepEqual([manager.state, manager.projects.length, manager.active], ["noFolder", 0, undefined]);
  workspace.workspaceFolders = [{ uri: fake.Uri.parse("vscode-vfs://github/a/b"), name: "b" }];
  assert.equal(manager.state, "virtual");
  workspace.isTrusted = false;
  user.folders(root);
  assert.deepEqual([manager.state, manager.projects.length], ["untrusted", 0]);
  user.save(user.open(path.join(root, "app", "a.py")), "bad\n");
  assert.equal(await service.checkFile(at(root, "app", "a.py")), undefined);
  assert.equal(await manager.version(), "", "not even to ask its version");
  await sleep(200);
  assert.ok(!fs.existsSync(path.join(root, "asked.txt")));
  user.trust();
  await until("the project", () => manager.state === "ready");
});

test("a command that was installed later, or named in the settings, is used at once", async (t) => {
  const { at: root } = makeProject(), { manager, p } = open(t, root);
  const saved = { PATH: process.env.PATH, HOME: process.env.HOME, USERPROFILE: process.env.USERPROFILE };
  t.after(() => { for (const [k, v] of Object.entries(saved)) if (v === undefined) delete process.env[k]; else process.env[k] = v; });
  user.set("tiffinai.executable", path.join(root, "nothing", "tiffinai"));
  await until("the news", () => p.state === "noCli" && fake.contexts.get("tiffinai.cliFound") === false);
  assert.deepEqual(manager.cli, { path: undefined, problem: "setting", setting: path.join(root, "nothing", "tiffinai") });
  await manager.lookAgain();
  assert.equal(p.state, "noCli");
  user.set("tiffinai.executable", NODE);
  await until("the project", () => p.state === "ready");
  assert.equal(await manager.version(), process.versions.node);
  await until("the menus", () => fake.contexts.get("tiffinai.cliFound") && fake.contexts.get("tiffinai.state") === "ready");
  assert.deepEqual(["initialized", "hasChecks", "hasFindings", "multiRoot", "showProject"].map((k) => fake.contexts.get(`tiffinai.${k}`)), [true, true, false, false, true]);
});

test("the project at hand is the one being edited, and its engine starts when it is needed", async (t) => {
  const one = makeProject(), two = makeProject(), { manager } = open(t, one.at, two.at);
  const [a, b] = manager.projects;
  assert.deepEqual([manager.active, a.state, b.state], [a, "idle", "idle"]);
  user.open(path.join(two.at, "app", "a.py"));
  assert.equal(manager.active, b);
  await until("its engine", () => b.state === "ready");
  assert.equal(a.state, "idle");
  assert.equal(await manager.pick(), b);
  fake.window.picks = [a.name];
  assert.equal(await manager.pick(undefined, true), a);
  assert.equal(await manager.pick(at(two.at, "x.py")), b);
  await a.ensure();
  user.folders(one.at, two.at); // nothing new
  assert.deepEqual(manager.projects, [a, b]);
  user.open(path.join(two.at, "app", "a.py"));
  const three = makeProject();
  user.folders(three.at); // both are gone, and another one is there
  await until("the new one", () => manager.active?.state === "ready");
  assert.equal(fs.realpathSync.native(manager.active!.folder), three.at);
});

test("closing the window leaves no listener, no timer and no process", async (t) => {
  const { at: root, tell } = makeProject(), { manager, service, p, end } = open(t, root);
  await p.ensure();
  tell({ slow: 60_000 });
  const doc = user.open(path.join(root, "app", "a.py"));
  const checking = service.checkFile(at(root, "app", "b.py"));
  user.save(doc, "bad\n"); // waits
  user.outside(path.join(root, ".context", "rules", "no-bad.md"), "changed"); // so does this
  const pid = (await (p as unknown as { hosts: { main: { get(): Promise<{ pid: number }> } } }).hosts.main.get()).pid;
  await end();
  assert.equal(await checking, undefined);
  assert.equal(fake.listening(), 0);
  await until("the end of the engine", () => { try { process.kill(pid, 0); return false; } catch { return true; } });
  await sleep(400); // whatever still waited would say something now
  manager.dispose(); // twice does no harm
});
