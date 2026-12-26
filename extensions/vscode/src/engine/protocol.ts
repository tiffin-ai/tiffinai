// What the engine answers, as types, and readers that check each answer before the extension uses it. An answer that
// is not what docs/engine.md says becomes an EngineError, never a view with half of the truth. Fields that older
// engines (0.12 to 0.14) don't send get a safe value here, in one place.

import { CODES, EngineError } from "./client";

type Raw = Record<string, unknown>;

function bad(what: string): never {
  throw new EngineError(CODES.malformed, `The Tiffin AI engine sent an answer this extension can't read (${what}).`);
}
export function obj(value: unknown, what: string): Raw {
  return value && typeof value === "object" && !Array.isArray(value) ? (value as Raw) : bad(what);
}
export function list(value: unknown, what: string): unknown[] {
  return Array.isArray(value) ? value : bad(what);
}
const str = (value: unknown): string => (typeof value === "string" ? value : "");
const num = (value: unknown): number => (typeof value === "number" && Number.isFinite(value) ? value : 0);
const strs = (value: unknown): string[] => (Array.isArray(value) ? value.filter((v): v is string => typeof v === "string") : []);
const texts = (value: unknown): Record<string, string> =>
  value && typeof value === "object" && !Array.isArray(value)
    ? Object.fromEntries(Object.entries(value as Raw).filter((e): e is [string, string] => typeof e[1] === "string"))
    : {};

// --- the project and its rules --------------------------------------------------------------------------------

export interface ProjectInfo {
  root: string;
  initialized: boolean; // it has a .context/ folder
  git: boolean | null; // null: this engine doesn't say
  delivery: string;
  routing: string;
}

export function readInfo(raw: unknown): ProjectInfo {
  const m = obj(raw, "project/info");
  if (!str(m.root)) bad("project/info has no root");
  return {
    root: str(m.root),
    initialized: typeof m.initialized === "boolean" ? m.initialized : m.set_up === true,
    git: typeof m.git === "boolean" ? m.git : null,
    delivery: str(m.delivery),
    routing: str((m.routing as Raw | undefined)?.mode),
  };
}

export type RuleKind = "guidance" | "grep" | "change" | "lint" | "script";
export type Mode = "block" | "trial";

export interface RuleInfo {
  id: string;
  source: string; // from the project's root, with /
  kind: RuleKind;
  mode: Mode | null; // null: guidance, nothing is checked
  paths: string[];
  owner: string;
  review_by: string;
  overdue: boolean;
  why: string;
  description: string;
  priority: string;
  message: string;
  pattern: string;
  require: string[];
  command: string;
  allowed: boolean | null; // for a rule that runs a command: whether you allowed it here. null: no command, or not said
}

export interface RuleList {
  rules: RuleInfo[];
  broken: Record<string, string>; // file -> why it can't be read
}

const KINDS: readonly string[] = ["guidance", "grep", "change", "lint", "script"];

export function readRules(raw: unknown, today = new Date().toISOString().slice(0, 10)): RuleList {
  const m = obj(raw, "rules/list");
  const rules = list(m.rules, "rules/list has no rules").map((entry): RuleInfo => {
    const r = obj(entry, "a rule");
    if (!str(r.id) || !str(r.source)) bad("a rule without an id or file");
    const review_by = str(r.review_by);
    return {
      id: str(r.id), source: str(r.source).replace(/\\/g, "/"), kind: (KINDS.includes(str(r.kind)) ? str(r.kind) : "guidance") as RuleKind,
      mode: r.mode === "block" || r.mode === "trial" ? r.mode : null, paths: strs(r.paths), owner: str(r.owner), review_by,
      overdue: typeof r.overdue === "boolean" ? r.overdue : /^\d{4}-\d\d-\d\d$/.test(review_by) && review_by < today,
      why: str(r.why), description: str(r.description), priority: str(r.priority), message: str(r.message), pattern: str(r.pattern),
      require: strs(r.require), command: str(r.command), allowed: typeof r.allowed === "boolean" ? r.allowed : null,
    };
  });
  return { rules, broken: texts(m.broken) };
}

export interface FileRule {
  id: string;
  applies: boolean;
  why: string; // "matches app/**/*.py", "about every file", "its paths don't match"
}

export function readFileRules(raw: unknown): { path: string; rules: FileRule[] } {
  const m = obj(raw, "rules/forFile");
  return {
    path: str(m.path),
    rules: list(m.rules, "rules/forFile has no rules").map((entry) => {
      const r = obj(entry, "a rule");
      if (!str(r.id)) bad("a rule without an id");
      return { id: str(r.id), applies: r.applies === true, why: str(r.why) };
    }),
  };
}

// --- checks ---------------------------------------------------------------------------------------------------

/** What came of a check. Only "passed" is a success: every rule about the files ran, and none found anything. */
export type Outcome =
  | "findings" // a blocking rule found something
  | "trial" // only rules on trial did
  | "passed"
  | "partial" // nothing found, but some rules could not run
  | "no_rules" // no rule has a check
  | "no_changes" // nothing is new, so there was nothing to check
  | "not_applicable" // no rule is about these files
  | "approval_needed" // every rule about them runs a command you have not allowed
  | "not_checked"; // it could not be checked; see `reason`
const OUTCOMES: readonly string[] = ["findings", "trial", "passed", "partial", "no_rules", "no_changes", "not_applicable", "approval_needed", "not_checked"];

export interface LineFix {
  before: string; // the whole line as it is, without its line break
  after: string;
}

export interface Violation {
  rule_id: string;
  message: string;
  file: string; // "" when it names none
  line: number | null; // 1-based
  trial: boolean;
  why: string;
  owner: string;
  kind: string; // "" when the engine doesn't say
  fix: LineFix | null; // only for a rule that defines one, checked by the engine
}

export interface Unchecked {
  rule_id: string;
  source: string; // for a rule file that can't be read, which has no id
  reason: "approval" | "whole_change" | "invalid" | "did_not_finish" | "unreadable";
  detail: string; // the command to allow, or what is wrong
}

export interface CheckReport {
  outcome: Outcome;
  complete: boolean; // every rule about these files ran to its end
  reason: string; // why nothing was checked, when nothing was
  base: { name: string; commit: string } | null;
  rulesFrom: string;
  files: string[];
  rules: string[]; // those that ran
  violations: Violation[];
  onUnchangedLines: Violation[];
  unchecked: Unchecked[];
  notes: string[];
  untracked: string[]; // of `files`: those git doesn't track yet
}

function readViolation(entry: unknown): Violation {
  const v = obj(entry, "a finding");
  if (!str(v.rule_id) || !str(v.message)) bad("a finding without a rule or a message");
  const fix = v.fix && typeof v.fix === "object" ? (v.fix as Raw) : null;
  return {
    rule_id: str(v.rule_id), message: str(v.message), file: str(v.file).replace(/\\/g, "/"), line: typeof v.line === "number" && v.line > 0 ? Math.floor(v.line) : null,
    trial: v.trial === true, why: str(v.why), owner: str(v.owner), kind: str(v.kind),
    fix: fix && typeof fix.before === "string" && typeof fix.after === "string" && fix.before !== fix.after && !/[\r\n]/.test(fix.before + fix.after) ? { before: fix.before, after: fix.after } : null,
  };
}

const REASONS: readonly string[] = ["approval", "whole_change", "invalid", "did_not_finish", "unreadable"];

export function readReport(raw: unknown): CheckReport {
  const m = obj(raw, "a check");
  const violations = list(m.violations, "a check without findings").map(readViolation);
  const unchecked = Array.isArray(m.unchecked)
    ? m.unchecked.map((entry): Unchecked => {
        const u = obj(entry, "an unchecked rule");
        return { rule_id: str(u.rule_id), source: str(u.source), reason: (REASONS.includes(str(u.reason)) ? str(u.reason) : "invalid") as Unchecked["reason"], detail: str(u.detail) };
      })
    : (Array.isArray(m.not_checked) ? m.not_checked : []).map((entry): Unchecked => {
        const u = obj(entry, "an unchecked rule"); // before 0.15: {source, reason} or {rule_id, command}
        return str(u.source) ? { rule_id: "", source: str(u.source), reason: "unreadable", detail: str(u.reason) } : { rule_id: str(u.rule_id), source: "", reason: "approval", detail: str(u.command) };
      });
  let notes = strs(m.notes);
  if (!Array.isArray(m.unchecked)) {
    // Those engines say of some rules only in a note that they could not be checked.
    for (const note of notes) {
      const said = OLD_NOTE.exec(note);
      if (said) unchecked.push({ rule_id: said[1], source: "", reason: said[2] ? "whole_change" : "invalid", detail: said[3] ?? "" });
    }
    notes = notes.filter((n) => !OLD_NOTE.test(n));
  }
  const base = m.base && typeof m.base === "object" ? (m.base as Raw) : null;
  const report: CheckReport = {
    outcome: "not_checked", complete: false, reason: str(m.nothing_checked) || str(m.note), base: base ? { name: str(base.name), commit: str(base.commit) } : null,
    rulesFrom: str(m.rules_from), files: strs(m.files), rules: strs(m.rules), violations, onUnchangedLines: Array.isArray(m.on_unchanged_lines) ? m.on_unchanged_lines.map(readViolation) : [],
    unchecked, notes, untracked: strs(m.untracked),
  };
  if (typeof m.outcome === "string") {
    report.outcome = OUTCOMES.includes(m.outcome) ? (m.outcome as Outcome) : "not_checked"; // a word we don't know is no success
    report.complete = m.complete === true && !unchecked.length;
  } else {
    report.outcome = olderOutcome(report);
    report.complete = report.rules.length > 0 && !unchecked.length;
  }
  // Findings are never lost behind another word, and a success has to be earned: nothing that ran is not a pass.
  if (violations.length) report.outcome = violations.some((v) => !v.trial) ? "findings" : "trial";
  else if (report.outcome === "passed" && !report.rules.length) report.outcome = "not_checked";
  else if (report.outcome === "passed" && (unchecked.length || !report.complete)) report.outcome = "partial";
  return report;
}

const OLD_NOTE = /^\[([^\]]+)\] (is about the whole change, so it )?was not checked: (.*)$/s;

/** The outcome for an engine before 0.15, which sends a sentence instead. */
function olderOutcome(r: CheckReport): Outcome {
  if (r.reason.startsWith("there are no changes")) return "no_changes";
  if (r.reason.startsWith("no rule in ")) return r.unchecked.length ? "not_checked" : "no_rules"; // one that can't be read may have a check
  if (r.reason.startsWith("every rule about these files runs a command")) return r.unchecked.every((u) => u.reason === "approval") ? "approval_needed" : "not_checked";
  if (/^(none of the|the only rule)/.test(r.reason)) return r.unchecked.length ? "not_checked" : "not_applicable";
  if (r.reason || !r.rules.length) return "not_checked";
  return r.unchecked.length ? "partial" : "passed";
}

export interface CommandRule {
  id: string;
  description: string;
  command: string;
  files: string[]; // files of the project that decide what the command does
  state: "allowed" | "waiting" | "changed"; // changed: allowed before, but it is no longer the same
}

export function readApprovals(raw: unknown): CommandRule[] {
  return list(obj(raw, "approvals/list").commands, "approvals/list has no commands").map((entry) => {
    const c = obj(entry, "a command");
    if (!str(c.id) || !str(c.command)) bad("a command without its rule or its text");
    return { id: str(c.id), description: str(c.description), command: str(c.command), files: strs(c.files), state: c.state === "allowed" || c.state === "changed" ? c.state : "waiting" };
  });
}

// --- writing rules --------------------------------------------------------------------------------------------

/** A rule as a form: what `rules/draft`, `rules/save`, `rules/replay` and `playground/test` take, and `rules/read` gives. */
export interface RuleFields {
  id: string;
  description: string;
  why: string;
  text: string; // the Markdown below the settings: what agents are told
  paths: string[];
  kind: "grep" | "change" | "guidance";
  literal: string; // text to find as written; the engine turns it into a pattern
  pattern: string; // a Python regular expression, when there is no literal
  require: string[]; // for "change": files that must change too
  message: string;
  trial: boolean;
  owner: string;
  review_by: string;
  fix_find: string; // an optional fix: this text, exactly once on the flagged line,
  fix_replace: string; // becomes this
}

export const EMPTY_RULE: RuleFields = {
  id: "", description: "", why: "", text: "", paths: [], kind: "grep", literal: "", pattern: "", require: [], message: "", trial: true, owner: "", review_by: "", fix_find: "", fix_replace: "",
};

export function readFields(raw: unknown): RuleFields {
  const f = obj(raw, "a rule's fields");
  return {
    id: str(f.id), description: str(f.description), why: str(f.why), text: str(f.text), paths: strs(f.paths),
    kind: f.kind === "change" || f.kind === "guidance" ? f.kind : "grep", literal: str(f.literal), pattern: str(f.pattern), require: strs(f.require),
    message: str(f.message), trial: f.trial !== false, owner: str(f.owner), review_by: str(f.review_by), fix_find: str(f.fix_find), fix_replace: str(f.fix_replace),
  };
}

export type Draft =
  | { ok: true; id: string; path: string; text: string; warnings: string[]; pattern: string; files: { matched: number; of: number; examples: string[] } | null }
  | { ok: false; error: string; field: string }; // field: the RuleFields key it is about, or ""

export function readDraft(raw: unknown): Draft {
  const d = obj(raw, "rules/draft");
  if (d.ok !== true) return { ok: false, error: str(d.error) || "The rule could not be written.", field: str(d.field) };
  const files = d.files && typeof d.files === "object" ? (d.files as Raw) : null;
  const path = str(d.path).replace(/\\/g, "/");
  if (!path) bad("a draft without a path");
  return {
    ok: true, path, id: str(d.id) || path.replace(/^.*\//, "").replace(/\.md$/, ""), text: str(d.text), warnings: strs(d.warnings), pattern: str(d.pattern),
    files: files ? { matched: num(files.matched), of: num(files.of), examples: strs(files.examples) } : null,
  };
}

export type Saved = { ok: true; path: string } | { ok: false; error: string; field: string };
export function readSaved(raw: unknown): Saved {
  const s = obj(raw, "rules/save");
  return s.ok === true && str(s.path) ? { ok: true, path: str(s.path) } : { ok: false, error: str(s.error) || "The rule was not saved.", field: str(s.field) };
}

/** A rule file read for the form. `editable` is false when the form would lose something of it; `reason` says what. */
export type RuleFile = { ok: true; source: string; text: string; editable: boolean; reason: string; fields: RuleFields | null } | { ok: false; error: string };
export function readRuleFile(raw: unknown): RuleFile {
  const r = obj(raw, "rules/read");
  if (r.ok !== true) return { ok: false, error: str(r.error) || "The rule could not be read." };
  const editable = r.editable === true && !!r.fields;
  return { ok: true, source: str(r.source), text: str(r.text), editable, reason: str(r.reason), fields: r.fields ? readFields(r.fields) : null };
}

/** A rule file's text with only its mode changed. `before` is the text it was made from. */
export type ModeChange = { ok: true; before: string; text: string } | { ok: false; error: string };
export function readModeChange(raw: unknown): ModeChange {
  const r = obj(raw, "rules/mode");
  return r.ok === true && str(r.text) ? { ok: true, before: str(r.before), text: str(r.text) } : { ok: false, error: str(r.error) || "The mode could not be changed." };
}

export interface Replay {
  rule: string;
  asked: number;
  commits: number;
  relevant: number; // commits that touched files the rule is about
  flaggedTotal: number;
  linesTotal: number;
  flagged: { commit: string; day: string; subject: string; hits: { file: string; line: number; text: string }[] }[]; // the newest ones
  today: number; // lines that match in the code as it is now
  todayFiles: number;
  whole: boolean; // a rule about the change as a whole: one finding for each commit
  notes: string[]; // what this can't tell you
}
export type ReplayResult = ({ ok: true } & Replay) | { ok: false; error: string };
export function readReplay(raw: unknown): ReplayResult {
  const r = obj(raw, "rules/replay");
  if (r.ok === false) return { ok: false, error: str(r.error) || "The rule could not be replayed." };
  const flagged = list(r.flagged, "a replay without commits").map((entry) => {
    const f = obj(entry, "a commit");
    return {
      commit: str(f.commit), day: str(f.day), subject: str(f.subject),
      hits: (Array.isArray(f.hits) ? f.hits : []).map((h) => { const x = obj(h, "a line"); return { file: str(x.file), line: num(x.line), text: str(x.text) }; }),
    };
  });
  return {
    ok: true, rule: str(r.rule), asked: num(r.asked), commits: num(r.commits), relevant: num(r.relevant), flagged, today: num(r.today), todayFiles: num(r.today_files), whole: r.whole === true,
    flaggedTotal: typeof r.flagged_total === "number" ? r.flagged_total : flagged.length, linesTotal: typeof r.lines_total === "number" ? r.lines_total : flagged.reduce((n, f) => n + f.hits.length, 0), notes: strs(r.notes),
  };
}

// --- templates, playground, suggestions -----------------------------------------------------------------------

export interface TemplateInfo {
  id: string;
  description: string;
  stacks: string[];
  why: string;
  limits: string;
  rule: RuleFields;
  before: Record<string, string>;
  bad: Record<string, string>;
  good: Record<string, string>;
  matches: number; // files of this project its paths match
  suggested: string; // why it may suit this project, as evidence; "" when there is none
  inProject: string; // the rule that does this here already, or ""
}
export function readTemplates(raw: unknown): TemplateInfo[] {
  return list(obj(raw, "templates/list").templates, "templates/list has no templates").map((entry) => {
    const t = obj(entry, "a template");
    if (!str(t.id)) bad("a template without an id");
    return {
      id: str(t.id), description: str(t.description), stacks: strs(t.stacks), why: str(t.why), limits: str(t.limits), rule: readFields(t.rule),
      before: texts(t.before), bad: texts(t.bad), good: texts(t.good), matches: num(t.matches), suggested: str(t.suggested), inProject: str(t.in_project),
    };
  });
}

export interface Example {
  id: string;
  title: string;
  rule: RuleFields;
  before: Record<string, string>; // the project's files before the change
  after: Record<string, string>; // the change that breaks the rule: whole files, by path
  fixed: Record<string, string>; // the same change, put right
  limits: string;
}
export function readExamples(raw: unknown): Example[] {
  return list(obj(raw, "playground/examples").examples, "playground/examples has no examples").map((entry) => {
    const e = obj(entry, "an example");
    if (!str(e.id)) bad("an example without an id");
    return { id: str(e.id), title: str(e.title), rule: readFields(e.rule), before: texts(e.before), after: texts(e.after), fixed: texts(e.fixed), limits: str(e.limits) };
  });
}

export type PlaygroundResult =
  | {
      ok: true;
      outcome: Outcome;
      wouldBlock: boolean;
      summary: string;
      violations: Violation[];
      newLines: Record<string, number[]>;
      matches: { file: string; line: number; text: string; flagged: boolean; reason: string }[];
      warnings: string[];
    }
  | { ok: false; error: string; field: string };
export function readPlayground(raw: unknown): PlaygroundResult {
  const p = obj(raw, "playground/test");
  if (p.ok !== true) return { ok: false, error: str(p.error) || "The test could not run.", field: str(p.field) };
  const lines = p.new_lines && typeof p.new_lines === "object" ? (p.new_lines as Raw) : {};
  return {
    ok: true, outcome: (OUTCOMES.includes(str(p.outcome)) ? str(p.outcome) : "not_checked") as Outcome, wouldBlock: p.would_block === true, summary: str(p.summary),
    violations: list(p.violations, "playground/test has no findings").map(readViolation),
    newLines: Object.fromEntries(Object.entries(lines).map(([file, ns]) => [file, Array.isArray(ns) ? ns.filter((n): n is number => typeof n === "number") : []])),
    matches: (Array.isArray(p.matches) ? p.matches : []).map((entry) => { const x = obj(entry, "a match"); return { file: str(x.file), line: num(x.line), text: str(x.text), flagged: x.flagged === true, reason: str(x.reason) }; }),
    warnings: strs(p.warnings),
  };
}

export interface SuggestBrief {
  files: { path: string; tokens: number }[]; // the instructions it would read; none: nothing to take rules from
  existing: string[];
  draftsFile: string; // where the agent writes its drafts
  draftsExist: boolean;
  prompt: string; // what to ask the agent
}
export function readSuggestBrief(raw: unknown): SuggestBrief {
  const b = obj(raw, "suggest/brief");
  return {
    files: (Array.isArray(b.files) ? b.files : []).map((f) => { const x = obj(f, "a file"); return { path: str(x.path), tokens: num(x.tokens) }; }),
    existing: strs(b.existing), draftsFile: str(b.drafts_file), draftsExist: b.drafts_exist === true, prompt: str(b.prompt),
  };
}

export interface Suggestion {
  id: string;
  quote: string;
  source: string;
  problem: string; // why it can't be offered; "" when it can
  flags: string; // what it flags, in words
  warnings: string[];
  rule: RuleFields | null;
  text: string; // the rule file it would save
  past: Replay | null;
  noisy: boolean; // it would have fired often: look before keeping it
}
export type SuggestResult = { ok: true; suggestions: Suggestion[]; guidance: { quote: string; reason: string }[] } | { ok: false; error: string };
export function readSuggestions(raw: unknown): SuggestResult {
  const m = obj(raw, "suggest/test");
  if (m.ok !== true) return { ok: false, error: str(m.error) || "The drafts could not be tested." };
  return {
    ok: true,
    suggestions: list(m.suggestions, "suggest/test has no suggestions").map((entry) => {
      const s = obj(entry, "a suggestion");
      const past = s.past ? readReplay(s.past) : null;
      return {
        id: str(s.id), quote: str(s.quote), source: str(s.source), problem: str(s.problem), flags: str(s.flags), warnings: strs(s.warnings), rule: s.rule ? readFields(s.rule) : null,
        text: str(s.text), past: past?.ok ? past : null, noisy: s.noisy === true,
      };
    }),
    guidance: (Array.isArray(m.guidance) ? m.guidance : []).map((g) => { const x = obj(g, "a rule"); return { quote: str(x.quote), reason: str(x.reason) }; }),
  };
}
export type Added = { ok: true; saved: string[] } | { ok: false; error: string };
export function readAdded(raw: unknown): Added {
  const m = obj(raw, "suggest/add");
  return m.ok === true ? { ok: true, saved: strs(m.saved) } : { ok: false, error: str(m.error) || "Nothing was added." };
}

// --- setup, health, context, insights -------------------------------------------------------------------------

export type InitPreview = { ok: true; root: string; changes: { action: "create" | "change"; path: string; why: string }[]; notes: string[] } | { ok: false; error: string };
export function readInitPreview(raw: unknown): InitPreview {
  const m = obj(raw, "init/preview");
  if (m.ok !== true) return { ok: false, error: str(m.error) || "The preview could not be made." };
  return {
    ok: true, root: str(m.root), notes: strs(m.notes),
    changes: list(m.changes, "init/preview has no changes").map((c) => { const x = obj(c, "a change"); return { action: x.action === "change" ? "change" : "create", path: str(x.path), why: str(x.why) }; }),
  };
}

export type HealthStatus = "ok" | "note" | "warn" | "error";
export interface HealthItem {
  label: string;
  status: HealthStatus;
  detail: string;
  fix: string;
  rules: { id: string; source: string }[];
}
export interface Health {
  version: string;
  status: HealthStatus;
  sections: { name: string; items: HealthItem[] }[];
}
const level = (value: unknown): HealthStatus => (value === "ok" || value === "note" || value === "warn" || value === "error" ? value : "note");
export function readHealth(raw: unknown): Health {
  const m = obj(raw, "doctor/run");
  return {
    version: str(m.version), status: level(m.status),
    sections: list(m.sections, "doctor/run has no sections").map((entry) => {
      const s = obj(entry, "a section");
      return {
        name: str(s.name),
        items: list(s.items, "a section without items").map((i) => {
          const x = obj(i, "an item");
          return {
            label: str(x.label), status: level(x.status), detail: str(x.detail), fix: str(x.fix),
            rules: (Array.isArray(x.rules) ? x.rules : []).map((r) => { const y = obj(r, "a rule"); return { id: str(y.id), source: str(y.source) }; }),
          };
        }),
      };
    }),
  };
}

export interface ContextPreview {
  delivery: string;
  text: string;
  tokens: number;
  budget: number;
  coreTokens: number | null; // null: this engine doesn't say
  rules: ContextRule[]; // sent with the prompt
  leftOut: ContextRule[]; // about the task, but over the budget
  notSent: ContextRule[]; // not for this prompt, and why
  map: string[];
}
export interface ContextRule {
  id: string;
  why: string;
  source: string;
  tokens: number;
}
export function readContext(raw: unknown): ContextPreview {
  const m = obj(raw, "context/preview");
  const rules = (value: unknown): ContextRule[] => (Array.isArray(value) ? value : []).map((r) => { const x = obj(r, "a rule"); return { id: str(x.id), why: str(x.why), source: str(x.source), tokens: num(x.tokens) }; });
  return {
    delivery: str(m.delivery), text: str(m.text), tokens: num(m.tokens), budget: num(m.budget), coreTokens: typeof m.core_tokens === "number" ? m.core_tokens : null,
    rules: rules(m.rules), leftOut: rules(m.left_out), notSent: rules(m.not_sent), map: strs(m.map),
  };
}

export interface ReworkRule {
  rule: string;
  agent: string;
  mode: string;
  edits: number;
  first: number;
  passed: number;
  problems: number;
  same_request: number;
  later: number;
  no_fix_seen: number;
  requests: number;
}
export interface ReworkTotal {
  edits: number;
  checked: number;
  partial: number;
  unchecked: number;
  first: number;
  passed: number;
  problems: number;
  same_request: number;
  later: number;
  no_fix_seen: number;
}
export interface Insights {
  days: number;
  since: string;
  rework: { counting: boolean; firstDay: string; block: { total: ReworkTotal; rules: ReworkRule[] }; trial: { total: ReworkTotal; rules: ReworkRule[] }; recurring: ReworkRule[]; textOnly: string[]; skipped: number } | null;
  /** Estimated tokens (4 characters each): what a session would get, and what Claude Code's transcripts say it got. */
  overhead: { start: number; byFile: { rules: number; tokens: number }; byTask: { rules: number; tokens: number }; map: number | null; mcpStart: number; mcpTools: number; measured: { label: string; value: number }[] | null; sessions: number } | null;
  usage: { sessions: number; items: { label: string; value: number }[] } | null;
  errors: Record<string, string>; // part -> why it is missing
}
export function readInsights(raw: unknown): Insights {
  const m = obj(raw, "insights/get");
  const rule = (value: unknown): ReworkRule => {
    const r = obj(value, "a rule's numbers");
    return { rule: str(r.rule), agent: str(r.agent), mode: str(r.mode), edits: num(r.edits), first: num(r.first), passed: num(r.passed), problems: num(r.problems), same_request: num(r.same_request), later: num(r.later), no_fix_seen: num(r.no_fix_seen), requests: num(r.requests) };
  };
  const side = (value: unknown) => {
    const s = obj(value, "rework");
    const t = obj(s.total, "rework's totals");
    return {
      total: { edits: num(t.edits), checked: num(t.checked), partial: num(t.partial), unchecked: num(t.unchecked), first: num(t.first), passed: num(t.passed), problems: num(t.problems), same_request: num(t.same_request), later: num(t.later), no_fix_seen: num(t.no_fix_seen) },
      rules: list(s.rules, "rework's rules").map(rule),
    };
  };
  const items = (value: unknown) => (Array.isArray(value) ? value : []).map((i) => { const x = obj(i, "a number"); return { label: str(x.label), value: num(x.value) }; });
  const rework = m.rework ? obj(m.rework, "rework") : null;
  const over = m.overhead ? obj(m.overhead, "overhead") : null;
  const usage = m.usage ? obj(m.usage, "usage") : null;
  const pair = (value: unknown) => { const p = (value ?? {}) as Raw; return { rules: num(p.rules), tokens: num(p.tokens) }; };
  return {
    days: num(m.days), since: str(m.since), errors: texts(m.errors),
    rework: rework && { counting: rework.counting !== false, firstDay: str(rework.first_day), block: side(rework.block), trial: side(rework.trial), recurring: (Array.isArray(rework.recurring) ? rework.recurring : []).map(rule), textOnly: strs(rework.text_only), skipped: num(rework.skipped) },
    overhead: over && { start: num(over.start), byFile: pair(over.by_file), byTask: pair(over.by_task), map: typeof over.map === "number" ? over.map : null, mcpStart: num(over.mcp_start), mcpTools: num(over.mcp_tools), measured: over.measured ? items(over.measured) : null, sessions: num(over.sessions) },
    usage: usage && { sessions: num(usage.sessions), items: items(usage.items) },
  };
}

export interface RoutePlan {
  tier: string;
  certainty: string;
  risks: string[];
  reasons: string[];
  model: string;
  effort: string;
  keepsSelection: boolean;
  notes: string[];
}
export function readRoute(raw: unknown): RoutePlan {
  const m = obj(raw, "route/recommend");
  const c = obj(m.complexity, "route/recommend's complexity");
  const r = obj(m.recommended, "route/recommend's recommendation");
  return { tier: str(c.tier), certainty: str(c.certainty), risks: strs(c.risks), reasons: strs(c.reasons), model: str(r.model), effort: str(r.effort), keepsSelection: r.keeps_selection === true, notes: strs(m.notes) };
}

export interface TurnResult {
  observedModel: string;
  requestedModel: string;
  confirmed: boolean; // Claude Code itself said which model answered
  spent: number;
  denied: string[];
  error: string;
  sessionId: string;
}
export function readTurn(raw: unknown): TurnResult {
  const t = obj(raw, "session/send");
  return { observedModel: str(t.observed_model), requestedModel: str(t.requested_model), confirmed: t.model_confirmed === true, spent: num(t.spent), denied: [...new Set(strs(t.denied))], error: str(t.error), sessionId: str(t.session_id) };
}
