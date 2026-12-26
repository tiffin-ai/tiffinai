// The agent session without VS Code: what the engine and Claude Code said, turned into what the view shows, and one
// project's conversation with its requests, stops and errors. Everything here is text; the page draws it as text.

import { CODES, EngineError } from "../engine/client";
import { readRoute, readTurn, RoutePlan, TurnResult } from "../engine/protocol";
import { count, short } from "../shared/util";

/** The engine's answers that `CODES` has no name for: a session it doesn't have, and a request that makes no sense. */
const GONE = -32005;
const REFUSED = -32602;

export const CLAUDE_CODE = "https://claude.com/claude-code";
/** A request is an argument of the `claude` command, and Windows allows about 32,000 characters for all of them. */
export const LONGEST = { win32: 30_000, other: 50_000 } as const;
const MAX_KEPT = 400_000; // characters kept of one answer
const MAX_ITEMS = 300; // and of a conversation: older ones are dropped from the view
const MAX_LINES = 60; // an answer longer than this is folded
const WIDTH = 100; // characters in a row of text, about: one long paragraph is many rows

// --- an answer in parts --------------------------------------------------------------------------------------------

export type Part =
  | { type: "text"; text: string }
  | { type: "code"; lang: string; text: string; cut?: boolean } // cut: only its first lines
  | { type: "tools"; tools: { name: string; times: number }[] };

/** An answer's words and its code blocks. A block that was never closed runs to the end, as Markdown has it. */
export function splitBlocks(text: string): Part[] {
  const parts: Part[] = [];
  let words: string[] = [];
  let code: { fence: string; indent: number; lang: string; lines: string[] } | undefined;
  const flush = () => {
    while (words.length && !words[0].trim()) words.shift();
    const said = words.join("\n").trimEnd();
    if (said) parts.push({ type: "text", text: said });
    words = [];
  };
  for (const line of text.replace(/\r\n?/g, "\n").split("\n")) {
    const bare = line.trimStart();
    const fence = /^(`{3,}|~{3,})/.exec(bare)?.[1];
    if (code) {
      if (fence && fence[0] === code.fence[0] && fence.length >= code.fence.length && bare.trimEnd() === fence) {
        parts.push({ type: "code", lang: code.lang, text: code.lines.join("\n") });
        code = undefined;
      } else code.lines.push(line.slice(Math.min(code.indent, line.length - bare.length)));
    } else if (fence && !(fence[0] === "`" && bare.slice(fence.length).includes("`"))) {
      flush();
      code = { fence, indent: line.length - bare.length, lang: /^[\w+#.-]{1,30}/.exec(bare.slice(fence.length).trim())?.[0] ?? "", lines: [] };
    } else words.push(line);
  }
  if (code?.lines.some((line) => line.trim())) parts.push({ type: "code", lang: code.lang, text: code.lines.join("\n") });
  flush();
  return parts;
}

/** The engine sends the use of a tool as "[Read]", in an event of its own. */
export function readTool(text: string): string | undefined {
  const name = /^\[([A-Za-z_][\w.:-]{0,120}|\?)\]$/.exec(text)?.[1];
  return name === "?" ? "a tool" : name && toolName(name);
}

/** "mcp__github__get_issue" as "get_issue (github)"; Claude Code's own tools as they are. */
export function toolName(name: string): string {
  const mcp = /^mcp__(.+?)__(.+)$/.exec(name);
  return short(mcp ? `${mcp[2]} (${mcp[1]})` : name, 60);
}

/** An answer with one more event in it. Tools used one after the other share a line. */
export function appendEvent(parts: Part[], text: string): Part[] {
  const tool = readTool(text);
  if (!tool) return [...parts, ...splitBlocks(text)];
  const last = parts[parts.length - 1];
  if (last?.type !== "tools") return [...parts, { type: "tools", tools: [{ name: tool, times: 1 }] }];
  const known = last.tools.some((t) => t.name === tool);
  const tools = known ? last.tools.map((t) => (t.name === tool ? { ...t, times: t.times + 1 } : t)) : [...last.tools, { name: tool, times: 1 }];
  return [...parts.slice(0, -1), { type: "tools", tools }];
}

const lineCount = (text: string) => text.split("\n").length;
const rowsOf = (line: string, wraps: boolean) => (wraps ? Math.max(1, Math.ceil(line.length / WIDTH)) : 1);
const rows = (part: Part): number =>
  part.type === "tools" ? 1 : part.text.split("\n").reduce((n, line) => n + rowsOf(line, part.type === "text"), 0);

export const lines = (parts: Part[]): number => parts.reduce((n, p) => n + (p.type === "tools" ? 1 : lineCount(p.text)), 0);

/** What is shown of a long answer until someone asks for all of it: its closing words, with what fits before them. */
export interface Fold {
  shown: Part[];
  before: number; // lines hidden above
  after: number; // and below
  lines: number; // in all
}

export function fold(parts: Part[], max = MAX_LINES): Fold | undefined {
  const total = parts.reduce((n, p) => n + rows(p), 0);
  if (total <= max + 8) return undefined; // folding a few lines away helps nobody
  let start = parts.length;
  while (start > 0 && parts[start - 1].type === "tools") start--;
  while (start > 0 && parts[start - 1].type !== "tools") start--;
  let used = parts.slice(start).reduce((n, p) => n + rows(p), 0);
  while (start > 0 && used + rows(parts[start - 1]) <= max) used += rows(parts[--start]);
  const { shown, after } = head(parts.slice(start), max);
  return { shown, before: lines(parts.slice(0, start)), after, lines: lines(parts) };
}

/** The first ``max`` rows of these parts, and how many lines are left. */
function head(parts: Part[], max: number): { shown: Part[]; after: number } {
  const shown: Part[] = [];
  let room = max;
  for (const [i, part] of parts.entries()) {
    if (rows(part) <= room) {
      shown.push(part);
      room -= rows(part);
      continue;
    }
    const rest = lines(parts.slice(i));
    if (part.type === "tools" || room < 1) return { shown, after: rest };
    const all = part.text.split("\n"), keep: string[] = [];
    for (const line of all) {
      room -= rowsOf(line, part.type === "text");
      if (room < 0) break;
      keep.push(line);
    }
    // One line longer than all the room there is: its start, so that something is shown.
    const text = keep.length || shown.length ? keep.join("\n") : `${all[0].slice(0, max * WIDTH)}…`;
    if (text) shown.push(part.type === "code" ? { ...part, text, cut: true } : { ...part, text });
    return { shown, after: rest - keep.length };
  }
  return { shown, after: 0 };
}

// --- what is said about a request ----------------------------------------------------------------------------------

const SIZES: Record<string, string> = { trivial: "a very small task", simple: "a small task", standard: "an ordinary task", complex: "a complex task", critical: "sensitive work" };

/** Before a request: what is recommended for it. Never that a model was used: only Claude Code can say that. */
export function sayPlan(plan: RoutePlan, auto: boolean, locked: boolean): string {
  const looks = SIZES[plan.tier] ? `This looks like ${SIZES[plan.tier]}.` : "It is hard to tell how big this task is.";
  if (locked) return `${looks} Your routing is locked, so the model stays as it is.`;
  if (plan.keepsSelection || !plan.model) return `${looks} No model is recommended for it: the model stays as it is.`;
  const model = `${plan.model}${plan.effort ? ` at ${plan.effort} effort` : ""}`;
  return auto ? `${looks} Recommended: ${model}.` : `${looks} ${model} would suit it, but is not asked for: choosing the model is off.`;
}

/** After it: what was asked for, what Claude Code said it used, and the cost so far. */
export function sayTurn(turn: TurnResult, effort: string, recommended = ""): string {
  const said = [turn.requestedModel ? `Asked for ${turn.requestedModel}${effort ? ` at ${effort} effort` : ""}.` : "No model was asked for."];
  if (recommended && turn.requestedModel && turn.requestedModel !== recommended) said.push(`That is not the recommended ${recommended}: changing the model in a conversation can cost more than it saves.`);
  if (!turn.observedModel) said.push("Model not reported.");
  else if (turn.confirmed) said.push(`Answered by ${turn.observedModel} (confirmed by Claude Code).`);
  else said.push(`Claude Code reports ${turn.observedModel}${turn.requestedModel ? " instead" : ""}.`);
  said.push(turn.spent > 0 ? `This conversation so far: about $${turn.spent.toFixed(turn.spent < 1 ? 3 : 2)} at API prices, an estimate.` : "Cost not reported.");
  return said.join(" ");
}

export function sayDenied(denied: string[]): string {
  const names = denied.map(toolName);
  const list = names.length < 2 ? `the tool ${names[0]}` : `the tools ${names.slice(0, -1).join(", ")} and ${names[names.length - 1]}`;
  return `Claude Code was refused ${list}: that needs your permission, and this view can't ask for it in the middle of a request. Open Claude Code in a terminal to go on with this conversation and answer its questions there.`;
}

/** Claude Code's own names for how a request went wrong, in words. ``spoke``: it also said something. */
export function sayError(error: string, spoke: boolean): string {
  if (error === "error_max_turns") return "Claude Code stopped before it was done: it reached its limit of steps for one request.";
  if (error === "error_during_execution") return "Claude Code stopped because of an error while it worked.";
  if (error === "error" || error === "success") return `Claude Code reported an error${spoke ? "; what it said is above" : ""}. If it is not signed in, start it once in a terminal and sign in there.`;
  return `Claude Code did not finish: ${short(error, 400).replace(/\.$/, "")}.`;
}

/** What `session/send` answers beyond what `readTurn` reads: the answer's own text, and the effort asked for. */
export function readMore(raw: unknown): { answer: string; effort: string } {
  const t = raw && typeof raw === "object" ? (raw as Record<string, unknown>) : {};
  return { answer: typeof t.text === "string" ? t.text : "", effort: typeof t.requested_effort === "string" ? t.requested_effort : "" };
}

/** A conversation id that may be given to `claude --resume`: never something that reads as an option. */
export function resumable(id: string): boolean {
  return /^[0-9A-Za-z][0-9A-Za-z-]{7,63}$/.test(id);
}

/** Text as an argument of a command: a request that starts with a dash, such as a list, is not an option. */
export function asArgument(text: string): string {
  return text.startsWith("-") ? ` ${text}` : text;
}

// --- the conversation ----------------------------------------------------------------------------------------------

/** What a note offers to do. "override" sends its `prompt` again, over the budget, and "stronger" tries the last request on
 * a stronger model, over the budget. */
export type NoteAction = "terminal" | "override" | "stronger";
export type Tone = "neutral" | "info" | "warning" | "problem";

export type Item =
  | { id: number; kind: "you"; text: string }
  | { id: number; kind: "agent"; parts: Part[]; done: boolean; text: string; fold?: Fold; truncated: boolean } // text: to copy, once done
  | { id: number; kind: "note"; tone: Tone; text: string; action?: NoteAction; prompt?: string };
type Answer = Extract<Item, { kind: "agent" }>;
type Fresh<T> = T extends { id: number } ? Omit<T, "id"> : never;

/** What the controls below the conversation show. */
export interface Bar {
  project: string; // its name, when several are open
  auto: boolean;
  elapsed: number | null; // ms, while a request runs
  stopping: boolean;
  retry: boolean; // the last request can be tried on a stronger model
  claude: boolean; // Claude Code was found on this computer
  limit: number; // characters in a request
}

export type ToPage =
  | { type: "state"; place: number; conversation: number; items: Item[]; dropped: boolean; bar: Bar }
  | { type: "items"; items: Item[] } // new, or changed: known by id
  | { type: "bar"; bar: Bar }
  | { type: "draft"; text: string } // a request that was not answered, to send again
  | { type: "say"; text: string }; // for screen readers

/** What a conversation needs of `EngineClient`. */
export interface Engine {
  readonly nextId: number;
  request(method: string, params?: Record<string, unknown>, timeoutMs?: number): Promise<unknown>;
  cancel(id: number): void;
  kill(error?: EngineError): void;
}

export interface Deps {
  /** Which project this is, for the page: what someone is typing stays with its project. */
  place: number;
  engine: () => Promise<Engine>;
  /** The raw answer of `route/recommend` for a task. */
  route: (task: string) => Promise<unknown>;
  /** Whether the `claude` command is there. */
  claude: () => boolean;
  /** The project's name when several are open, else "". */
  name: () => string;
  post: (message: ToPage) => void;
  log: (line: string) => void;
  limit?: number;
  now?: () => number;
  /** How long to wait after Stop before asking once more, and before ending the engine. */
  patience?: { again: number; end: number };
}

const stopped = () => new EngineError(CODES.cancelled, "Stopped.");
const KEPT = "What Claude Code already changed in your files stays.";
let conversations = 0;

/** One project's conversation with Claude Code. The engine runs it; this keeps what is shown, only in memory. */
export class Conversation {
  readonly number = ++conversations;
  private items: Item[] = [];
  private ids = 0;
  private dropped = false;
  private session?: { key: string; engine: Engine };
  private since?: number;
  private running?: { engine: Engine; id: number };
  private sent = false; // whether the engine was given this request
  private spoke = false; // whether Claude Code was asked anything in this session
  private stopping = false;
  private ended = false; // Stop had to end the engine
  private timers: NodeJS.Timeout[] = [];
  private answer?: Answer;
  private words: string[] = []; // the answer as it was written, to copy
  private size = 0;
  private lastPrompt = "";
  private locked = false;
  private disposed = false;
  private retry = false;
  private found = true;
  /** Claude Code's own id of the conversation, to go on with it in a terminal. "" until it said one. */
  resumeId = "";

  /** ``auto``: each request gets the model it needs, within the user's limits. */
  constructor(private deps: Deps, private auto = true) {}

  get automatic(): boolean {
    return this.auto;
  }

  private post(message: ToPage): void {
    if (!this.disposed) this.deps.post(message);
  }

  get busy(): boolean {
    return this.since !== undefined;
  }

  get limit(): number {
    return this.deps.limit ?? LONGEST.other;
  }

  private now(): number {
    return (this.deps.now ?? Date.now)();
  }

  bar(): Bar {
    return {
      project: this.deps.name(), auto: this.auto, elapsed: this.since === undefined ? null : this.now() - this.since,
      stopping: this.stopping, retry: this.retry && !!this.session, claude: this.found, limit: this.limit,
    };
  }

  /** Everything, for a page that was just built or was hidden. Looks for Claude Code again. */
  state(): ToPage {
    this.found = this.deps.claude();
    return { type: "state", place: this.deps.place, conversation: this.number, items: this.items, dropped: this.dropped, bar: this.bar() };
  }

  private showBar(): void {
    this.post({ type: "bar", bar: this.bar() });
  }

  private add(item: Fresh<Item>): Item {
    const added = { ...item, id: ++this.ids } as Item;
    this.items.push(added);
    if (this.items.length > MAX_ITEMS) {
      this.items = this.items.slice(-MAX_ITEMS);
      this.dropped = true;
      this.post(this.state());
    } else this.post({ type: "items", items: [added] });
    return added;
  }

  /** An offer to go over the budget was taken, or another request came: it is not there to be taken twice. */
  private withdraw(): void {
    const old = this.items.filter((i): i is Item & { kind: "note" } => i.kind === "note" && (i.action === "override" || i.action === "stronger"));
    for (const item of old) delete item.action;
    if (old.length) this.post({ type: "items", items: old });
  }

  private note(tone: Tone, text: string, action?: NoteAction, prompt?: string): void {
    this.add({ kind: "note", tone, text, ...(action ? { action } : {}), ...(prompt ? { prompt } : {}) });
  }

  /** The engine's `session/event`: the agent's words and tools, as they come. */
  event(params: Record<string, unknown>): void {
    const { session, request, text } = params;
    if (!this.running || !this.session || session !== this.session.key || typeof text !== "string" || !text) return;
    if (typeof request === "number" && request !== this.running.id) return; // of a request that was stopped
    this.append(text);
  }

  private append(text: string): void {
    this.answer ??= this.add({ kind: "agent", parts: [], done: false, text: "", truncated: false }) as Answer;
    const kept = text.slice(0, MAX_KEPT - this.size);
    if (kept.length < text.length) this.answer.truncated = true;
    this.size += kept.length;
    this.answer.parts = appendEvent(this.answer.parts, kept);
    this.answer.fold = fold(this.answer.parts);
    if (!readTool(kept) && kept.trim()) this.words.push(kept.trim());
    this.post({ type: "items", items: [this.answer] });
  }

  /** Ask Claude Code. ``override``: go on although the budget is used up, for this one request. */
  async send(prompt: string, override = false): Promise<void> {
    if (this.busy) return this.post({ type: "draft", text: prompt });
    this.found = this.deps.claude();
    if (!this.found) return this.refuse(prompt, "Nothing was sent: Claude Code was not found on this computer. This view needs it, installed and signed in. If you just installed it, restart VS Code.");
    if (prompt.length > this.limit) return this.refuse(prompt, `Nothing was sent: a request can have ${this.limit.toLocaleString("en-US")} characters here, and this has ${prompt.length.toLocaleString("en-US")}. Put the long part in a file and name the file.`);
    this.withdraw();
    await this.work(prompt, async () => {
      if (!override) this.add({ kind: "you", text: prompt });
      await this.open();
      const plan = await this.plan(prompt);
      const params = { prompt: asArgument(prompt), ...(override ? { override: true } : {}) };
      this.lastPrompt = prompt;
      let raw: unknown;
      try {
        raw = await this.ask("session/send", params);
      } catch (error) {
        if ((error as EngineError).code !== GONE) throw error;
        this.sent = false; // nothing ran, so the same request can start a new one
        this.forget();
        await this.open();
        raw = await this.ask("session/send", params);
      }
      this.finished(raw, this.auto && plan ? plan.model : "");
    });
  }

  /** The last request once more, on the next stronger model that your limits allow. ``override``: also over the budget. */
  async escalate(override = false): Promise<void> {
    if (this.busy || !this.session || !this.retry) return;
    this.withdraw();
    await this.work(undefined, async () => {
      if ((await this.deps.engine()) !== this.session?.engine) throw new EngineError(GONE, "The session is gone.");
      this.note("neutral", "Trying the last request again on a stronger model, within your limits.");
      this.finished(await this.ask("session/escalate", override ? { override: true } : {}), "");
    });
  }

  private refuse(prompt: string, why: string): void {
    this.note("problem", why);
    this.post(this.state());
    this.post({ type: "say", text: why });
    this.post({ type: "draft", text: prompt });
  }

  private async work(prompt: string | undefined, run: () => Promise<void>): Promise<void> {
    this.since = this.now();
    this.stopping = this.sent = this.ended = false;
    this.showBar();
    try {
      await run();
    } catch (error) {
      this.close();
      this.failed(error as EngineError, prompt);
    } finally {
      this.settle();
      this.since = undefined;
      this.stopping = false;
      this.showBar();
    }
  }

  /** A session of the engine that runs now. The one before may have ended with its engine. */
  private async open(): Promise<void> {
    const engine = await this.deps.engine();
    if (this.session && this.session.engine !== engine) this.forget();
    if (this.session) return;
    const started = await engine.request("session/start", { auto: this.auto });
    const { session, automatic } = (started ?? {}) as Record<string, unknown>;
    if (typeof session !== "string" || !session) throw new EngineError(CODES.malformed, "The engine did not start a session.");
    this.session = { key: session, engine };
    this.spoke = false;
    this.locked = this.auto && automatic === false;
    this.retry = false;
    this.resumeId = "";
  }

  /** The engine no longer has this conversation. Said once, where the new one starts. */
  private forget(): void {
    this.session = undefined;
    this.retry = false;
    if (this.spoke) this.note("info", "The conversation above has ended with its engine, so this starts a new one: Claude Code does not know what was said before.");
  }

  /** What is recommended for a request. Without an answer the request goes on: the engine chooses for itself. */
  private async plan(prompt: string): Promise<RoutePlan | undefined> {
    try {
      const plan = readRoute(await this.deps.route(prompt));
      this.note("neutral", sayPlan(plan, this.auto, this.locked));
      return plan;
    } catch (error) {
      this.deps.log(`Agent session: no recommendation: ${(error as Error).message}`);
      return undefined;
    }
  }

  private async ask(method: string, params: Record<string, unknown>): Promise<unknown> {
    if (this.stopping || !this.session) throw stopped();
    const { key, engine } = this.session;
    this.running = { engine, id: engine.nextId };
    this.sent = true;
    try {
      return await engine.request(method, { session: key, ...params }, 0);
    } finally {
      this.settle();
    }
  }

  private settle(): void {
    this.running = undefined;
    for (const timer of this.timers) clearTimeout(timer);
    this.timers = [];
  }

  /** Stop the running request. If that is not heard, the engine is ended, with Claude Code and what it started. */
  stop(): void {
    if (!this.busy || this.stopping) return;
    this.stopping = true;
    this.showBar();
    const run = this.running;
    if (!run) return; // it is not sent yet, and won't be
    const { again, end } = this.deps.patience ?? { again: 1_000, end: 8_000 };
    run.engine.cancel(run.id);
    this.timers.push(
      setTimeout(() => run.engine.cancel(run.id), again), // Claude Code may only just have been starting
      setTimeout(() => {
        this.ended = true;
        this.session = undefined;
        run.engine.kill(stopped());
      }, end),
    );
  }

  private finished(raw: unknown, recommended: string): void {
    const turn = readTurn(raw), more = readMore(raw);
    this.spoke = true;
    if (resumable(turn.sessionId)) this.resumeId = turn.sessionId;
    if (!this.words.length && more.answer.trim()) this.append(more.answer);
    const answer = this.close();
    this.retry = true;
    // Nothing came back at all: that is said below, and there is nothing to say about a model or a cost.
    if (this.words.length || turn.observedModel || turn.spent) this.note("neutral", sayTurn(turn, more.effort, recommended));
    const said: string[] = [];
    if (answer) {
      const blocks = answer.parts.filter((p) => p.type === "code").length;
      said.push(`Claude Code answered: ${count(lines(answer.parts), "line")}${blocks ? `, ${count(blocks, "code block")}` : ""}.`);
    }
    const say = (tone: Tone, text: string, action?: NoteAction) => {
      said.push(text);
      this.note(tone, text, action);
    };
    if (turn.denied.length) say("warning", sayDenied(turn.denied), "terminal");
    if (turn.error) say("problem", sayError(turn.error, !!this.words.length), "terminal");
    else if (!this.words.length) say("warning", "Claude Code ended without an answer. It may not be signed in: start it once in a terminal to see what it says.", "terminal");
    if (turn.error || (!this.words.length && !turn.denied.length)) this.post({ type: "draft", text: this.lastPrompt });
    this.words = [];
    this.post({ type: "say", text: said.join(" ") });
  }

  /** No more comes to this answer. */
  private close(): Answer | undefined {
    const answer = this.answer;
    this.answer = undefined;
    this.size = 0;
    if (!answer) return undefined;
    answer.done = true;
    answer.text = this.words.join("\n\n");
    this.post({ type: "items", items: [answer] });
    return answer;
  }

  private failed(error: EngineError, prompt: string | undefined): void {
    this.words = [];
    const say = (tone: Tone, text: string, action?: NoteAction, again?: string) => {
      this.note(tone, text, action, again);
      this.post({ type: "say", text });
    };
    const terminal = this.resumeId ? "terminal" : undefined;
    if (error.code === CODES.cancelled) {
      if (!this.sent) say("neutral", "Stopped before anything was sent.");
      else if (this.ended) say("warning", `Stopped. Claude Code did not stop by itself, so it was ended with its engine, and the next request starts a new conversation. ${KEPT}`, terminal);
      else say("neutral", `Stopped. ${KEPT}`);
      if (this.sent && !this.ended) this.retry = this.spoke = true;
    } else if (error.code === CODES.overBudget) {
      const why = error.message.replace(" Send again with override to go on.", "");
      say("warning", `Nothing was sent: the budget you set is used up. ${why} ${prompt ? "Send" : "Try"} Anyway goes over it, for this one request.`, prompt ? "override" : "stronger", prompt);
    } else if (error.code === GONE) {
      this.session = undefined;
      say("problem", "The engine no longer has this conversation, so its last request can't be tried again. Send it once more to start a new conversation.");
    } else if (error.code === REFUSED && !prompt) {
      this.retry = false;
      say("info", "This request can't be tried on a stronger model: that was already done, or your limits allow no higher one.");
    } else if (error.code === CODES.stopped && this.sent) {
      this.session = undefined;
      say("problem", `The Tiffin AI engine stopped, so this request was not finished. ${KEPT} The next request starts a new conversation.`, terminal);
    } else {
      this.deps.log(`Agent session: ${error.stack ?? error.message}`);
      const why = short(error.message, 400).replace(/\.$/, "");
      say("problem", this.sent ? `This request ended with an error: ${why}. ${KEPT}` : `Nothing was sent: ${why}.`);
    }
    if (prompt || !this.session) this.post({ type: "draft", text: prompt ?? this.lastPrompt });
  }

  /** Whether each request gets the model it needs. The engine fixes that when a session starts, so this starts another. */
  setAuto(on: boolean): void {
    if (!this.busy && on !== this.auto) {
      this.auto = on;
      this.leave();
      if (this.spoke) this.note("info", `${on ? "From now on a model is chosen for each request." : "From now on Claude Code uses its own model."} That starts a new conversation: it does not know what was said above.`);
      this.spoke = false;
    }
    this.showBar();
  }

  private leave(): void {
    const { session } = this;
    this.session = undefined;
    this.retry = false;
    session?.engine.request("session/close", { session: session.key }).catch(() => undefined);
  }

  /** It is over: nothing more is shown of it. A running request is ended, with what it started. */
  dispose(): void {
    this.disposed = this.stopping = true;
    if (this.running) this.running.engine.kill(stopped());
    else this.leave();
  }
}
