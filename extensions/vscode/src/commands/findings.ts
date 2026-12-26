// What you can do about a finding: go to the next one, see the rule explained, copy it, or apply the fix its rule
// defines. A fix is a normal edit: undo works, and the file stays unsaved until you save it.

import * as vscode from "vscode";
import { allFindings, App, attempt, openAt, tell, usable } from "../app";
import { findingText, fixInstructions, judge, LeftOut, placeOf, plan, Planned, sayLeftOut, sayRefusal, Text, visible } from "../checks/edits";
import { byPlace, Finding, fixPrompt, neighbour } from "../checks/findings";
import { readRuleFile, RuleInfo } from "../engine/protocol";
import { findingFor, readRef, Ref, refTo, ruleFor } from "../shared/refs";
import { count, short } from "../shared/util";
import { uriOf } from "../workspace/manager";
import { Project } from "../workspace/project";
import { Action, Block, PageModel, Row, Section } from "../webview/page";
import { atPlace, openPlace, refreshLive, showLive } from "./checks";

/** An open file as the fixes see it. */
export function textOf(app: App, doc: vscode.TextDocument): Text {
  return { lines: doc.lineCount, line: (n) => doc.lineAt(n - 1).text, changed: doc.isDirty || !!app.checks.status(doc.uri)?.outdated };
}

async function openQuietly(uri: vscode.Uri | undefined): Promise<vscode.TextDocument | "outside" | "unreadable"> {
  if (!uri) return "outside";
  try {
    return await vscode.workspace.openTextDocument(uri);
  } catch {
    return "unreadable";
  }
}

/** The line a finding is about, or undefined if it may be another line by now. */
async function codeOf(app: App, project: Project, f: Finding): Promise<string | undefined> {
  if (f.stale || !f.file || !f.line) return undefined;
  const doc = await openQuietly(uriOf(project, f.file));
  if (typeof doc === "string" || textOf(app, doc).changed || f.line > doc.lineCount) return undefined;
  return doc.lineAt(f.line - 1).text;
}

/** What the command was started with, or the finding on the cursor's line. */
function subject(app: App, arg: unknown): Ref | undefined {
  const ref = readRef(arg);
  if (ref) return ref;
  const editor = vscode.window.activeTextEditor, project = app.manager.forUri(editor?.document.uri);
  if (!editor || !project) return undefined;
  const line = editor.selection.active.line + 1;
  const finding = project.findings.of(project.rel(editor.document.uri.fsPath)).find((f) => f.line === line);
  return finding && refTo(project, { finding });
}

const checkChanges = { title: "Check Changes", run: () => vscode.commands.executeCommand("tiffinai.checkContribution") };

// --- going to them ----------------------------------------------------------------------------------------------

async function goTo(app: App, step: 1 | -1): Promise<void> {
  const active = app.manager.active;
  const project = active?.findings.all.some((f) => f.file) ? active : app.manager.projects.find((p) => p.findings.all.some((f) => f.file));
  if (!project) {
    void tell("info", "No finding in a file is known. Check Changes looks for them.", checkChanges);
    return;
  }
  const editor = vscode.window.activeTextEditor;
  const file = editor ? project.rel(editor.document.uri.fsPath) : "";
  const findings = project.findings.all.filter((f) => f.file).sort(byPlace);
  const next = neighbour(findings, file, file && editor ? editor.selection.active.line + 1 : 0, step);
  if (!next || !(await openAt(project, next.file, next.line))) return;
  const at = findings.findIndex((f) => f.key === next.key) + 1;
  vscode.window.setStatusBarMessage(`Tiffin AI finding ${at} of ${findings.length}: ${next.ruleId}${next.stale ? " (out of date)" : ""}`, 6_000);
}

type FindingItem = vscode.QuickPickItem & { finding?: Finding };

/** Others of the same rule, and others in the same file. */
async function related(app: App, arg: unknown): Promise<void> {
  const ref = subject(app, arg);
  const at = ref?.rule && !ref.finding ? await ruleFor(app, ref) : findingFor(app, ref);
  if (!at) return;
  const { project } = at;
  const from = "finding" in at ? at.finding : undefined;
  const rule = "rule" in at ? at.rule.id : at.finding.ruleId;
  const others = project.findings.all.filter((f) => f.key !== from?.key);
  const item = (finding: Finding): FindingItem => ({
    label: `$(${finding.severity === "blocking" ? "error" : "warning"}) ${placeOf(finding)}`, detail: short(finding.message, 200), finding,
    description: [finding.ruleId, finding.severity === "blocking" ? "blocking" : "on trial", ...(finding.stale ? ["out of date"] : [])].join(" · "),
  });
  const group = (label: string, found: Finding[]): FindingItem[] => (found.length ? [{ label, kind: vscode.QuickPickItemKind.Separator }, ...found.map(item)] : []);
  const same = others.filter((f) => f.ruleId === rule);
  const near = from?.file ? others.filter((f) => f.ruleId !== rule && f.file === from.file) : [];
  if (!same.length && !near.length) {
    const none = from ? `No other finding of ${rule} is known, and none of another rule in ${from.file || "the change"}.` : `No finding of ${rule} is known.`;
    void tell("info", none, checkChanges);
    return;
  }
  const items = [...group(`Of the rule ${rule}`, same), ...group(`In ${from?.file}`, near)];
  const picked = await vscode.window.showQuickPick(items, { placeHolder: "Open a finding", matchOnDescription: true, matchOnDetail: true });
  if (picked?.finding?.file) await openAt(project, picked.finding.file, picked.finding.line);
  else if (picked) await vscode.commands.executeCommand("tiffinai.showFindings");
}

// --- the rule explained -------------------------------------------------------------------------------------------

const MODES = {
  block: "Blocking: tiffinai check fails while this rule has findings, and so does a pull request that is checked with it.",
  trial: "On trial: it reports what it finds and blocks nothing.",
  guidance: "Guidance: agents are told this. Nothing is checked, so nothing says when it isn't followed.",
};

function howItChecks(rule: RuleInfo): Block[] {
  const pattern: Block[] = rule.pattern ? [{ type: "code", text: visible(rule.pattern), label: "Pattern (a Python regular expression)" }] : [];
  switch (rule.kind) {
    case "grep":
      return [{ type: "text", text: "It looks for a pattern in each new line of those files." }, ...pattern];
    case "change":
      return [
        { type: "text", text: `When ${rule.pattern ? "a new line of those files matches the pattern" : "one of those files changes"}, one of the files below has to change too.` },
        ...pattern, ...(rule.require.length ? [{ type: "code", text: rule.require.join("\n"), label: "One of these has to change too" } as Block] : []),
      ];
    case "lint":
    case "script":
      return [
        { type: "text", text: "It runs a command of this project. Any exit code but 0 is a problem." },
        ...(rule.command ? [{ type: "code", text: visible(rule.command), label: "Command" } as Block] : []),
        ...(rule.allowed === true ? [{ type: "text", text: "You allowed this command on this computer." } as Block] : []),
        ...(rule.allowed === false ? [{ type: "text", text: "You have not allowed this command, so it is not run and the rule is not checked." } as Block] : []),
      ];
    default:
      return [{ type: "text", text: "It checks nothing. It is text for whoever writes the code." }];
  }
}

function limits(rule: RuleInfo): string[] {
  switch (rule.kind) {
    case "grep":
      return [
        "Only new lines are checked. What was there before, or was only moved or indented, is not reported.",
        "A pattern sees text and not what it means: it also finds the text in a comment.",
        "When one file has many, the first few are listed and the others are counted.",
      ];
    case "change":
      return [
        "It is about the whole change, so saving a file doesn't check it. Check Changes does.",
        "It sees that one of the files changed, not whether the change to it is the right one.",
      ];
    case "lint":
    case "script":
      return [
        "It never runs when you save. Check Changes runs it, once you have allowed the command.",
        "Problems it reports on lines you did not change are listed apart and block nothing.",
      ];
    default:
      return ["To have it checked, a pattern or a command has to be able to tell. Edit the rule to add a check."];
  }
}

/** The text of a rule. ``whole``: the file with its settings, because this engine can't tell them apart for us.
 * ``fix``: the edit the rule defines, if it has one: [find, replace]. */
interface Told {
  text: string;
  whole: boolean;
  fix?: [string, string];
}

const TRY: Action[] = [
  { id: "testRule", label: "Test in Playground" },
  { id: "replayRule", label: "Replay on Past Commits", title: "What it would have found in this project's history" },
];

function findingsNow(found: Finding[]): Block[] {
  if (!found.length) return [{ type: "text", text: "None is known. That is about what was checked since you opened the project, not about all of its code.", muted: true }];
  return [{ type: "rows", rows: found.slice(0, 200).map((f): Row => {
    const mode = f.severity === "blocking" ? "Blocking" : "On trial";
    return {
      label: placeOf(f), state: f.severity === "blocking" ? "problem" : "warning", stateText: f.stale ? `${mode}, out of date` : mode, detail: short(f.message, 300),
      actions: f.file ? [{ id: "open", label: "Open", arg: atPlace(f.file, f.line), title: placeOf(f) }] : [],
    };
  }) }];
}

function rulePage(project: Project, id: string, told: Told): PageModel {
  const rule = project.rule(id);
  if (!rule) return { title: id, state: { state: "neutral", text: "This rule is not in the project any more, or its file can't be read." }, sections: [] };
  const checked = !!rule.mode;
  const found = project.findings.all.filter((f) => f.ruleId === id);
  const asks = rule.message || rule.description;
  const actions: Action[] = [
    { id: "openRule", label: "Open Rule File", primary: true }, { id: "editRule", label: "Edit Rule" },
    ...(checked && (rule.kind === "grep" || rule.kind === "change") ? TRY : []),
    ...(rule.command && rule.allowed !== null ? [{ id: "approveCommands", label: "Review Commands" }] : []),
  ];
  const everyFile = checked ? "Every file, except binary files and the rules themselves." : "It names no files, so it is about all of them.";
  const owner = rule.owner ? `Owner: ${rule.owner}.` : "No owner is set.";
  const review = rule.review_by ? `Review by ${rule.review_by}${rule.overdue ? ": that date has passed" : ""}.` : "No review date is set.";
  const sections: Section[] = [
    { title: "What it asks", blocks: asks ? [{ type: "text", text: asks }] : [{ type: "text", text: "The rule has no message or description.", muted: true }] },
    ...(told.text ? [{
      title: checked ? "The rule in full" : "What agents are told", ...(checked ? { collapsed: true } : {}),
      note: checked ? "The check does the telling: agents are not sent this text by themselves, but they can look it up." : told.whole ? "This is the whole rule file. Agents get what is below its settings." : undefined,
      blocks: [{ type: "code", text: told.text, label: rule.source } as Block],
    }] : []),
    { title: "Why", blocks: [rule.why ? { type: "text", text: rule.why } : { type: "text", text: "The rule doesn't say why.", muted: true }] },
    { title: "What it means for a contribution", blocks: [{ type: "text", text: MODES[rule.mode ?? "guidance"] }] },
    { title: "Which files", blocks: [rule.paths.length ? { type: "list", items: rule.paths } : { type: "text", text: everyFile }] },
    { title: "How it checks", blocks: howItChecks(rule) },
    ...(told.fix ? [{
      title: "The fix it defines", note: "Offered on a finding, and applied only when you choose it.",
      blocks: [
        { type: "code", text: visible(told.fix[0]), label: "This text" },
        told.fix[1] ? { type: "code", text: visible(told.fix[1]), label: "Becomes" } : { type: "text", text: "Is taken out." },
      ] as Block[],
    }] : []),
    ...(checked ? [{ title: "Findings now", badge: `${found.length}`, blocks: findingsNow(found) }] : []),
    { title: checked ? "What it can't tell" : "Good to know", blocks: [{ type: "list", items: limits(rule) }] },
    { title: "Who looks after it", blocks: [{ type: "text", muted: !rule.owner && !rule.review_by, text: `${owner} ${review}` }] },
  ];
  const lead = rule.description && rule.description !== asks ? rule.description : undefined;
  const mode = rule.mode === "block" ? "Blocking" : rule.mode === "trial" ? "On trial" : "Guidance";
  return { title: rule.id, lead, state: { state: "info", text: mode }, actions, sections };
}

async function toldBy(app: App, project: Project, rule: RuleInfo): Promise<Told> {
  if (project.has("rules/read")) {
    try {
      const read = readRuleFile(await project.request("rules/read", { source: rule.source }));
      if (read.ok) {
        const { fields } = read;
        if (!fields) return { text: visible(read.text), whole: true };
        return { text: visible(fields.text), whole: false, fix: fields.fix_find ? [fields.fix_find, fields.fix_replace] : undefined };
      }
    } catch (error) {
      app.log(`rules/read ${rule.id}: ${(error as Error).message}`);
    }
  }
  const doc = await openQuietly(uriOf(project, rule.source));
  return { text: typeof doc === "string" ? "" : visible(doc.getText()), whole: true };
}

let explained: { project: Project; id: string; again: () => Promise<void> } | undefined;

async function explainRule(app: App, arg: unknown): Promise<void> {
  const ref = subject(app, arg);
  if (!ref?.rule && !(await usable(app, vscode.window.activeTextEditor?.document.uri))) return;
  const at = await ruleFor(app, ref, undefined, "Which rule should be explained?");
  if (!at) return;
  const { project } = at, { id } = at.rule, of = refTo(project, { rule: id });
  let told = await toldBy(app, project, at.rule);
  const run = (command: string) => () => vscode.commands.executeCommand(`tiffinai.${command}`, of);
  explained = {
    project, id, again: async () => {
      const rule = project.rule(id);
      if (rule) told = await toldBy(app, project, rule);
      refreshLive("rule");
    },
  };
  showLive(app, "rule", () => rulePage(project, id, told), {
    openRule: run("openRule"), editRule: run("editRule"), testRule: run("testRule"), replayRule: run("replayRule"),
    approveCommands: () => vscode.commands.executeCommand("tiffinai.approveCommands"), open: (place) => openPlace(project, place),
  });
}

// --- copying ------------------------------------------------------------------------------------------------------

async function copy(text: string, said: string): Promise<void> {
  await vscode.env.clipboard.writeText(text);
  vscode.window.setStatusBarMessage(`$(check) ${said}`, 5_000);
}

async function copyPrompt(app: App, arg: unknown): Promise<void> {
  const at = findingFor(app, arg);
  if (!at) return;
  const { project, finding } = at;
  const line = await codeOf(app, project, finding);
  let include = false;
  if (line?.trim()) {
    const picked = await vscode.window.showQuickPick([
      { label: "Without code", detail: "What was found, where, the rule and why it exists", code: false },
      { label: "With the line of code", detail: short(line, 120), code: true },
    ], { placeHolder: "Copy a prompt to fix this. It is only copied: nothing is sent." });
    if (!picked) return;
    include = picked.code;
  }
  await vscode.env.clipboard.writeText(fixPrompt(finding, { paths: project.rule(finding.ruleId)?.paths, ...(include ? { line } : {}) }));
  const said = `Copied a prompt to fix ${short(placeOf(finding), 80)}, ${include ? "with the line of code" : "without code"}.`;
  void tell("info", `${said} Nothing was sent anywhere: paste it where you want it.`);
}

// --- fixing ---------------------------------------------------------------------------------------------------------

const recheck = (uri: vscode.Uri) => ({ title: "Recheck", run: () => vscode.commands.executeCommand("tiffinai.checkFile", uri) });

/** A line that a fix changed: what was found on it is out of date until the file is saved and checked. */
const fixed = (project: Project, f: Finding) => project.findings.markStale((x) => x.file === f.file && x.line === f.line);

const checksOnSave = (uri: vscode.Uri) => vscode.workspace.getConfiguration("tiffinai", uri).get<boolean>("checkOnSave", true);

async function applyFix(app: App, arg: unknown): Promise<void> {
  const at = findingFor(app, arg);
  if (!at) return;
  const { project, finding } = at;
  const uri = finding.file ? uriOf(project, finding.file) : undefined;
  let doc = await openQuietly(uri);
  let judged = judge(finding, typeof doc === "string" ? doc : textOf(app, doc));
  if (judged.fix && uri && vscode.window.activeTextEditor?.document !== doc) {
    // Started from the Findings view: show the line first, so that the change is seen.
    doc = (await openAt(project, finding.file, finding.line))?.document ?? "unreadable";
    judged = judge(finding, typeof doc === "string" ? doc : textOf(app, doc));
  }
  if (!judged.fix || typeof doc === "string" || !uri) {
    const why = judged.refused ?? "unreadable";
    void tell(why === "noFix" ? "info" : "warning", `${sayRefusal(why)} Nothing was changed.`, ...(uri && why !== "noFix" && why !== "unreadable" ? [recheck(uri)] : []));
    return;
  }
  // Nothing is awaited between judging the line and this, and VS Code refuses the edit if the file changes before it lands.
  const edit = new vscode.WorkspaceEdit();
  edit.replace(uri, doc.lineAt((finding.line as number) - 1).range, judged.fix.after);
  if (!(await vscode.workspace.applyEdit(edit))) {
    void tell("warning", `${finding.file} could not be edited, or it changed at the same moment. Nothing was changed.`, recheck(uri));
    return;
  }
  fixed(project, finding);
  const next = checksOnSave(uri) ? "Save the file to check it again." : "Save the file, then check it again.";
  vscode.window.setStatusBarMessage(`$(check) Changed ${placeOf(finding)}. ${next}`, 8_000);
}

interface Fixable {
  project: Project;
  docs: Map<string, vscode.TextDocument | "outside" | "unreadable">;
  edits: Planned[];
  leftOut: LeftOut[];
}

/** What can be fixed in the findings that ``wanted`` keeps, project by project. */
async function fixable(app: App, wanted: (project: Project, f: Finding) => boolean = () => true): Promise<Fixable[]> {
  const byProject = new Map<Project, Finding[]>();
  for (const { project, finding } of allFindings(app)) if (wanted(project, finding)) byProject.set(project, [...(byProject.get(project) ?? []), finding]);
  const opened = [...byProject].map(async ([project, findings]) => {
    const docs: Fixable["docs"] = new Map();
    for (const f of findings) if (f.fix && f.file && !docs.has(f.file)) docs.set(f.file, await openQuietly(uriOf(project, f.file)));
    return { project, findings, docs };
  });
  // Judged when every file is open, so that nothing can change between the first and the last.
  return (await Promise.all(opened)).map(({ project, findings, docs }) => ({
    project, docs, ...plan(findings, (file) => { const doc = docs.get(file) ?? "unreadable"; return typeof doc === "string" ? doc : textOf(app, doc); }),
  }));
}

async function fixAll(app: App): Promise<void> {
  const first = await fixable(app);
  const leftOut = first.flatMap((x) => x.leftOut);
  const items = first.flatMap(({ project, edits }) => edits.map(({ finding, fix }) => ({
    label: placeOf(finding), description: `${finding.ruleId}${first.length > 1 ? ` · ${project.name}` : ""}`, picked: true, project, key: finding.key,
    detail: `${short(fix.before, 90) || "(empty line)"}  →  ${short(fix.after, 90) || "(empty line)"}`,
  })));
  if (!items.length) {
    const old = leftOut.some((l) => l.why !== "noFix" && l.why !== "noLine");
    void tell("info", leftOut.length ? `No fix can be applied now. ${sayLeftOut(leftOut)}` : "There are no findings to fix.",
      ...(old ? [{ title: "Recheck Findings", run: () => vscode.commands.executeCommand("tiffinai.recheckFindings") }] : []));
    return;
  }
  const picked = await vscode.window.showQuickPick(items, {
    canPickMany: true, title: "Apply All Safe Fixes", matchOnDescription: true, matchOnDetail: true,
    placeHolder: "Each is an edit its rule defines. Nothing is saved, and undo works.",
  });
  if (!picked?.length) return;

  const again = await fixable(app, (project, f) => picked.some((p) => p.project === project && p.key === f.key));
  const edits = again.flatMap(({ project, docs, edits: planned }) => planned.map((e) => ({ ...e, project, doc: docs.get(e.finding.file) as vscode.TextDocument })));
  const files = new Set(edits.map((e) => e.doc.uri.toString()));
  const edit = new vscode.WorkspaceEdit();
  for (const { finding, fix, doc } of edits) {
    // With several files VS Code offers its preview, where each change can be left out.
    const about = { label: finding.ruleId, description: short(finding.message, 100), needsConfirmation: files.size > 1 };
    edit.replace(doc.uri, doc.lineAt((finding.line as number) - 1).range, fix.after, about);
  }
  const accepted = edits.length > 0 && (await vscode.workspace.applyEdit(edit));
  const done = accepted ? edits.filter(({ finding: { line }, fix, doc }) => !!line && line <= doc.lineCount && doc.lineAt(line - 1).text === fix.after) : [];
  for (const { project, finding } of done) fixed(project, finding);
  const why = sayLeftOut([...leftOut, ...again.flatMap((x) => x.leftOut)]);
  if (!done.length) {
    void tell("info", ["Nothing was changed.", why].filter(Boolean).join(" "));
    return;
  }
  const docs = [...new Set(done.map((e) => e.doc))];
  void tell("info", [`Changed ${count(done.length, "line")} in ${count(docs.length, "file")}, not saved yet.`, why].filter(Boolean).join(" "), {
    title: "Save and Recheck", run: async () => {
      const saved: vscode.Uri[] = [];
      for (const doc of docs) if (await doc.save()) saved.push(doc.uri);
      const not = docs.length - saved.length;
      if (not) void tell("warning", `${count(not, "file")} could not be saved, so what was found there stays out of date.`);
      for (const uri of saved) if (!checksOnSave(uri)) await app.checks.checkFile(uri); // else saving did it
    },
  });
}

export function register(app: App): void {
  const command = (name: string, what: string, run: (arg: unknown) => unknown) =>
    app.context.subscriptions.push(vscode.commands.registerCommand(`tiffinai.${name}`, (arg?: unknown) => attempt(app, what, () => run(arg))));

  command("nextFinding", "The next finding could not be opened", () => goTo(app, 1));
  command("previousFinding", "The previous finding could not be opened", () => goTo(app, -1));
  command("explainRule", "The rule could not be explained", (arg) => explainRule(app, arg));
  command("relatedFindings", "The related findings could not be listed", (arg) => related(app, arg));
  command("copyFinding", "The finding could not be copied", async (arg) => {
    const at = findingFor(app, arg);
    if (!at) return;
    const title = at.project.rule(at.finding.ruleId)?.description, found = await codeOf(app, at.project, at.finding);
    await copy(findingText(at.finding, { title, found }), "Copied the finding.");
  });
  command("copyFixInstructions", "The instructions could not be copied", async (arg) => {
    const at = findingFor(app, arg);
    if (at) await copy(fixInstructions(at.finding), "Copied what to do, without code.");
  });
  command("copyPromptToFix", "The prompt could not be copied", (arg) => copyPrompt(app, arg));
  command("applyFix", "The fix could not be applied", (arg) => applyFix(app, arg));
  command("fixAll", "The fixes could not be applied", () => fixAll(app));
  app.context.subscriptions.push(
    app.manager.onDidChange(() => refreshLive("rule")),
    app.manager.onDidChangeRules((project) => { if (explained?.project === project) void explained.again(); }),
  );
}
