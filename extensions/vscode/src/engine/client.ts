// A client for `tiffinai labs engine`: JSON-RPC 2.0, one UTF-8 message per line, over the engine's stdin and stdout.
// Plain Node, no VS Code, so it can be tested on its own. The engine does every check, route and price; this only
// carries messages.

import { ChildProcess, spawn } from "node:child_process";
import { win32 } from "node:path";
import { toolEnvironment } from "../shared/util";

export const PROTOCOL = "1.0";
export const MAX_MESSAGE = 1_000_000; // what the engine accepts; its answers may be bigger
const MAX_ANSWER = 32_000_000;

/** The engine's own codes, and ours: STOPPED when it isn't there, TIMEOUT when it didn't answer, MALFORMED when the
 * answer makes no sense. */
export const CODES = { noMethod: -32601, notReady: -32001, tooBig: -32002, version: -32003, cancelled: -32004, overBudget: -32006, stopped: -1, timeout: -2, malformed: -3 } as const;

interface Pending {
  resolve: (value: unknown) => void;
  reject: (error: Error) => void;
  timer?: NodeJS.Timeout;
}

export class EngineError extends Error {
  constructor(public code: number, message: string) {
    super(message);
  }
}

export type Notify = (method: string, params: Record<string, unknown>) => void;

export interface Started {
  protocolVersion: string;
  engine: string;
  methods: string[];
}

export class EngineClient {
  private child?: ChildProcess;
  private buffer = "";
  private next = 1;
  private pending = new Map<number, Pending>();
  private said: string[] = []; // the last lines of stderr, to say why it could not start
  version = "";
  methods: ReadonlySet<string> = new Set();
  /** Called once, when a started engine ends without being asked to, with how it ended. */
  onStopped: (error: EngineError) => void = () => undefined;

  constructor(
    private executable: string,
    private cwd: string,
    private onNotify: Notify = () => undefined,
    private onLog: (line: string) => void = () => undefined,
    private spawnFn: typeof spawn = spawn,
  ) {}

  /** Start the engine and agree on a protocol version. */
  async start(timeoutMs = 30_000): Promise<Started> {
    // No shell: the path is passed as is, spaces and all, and nothing in it is interpreted. In a group of its own
    // (except on Windows), so that stopping it can also stop what it started.
    let child: ChildProcess;
    try {
      child = this.spawnFn(this.executable, ["labs", "engine"], { cwd: this.cwd, env: toolEnvironment(), shell: false, windowsHide: true, detached: process.platform !== "win32" });
    } catch (error) {
      throw new EngineError(CODES.stopped, `Could not start ${this.executable}: ${(error as Error).message}`); // a .cmd file on Windows, say
    }
    this.child = child;
    child.stdout?.setEncoding("utf8");
    child.stdout?.on("data", (chunk: string) => this.receive(chunk));
    child.stderr?.setEncoding("utf8");
    child.stderr?.on("data", (chunk: string) => {
      this.said = [...this.said, ...chunk.trimEnd().split("\n")].slice(-8);
      this.onLog(chunk.trimEnd());
    });
    child.stdin?.on("error", () => undefined); // it went away while we wrote: "exit" says so
    let ended = false;
    const end = (error: EngineError) => {
      if (ended) return;
      ended = true;
      const asked = this.stopping;
      this.failAll(error);
      if (!asked && this.version) this.onStopped(error);
    };
    child.on("exit", (code, signal) => {
      const error = new EngineError(CODES.stopped, `The Tiffin AI engine stopped (${code === null ? signal : `exit ${code}`}).`);
      // The last it said, such as why, can still be on its way: wait for that, but not for a command that it started and
      // that keeps its output open.
      child.once("close", () => end(error));
      setTimeout(() => end(error), 1_000).unref();
    });
    child.on("error", (error) => end(new EngineError(CODES.stopped, `Could not start ${this.executable}: ${error.message}`)));
    let result: Started;
    try {
      result = readStarted(await this.request("initialize", { protocolVersion: PROTOCOL, client: "vscode" }, timeoutMs));
    } catch (error) {
      this.kill();
      // Without the frame that tiffinai prints around an error.
      const said = this.said.map((line) => line.replace(/^[\s|+\u2500-\u257f-]+|[\s|+\u2500-\u257f-]+$/g, "")).filter(Boolean).join(" ");
      const why = said.length > 400 ? `…${said.slice(-400)}` : said; // what went wrong is in the last lines
      throw error instanceof EngineError && error.code === CODES.stopped && said ? new EngineError(error.code, `${error.message} ${why}`) : error;
    }
    if (result.protocolVersion.split(".")[0] !== PROTOCOL.split(".")[0]) {
      this.kill();
      throw new EngineError(CODES.version, `The engine speaks protocol ${result.protocolVersion}; this extension needs ${PROTOCOL}.`);
    }
    this.version = result.engine;
    this.methods = new Set(result.methods);
    return result;
  }

  private stopping = false;

  get running(): boolean {
    return !!this.child && this.child.exitCode === null && this.child.signalCode === null && !this.child.killed && !this.stopping;
  }

  /** The process id, for tests and for stopping it with everything it started. */
  get pid(): number | undefined {
    return this.child?.pid;
  }

  request(method: string, params: Record<string, unknown> = {}, timeoutMs = 120_000): Promise<unknown> {
    const id = this.next++;
    const line = JSON.stringify({ jsonrpc: "2.0", id, method, params });
    if (Buffer.byteLength(line, "utf8") > MAX_MESSAGE) {
      return Promise.reject(new EngineError(CODES.tooBig, "That is too much to send to the engine at once."));
    }
    return new Promise((resolve, reject) => {
      const pending: Pending = { resolve, reject };
      if (timeoutMs > 0) {
        pending.timer = setTimeout(() => {
          this.pending.delete(id);
          reject(new EngineError(CODES.timeout, `${method} took longer than ${Math.max(1, Math.round(timeoutMs / 1000))} s.`));
        }, timeoutMs);
      }
      this.pending.set(id, pending);
      if (!this.child?.stdin?.writable || this.stopping) {
        this.settle(id, undefined, new EngineError(CODES.stopped, "The Tiffin AI engine is not running."));
        return;
      }
      this.child.stdin.write(line + "\n");
    });
  }

  /** The id the next request will get, so a caller can cancel it. */
  get nextId(): number {
    return this.next;
  }

  cancel(id: number): void {
    if (this.child?.stdin?.writable) this.child.stdin.write(JSON.stringify({ jsonrpc: "2.0", method: "$/cancel", params: { id } }) + "\n");
  }

  /** Ask it to stop, and make sure that it does. */
  stop(): void {
    if (this.running) {
      const child = this.child;
      child?.stdin?.write(JSON.stringify({ jsonrpc: "2.0", id: this.next++, method: "shutdown" }) + "\n");
      child?.stdin?.end();
      setTimeout(() => endTree(child), 2_000).unref();
    }
    this.stopping = true;
    this.failAll(new EngineError(CODES.stopped, "The Tiffin AI engine was stopped."));
  }

  /** End it now, with every process it started: for a check that was cancelled or that hangs. */
  kill(error = new EngineError(CODES.stopped, "The Tiffin AI engine was stopped.")): void {
    this.stopping = true;
    endTree(this.child);
    this.failAll(error);
  }

  /** Lines from the engine: answers settle requests, notifications go to the listener, anything else is logged. */
  receive(chunk: string): void {
    this.buffer += chunk;
    let newline: number;
    while ((newline = this.buffer.indexOf("\n")) >= 0) {
      const line = this.buffer.slice(0, newline).trim();
      this.buffer = this.buffer.slice(newline + 1);
      if (line) this.message(line);
    }
    if (this.buffer.length > MAX_ANSWER) {
      this.onLog("The engine sent a message too long to read; it was dropped.");
      this.buffer = "";
    }
  }

  private message(line: string): void {
    let message: { id?: unknown; method?: unknown; params?: unknown; result?: unknown; error?: { code?: unknown; message?: unknown } };
    try {
      message = JSON.parse(line);
    } catch {
      this.onLog(`Not a protocol message: ${line.slice(0, 200)}`);
      return;
    }
    if (!message || typeof message !== "object") return;
    if (typeof message.method === "string" && message.id === undefined) {
      try {
        this.onNotify(message.method, message.params && typeof message.params === "object" ? (message.params as Record<string, unknown>) : {});
      } catch (error) {
        this.onLog(`${message.method}: ${(error as Error).message}`); // the answers behind it still have to be read
      }
    } else if (typeof message.id === "number") {
      const error = message.error && typeof message.error === "object" ? new EngineError(Number(message.error.code) || CODES.malformed, String(message.error.message ?? "The engine reported an error.")) : undefined;
      this.settle(message.id, message.result, error);
    }
  }

  private settle(id: number, result: unknown, error?: Error): void {
    const pending = this.pending.get(id);
    if (!pending) return;
    this.pending.delete(id);
    if (pending.timer) clearTimeout(pending.timer);
    if (error) pending.reject(error);
    else pending.resolve(result);
  }

  private failAll(error: Error): void {
    for (const id of [...this.pending.keys()]) this.settle(id, undefined, error);
  }
}

function readStarted(raw: unknown): Started {
  const m = (raw ?? {}) as Record<string, unknown>;
  if (typeof m.protocolVersion !== "string" || typeof m.engine !== "string") throw new EngineError(CODES.malformed, "The engine's greeting made no sense: is this the tiffinai command?");
  return { protocolVersion: m.protocolVersion, engine: m.engine, methods: Array.isArray(m.methods) ? m.methods.filter((x): x is string => typeof x === "string") : [] };
}

/** End a process and what it started. A command of the project's, run by a check, must not go on after "Cancel". */
export function endTree(child: ChildProcess | undefined): void {
  if (!child?.pid || child.exitCode !== null || child.signalCode !== null) return;
  try {
    if (process.platform === "win32") {
      // By its full path, so that no other program of that name runs. On its own, so that it ends the others also when
      // VS Code is closing.
      const taskkill = win32.join(process.env.SystemRoot ?? "C:\\Windows", "System32", "taskkill.exe");
      const killer = spawn(taskkill, ["/pid", String(child.pid), "/T", "/F"], { shell: false, windowsHide: true, stdio: "ignore", detached: true });
      killer.on("error", () => child.kill());
      killer.on("exit", (code) => { if (code) child.kill(); });
      killer.unref();
    } else {
      const group = -child.pid;
      process.kill(group, "SIGTERM");
      setTimeout(() => {
        try {
          process.kill(group, "SIGKILL"); // a command that ignored the first one
        } catch {
          // all of them are gone
        }
      }, 2_000).unref();
    }
  } catch {
    child.kill();
  }
}
