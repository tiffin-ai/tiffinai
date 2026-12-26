// What the playground, the templates and the suggestions work out by themselves: reading what their pages send, with
// limits, and putting results into words. Without VS Code, so it can be tested on its own. Whether a rule matches is
// never decided here: that is the engine's answer.

import { sayOutcome, Tone } from "../checks/describe";
import { EMPTY_RULE, Example, Outcome, PlaygroundResult, readFields, Replay, RuleFields, RuleInfo, Suggestion, TemplateInfo, Violation } from "../engine/protocol";
import { count } from "../shared/util";
import { exampleFile } from "./builderModel";

/** What one test may hold: enough for an example, and what the engine takes for one (playground.py), so that the page can
 * say it next to the right file. `all` leaves room for the rule. */
export const LIMITS = { files: 20, path: 200, file: 100_000, all: 180_000, globs: 50, text: 4_000 } as const;
export const TEST_SECONDS = 30;
/** A file with drafts, in bytes. The engine takes 1 MB for the whole message. */
export const MAX_DRAFTS = 600_000;

export interface Play {
  rule: RuleFields;
  before: Record<string, string>; // the project's files before the change
  after: Record<string, string>; // after it: every file, also those that stay as they are
}
/** Something the page has to say next to a control: a key of RuleFields, "files", or "files.<n>.path|before|after". */
export interface Problem {
  ok: false;
  field: string;
  error: string;
}
export type Tested = Extract<PlaygroundResult, { ok: true }>;
export interface Run {
  play: Play;
  result: Tested;
}

/** A file's entry in a map that is keyed by file names, whatever they are called ("constructor" is a name like any other). */
const own = <T>(map: Record<string, T>, path: string): T | undefined => (Object.hasOwn(map, path) ? map[path] : undefined);
const isText = (value: unknown, max: number): value is string => typeof value === "string" && value.length <= max;

/** A short name from a page, such as a template's id, or "". */
export function readId(value: unknown): string {
  return isText(value, 200) ? value : "";
}

/** The rule as the page's form has it. */
export function readRule(raw: unknown): { ok: true; rule: RuleFields } | Problem {
  if (!raw || typeof raw !== "object" || Array.isArray(raw)) return { ok: false, field: "", error: "The rule could not be read." };
  const rule = readFields(raw);
  for (const [field, value] of Object.entries(rule)) {
    if (typeof value === "string" && value.length > LIMITS.text) return { ok: false, field, error: `This is too long: at most ${LIMITS.text.toLocaleString("en-US")} characters.` };
    if (Array.isArray(value) && (value.length > LIMITS.globs || value.some((v) => v.length > LIMITS.path))) return { ok: false, field,
      error: `At most ${LIMITS.globs} lines of ${LIMITS.path} characters each.` };
  }
  const lines = (list: string[]) => list.map((line) => line.trim()).filter(Boolean);
  return { ok: true, rule: { ...rule, paths: lines(rule.paths), require: rule.kind === "change" ? lines(rule.require) : [] } };
}

/** A file's name inside the example, with /, or why it can't be one. */
export function readPath(value: unknown): { ok: true; path: string } | { ok: false; error: string } {
  if (typeof value !== "string" || !value.trim()) return { ok: false, error: "Give the file a name, such as app/orders.py." };
  const path = value.trim().replace(/\\/g, "/").replace(/^(\.\/)+/, "");
  if (path.length > LIMITS.path) return { ok: false, error: `This name is too long: at most ${LIMITS.path} characters.` };
  if (/[\0-\x1f]/.test(path)) return { ok: false, error: "This name has a character that file names can't have." };
  if (path.startsWith("/") || /^[A-Za-z]:/.test(path) || path.split("/").includes("..")) return { ok: false, error: "Write the name from the project's top folder, such as app/orders.py." };
  if (path.endsWith("/") || path.split("/").includes("")) return { ok: false, error: "This is a folder. Give the name of a file in it." };
  return { ok: true, path };
}

/** A test as the page asks for it: the rule, and files as [{path, before, after}], where a `before` of null is a new file. */
export function readPlay(raw: Record<string, unknown>): { ok: true; play: Play } | Problem {
  const read = readRule(raw.rule);
  if (!read.ok) return read;
  if (!Array.isArray(raw.files) || !raw.files.length) return { ok: false, field: "files", error: "Add a file first: there is nothing to test." };
  if (raw.files.length > LIMITS.files) return { ok: false, field: "files", error: `At most ${LIMITS.files} files in one test.` };
  const before: Record<string, string> = Object.create(null), after: Record<string, string> = Object.create(null);
  let all = 0;
  for (const [n, entry] of raw.files.entries()) {
    const file = (entry && typeof entry === "object" ? entry : {}) as Record<string, unknown>;
    const name = readPath(file.path);
    if (!name.ok) return { ok: false, field: `files.${n}.path`, error: name.error };
    if (name.path in after) return { ok: false, field: `files.${n}.path`, error: "Another file has this name." };
    for (const side of ["before", "after"] as const) {
      const text = file[side];
      if (side === "before" && text === null) continue;
      if (typeof text !== "string") return { ok: false, field: `files.${n}.${side}`, error: "This text could not be read." };
      if (text.length > LIMITS.file) return { ok: false, field: `files.${n}.${side}`, error: `This is too much for an example: at most ${LIMITS.file.toLocaleString("en-US")} characters.` };
      all += text.length;
      (side === "before" ? before : after)[name.path] = text.replace(/\r\n?/g, "\n");
    }
  }
  if (all > LIMITS.all) return { ok: false, field: "files", error: `Together the files are too much for an example: at most ${LIMITS.all.toLocaleString("en-US")} characters.` };
  return { ok: true, play: { rule: read.rule, before: { ...before }, after: { ...after } } };
}

// --- what a playground starts with ----------------------------------------------------------------------------

export interface Start {
  id: string; // the example's, "" for a rule or template
  title: string;
  rule: RuleFields;
  before: Record<string, string>;
  after: Record<string, string>;
  fixed: Record<string, string> | null; // null: there is no fix to apply
  note: string; // what this example can't show, or where it comes from
}

export function startOf(e: Example): Start {
  return { id: e.id, title: e.title, rule: e.rule, before: e.before, after: { ...e.before, ...e.after },
    fixed: Object.keys(e.fixed).length ? { ...e.before, ...e.fixed } : null, note: e.limits };
}

/** A template's own example. It is tried as it would start here: on trial. */
export function startOfTemplate(t: TemplateInfo): Start {
  return {
    id: "", title: nameOf(t.id), rule: { ...t.rule, trial: true }, before: t.before, after: { ...t.before, ...t.bad },
    fixed: Object.keys(t.good).length ? { ...t.before, ...t.good } : null, note: t.limits,
  };
}

/** A rule of the project with a line it flagged, or with an empty file of a name it may be about. */
export function startOfRule(rule: RuleFields, found?: { file: string; text: string }): Start {
  const file = found?.file || exampleFile(rule.paths);
  return {
    id: "", title: rule.id, rule, before: found ? {} : { [file]: "" }, after: { [file]: found ? `${found.text}\n` : "" }, fixed: null,
    note: found ? "The example is the line this rule found last, on its own." : "Write the lines a change would add under After, then run the test.",
  };
}

/** The form of a rule the engine listed, for an engine that can't read it as one. */
export function fieldsOf(r: RuleInfo): RuleFields {
  return {
    ...EMPTY_RULE, id: r.id, description: r.description, why: r.why, paths: [...r.paths], kind: r.kind === "change" ? "change" : r.kind === "grep" ? "grep" : "guidance",
    pattern: r.pattern, require: [...r.require], message: r.message, trial: r.mode !== "block", owner: r.owner, review_by: r.review_by,
  };
}

/** Why a rule can't be tried on an example, or "". */
export function cantTry(r: RuleInfo): string {
  if (r.kind === "lint" || r.kind === "script") return `${r.id} runs a command, and the playground runs none. Check Changes runs it on your real change, once you have allowed it.`;
  if (r.kind === "guidance") return `${r.id} is guidance: agents are told about it, and nothing is checked, so there is nothing to test.`;
  return "";
}

/** "no-focused-tests" -> "No focused tests". */
export function nameOf(id: string): string {
  const words = id.replace(/[-_]+/g, " ").trim();
  return words.charAt(0).toUpperCase() + words.slice(1);
}

/** What a rule does, in one or two sentences. */
export function sayRule(r: RuleFields): string {
  const where = r.paths.length ? r.paths.join(", ") : "any file";
  const looks = r.literal ? `"${r.literal}" as written` : r.pattern ? `a match of ${r.pattern}` : "";
  const what = r.kind === "change"
    ? `Flags a change to ${where}${looks ? `, when a new line has ${looks},` : ""} that comes without a change to ${r.require.join(" or ") || "(say which file)"}.`
    : `Flags new lines with ${looks || "(say what to find)"} in ${where}.`;
  return `${what} ${r.trial ? "On trial: it reports, and blocks nothing." : "Blocking: a finding has to be fixed."}`;
}

// --- a result, in words ---------------------------------------------------------------------------------------

/** Only after these did the rule run, so only these can say that a finding is gone. */
const RAN: readonly Outcome[] = ["findings", "trial", "passed"];

export type ShownLine = { n: number; text: string; isNew: boolean; flagged: boolean; said: string } | { skipped: number };
export interface ShownRun {
  label: string;
  tone: Tone;
  verdict: string; // whether it would block
  summary: string; // why nothing was checked, in the engine's words; "" when the rule ran
  files: { path: string; status: string; lines: ShownLine[] }[];
  findings: { where: string; because: string; message: string; why: string; trial: boolean }[];
  ignored: { where: string; text: string; reason: string }[];
  changes: string[]; // compared with the run before
  warnings: string[];
}

const place = (file: string, line: number | null) => (file ? `${file}${line ? `, line ${line}` : ""}` : "The change as a whole");
const linesOf = (text: string): string[] => {
  const lines = text.split("\n");
  if (lines.length > 1 && lines[lines.length - 1] === "") lines.pop();
  return lines;
};

export function sayVerdict(result: Tested): string {
  if (!RAN.includes(result.outcome)) return "The rule did not check this change, so this is not a pass.";
  if (result.wouldBlock) return "This would block the change until it is fixed.";
  return result.violations.length ? "It would be reported, and nothing would be blocked: the rule is on trial." : "The rule ran and found nothing. Nothing would be blocked.";
}

const WHOLE = 200; // a file of up to this many lines is shown whole
const AROUND = 3;

/** The file after the change, with its new and flagged lines; of a long file only what is around them. */
export function shownLines(text: string, isNew: ReadonlySet<number>, said: ReadonlyMap<number, { text: string; flagged: boolean }>): ShownLine[] {
  const lines = linesOf(text);
  const near = (n: number) => {
    for (let i = n - AROUND; i <= n + AROUND; i++) if (isNew.has(i) || said.has(i)) return true;
    return false;
  };
  const out: ShownLine[] = [];
  let shown = 0;
  for (const [i, line] of lines.entries()) {
    const n = i + 1, last = out[out.length - 1];
    if (lines.length <= WHOLE || (near(n) && shown < WHOLE * 3)) {
      out.push({ n, text: line, isNew: isNew.has(n), flagged: !!said.get(n)?.flagged, said: said.get(n)?.text ?? "" });
      shown++;
    } else if (last && "skipped" in last) last.skipped++;
    else out.push({ skipped: 1 });
  }
  return out;
}

export function showRun(run: Run, before?: Run): ShownRun {
  const { play, result } = run, { label, tone } = sayOutcome(result.outcome);
  const files = Object.entries(play.after).map(([path, text]) => {
    const said = new Map<number, { text: string; flagged: boolean }>();
    for (const m of result.matches.filter((x) => x.file === path)) said.set(m.line, m.flagged ? { text: "matches",
      flagged: true } : { text: `matches, but does not count${m.reason ? `: ${m.reason}` : ""}`, flagged: false });
    for (const v of result.violations.filter((x) => x.file === path && x.line)) said.set(v.line as number, { text: v.message, flagged: true });
    return { path, status: own(play.before, path) === undefined ? "New file" : own(play.before, path) === text ? "Not changed" : "Changed",
      lines: shownLines(text, new Set(own(result.newLines, path) ?? []), said) };
  });
  const because = (v: Violation) => {
    const reason = result.matches.find((m) => m.file === v.file && m.line === v.line)?.reason;
    if (reason) return `It matches: ${reason}.`;
    return play.rule.kind === "change" ? `The change has this file, and none that matches ${play.rule.require.join(" or ")}.` : "";
  };
  return {
    label, tone, verdict: sayVerdict(result), summary: RAN.includes(result.outcome) ? "" : result.summary, files, warnings: result.warnings, changes: before ? compareRuns(before, run) : [],
    findings: result.violations.map((v) => ({ where: place(v.file, v.line), because: because(v), message: v.message, why: v.why || play.rule.why, trial: v.trial })),
    ignored: result.matches.filter((m) => !m.flagged).map((m) => ({ where: place(m.file, m.line), text: m.text, reason: m.reason })),
  };
}

const lineAt = (play: Play, v: Violation) => (v.line ? (linesOf(own(play.after, v.file) ?? "")[v.line - 1] ?? "") : "");
/** The engine cuts the text of a long line, and ends it with three dots. */
const sameLine = (sent: string, line: string) => sent.trim() === line || (sent.endsWith("...") && line.startsWith(sent.trim().slice(0, -3)));
const changed = (play: Play) => Object.keys(play.after).filter((path) => own(play.before, path) !== play.after[path]);

/** What is different from the run before, in sentences. A finding is only called gone when the rule ran again. */
export function compareRuns(before: Run, now: Run): string[] {
  const had = before.result.violations, has = now.result.violations;
  if (!RAN.includes(now.result.outcome)) return had.length ? ["The rule did not check the change this time, so this does not show that the finding is gone."] : [];
  const one = Object.keys({ ...before.play.after, ...now.play.after }).length === 1;
  const at = (v: Violation) => (v.line ? `line ${v.line}${one || !v.file ? "" : ` of ${v.file}`}` : v.file || "the change as a whole");
  const key = (run: Run, v: Violation) => `${v.file}\0${lineAt(run.play, v).trim()}`;
  const left = has.map((v) => key(now, v));
  const gone = had.filter((v) => {
    const i = left.indexOf(key(before, v));
    if (i >= 0) left.splice(i, 1);
    return i < 0;
  });
  const old = had.map((v) => key(before, v));
  const fresh = has.filter((v) => {
    const i = old.indexOf(key(now, v));
    if (i >= 0) old.splice(i, 1);
    return i < 0;
  });
  const out: string[] = [];
  for (const v of gone.slice(0, 5)) {
    const text = lineAt(before.play, v).trim();
    const ignored = now.result.matches.find((m) => !m.flagged && m.file === v.file && sameLine(m.text, text));
    if (now.play.rule.kind === "change") {
      const also = changed(now.play).filter((path) => !changed(before.play).includes(path));
      out.push(ignored?.reason ? `The finding is gone: ${ignored.reason}.` : `The finding is gone.${also.length ? ` The change now also has ${also.join(", ")}.` : ""}`);
      continue;
    }
    const there = v.line !== null && v.line <= linesOf(own(now.play.after, v.file) ?? "").length && !now.result.matches.some((m) => m.file === v.file && m.line === v.line);
    if (ignored) out.push(`The finding is gone: line ${ignored.line}${one ? "" : ` of ${v.file}`} still matches, but does not count${ignored.reason ? ` (${ignored.reason})` : ""}.`);
    else out.push(there ? `The finding is gone: ${at(v)} no longer matches.` : `The finding is gone: the line it was about${one || !v.file ? "" : ` in ${v.file}`} is not there any more.`);
  }
  if (gone.length > 5) out.push(`${count(gone.length - 5, "more finding is", "more findings are")} gone.`);
  for (const v of fresh.slice(0, 5)) out.push(`${had.length ? "New" : "Now there is a"} finding: ${at(v)}.`);
  if (fresh.length > 5) out.push(`${count(fresh.length - 5, "more new finding")}.`);
  if (!out.length) out.push(had.length ? "The same as before: the finding is still there." : "The same as before: no finding.");
  if (JSON.stringify(before.play.rule) !== JSON.stringify(now.play.rule)) out.push("The rule changed too since the last test.");
  return out;
}

/** The demo's steps, each done only when the checker's own answer said so: 0 a rule, 1 a change breaks it, 2 the fix is
 * to be applied, 3 it is gone. Gives the step that is next: 1 to 4. */
export function guideStep(before: number, result: Tested): number {
  if (result.violations.length) return 2;
  return before >= 2 && result.outcome === "passed" ? 4 : before;
}

// --- templates ------------------------------------------------------------------------------------------------

export interface ShownTemplate {
  id: string;
  name: string;
  description: string;
  stacks: string[];
  kind: "grep" | "change";
  paths: string[];
  why: string;
  message: string;
  limits: string;
  does: string;
  violation: { path: string; text: string }[];
  correction: { path: string; text: string }[];
  suggested: string;
  here: string; // how many files of this project it is about, "" when there is no project
  fits: boolean; // some are
  inProject: string;
}

export function showTemplate(t: TemplateInfo, project: boolean): ShownTemplate {
  const files = (texts: Record<string, string>) => Object.entries(texts).map(([path, text]) => ({ path, text }));
  return {
    id: t.id, name: nameOf(t.id), description: t.description, stacks: t.stacks, kind: t.rule.kind === "change" ? "change" : "grep", paths: t.rule.paths, why: t.why || t.rule.why,
    message: t.rule.message, limits: t.limits, does: sayRule({ ...t.rule, trial: true }), violation: files(t.bad), correction: files(t.good), suggested: project ? t.suggested : "",
    here: !project ? "" : t.matches ? `${count(t.matches, "file")} here ${t.matches === 1 ? "matches" : "match"} its paths` : "No file here matches its paths",
      fits: t.matches > 0, inProject: project ? t.inProject : "",
  };
}

/** What to know before a template's rule is added to a project where it is about nothing. */
export const NO_FILES_YET = "No file of this project matches its paths, so the rule would check nothing now. Customize it to name your own files.";

// --- suggestions ----------------------------------------------------------------------------------------------

export interface ShownSuggestion {
  id: string;
  quote: string;
  source: string;
  problem: string;
  flags: string;
  warnings: string[];
  file: string; // the rule file it would write
  text: string;
  noisy: boolean;
  evidence: string[]; // what past commits say
  examples: { commit: string; hits: string[] }[];
  added: boolean;
}

/** What the project's past says about a rule, without calling it good or bad. */
export function sayPast(past: Replay | null): string[] {
  if (!past) return ["Not tried on past commits, so nothing says how often it would fire."];
  const of = past.commits === 1 ? "the only commit" : `the last ${count(past.commits, "commit")}`;
  const out = past.commits ? [`It would have flagged ${past.flaggedTotal} of ${of}. ${past.relevant} touched files it is about.`] : [];
  if (past.today) out.push(`${count(past.today, "line")} in ${count(past.todayFiles, "file")} ${past.today === 1 ? "matches" : "match"} today.`);
  return [...out, ...past.notes];
}

export function showSuggestion(s: Suggestion, ruleIds: ReadonlySet<string>): ShownSuggestion {
  return {
    id: s.id, quote: s.quote, source: s.source, problem: s.problem || (s.rule ? "" : "The engine gave no rule for this draft."), flags: s.flags, warnings: s.warnings,
    file: s.id ? `.context/rules/${s.id}.md` : "", text: s.text, noisy: s.noisy, evidence: sayPast(s.past), added: !s.problem && ruleIds.has(s.id),
    examples: (s.past?.flagged ?? []).slice(0, 3).map((f) => ({ commit: `${f.commit.slice(0, 9)} ${f.day} ${f.subject}`,
      hits: f.hits.slice(0, 2).map((h) => `${h.file}${h.line ? `:${h.line}` : ""}  ${h.text.trim().slice(0, 160)}`) })),
  };
}
