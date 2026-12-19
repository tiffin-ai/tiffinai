// A client for `tiffinai labs engine`: JSON-RPC 2.0, one UTF-8 message per line, over the engine's stdin and stdout.
// Plain Node, no VS Code, so it can be tested on its own. The engine does every check, route and price; this only
// carries messages.

import { ChildProcess, spawn } from "node:child_process";

export const PROTOCOL = "1.0";
export const MAX_MESSAGE = 1_000_000;

export interface Pending {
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

export class EngineClient {
  private child?: ChildProcess;
  private buffer = "";
  private next = 1;
  private pending = new Map<number, Pending>();
  public version = "";

  constructor(
    private executable: string,
    private cwd: string,
    private onNotify: Notify = () => undefined,
    private onLog: (line: string) => void = () => undefined,
    private spawnFn: typeof spawn = spawn,
  ) {}

  /** Start the engine and agree on a protocol version. */
  async start(): Promise<{ engine: string; methods: string[] }> {
    // No shell: the path is passed as is, spaces and all, and nothing in it is interpreted.
    const child = this.spawnFn(this.executable, ["labs", "engine"], { cwd: this.cwd, shell: false, windowsHide: true });
    this.child = child;
    child.stdout?.setEncoding("utf8");
    child.stdout?.on("data", (chunk: string) => this.receive(chunk));
    child.stderr?.setEncoding("utf8");
    child.stderr?.on("data", (chunk: string) => this.onLog(chunk.trimEnd()));
    child.on("exit", (code) => this.failAll(new EngineError(-1, `The Tiffin AI engine stopped (exit ${code ?? "signal"}).`)));
    child.on("error", (error) => this.failAll(new EngineError(-1, `Could not start ${this.executable}: ${error.message}`)));
    const result = (await this.request("initialize", { protocolVersion: PROTOCOL, client: "vscode" }, 30_000)) as {
      protocolVersion: string;
      engine: string;
      methods: string[];
    };
    if (String(result.protocolVersion).split(".")[0] !== PROTOCOL.split(".")[0]) {
      this.stop();
      throw new EngineError(-32003, `The engine speaks protocol ${result.protocolVersion}; this extension needs ${PROTOCOL}.`);
    }
    this.version = result.engine;
    return result;
  }

  get running(): boolean {
    return !!this.child && this.child.exitCode === null && !this.child.killed;
  }

  request(method: string, params: Record<string, unknown> = {}, timeoutMs = 120_000): Promise<unknown> {
    const id = this.next++;
    const line = JSON.stringify({ jsonrpc: "2.0", id, method, params });
    if (Buffer.byteLength(line, "utf8") > MAX_MESSAGE) {
      return Promise.reject(new EngineError(-32002, "That is too much to send to the engine at once."));
    }
    return new Promise((resolve, reject) => {
      const pending: Pending = { resolve, reject };
      if (timeoutMs > 0) {
        pending.timer = setTimeout(() => {
          this.pending.delete(id);
          reject(new EngineError(-32000, `${method} took longer than ${Math.round(timeoutMs / 1000)} s.`));
        }, timeoutMs);
      }
      this.pending.set(id, pending);
      if (!this.child?.stdin?.writable) {
        this.settle(id, undefined, new EngineError(-1, "The Tiffin AI engine is not running."));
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
    this.child?.stdin?.write(JSON.stringify({ jsonrpc: "2.0", method: "$/cancel", params: { id } }) + "\n");
  }

  stop(): void {
    if (this.running) {
      this.child?.stdin?.write(JSON.stringify({ jsonrpc: "2.0", id: this.next++, method: "shutdown" }) + "\n");
      this.child?.stdin?.end();
      setTimeout(() => this.child?.kill(), 2_000).unref();
    }
    this.failAll(new EngineError(-1, "The Tiffin AI engine was stopped."));
  }

  /** Lines from the engine: answers settle requests, notifications go to the listener, anything else is logged. */
  receive(chunk: string): void {
    this.buffer += chunk;
    if (this.buffer.length > MAX_MESSAGE * 2) {
      this.onLog("The engine sent a message too long to read; it was dropped.");
      this.buffer = "";
      return;
    }
    let newline: number;
    while ((newline = this.buffer.indexOf("\n")) >= 0) {
      const line = this.buffer.slice(0, newline).trim();
      this.buffer = this.buffer.slice(newline + 1);
      if (!line) continue;
      let message: { id?: number; method?: string; params?: Record<string, unknown>; result?: unknown; error?: { code: number; message: string } };
      try {
        message = JSON.parse(line);
      } catch {
        this.onLog(`Not a protocol message: ${line.slice(0, 200)}`);
        continue;
      }
      if (typeof message.method === "string" && message.id === undefined) {
        this.onNotify(message.method, message.params ?? {});
      } else if (typeof message.id === "number") {
        this.settle(message.id, message.result, message.error ? new EngineError(message.error.code, message.error.message) : undefined);
      }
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
