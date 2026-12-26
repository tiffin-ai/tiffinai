// How a command knows which rule or finding it is about: from the tree item, code action or link it was started with,
// else from the editor or a question. Only names travel, and they are looked up again, so an old item can't act on
// something that has changed since.

import * as vscode from "vscode";
import { App, tell } from "../app";
import { Finding } from "../checks/findings";
import { RuleInfo } from "../engine/protocol";
import { Project } from "../workspace/project";

export interface Ref {
  folder: string; // Project.folder
  rule?: string; // a rule's id
  finding?: string; // a finding's key
}

/** What a command got: a Ref, or a tree item that has one as `ref`. */
export function readRef(arg: unknown): Ref | undefined {
  const raw = arg && typeof arg === "object" && "ref" in arg ? (arg as { ref: unknown }).ref : arg;
  if (!raw || typeof raw !== "object") return undefined;
  const { folder, rule, finding } = raw as Record<string, unknown>;
  if (typeof folder !== "string") return undefined;
  return { folder, ...(typeof rule === "string" ? { rule } : {}), ...(typeof finding === "string" ? { finding } : {}) };
}

export const refTo = (project: Project, what: { rule?: string; finding?: Finding }): Ref => ({
  folder: project.folder, ...(what.rule ? { rule: what.rule } : {}), ...(what.finding ? { rule: what.finding.ruleId, finding: what.finding.key } : {}),
});

/** The project a row or button of ours names, or undefined: then the one being edited counts. */
export const projectFrom = (app: App, arg: unknown): Project | undefined => projectOf(app, readRef(arg));

const projectOf = (app: App, ref: Ref | undefined) => ref && app.manager.projects.find((p) => p.folder === ref.folder);

/** The finding a command is about: the one it was started with, else the one on the cursor's line. */
export function findingFor(app: App, arg: unknown): { project: Project; finding: Finding } | undefined {
  const ref = readRef(arg);
  if (ref?.finding) {
    const project = projectOf(app, ref);
    const finding = project?.findings.all.find((f) => f.key === ref.finding);
    if (!project || !finding) void tell("warning", "That finding is gone: the file was checked again since.");
    return project && finding ? { project, finding } : undefined;
  }
  const editor = vscode.window.activeTextEditor;
  const project = app.manager.forUri(editor?.document.uri);
  const here = project && editor ? project.findings.of(project.rel(editor.document.uri.fsPath)) : [];
  const finding = here.find((f) => f.line === (editor?.selection.active.line ?? -1) + 1) ?? (here.length === 1 ? here[0] : undefined);
  if (!project || !finding) void tell("info", "Put the cursor on a line with a Tiffin AI finding, or choose one in the Findings view.", { title: "Show Findings", run: () => vscode.commands.executeCommand("tiffinai.showFindings") });
  return project && finding ? { project, finding } : undefined;
}

/** The rule a command is about: the one it was started with, that of the rule file being edited, or the one that is
 * picked. ``which`` limits the choice, and ``why`` says to what. */
export async function ruleFor(app: App, arg: unknown, which: (r: RuleInfo) => boolean = () => true, why = "Which rule?"): Promise<{ project: Project; rule: RuleInfo } | undefined> {
  const ref = readRef(arg);
  if (ref?.rule) {
    const project = projectOf(app, ref), rule = project?.rule(ref.rule);
    if (!project || !rule) void tell("warning", `The rule ${ref.rule} is not in the project any more.`);
    return project && rule ? { project, rule } : undefined;
  }
  const project = await app.manager.pick(vscode.window.activeTextEditor?.document.uri);
  if (!project || !(await project.ensure())) return undefined;
  const editing = vscode.window.activeTextEditor?.document.uri.fsPath;
  const open = editing ? project.rules.find((r) => r.source === project.rel(editing) && which(r)) : undefined;
  if (open) return { project, rule: open };
  const rules = project.rules.filter(which);
  if (!rules.length) {
    void tell("info", "This project has no rule like that yet.", { title: "Create Rule", run: () => vscode.commands.executeCommand("tiffinai.createRule") });
    return undefined;
  }
  const picked = await vscode.window.showQuickPick(rules.map((rule) => ({ label: rule.id, description: rule.mode === "block" ? "blocking" : rule.mode === "trial" ? "on trial" : "guidance", detail: rule.description, rule })), { placeHolder: why, matchOnDescription: true, matchOnDetail: true });
  return picked && { project, rule: picked.rule };
}
