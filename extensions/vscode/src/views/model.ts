// What the sidebar and the status bar say, decided without VS Code so that it can be tested: labels, groups, filters
// and the status text. The views only draw it. Nothing here may call something checked that was not.

import { sayOutcome, sayUnchecked, summary, Tone } from "../checks/describe";
import { Finding, group, GroupBy } from "../checks/findings";
import type { FileStatus, LastCheck } from "../checks/service";
import { FULL_VERSION, older } from "../engine/locate";
import { CheckReport, Insights, Mode, Outcome, ReworkRule, RuleInfo, RuleKind } from "../engine/protocol";
import type { Ref } from "../shared/refs";
import { ago, count, short } from "../shared/util";
import type { ViewState } from "../workspace/manager";
import type { ProjectState } from "../workspace/project";

// --- what is known ---------------------------------------------------------------------------------------------

export interface ProjectFacts {
  name: string;
  folder: string;
  state: ProjectState;
  problem: string;
  version: string; // of its engine
  rules: RuleInfo[];
  broken: Record<string, string>;
  findings: Finding[];
  last?: LastCheck; // the last Check Changes, or check of picked files
  running: boolean; // such a check is running
  files: { rel: string; status: FileStatus }[]; // open files that were checked one by one
}

/** The file in the active editor. */
export interface FileFacts {
  rel: string;
  dirty: boolean;
  status?: FileStatus;
  findings: Finding[];
}

export interface Tally {
  blocking: number;
  trial: number;
  stale: number;
}

export function tally(findings: Finding[]): Tally {
  const blocking = findings.filter((f) => f.severity === "blocking").length;
  return { blocking, trial: findings.length - blocking, stale: findings.filter((f) => f.stale).length };
}

/** "2 blocking, 1 trial", or "" for none. */
export function sayTally(t: Tally): string {
  return [t.blocking && `${t.blocking} blocking`, t.trial && `${t.trial} trial`].filter(Boolean).join(", ");
}

// --- how a view shows it ----------------------------------------------------------------------------------------

export type Tint = "error" | "warning" | "good" | "muted";

/** A line of a tooltip. ``label`` is always ours; ``text`` can come from a rule or a file and is shown as plain text. */
export interface Line {
  label?: string;
  text: string;
}

export type Action =
  | { command: string; args?: unknown[] }
  | { open: string; folder: string; line?: number | null }; // a file of the project, from its root

/** A row of a tree. */
export interface Node {
  id: string;
  label: string;
  description?: string;
  icon?: string;
  tint?: Tint;
  tooltip?: Line[];
  says?: string; // for screen readers, when the icon says something the text does not
  action?: Action;
  context?: string; // what the menus in package.json look for
  ref?: Ref; // what a command started from this row is about
  children?: Node[];
  expanded?: boolean;
}

/** How the words of checks/describe.ts look in a tree. Only a tone that is "good" gets the look of a success. */
const LOOK: Record<Tone, { icon: string; tint?: Tint }> = {
  good: { icon: "pass", tint: "good" }, problem: { icon: "error", tint: "error" }, warning: { icon: "warning", tint: "warning" }, neutral: { icon: "circle-large-outline" },
};
const LOOKS: Record<Finding["severity"], { icon: string; tint: Tint }> = { blocking: { icon: "error", tint: "error" }, trial: { icon: "warning", tint: "warning" } };

const base = (file: string) => file.replace(/^.*\//, "");
const dir = (file: string) => file.replace(/\/?[^/]*$/, "");
const lower = (text: string) => text.charAt(0).toLowerCase() + text.slice(1);
const joined = (...parts: (string | undefined | false | 0)[]) => parts.filter(Boolean).join(" · ");

/** A command about one project: it gets a Ref that names only the project. */
const inProject = (command: string, folder: string): Action => ({ command, args: [{ ref: { folder } }] });

/** A time of day. Used where the text stays on screen and "12 seconds ago" would soon be wrong. */
export function clock(at: number, now: number): string {
  const d = new Date(at), today = new Date(now), two = (n: number) => String(n).padStart(2, "0");
  const time = `${two(d.getHours())}:${two(d.getMinutes())}`;
  return d.toDateString() === today.toDateString() ? `at ${time}` : `on ${d.getFullYear()}-${two(d.getMonth() + 1)}-${two(d.getDate())} at ${time}`;
}

// --- one file ---------------------------------------------------------------------------------------------------

export interface FileSaid {
  state: "unsaved" | "checking" | "tooBig" | "failed" | "unchecked" | "outdated" | "covered" | "current";
  words: string;
  outcome?: Outcome; // of the file as it is now: only with the state "current"
  report?: CheckReport; // the last check of this file alone, so its rules are those about it
  at: number; // when it was last checked
}

/** What is known about the active file. Only the states "covered" and "current" are about the file as it is now. */
export function sayFile(p: ProjectFacts, file: FileFacts): FileSaid {
  const { status } = file, found = tally(file.findings), says = sayTally(found);
  // A check of the whole change has seen its files too, until something is saved or a rule changes.
  const change = p.last?.state === "done" && !p.last.outdated && p.last.at >= (status?.at ?? 0) && p.last.report?.files.includes(file.rel) ? p.last : undefined;
  const at = change?.at ?? status?.at ?? 0, report = status?.report;
  const said = (state: FileSaid["state"], words: string, outcome?: Outcome): FileSaid => ({ state, words, outcome, report, at });
  if (file.dirty) return said("unsaved", says ? `unsaved changes, ${says} before` : "has unsaved changes");
  if (status?.state === "checking") return said("checking", "checking…");
  const own = status?.state === "done" && !status.outdated ? report : undefined;
  if (!own && !change) {
    if (status?.state === "tooBig") return said("tooBig", "too big to check on save");
    if (status?.state === "failed") return said("failed", "could not be checked");
    if (!report) return said("unchecked", says ? `${says}, not checked since` : "not checked yet");
    return said("outdated", says ? `${says}, changed since` : "changed since it was checked");
  }
  if (says) {
    const old = found.stale === file.findings.length ? ", out of date" : found.stale ? `, ${found.stale} out of date` : "";
    return said("current", says + old, own?.outcome);
  }
  // It was among the checked files, but whether any rule is about it is known only from a check of its own.
  if (!own) return said("covered", "no findings in the checked changes");
  // A check of the change also runs the rules that a check of one file leaves out. Without anything left out there,
  // every rule about this file ran.
  const about = own.rules.length > 0 || own.unchecked.some((u) => u.rule_id), whole = change?.report;
  const outcome = about && whole?.complete && !whole.unchecked.length ? "passed" : own.outcome;
  return said("current", outcome === "passed" ? "checked, no findings" : lower(sayOutcome(outcome).label), outcome);
}

// --- what was not checked ---------------------------------------------------------------------------------------

export interface Skipped {
  key: string;
  label: string;
  why: string;
  source?: string; // the rule's file, when the file itself is the problem
  action: Action;
}

/** What the newest checks could not check, and why. */
export function skipped(p: ProjectFacts): Skipped[] {
  const out = new Map<string, Skipped>();
  const { last } = p, current = last?.state === "done" && !last.outdated;
  if (last?.state === "failed") out.set("failed", {
    key: "failed", label: "Check Changes failed", why: last.error || "It did not finish", action: inProject("tiffinai.checkContribution", p.folder),
  });
  const add = (report: CheckReport, file = "") => {
    // An older engine says only in a note that something did not run.
    if (report.rules.length && !report.complete && !report.unchecked.length) out.set(`notes\0${file}`, {
      key: `notes\0${file}`, label: `Some rules did not run${file && ` on ${base(file)}`}`, why: report.notes.join(" ") || "The check did not say which",
      action: file ? { open: file, folder: p.folder } : inProject("tiffinai.showLastCheck", p.folder),
    });
    for (const u of report.unchecked) {
      const key = [u.rule_id, u.source, u.reason].join("\0");
      const source = u.source || p.rules.find((r) => r.id === u.rule_id)?.source;
      const action = u.reason === "approval" ? inProject("tiffinai.approveCommands", p.folder)
        : u.reason === "whole_change" ? inProject("tiffinai.checkContribution", p.folder)
          : source ? { open: source, folder: p.folder } : inProject("tiffinai.showLastCheck", p.folder);
      if (!out.has(key)) out.set(key, { key, label: u.rule_id || base(u.source), why: sayUnchecked(u), source: u.source || undefined, action });
    }
  };
  if (last?.report) add(last.report);
  for (const { rel, status } of p.files) {
    if (current && last.at >= status.at && last.report?.files.includes(rel)) continue; // the check of the change covered it since
    // A check of one file never covers rules about the whole change. That is news only if no check of the change did.
    const { report } = status, missed = report?.unchecked.filter((u) => !(current && u.reason === "whole_change")) ?? [];
    if (report) add({ ...report, unchecked: missed, complete: report.complete || missed.length < report.unchecked.length }, rel);
    if (status.state === "tooBig") out.set(`big\0${rel}`, {
      key: `big\0${rel}`, label: base(rel), why: "Too big to check on save: Check Changes covers it", action: inProject("tiffinai.checkContribution", p.folder),
    });
    if (status.state === "failed") out.set(`failed\0${rel}`, {
      key: `failed\0${rel}`, label: base(rel), why: status.error || "The check failed", action: { open: rel, folder: p.folder },
    });
  }
  return [...out.values()];
}

// --- when nothing was found --------------------------------------------------------------------------------------

export interface NothingFound {
  kind: "never" | "failed" | "none ran" | "clean" | "old"; // only "clean" is about the code as it is now
  label: string;
  detail: string;
  tone: Tone;
}

/** What can truly be said when there is no finding. It never says that all is good. */
export function sayNothingFound(p: ProjectFacts): NothingFound {
  if (p.state === "noRules") return { kind: "none ran", label: "No applicable checks", detail: "This project has no rules yet", tone: "neutral" };
  if (p.state === "noChecks") return { kind: "none ran", label: "No applicable checks", detail: "No rule of this project has a check", tone: "neutral" };
  const single = p.files.flatMap(({ status: s }) => (s.report ? [{ report: s.report, at: s.at, outdated: s.outdated || s.state !== "done" }] : []));
  const change = p.last?.report ? { report: p.last.report, at: p.last.at, outdated: p.last.outdated || p.last.state !== "done" } : undefined;
  const all = [...single, ...(change ? [change] : [])].sort((a, b) => b.at - a.at);
  const ran = all.filter((c) => c.report.rules.length), current = ran.filter((c) => !c.outdated);
  if (!all.length) {
    return p.last?.state === "failed" ? { kind: "failed", label: "The last check failed", detail: "Nothing was checked", tone: "warning" } : {
      kind: "never", label: "Nothing was checked yet", detail: "Check Changes checks all you added", tone: "neutral",
    };
  }
  if (!ran.length) {
    const { report } = all[0];
    const said = sayOutcome(report.outcome), label = report.outcome === "not_applicable" || report.outcome === "no_rules" ? "No applicable checks" : said.label;
    return { kind: "none ran", label, detail: summary(report), tone: said.tone === "good" ? "neutral" : said.tone };
  }
  if (!current.length) return { kind: "old", label: "No findings in the last check", detail: "Out of date: something changed since", tone: "neutral" };
  const whole = change && current.includes(change) && !p.last?.asked.files;
  const clean = current.every((c) => c.report.outcome === "passed") && !skipped(p).length && !Object.keys(p.broken).length;
  const checked = new Set(current.flatMap((c) => c.report.files)).size || current.length;
  return {
    kind: "clean", label: whole ? "No findings in the checked changes" : "No findings in the checked files",
    detail: whole ? summary(change.report) : `${count(checked, "file")} checked, not the whole change`, tone: clean ? "good" : "neutral",
  };
}

/** Which check the findings come from, so that some files are not taken for the whole project. */
export function sayScope(findings: Finding[], last?: LastCheck): string {
  const changes = findings.filter((f) => f.from === "changes").length;
  const against = last?.report?.base?.name;
  if (changes === findings.length) return against ? `compared with ${against}` : "in your changes";
  return changes ? "in your changes and files saved since" : "in files checked on their own";
}

// --- the overview -----------------------------------------------------------------------------------------------

/** Commands of rules that wait for approval: from the rules when the engine says, else from the last check. */
export function waiting(p: ProjectFacts): string[] {
  const known = p.rules.filter((r) => r.mode && r.allowed === false).map((r) => r.id);
  if (known.length || p.rules.some((r) => r.allowed !== null)) return known;
  return (p.last?.report?.unchecked ?? []).filter((u) => u.reason === "approval").map((u) => u.rule_id);
}

const NEEDS: Partial<Record<ProjectState, { words: string; rows: (p: ProjectFacts) => Node[] }>> = {
  idle: { words: "not started", rows: (p) => [startingRow(p.folder)] },
  starting: { words: "starting…", rows: (p) => [startingRow(p.folder)] },
  notSetUp: {
    words: "not set up", rows: (p) => [{
      id: `${p.folder}|setup`, label: "Set Up This Project", icon: "add",
      tooltip: [{ text: "This folder has no rules folder (.context) yet. You see every file that would be added first." }],
      action: inProject("tiffinai.initProject", p.folder),
    }],
  },
  noCli: { words: "tiffinai was not found", rows: (p) => [installRow(p, "Install tiffinai…"), retryRow(p, "Look Again")] },
  incompatible: { words: "tiffinai is too old", rows: (p) => [installRow(p, "Update tiffinai…"), retryRow(p, "Look Again")] },
  failed: {
    words: "engine not running",
    rows: (p) => [{
      id: `${p.folder}|failed`, label: "Nothing is checked here", description: short(p.problem, 120), icon: "warning", tint: "warning",
      tooltip: [{ text: p.problem || "The Tiffin AI engine is not running." }], action: { command: "tiffinai.showOutput" },
    }, retryRow(p, "Retry")],
  },
};
const startingRow = (folder: string): Node => ({ id: `${folder}|starting`, label: "Starting…", icon: "loading~spin" });
const installRow = (p: ProjectFacts, label: string): Node => ({ id: `${p.folder}|install`, label, icon: "cloud-download", action: { command: "tiffinai.install" } });
const retryRow = (p: ProjectFacts, label: string): Node => ({ id: `${p.folder}|retry`, label, icon: "refresh", action: inProject("tiffinai.retry", p.folder) });

/** The rows about one project: short, each with something to do. */
export function overviewRows(p: ProjectFacts, file: FileFacts | undefined, now: number): Node[] {
  const needs = NEEDS[p.state];
  if (needs) return needs.rows(p);
  const id = (name: string) => `${p.folder}|${name}`;
  const act = (command: string) => inProject(command, p.folder);
  const rows: Node[] = [];
  const version: Line[] = p.version ? [{ label: "Engine", text: `tiffinai ${p.version}` }] : [];
  if (p.state === "ready") rows.push({
    id: id("state"), label: "Project ready", description: p.version && `tiffinai ${p.version}`, icon: "folder-active",
    tooltip: [{ text: "Its rules were read and its checks can run. This says nothing about your code." }, ...version], action: act("tiffinai.doctor"),
  });
  else if (p.state === "noChecks") rows.push({
    id: id("state"), label: "Rules, but none has a check", description: "create one", icon: "info",
    tooltip: [{ text: "Agents are told these rules, but nothing is checked. Give a rule a check, or start from a template." }, ...version],
    action: act("tiffinai.createRule"),
  });
  else rows.push({
    id: id("state"), label: "No rules yet", description: "create your first", icon: "info",
    tooltip: [{ text: "Create your first rule, or start from a template." }, ...version], action: act("tiffinai.createRule"),
  });

  if (file && p.state === "ready") rows.push(fileRow(p, file, now));
  if (p.findings.length || p.state === "ready") rows.push(...countRows(p));

  const blocking = p.rules.filter((r) => r.mode === "block").length, trial = p.rules.filter((r) => r.mode === "trial").length, broken = Object.keys(p.broken).length;
  const guidance = p.rules.length - blocking - trial;
  if (blocking + trial) {
    rows.push({
      id: id("rules"), label: count(blocking + trial, "executable rule"),
      description: [blocking && `${blocking} blocking`, trial && `${trial} on trial`].filter(Boolean).join(", "), icon: "checklist",
      tooltip: [{ text: "Rules with a check." }, ...(guidance ? [{ label: "Also", text: `${count(guidance, "guidance rule")}: agents are told, nothing is checked` }] : [])],
      action: { command: "tiffinai.rules.focus" },
    });
  } else if (guidance) {
    rows.push({ id: id("rules"), label: count(guidance, "guidance rule"), description: "nothing is checked", icon: "book", action: { command: "tiffinai.rules.focus" } });
  }
  if (broken) {
    const [source] = Object.keys(p.broken);
    rows.push({
      id: id("broken"), label: count(broken, "broken rule"), description: "not checked", icon: "warning", tint: "warning",
      says: `${count(broken, "broken rule")}, not checked`, tooltip: Object.entries(p.broken).slice(0, 5).map(([file, why]) => ({ text: `${file}: ${why}` })),
      action: broken === 1 ? { open: source, folder: p.folder } : { command: "tiffinai.rules.focus" },
    });
  }
  const wait = waiting(p);
  if (wait.length) rows.push({
    id: id("waiting"), label: `${count(wait.length, "command")} ${wait.length === 1 ? "waits" : "wait"} for approval`, description: "not run", icon: "lock",
    says: `${count(wait.length, "command")} not run until you approve`,
    tooltip: [
      { text: "These rules run a command of the project. None runs until you have read it and approved it in a terminal." },
      { label: "Rules", text: wait.join(", ") },
    ],
    action: act("tiffinai.approveCommands"),
  });
  if (p.state !== "noRules") rows.push(lastRow(p, now));
  if (p.version && older(p.version, FULL_VERSION)) rows.push({
    id: id("update"), label: "Update tiffinai", description: `${FULL_VERSION} adds more`, icon: "cloud-download",
    tooltip: [{ text: `This project uses tiffinai ${p.version}. Checks work. Some features of this extension need ${FULL_VERSION} or later.` }],
    action: { command: "tiffinai.install" },
  });
  return rows;
}

function fileRow(p: ProjectFacts, file: FileFacts, now: number): Node {
  const said = sayFile(p, file), t = tally(file.findings);
  const passed = said.outcome === "passed" && !file.findings.length;
  const look = said.state === "checking" ? { icon: "loading~spin" } : t.blocking ? LOOKS.blocking : t.trial ? LOOKS.trial
    : LOOK[passed ? "good" : said.state === "failed" ? "warning" : "neutral"];
  // What was found before the last edit is shown, but not as something that is so now.
  const isNow = said.state === "current" || !file.findings.length;
  const what: Record<FileSaid["state"], string> = {
    unsaved: "Files are checked as they are on disk: save it to check what you see.", checking: "It is being checked now.",
    tooBig: "It is over 2 MB, so it is not checked on save. Check Changes covers it.", failed: file.status?.error || "The check failed.",
    unchecked: "Choose this row to check it now.", outdated: "It or a rule changed after the last check. Choose this row to check it again.",
    covered: "It was in the last check of your changes, which found nothing in it. Choose this row to check it alone, with the rules that are about it.",
    current: p.last && said.at === p.last.at ? "Checked with your changes." : said.report ? summary(said.report) : "",
  };
  return {
    id: `${p.folder}|file`, label: base(file.rel), description: said.words, ...look, ...(isNow ? {} : { tint: "muted" }),
    says: `Current file ${base(file.rel)}: ${said.words}`,
    tooltip: [
      { label: "Current file", text: file.rel }, { text: what[said.state] },
      ...(said.report && said.at ? [{ label: "Last checked", text: clock(said.at, now) }] : []),
    ],
    action: file.findings.length && said.state === "current" ? { command: "tiffinai.showFindings" }
      : inProject(said.state === "tooBig" ? "tiffinai.checkContribution" : "tiffinai.checkFile", p.folder),
  };
}

function countRows(p: ProjectFacts): Node[] {
  const { blocking, trial } = tally(p.findings);
  if (!blocking && !trial) {
    const none = sayNothingFound(p), missed = skipped(p).length;
    if (none.kind === "never" && !p.last && !p.running && !missed) return []; // the row about the last check says so, with the same click
    const look = p.last?.report ? "tiffinai.showLastCheck" : none.kind === "never" ? "tiffinai.checkContribution" : "tiffinai.showFindings";
    return [{
      id: `${p.folder}|none`, label: none.label, description: missed ? `${missed} not checked` : undefined, ...LOOK[none.tone],
      tooltip: [{ text: none.detail }, ...(missed ? [{ label: "Not checked", text: "See the Findings view for what, and why" }] : [])],
      action: inProject(look, p.folder),
    }];
  }
  const row = (severity: Finding["severity"], n: number): Node => {
    const own = p.findings.filter((f) => f.severity === severity), stale = own.filter((f) => f.stale).length, scope = sayScope(own, p.last);
    return {
      id: `${p.folder}|${severity}`, label: count(n, `${severity} finding`), description: stale ? (stale === n ? "out of date" : `${stale} out of date`) : own.every((f) => f.from === "changes") ? undefined : scope, // the last check has a row of its own
      ...LOOKS[severity], ...(stale === n ? { tint: "muted" } : {}), action: { command: "tiffinai.showFindings" },
      tooltip: [
        { text: `${count(n, `${severity} finding`)} ${scope}.` },
        { text: severity === "blocking" ? "Blocking: tiffinai check fails until they are gone." : "From rules on trial: they block nothing." },
        ...(stale ? [{ label: "Out of date", text: `${stale}: something changed since, and they were not checked again` }] : []),
      ],
    };
  };
  return [...(blocking ? [row("blocking", blocking)] : []), ...(trial ? [row("trial", trial)] : [])];
}

function lastRow(p: ProjectFacts, now: number): Node {
  const { last } = p, id = `${p.folder}|last`;
  if (p.running) return { id, label: "Checking your changes…", description: "choose to cancel", icon: "sync~spin", action: inProject("tiffinai.cancelCheck", p.folder) };
  if (!last) return {
    id, label: "Changes not checked yet", description: "check now", icon: "run-all",
    tooltip: [{ text: "Check Changes checks everything your branch adds, as a pull request would be. Files checked on save are not the whole change." }],
    action: inProject("tiffinai.checkContribution", p.folder),
  };
  const when = ago(last.at, now);
  if (last.state !== "done") {
    const failed = last.state === "failed";
    return {
      id, label: `Last check: ${last.state}`, description: when, ...(failed ? LOOK.warning : { icon: "circle-slash" }),
      tooltip: [
        { text: failed ? last.error : "It was stopped before it ended, so it says nothing." },
        ...(last.report ? [{ label: "The check before it", text: `${summary(last.report)} Out of date.` }] : []),
      ],
      action: inProject("tiffinai.checkContribution", p.folder),
    };
  }
  const report = last.report as CheckReport, said = sayOutcome(report.outcome);
  return {
    id, label: `Last check: ${lower(said.label)}`, description: last.outdated ? `out of date, ${when}` : when,
    ...(last.outdated ? { icon: "history" } : { icon: said.icon, tint: LOOK[said.tone].tint }),
    tooltip: [
      { label: last.asked.files ? "Check of the files you picked" : "Check Changes", text: summary(report) }, { label: "Checked", text: clock(last.at, now) },
      ...(last.outdated ? [{ label: "Out of date", text: "a file or a rule changed since" }] : []),
    ],
    action: inProject("tiffinai.showLastCheck", p.folder),
  };
}

/** What a project is up to, for its own row among several. */
export function sayProject(p: ProjectFacts): string {
  const needs = NEEDS[p.state];
  if (needs) return needs.words;
  if (p.running) return "checking…";
  if (p.state === "noRules") return "no rules yet";
  if (p.state === "noChecks") return "no rule has a check";
  return sayTally(tally(p.findings)) || lower(sayNothingFound(p).label);
}

const WINDOW: readonly ViewState[] = ["noFolder", "virtual", "untrusted"];

/** The whole overview. Empty when package.json's welcome text for the state says what to do. */
export function overview(state: ViewState, projects: ProjectFacts[], active: string | undefined, file: FileFacts | undefined, now: number): Node[] {
  if (WINDOW.includes(state) || !projects.length) return [];
  // The command is the same for every project, so without a good one there is one thing to do.
  const started = projects.filter((p) => p.state !== "idle");
  if (started.length && started.every((p) => p.state === "noCli" || p.state === "incompatible")) return [];
  if (projects.length === 1) {
    const [p] = projects;
    return p.state === "failed" || p.state === "notSetUp" ? [] : overviewRows(p, file, now);
  }
  return projects.map((p): Node => {
    const own = p.folder === active, bad = p.state === "failed" || p.state === "incompatible" || p.state === "noCli";
    return {
      id: `${p.folder}|project`, label: p.name, description: sayProject(p), icon: bad ? "warning" : own ? "folder-active" : "folder", tint: bad ? "warning" : undefined,
      says: `Project ${p.name}${own ? ", in use" : ""}: ${sayProject(p)}`, expanded: own || bad, ref: { folder: p.folder },
      tooltip: [
        { label: "Folder", text: p.folder },
        ...(own ? [{ text: "The project in use: that of the file you work on, or the last one you chose." }] : []),
        ...(p.state === "idle" ? [{ text: "Its engine starts when you open this row or one of its files." }] : []),
        ...(p.problem ? [{ label: "Problem", text: p.problem }] : []),
      ],
      children: overviewRows(p, own ? file : undefined, now),
    };
  });
}

// --- findings ---------------------------------------------------------------------------------------------------

const place = (f: Finding, full = false) => (f.file ? `${full ? f.file : base(f.file)}${f.line ? `:${f.line}` : ""}` : "the change as a whole");

export const fixable = (f: Finding): boolean => !!f.fix && !f.stale && !!f.file && !!f.line;

export function findingLines(f: Finding): Line[] {
  return [
    { label: "What to do", text: f.message },
    ...(f.why ? [{ label: "Why", text: f.why }] : []),
    { label: "Where", text: place(f, true) },
    { label: "Rule", text: f.ruleId },
    { label: "Mode", text: f.severity === "blocking" ? "Blocking: tiffinai check fails until it is gone" : "On trial: it blocks nothing" },
    ...(f.owner ? [{ label: "Owner", text: f.owner }] : []),
    ...(f.stale ? [{ label: "Out of date", text: "something changed since, and it was not checked again" }] : []),
    ...(fixable(f) ? [{ label: "Fix", text: "the rule has one: Apply Rule's Fix" }] : []),
  ];
}

function findingNode(p: ProjectFacts, f: Finding, by: GroupBy): Node {
  // Where it is comes first: the sidebar is narrow, and findings of one rule all say the same.
  const label = by !== "file" ? place(f) : f.line ? `line ${f.line}` : f.ruleId;
  const severity = f.severity === "blocking" ? "Blocking" : "On trial";
  const ref: Ref = { folder: p.folder, rule: f.ruleId, finding: f.key };
  return {
    id: `${p.folder}|f|${f.key}`, label, description: joined(f.stale && "out of date", short(f.message, 120)),
    ...LOOKS[f.severity], ...(f.stale ? { tint: "muted" } : {}), says: `${severity}: ${short(f.message, 200)}, ${place(f)}${f.stale ? ", out of date" : ""}`,
    tooltip: findingLines(f), context: `finding.${f.severity}${["grep", "change"].includes(f.kind) ? ".try" : ""}${fixable(f) ? ".fix" : ""}`, ref,
    action: f.file ? { open: f.file, folder: p.folder, line: f.line } : { command: "tiffinai.explainRule", args: [{ ref }] },
  };
}

/** One project's findings, then what is broken or was not checked. ``elsewhere``: another folder of the same checkout
 * lists findings that this project has too. */
export function findingNodes(p: ProjectFacts, by: GroupBy, elsewhere = false): Node[] {
  const out: Node[] = group(p.findings, by).map((g) => ({
    id: `${p.folder}|g|${by}|${g.key}`, label: by === "file" && g.key ? base(g.label) : by === "severity" ? `${g.label} (${g.items.length})` : g.label,
    description: by === "severity" ? undefined : by === "file" ? joined(dir(g.key), String(g.items.length)) : String(g.items.length),
    says: `${g.label}, ${count(g.items.length, "finding")}`, expanded: true, children: g.items.map((f) => findingNode(p, f, by)),
  }));
  if (!out.length) out.push(...nothingNodes(p, elsewhere));
  const broken = Object.entries(p.broken), open = !p.findings.length;
  const missed = skipped(p).filter((m) => !m.source || !(m.source in p.broken)); // those are listed as broken already
  if (broken.length) out.push({
    id: `${p.folder}|broken`, label: `Broken rules (${broken.length})`, description: "not checked", expanded: open,
    children: broken.map(([source, why]) => brokenNode(p, source, why)),
  });
  if (missed.length) {
    out.push({
      id: `${p.folder}|missed`, label: `Not checked (${missed.length})`, description: p.last?.outdated ? "out of date" : undefined, expanded: open,
      tooltip: [{ text: "What the last checks could not check. It may break a rule or not: nobody looked." }],
      children: missed.map((m) => ({
        id: `${p.folder}|m|${m.key}`, label: m.label, description: short(m.why, 120), icon: "circle-slash", says: `Not checked: ${m.label}. ${m.why}`,
        tooltip: [{ label: "Not checked", text: m.label }, { label: "Why", text: m.why }], action: m.action,
      })),
    });
  }
  return out;
}

function nothingNodes(p: ProjectFacts, elsewhere: boolean): Node[] {
  const id = (name: string) => `${p.folder}|none|${name}`;
  if (elsewhere) return [{
    id: id("else"), label: "Listed under another folder", description: "same checkout", icon: "info",
    tooltip: [{ text: "This folder is part of the same Git checkout as another open folder. Its findings are listed there, once." }],
  }];
  const none = sayNothingFound(p);
  const rows: Node[] = [{
    id: id("found"), label: none.label, description: short(none.detail, 120), ...LOOK[none.tone], tooltip: [{ text: none.detail }],
  }];
  if (p.last?.report) rows.push({ id: id("view"), label: "View what was checked", icon: "output", action: inProject("tiffinai.showLastCheck", p.folder) });
  if (none.kind === "none ran") rows.push(
    { id: id("review"), label: "Review the project's rules", icon: "checklist", action: { command: "tiffinai.rules.focus" } },
    { id: id("add"), label: "Create Rule", icon: "add", action: inProject("tiffinai.createRule", p.folder) }
  );
  if (p.state === "ready" && (p.last?.state !== "done" || p.last.outdated)) rows.push({
    id: id("check"), label: "Check Changes", description: "all you added", icon: "run-all", action: inProject("tiffinai.checkContribution", p.folder),
  });
  return rows;
}

function brokenNode(p: ProjectFacts, source: string, why: string): Node {
  return {
    id: `${p.folder}|b|${source}`, label: base(source), description: short(why, 120), icon: "warning", tint: "warning",
    says: `Broken rule ${base(source)}: ${why}`,
    tooltip: [{ label: "File", text: source }, { label: "Problem", text: why }, { text: "It is not checked until it is put right." }], context: "broken",
    action: { open: source, folder: p.folder },
  };
}

/** The Findings view. ``listed`` has each finding once, also when two folders are parts of the same checkout. */
export function findingsTree(projects: ProjectFacts[], listed: (folder: string) => Finding[], by: GroupBy): Node[] {
  const usable = projects.filter((p) => ["noRules", "noChecks", "ready"].includes(p.state));
  const nodes = (p: ProjectFacts) => { const own = listed(p.folder); return findingNodes({ ...p, findings: own }, by, !own.length && !!p.findings.length); };
  if (projects.length < 2) return usable.flatMap(nodes);
  return usable.map((p) => {
    const own = tally(listed(p.folder));
    const words = sayTally(own) || (p.findings.length ? "listed under another folder" : lower(sayNothingFound(p).label));
    return {
      id: `${p.folder}|project`, label: p.name, description: words, icon: "folder", expanded: own.blocking + own.trial > 0, ref: { folder: p.folder },
      tooltip: [{ label: "Folder", text: p.folder }], children: nodes(p),
    };
  });
}

// --- rules ------------------------------------------------------------------------------------------------------

export const KINDS: Record<RuleKind, { short: string; long: string }> = {
  grep: { short: "text check", long: "Looks for text in the lines you add" },
  change: { short: "change check", long: "Asks for another file to change too" },
  lint: { short: "linter", long: "Runs a linter" },
  script: { short: "script", long: "Runs a script" },
  guidance: { short: "guidance", long: "Guidance: agents are told, nothing is checked" },
};
export type RuleState = Mode | "guidance" | "broken";
export const STATES: Record<RuleState, string> = { block: "Blocking", trial: "On trial", guidance: "Guidance", broken: "Broken" };
const stateOf = (r: RuleInfo): RuleState => r.mode ?? "guidance";

export interface RuleFilter {
  text?: string;
  file?: boolean; // only those about the file in the editor
  kind?: RuleKind;
  state?: RuleState;
  owner?: string;
  overdue?: boolean;
}

export const isFiltered = (f: RuleFilter): boolean => Object.values(f).some((v) => v !== undefined && v !== false && v !== "");

export interface Shown {
  rules: RuleInfo[];
  broken: Record<string, string>;
  hidden: number;
}

/** The rules a filter leaves. ``about``: the ids of those about the current file, by the engine; undefined for a project
 * that file is not in. */
export function filterRules(rules: RuleInfo[], broken: Record<string, string>, filter: RuleFilter, about?: ReadonlySet<string>): Shown {
  const words = (filter.text ?? "").toLowerCase().split(/\s+/).filter(Boolean);
  const has = (...texts: string[]) => { const all = texts.join("\n").toLowerCase(); return words.every((w) => all.includes(w)); };
  const kept = rules.filter((r) =>
    has(r.id, r.description, r.message, r.why, r.source, r.owner, ...r.paths) && (!filter.file || !!about?.has(r.id)) && (!filter.kind || r.kind === filter.kind) &&
    (!filter.state || stateOf(r) === filter.state) && (!filter.owner || r.owner === filter.owner) && (!filter.overdue || r.overdue));
  // A rule file that can't be read has no kind or owner. Which files it is about is not known either, so the filter for
  // the current file leaves it: it may be one that should have been checked.
  const possible = !filter.kind && !filter.owner && !filter.overdue && (!filter.state || filter.state === "broken");
  const left = Object.fromEntries(Object.entries(broken).filter(([source, why]) => possible && has(source, why)));
  return { rules: kept, broken: left, hidden: rules.length + Object.keys(broken).length - kept.length - Object.keys(left).length };
}

/** A filter in words, for the line above the rules. */
export function sayFilter(f: RuleFilter, file = ""): string {
  return [
    f.file && `about ${file ? base(file) : "the current file"}`, f.state && lower(STATES[f.state]), f.kind && KINDS[f.kind].short, f.owner && `owner ${f.owner}`,
    f.overdue && "review overdue", f.text && `“${short(f.text, 40)}”`,
  ].filter(Boolean).join(", ");
}

export interface FilterChoice {
  section: string;
  label: string;
  description: string;
  icon: string;
  on: boolean; // it is part of the filter now: choosing it takes it out
  next: RuleFilter;
}

/** What the filter can be set to. Each choice adds to the filter there is, and only what the project has is offered. */
export function filterChoices(rules: RuleInfo[], broken: Record<string, string>, now: RuleFilter, file = ""): FilterChoice[] {
  const out: FilterChoice[] = [];
  const add = (section: string, label: string, n: number | undefined, icon: string, change: RuleFilter) => {
    const [key, value] = Object.entries(change)[0] as [keyof RuleFilter, unknown], on = now[key] === value;
    if (n !== 0 || on) out.push({
      section, label, description: joined(n !== undefined && String(n), on && "on, choose to take it out"), icon, on,
      next: on ? { ...now, [key]: undefined } : { ...now, ...change },
    });
  };
  if (file || now.file) add("Current file", "Rules About the Current File", undefined, "file", { file: true });
  for (const state of ["block", "trial", "guidance"] as const) add("State", STATES[state], rules.filter((r) => stateOf(r) === state).length, STATE_ICONS[state], { state });
  add("State", STATES.broken, Object.keys(broken).length, STATE_ICONS.broken, { state: "broken" });
  for (const kind of ["grep", "change", "lint", "script"] as const) add(
    "Type of check", KINDS[kind].long, rules.filter((r) => r.kind === kind).length, "symbol-method", { kind }
  );
  add("Owner and review", "Review Overdue", rules.filter((r) => r.overdue).length, "calendar", { overdue: true });
  for (const owner of [...new Set(rules.map((r) => r.owner).filter(Boolean))].sort()) add(
    "Owner and review", owner, rules.filter((r) => r.owner === owner).length, "person", { owner }
  );
  if (file && out[0]?.section === "Current file") out[0].description = joined(base(file), out[0].description);
  return out;
}

const STATE_ICONS: Record<RuleState, string> = { block: "shield", trial: "beaker", guidance: "book", broken: "warning" };

const MODES: Record<Mode | "guidance", string> = {
  block: "Blocking: tiffinai check fails on it", trial: "On trial: it reports, and blocks nothing", guidance: "Guidance: agents are told, nothing is checked",
};

export function ruleLines(r: RuleInfo, findings: number): Line[] {
  return [
    { text: r.description || r.id },
    ...(r.message && r.message !== r.description ? [{ label: "What to do", text: r.message }] : []),
    ...(r.why ? [{ label: "Why", text: r.why }] : []),
    { label: "Mode", text: MODES[r.mode ?? "guidance"] },
    ...(r.mode ? [{ label: "Check", text: KINDS[r.kind].long }] : []),
    ...(r.require.length ? [{ label: "Must change too", text: r.require.join(", ") }] : []),
    { label: "About", text: r.paths.join(", ") || "every file" },
    ...(r.owner ? [{ label: "Owner", text: r.owner }] : []),
    ...(r.review_by ? [{ label: "Review by", text: `${r.review_by}${r.overdue ? " (overdue)" : ""}` }] : []),
    ...(r.command ? [{ label: "Command", text: r.command }] : []),
    ...(r.command && r.allowed !== null ? [{ label: "Allowed", text: r.allowed ? "yes, you approved it on this computer" : "no: it does not run until you approve it" }] : []),
    ...(findings ? [{ label: "Findings now", text: String(findings) }] : []),
    { label: "File", text: r.source },
  ];
}

function ruleNode(p: ProjectFacts, r: RuleInfo): Node {
  const n = p.findings.filter((f) => f.ruleId === r.id).length, scope = r.paths.join(", ") || "every file";
  const notes = [n && count(n, "finding"), r.allowed === false && "needs approval", r.overdue && "review overdue"];
  const description = joined(...notes, r.mode ? KINDS[r.kind].short : "", scope);
  return {
    id: `${p.folder}|r|${r.id}`, label: r.id, description, icon: STATE_ICONS[stateOf(r)], says: `${r.id}, ${lower(STATES[stateOf(r)])}: ${description}`,
    tooltip: ruleLines(r, n),
    context: `rule.${r.mode ?? "guidance"}.${r.kind}`, ref: { folder: p.folder, rule: r.id }, action: { open: r.source, folder: p.folder },
  };
}

/** One project's rules in groups; a group without rules is left out. */
export function ruleNodes(p: ProjectFacts, shown: Shown, filtered: boolean): Node[] {
  const by = (state: RuleState) => shown.rules.filter((r) => stateOf(r) === state).sort((a, b) => a.id.localeCompare(b.id)).map((r) => ruleNode(p, r));
  const only = !shown.rules.some((r) => r.mode) && !Object.keys(shown.broken).length;
  // The id of a filtered group is another one, so that what was closed before does not hide what was looked for.
  const node = (state: RuleState, children: Node[], expanded: boolean): Node[] => children.length ? [{
    id: `${p.folder}|${filtered ? "only" : "all"}|${state}`, label: `${STATES[state]} (${children.length})`,
    description: state === "broken" ? "not checked" : undefined, expanded: expanded || filtered, children,
  }] : [];
  return [
    ...node("block", by("block"), true), ...node("trial", by("trial"), true), ...node("guidance", by("guidance"), only),
    ...node("broken", Object.entries(shown.broken).map(([source, why]) => brokenNode(p, source, why)), true),
  ];
}

export interface RulesView {
  nodes: Node[];
  message: string; // above the rules, while a filter is on
}

/** The Project Rules view. Empty without a filter when no project has rules: the welcome text says what to do. */
export function rulesTree(projects: ProjectFacts[], filter: RuleFilter, current?: { folder: string; rel: string; ids: ReadonlySet<string>; error?: string }): RulesView {
  const on = isFiltered(filter), several = projects.length > 1;
  const all = projects.filter((p) => ["noRules", "noChecks", "ready"].includes(p.state)).map((p) => {
    const shown = filterRules(p.rules, p.broken, filter, current?.folder === p.folder ? current.ids : undefined);
    return { p, shown, nodes: ruleNodes(p, shown, on), total: p.rules.length + Object.keys(p.broken).length };
  });
  const total = all.reduce((n, x) => n + x.total, 0), hidden = all.reduce((n, x) => n + x.shown.hidden, 0);
  const nodes = !several ? all.flatMap((x) => x.nodes) : total || !on ? all.filter((x) => x.nodes.length || !on).map(({ p, nodes: children, shown }): Node => ({
    id: `${p.folder}|project`, label: p.name, description: children.length ? count(
      shown.rules.length + Object.keys(shown.broken).length, "rule"
    ) : "no rules yet", icon: "folder", expanded: true, ref: { folder: p.folder },
    tooltip: [{ label: "Folder", text: p.folder }], children: children.length ? children : [{
      id: `${p.folder}|create`, label: "Create Rule", icon: "add", action: inProject("tiffinai.createRule", p.folder),
    }],
  })) : [];
  if (!on || !total) return { nodes, message: "" };
  const says = sayFilter(filter, current?.rel);
  if (filter.file && !current) return { nodes: [clearNode], message: "Open a file of the project to see the rules about it." };
  if (filter.file && current?.error) return { nodes: [clearNode], message: `The rules about ${base(current.rel)} could not be read: ${short(current.error, 200)}` };
  const message = hidden === total ? `No rule matches: ${says}. ${count(hidden, "rule")} hidden.` : `${total - hidden} of ${count(total, "rule")}: ${says}. ${hidden} hidden.`;
  return { nodes: nodes.length ? nodes : [clearNode], message };
}

const clearNode: Node = { id: "clear", label: "Clear Rule Filter", description: "no rule to show", icon: "clear-all", action: { command: "tiffinai.clearRuleFilter" } };

// --- insights ---------------------------------------------------------------------------------------------------

const VIEW: Action = { command: "tiffinai.viewInsights" };
const FIXED = "Fixed means that a later edit of the file was checked and no longer had the problem.";

/** A few numbers, each measured or marked as estimated. They all come from the engine. */
export function insightNodes(i: Insights): Node[] {
  const out: Node[] = [];
  const { rework, overhead } = i;
  if (rework) {
    const block = rework.block.total, trial = rework.trial.total, problems = block.problems + trial.problems, edits = block.edits + trial.edits;
    if (!rework.counting) out.push({
      id: "off", label: "Counting is off", description: "nothing new is added", icon: "info",
      tooltip: [{ text: "Turn it on with: tiffinai settings rework on" }], action: VIEW,
    });
    if (!edits && !problems) {
      out.push({
        id: "none", label: "Nothing was counted yet", description: "needs edits by Claude Code", icon: "info",
        tooltip: [{ text: "Counted when Claude Code edits files a check is about, once Tiffin AI's hooks are set up for it." }], action: VIEW,
      });
    } else {
      const worst = mostBroken([...rework.block.rules, ...rework.trial.rules]).slice(0, 5);
      if (worst.length) {
        out.push({
          id: "broken", label: "Most broken rules", expanded: true,
          tooltip: [{ text: "Distinct problems that Claude Code's own edits brought in, by rule. Observed, not estimated." }],
          children: worst.map((r) => ({
            id: `broken|${r.rule}`, label: r.rule, description: `${count(r.problems, "problem")}${r.trial ? ", on trial" : ""}`, icon: "warning",
            tooltip: [
              { label: "Rule", text: r.rule }, { label: "Problems", text: String(r.problems) }, { label: "Fixed in the same request", text: String(r.same) },
              { text: FIXED },
            ],
            action: VIEW,
          })),
        });
      } else {
        out.push({
          id: "broken", label: "No problems counted", description: `in ${count(edits, "edit")}`, icon: "circle-large-outline",
          tooltip: [{ text: "Claude Code's edits of files that a check is about. An edit whose rules could not run is not a pass: see all the numbers." }],
          action: VIEW,
        });
      }
      if (problems) {
        out.push(
          {
            id: "fixed", label: `${block.same_request + trial.same_request} of ${count(problems, "problem")} fixed`, description: "in the same request",
            icon: "tools",
            tooltip: [{ text: `Of the problems Claude Code's edits brought in, how many were gone before the request ended. ${FIXED} Observed.` }],
            action: VIEW,
          },
          {
            id: "modes", label: `${block.problems} blocking, ${trial.problems} on trial`, description: "problems", icon: "shield",
            tooltip: [{ text: "Problems from blocking rules, and from rules on trial, which block nothing and which the agent is not told to fix. Observed." }],
            action: VIEW,
          },
        );
      }
    }
  }
  if (overhead) {
    out.push({
      id: "overhead", label: `${count(overhead.start, "token")} at the start`, description: "estimated", icon: "dashboard", action: VIEW,
      tooltip: [
        { text: "What Tiffin AI adds to a session with its first prompt. Estimated at 4 characters a token." },
        { label: "At most, when files are opened", text: `${count(overhead.byFile.tokens, "token")} for ${count(overhead.byFile.rules, "rule")}` },
        { label: "At most, by task", text: `${count(overhead.byTask.tokens, "token")} for ${count(overhead.byTask.rules, "rule")}` },
        ...(overhead.mcpStart ? [{ label: "MCP server, at the start", text: count(overhead.mcpStart, "token") }] : []),
      ],
    });
  }
  for (const [part, why] of Object.entries(i.errors)) out.push({
    id: `error|${part}`, label: part === "overhead" && i.overhead ? "What it did add could not be measured" : `${PARTS[part] ?? "A part"} could not be read`, description: short(why, 120), icon: "warning", tooltip: [{ text: why }],
    action: VIEW,
  });
  if (!out.length) out.push({
    id: "none", label: "No numbers yet", description: "needs edits by Claude Code", icon: "info",
    tooltip: [{ text: "Counted when Claude Code edits files a check is about." }], action: VIEW,
  });
  return out;
}

const PARTS: Record<string, string> = { rework: "Broken rules", overhead: "The overhead", usage: "Usage" };

/** Problems by rule, over all kinds of agent and both modes. */
export function mostBroken(rows: ReworkRule[]): { rule: string; problems: number; same: number; trial: boolean }[] {
  const out = new Map<string, { rule: string; problems: number; same: number; trial: boolean }>();
  for (const r of rows) {
    const own = out.get(r.rule) ?? { rule: r.rule, problems: 0, same: 0, trial: true };
    out.set(r.rule, { ...own, problems: own.problems + r.problems, same: own.same + r.same_request, trial: own.trial && r.mode === "trial" });
  }
  return [...out.values()].filter((r) => r.problems).sort((a, b) => b.problems - a.problems || a.rule.localeCompare(b.rule));
}

// --- the status bar ---------------------------------------------------------------------------------------------

export interface StatusFacts {
  window: ViewState;
  project?: ProjectFacts; // the one of the active file, or the last one that was used
  file?: FileFacts;
}

export interface StatusText {
  icon: string;
  text: string;
  says: string; // for screen readers
}

const stateNow = (s: StatusFacts): ViewState => (WINDOW.includes(s.window) || !s.project ? s.window : s.project.state);

/** The few words in the status bar. "Checked" is said only of the active file as it is on screen, when every rule about
 * it ran and found nothing. */
export function statusText(s: StatusFacts): StatusText {
  const say = (icon: string, text: string, more: string): StatusText => ({ icon, text, says: `Tiffin AI: ${more}` });
  const state = stateNow(s), p = s.project;
  switch (state) {
    case "noFolder": return say("checklist", "Tiffin AI", "no folder is open");
    case "virtual": return say("circle-slash", "Tiffin: Not checked", "it can't check files in a virtual workspace");
    case "untrusted": return say("circle-slash", "Tiffin: Not checked", "nothing is checked until you trust this folder");
    case "noCli": return say("tools", "Tiffin: Setup required", "the tiffinai command was not found");
    case "incompatible": return say("tools", "Tiffin: Setup required", "the tiffinai command is too old");
    case "notSetUp": return say("tools", "Tiffin: Setup required", "this project is not set up");
    case "failed": return say("debug-disconnect", "Tiffin: Offline", "the engine is not running, so nothing is checked");
    case "starting": return say("loading~spin", "Tiffin AI", "starting");
    case "idle": return say("checklist", "Tiffin AI", "not started yet");
  }
  if (!p) return say("checklist", "Tiffin AI", "ready");
  if (p.running || s.file?.status?.state === "checking") return say("sync~spin", "Tiffin: Checking…", "checking");
  const t = tally(p.findings), n = t.blocking + t.trial;
  if (n) return say(
    t.blocking ? "error" : "warning", `Tiffin: ${count(n, "issue")}`,
    `${count(t.blocking, "blocking finding")} and ${count(t.trial, "trial finding")} in ${p.name}${t.stale ? `, ${t.stale} out of date` : ""}`
  );
  if (!s.file) return say("checklist", "Tiffin AI", "no file of the project is open");
  if (state === "noRules") return say("circle-slash", "Tiffin: Not checked", "this project has no rules yet");
  if (state === "noChecks") return say("circle-slash", "Tiffin: Not checked", "no rule of this project has a check");
  const said = sayFile(p, s.file), more = `${base(s.file.rel)} ${said.words}`;
  if (said.outcome === "passed") return say("pass", "Tiffin: Checked", more);
  if (said.outcome === "partial") return say("circle-large-outline", "Tiffin: Partly checked", more);
  if (said.state === "covered") return say("checklist", "Tiffin AI", more);
  return say("circle-slash", "Tiffin: Not checked", more);
}

export interface Pass {
  what: string;
  at: number;
}

/** The newest check that passed, of what is known now. A pass stays true of its own time, also when files change after. */
export function newestPass(p: ProjectFacts, before?: Pass): Pass | undefined {
  const passes: Pass[] = p.files.flatMap(({ rel, status: s }) => (s.report?.outcome === "passed" ? [{ what: base(rel), at: s.at }] : []));
  if (p.last?.state === "done" && p.last.report?.outcome === "passed") passes.push({ what: p.last.asked.files ? "the files you picked" : "your changes", at: p.last.at });
  if (before) passes.push(before);
  return passes.sort((a, b) => b.at - a.at)[0];
}

const ENGINE: Record<ProjectState, string> = {
  idle: "not started yet", starting: "starting", noCli: "the tiffinai command was not found", incompatible: "tiffinai is too old for this extension", failed: "not running",
  notSetUp: "running", noRules: "running", noChecks: "running", ready: "running",
};

/** What the status bar's tooltip says. Times are clock times: the text stays as it is until something happens. */
export function statusLines(s: StatusFacts, pass: Pass | undefined, now: number): Line[] {
  if (s.window === "noFolder") return [{ text: "Open a folder to check it with Tiffin AI." }];
  if (s.window === "virtual") return [{ text: "Tiffin AI checks files on disk, so it can't work in a virtual workspace." }];
  if (s.window === "untrusted") return [{ text: "Nothing is checked until you trust this folder: Tiffin AI runs a command in it." }];
  const p = s.project, out: Line[] = [];
  if (!p) return [{ text: "No project is open." }];
  if (s.file && p.state === "ready") {
    const said = sayFile(p, s.file), ran = said.report?.rules ?? [];
    out.push({ label: "Current file", text: `${s.file.rel}: ${said.words}` });
    const when = said.state === "current" ? "" : " (last time)";
    if (said.report) out.push({
      label: "Rules that ran on it",
      text: ran.length ? `${ran.length}${when}: ${ran.slice(0, 8).join(", ")}${ran.length > 8 ? ` and ${ran.length - 8} more` : ""}` : `none${when}`,
    });
  }
  if (["noRules", "noChecks", "ready"].includes(p.state)) {
    const t = tally(p.findings), missed = skipped(p);
    out.push({ label: "Last check that passed", text: pass ? `${pass.what}, ${clock(pass.at, now)}` : "none since the window opened" });
    const from = (n: number, severity: Finding["severity"]) =>
      n ? `${n}, ${sayScope(p.findings.filter((f) => f.severity === severity), p.last)}` : p.state === "ready" ? "0 in what was checked" : "0";
    const names = missed.slice(0, 5).map((m) => m.label).join(", ") + (missed.length > 5 ? ` and ${missed.length - 5} more` : "");
    out.push({ label: "Blocking findings", text: from(t.blocking, "blocking") }, { label: "Trial findings", text: from(t.trial, "trial") });
    if (t.stale) out.push({ label: "Out of date", text: `${count(t.stale, "finding")}: something changed since` });
    out.push({
      label: "Not checked",
      text: missed.length ? `${missed.length}: ${names}` : p.files.length || p.last ? "nothing was skipped" : "nothing was checked yet",
    });
  }
  out.push({ label: "Project", text: `${p.name}, ${NEEDS[p.state]?.words ?? (p.state === "ready" ? "ready" : sayProject(p))}` });
  out.push({
    label: "Engine",
    text: `${p.version ? `tiffinai ${p.version}, ` : ""}${ENGINE[p.state]}${p.state === "failed" && p.problem ? `. ${short(p.problem, 200)}` : ""}`,
  });
  return out;
}

export interface MenuItem {
  section?: string; // starts a new part of the menu
  icon: string;
  label: string;
  detail?: string;
  command: string;
}

/** What the status bar's menu offers: first what is needed, then the everyday commands that can work now. */
export function statusMenu(s: StatusFacts): MenuItem[] {
  const state = stateNow(s), p = s.project, first: MenuItem[] = [];
  const start: MenuItem[] = [{ icon: "play", label: "Try a Demo", command: "tiffinai.demo" }, { icon: "rocket", label: "Get Started", command: "tiffinai.getStarted" }];
  const settings: MenuItem = { icon: "gear", label: "Settings", command: "tiffinai.openSettings" };
  if (state === "noFolder") return [{ icon: "folder-opened", label: "Open Folder", command: "vscode.openFolder" }, ...start, settings];
  if (state === "virtual") return [{ icon: "book", label: "Open Documentation", command: "tiffinai.openDocs" }, settings];
  if (state === "untrusted") return [{
    icon: "shield", label: "Manage Workspace Trust", detail: "Nothing is checked until you trust this folder", command: "workbench.trust.manage",
  }, settings];
  if (state === "noCli" || state === "incompatible") {
    return [
      {
        icon: "cloud-download", label: state === "noCli" ? "Install tiffinai…" : "Update tiffinai…",
        detail: state === "noCli" ? "The command was not found on this computer" : "The command here is too old for this extension",
        command: "tiffinai.install",
      },
      { icon: "refresh", label: "Look Again", command: "tiffinai.retry" }, { icon: "question", label: "Troubleshooting", command: "tiffinai.openTroubleshooting" }, settings,
    ];
  }
  if (state === "failed") return [
    { icon: "refresh", label: "Retry", detail: "The engine is not running, so nothing is checked", command: "tiffinai.retry" },
    { icon: "output", label: "Show Output", command: "tiffinai.showOutput" },
    { icon: "question", label: "Troubleshooting", command: "tiffinai.openTroubleshooting" }, settings,
  ];
  if (state === "notSetUp") return [
    { icon: "add", label: "Set Up This Project", detail: "You see every file it would add first", command: "tiffinai.initProject" }, ...start,
    { icon: "pulse", label: "Project Health", command: "tiffinai.doctor" }, settings,
  ];
  if (p?.running) first.push({ icon: "stop-circle", label: "Cancel Check", detail: "Your changes are being checked", command: "tiffinai.cancelCheck" });
  if (state === "noRules" || state === "noChecks") first.push({
    icon: "library", label: "Browse Rule Templates", detail: "No rule has a check yet, so nothing is checked", command: "tiffinai.browseTemplates",
  });
  const wait = p ? waiting(p).length : 0;
  if (wait) first.push({
    icon: "lock", label: "Review Commands That Rules Run", detail: `${count(wait, "command")} ${wait === 1 ? "waits" : "wait"} for your approval`,
    command: "tiffinai.approveCommands",
  });
  const t = p ? tally(p.findings) : undefined, n = t ? t.blocking + t.trial : 0;
  return [
    ...first,
    ...(s.file ? [{
      section: "Check", icon: "check", label: "Check Current File", detail: p ? `${base(s.file.rel)}: ${sayFile(p, s.file).words}` : base(s.file.rel),
      command: "tiffinai.checkFile",
    }] : []),
    ...(p?.running ? [] : [{
      ...(s.file ? {} : { section: "Check" }), icon: "run-all", label: "Check Changes", detail: "Everything your branch adds, as a pull request would be",
      command: "tiffinai.checkContribution",
    }]),
    { icon: "list-tree", label: "Show Findings", detail: t && n ? sayTally(t) : undefined, command: "tiffinai.showFindings" },
    ...(s.file ? [{ section: "Rules", icon: "file", label: "Show Rules for Current File", command: "tiffinai.showFileRules" }] : []),
    { ...(s.file ? {} : { section: "Rules" }), icon: "add", label: "Create Rule", command: "tiffinai.createRule" },
    { section: "Project", icon: "eye", label: "Inspect Context", detail: "What an agent would be sent for a task", command: "tiffinai.inspectContext" },
    { icon: "pulse", label: "Project Health", command: "tiffinai.doctor" },
    settings,
  ];
}

// --- in the editor ----------------------------------------------------------------------------------------------

/** What to write after the lines of an editor: one note a line, blocking ones first. Findings that are out of date are
 * left out, because their line may have moved. */
export function lineNotes(findings: Finding[]): { line: number; text: string }[] {
  const lines = new Map<number, Finding[]>();
  for (const f of findings) if (f.line && !f.stale) lines.set(f.line, [...(lines.get(f.line) ?? []), f]);
  return [...lines].sort(([a], [b]) => a - b).map(([line, found]) => {
    const [first] = [...found].sort((a, b) => a.severity.localeCompare(b.severity));
    return { line, text: `${first.severity === "trial" ? "On trial: " : ""}${short(first.message, 120)}${found.length > 1 ? ` (and ${found.length - 1} more)` : ""}` };
  });
}
