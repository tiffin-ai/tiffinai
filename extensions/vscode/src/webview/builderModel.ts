// What the rule form needs without VS Code: reading its messages, turning the form into the fields the engine takes and
// back, first values from a file or a selection, and results in words. It also knows the settings a rule file can have,
// for completions and hovers. Whether a rule is right, and what it finds, only the engine says.

import { EMPTY_RULE, PlaygroundResult, Replay, RuleFields } from "../engine/protocol";
import { count, short } from "../shared/util";
import type { Row, State } from "./page";

// --- the form -------------------------------------------------------------------------------------------------

/** "command" is a choice the form explains and never saves: such a rule is written by hand. */
export type FormKind = RuleFields["kind"] | "command";

/** The form as its controls hold it: paths are the text that was typed. */
export interface Form {
  kind: FormKind;
  find: "literal" | "regex";
  literal: string;
  pattern: string;
  require: string;
  message: string;
  why: string;
  paths: string;
  id: string;
  idTyped: boolean; // false: the name is a suggestion, and follows what is typed elsewhere
  trial: boolean;
  description: string;
  text: string;
  owner: string;
  review_by: string;
  fix_find: string;
  fix_replace: string;
}

/** A change to try the rule on: one file before and after it, and the names of others it touches. */
export interface TestCase {
  file: string;
  before: string;
  after: string;
  others: string;
}

/** The longest text for each control. The page sets them too, so nobody meets them by surprise. */
export const LIMITS = {
  literal: 2_000, pattern: 5_000, require: 10_000, message: 2_000, why: 5_000, paths: 10_000, id: 200, description: 2_000, text: 50_000, owner: 300, review_by: 40,
  fix_find: 2_000, fix_replace: 2_000, file: 1_000, before: 200_000, after: 200_000, others: 10_000,
} as const;
type Limited = keyof typeof LIMITS;

const FORM_TEXTS = ["literal", "pattern", "require", "message", "why", "paths", "id", "description", "text", "owner", "review_by", "fix_find", "fix_replace"] as const;
const KINDS: readonly string[] = ["grep", "change", "guidance", "command"];

/** Texts of an object under ``names``, or undefined if one is missing, not a text or too long. */
function textsOf<K extends Limited>(raw: Record<string, unknown>, names: readonly K[]): Record<K, string> | undefined {
  const out = {} as Record<K, string>;
  for (const name of names) {
    const value = raw[name];
    if (typeof value !== "string" || value.length > LIMITS[name]) return undefined;
    out[name] = value;
  }
  return out;
}

export function readForm(raw: unknown): Form | undefined {
  if (!raw || typeof raw !== "object" || Array.isArray(raw)) return undefined;
  const f = raw as Record<string, unknown>;
  const texts = textsOf(f, FORM_TEXTS);
  if (!texts || typeof f.kind !== "string" || !KINDS.includes(f.kind) || (f.find !== "literal" && f.find !== "regex")) return undefined;
  if (typeof f.idTyped !== "boolean" || typeof f.trial !== "boolean") return undefined;
  return { ...texts, kind: f.kind as FormKind, find: f.find, idTyped: f.idTyped, trial: f.trial };
}

export function readTest(raw: unknown): TestCase | undefined {
  return raw && typeof raw === "object" && !Array.isArray(raw) ? textsOf(raw as Record<string, unknown>, ["file", "before", "after", "others"]) : undefined;
}

/** What the page may ask for. `seq` numbers the page's messages, and goes back with the answer. */
export type FromBuilder =
  | { type: "change" | "test" | "replay" | "save"; seq: number; round: number; form: Form; test: TestCase }
  | { type: "stop" | "restore" | "discard" | "handWritten" | "docs" | "openFile" };

const counts = (n: unknown): n is number => typeof n === "number" && Number.isSafeInteger(n) && n >= 0;

/** What to say about a message that can't be read because a text in it is too long; undefined if that is not why. */
export interface TooLong { type: "change" | "test" | "replay" | "save"; seq: number; field: string; text: string }
export function tooLong(raw: unknown): TooLong | undefined {
  const m = (raw ?? {}) as Record<string, unknown>;
  if ((m.type !== "change" && m.type !== "test" && m.type !== "replay" && m.type !== "save") || !counts(m.seq)) return undefined;
  const all = { ...(m.form as object), ...(m.test as object) } as Record<string, unknown>;
  const field = (Object.keys(LIMITS) as Limited[]).find((name) => typeof all[name] === "string" && (all[name] as string).length > LIMITS[name]);
  return field && { type: m.type, seq: m.seq, field, text: `This is too long for the form: it takes ${LIMITS[field].toLocaleString("en-US")} characters here.` };
}

/** Whether two forms look for the same thing in the same files: then what was found with one holds for the other. */
export function sameCheck(a: Form, b: Form): boolean {
  return (["kind", "find", "literal", "pattern", "require", "paths"] as const).every((name) => a[name] === b[name]);
}

export function readBuilderMessage(raw: unknown): FromBuilder | undefined {
  if (!raw || typeof raw !== "object") return undefined;
  const m = raw as Record<string, unknown>;
  switch (m.type) {
    case "change": case "test": case "replay": case "save": {
      const form = readForm(m.form), test = readTest(m.test);
      return form && test && counts(m.seq) && counts(m.round) ? { type: m.type, seq: m.seq, round: m.round, form, test } : undefined;
    }
    case "stop": case "restore": case "discard": case "handWritten": case "docs": case "openFile":
      return { type: m.type };
    default:
      return undefined;
  }
}

/** A form that was kept when its page was closed. */
export interface Kept {
  form: Form;
  test: TestCase;
  at: number;
  base: string; // the text of the rule file it was about, or ""
}
export function readKept(raw: unknown): Kept | undefined {
  if (!raw || typeof raw !== "object") return undefined;
  const k = raw as Record<string, unknown>;
  const form = readForm(k.form), test = readTest(k.test);
  return form && test && typeof k.at === "number" && typeof k.base === "string" ? { form, test, at: k.at, base: k.base } : undefined;
}

/** Globs from a text: one for each line, or separated by commas. A comma inside braces belongs to its glob. */
export function splitList(text: string): string[] {
  const out: string[] = [];
  let part = "", depth = 0;
  for (const c of `${text}\n`) {
    if (c === "\n" || c === "\r" || (c === "," && !depth)) {
      if (part.trim()) out.push(part.trim());
      part = "";
      depth = 0;
      continue;
    }
    if (c === "{") depth++;
    else if (c === "}") depth = Math.max(0, depth - 1);
    part += c;
  }
  return [...new Set(out)];
}

/** The form as the engine takes it. What the chosen kind has no use for stays out, though the page keeps it. */
export function fieldsOf(form: Form, id = form.id.trim()): RuleFields {
  const checked = form.kind === "grep" || form.kind === "change";
  return {
    ...EMPTY_RULE, id, kind: form.kind === "command" ? "guidance" : form.kind, why: form.why, paths: splitList(form.paths), description: form.description, text: form.text,
    owner: form.owner, review_by: form.review_by, trial: form.trial,
    literal: checked && form.find === "literal" ? form.literal : "", pattern: checked && form.find === "regex" ? form.pattern : "", message: checked ? form.message : "",
    require: form.kind === "change" ? splitList(form.require) : [], fix_find: form.kind === "grep" ? form.fix_find : "", fix_replace: form.kind === "grep" ? form.fix_replace : "",
  };
}

/** A rule as the form shows it. */
export function formOf(fields: Partial<RuleFields>, idTyped = !!fields.id): Form {
  const f = { ...EMPTY_RULE, ...fields };
  return {
    kind: f.kind, find: f.pattern && !f.literal ? "regex" : "literal", literal: f.literal, pattern: f.pattern, require: f.require.join("\n"), message: f.message, why: f.why,
    paths: f.paths.join("\n"), id: f.id, idTyped, trial: f.trial, description: f.description, text: f.text, owner: f.owner, review_by: f.review_by, fix_find: f.fix_find, fix_replace: f.fix_replace,
  };
}

// --- first values ---------------------------------------------------------------------------------------------

/** The files a rule from a selection in ``file`` is probably about: those of its kind in its top folder. */
export function pathsFor(file: string): string {
  const parts = file.split("/").filter(Boolean), name = parts[parts.length - 1] ?? "";
  if (!name) return "";
  const dot = name.lastIndexOf(".");
  if (dot <= 0) return plain(file) ? file : `**/*`; // Dockerfile, .env: that file itself
  const ending = name.slice(dot);
  if (!plain(ending)) return "**/*";
  const top = parts.length > 1 && plain(parts[0]) ? `${parts[0]}/` : "";
  return `${top}**/*${ending}`;
}

/** Whether a name can stand in a glob and in a list of globs as it is. */
const plain = (name: string): boolean => !/[*?{},!\n]/.test(name);

/** A file a rule with these paths could be about, for the test's first value. The engine says whether it is. */
export function exampleFile(paths: string[]): string {
  const glob = paths[0];
  if (!glob) return "src/example.py";
  return glob.replace(/\\/g, "/").replace(/^(\.\/)+/, "").replace(/\{([^},]*)[^}]*\}/g, "$1").replace(/\*\*\//g, "").replace(/\*\*/g, "example").replace(/\*+/g, "example").replace(/\?/g, "x");
}

const slug = (text: string): string => text.toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-+|-+$/g, "").slice(0, 50).replace(/-+$/, "");
const words = (text: string, n: number): string => slug(text.trim().split(/\s+/).filter((w) => !/^(a|an|the|to|in|of|for|and|please|with|is|it|every|all)\W*$/i.test(w)).slice(0, n).join(" "));
/** The last part of a glob that names something: "models" of app/**\/models.py. */
const named = (glob: string): string => slug((glob.split("/").filter((p) => /[a-z0-9]/i.test(p) && !/^\*+(\.|$)/.test(p)).pop() ?? "").replace(/\.\w+$/, ""));

/** A name for a rule from what is in the form so far, where the engine has none to suggest or suggests one that is taken. */
export function suggestId(form: Form): string {
  if (form.kind === "change") {
    const [about, wanted] = [named(splitList(form.paths)[0] ?? ""), named(splitList(form.require)[0] ?? "")];
    if (about && wanted) return `${about}-needs-${wanted}`;
    if (wanted) return `needs-${wanted}`;
  }
  if (form.kind === "grep" && form.find === "literal") {
    const name = slug(form.literal.split("(")[0]);
    if (name) return `no-${name}`;
  }
  return words(form.kind === "guidance" ? form.description || form.text || form.why : form.message || form.description, 5) || "new-rule";
}

/** ``id``, or the first of id-2, id-3, … that no rule has. */
export function freeId(id: string, taken: Iterable<string>): string {
  const used = new Set([...taken].map((t) => t.toLowerCase()));
  if (!used.has(id.toLowerCase())) return id;
  const numbered = /^(.+)-(\d{1,3})$/.exec(id), stem = (numbered?.[1] ?? id).slice(0, 58) || "rule";
  for (let n = numbered ? Number(numbered[2]) + 1 : 2; ; n++) if (!used.has(`${stem}-${n}`.toLowerCase())) return `${stem}-${n}`;
}

/** The names that are taken: rules' ids, and the names of their files, which a new file must not have either. */
export function takenIds(rules: { id: string; source: string }[], broken: Record<string, string> = {}): string[] {
  const file = (source: string) => source.replace(/^.*\//, "").replace(/\.md$/, "");
  return [...rules.flatMap((r) => [r.id, file(r.source)]), ...Object.keys(broken).map(file)];
}

/** Files by their path, or the text of one file. */
export type Files = string | Record<string, string>;

/** A test for the form from an example: the file that changes, and the names of the others that do. */
export function testOf(example: { before?: Files; after?: Files; file?: string } | undefined, paths: string[]): TestCase {
  const file = example?.file ?? "";
  const files = (f: Files | undefined, name: string) => (typeof f === "string" ? (f ? { [name]: f } : {}) : f ?? {});
  const name = file || (typeof example?.after === "string" || !example?.after ? exampleFile(paths) : "");
  const before = files(example?.before, name) as Record<string, string>, after = files(example?.after, name) as Record<string, string>;
  const changed = Object.keys(after).filter((f) => after[f] !== before[f]);
  const main = file || changed[0] || name;
  return { file: main, before: before[main] ?? "", after: after[main] ?? "", others: changed.filter((f) => f !== main).join("\n") };
}

/** A test as the engine takes it: whole files by path, before and after the change. */
export function filesOf(test: TestCase): { before: Record<string, string>; after: Record<string, string> } {
  const name = cleanPath(test.file), whole = (text: string) => (text.endsWith("\n") ? text : `${text}\n`);
  const after: Record<string, string> = { [name]: whole(test.after) };
  for (const other of splitList(test.others).map(cleanPath)) if (other !== name) after[other] = "changed\n";
  return { before: test.before.trim() ? { [name]: whole(test.before) } : {}, after };
}
const cleanPath = (path: string): string => path.trim().replace(/\\/g, "/").replace(/^(\.\/)+/, "");

// --- order ----------------------------------------------------------------------------------------------------

/** Runs one thing at a time, and of what is asked for meanwhile only the newest. The engine answers in order, so asking
 * it about every step of a fast typist would leave the answer that counts at the end of a queue. ``run`` gets a function
 * that says whether something newer is waiting: then its answer is out of date, and must not be shown. */
export class Newest<T> {
  private waiting?: { value: T };
  private running = false;

  constructor(private run: (value: T, outdated: () => boolean) => Promise<void>) {}

  push(value: T): void {
    this.waiting = { value };
    if (!this.running) void this.drain();
  }

  /** Forget what waits, and call what runs out of date. */
  clear(): void {
    this.waiting = undefined;
    this.epoch++;
  }
  private epoch = 0;

  private async drain(): Promise<void> {
    this.running = true;
    while (this.waiting) {
      const { value } = this.waiting, epoch = this.epoch;
      this.waiting = undefined;
      await this.run(value, () => !!this.waiting || this.epoch !== epoch).catch(() => undefined); // `run` says its own errors
    }
    this.running = false;
  }
}

// --- texts ----------------------------------------------------------------------------------------------------

/** The same text whatever its line endings, and with or without a byte order mark. */
export const normal = (text: string): string => text.replace(/^\uFEFF/, "").replace(/\r\n?/g, "\n");

/** The smallest single replacement that turns ``before`` into ``after``, as offsets, so that cursors and folds stay. */
export function minimalEdit(before: string, after: string): { start: number; end: number; text: string } {
  const most = Math.min(before.length, after.length);
  let start = 0;
  while (start < most && before[start] === after[start]) start++;
  if (start && before[start - 1] === "\r") start--; // never between \r and \n
  let tail = 0;
  while (tail < most - start && before[before.length - 1 - tail] === after[after.length - 1 - tail]) tail++;
  if (tail && before[before.length - tail] === "\n" && before[before.length - tail - 1] === "\r") tail--;
  return { start, end: before.length - tail, text: after.slice(start, after.length - tail) };
}

const modeOf = (f: RuleFields): "blocking" | "on trial" | "guidance" => (f.kind === "guidance" ? "guidance" : f.trial ? "on trial" : "blocking");

/** What a change to an existing rule means beyond its text, for the question before it is saved. */
export function sayChange(before: RuleFields, after: RuleFields): string {
  const was = modeOf(before), is = modeOf(after);
  if (was === "blocking" && is === "on trial") return "This rule blocks today. After this change it only reports: it stops nobody.";
  if (was !== "guidance" && is === "guidance") return `This rule is a check today${was === "blocking" ? ", and it blocks" : ""}. After this change nothing is checked: it is only text for agents.`;
  return is === "blocking" && was !== "blocking" ? "After this change a finding of this rule fails tiffinai check, and every pull request that runs it." : "";
}

// --- results in words -----------------------------------------------------------------------------------------

export interface TestView {
  state: State;
  headline: string;
  summary: string;
  rows: Row[];
  marks: Record<number, string>; // lines of the code after the change, with what the rule says there
  warnings: string[];
}

/** What came of trying a rule on an example. Only an example: nothing here says that the project was checked. */
export function testView(result: PlaygroundResult & { ok: true }, file: string): TestView {
  const name = cleanPath(file);
  const ignored = result.matches.filter((m) => !m.flagged);
  const marks: Record<number, string> = {};
  for (const v of result.violations) if (v.line && v.file === name) marks[v.line] = v.message;
  const rows: Row[] = [
    ...result.violations.map((v): Row => ({ label: v.file ? `${v.file}${v.line ? `:${v.line}` : ""}` : "The change as a whole", state: result.wouldBlock ? "problem" : "warning", stateText: "flagged", detail: v.message })),
    ...ignored.map((m): Row => ({ label: `${m.file || name}${m.line ? `:${m.line}` : ""}`, state: "neutral", stateText: "matched, not flagged", detail: short(m.text, 200), hint: m.reason || undefined })),
  ];
  const [state, headline] = ((): [State, string] => {
    if (result.violations.length) return result.wouldBlock ? ["problem", "Flagged. This change would be blocked."] : ["warning", "Flagged. The rule is on trial, so it would block nothing."];
    if (result.outcome === "passed") return ["info", ignored.length ? `Nothing flagged. ${count(ignored.length, "line")} matched and ${ignored.length === 1 ? "was" : "were"} left out: see why below.` : "Nothing flagged: the rule ran, and no new line matches."];
    if (result.outcome === "not_applicable") return ["neutral", `Not checked: the rule is not about ${name || "this file"}. Compare the file's path with the rule's.`];
    if (result.outcome === "no_changes") return ["neutral", "Not checked: the code is the same before and after, so there is no new line."];
    if (result.outcome === "no_rules") return ["neutral", "Not checked: this rule has no check."];
    return ["neutral", "Not checked."];
  })();
  // The engine's own sentence is written for a project: it is only needed where the headline doesn't say it all.
  const summary = result.violations.length || result.outcome === "passed" ? "" : result.summary;
  return { state, headline, summary, rows, marks, warnings: result.warnings.map((w) => `In this example: ${w}`) };
}

export interface ReplayView {
  state: State;
  headline: string;
  stats: { label: string; value: string; note?: string }[];
  examples: Row[];
  more: string; // how many are not shown
  notes: string[]; // what it can't tell
}

const SHOWN_COMMITS = 50, SHOWN_LINES = 5;
export const REPLAY_BADGE = "Simulation on past commits";
export const REPLAY_MEANS = "Nobody has judged these matches, so they give no false-positive rate. The newest commits come first, with up to 5 lines of each.";

/** What a replay can't tell, for a tiffinai before 0.15, which gives only the numbers. */
function limitsOf(r: Replay): string[] {
  const notes = ["Only the lines each commit added are looked at, and no merges."];
  if (!r.commits) notes.unshift("There are no commits to try it on yet.");
  else if (!r.relevant) notes.unshift("No commit touched the files it is about, so this says nothing about the rule yet.");
  else if (!r.flaggedTotal) notes.unshift("Either nobody did this, or the rule misses it. Try it on a line you know is wrong.");
  else if (r.whole) notes.unshift("Each commit is judged on its own. If the other file usually comes in a later commit of the same pull request, those commits look worse here than they will in a pull request.");
  if (r.flaggedTotal) notes.unshift(`These are ${r.whole ? "commits" : "lines"} that match, not proven mistakes. Read them before the rule may block.`);
  if (r.today) notes.push("Lines that match today are left alone: only new lines are checked.");
  return notes;
}

/** What a rule would have said about past commits, with the numbers the engine gave and no others. */
export function replayView(r: Replay): ReplayView {
  const last = r.commits === 1 ? "the only commit" : `the last ${count(r.commits, "commit")}`;
  const lines = r.whole ? "" : ` (${count(r.linesTotal, "line")})`;
  const headline = !r.commits ? "There were no past commits to look at." : `It would have flagged ${r.flaggedTotal.toLocaleString("en-US")} of ${last}${r.flaggedTotal ? lines : ""}.`;
  const shown = r.flagged.slice(0, SHOWN_COMMITS);
  return {
    state: r.flaggedTotal ? "warning" : "neutral", headline,
    stats: [
      { label: "Commits examined", value: r.commits.toLocaleString("en-US"), ...(r.asked > r.commits && r.commits ? { note: "all there are" } : {}) },
      { label: "Would have been flagged", value: r.flaggedTotal.toLocaleString("en-US") },
      ...(r.whole ? [] : [{ label: "Lines flagged", value: r.linesTotal.toLocaleString("en-US") }]),
      { label: "Touched its files", value: r.relevant.toLocaleString("en-US") },
      ...(r.whole ? [] : [{ label: "Lines that match today", value: r.today.toLocaleString("en-US"), ...(r.today ? { note: `in ${count(r.todayFiles, "file")}` } : {}) }]),
    ],
    examples: shown.map((f): Row => ({
      label: short(f.subject, 120) || f.commit.slice(0, 9), meta: [f.commit.slice(0, 9), f.day].filter(Boolean).join(" · "),
      detail: [...f.hits.slice(0, SHOWN_LINES).map((h) => `${h.file}${h.line ? `:${h.line}` : ""}: ${short(h.text, 160)}`), ...(f.hits.length > SHOWN_LINES ? [`and ${f.hits.length - SHOWN_LINES} more`] : [])].join("\n"),
    })),
    more: r.flaggedTotal > shown.length ? `${count(r.flaggedTotal - shown.length, "older commit is", "older commits are")} not listed.` : "", notes: r.notes.length ? r.notes : limitsOf(r),
  };
}

// --- rule files -----------------------------------------------------------------------------------------------

export interface Setting {
  doc: string;
  values?: Record<string, string>; // the only ones allowed, each with what it means
  insert?: string; // a snippet for its value
}

/** The settings above a rule's text, as src/tiffinai/chunk.py reads them and docs/rules.md explains them. */
export const SETTINGS: Record<string, Setting> = {
  id: { doc: "The rule's name: lowercase letters, digits and dashes. Findings show it. No two rules can have the same one.", insert: " ${1:use-clock}" },
  description: { doc: "What the rule says, in one line. An agent's task is compared with these words.", insert: " $0" },
  type: { doc: "What kind of text this is. Default: rule.", values: { rule: "Something to follow", concept: "How something works", procedure: "Steps to take", reference: "Facts to look up" } },
  scope: { doc: "Whether the text goes with the files in `paths`, or with every task. Default: path if there are paths, else global.", values: { path: "Sent when an agent works on files in `paths`", global: "Sent on every task" } },
  priority: { doc: "Which rules agents get first when not all fit. Default: should.", values: { must: "Sent first", should: "The default", info: "Sent last" } },
  tags: { doc: "Words that a task may use for this. They help to find the rule.", insert: " [$0]" },
  paths: { doc: "The files the rule is about: globs from the project's top folder, with `**`, `*`, `?` and `{a,b}`. A check without paths is about every text file.", insert: ' ["${1:src/**/*.py}"]' },
  links: { doc: "The ids of rules that belong with this one.", insert: " [$0]" },
  why: { doc: "Why the rule exists. Shown with every finding, so write it for someone who has never seen the project.", insert: " $0" },
  owner: { doc: 'Who answers for the rule: a person such as "@ana", or a team. A name that starts with @ needs quotes.', insert: ' "$0"' },
  review_by: { doc: "The date (YYYY-MM-DD) by which someone should look at the rule again. After it the rule still works, and tiffinai doctor lists it.", insert: " $0" },
  visibility: { doc: "Whether tiffinai export writes the rule into other tools' files. Default: public.", values: { public: "Exported", private: "Left out of exports" } },
  enforce: { doc: "How code checks the rule. Without it, the rule is guidance: text for agents, and nothing is checked." },
};

export const ENFORCE: Record<string, Setting> = {
  kind: {
    doc: "What the check does.",
    values: {
      grep: "New lines must not match `pattern`", change: "When files in `paths` change, a file in `require` must change too",
      lint: "Runs `cmd`, such as your linter. Each person allows it with tiffinai approve", script: "Runs `cmd`, a script of yours. Each person allows it with tiffinai approve",
    },
  },
  pattern: { doc: "A Python regular expression that new lines must not match, one line at a time. Put it in single quotes: in double quotes every backslash has to be doubled.", insert: " '$0'" },
  cmd: { doc: "The command to run. Any exit code but 0 is a problem. `{files}` becomes the changed files the rule is about. It never runs before someone allows it with tiffinai approve.", insert: " $0" },
  require: { doc: "For kind: change. The files that must change too: globs, and one that matches is enough.", insert: ' ["${1:migrations/**}"]' },
  message: { doc: "What to do instead. Shown at the line.", insert: " $0" },
  fix: { doc: "For kind: grep. A plain swap to offer in the editor: `find` must be on the flagged line exactly once, and becomes `replace`. It is never applied by itself.", insert: " {find: \"$1\", replace: \"$2\"}" },
  mode: { doc: "Whether a finding stops anyone. Default: block. Start on trial.", values: { trial: "Reports what it finds, blocks nothing", block: "A finding fails tiffinai check, and pull requests that run it" } },
};

/** Which command kinds, so that a rule of them is written by hand and allowed in a terminal. */
export const RUNS_COMMAND: readonly string[] = ["lint", "script"];

/** Where a rule file's settings end: the line of the closing ---. -1 if it has none (yet). */
export function settingsEnd(lines: string[]): number {
  if (!lines.length || normal(lines[0]).trim() !== "---") return -1;
  const end = lines.findIndex((l, i) => i > 0 && l.trim() === "---");
  return end < 0 ? lines.length : end;
}

export interface Spot {
  settings: Record<string, Setting>; // those that can stand here
  key: string; // whose value it is, or "" where a key goes
  prefix: string; // what is typed of the key or the value
  used: string[]; // keys that are there already
}

/** What belongs at a place in a rule file, or undefined below the settings. ``column`` counts from 0. */
export function spotAt(lines: string[], line: number, column: number): Spot | undefined {
  const end = settingsEnd(lines);
  if (end < 0 || line < 1 || line >= end) return undefined;
  const before = lines[line].slice(0, column);
  if (/^\s*#/.test(before)) return undefined;
  // enforce on one line: {kind: grep, …}. Between quotes nothing is offered: that is somebody's text.
  const flow = /^enforce:\s*\{(.*)$/.exec(before);
  if (flow) {
    if ((flow[1].match(/["']/g) ?? []).length % 2) return undefined;
    const part = (flow[1].split(",").pop() ?? "").trimStart(), value = /^([a-z_]+):\s*(.*)$/.exec(part);
    const used = [...lines[line].matchAll(/[{,]\s*([a-z_]+):/g)].map((m) => m[1]);
    return value ? { settings: ENFORCE, key: value[1], prefix: value[2], used } : { settings: ENFORCE, key: "", prefix: part, used };
  }
  const indented = /^\s/.test(lines[line]) || (/^\s*$/.test(lines[line]) && column > 0);
  let parent = "";
  if (indented) for (let i = line - 1; i > 0 && !parent; i--) if (/^\S/.test(lines[i])) parent = /^([a-z_]+)\s*:/.exec(lines[i])?.[1] ?? "?";
  if (indented && parent !== "enforce") return undefined;
  const settings = indented ? ENFORCE : SETTINGS;
  const indent = (l: string) => l.length - l.trimStart().length, first = indented ? lines[lineOfSetting(lines, "enforce") + 1] : "";
  if (indented && first.trim() && lines[line].trim() && indent(lines[line]) > indent(first)) return undefined; // inside fix:, or a list
  const from = indented ? lineOfSetting(lines, "enforce") + 1 : 1;
  const stop = indented ? lines.slice(0, end).findIndex((l, i) => i > from && /^\S/.test(l)) : -1;
  const inside = lines.slice(from, stop < 0 ? end : stop).filter((l, i) => from + i !== line && indent(l) === (indented ? indent(first) : 0));
  const used = inside.map((l) => /^\s*([a-z_]+)\s*:/.exec(l)?.[1]).filter((k): k is string => !!k);
  const value = /^\s*([a-z_]+)\s*:\s*(.*)$/.exec(before);
  return value ? { settings, key: value[1], prefix: value[2], used } : { settings, key: "", prefix: before.trimStart(), used };
}

/** The setting whose name is at a place, and where the name stands. */
export function settingAt(lines: string[], line: number, column: number): { name: string; setting: Setting; start: number; end: number } | undefined {
  const end = settingsEnd(lines);
  if (end < 0 || line < 1 || line >= end) return undefined;
  for (const m of lines[line].matchAll(/(^\s*|[{,]\s*)([a-z_]+)(?=\s*:)/g)) {
    const start = m.index + m[1].length, stop = start + m[2].length;
    if (column < start || column > stop) continue;
    const spot = spotAt(lines, line, start), setting = spot && Object.prototype.hasOwnProperty.call(spot.settings, m[2]) ? spot.settings[m[2]] : undefined;
    return setting && { name: m[2], setting, start, end: stop };
  }
  return undefined;
}

/** The line of a setting, or -1. ``name`` may be "enforce.kind". */
export function lineOfSetting(lines: string[], name: string): number {
  const end = settingsEnd(lines), [top, inner] = name.split(".");
  if (end < 0) return -1;
  const at = lines.findIndex((l, i) => i > 0 && i < end && new RegExp(`^${top}\\s*:`).test(l));
  if (at < 0 || !inner) return at;
  if (new RegExp(`[{,]\\s*${inner}\\s*:`).test(lines[at])) return at;
  for (let i = at + 1; i < end && !/^\S/.test(lines[i]); i++) if (new RegExp(`^\\s+${inner}\\s*:`).test(lines[i])) return i;
  return -1;
}

/** The line to show a problem of a rule file on: that of the setting it starts by naming, if it does, else the first. */
export function lineOfProblem(lines: string[], problem: string): number {
  const about = /^chunk id\b/.test(problem) ? "id" : /^(grep|change) pattern\b/.test(problem) ? "enforce.pattern" : /^(grep|change|lint|script) enforcement\b/.test(problem) ? "enforce.kind" : problem;
  const first = /^(?:enforce\.)?([a-z_]+)/.exec(about)?.[0] ?? "";
  const inner = first.replace(/^enforce\./, "");
  const known = Object.prototype.hasOwnProperty.call(ENFORCE, inner) ? `enforce.${inner}` : Object.prototype.hasOwnProperty.call(SETTINGS, first) ? first : "";
  return known ? Math.max(0, lineOfSetting(lines, known)) : 0;
}

/** A rule file to fill in, as a snippet: ``${1:…}`` marks what to change. */
export const SKELETONS: { label: string; detail: string; body: string }[] = [
  {
    label: "Rule: prevent a pattern", detail: "New lines must not match a regular expression",
    body: "---\nid: ${1:use-clock}\ndescription: ${2:Use clock.now() for timestamps}\npaths: [\"${3:src/**/*.py}\"]\nwhy: ${4:Tests freeze the clock.}\nenforce:\n  kind: grep\n  pattern: '${5:datetime\\\\.now\\\\(}'\n  message: ${6:Use clock.now().}\n  mode: trial\n---\n${0:What agents are told.}\n",
  },
  {
    label: "Rule: require another file to change", detail: "When these files change, one of those must change too",
    body: "---\nid: ${1:models-need-migrations}\ndescription: ${2:A model change comes with its migration}\npaths: [\"${3:app/**/models.py}\"]\nwhy: ${4:A model without a migration breaks the next deploy.}\nenforce:\n  kind: change\n  require: [\"${5:app/**/migrations/**}\"]\n  message: ${6:Add the migration.}\n  mode: trial\n---\n${0:What agents are told.}\n",
  },
  {
    label: "Rule: guidance for agents", detail: "Text only, nothing is checked",
    body: "---\nid: ${1:small-functions}\ndescription: ${2:Keep functions small}\npaths: [\"${3:src/**}\"]\nwhy: ${4:Small functions are easier to change safely.}\n---\n${0:What agents are told.}\n",
  },
];

/** A rule that runs a command, for the person who will read that command: written by hand, never by the form. */
export function commandRule(id: string): string {
  return [
    "---", `id: ${id}`, "description: New code passes the linter", 'paths: ["src/**/*.py"]', "why: Say why it matters. It is shown with every finding.", "enforce:", "  kind: lint",
    "  # {files} becomes the changed files. Print problems as file:12: message, so that each is shown at its line.", "  cmd: ruff check --output-format concise {files}",
    "  # It runs only for people who read it and allowed it: tiffinai approve, in a terminal.",
    "  message: Fix what the linter reports.", "  mode: trial", "---", "Say what agents should know about this check.", "",
  ].join("\n");
}
