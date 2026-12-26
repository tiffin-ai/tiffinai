// Keeps one engine process for one project and one purpose: started when it is first needed, again after it stopped,
// but later and later when it keeps stopping, and not at all after a few times until someone asks. Plain Node.

import { CODES, EngineClient, EngineError } from "./client";

const WAITS = [0, 1_000, 5_000, 15_000, 60_000]; // before the 1st, 2nd, ... start in a row that went wrong
const PATIENCE = 1_000; // a request waits this long for its turn to start; a longer wait is said instead
const HEALTHY = 60_000; // after running this long, earlier trouble is forgotten

export interface RequestOptions {
  timeoutMs?: number;
  /** Ends the engine, with the commands it runs: only for an engine that is there for such work. */
  signal?: AbortSignal;
}

export class EngineHost {
  private client?: EngineClient;
  private coming?: EngineClient; // the one that is being started
  private starting?: Promise<EngineClient>;
  private failures = 0;
  private trouble?: EngineError; // what went wrong the last time
  private startedAt?: number;
  private blockedUntil = 0;
  private idle?: NodeJS.Timeout;
  private disposed = false;
  private busy = 0;
  private tail: Promise<unknown> = Promise.resolve(); // settles when the last request that was made is done
  /** Called when a running engine ended by itself. */
  onStopped: () => void = () => undefined;
  /** Called with each engine that was started: after an update it can have another version. */
  onStarted: (client: EngineClient) => void = () => undefined;

  /** ``inTurn``: send a request only when the one before it is done. The engine answers one at a time anyway, and like
   * this a time limit or a Cancel is about one request, not about those that wait behind it. */
  constructor(private make: () => EngineClient, private idleMs = 0, private now: () => number = Date.now, private inTurn = true) {}

  get running(): boolean {
    return !!this.client?.running;
  }

  /** Whether it stopped too often to be started again without being asked. */
  get gaveUp(): boolean {
    return this.failures >= WAITS.length;
  }

  /** Forget earlier trouble: someone asked to try again. */
  reset(): void {
    this.failures = 0;
    this.blockedUntil = 0;
    this.trouble = undefined;
  }

  async get(): Promise<EngineClient> {
    if (this.disposed) throw closed();
    if (this.client?.running) return this.client;
    if (this.starting) return this.starting;
    const wait = Math.max(0, this.blockedUntil - this.now());
    if (this.gaveUp || wait > PATIENCE) {
      // Say what went wrong, not only that it did: this is what people see until it runs again.
      const why = this.trouble?.message ?? "The Tiffin AI engine stopped.";
      const code = this.trouble?.code === CODES.version ? CODES.version : CODES.stopped;
      throw new EngineError(code, this.gaveUp ? `${why} The engine kept stopping, so it is not started again by itself. Choose Retry to try once more.` : `${why} The engine can be started again in ${Math.ceil(wait / 1000)} s.`);
    }
    const starting = (this.starting = this.start(wait));
    try {
      return await starting;
    } finally {
      if (this.starting === starting) this.starting = undefined;
    }
  }

  private async start(wait: number): Promise<EngineClient> {
    const client = this.make();
    this.coming = client;
    client.onStopped = (error) => {
      if (this.client !== client) return;
      this.client = undefined;
      this.failed(error);
      if (!this.disposed) this.onStopped();
    };
    try {
      if (wait) await new Promise((resolve) => setTimeout(resolve, wait));
      if (this.coming === client) await client.start();
    } catch (error) {
      if (this.coming === client) {
        this.coming = undefined;
        this.failed(error as EngineError);
      }
      throw this.disposed ? closed() : error;
    }
    if (this.coming !== client) {
      client.kill(); // it was stopped, or this was closed, while it started
      throw this.disposed ? closed() : new EngineError(CODES.stopped, "The Tiffin AI engine was stopped.");
    }
    this.coming = undefined;
    this.client = client;
    this.startedAt = this.now();
    this.onStarted(client);
    return client;
  }

  private failed(error: EngineError): void {
    this.ended();
    this.trouble = error;
    this.failures++;
    this.blockedUntil = this.now() + (WAITS[this.failures] ?? 0);
  }

  /** An engine is gone. If it ran long enough, it had nothing to do with the trouble before it. */
  private ended(): void {
    if (this.startedAt !== undefined && this.now() - this.startedAt > HEALTHY) this.failures = 0;
    this.startedAt = undefined;
  }

  async request(method: string, params: Record<string, unknown> = {}, options: RequestOptions = {}): Promise<unknown> {
    const { timeoutMs = 60_000, signal } = options;
    const cancelled = () => new EngineError(CODES.cancelled, "Cancelled.");
    if (signal?.aborted) throw cancelled();
    clearTimeout(this.idle);
    this.busy++;
    let client: EngineClient | undefined;
    const abort = () => {
      if (!client) return; // it was not sent yet: the engine has nothing to do with it
      if (this.client === client) {
        this.client = undefined;
        this.ended();
      }
      client.kill(cancelled());
    };
    const done = await this.turn(signal);
    try {
      if (signal?.aborted) throw cancelled();
      const got = await this.get();
      if (signal?.aborted) throw cancelled();
      signal?.addEventListener("abort", abort, { once: true });
      client = got;
      return await client.request(method, params, timeoutMs);
    } catch (error) {
      if (error instanceof EngineError && error.code === CODES.timeout && client) {
        // It answers one thing at a time, so it is stuck in this one: end it, and the next request starts another.
        client.kill();
        if (this.client === client) {
          this.client = undefined;
          this.failed(error);
        }
      }
      throw error;
    } finally {
      signal?.removeEventListener("abort", abort);
      this.busy--;
      done();
      if (this.idleMs && !this.busy && this.client && !this.disposed) {
        this.idle = setTimeout(() => this.stop(), this.idleMs);
        this.idle.unref?.();
      }
    }
  }

  /** Wait until the requests before this one are done, or until it is cancelled. Gives what lets the next one go. */
  private async turn(signal?: AbortSignal): Promise<() => void> {
    if (!this.inTurn) return () => undefined;
    const before = this.tail;
    let done: () => void = () => undefined;
    const mine = new Promise<void>((resolve) => { done = resolve; });
    this.tail = before.then(() => mine);
    await new Promise<void>((resolve) => {
      const go = () => {
        signal?.removeEventListener("abort", go);
        resolve();
      };
      signal?.addEventListener("abort", go, { once: true });
      void before.then(go);
    });
    return done;
  }

  stop(): void {
    clearTimeout(this.idle);
    this.coming?.kill();
    this.coming = undefined;
    this.starting = undefined;
    // While it works it can't hear that it should stop, and what it runs would go on as long: then it is ended.
    if (this.busy) this.client?.kill();
    else this.client?.stop();
    this.client = undefined;
    this.ended();
  }

  dispose(): void {
    this.disposed = true;
    this.stop();
  }
}

const closed = () => new EngineError(CODES.stopped, "This project was closed.");
