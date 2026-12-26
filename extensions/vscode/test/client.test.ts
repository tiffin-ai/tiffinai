import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import { EventEmitter } from "node:events";
import { PassThrough } from "node:stream";
import { test } from "node:test";
import { CODES, EngineClient, EngineError } from "../src/engine/client";
import { ago, count, escapeHtml, inside, nonce, readSessionMessage, relative, short, within } from "../src/shared/util";
import { alive, fakeClient, sleep, until } from "./fakes";

const withCode = (code: number, text = /./) => (e: unknown) => e instanceof EngineError && e.code === code && text.test(e.message);

test("handshake, answers, notifications and errors", async () => {
  const { client: c, notes, logs } = fakeClient();
  const started = await c.start();
  assert.deepEqual([started.engine, started.protocolVersion, c.version], ["9.9.9", "1.0", "9.9.9"]);
  assert.ok(c.methods.has("project/info") && !c.methods.has("rules/save"));
  assert.ok(c.running);
  assert.equal(((await c.request("project/info")) as { root: string }).root, process.cwd());
  assert.deepEqual(notes, [["session/event", { text: "héllo" }]]);
  await until("what it said beside its answers", () => logs.some((l) => l.includes("a note for people")) && logs.some((l) => l.includes("not json")));
  await assert.rejects(c.request("nope"), withCode(CODES.noMethod));
  await assert.rejects(c.request("x", { big: "y".repeat(1_000_001) }), withCode(CODES.tooBig));
  await assert.rejects(c.request("x", { big: "é".repeat(500_001) }), withCode(CODES.tooBig)); // counted in bytes
  c.stop();
  assert.equal(c.running, false);
  await assert.rejects(c.request("echo"), withCode(CODES.stopped, /not running/));
  await until("its end", () => !alive(c.pid));
});

test("another major protocol version is refused, and that engine is ended", async () => {
  const { client: c } = fakeClient({ FAKE_PROTOCOL: "2.0" });
  await assert.rejects(c.start(), withCode(CODES.version, /protocol 2\.0/));
  await until("its end", () => !alive(c.pid));
  const newer = fakeClient({ FAKE_PROTOCOL: "1.7" }).client;
  await newer.start(); // a newer minor version is fine
  newer.stop();
});

test("an engine that can't start says why", async () => {
  const tooOld = "The Tiffin AI engine stopped (exit 2). Usage: tiffinai labs [OPTIONS] COMMAND [ARGS]... Try 'tiffinai labs --help' for help. Error No such command 'engine'.";
  for (const FAKE_START of ["noCommand", "noCommandAscii"]) await assert.rejects(fakeClient({ FAKE_START }).client.start(), { code: CODES.stopped, message: tooOld });
  // Of a long traceback, the end says what is wrong.
  await assert.rejects(fakeClient({ FAKE_START: "traceback" }).client.start(), withCode(CODES.stopped, /exit 1\).*No module named 'yaml'$/));
  await assert.rejects(fakeClient({ FAKE_START: "garbage" }).client.start(), withCode(CODES.malformed, /is this the tiffinai command/));
  const missing = new EngineClient("/no/such/folder/tiffinai", process.cwd());
  await assert.rejects(missing.start(), withCode(CODES.stopped, /Could not start \/no\/such\/folder\/tiffinai/));
  const refused = new EngineClient("tiffinai.cmd", process.cwd(), undefined, undefined, (() => { throw new Error("spawn EINVAL"); }) as unknown as typeof spawn);
  await assert.rejects(refused.start(), withCode(CODES.stopped, /Could not start tiffinai\.cmd: spawn EINVAL/));
});

test("an engine that never greets is given up on, and ended", async () => {
  const { client: c } = fakeClient({ FAKE_START: "hang" });
  await assert.rejects(c.start(300), withCode(CODES.timeout, /initialize took longer/));
  await until("its end", () => !alive(c.pid));
});

test("an engine that stops fails what was waiting, once, and says how it ended", async () => {
  const { client: c } = fakeClient();
  const ends: string[] = [];
  c.onStopped = (error) => ends.push(error.message);
  await c.start();
  const waiting = c.request("slow");
  const dying = c.request("die");
  await assert.rejects(waiting, withCode(CODES.stopped, /exit 3/));
  await assert.rejects(dying, /exit 3/);
  await sleep(50);
  assert.deepEqual(ends, ["The Tiffin AI engine stopped (exit 3)."]);
  assert.equal(c.running, false);
  await assert.rejects(c.request("echo"), /not running/);
});

test("what an engine says right before it ends still counts", async () => {
  const { client: c } = fakeClient();
  await c.start();
  assert.equal(await c.request("lastWords"), "done");
  const other = fakeClient();
  await other.client.start();
  await assert.rejects(other.client.request("complain"), /exit 4/);
  assert.ok(other.logs.includes("out of memory"));
});

test("the reason it ended is waited for, but not for a command that keeps its output open", async () => {
  // A process whose end is known before its last words are read, as happens on a busy computer.
  const child = Object.assign(new EventEmitter(), { stdin: new PassThrough(), stdout: new PassThrough(), stderr: new PassThrough(), exitCode: null as number | null, signalCode: null });
  const c = new EngineClient("tiffinai", ".", undefined, undefined, (() => child) as unknown as typeof spawn);
  const starting = c.start();
  child.exitCode = 2;
  child.emit("exit", 2, null);
  setTimeout(() => { child.stderr.write("No such command 'engine'.\n"); setTimeout(() => child.emit("close", 2, null), 10); }, 30);
  await assert.rejects(starting, { code: CODES.stopped, message: "The Tiffin AI engine stopped (exit 2). No such command 'engine'." });
  const held = Object.assign(new EventEmitter(), { stdin: new PassThrough(), stdout: new PassThrough(), stderr: new PassThrough(), exitCode: null, signalCode: "SIGKILL" });
  const waiting = new EngineClient("tiffinai", ".", undefined, undefined, (() => held) as unknown as typeof spawn).start();
  held.emit("exit", null, "SIGKILL"); // and never "close"
  await assert.rejects(Promise.race([waiting, sleep(5_000)]), { message: "The Tiffin AI engine stopped (SIGKILL)." });
});

test("stopping it on purpose is not reported as trouble", async () => {
  const { client: c } = fakeClient();
  let trouble = 0;
  c.onStopped = () => trouble++;
  await c.start();
  const waiting = assert.rejects(c.request("slow"), withCode(CODES.stopped, /was stopped/));
  c.stop();
  c.stop(); // twice does no harm
  await waiting;
  await until("its end", () => !alive(c.pid));
  await sleep(50);
  assert.equal(trouble, 0);
});

test("an engine that doesn't hear the request to stop is ended all the same", async () => {
  const { client: c } = fakeClient();
  await c.start();
  await c.request("deaf");
  c.stop();
  await until("its end", () => !alive(c.pid));
});

test("ending an engine ends the command it runs too", async () => {
  const { client: c, notes } = fakeClient();
  await c.start();
  const waiting = assert.rejects(c.request("command"), withCode(CODES.cancelled));
  const pid = (await until("the command", () => notes.find(([, p]) => p.pid)))[1].pid as number;
  assert.ok(alive(pid));
  c.kill(new EngineError(CODES.cancelled, "Cancelled."));
  await waiting;
  await until("the end of both", () => !alive(c.pid) && !alive(pid));
});

test("a request that gets no answer times out, and a late answer is ignored", async () => {
  const { client: c } = fakeClient();
  await c.start();
  await assert.rejects(c.request("slow", {}, 100), withCode(CODES.timeout, /slow took longer than 1 s/));
  await assert.rejects(c.request("sleep", { ms: 200 }, 50), withCode(CODES.timeout));
  await sleep(250);
  assert.deepEqual(Object.keys((await c.request("sleep", { ms: 0 })) as object), ["pid"]);
  c.stop();
});

test("characters cut in two by the pipe arrive whole", async () => {
  const { client: c } = fakeClient();
  await c.start();
  assert.equal(await c.request("pieces"), "é€😀");
  c.stop();
});

test("broken lines and answers to nobody are passed over", async () => {
  const { client: c, logs } = fakeClient();
  await c.start();
  assert.equal(await c.request("noise"), "right");
  assert.ok(logs.some((l) => l.startsWith("Not a protocol message: {\"jsonrpc\"")));
  assert.equal(await c.request("nothing"), undefined); // the readers refuse this
  await assert.rejects(c.request("oddError"), withCode(CODES.malformed));
  c.stop();
});

test("a listener that fails does not lose the answers behind the notification", () => {
  const logs: string[] = [];
  const c = new EngineClient("tiffinai", ".", () => { throw new Error("no view"); }, (l) => logs.push(l));
  c.receive('{"jsonrpc":"2.0","method":"session/event","params":{}}\nnot json\n');
  assert.deepEqual(logs, ["session/event: no view", "Not a protocol message: not json"]);
});

test("a message without an end is dropped instead of filling the memory", () => {
  const logs: string[] = [];
  const c = new EngineClient("tiffinai", ".", undefined, (l) => logs.push(l));
  const chunk = "x".repeat(8_000_001);
  for (let i = 0; i < 4; i++) c.receive(chunk);
  assert.deepEqual(logs, ["The engine sent a message too long to read; it was dropped."]);
});

test("text never becomes markup, and nonces differ", () => {
  assert.equal(escapeHtml(`<img src=x onerror="a('b')">&`), "&lt;img src=x onerror=&quot;a(&#39;b&#39;)&quot;&gt;&amp;");
  assert.notEqual(nonce(), nonce());
  assert.equal(nonce().length, 32);
});

test("only known messages of the agent session are read", () => {
  assert.deepEqual(readSessionMessage({ type: "send", prompt: "hi" }), { type: "send", prompt: "hi", override: false });
  assert.deepEqual(readSessionMessage({ type: "send", prompt: "hi", override: "yes" }), { type: "send", prompt: "hi", override: false });
  assert.equal(readSessionMessage({ type: "send", prompt: "   " }), undefined);
  assert.equal(readSessionMessage({ type: "send", prompt: "x".repeat(50_001) }), undefined);
  assert.equal(readSessionMessage({ type: "run", command: "rm -rf /" }), undefined);
  assert.deepEqual(readSessionMessage({ type: "auto", on: false }), { type: "auto", on: false });
  assert.equal(readSessionMessage({ type: "auto", on: "no" }), undefined);
  for (const odd of ["send", null, 7, [], {}]) assert.equal(readSessionMessage(odd), undefined);
});

test("only files in the project are checked, whatever the case of the drive", () => {
  assert.equal(inside("C:\\work\\shop", "c:\\Work\\shop\\app\\cart.py", "win32"), true);
  assert.equal(inside("C:\\work\\shop", "C:\\work\\shop-old\\app\\cart.py", "win32"), false); // a sibling, not inside
  assert.equal(inside("C:\\work\\shop", "C:\\work\\shop\\.git\\config", "win32"), false);
  assert.equal(inside("C:\\work\\shop", "D:\\work\\shop\\a.py", "win32"), false);
  assert.equal(inside("C:\\work\\shop", "C:\\work\\shop\\..hidden\\a.py", "win32"), true); // a name that starts with two dots
  assert.equal(inside("/home/me/shop", "/home/me/shop/app/cart.py", "linux"), true);
  assert.equal(inside("/home/me/shop", "/home/me/Shop/app/cart.py", "linux"), false); // case matters here
  assert.equal(inside("/home/me/shop", "/home/me/shop", "linux"), false);
  assert.equal(inside("\\\\server\\share\\shop", "\\\\SERVER\\share\\shop\\a.py", "win32"), true);
  assert.equal(inside("\\\\server\\share\\shop", "\\\\server\\other\\shop\\a.py", "win32"), false);
});

test("files are named as the engine names them, and names can't leave the project", () => {
  assert.equal(relative("C:\\my work\\shop", "c:\\my work\\shop\\app\\Cart é.py", "win32"), "app/Cart é.py");
  assert.equal(relative("\\\\server\\share\\shop", "\\\\server\\share\\shop\\app\\a.py", "win32"), "app/a.py");
  assert.equal(relative("/work/shop", "/work/shop/app/a b.py", "linux"), "app/a b.py");
  assert.equal(relative("/work/shop", "/work/shop/app/a\\b.py", "linux"), "app/a\\b.py"); // there it is part of the name
  assert.equal(relative("/work/shop", "/work/other/a.py", "linux"), "");
  assert.equal(within("C:\\work\\shop", "app/a.py", "win32"), "C:\\work\\shop\\app\\a.py");
  for (const bad of ["../a.py", "app/../../a.py", "C:\\Windows\\win.ini", "\\\\server\\share\\a", ".git/config", "a\0b", "", "."]) assert.equal(within("C:\\work\\shop", bad, "win32"), undefined, bad);
  for (const bad of ["../a.py", "/etc/passwd", "app/../..", ".git/hooks/x", ""]) assert.equal(within("/work/shop", bad, "linux"), undefined, bad);
  assert.equal(within("/work/shop", "app/../b.py", "linux"), "/work/shop/b.py");
});

test("numbers and times in words", () => {
  assert.equal(count(1, "rule"), "1 rule");
  assert.equal(count(1234, "rule"), "1,234 rules");
  assert.equal(count(2, "rule was", "rules were"), "2 rules were");
  const now = 1_000_000_000_000;
  assert.deepEqual([0, 59, 60, 3600, 86_400 * 3].map((s) => ago(now - s * 1000, now)), ["just now", "59 seconds ago", "1 minute ago", "1 hour ago", "3 days ago"]);
  assert.equal(ago(now + 5_000, now), "just now"); // a clock that was set back
  assert.equal(short(" a\n b  c ", 10), "a b c");
  assert.equal(short("abcdefghij", 5), "abcd…");
});
