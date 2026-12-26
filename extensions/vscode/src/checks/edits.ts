// Which of the fixes that rules define may be applied right now, and what is made of a finding to copy or to click.
// A fix is one whole line for another, checked by the engine. It is applied only where that line still is what was
// checked: nothing here guesses an edit. Plain Node.

import { LineFix } from "../engine/protocol";
import { count } from "../shared/util";
import { applicable, byPlace, Finding } from "./findings";

/** A file as it is in the editor right now. */
export interface Text {
  lines: number;
  line: (n: number) => string; // 1-based, without its line break
  changed: boolean; // edited since it was checked, so its lines may have moved
}

/** Why a fix is not applied. */
export type Refusal = "noFix" | "noLine" | "outside" | "unreadable" | "stale" | "done" | "changed" | "unsure" | "sameLine";
export type Judged = { fix: LineFix; refused?: undefined } | { fix?: undefined; refused: Refusal };

/** Whether a finding's fix may be applied to the file as it is now. */
export function judge(f: Finding, text: Text | "outside" | "unreadable"): Judged {
  if (!f.fix) return { refused: "noFix" };
  if (!f.file || !f.line) return { refused: "noLine" };
  if (typeof text === "string") return { refused: text };
  if (f.stale) return { refused: "stale" };
  const now = f.line <= text.lines ? text.line(f.line) : undefined;
  if (now === f.fix.after) return { refused: "done" };
  const fix = applicable(f, now);
  if (!fix) return { refused: "changed" };
  // In an edited file an equal line can have moved to where the flagged one was. If there is only one, it is that one.
  if (text.changed && repeated(text, fix.before)) return { refused: "unsure" };
  return { fix };
}

function repeated(text: Text, line: string): boolean {
  let n = 0;
  for (let i = 1; i <= text.lines && n < 2; i++) if (text.line(i) === line) n++;
  return n > 1;
}

export interface Planned {
  finding: Finding;
  fix: LineFix;
}
export interface LeftOut {
  finding: Finding;
  why: Refusal;
}

/** The fixes that can be applied together, at most one for each line, and why the others are left out. When two rules
 * would change one line differently, the blocking one goes first and the other waits for the next check. */
export function plan(findings: Finding[], textOf: (file: string) => Text | "outside" | "unreadable"): { edits: Planned[]; leftOut: LeftOut[] } {
  const edits = new Map<string, Planned>();
  const leftOut: LeftOut[] = [];
  const once = [...new Map(findings.map((f) => [f.key, f])).values()];
  for (const finding of once.sort((a, b) => a.severity.localeCompare(b.severity) || byPlace(a, b))) {
    const judged = judge(finding, finding.fix && finding.file ? textOf(finding.file) : "unreadable");
    if (!judged.fix) {
      leftOut.push({ finding, why: judged.refused });
      continue;
    }
    const at = `${finding.file}\0${finding.line}`, taken = edits.get(at);
    if (!taken) edits.set(at, { finding, fix: judged.fix });
    else if (taken.fix.after !== judged.fix.after) leftOut.push({ finding, why: "sameLine" }); // else the same edit solves both
  }
  return { edits: [...edits.values()].sort((a, b) => byPlace(a.finding, b.finding)), leftOut };
}

/** Why one fix is not applied, as a sentence. */
export function sayRefusal(why: Refusal): string {
  switch (why) {
    case "noFix": return "Its rule defines no fix.";
    case "noLine": return "The finding names no line to change.";
    case "outside": return "Its file is not in the project.";
    case "unreadable": return "Its file could not be read.";
    case "stale": return "The finding is out of date: something changed since it was checked.";
    case "done": return "The line already says what the fix would make of it.";
    case "changed": return "The line is not what it was when it was checked.";
    case "unsure": return "The file was edited since it was checked, and it has this line more than once.";
    case "sameLine": return "Another fix changes the same line.";
  }
}

const FEW: Record<Refusal, string> = {
  noFix: "whose rule defines no fix", noLine: "without a line", outside: "outside the project", unreadable: "in a file that can't be read",
  stale: "out of date", done: "fixed already", changed: "on a line that changed since the check", unsure: "on a line that may have moved",
  sameLine: "on a line that another fix changes",
};

/** How many fixes were left out, and why. "" when none was. */
export function sayLeftOut(leftOut: LeftOut[]): string {
  if (!leftOut.length) return "";
  const by = (Object.keys(FEW) as Refusal[]).map((why) => ({ why, n: leftOut.filter((l) => l.why === why).length })).filter((x) => x.n);
  if (by.length === 1) return `Left out: ${count(by[0].n, "finding")} ${FEW[by[0].why]}.`;
  return `Left out: ${count(leftOut.length, "finding")} (${by.map((x) => `${x.n} ${FEW[x.why]}`).join(", ")}).`;
}

// --- a finding to copy ------------------------------------------------------------------------------------------

export const placeOf = (f: Finding): string => (f.file ? `${f.file}${f.line ? `:${f.line}` : ""}` : "the change as a whole");
export const modeOf = (f: Finding): string => (f.severity === "blocking" ? "Blocking" : "On trial, it blocks nothing");

/** The finding as a block of text. ``title``: what the rule is about; ``found``: the line of code, if it is known. */
export function findingText(f: Finding, more: { title?: string; found?: string } = {}): string {
  const title = more.title && more.title !== f.message ? more.title : "";
  return [
    ...(title ? [title, ``] : []), placeOf(f), ``,
    ...(more.found?.trim() ? [`Found:`, more.found.trim(), ``] : []),
    title || more.found?.trim() ? `Expected:` : `What to do:`, f.message, ``,
    ...(f.why ? [`Why:`, f.why, ``] : []),
    `Rule: ${f.ruleId}`, `Mode: ${modeOf(f)}`, ...(f.owner ? [`Owner: ${f.owner}`] : []),
    ...(f.stale ? [`Out of date: something changed since this was checked.`] : []),
  ].join("\n");
}

/** What to do about it, and nothing of the project's code. */
export function fixInstructions(f: Finding): string {
  return [
    `${placeOf(f)}: ${f.message}`, ...(f.why ? [`Why: ${f.why}`] : []), `Rule: ${f.ruleId} (${f.severity === "blocking" ? "blocking" : "on trial"})`,
    `Then run \`tiffinai check\` to see that it is gone.`,
  ].join("\n");
}

// --- links and what they show -------------------------------------------------------------------------------------

/** A link in a hover that runs one of our commands. A finding's key holds whatever a rule's message says, so nothing of
 * it may end the link early, or change when VS Code decodes it more than once. */
export function commandLink(command: string, ...args: unknown[]): string {
  const json = JSON.stringify(args).replace(/%/g, "\\u0025");
  return `command:${command}?${encodeURIComponent(json).replace(/[()'!*~]/g, (c) => `%${c.charCodeAt(0).toString(16).toUpperCase()}`)}`;
}

/** Text with whatever hides or reorders it written out, as `tiffinai approve` does: a command has to be what you see. */
export function visible(text: string): string {
  return text.replace(/[^\P{C}\n\t]/gu, (c) => `\\u${(c.codePointAt(0) as number).toString(16).padStart(4, "0")}`);
}
