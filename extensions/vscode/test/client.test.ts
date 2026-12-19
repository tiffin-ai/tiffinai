import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import * as path from "node:path";
import { test } from "node:test";
import { EngineClient, EngineError } from "../src/engine";
import { escapeHtml, findExecutable, findings, inside, nonce, readWebviewMessage, tooSoon } from "../src/util";

const FAKE = path.join(__dirname, "..", "..", "test", "fake-engine.js");

function client(env: Record<string, string> = {}) {
  const notes: [string, Record<string, unknown>][] = [];
  const logs: string[] = [];
  // The fake engine is a node script: run it with node, as the real one is run directly.
  const fakeSpawn = ((_exe: string, args: string[], opts: object) =>
    spawn(process.execPath, [FAKE, ...args], { ...opts, env: { ...process.env, ...env } })) as unknown as typeof spawn;
  const c = new EngineClient("tiffinai", process.cwd(), (m, p) => notes.push([m, p]), (l) => logs.push(l), fakeSpawn);
  return { c, notes, logs };
}

test("handshake, answers, notifications and errors", async () => {
  const { c, notes, logs } = client();
  const started = await c.start();
  assert.equal(started.engine, "9.9.9");
  const info = (await c.request("project/info")) as { root: string };
  assert.equal(info.root, process.cwd());
  assert.deepEqual(notes, [["session/event", { text: "héllo" }]]);
  await new Promise((r) => setTimeout(r, 50));
  assert.ok(logs.some((l) => l.includes("a note for people")) && logs.some((l) => l.includes("not json")));
  await assert.rejects(c.request("nope"), (e: EngineError) => e.code === -32601);
  await assert.rejects(c.request("x", { big: "y".repeat(1_000_001) }), (e: EngineError) => e.code === -32002);
  c.stop();
  await new Promise((r) => setTimeout(r, 100));
});

test("another major protocol version is refused", async () => {
  const { c } = client({ FAKE_PROTOCOL: "2.0" });
  await assert.rejects(c.start(), (e: EngineError) => e.code === -32003);
});

test("an engine that stops fails what was waiting", async () => {
  const { c } = client();
  try {
    await c.start();
    await assert.rejects(c.request("die"), /stopped/);
    await new Promise((r) => setTimeout(r, 50));
    await assert.rejects(c.request("project/info", {}, 2_000), /not running|stopped|took longer/);
  } finally {
    c.stop();
  }
});

test("a request that gets no answer times out", async () => {
  const { c } = client();
  try {
    await c.start();
    await assert.rejects(c.request("slow", {}, 100), /took longer/);
  } finally {
    c.stop();
  }
});

test("text never becomes markup, and nonces differ", () => {
  assert.equal(escapeHtml(`<img src=x onerror="a('b')">&`), "&lt;img src=x onerror=&quot;a(&#39;b&#39;)&quot;&gt;&amp;");
  assert.notEqual(nonce(), nonce());
  assert.equal(nonce().length, 32);
});

test("only known webview messages are read", () => {
  assert.deepEqual(readWebviewMessage({ type: "send", prompt: "hi" }), { type: "send", prompt: "hi" });
  assert.equal(readWebviewMessage({ type: "send", prompt: "   " }), undefined);
  assert.equal(readWebviewMessage({ type: "send", prompt: "x".repeat(50_001) }), undefined);
  assert.equal(readWebviewMessage({ type: "run", command: "rm -rf /" }), undefined);
  assert.deepEqual(readWebviewMessage({ type: "auto", on: false }), { type: "auto", on: false });
  assert.equal(readWebviewMessage("send"), undefined);
});

test("findings are on the right line, and trial rules only warn", () => {
  const found = findings([
    { rule_id: "no-todo", message: "No TODOs.", file: "app\\a.py", line: 3, why: "Track work in issues." },
    { rule_id: "use-clock", message: "Use clock.now().", file: "app/a.py", line: null, trial: true },
    { rule_id: "other", message: "x", file: "app/b.py", line: 1 },
  ], "app/a.py");
  assert.deepEqual(found.map((f) => [f.rule, f.line, f.severity]), [["no-todo", 2, "error"], ["use-clock", 0, "warning"]]);
  assert.equal(found[0].detail, "Why: Track work in issues.");
});

test("the command is found from the user's setting or the PATH", () => {
  const exists = (p: string) => p === path.join("/opt/bin", "tiffinai") || p === "C:\\Tools\\tiffin ai\\tiffinai.exe";
  assert.equal(findExecutable("", { PATH: ["/usr/bin", "/opt/bin"].join(path.delimiter) }, "linux", exists), path.join("/opt/bin", "tiffinai"));
  assert.equal(findExecutable("C:\\Tools\\tiffin ai\\tiffinai.exe", {}, "win32", exists), "C:\\Tools\\tiffin ai\\tiffinai.exe");
  assert.equal(findExecutable("/missing/tiffinai", {}, "linux", exists), undefined);
  assert.equal(findExecutable("", { PATH: "" }, "linux", exists), undefined);
});

test("only files in the project are checked, whatever the case of the drive", () => {
  assert.equal(inside("C:\\work\\shop", "c:\\Work\\shop\\app\\cart.py", "win32"), true);
  assert.equal(inside("C:\\work\\shop", "C:\\work\\shop-old\\app\\cart.py", "win32"), false); // a sibling, not inside
  assert.equal(inside("C:\\work\\shop", "C:\\work\\shop\\.git\\config", "win32"), false);
  assert.equal(inside("C:\\work\\shop", "D:\\work\\shop\\a.py", "win32"), false);
  assert.equal(inside("/home/me/shop", "/home/me/shop/app/cart.py", "linux"), true);
  assert.equal(inside("/home/me/shop", "/home/me/Shop/app/cart.py", "linux"), false); // case matters here
  assert.equal(inside("/home/me/shop", "/home/me/shop", "linux"), false);
});

test("a stopped engine is started again, but not over and over", () => {
  assert.equal(tooSoon(1_000, 5_000), true);
  assert.equal(tooSoon(1_000, 11_001), false);
});
