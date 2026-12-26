// Checks waiting to run for one project: one at a time, each file at most once. A file that is saved again while it
// waits starts its wait over; saved again while it is being checked, it is checked once more after. Plain Node.

export class CheckQueue {
  private timers = new Map<string, NodeJS.Timeout>();
  private ready: string[] = [];
  private again = new Set<string>();
  private current?: string;
  private disposed = false;

  constructor(private run: (key: string) => Promise<void>) {}

  schedule(key: string, delayMs: number): void {
    if (this.disposed) return;
    clearTimeout(this.timers.get(key));
    this.timers.set(key, setTimeout(() => {
      this.timers.delete(key);
      this.push(key);
    }, delayMs));
  }

  /** Whether a file is going to be checked. */
  has(key: string): boolean {
    return this.timers.has(key) || this.ready.includes(key) || this.again.has(key);
  }

  /** Don't let a file wait any longer, if it does: it was closed, but what was saved still has to be checked. */
  hurry(key: string): void {
    if (!this.timers.has(key)) return;
    clearTimeout(this.timers.get(key));
    this.timers.delete(key);
    this.push(key);
  }

  /** Forget a file that waits: it was deleted. */
  drop(key: string): void {
    clearTimeout(this.timers.get(key));
    this.timers.delete(key);
    this.ready = this.ready.filter((k) => k !== key);
    this.again.delete(key);
  }

  get waiting(): number {
    return this.timers.size + this.ready.length + (this.current === undefined ? 0 : 1);
  }

  private push(key: string): void {
    if (this.current === key) this.again.add(key);
    else if (!this.ready.includes(key)) this.ready.push(key);
    void this.pump();
  }

  private async pump(): Promise<void> {
    if (this.current !== undefined) return;
    while (this.ready.length && !this.disposed) {
      const key = (this.current = this.ready.shift() as string);
      try {
        await this.run(key);
      } catch {
        // whoever runs the check says what went wrong
      }
      this.current = undefined;
      if (this.again.delete(key) && !this.ready.includes(key)) this.ready.push(key);
    }
  }

  dispose(): void {
    this.disposed = true;
    for (const timer of this.timers.values()) clearTimeout(timer);
    this.timers.clear();
    this.ready = [];
    this.again.clear();
  }
}
