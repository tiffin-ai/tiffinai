// The commands that check something, and the pages that say what came of it. Whoever asks for a check always gets an
// answer, in the words of checks/describe.ts. Checks read files from disk: with unsaved changes you are asked first,
// and nothing is ever saved without a yes.

import * as path from "node:path";
import * as vscode from "vscode";
import { App, attempt, explain, openAt, tell, terminal, usable, withProgress } from "../app";
import { sayOutcome, sayUnchecked, summary } from "../checks/describe";
import { visible } from "../checks/edits";
import { ChangesOptions, LastCheck } from "../checks/service";
import { CheckReport, CommandRule, readApprovals, Unchecked, Violation } from "../engine/protocol";
import { findingFor, projectFrom, readRef, refTo } from "../shared/refs";
import { count, short } from "../shared/util";
import { Action, Block, Handlers, PageModel, Row, Section, showPage, State } from "../webview/page";
import { panelOf } from "../webview/host";
import { needsSetup } from "../webview/builder";
import { uriOf } from "../workspace/manager";
import { Project } from "../workspace/project";

type Button = { title: string; run: () => unknown };
const button = (title: string, command: string, ...args: unknown[]): Button => ({ title, run: () => vscode.commands.executeCommand(`tiffinai.${command}`, ...args) });
const showOutput = (app: App): Button => ({ title: "Show Output", run: () => app.output.show() });

// --- pages that keep up ---------------------------------------------------------------------------------------------

const live = new Map<string, { make: () => PageModel; said: string }>();

/** Show a page that ``refreshLive`` can draw again. */
export function showLive(app: App, id: string, make: () => PageModel, handlers: Handlers): void {
  const model = make();
  showPage(app, id, model, handlers, { onClosed: () => live.delete(id) });
  live.set(id, { make, said: JSON.stringify(model) });
}

/** Draw a page again if it is open and would say something else now. It doesn't come to the front. */
export function refreshLive(id: string): void {
  const page = live.get(id), panel = panelOf(`page:${id}`);
  if (!page || !panel) return;
  const model = page.make(), said = JSON.stringify(model);
  if (said === page.said) return;
  page.said = said;
  panel.post({ type: "page", model });
}

/** A place in the project as a page sends it back: "12:app/a.py", with 0 for no line. */
export const atPlace = (file: string, line: number | null = null): string => `${line ?? 0}:${file}`;

/** Open what a page asked for. The page is not trusted: `openAt` refuses what is not in the project. */
export async function openPlace(project: Project, place: string): Promise<void> {
  const at = /^(\d{1,9}):([^\0]+)$/.exec(place);
  if (at) await openAt(project, at[2], Number(at[1]) || null);
}

/** Whether a project's engine answers. Says what is wrong if it doesn't. */
async function ready(app: App, project: Project): Promise<boolean> {
  if (await project.ensure()) return true;
  void explain(app, project);
  return false;
}

// --- unsaved files ----------------------------------------------------------------------------------------------------

/** What to check when some files have unsaved changes: "saved" (there are none, or they are saved now), "disk" (the
 * saved versions, as chosen), or undefined for not at all. */
async function settle(docs: vscode.TextDocument[]): Promise<"saved" | "disk" | undefined> {
  if (!docs.length) return "saved";
  const one = docs.length === 1, names = docs.map((d) => path.basename(d.uri.fsPath)).join(", ");
  const picked = await vscode.window.showQuickPick([
    { label: one ? "Save and check" : "Save all and check", description: short(names, 100), save: true },
    { label: one ? "Check the saved version" : "Check the saved versions", description: "without the changes you have not saved", save: false },
  ], { placeHolder: `${one ? `${names} has` : `${count(docs.length, "file")} have`} unsaved changes. Checks read files from disk.` });
  if (!picked) return undefined;
  if (!picked.save) return "disk";
  for (const doc of docs) {
    if (doc.isDirty && !(await doc.save())) {
      void tell("error", `${path.basename(doc.uri.fsPath)} could not be saved, so nothing was checked.`);
      return undefined;
    }
  }
  return "saved";
}

const dirtyIn = (project: Project, among: (rel: string) => boolean = () => true) =>
  vscode.workspace.textDocuments.filter((d) => d.isDirty && d.uri.scheme === "file" && !!project.rel(d.uri.fsPath) && among(project.rel(d.uri.fsPath)));

// --- one file ---------------------------------------------------------------------------------------------------------

/** A project for a file, or undefined after saying why there is none. */
async function projectFor(app: App, uri: vscode.Uri): Promise<Project | undefined> {
  if (uri.scheme === "untitled") {
    const saveAs: Button = { title: "Save As…", run: () => vscode.commands.executeCommand("workbench.action.files.saveAs") };
    void tell("info", "This file is not saved yet. Checks read files from disk: save it in the project first.", saveAs);
    return undefined;
  }
  if (uri.scheme !== "file") {
    void tell("info", "This is not a file on disk, so it can't be checked. Open the file itself from the project.");
    return undefined;
  }
  if (app.manager.projects.length && !app.manager.forUri(uri)) {
    void tell("info", `${path.basename(uri.fsPath)} is not in a folder that is open here, so no project's rules are about it.`);
    return undefined;
  }
  const project = await usable(app, uri);
  if (project && !project.rel(uri.fsPath)) {
    void tell("info", `${path.basename(uri.fsPath)} is not a file of ${project.name} that rules can be about.`);
    return undefined;
  }
  return project;
}

async function checkFile(app: App, arg: unknown): Promise<void> {
  const about = readRef(arg)?.finding ? findingFor(app, arg) : undefined; // from the menu of a finding
  if (readRef(arg)?.finding && !about) return;
  if (about && !about.finding.file) return checkChanges(app, about.project);
  const uri = about ? uriOf(about.project, about.finding.file) : arg instanceof vscode.Uri ? arg : vscode.window.activeTextEditor?.document.uri;
  if (!uri) {
    void tell("info", "Open a file to check it.", button("Check Changes", "checkContribution"));
    return;
  }
  const project = await projectFor(app, uri);
  if (!project) return;
  const name = path.basename(uri.fsPath), key = uri.toString();
  const chosen = await settle(vscode.workspace.textDocuments.filter((d) => d.isDirty && d.uri.toString() === key));
  if (!chosen) return;
  const report = await withProgress(`Checking ${name}`, () => app.checks.checkFile(uri), true);
  if (report) sayFile(project, uri, `${name}${chosen === "disk" ? " as it was last saved, without your unsaved changes" : ""}`, report);
  else sayNoReport(app, project, uri, name);
}

/** The file's check gave no report: say why, never nothing. */
function sayNoReport(app: App, project: Project, uri: vscode.Uri, name: string): void {
  const status = app.checks.status(uri);
  if (!status) {
    void tell("warning", `${name} is not on disk any more, so it was not checked.`);
  } else if (status.state === "tooBig") {
    void tell("warning", `${name} is over 2 MB, so it is not checked on its own. Check Changes covers it.`, button("Check Changes", "checkContribution", refTo(project, {})));
  } else if (status.state !== "failed") {
    const text = `${name} was written again while it was checked, so that result was dropped. It is being checked once more.`;
    void tell("info", text, button("Show Rules for Current File", "showFileRules", uri));
  } else if (!project.usable) {
    void explain(app, project);
  } else {
    const retry: Button = { title: "Retry", run: () => { project.forgive(); return vscode.commands.executeCommand("tiffinai.checkFile", uri); } };
    void tell("error", `${name} was not checked: ${status.error}`, retry, showOutput(app));
  }
}

function sayFile(project: Project, uri: vscode.Uri, name: string, report: CheckReport): void {
  const text = `${name}: ${summary(report)}`, here = refTo(project, {});
  const rules = button("Show Rules for Current File", "showFileRules", uri), changes = button("Check Changes", "checkContribution", here);
  // A file's check runs no commands and sees only a part of the change: what that left out, Check Changes can do.
  const elsewhere = report.unchecked.some((u) => u.reason === "approval" || u.reason === "whole_change" || u.reason === "did_not_finish");
  switch (report.outcome) {
    case "passed": return void tell("result", text); // no button: only wanted by those who want every message
    case "findings":
    case "trial": return void tell("result", text, button("View Findings", "showFindings"));
    case "partial": return void tell("warning", text, elsewhere ? changes : rules);
    case "approval_needed": return void tell("warning", text, button("Review Commands", "approveCommands", here), changes);
    case "no_rules": return void tell("result", text, button("Create Rule", "createRule", here));
    case "no_changes":
    case "not_applicable": return void tell("result", text, rules);
    default: return void tell("warning", text, elsewhere ? changes : rules);
  }
}

// --- the whole change -------------------------------------------------------------------------------------------------

async function checkChanges(app: App, project: Project, asked: ChangesOptions = {}): Promise<void> {
  if (app.checks.running(project)) {
    void tell("info", `The changes in ${project.name} are being checked already.`, button("Cancel Check", "cancelCheck", refTo(project, {})));
    return;
  }
  const { files } = asked;
  const chosen = await settle(dirtyIn(project, (rel) => !files || files.some((f) => rel === f || rel.startsWith(`${f}/`))));
  if (!chosen) return;
  const what = files ? count(files.length, "selected item") : "the changes";
  const last = await withProgress(`Tiffin AI: checking ${what} in ${project.name}`, (signal) => app.checks.checkChanges(project, asked, signal));
  if (last?.state === "done" && last.report?.rules.length) app.manager.step("check"); // the walkthrough's last step: something was checked
  if (last) sayChanges(app, project, last, chosen === "disk");
  else void tell("info", `The changes in ${project.name} are being checked already.`, button("Cancel Check", "cancelCheck", refTo(project, {})));
}

const again = (app: App, project: Project, asked: ChangesOptions) => attempt(app, "The changes could not be checked", () => checkChanges(app, project, asked));

function sayChanges(app: App, project: Project, last: LastCheck, saved: boolean): void {
  if (last.state === "cancelled") {
    vscode.window.setStatusBarMessage("$(circle-slash) Tiffin AI: the check was cancelled, so its result is not known.", 8_000);
    return;
  }
  if (last.state === "failed" || !last.report) {
    const retry: Button = { title: "Retry", run: () => { project.forgive(); return again(app, project, last.asked); } };
    if (!project.usable) void explain(app, project);
    else void tell("error", `The changes were not checked: ${last.error || "no result came back."}`, retry, showOutput(app));
    return;
  }
  const { report } = last;
  const whose = app.manager.projects.length > 1 ? `${project.name}: ` : "";
  const text = whose + [summary(report), ...aside(project, last), ...(saved ? ["Unsaved changes were not looked at."] : [])].join(" ");
  const details: Button = { title: "Details", run: () => showCheck(app, project) };
  const here = refTo(project, {});
  const review = report.unchecked.some((u) => u.reason === "approval") ? [button("Review Commands", "approveCommands", here)] : [];
  switch (report.outcome) {
    case "passed": return void tell("result", text);
    case "findings": return void tell("warning", text, button("View Findings", "showFindings"), details, ...review);
    case "trial": return void tell("result", text, button("View Findings", "showFindings"), details, ...review);
    case "no_rules": return void tell("result", text, button("Create Rule", "createRule", here), button("Browse Templates", "browseTemplates"));
    case "no_changes": return void tell("result", text, button("Check Changes Against…", "checkAgainst", here), details);
    case "not_applicable": return void tell("result", text, details);
    default: return void tell("warning", text, ...review, details); // partial, approval_needed, not_checked
  }
}

/** Rules about the change as a whole say nothing about picked files. Said once: the report itself may say it already. */
function aside(project: Project, last: LastCheck): string[] {
  if (!last.asked.files || last.report?.unchecked.some((u) => u.reason === "whole_change") || !project.checks.some((r) => r.kind === "change")) return [];
  return ["Rules about the whole change are not checked for selected files: Check Changes checks them."];
}

// --- what to compare with ---------------------------------------------------------------------------------------------

/** The branches VS Code's own git extension knows of, if it is there. Read with care: it is another program's answer. */
async function branches(app: App, project: Project): Promise<string[]> {
  try {
    const git = vscode.extensions.getExtension("vscode.git");
    if (!git) return [];
    const api = (git.isActive ? git.exports : await git.activate())?.getAPI?.(1);
    const refs: unknown = await api?.getRepository?.(vscode.Uri.file(project.root))?.getBranches?.({ remote: true });
    const names = (Array.isArray(refs) ? refs : []).map((r: { name?: unknown } | null) => r?.name);
    return [...new Set(names.filter((n): n is string => typeof n === "string" && isBase(n) && !n.endsWith("/HEAD")))];
  } catch (error) {
    app.log(`branches: ${(error as Error).message}`);
    return [];
  }
}

/** Whether a text can name a branch or commit, and not an option or two of them. Whether it exists, the engine says. */
const isBase = (text: string): boolean => /^[^\s\0-][^\s\0]{0,250}$/.test(text);

type BaseItem = vscode.QuickPickItem & { base?: string; chosen?: boolean };

async function askBase(app: App, project: Project): Promise<{ base?: string } | undefined> {
  const pick = vscode.window.createQuickPick<BaseItem>();
  const first: BaseItem[] = [
    { label: "$(git-branch) The project's main branch", description: "default, as tiffinai check does", chosen: true },
    { label: "$(git-commit) The last commit", description: "HEAD: only what is not committed yet", base: "HEAD", chosen: true },
  ];
  let known: BaseItem[] = [];
  const list = () => {
    const typed = pick.value.trim();
    const items: BaseItem[] = [...first, ...(known.length ? [{ label: "Branches", kind: vscode.QuickPickItemKind.Separator }, ...known] : [])];
    if (isBase(typed) && !known.some((k) => k.base === typed)) {
      items.push({ label: `$(edit) Compare with "${typed}"`, description: "a branch, tag or commit", base: typed, chosen: true, alwaysShow: true });
    }
    pick.items = items;
  };
  pick.title = `Check Changes in ${project.name} Against`;
  pick.placeholder = "Choose what to compare with, or type a branch, tag or commit";
  pick.matchOnDescription = true;
  pick.busy = true;
  list();
  void branches(app, project).then((names) => {
    known = names.map((name) => ({ label: name, base: name, chosen: true }));
    pick.busy = false;
    list();
  });
  return new Promise((resolve) => {
    pick.onDidChangeValue(list);
    pick.onDidAccept(() => {
      const item = pick.selectedItems[0];
      if (!item?.chosen) return;
      resolve(item.base ? { base: item.base } : {});
      pick.hide();
    });
    pick.onDidHide(() => { resolve(undefined); pick.dispose(); });
    pick.show();
  });
}

async function checkSelected(app: App, arg: unknown, all: unknown): Promise<void> {
  const uris = (Array.isArray(all) && all.length ? all : [arg]).filter((u): u is vscode.Uri => u instanceof vscode.Uri);
  if (!uris.length) {
    void tell("info", "Select files or folders in the Explorer to check them.", button("Check Changes", "checkContribution"));
    return;
  }
  const project = await projectForAll(app, uris);
  if (!project) return;
  if (needsSetup(project)) return;
  const files = uris.map((u) => project.rel(u.fsPath));
  await checkChanges(app, project, files.includes("") ? {} : { files: [...new Set(files)] }); // "": the project's own folder
}

async function projectForAll(app: App, uris: vscode.Uri[]): Promise<Project | undefined> {
  const owners = new Set(uris.map((u) => app.manager.forUri(u) ?? app.manager.projects.find((p) => path.relative(p.folder, u.fsPath) === "")));
  if (app.manager.projects.length && owners.has(undefined)) {
    void tell("info", "Some of these are not in a folder that is open here, or are git's own files. Select files of one project.");
    return undefined;
  }
  if (owners.size > 1) {
    void tell("info", "These are from different projects, and each has its own rules. Select files of one project.");
    return undefined;
  }
  const [project] = owners;
  if (!project) return usable(app);
  return (await ready(app, project)) ? project : undefined;
}

async function recheckFindings(app: App): Promise<void> {
  const found = app.manager.projects.filter((p) => p.findings.all.length);
  const projects = found.length ? found : [await usable(app)].filter((p): p is Project => !!p);
  for (const project of projects) {
    const last = app.checks.last(project);
    if (last) { // findings can be from all of it, also when only some files were checked last
      if (await ready(app, project)) await checkChanges(app, project, last.asked.base ? { base: last.asked.base } : {});
      continue;
    }
    const files = project.findings.files;
    if (!files.length) {
      void tell("info", `No finding is known in ${project.name}, so there is nothing to check again.`, button("Check Changes", "checkContribution", refTo(project, {})));
      continue;
    }
    if (!(await ready(app, project))) continue;
    const chosen = await settle(dirtyIn(project, (rel) => files.includes(rel)));
    if (!chosen) continue;
    const done = await withProgress(`Tiffin AI: checking ${count(files.length, "file")} in ${project.name} again`, (signal) => app.checks.recheck(project, signal));
    const { blocking, trial, stale } = project.findings.counts();
    const left = blocking + trial;
    const stopped = done < files.length;
    const said = [stopped ? `Stopped after ${done} of ${count(files.length, "file")} in ${project.name}. The others were not checked again.` : `Checked ${count(files.length, "file")} in ${project.name} again.`];
    if (!stopped || left) said.push(left ? `Left: ${count(blocking, "blocking finding")} and ${count(trial, "trial warning")}.` : "The findings are gone.");
    if (stale) said.push(`${count(stale, "finding")} could not be checked again and ${stale === 1 ? "is" : "are"} marked as out of date.`);
    if (chosen === "disk") said.push("Unsaved changes were not looked at.");
    const buttons = [...(stale ? [button("Check Changes", "checkContribution", refTo(project, {}))] : []), ...(left ? [button("View Findings", "showFindings")] : [])];
    void tell(stale ? "warning" : "result", said.join(" "), ...buttons);
  }
}

// --- the last check, in full --------------------------------------------------------------------------------------------

const MOST = 500; // rows of one kind on a page

function rows(all: Row[], what: string): Block[] {
  const blocks: Block[] = [{ type: "rows", rows: all.slice(0, MOST) }];
  if (all.length > MOST) blocks.push({ type: "text", muted: true, text: `And ${count(all.length - MOST, what)} more. tiffinai check in a terminal lists them all.` });
  return blocks;
}

const openAction = (file: string, line: number | null = null, label = "Open"): Action => ({
  id: "open", label, arg: atPlace(file, line), title: line ? `${file}:${line}` : file,
});
const explainAction = (rule: string): Action => ({ id: "explain", label: "Explain Rule", arg: rule, title: rule });

function findingRow(v: Violation, old = false): Row {
  return {
    label: short(v.message, 400), meta: v.rule_id, detail: v.why ? `Why: ${v.why}` : undefined, hint: v.file ? undefined : "It names no file of the change.",
    state: old ? "neutral" : v.trial ? "warning" : "problem", stateText: old ? "Was there before" : v.trial ? "On trial" : "Blocking",
    actions: [...(v.file ? [openAction(v.file, v.line, `${v.file}${v.line ? `:${v.line}` : ""}`)] : []), explainAction(v.rule_id)],
  };
}

const REVIEW: Action = { id: "approve", label: "Review Commands" };

function uncheckedRow(project: Project, u: Unchecked): Row {
  const source = u.source || project.rule(u.rule_id)?.source || "";
  return {
    label: u.rule_id || u.source, state: "warning", stateText: "Not checked", detail: visible(sayUnchecked(u)),
    actions: [...(u.reason === "approval" ? [REVIEW] : []), ...(source ? [openAction(source, null, "Open Rule File")] : [])],
  };
}

const TONES: Record<ReturnType<typeof sayOutcome>["tone"], State> = { good: "good", problem: "problem", warning: "warning", neutral: "neutral" };

/** The line that says what came of it. Only a check that ended, passed and is still about the files as they are is good. */
function stateOf(last: LastCheck, running: boolean): { state: State; text: string } {
  const said = last.report && sayOutcome(last.report.outcome);
  if (running) return { state: "info", text: said ? `Checking now. Before: ${said.label}` : "Checking now" };
  if (last.state === "cancelled") return { state: "neutral", text: "Cancelled: the result is not known" };
  if (last.state === "failed" || !last.report || !said) return { state: "problem", text: "The check did not finish" };
  if (last.outdated) return { state: said.tone === "good" ? "neutral" : TONES[said.tone], text: `Out of date. It was: ${said.label}` };
  return { state: TONES[said.tone], text: said.label };
}

function checkPage(app: App, project: Project): PageModel {
  const title = app.manager.projects.length > 1 ? `Last Check: ${project.name}` : "Last Check";
  const last = app.checks.last(project), running = app.checks.running(project);
  const stop: Action = { id: "cancel", label: "Cancel Check" }, whole: Action = { id: "changes", label: "Check Changes" };
  if (!last) {
    if (running) return { title, state: { state: "info", text: "Checking now" }, actions: [stop], sections: [] };
    const text = "Check Changes looks at the lines you added, compared with the project's main branch, with every rule that is about them.";
    const empty: Block = { type: "empty", title: "The changes were not checked yet", text, actions: [{ ...whole, primary: true }] };
    return { title, sections: [{ title: "Nothing here yet", blocks: [empty] }] };
  }
  const { report, asked } = last;
  const waiting = report?.unchecked.some((u) => u.reason === "approval");
  const actions: Action[] = running ? [stop] : [
    { id: "again", label: "Run Again", primary: true }, ...(asked.files || asked.base ? [whole] : []), { id: "against", label: "Check Against…" }, ...(waiting ? [REVIEW] : []),
  ];
  const lead: string[] = [];
  if (last.state !== "done") lead.push(last.state === "cancelled" ? "The last check was cancelled." : `The last check did not finish: ${last.error}`);
  if (report && last.state !== "done") lead.push("What is below is from the check before it.");
  else if (report && last.outdated) lead.push("Files or rules changed since this check.");
  if (report) lead.push(summary(report), ...(last.state === "done" ? aside(project, last) : []));
  const filter = report && report.files.length + report.violations.length > 20 ? "Filter by file, rule or text" : undefined;
  return { title, lead: lead.join(" "), state: stateOf(last, running), actions, filter, sections: report ? reportSections(project, last, report) : [] };
}

function reportSections(project: Project, last: LastCheck, report: CheckReport): Section[] {
  const sections: Section[] = [];
  const say = (n: number) => n.toLocaleString("en-US");
  const add = (title: string, n: number, blocks: Block[], more: { collapsed?: boolean; note?: string } = {}) => sections.push({ title, badge: say(n), blocks, ...more });
  const { files } = last.asked, fresh = report.untracked.length;
  const stats: Block = {
    type: "stats", items: [
      { label: "Compared with", value: report.base?.name || "nothing", note: report.base ? report.base.commit.slice(0, 10) : undefined },
      // A check that was cancelled or failed has a time of its own, and this report is from the one before.
      ...(last.state === "done" ? [{ label: "Checked at", value: new Date(last.at).toLocaleString() }] : []),
      { label: "Files with changes", value: say(report.files.length), note: fresh ? `${count(fresh, "is", "are")} not in git yet` : undefined },
      { label: "Rules that ran", value: say(report.rules.length), note: report.rulesFrom ? `from ${report.rulesFrom}` : undefined },
      { label: "Not checked", value: say(report.unchecked.length), ...(report.unchecked.length ? { state: "warning" as const } : {}) },
    ],
  };
  const only: Block[] = files ? [{ type: "text", text: `Only what you selected: ${short(files.join(", "), 400)}` }] : [];
  sections.push({ title: "What was checked", blocks: [stats, ...only] });
  const found = [...report.violations].sort((a, b) => Number(a.trial) - Number(b.trial));
  if (found.length) add("Findings", found.length, rows(found.map((v) => findingRow(v)), "finding"));
  else add("Findings", 0, [{ type: "text", muted: true, text: report.rules.length ? "The rules that ran found nothing." : "No rule ran, so nothing was looked for." }]);
  if (report.unchecked.length) add("Not checked, and why", report.unchecked.length, rows(report.unchecked.map((u) => uncheckedRow(project, u)), "rule"));
  if (report.onUnchangedLines.length) {
    const note = "Commands report on whole files. These were there before, and block nothing.";
    add("On lines you did not change", report.onUnchangedLines.length, rows(report.onUnchangedLines.map((v) => findingRow(v, true)), "problem"), { collapsed: true, note });
  }
  if (report.notes.length) add("Notes", report.notes.length, [{ type: "list", items: report.notes.map(visible) }]);
  if (report.rules.length) {
    add("Rules that ran", report.rules.length, rows(report.rules.map((id): Row => {
      const rule = project.rule(id);
      return { label: id, meta: rule?.mode === "trial" ? "on trial" : rule ? "blocking" : "", detail: rule?.description || undefined, actions: [explainAction(id)] };
    }), "rule"), { collapsed: true });
  }
  if (report.files.length) {
    const untracked = new Set(report.untracked);
    const listed = report.files.map((f): Row => ({ label: f, meta: untracked.has(f) ? "new, not in git yet" : "", actions: [openAction(f)] }));
    const [title, note] = report.rules.length ? ["Files checked", "Only their new lines count."] : ["Files with changes", "No rule ran on them."];
    add(title, report.files.length, rows(listed, "file"), { collapsed: true, note });
  }
  return sections;
}

function showCheck(app: App, project: Project): void {
  const run = (command: string) => () => vscode.commands.executeCommand(`tiffinai.${command}`);
  showLive(app, "check", () => checkPage(app, project), {
    open: (place) => openPlace(project, place),
    explain: (rule) => vscode.commands.executeCommand("tiffinai.explainRule", { folder: project.folder, rule }),
    again: () => again(app, project, app.checks.last(project)?.asked ?? {}),
    changes: () => again(app, project, {}),
    against: () => attempt(app, "The changes could not be checked", () => checkAgainst(app, project)),
    approve: run("approveCommands"),
    cancel: () => app.checks.cancel(project),
  });
}

async function checkAgainst(app: App, project: Project): Promise<void> {
  const base = await askBase(app, project);
  if (base) await checkChanges(app, project, base);
}

// --- commands that rules run ---------------------------------------------------------------------------------------------

const STATES: Record<CommandRule["state"], { state: State; text: string }> = {
  allowed: { state: "good", text: "Allowed on this computer" },
  waiting: { state: "warning", text: "Waiting for you: it is not run" },
  changed: { state: "warning", text: "Changed since you allowed it: it is not run until you look again" },
};

function approvalsPage(app: App, project: Project, commands: CommandRule[]): PageModel {
  const title = app.manager.projects.length > 1 ? `Commands That Rules Run: ${project.name}` : "Commands That Rules Run";
  const none: Block = { type: "text", text: "None of this project's rules runs a command. There is nothing to allow." };
  if (!commands.length) return { title, sections: [{ title: "No commands", blocks: [none] }] };
  const open = commands.length - allowedIn(commands);
  const decide: Action = { id: "decide", label: "Decide in Terminal", primary: true, title: "Runs tiffinai approve, which asks you about each one" };
  return {
    title,
    lead: [
      "Such a command comes with the project and runs on your computer when you check changes, so you say yes to it in a terminal: no page, extension or agent can say it for you.",
      "Each yes is for exactly the command and the files that are listed with it.",
    ].join(" "),
    state: open
      ? { state: "warning", text: `${count(open, "command waits", "commands wait")} for your decision` }
      : { state: "good", text: "You allowed all of them on this computer" },
    actions: [...(open ? [decide] : []), { id: "changes", label: "Check Changes", primary: !open }, { id: "refresh", label: "Refresh" }],
    sections: [
      ...commands.map((c): Section => ({
        title: c.id,
        blocks: [
          { type: "rows", rows: [{ label: STATES[c.state].text, state: STATES[c.state].state, detail: c.description || undefined, actions: [explainAction(c.id)] }] },
          { type: "code", text: visible(c.command), label: "The command, exactly" },
          ...(c.files.length
            ? [
                { type: "text", text: "What it does is also written in:" } as Block,
                { type: "rows", rows: c.files.map((f): Row => ({ label: f, actions: [openAction(f)] })) } as Block,
              ]
            : [{ type: "text", muted: true, text: "It names no file of the project." } as Block]),
        ],
      })),
      {
        title: "Taking a yes back", collapsed: true,
        blocks: [
          { type: "text", text: "This takes back every yes you gave for this project on this computer. Run it in a terminal, in the project's folder." },
          { type: "code", text: "tiffinai approve --revoke", label: "Command" },
        ],
      },
    ],
  };
}

/** The project whose commands are being decided on in a terminal, and what was allowed before. */
let deciding: { project: Project; allowed: number } | undefined;
let approvals: { project: Project; commands: CommandRule[] } | undefined;
const APPROVE = "approve";

const readCommands = async (project: Project) => readApprovals(await project.request("approvals/list"));
const allowedIn = (commands: CommandRule[]) => commands.filter((c) => c.state === "allowed").length;

async function approveCommands(app: App, chosen?: Project): Promise<void> {
  const project = await usable(app, undefined, chosen);
  if (!project) return;
  if (!project.has("approvals/list")) {
    terminal(app, project, APPROVE, ["approve"], true); // before 0.15 only the command itself can list them
    return;
  }
  approvals = { project, commands: await readCommands(project) };
  showLive(app, "approvals", () => approvalsPage(app, project, approvals?.project === project ? approvals.commands : []), {
    decide: () => {
      deciding = { project, allowed: allowedIn(approvals?.commands ?? []) };
      terminal(app, project, APPROVE, ["approve"], true);
    },
    refresh: () => refreshApprovals(project),
    changes: () => again(app, project, {}),
    open: (place) => openPlace(project, place),
    explain: (rule) => vscode.commands.executeCommand("tiffinai.explainRule", { folder: project.folder, rule }),
  });
}

async function refreshApprovals(project: Project): Promise<CommandRule[]> {
  const commands = await readCommands(project);
  if (approvals?.project === project) approvals.commands = commands;
  refreshLive("approvals");
  return commands;
}

/** The terminal is closed: whatever was said there, the engine knows it now. */
async function decided(app: App): Promise<void> {
  const before = deciding;
  deciding = undefined;
  if (!before || !app.manager.projects.includes(before.project)) return;
  const commands = await refreshApprovals(before.project), more = allowedIn(commands) - before.allowed;
  void before.project.refresh(); // the rules say whether their command is allowed
  if (more <= 0) return;
  const open = commands.length - allowedIn(commands);
  const said = `You allowed ${count(more, "command")}.${open ? ` ${count(open, "more is", "more are")} waiting.` : ""}`;
  void tell("info", `${said} Check the changes to run ${more === 1 ? "it" : "them"}.`, { title: "Check Changes", run: () => again(app, before.project, {}) });
}

// --- all of them -----------------------------------------------------------------------------------------------------------

export function register(app: App): void {
  const command = (name: string, what: string, run: (...args: unknown[]) => unknown) =>
    app.context.subscriptions.push(vscode.commands.registerCommand(`tiffinai.${name}`, (...args: unknown[]) => attempt(app, what, () => run(...args))));
  const withProject = (run: (project: Project) => unknown) => async (arg?: unknown) => {
    const project = await usable(app, undefined, projectFrom(app, arg));
    if (project) await run(project);
  };

  command("checkFile", "The file could not be checked", (arg) => checkFile(app, arg));
  command("checkContribution", "The changes could not be checked", withProject((project) => checkChanges(app, project)));
  command("checkAgainst", "The changes could not be checked", withProject((project) => checkAgainst(app, project)));
  command("checkSelected", "The selected files could not be checked", (arg, all) => checkSelected(app, arg, all));
  command("recheckFindings", "The findings could not be checked again", () => recheckFindings(app));
  command("cancelCheck", "The check could not be cancelled", (arg) => {
    const own = projectFrom(app, arg);
    for (const p of own ? [own] : app.manager.projects) app.checks.cancel(p);
  });
  command("showLastCheck", "The last check could not be shown", async (arg) => {
    // Reading a result needs no engine. If only one project has one, that is the one.
    const checked = app.manager.projects.filter((p) => app.checks.last(p) || app.checks.running(p));
    const project = projectFrom(app, arg) ?? (checked.length === 1 ? checked[0] : await usable(app));
    if (project) showCheck(app, project);
  });
  command("checkInTerminal", "The terminal could not be opened", withProject((project) => terminal(app, project, "check", ["check"])));
  command("approveCommands", "The commands could not be listed", (arg) => approveCommands(app, projectFrom(app, arg)));

  const closed = (t: vscode.Terminal) => {
    if (t.name === `Tiffin AI: ${APPROVE}`) void attempt(app, "The commands could not be read again", () => decided(app));
  };
  app.context.subscriptions.push(app.checks.onDidChange(() => refreshLive("check")), vscode.window.onDidCloseTerminal(closed));
}
