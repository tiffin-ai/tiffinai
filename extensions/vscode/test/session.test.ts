import assert from "node:assert/strict";
import { existsSync, readFileSync } from "node:fs";
import * as path from "node:path";
import { test } from "node:test";
import { CODES, EngineError } from "../src/engine/client";
import { TurnResult } from "../src/engine/protocol";
import { sessionHtml } from "../src/session/html";
import {
  appendEvent, asArgument, Conversation, Deps, Engine, fold, Item, lines, Part, readTool, resumable, sayDenied, sayError, sayPlan, sayTurn, splitBlocks, toolName, ToPage,
} from "../src/session/turns";
import { readSessionMessage } from "../src/shared/util";

const MEDIA = path.join(process.cwd(), "media", "webview");
const wait = (ms = 0) => new Promise((r) => setTimeout(r, ms));
const numbered = (n: number, word = "line") => Array.from({ length: n }, (_, i) => `${word} ${i + 1}`).join("\n");

// --- answers in parts ------------------------------------------------------------------------------------------------

test("an answer is split into its words and its code blocks", () => {
  assert.deepEqual(splitBlocks("Do this:\n\n```python\nx = 1\n\ny = 2\n```\n\nThen run it.\n"), [
    { type: "text", text: "Do this:" }, { type: "code", lang: "python", text: "x = 1\n\ny = 2" }, { type: "text", text: "Then run it." },
  ]);
  assert.deepEqual(splitBlocks("just words"), [{ type: "text", text: "just words" }]);
  assert.deepEqual(splitBlocks("  \n\n"), []);
  assert.deepEqual(splitBlocks("a\r\n```\r\nb\r\n```"), [{ type: "text", text: "a" }, { type: "code", lang: "", text: "b" }]);
});

test("a code block that is never closed runs to the end", () => {
  assert.deepEqual(splitBlocks("See:\n```ts\nconst a = 1;\n// more"), [{ type: "text", text: "See:" }, { type: "code", lang: "ts", text: "const a = 1;\n// more" }]);
  assert.deepEqual(splitBlocks("See:\n```ts\n"), [{ type: "text", text: "See:" }]);
});

test("fences in fences, in lists and of another kind", () => {
  assert.deepEqual(splitBlocks("````md\n```js\nx\n```\n````"), [{ type: "code", lang: "md", text: "```js\nx\n```" }]);
  assert.deepEqual(splitBlocks("~~~\n```\n~~~"), [{ type: "code", lang: "", text: "```" }]);
  assert.deepEqual(splitBlocks("1. First:\n   ```sh\n   npm test\n     --all\n   ```"), [{ type: "text", text: "1. First:" }, { type: "code", lang: "sh", text: "npm test\n  --all" }]);
  assert.deepEqual(splitBlocks("Use ```x``` here\n```x``` starts a line"), [{ type: "text", text: "Use ```x``` here\n```x``` starts a line" }]);
  assert.deepEqual(splitBlocks("```<img src=x>\n<b>\n```"), [{ type: "code", lang: "", text: "<b>" }]); // text, whatever it says
});

test("tools used one after the other share a line, with how often", () => {
  let parts: Part[] = [];
  for (const text of ["Looking.", "[Read]", "[Read]", "[mcp__github__get_issue]", "Found it.", "[Edit]"]) parts = appendEvent(parts, text);
  assert.deepEqual(parts, [
    { type: "text", text: "Looking." }, { type: "tools", tools: [{ name: "Read", times: 2 }, { name: "get_issue (github)", times: 1 }] },
    { type: "text", text: "Found it." }, { type: "tools", tools: [{ name: "Edit", times: 1 }] },
  ]);
  assert.equal(readTool("[see the file]"), undefined);
  assert.equal(readTool("[Read] the file"), undefined);
  assert.equal(readTool("[?]"), "a tool");
  assert.equal(toolName("Bash"), "Bash");
});

test("a long answer is folded, and nothing of it is lost", () => {
  assert.equal(fold(splitBlocks(numbered(60))), undefined);
  assert.equal(fold(splitBlocks(numbered(66))), undefined); // not for a few lines

  const long = fold(splitBlocks(numbered(200)));
  assert.equal(long?.before, 0);
  assert.equal(long?.after, 140);
  assert.equal(long?.lines, 200);
  assert.equal(lines(long?.shown ?? []) + (long?.after ?? 0), 200);

  // The closing words are what someone wants to read: the steps before them go first.
  const steps: Part[] = [...splitBlocks(numbered(90, "step")), { type: "tools", tools: [{ name: "Read", times: 1 }] }, ...splitBlocks("Done.\nAll tests pass.")];
  const worked = fold(steps);
  assert.deepEqual(worked?.shown, steps.slice(1));
  assert.equal(worked?.before, 90);
  assert.equal(worked?.after, 0);
});

test("a folded code block says that it is cut, and one endless line is cut too", () => {
  const code = fold(splitBlocks(`Here:\n\`\`\`py\n${numbered(300, "x =")}\n\`\`\`\nThat is all.`));
  const last = code?.shown[code.shown.length - 1];
  assert.ok(last?.type === "code" && last.cut);
  assert.equal(lines(code?.shown ?? []) + (code?.after ?? 0), code?.lines);
  const line = fold([{ type: "text", text: "word ".repeat(10_000) }]);
  assert.equal(line?.shown.length, 1);
  assert.ok(lines(line?.shown ?? []) === 1 && (line?.shown[0] as { text: string }).text.length < 7_000);
  assert.equal(line?.after, 1);
});

// --- what is said ----------------------------------------------------------------------------------------------------

const plan = (more = {}) => ({ tier: "standard", certainty: "high", risks: [], reasons: [], model: "claude-sonnet", effort: "medium", keepsSelection: false, notes: [], ...more });
const turn = (more: Partial<TurnResult> = {}): TurnResult => ({ observedModel: "claude-sonnet", requestedModel: "claude-sonnet", confirmed: true, spent: 0.0123, denied: [], error: "", sessionId: "", ...more });

test("before a request a model is recommended, never said to be used", () => {
  assert.equal(sayPlan(plan(), true, false), "This looks like an ordinary task. Recommended: claude-sonnet at medium effort.");
  assert.match(sayPlan(plan(), false, false), /would suit it, but is not asked for/);
  assert.match(sayPlan(plan({ keepsSelection: true, model: "", tier: "critical" }), true, false), /sensitive work\. No model is recommended/);
  assert.match(sayPlan(plan(), true, true), /routing is locked/);
  assert.match(sayPlan(plan({ tier: "unknown" }), true, false), /hard to tell/);
});

test("a model is said to have answered only when Claude Code confirmed it", () => {
  assert.equal(sayTurn(turn(), "medium"), "Asked for claude-sonnet at medium effort. Answered by claude-sonnet (confirmed by Claude Code). This conversation so far: about $0.012 at API prices, an estimate.");
  const other = sayTurn(turn({ observedModel: "claude-haiku", confirmed: false }), "");
  assert.match(other, /Claude Code reports claude-haiku instead\./);
  assert.doesNotMatch(other, /Answered by|confirmed/);
  assert.match(sayTurn(turn({ observedModel: "", confirmed: false }), ""), /Model not reported\./);
  assert.match(sayTurn(turn({ requestedModel: "", confirmed: false }), ""), /No model was asked for\. Claude Code reports claude-sonnet\./);
  assert.match(sayTurn(turn({ spent: 0 }), ""), /Cost not reported\./); // not "$0.00"
  assert.match(sayTurn(turn(), "", "claude-opus"), /not the recommended claude-opus/);
});

test("refusals and errors are explained in words", () => {
  assert.match(sayDenied(["Bash"]), /was refused the tool Bash: that needs your permission/);
  assert.match(sayDenied(["Bash", "Write", "mcp__github__create_issue"]), /the tools Bash, Write and create_issue \(github\)/);
  assert.match(sayError("error_max_turns", true), /limit of steps/);
  assert.match(sayError("success", true), /reported an error; what it said is above\. If it is not signed in/);
  assert.doesNotMatch(sayError("success", false), /above/);
  assert.equal(sayError("could not start claude: no such file.", false), "Claude Code did not finish: could not start claude: no such file.");
});

test("nothing from an answer or a request can be read as an option of a command", () => {
  assert.ok(resumable("0b9d3c1e-3a53-4c0e-9f7b-0f6f8f3f7d11"));
  for (const id of ["", "--dangerously-skip-permissions", "-x", "abc", "0b9d3c1e; rm -rf /", "a".repeat(65)]) assert.ok(!resumable(id), id);
  assert.equal(asArgument("- fix this\n- and that"), " - fix this\n- and that");
  assert.equal(asArgument("fix this"), "fix this");
});

// --- the page ----------------------------------------------------------------------------------------------------------

test("the page has a strict policy, a nonce on every script and nothing remote", () => {
  const html = sessionHtml("vscode-resource:", (name) => `vscode-resource:/media/${name}`, "N0NCE");
  const policy = /Content-Security-Policy" content="([^"]+)"/.exec(html)?.[1] ?? "";
  assert.match(policy, /default-src 'none'/);
  assert.match(policy, /script-src 'nonce-N0NCE';/);
  assert.match(policy, /form-action 'none'/);
  assert.doesNotMatch(policy, /unsafe|\*|https?:/);
  const scripts = html.match(/<script[^>]*>/g) ?? [];
  assert.equal(scripts.length, 2);
  for (const script of scripts) assert.match(script, /nonce="N0NCE" src="vscode-resource:/);
  assert.doesNotMatch(html, /<style|style="|\son\w+="|https?:\/\/|<iframe|<form/);
  assert.notEqual(sessionHtml("x", (n) => n), sessionHtml("x", (n) => n)); // a new nonce each time
  assert.match(sessionHtml("x", () => `a"><script>`), /a&quot;&gt;&lt;script&gt;/);
});

test("the page's script finds what it needs, and never builds markup from text", () => {
  const html = sessionHtml("x", (name) => name);
  for (const [, name] of html.matchAll(/(?:src|href)="([\w.]+)"/g)) assert.ok(existsSync(path.join(MEDIA, name)), name);
  const script = readFileSync(path.join(MEDIA, "session.js"), "utf8");
  for (const [, id] of script.matchAll(/\bget\("([\w-]+)"\)/g)) assert.ok(html.includes(`id="${id}"`), id);
  assert.doesNotMatch(script, /innerHTML|outerHTML|insertAdjacentHTML|document\.write|\beval\b|setState/);
  // The conversation is not read out while it is written: the end of an answer is announced instead.
  assert.match(html, /role="log" aria-live="off"/);
  assert.match(html, /<label id="for" for="prompt">/);
});

test("only known messages from the page are taken", () => {
  assert.deepEqual(readSessionMessage({ type: "send", prompt: "hi", override: "yes" }), { type: "send", prompt: "hi", override: false });
  assert.deepEqual(readSessionMessage({ type: "send", prompt: "hi", override: true }), { type: "send", prompt: "hi", override: true });
  assert.deepEqual(readSessionMessage({ type: "escalate", override: "yes" }), { type: "escalate", override: false });
  for (const type of ["ready", "stop", "new", "terminal"]) assert.deepEqual(readSessionMessage({ type, command: "x" }), { type });
  assert.deepEqual(readSessionMessage({ type: "auto", on: false }), { type: "auto", on: false });
  assert.deepEqual(readSessionMessage({ type: "copy", text: "a" }), { type: "copy", text: "a" });
  for (const bad of [null, "send", [], {}, { type: "send" }, { type: "send", prompt: "  " }, { type: "send", prompt: "x".repeat(50_001) }, { type: "auto", on: 1 }, { type: "copy" }, { type: "run", command: "rm" }]) {
    assert.equal(readSessionMessage(bad), undefined);
  }
});

// --- a conversation ----------------------------------------------------------------------------------------------------

type Call = { id: number; method: string; params: Record<string, unknown>; answer: (result: unknown) => void; fail: (code: number, message: string) => void };

/** An engine that answers when the test says so. Sessions and recommendations are answered at once. */
class FakeEngine implements Engine {
  nextId = 1;
  calls: Call[] = [];
  cancelled: number[] = [];
  killed = false;
  automatic = true;
  constructor(private key = "s1") {}

  request(method: string, params: Record<string, unknown> = {}): Promise<unknown> {
    const id = this.nextId++;
    return new Promise((resolve, reject) => {
      this.calls.push({ id, method, params, answer: resolve, fail: (code, message) => reject(new EngineError(code, message)) });
      if (method === "session/start") resolve({ session: this.key, automatic: this.automatic });
      if (method === "session/close") resolve({ resume: null });
    });
  }

  cancel(id: number): void {
    this.cancelled.push(id);
  }

  kill(error?: EngineError): void {
    this.killed = true;
    this.last.fail(error?.code ?? CODES.stopped, error?.message ?? "stopped");
  }

  get last(): Call {
    return this.calls[this.calls.length - 1];
  }

  methods(): string[] {
    return this.calls.map((c) => c.method);
  }
}

function talk(more: Partial<Deps> = {}) {
  const posted: ToPage[] = [];
  const at = { engine: new FakeEngine() };
  const conversation: Conversation = new Conversation({
    place: 1, engine: async () => at.engine, claude: () => true, name: () => "", post: (m) => posted.push(structuredClone(m)), log: () => undefined,
    route: async () => ({ complexity: { tier: "simple" }, recommended: { model: "claude-haiku", effort: "low", keeps_selection: false } }),
    patience: { again: 15, end: 40 }, ...more,
  });
  const items = () => (conversation.state() as { items: Item[] }).items;
  const notes = () => items().filter((i) => i.kind === "note");
  const drafts = () => posted.filter((m) => m.type === "draft").map((m) => m.text);
  const says = () => posted.filter((m) => m.type === "say").map((m) => m.text);
  return { conversation, posted, at, items, notes, drafts, says };
}

const ANSWER = { observed_model: "claude-haiku", requested_model: "claude-haiku", requested_effort: "low", model_confirmed: true, spent: 0.01, denied: [], error: "", session_id: "0b9d3c1e-3a53-4c0e-9f7b-0f6f8f3f7d11", text: "All good." };

test("a request: recommended first, words as they come, then who answered", async () => {
  const t = talk();
  const sent = t.conversation.send("- fix it");
  await wait();
  const { last } = t.at.engine;
  assert.equal(last.method, "session/send");
  assert.deepEqual(last.params, { session: "s1", prompt: " - fix it" });
  assert.ok(t.conversation.busy && t.conversation.bar().elapsed !== null);
  t.conversation.event({ session: "s1", request: last.id, text: "Looking." });
  t.conversation.event({ session: "other", request: last.id, text: "not ours" });
  t.conversation.event({ session: "s1", request: 99, text: "of a request that was stopped" });
  t.conversation.event({ session: "s1", request: last.id, text: "[Read]" });
  t.conversation.event({ session: "s1", request: last.id, text: "All good." });
  last.answer(ANSWER);
  await sent;
  const [you, before, agent, after] = t.items();
  assert.ok(you.kind === "you" && you.text === "- fix it");
  assert.ok(before.kind === "note" && /Recommended: claude-haiku at low effort/.test(before.text));
  assert.ok(agent.kind === "agent" && agent.done && agent.text === "Looking.\n\nAll good." && agent.parts.length === 3);
  assert.ok(after.kind === "note" && /Answered by claude-haiku \(confirmed by Claude Code\)/.test(after.text));
  assert.equal(t.items().length, 4);
  assert.equal(t.conversation.resumeId, ANSWER.session_id);
  assert.equal(t.conversation.bar().elapsed, null);
  assert.ok(t.conversation.bar().retry);
  assert.deepEqual(t.drafts(), []);
  assert.deepEqual(t.says(), ["Claude Code answered: 3 lines."]); // once, when it is done

  void t.conversation.send("and this");
  await wait();
  assert.equal(t.at.engine.methods().filter((m) => m === "session/start").length, 1); // the same conversation goes on
  t.conversation.dispose();
});

test("an answer that did not stream is shown, and silence is not a success", async () => {
  const t = talk();
  const first = t.conversation.send("one");
  await wait();
  t.at.engine.last.answer(ANSWER);
  await first;
  assert.ok(t.items().some((i) => i.kind === "agent" && i.text === "All good."));
  const second = t.conversation.send("two");
  await wait();
  t.at.engine.last.answer({ ...ANSWER, text: "", observed_model: null, model_confirmed: false });
  await second;
  assert.ok(t.notes().some((n) => n.kind === "note" && n.tone === "warning" && /without an answer/.test(n.text) && n.action === "terminal"));
  assert.deepEqual(t.drafts(), ["two"]);
  const third = t.conversation.send("three");
  await wait();
  await t.conversation.send("four"); // while it works: kept, not lost
  assert.deepEqual(t.drafts(), ["two", "four"]);
  const said = t.notes().length;
  t.at.engine.last.answer({ ...ANSWER, text: "", observed_model: null, requested_model: null, model_confirmed: false, spent: 0, session_id: null });
  await third;
  assert.equal(t.notes().length, said + 1); // only that nothing came: no model, no cost
});

test("refused tools and errors are explained, with a way on", async () => {
  const t = talk();
  const sent = t.conversation.send("delete it");
  await wait();
  t.at.engine.last.answer({ ...ANSWER, denied: ["Bash", "Bash"], error: "error_during_execution" });
  await sent;
  const notes = t.notes().map((n) => (n.kind === "note" ? [n.tone, n.action] : []));
  assert.deepEqual(notes.slice(-2), [["warning", "terminal"], ["problem", "terminal"]]);
  assert.deepEqual(t.drafts(), ["delete it"]);
});

test("over the budget nothing is sent until someone says so", async () => {
  const t = talk();
  const sent = t.conversation.send("go");
  await wait();
  t.at.engine.last.fail(CODES.overBudget, "Sessions have cost $5.10 today, your budget is $5.00. Send again with override to go on.");
  await sent;
  const note = t.notes().at(-1);
  assert.ok(note?.kind === "note" && note.action === "override" && note.prompt === "go" && /Nothing was sent/.test(note.text) && !/override/.test(note.text));
  assert.deepEqual(t.drafts(), ["go"]);
  const again = t.conversation.send("go", true);
  await wait();
  assert.equal(t.at.engine.last.params.override, true);
  assert.ok(!t.notes().some((n) => n.kind === "note" && n.action === "override"), "the offer is not there to be taken twice");
  t.at.engine.last.answer(ANSWER);
  await again;
  assert.equal(t.items().filter((i) => i.kind === "you").length, 1);
  const stronger = t.conversation.escalate();
  await wait();
  t.at.engine.last.fail(CODES.overBudget, "Sessions have cost $5.10 today, your budget is $5.00. Send again with override to go on.");
  await stronger;
  const offer = t.notes().at(-1);
  assert.ok(offer?.kind === "note" && offer.action === "stronger" && /Try Anyway/.test(offer.text) && !/override/.test(offer.text));
  const anyway = t.conversation.escalate(true);
  await wait();
  assert.deepEqual([t.at.engine.last.method, t.at.engine.last.params.override], ["session/escalate", true]);
  t.at.engine.last.answer(ANSWER);
  await anyway;
});

test("a session the engine no longer has is started again, and that is said", async () => {
  const t = talk();
  const first = t.conversation.send("one");
  await wait();
  t.at.engine.last.answer(ANSWER);
  await first;
  const second = t.conversation.send("two");
  await wait();
  t.at.engine.last.fail(-32005, "No such session.");
  await wait();
  assert.deepEqual(t.at.engine.methods().slice(-2), ["session/start", "session/send"]);
  t.at.engine.last.answer(ANSWER);
  await second;
  assert.equal(t.notes().filter((n) => n.kind === "note" && /does not know what was said before/.test(n.text)).length, 1);

  t.at.engine = new FakeEngine("s2"); // the engine was started again
  const third = t.conversation.send("three");
  await wait();
  assert.equal(t.at.engine.last.params.session, "s2");
  t.at.engine.last.answer(ANSWER);
  await third;
  assert.equal(t.notes().filter((n) => n.kind === "note" && /does not know what was said before/.test(n.text)).length, 2);
});

test("an engine that stops is said, and the request can be sent again", async () => {
  const t = talk();
  const sent = t.conversation.send("long work");
  await wait();
  t.conversation.event({ session: "s1", request: t.at.engine.last.id, text: "Half of" });
  t.at.engine.last.fail(CODES.stopped, "The Tiffin AI engine stopped (exit 1).");
  await sent;
  assert.match((t.notes().at(-1) as { text: string }).text, /engine stopped, so this request was not finished/);
  assert.ok(t.items().some((i) => i.kind === "agent" && i.done && i.text === "Half of"));
  assert.deepEqual(t.drafts(), ["long work"]);
  assert.ok(!t.conversation.busy && !t.conversation.bar().retry);

  const none = talk({ engine: () => Promise.reject(new EngineError(CODES.stopped, "The tiffinai command was not found.")) });
  await none.conversation.send("x");
  assert.equal((none.notes().at(-1) as { text: string }).text, "Nothing was sent: The tiffinai command was not found.");
});

test("Stop cancels the running request by its id", async () => {
  const t = talk();
  const sent = t.conversation.send("go");
  await wait();
  const { id } = t.at.engine.last;
  t.conversation.stop();
  t.conversation.stop();
  assert.deepEqual(t.at.engine.cancelled, [id]);
  assert.ok(t.conversation.bar().stopping);
  t.at.engine.last.fail(CODES.cancelled, "Cancelled.");
  await sent;
  await wait(60);
  assert.ok(!t.at.engine.killed);
  assert.match((t.notes().at(-1) as { text: string }).text, /^Stopped\. What Claude Code already changed/);
  assert.deepEqual(t.drafts(), ["go"]);
});

test("a request that does not stop is ended with its engine", async () => {
  const t = talk();
  const sent = t.conversation.send("go");
  await wait();
  t.conversation.stop();
  await sent;
  assert.equal(t.at.engine.cancelled.length, 2);
  assert.ok(t.at.engine.killed);
  assert.match((t.notes().at(-1) as { text: string }).text, /ended with its engine, and the next request starts a new conversation/);
});

test("Stop before anything was sent sends nothing", async () => {
  let go: (value: unknown) => void = () => undefined;
  const t = talk({ route: () => new Promise((resolve) => { go = resolve; }) });
  const sent = t.conversation.send("go");
  await wait();
  t.conversation.stop();
  go({});
  await sent;
  assert.ok(!t.at.engine.methods().includes("session/send"));
  assert.match((t.notes().at(-1) as { text: string }).text, /before anything was sent/);
});

test("without Claude Code, or with too long a request, nothing is sent and nothing is lost", async () => {
  const none = talk({ claude: () => false });
  await none.conversation.send("hello");
  assert.deepEqual(none.at.engine.calls, []);
  assert.deepEqual(none.drafts(), ["hello"]);
  assert.equal(none.conversation.bar().claude, false);
  const long = talk({ limit: 10 });
  await long.conversation.send("x".repeat(11));
  assert.deepEqual(long.at.engine.calls, []);
  assert.match((long.notes()[0] as { text: string }).text, /can have 10 characters here, and this has 11/);
});

test("without a recommendation the request still goes on", async () => {
  const t = talk({ route: () => Promise.reject(new Error("no index")) });
  const sent = t.conversation.send("go");
  await wait();
  assert.equal(t.at.engine.last.method, "session/send");
  t.at.engine.last.answer(ANSWER);
  await sent;
  assert.ok(!t.notes().some((n) => n.kind === "note" && /Recommended/.test(n.text)));
});

test("trying again on a stronger model, until the limits say no", async () => {
  const t = talk();
  await t.conversation.escalate(); // nothing to try again yet
  assert.deepEqual(t.at.engine.calls, []);
  const first = t.conversation.send("hard");
  await wait();
  t.at.engine.last.answer(ANSWER);
  await first;
  const again = t.conversation.escalate();
  await wait();
  assert.equal(t.at.engine.last.method, "session/escalate");
  t.at.engine.last.fail(-32602, "Nothing to escalate: already tried once, or above your ceiling.");
  await again;
  assert.ok(!t.conversation.bar().retry);
  assert.deepEqual(t.drafts(), []);
});

test("changing who chooses the model starts a new conversation, and says so", async () => {
  const t = talk();
  t.conversation.setAuto(false);
  assert.deepEqual(t.notes(), []); // nothing was said yet
  const sent = t.conversation.send("one");
  await wait();
  assert.deepEqual(t.at.engine.calls[0].params, { auto: false });
  t.conversation.setAuto(true); // not while it works
  assert.equal(t.conversation.automatic, false);
  t.at.engine.last.answer(ANSWER);
  await sent;
  t.conversation.setAuto(true);
  assert.equal(t.at.engine.last.method, "session/close");
  assert.match((t.notes().at(-1) as { text: string }).text, /starts a new conversation/);
});

test("locked routing is said, not hidden", async () => {
  const t = talk();
  t.at.engine.automatic = false;
  void t.conversation.send("one");
  await wait();
  assert.match((t.notes()[0] as { text: string }).text, /routing is locked/);
  t.conversation.dispose();
});

test("a conversation that was closed ends its request and shows nothing more", async () => {
  const t = talk();
  const sent = t.conversation.send("one");
  await wait();
  const before = t.posted.length;
  t.conversation.dispose();
  await sent;
  assert.ok(t.at.engine.killed);
  assert.equal(t.posted.length, before);
});
