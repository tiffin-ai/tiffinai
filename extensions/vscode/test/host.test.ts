import assert from "node:assert/strict";
import { getEventListeners } from "node:events";
import { test, TestContext } from "node:test";
import { CODES, EngineClient, EngineError } from "../src/engine/client";
import { EngineHost } from "../src/engine/host";
import { alive, Env, fakeClient, sleep, until } from "./fakes";

type Pid = { pid: number };
const withCode = (code: number, text = /./) => (e: unknown) => e instanceof EngineError && e.code === code && text.test(e.message);

/** A host with fake engines and a clock of its own. */
function host(t: TestContext, options: { idleMs?: number; inTurn?: boolean; env?: Env } = {}) {
  const env = options.env ?? {}, clock = { now: 1_000_000 };
  const made: { client: EngineClient; notes: [string, Record<string, unknown>][] }[] = [];
  const h = new EngineHost(() => {
    const fake = fakeClient({ ...(options.inTurn === false ? {} : { FAKE_IN_TURN: "1" }), ...env });
    made.push(fake);
    return fake.client;
  }, options.idleMs ?? 0, () => clock.now, options.inTurn ?? true);
  t.after(async () => {
    h.dispose();
    await until("every engine to end", () => made.every((m) => !alive(m.client.pid)));
  });
  return { h, env, clock, made };
}
const pidOf = async (h: EngineHost) => ((await h.request("echo")) as Pid).pid;

test("an engine is started when it is needed, once, and used again", async (t) => {
  const { h, made } = host(t);
  assert.equal(h.running, false);
  assert.equal(made.length, 0);
  const pids = await Promise.all([pidOf(h), pidOf(h), pidOf(h)]);
  assert.equal(new Set(pids).size, 1);
  assert.equal(made.length, 1);
  assert.ok(h.running);
});

test("an engine that crashed is started again after a second, and the next one later", async (t) => {
  const { h, clock, made } = host(t);
  let stopped = 0;
  h.onStopped = () => stopped++;
  const first = await pidOf(h);
  await assert.rejects(h.request("die"), /exit 3/);
  await until("the news", () => stopped === 1);
  const started = Date.now();
  assert.notEqual(await pidOf(h), first); // this short wait is waited out: a save right after a crash is still checked
  assert.ok(Date.now() - started >= 950);
  await assert.rejects(h.request("die"), /exit 3/);
  await until("the news", () => stopped === 2);
  await assert.rejects(h.request("echo"), withCode(CODES.stopped, /exit 3\)\. The engine can be started again in 5 s/));
  assert.equal(made.length, 2);
  clock.now += 4_500;
  await h.request("echo");
  assert.equal(made.length, 3);
});

test("waits get longer, then it gives up until someone asks, and always says what went wrong", async (t) => {
  const { h, env, clock, made } = host(t, { env: { FAKE_START: "traceback" } });
  const waits: number[] = [];
  for (let i = 0; i < 5; i++) {
    await assert.rejects(h.request("echo"), /exit 1\).*No module named 'yaml'$/);
    if (h.gaveUp) break;
    await assert.rejects(async () => { clock.now -= 2_000; try { await h.get(); } finally { clock.now += 2_000; } }, (e: EngineError) => {
      waits.push(Number(/again in (\d+) s/.exec(e.message)?.[1]) - 2);
      return /No module named 'yaml' The engine can be started again/.test(e.message);
    });
    clock.now += waits[i] * 1000;
  }
  assert.deepEqual(waits, [1, 5, 15, 60]);
  assert.equal(made.length, 5);
  assert.ok(h.gaveUp);
  clock.now += 3_600_000;
  await assert.rejects(h.request("echo"), withCode(CODES.stopped, /No module named 'yaml'.*Choose Retry/));
  assert.equal(made.length, 5, "not started again, however long it takes");
  delete env.FAKE_START;
  h.reset();
  assert.equal(h.gaveUp, false);
  assert.ok(await pidOf(h));
});

test("while it waits, an engine that speaks another protocol is still called that", async (t) => {
  const { h } = host(t, { env: { FAKE_PROTOCOL: "3.0" } });
  await assert.rejects(h.get(), withCode(CODES.version));
  const { h: again, clock } = host(t, { env: { FAKE_PROTOCOL: "3.0" } });
  await assert.rejects(again.get(), withCode(CODES.version));
  clock.now -= 5_000;
  await assert.rejects(again.get(), withCode(CODES.version, /protocol 3\.0.*started again in/));
});

test("after a minute of good work, earlier trouble is forgotten", async (t) => {
  const { h, clock } = host(t);
  for (let i = 0; i < 5; i++) {
    await h.request("echo");
    clock.now += 61_000;
    await assert.rejects(h.request("die"), /exit 3/);
    await until("the news", () => !h.running);
    await sleep(20);
    clock.now += 1_000;
  }
  assert.equal(h.gaveUp, false);
  // Also when it was stopped because nobody needed it, not because it failed.
  const other = host(t);
  for (let i = 0; i < 5; i++) {
    await assert.rejects(other.h.request("slow", {}, { timeoutMs: 50 }), withCode(CODES.timeout));
    other.clock.now += 1_000;
    await other.h.request("echo");
    other.clock.now += 61_000;
    other.h.stop();
  }
  assert.equal(other.h.gaveUp, false);
});

test("a request that hangs ends its engine, and the next one gets another", async (t) => {
  const { h, made, clock } = host(t);
  const first = await pidOf(h);
  await assert.rejects(h.request("slow", {}, { timeoutMs: 100 }), withCode(CODES.timeout));
  await until("the end of the first", () => !alive(first));
  clock.now += 1_000;
  assert.notEqual(await pidOf(h), first);
  assert.equal(made.length, 2);
});

test("a time limit is about the request itself, not about those before it", async (t) => {
  const { h, made } = host(t);
  const long = h.request("sleep", { ms: 700 }, { timeoutMs: 5_000 });
  const quick = h.request("echo", { n: 1 }, { timeoutMs: 400 });
  assert.equal(((await long) as Pid).pid, ((await quick) as Pid).pid);
  assert.equal(made.length, 1, "nobody ended the engine under the long one");
});

test("cancelling ends the engine and the command it runs", async (t) => {
  const { h, made } = host(t);
  const abort = new AbortController();
  const waiting = h.request("command", {}, { signal: abort.signal });
  const pid = (await until("the command", () => made[0]?.notes.find(([, p]) => p.pid)))[1].pid as number;
  const engine = made[0].client.pid;
  abort.abort();
  await assert.rejects(waiting, withCode(CODES.cancelled, /Cancelled/));
  await until("the end of both", () => !alive(engine) && !alive(pid));
  assert.ok((await pidOf(h)) !== engine, "and the next request needs no wait: a Cancel is no trouble");
  assert.equal(getEventListeners(abort.signal, "abort").length, 0);
});

test("cancelling one request leaves the others alone", async (t) => {
  const { h, made } = host(t);
  const abort = new AbortController();
  const running = h.request("sleep", { ms: 400 }), waiting = h.request("echo", {}, { signal: abort.signal }), last = h.request("echo", { last: true });
  await sleep(50);
  abort.abort();
  await assert.rejects(waiting, withCode(CODES.cancelled));
  assert.equal(((await running) as Pid).pid, ((await last) as Pid).pid);
  assert.equal(made.length, 1);
  await assert.rejects(h.request("echo", {}, { signal: abort.signal }), withCode(CODES.cancelled)); // cancelled before it began
  assert.equal(getEventListeners(abort.signal, "abort").length, 0);
});

test("what waits behind a cancelled request is answered by the next engine", async (t) => {
  const { h, made } = host(t);
  const abort = new AbortController();
  const stuck = h.request("slow", {}, { signal: abort.signal }), next = h.request("echo");
  await until("the engine", () => made[0]?.client.running && made[0].client.version);
  abort.abort();
  await assert.rejects(stuck, withCode(CODES.cancelled));
  assert.equal(((await next) as Pid).pid, made[1].client.pid);
});

test("an engine for a session answers while it is busy", async (t) => {
  const { h } = host(t, { inTurn: false });
  const order: string[] = [];
  await Promise.all([h.request("sleep", { ms: 300 }).then(() => order.push("long")), h.request("echo").then(() => order.push("short"))]);
  assert.deepEqual(order, ["short", "long"]);
});

test("an engine nobody needs ends after a while, and not while it works", async (t) => {
  const { h, made } = host(t, { idleMs: 150 });
  await h.request("sleep", { ms: 400 });
  assert.ok(h.running);
  await until("its end", () => !h.running && !alive(made[0].client.pid));
  await h.request("echo"); // it starts again without a wait
  assert.equal(made.length, 2);
});

test("closing a project ends its engine: at rest, at work and while it starts", async (t) => {
  const rest = host(t);
  await rest.h.request("echo");
  rest.h.dispose();
  const work = host(t);
  const waiting = assert.rejects(work.h.request("command"), withCode(CODES.stopped));
  const behind = assert.rejects(work.h.request("echo"), withCode(CODES.stopped, /was closed/));
  const pid = (await until("the command", () => work.made[0]?.notes.find(([, p]) => p.pid)))[1].pid as number;
  const at = Date.now();
  work.h.dispose();
  await Promise.all([waiting, behind]);
  await until("the end of the command", () => !alive(pid));
  assert.ok(Date.now() - at < 1_900, "at once, not after the engine had its time to answer");
  const start = host(t, { env: { FAKE_START: "hang" } });
  const starting = assert.rejects(start.h.request("echo"), withCode(CODES.stopped, /was closed/));
  await until("a process", () => start.made[0]?.client.pid);
  start.h.dispose();
  await starting;
  for (const { h, made } of [rest, work, start]) {
    await until("its end", () => made.every((m) => !alive(m.client.pid)));
    await assert.rejects(h.request("echo"), withCode(CODES.stopped, /was closed/));
    assert.equal(made.length, 1);
  }
});

test("stopping it while it starts makes room for a new one", async (t) => {
  const { h, env, made } = host(t, { env: { FAKE_START: "hang" } });
  const old = assert.rejects(h.get(), withCode(CODES.stopped));
  await until("a process", () => made[0]?.client.pid);
  delete env.FAKE_START; // another command was chosen in the settings, say
  h.stop();
  const client = await h.get();
  await old;
  assert.equal(client, made[1].client);
  assert.equal(await h.get(), client, "the end of the old start does not take the new one away");
  assert.equal(h.gaveUp, false);
});

test("without a command there is nothing to start, and nothing to wait for later", async () => {
  let there = false;
  const h = new EngineHost(() => {
    if (!there) throw new EngineError(CODES.stopped, "The tiffinai command was not found.");
    return fakeClient().client;
  });
  for (let i = 0; i < 8; i++) await assert.rejects(h.get(), /was not found/);
  there = true;
  const client = await h.get();
  assert.ok(client.running);
  h.dispose();
  await until("its end", () => !alive(client.pid));
});
