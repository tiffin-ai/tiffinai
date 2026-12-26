import assert from "node:assert/strict";
import * as fs from "node:fs";
import * as path from "node:path";
import { test, TestContext } from "node:test";
import { CODES, EngineError } from "../src/engine/client";
import { readReport } from "../src/engine/protocol";
import { Project } from "../src/workspace/project";
import { alive, Env, fakeDeps, folder, sleep, until, write } from "./fakes";

const rule = (id: string, mode: string | null = "block", over: object = {}) => ({ id, source: `.context/rules/${id}.md`, kind: mode ? "grep" : "guidance", mode, paths: ["app/**"], ...over });

/** A project in a folder of its own, with an engine that answers what ``answers`` says at that moment. */
function project(t: TestContext, options: { env?: Env; at?: string; root?: string; rules?: object[]; initialized?: boolean } = {}) {
  const at = options.at ?? folder(), script = path.join(folder("tiffinai answers "), "answers.json");
  const answers: Record<string, unknown> = {
    "project/info": { root: options.root ?? at, initialized: options.initialized ?? true, git: true, delivery: "file", routing: { mode: "off" } },
    "rules/list": { rules: options.rules ?? [rule("no-print")], broken: {} },
  };
  const say = (over: Record<string, unknown> = {}) => fs.writeFileSync(script, JSON.stringify(Object.assign(answers, over)));
  say();
  const fake = fakeDeps({ FAKE_ANSWERS: script, ...options.env });
  const p = new Project("shop", at, fake.deps);
  const states: string[] = [];
  p.onDidChange(() => { if (states.at(-1) !== p.state) states.push(p.state); });
  t.after(async () => {
    p.dispose();
    await until("every engine to end", () => fake.made.every((m) => !alive(m.client.pid)));
  });
  return { p, say, states, at, ...fake };
}
const crash = async (p: Project) => { await assert.rejects(p.request("die"), /exit 3/); await sleep(20); };

test("a project that is set up is ready, with its rules and what its engine can do", async (t) => {
  const { p, states, made } = project(t, { rules: [rule("no-print", "trial"), rule("style", null)] });
  assert.equal(p.state, "idle");
  assert.equal(made.length, 0, "nothing starts before it is needed");
  assert.deepEqual(await Promise.all([p.ensure(), p.ensure()]), [true, true]);
  assert.deepEqual(states, ["starting", "ready"]);
  assert.equal(made.length, 1);
  assert.deepEqual([p.engineVersion, p.has("rules/list"), p.has("check/changes"), p.info?.initialized], ["9.9.9", true, false, true]);
  assert.deepEqual([p.rules.length, p.checks.map((r) => r.id), p.rule("style")?.mode, p.rule("none")], [2, ["no-print"], null, undefined]);
  assert.equal(await p.ensure(), true);
  assert.equal(made.length, 1);
});

test("each kind of project has its own state", async (t) => {
  const cases: [string, Parameters<typeof project>[1], Record<string, unknown>?][] = [
    ["notSetUp", { initialized: false, rules: [] }], ["noRules", { rules: [] }], ["noChecks", { rules: [rule("style", null)] }], ["ready", {}],
    ["noChecks", { rules: [] }, { "rules/list": { rules: [], broken: { ".context/rules/b.md": "invalid rule frontmatter" } } }],
  ];
  for (const [state, options, answers] of cases) {
    const { p, say } = project(t, options);
    if (answers) say(answers);
    assert.equal(await p.ensure(), true);
    assert.equal(p.state, state);
  }
});

test("without the command it says so, and finds it once it is installed", async (t) => {
  const { p, found, made } = project(t);
  const command = found.path;
  found.path = undefined;
  assert.equal(await p.ensure(), false);
  assert.equal(p.state, "noCli");
  await assert.rejects(p.request("project/info"), /was not found/);
  await assert.rejects(p.runCli(["check"]), /was not found/);
  assert.equal(made.length, 0);
  found.path = command;
  assert.equal(await p.retry(), true);
  assert.equal(p.state, "ready");
});

test("a command that is too old is called that, and stays called that", async (t) => {
  const { p, env, states } = project(t, { env: { FAKE_START: "noCommand" } });
  assert.equal(await p.ensure(), false);
  assert.equal(p.state, "incompatible");
  for (let i = 0; i < 3; i++) await p.ensure(); // a file is saved a few times
  assert.equal(p.state, "incompatible");
  p["hosts"].main["failures"] = 5;
  await assert.rejects(p.request("project/info"), /No such command/);
  assert.equal(p.state, "incompatible");
  assert.match(p.problem, /No such command 'engine'/);
  delete env.FAKE_START; // it was updated
  assert.equal(await p.retry(), true);
  assert.deepEqual([states[0], states.at(-1), p.problem], ["starting", "ready", ""]);
  const other = project(t, { env: { FAKE_PROTOCOL: "2.0" } });
  await other.p.ensure();
  await other.p.ensure();
  assert.equal(other.p.state, "incompatible");
});

test("an engine that fails says why, and answers that make no sense are a failure", async (t) => {
  const broken = project(t, { env: { FAKE_START: "traceback" } });
  assert.equal(await broken.p.ensure(), false);
  assert.equal(broken.p.state, "failed");
  assert.match(broken.p.problem, /No module named 'yaml'/);
  const { p, say } = project(t);
  await p.ensure();
  say({ "rules/list": { rules: [rule("a"), { id: "half" }] } });
  await p.refresh();
  assert.equal(p.state, "failed");
  assert.match(p.problem, /can't read/);
  assert.deepEqual(p.rules.map((r) => r.id), ["no-print"], "what was known is not replaced by half an answer");
  say({ "rules/list": { rules: [rule("a")], broken: {} } });
  assert.equal(await p.ensure(), true);
  assert.deepEqual(p.rules.map((r) => r.id), ["a"]);
});

test("an engine that crashed is started again by the next request", async (t) => {
  const { p, made, logs } = project(t);
  await p.ensure();
  await crash(p);
  assert.ok(logs.some((l) => l.includes("starts again when it is needed")));
  assert.equal(p.state, "ready");
  assert.ok(await p.request("project/info"));
  assert.equal(made.length, 2);
});

test("after an update the engine that starts is asked again what it can do", async (t) => {
  const { p, env, say } = project(t);
  await p.ensure();
  env.FAKE_VERSION = "10.0.0";
  say({ "check/changes": {}, "rules/list": { rules: [rule("a"), rule("b")], broken: {} } });
  await crash(p);
  await p.request("project/info");
  assert.deepEqual([p.engineVersion, p.has("check/changes")], ["10.0.0", true]);
  await until("the rules", () => p.rules.length === 2);
});

test("a refresh that is asked for while one runs is not lost, and there is no end of them", async (t) => {
  const { p, say } = project(t);
  await p.ensure();
  let told = 0;
  p.onDidChange(() => told++);
  const first = p.refresh();
  say({ "rules/list": { rules: [rule("a"), rule("b"), rule("c")], broken: {} } });
  await Promise.all([first, p.refresh(), p.refresh(), p.refresh()]);
  assert.equal(p.rules.length, 3);
  assert.ok(told <= 2, `${told} times`);
  // One that is asked for in the very moment the last one ends is a new one.
  say({ "rules/list": { rules: [rule("d")], broken: {} } });
  const off = p.onDidChange(() => { off.dispose(); void Promise.resolve().then(() => { say({ "rules/list": { rules: [rule("e")], broken: {} } }); return p.refresh(); }); });
  await p.refresh();
  await until("the last rules", () => p.rules[0].id === "e");
});

test("a project that is closed ends what it started, and says nothing any more", async (t) => {
  const { p, made, logs } = project(t);
  await p.ensure();
  p.findings.setFile("a.py", readReport({ outcome: "findings", rules: ["x"], violations: [{ rule_id: "x", message: "m", file: "a.py", line: 1 }] }));
  const worker = assert.rejects(p.request("command", {}, { role: "worker" }), EngineError);
  const cli = assert.rejects(p.runCli(["-e", "setTimeout(() => {}, 60000)"]), EngineError);
  await until("the worker", () => made.length === 2 && made[1].client.version);
  const refreshing = p.refresh();
  let told = 0;
  p.onDidChange(() => told++);
  const said = logs.length, state = p.state;
  p.dispose();
  await Promise.all([worker, cli, refreshing]);
  assert.deepEqual([told, logs.length, p.state, p.findings.all.length], [0, said, state, 0]);
  await until("their end", () => made.every((m) => !alive(m.client.pid)));
  assert.equal(await p.ensure().then(() => made.length), 2, "nothing starts again");
  await assert.rejects(p.request("project/info"), /was closed/);
  await assert.rejects(p.runCli(["--version"]), /was closed/);
});

test("closing a project while its engine starts leaves no process", async (t) => {
  const { p, made } = project(t, { env: { FAKE_START: "slow" } });
  const starting = p.ensure();
  await until("a process", () => made[0]?.client.pid);
  p.dispose();
  assert.equal(await starting, false);
  await until("its end", () => !alive(made[0].client.pid));
});

test("a retry while it starts uses the new command", async (t) => {
  const { p, env, made, states } = project(t, { env: { FAKE_START: "hang" } });
  const first = p.ensure();
  await until("a process", () => made[0]?.client.pid);
  delete env.FAKE_START;
  assert.equal(await p.retry(), true);
  await first;
  assert.equal(p.state, "ready");
  assert.ok(!states.slice(states.indexOf("ready")).includes("failed"));
});

test("slow work in the worker does not hold up quick answers, and Cancel ends only the worker", async (t) => {
  const { p, made } = project(t);
  await p.ensure();
  const abort = new AbortController();
  const slow = assert.rejects(p.request("command", {}, { role: "worker", signal: abort.signal }), (e: EngineError) => e.code === CODES.cancelled);
  await until("the worker", () => made[1]?.client.version);
  assert.ok(await p.request("project/info"));
  abort.abort();
  await slow;
  await until("its end", () => !alive(made[1].client.pid));
  assert.ok(alive(made[0].client.pid));
  assert.equal(p.state, "ready");
});

test("an engine that keeps crashing ends in a state that offers a retry", async (t) => {
  const { p, env } = project(t);
  await p.ensure();
  env.FAKE_START = "traceback";
  p["hosts"].main["failures"] = 3; // two short of giving up, without the minutes that takes
  await crash(p);
  p["hosts"].main["blockedUntil"] = 0;
  await assert.rejects(p.request("project/info"), /No module named 'yaml'/);
  assert.equal(p.state, "failed");
  assert.equal(await p.ensure(), false);
  assert.match(p.problem, /No module named 'yaml'.*Choose Retry/);
  delete env.FAKE_START;
  assert.equal(await p.retry(), true);
});

// --- names of files ------------------------------------------------------------------------------------------------

test("a folder below the top of the checkout names files from the top", async (t) => {
  const root = folder(), at = path.join(root, "packages", "shop");
  fs.mkdirSync(at, { recursive: true });
  const { p } = project(t, { at, root });
  await p.ensure();
  assert.equal(p.rel(path.join(at, "app", "a.py")), "packages/shop/app/a.py");
  assert.equal(p.rel(path.join(root, ".context", "rules", "a.md")), ".context/rules/a.md");
  assert.equal(p.abs("packages/shop/app/a.py"), path.join(at, "app", "a.py"));
  assert.equal(p.abs("other/a.py"), path.join(root, "other", "a.py"));
  assert.deepEqual([p.contains(path.join(root, "x.py")), p.contains(path.join(path.dirname(root), "x.py")), p.rel(path.join(path.dirname(root), "x.py"))], [true, false, ""]);
  for (const bad of ["../x.py", ".git/config", "", path.join(path.dirname(root), "x")]) assert.equal(p.abs(bad), undefined, bad);
});

test("a folder that was opened through a link has its files named both ways", async (t) => {
  const real = folder(), links = folder("tiffinai links "), at = path.join(links, "shop");
  fs.symlinkSync(real, at, "junction"); // a junction needs no rights on Windows; elsewhere this is a plain link
  const { p } = project(t, { at, root: real }); // the engine resolves it
  await p.ensure();
  assert.equal(p.root, real);
  const seen = path.join(at, "app", "a.py");
  assert.equal(p.rel(seen), "app/a.py", "as VS Code names it");
  assert.equal(p.rel(path.join(real, "app", "a.py")), "app/a.py");
  assert.equal(p.abs("app/a.py"), seen, "so that it is the document that is open, not a second one");
  assert.ok(p.contains(seen));
  assert.equal(p.abs("../a.py"), undefined);
  assert.equal(p.rel(path.join(links, "other.py")), "");
});

// --- the command itself, for old engines ---------------------------------------------------------------------------

test("the command runs without a shell, in the project, and its words arrive whole", async (t) => {
  const { p, at } = project(t);
  await p.ensure();
  const show = "process.stdout.write(JSON.stringify([process.cwd(), process.argv.slice(1), process.env.NO_COLOR])); process.stderr.write('note'); process.exitCode = 1";
  const args = ["a b", "$(touch x)", "%PATH%", "é&|;\"'"];
  const done = await p.runCli(["-e", show, ...args]);
  assert.deepEqual([done.code, done.stderr], [1, "note"]);
  assert.deepEqual(JSON.parse(done.stdout), [at, args, "1"]);
});

test("ending the command ends what it started, by Cancel or when it takes too long", async (t) => {
  const { p, at } = project(t);
  const script = write(path.join(at, "long.js"), `
    const child = require("node:child_process").spawn(process.execPath, ["-e", "setTimeout(() => {}, 60000)"], { stdio: "ignore" });
    require("node:fs").writeFileSync(process.argv[2], JSON.stringify([process.pid, child.pid]));
    setInterval(() => {}, 1000);
  `);
  const run = async (name: string, options: { signal?: AbortSignal; timeoutMs?: number }) => {
    const file = path.join(at, name), running = p.runCli([script, file], options);
    running.catch(() => undefined);
    const pids = await until("both processes", () => { try { return JSON.parse(fs.readFileSync(file, "utf8")) as number[]; } catch { return undefined; } });
    return { running, pids };
  };
  const abort = new AbortController();
  const { running, pids } = await run("one", { signal: abort.signal });
  abort.abort();
  await assert.rejects(running, (e: EngineError) => e.code === CODES.cancelled);
  await until("the end of both", () => !pids.some(alive));
  const slow = await run("two", { timeoutMs: 1_500 });
  await assert.rejects(slow.running, (e: EngineError) => e.code === CODES.timeout && /took longer than/.test(e.message));
  await until("the end of both", () => !slow.pids.some(alive));
  await assert.rejects(p.runCli(["--version"], { signal: abort.signal }), (e: EngineError) => e.code === CODES.cancelled);
});

test("a command that can't start is an error, not a silence", async (t) => {
  const { p, found } = project(t);
  found.path = path.join(folder(), "tiffinai");
  await assert.rejects(p.runCli(["check"]), (e: EngineError) => e.code === CODES.stopped && /Could not start/.test(e.message));
});
