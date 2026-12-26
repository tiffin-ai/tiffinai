// The findings of one project, each of them once. A check of a file and a check of the whole change can both report
// the same line; the views, the Problems panel and the counts all read this one list. Plain Node.

import { CheckReport, LineFix, Violation } from "../engine/protocol";
import { Emitter } from "../shared/event";

export type Severity = "blocking" | "trial";

export interface Finding {
  key: string;
  ruleId: string;
  message: string;
  file: string; // from the project's root, with /; "" when it names no file
  line: number | null; // 1-based
  severity: Severity;
  why: string;
  owner: string;
  kind: string; // grep, change, lint, script, or "" when an older engine doesn't say
  fix: LineFix | null;
  from: "file" | "changes"; // which check found it
  stale: boolean; // something changed since, and it was not checked again
}

export type GroupBy = "severity" | "file" | "rule";
export interface Group {
  key: string;
  label: string;
  items: Finding[];
}

/** Checking one file can't say anything about these: they are about the whole change, or run a command. */
const NEEDS_WHOLE: readonly string[] = ["change", "lint", "script"];
/** What ``kindOf`` says of a rule whose file can't be read any more. */
export const BROKEN = "broken";

export class FindingsStore {
  private items = new Map<string, Finding[]>();
  private changed = new Emitter<void>();
  readonly onDidChange = this.changed.event;

  /** ``fold``: file names that differ only in case are the same file (Windows, macOS). */
  constructor(private kindOf?: (ruleId: string) => string, private fold = process.platform === "win32" || process.platform === "darwin") {}

  private at(file: string): string {
    return this.fold ? file.toLowerCase() : file;
  }

  private finding(v: Violation, from: Finding["from"]): Finding {
    return {
      key: `${v.rule_id}\0${this.at(v.file)}\0${v.line ?? 0}\0${v.message}`, ruleId: v.rule_id, message: v.message, file: v.file, line: v.line,
      severity: v.trial ? "trial" : "blocking", why: v.why, owner: v.owner, kind: v.kind || this.kindOf?.(v.rule_id) || "", fix: v.fix, from, stale: false,
    };
  }

  private put(key: string, found: Finding[]): void {
    const once = [...new Map(found.map((f) => [f.key, f])).values()].sort(byPlace);
    if (once.length) this.items.set(key, once);
    else this.items.delete(key);
  }

  /** Whether a check says nothing about an old finding, because its rule did not run to the end. The finding of a rule
   * that is gone, or that is not about the file any more, is gone with it. */
  private unknown(f: Finding, report: CheckReport): boolean {
    if (report.outcome === "no_changes") return false; // findings are about new lines, and there are none
    if (report.unchecked.some((u) => u.rule_id === f.ruleId)) return true;
    if (report.rules.includes(f.ruleId)) return false;
    const kind = this.kindOf ? this.kindOf(f.ruleId) : f.kind; // the rule as it is now
    return kind === BROKEN || NEEDS_WHOLE.includes(kind);
  }

  private place(file: string, report: CheckReport, from: Finding["from"]): void {
    const key = this.at(file), old = this.items.get(key) ?? [];
    const found = report.violations.filter((v) => this.at(v.file) === key).map((v) => this.finding(v, from));
    // Findings without a file are about more than the files that were asked about, so these can't say they are gone.
    const kept = old.filter((f) => (!key || this.unknown(f, report)) && !found.some((n) => n.key === f.key));
    this.put(key, [...found, ...kept.map((f) => ({ ...f, stale: true }))]);
  }

  /** What a check of one file found. What this check could not look at stays, marked as from before. */
  setFile(file: string, report: CheckReport): void {
    if (report.outcome === "not_checked") {
      this.staleIn([file]); // nobody looked, so nothing is known to be gone
      return;
    }
    this.place(file, report, "file");
    this.changed.fire();
  }

  /** What a check of the change found: of all of it, or only of ``files``. */
  setChanges(report: CheckReport, files?: string[]): void {
    if (report.outcome === "not_checked") {
      if (files) this.staleIn(files);
      else this.markStale();
      return;
    }
    if (files) {
      const about = [...files, ...report.files, ...report.violations.map((v) => v.file)];
      for (const file of new Map(about.map((f) => [this.at(f), f])).values()) this.place(file, report, "changes");
    } else {
      const changed = new Set(report.files.map((f) => this.at(f)));
      const kept = this.all.filter((f) => report.unchecked.some((u) => u.rule_id === f.ruleId) || this.kindOf?.(f.ruleId) === BROKEN)
        .filter((f) => !f.file || changed.has(this.at(f.file))).map((f) => ({ ...f, stale: true }));
      this.items.clear();
      const groups = new Map<string, Finding[]>();
      for (const f of [...kept, ...report.violations.map((v) => this.finding(v, "changes"))]) {
        const key = this.at(f.file);
        groups.set(key, [...(groups.get(key) ?? []), f]); // of two that are the same, the last one counts
      }
      for (const [key, found] of groups) this.put(key, found);
    }
    this.changed.fire();
  }

  /** These files were written, and not checked again. */
  staleIn(files: string[]): void {
    const keys = new Set(files.map((f) => this.at(f)));
    this.markStale((f) => keys.has(this.at(f.file)));
  }

  /** Something changed since these were found: all of them, or those ``which`` says. */
  markStale(which: (f: Finding) => boolean = () => true): void {
    let any = false;
    for (const [key, found] of this.items) {
      if (!found.some((f) => !f.stale && which(f))) continue;
      any = true;
      this.items.set(key, found.map((f) => (which(f) ? { ...f, stale: true } : f)));
    }
    if (any) this.changed.fire();
  }

  /** Whether something was found in a file, or in one below a folder of that name. */
  has(place: string): boolean {
    const key = this.at(place);
    return this.items.has(key) || [...this.items.keys()].some((k) => k.startsWith(`${key}/`));
  }

  /** The file is gone (deleted or renamed), and what was found in it with it. */
  remove(file: string): void {
    const key = this.at(file);
    const gone = [...this.items.keys()].filter((k) => k === key || k.startsWith(`${key}/`));
    for (const k of gone) this.items.delete(k);
    if (gone.length) this.changed.fire();
  }

  clear(): void {
    if (!this.items.size) return;
    this.items.clear();
    this.changed.fire();
  }

  of(file: string): Finding[] {
    return this.items.get(this.at(file)) ?? [];
  }

  get all(): Finding[] {
    return [...this.items.values()].flat().sort(byPlace);
  }

  get files(): string[] {
    return [...this.items.values()].map((found) => found[0].file).filter(Boolean);
  }

  counts(file?: string): { blocking: number; trial: number; stale: number } {
    const found = file === undefined ? this.all : this.of(file);
    return { blocking: found.filter((f) => f.severity === "blocking").length, trial: found.filter((f) => f.severity === "trial").length, stale: found.filter((f) => f.stale).length };
  }
}

export function byPlace(a: Finding, b: Finding): number {
  return a.file.localeCompare(b.file) || (a.line ?? 0) - (b.line ?? 0) || a.ruleId.localeCompare(b.ruleId);
}

export function group(findings: Finding[], by: GroupBy): Group[] {
  const out = new Map<string, Group>();
  const order = by === "severity" ? [...findings].sort((a, b) => a.severity.localeCompare(b.severity) || byPlace(a, b)) : by === "rule" ? [...findings].sort((a, b) => a.ruleId.localeCompare(b.ruleId) || byPlace(a, b)) : [...findings].sort(byPlace);
  for (const f of order) {
    const [key, label] = by === "severity" ? [f.severity, f.severity === "blocking" ? "Blocking" : "Trial"] : by === "rule" ? [f.ruleId, f.ruleId] : [f.file, f.file || "The change as a whole"];
    const g = out.get(key) ?? { key, label, items: [] };
    g.items.push(f);
    out.set(key, g);
  }
  return [...out.values()];
}

/** The finding after (or before) a place, going round at the end. */
export function neighbour(findings: Finding[], file: string, line: number, step: 1 | -1, fold = process.platform === "win32" || process.platform === "darwin"): Finding | undefined {
  const same = (f: string) => (fold ? f.toLowerCase() : f);
  const placed = findings.filter((f) => f.file).sort(byPlace);
  if (!placed.length) return undefined;
  const compare = (f: Finding) => f.file.localeCompare(file) * (same(f.file) === same(file) ? 0 : 1) || (f.line ?? 1) - line;
  return step === 1 ? (placed.find((f) => compare(f) > 0) ?? placed[0]) : (placed.filter((f) => compare(f) < 0).pop() ?? placed[placed.length - 1]);
}

/** Instructions to put a finding right, for a person or an agent. No code of the project's unless ``line`` is given. */
export function fixPrompt(f: Finding, options: { paths?: string[]; line?: string } = {}): string {
  const where = f.file ? `${f.file}${f.line ? `:${f.line}` : ""}` : "the change as a whole";
  return [
    `Fix a finding of this project's rules.`, ``, `Rule: ${f.ruleId} (${f.severity === "blocking" ? "blocking" : "on trial, it blocks nothing"})`, `Where: ${where}`,
    `What to do: ${f.message}`, ...(f.why ? [`Why the rule exists: ${f.why}`] : []), ...(options.paths?.length ? [`The rule is about: ${options.paths.join(", ")}`] : []),
    ...(options.line !== undefined ? [``, `The line now:`, "```", options.line, "```"] : []), ``,
    `Change only what this finding needs. Then run \`tiffinai check\` to see that it is gone.`,
  ].join("\n");
}

/** The edit for a finding's fix if the line still says what the engine checked, else undefined. ``text``: the line now. */
export function applicable(f: Finding, text: string | undefined): LineFix | undefined {
  return f.fix && !f.stale && f.file && f.line && text !== undefined && text === f.fix.before ? f.fix : undefined;
}
