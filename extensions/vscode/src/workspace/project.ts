// One workspace folder's project: its own engines, rules and findings. Nothing here is shared with another project,
// so a rule, a result or an engine that fails in one folder says nothing about the next. Plain Node.

import { ChildProcess, spawn } from "node:child_process";
import { realpath } from "node:fs/promises";
import { join } from "node:path";
import { BROKEN, FindingsStore } from "../checks/findings";
import { CODES, endTree, EngineClient, EngineError } from "../engine/client";
import { EngineHost, RequestOptions } from "../engine/host";
import { ProjectInfo, readInfo, readRules, RuleInfo } from "../engine/protocol";
import { Emitter } from "../shared/event";
import { inside, relative, toolEnvironment, within } from "../shared/util";

export type ProjectState =
  | "idle" // its engine has not been needed yet
  | "starting"
  | "noCli"
  | "incompatible" // tiffinai is there, but older than 0.12, or speaks another protocol
  | "failed"
  | "notSetUp" // no .context/ folder
  | "noRules"
  | "noChecks" // rules, but none has a check
  | "ready";

/** "main" answers quickly, in order. "worker" does what can take long or run commands, and may be ended at any time.
 * "session" holds the agent session. Each is a process of its own, started when it is first needed. */
export type Role = "main" | "worker" | "session";

const MAX_OUTPUT = 32_000_000;

export interface ProjectDeps {
  /** Starts nothing: gives a client for an engine in this folder. Undefined when there is no tiffinai command. */
  client: (cwd: string, role: Role, notify: (method: string, params: Record<string, unknown>) => void) => EngineClient | undefined;
  executable: () => string | undefined;
  log: (line: string) => void;
}

export class Project {
  /** The project's top folder, as the engine finds it: the git checkout the folder is in, or the folder itself. */
  root: string;
  state: ProjectState = "idle";
  problem = ""; // what went wrong, when the state is failed or incompatible
  engineVersion = "";
  info?: ProjectInfo;
  rules: RuleInfo[] = [];
  broken: Record<string, string> = {};
  readonly findings: FindingsStore;
  onSession: (params: Record<string, unknown>) => void = () => undefined;

  private methods: ReadonlySet<string> = new Set();
  private hosts: Record<Role, EngineHost>;
  private changed = new Emitter<void>();
  readonly onDidChange = this.changed.event;
  private refreshing?: Promise<void>;
  private refreshAgain = false;
  private disposed = false;
  private real?: string; // the folder without links, as the engine names it
  private lost = new Map<string, string>(); // rules whose file can't be read any more, and that file
  private commands = new Set<ChildProcess>();

  constructor(readonly name: string, readonly folder: string, private deps: ProjectDeps) {
    this.root = folder;
    this.findings = new FindingsStore((id) => this.rule(id)?.kind ?? (this.lost.has(id) ? BROKEN : ""));
    const host = (role: Role, idleMs: number, inTurn = true) => new EngineHost(() => {
      const client = deps.client(folder, role, (method, params) => { if (method === "session/event") this.onSession(params); });
      if (!client) throw new EngineError(CODES.stopped, "The tiffinai command was not found.");
      return client;
    }, idleMs, Date.now, inTurn);
    this.hosts = { main: host("main", 0), worker: host("worker", 120_000), session: host("session", 0, false) }; // a session is asked things while it answers
    this.hosts.main.onStarted = (client) => {
      const other = !!this.engineVersion && this.engineVersion !== client.version;
      this.engineVersion = client.version;
      this.methods = client.methods;
      if (other) void this.refresh(); // tiffinai was updated since: what it says about the project can be new too
    };
    this.hosts.main.onStopped = () => {
      deps.log(`${name}: the engine stopped; it starts again when it is needed.`);
      if (this.hosts.main.gaveUp) this.set("failed", "The Tiffin AI engine kept stopping. See the Tiffin AI output for why.");
    };
  }

  /** Whether its engine answers. */
  get usable(): boolean {
    return ["notSetUp", "noRules", "noChecks", "ready"].includes(this.state);
  }

  get checks(): RuleInfo[] {
    return this.rules.filter((r) => r.mode);
  }

  has(method: string): boolean {
    return this.methods.has(method);
  }

  rule(id: string): RuleInfo | undefined {
    return this.rules.find((r) => r.id === id);
  }

  contains(file: string): boolean {
    return inside(this.root, file) || inside(this.folder, file);
  }

  /** A file as the engine names it, or "" if it is not in the project. The engine resolves links (and, on Windows,
   * drives that stand for a folder), VS Code doesn't: a file in the open folder is looked up under its real name. */
  rel(file: string): string {
    const own = this.real ? relative(this.folder, file) : "";
    return (own && relative(this.root, join(this.real as string, own))) || relative(this.root, file);
  }

  /** A name from the engine as a file on disk, named as VS Code does. Undefined if it would leave the project. */
  abs(rel: string): string | undefined {
    const file = within(this.root, rel);
    const own = file && this.real ? relative(this.real, file) : "";
    return own ? join(this.folder, own) : file;
  }

  private set(state: ProjectState, problem = ""): void {
    if (this.disposed || (this.state === state && this.problem === problem)) return;
    this.state = state;
    this.problem = problem;
    this.changed.fire();
  }

  /** Make sure its engine runs and its rules are read. Says what is wrong in `state`; never throws. */
  async ensure(): Promise<boolean> {
    if (this.usable) return true;
    if (this.state !== "starting") await this.refresh();
    else await this.refreshing;
    return this.usable;
  }

  /** Start again after trouble, because someone asked. */
  async retry(): Promise<boolean> {
    for (const host of Object.values(this.hosts)) host.reset();
    this.stopEngines();
    this.state = "idle";
    await this.refresh();
    return this.usable;
  }

  /** Read the project and its rules again. Calls that come while it runs are answered by one more run after it. */
  refresh(): Promise<void> {
    if (this.refreshing) {
      this.refreshAgain = true;
      return this.refreshing;
    }
    const run = async () => {
      try {
        do {
          this.refreshAgain = false;
          await this.read();
        } while (this.refreshAgain && !this.disposed);
      } finally {
        this.refreshing = undefined; // at once: a call that came between the last look and this would be lost
      }
    };
    return (this.refreshing = run());
  }

  private async read(): Promise<void> {
    if (this.disposed) return;
    if (!this.deps.executable()) {
      this.set("noCli");
      return;
    }
    if (!this.usable) this.set("starting");
    try {
      this.real ??= await realpath(this.folder).catch(() => this.folder);
      await this.hosts.main.get();
      const info = readInfo(await this.request("project/info"));
      const listed = readRules(await this.request("rules/list"));
      if (this.disposed) return;
      this.info = info;
      this.root = info.root;
      this.lost = new Map([...this.lost, ...this.rules.map((r) => [r.id, r.source] as const)].filter(([id, source]) => source in listed.broken && !listed.rules.some((r) => r.id === id)));
      this.rules = listed.rules;
      this.broken = listed.broken;
      const state = !info.initialized ? "notSetUp" : !listed.rules.length && !Object.keys(listed.broken).length ? "noRules" : this.checks.length ? "ready" : "noChecks";
      this.state = state;
      this.problem = "";
      this.changed.fire();
    } catch (error) {
      if (this.disposed) return;
      const e = error as EngineError;
      this.deps.log(`${this.name}: ${e.message}`);
      this.trouble(e);
    }
  }

  private trouble(e: EngineError): void {
    this.set(e.code === CODES.version || /No such command|no such option|unexpected extra argument/i.test(e.message) ? "incompatible" : "failed", e.message);
  }

  /** Ask the engine. Throws an EngineError; `role` "worker" for what can take long or be cancelled. */
  async request(method: string, params: Record<string, unknown> = {}, options: RequestOptions & { role?: Role } = {}): Promise<unknown> {
    const { role = "main", ...rest } = options;
    try {
      return await this.hosts[role].request(method, params, rest);
    } catch (error) {
      if (role === "main" && this.hosts.main.gaveUp) this.trouble(error as EngineError);
      throw error;
    }
  }

  /** The session's engine itself, for a request that streams and is cancelled by its id. */
  sessionEngine(): Promise<EngineClient> {
    return this.hosts.session.get();
  }

  /** Run the tiffinai command itself, for what an older engine can't do. No shell; its arguments are a list. Ending it
   * ends the commands it runs too. */
  runCli(args: string[], options: { timeoutMs?: number; signal?: AbortSignal } = {}): Promise<{ code: number; stdout: string; stderr: string }> {
    const { timeoutMs = 300_000, signal } = options;
    const executable = this.deps.executable();
    if (!executable) return Promise.reject(new EngineError(CODES.stopped, "The tiffinai command was not found."));
    if (signal?.aborted) return Promise.reject(new EngineError(CODES.cancelled, "Cancelled."));
    if (this.disposed) return Promise.reject(new EngineError(CODES.stopped, "This project was closed."));
    return new Promise((resolve, reject) => {
      const child = spawn(executable, args, {
        cwd: this.root, windowsHide: true, shell: false, detached: process.platform !== "win32", stdio: ["ignore", "pipe", "pipe"],
        env: { ...toolEnvironment(), NO_COLOR: "1", PYTHONIOENCODING: "utf-8", PYTHONUTF8: "1" },
      });
      this.commands.add(child);
      const said = { stdout: "", stderr: "" };
      const finish = (error?: EngineError, code = 0) => {
        clearTimeout(timer);
        signal?.removeEventListener("abort", cancel);
        this.commands.delete(child);
        if (error) reject(error);
        else resolve({ code, ...said });
      };
      const giveUp = (error: EngineError) => {
        endTree(child);
        finish(error);
      };
      const cancel = () => giveUp(new EngineError(CODES.cancelled, "Cancelled."));
      const timer = setTimeout(() => giveUp(new EngineError(CODES.timeout, `tiffinai ${args[0]} took longer than ${Math.max(1, Math.round(timeoutMs / 1000))} s.`)), timeoutMs);
      signal?.addEventListener("abort", cancel, { once: true });
      for (const name of ["stdout", "stderr"] as const) {
        child[name].setEncoding("utf8").on("data", (chunk: string) => {
          said[name] += chunk;
          if (said[name].length > MAX_OUTPUT) giveUp(new EngineError(CODES.tooBig, `tiffinai ${args[0]} said too much to read.`));
        });
      }
      child.on("error", (error) => finish(new EngineError(CODES.stopped, `Could not start ${executable}: ${error.message}`)));
      child.on("close", (code, killed) => {
        if (this.disposed) finish(new EngineError(CODES.stopped, "This project was closed."));
        else if (code === null) finish(new EngineError(CODES.stopped, `tiffinai ${args[0]} was ended (${killed}).`));
        else finish(undefined, code);
      });
    });
  }

  /** Someone asked to try again: earlier trouble doesn't make the next request wait, or be refused. */
  forgive(): void {
    for (const host of Object.values(this.hosts)) host.reset();
  }

  /** End its engines. The next request starts them again. */
  stopEngines(): void {
    for (const host of Object.values(this.hosts)) host.stop();
  }

  dispose(): void {
    this.disposed = true;
    for (const host of Object.values(this.hosts)) host.dispose();
    for (const child of this.commands) endTree(child);
    this.findings.clear();
    this.changed.dispose();
  }
}
