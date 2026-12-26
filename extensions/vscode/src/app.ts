// What every part of the extension works with, and the few things they all do the same way: showing an error, naming a
// feature this tiffinai is too old for, and showing progress that can be cancelled.

import * as vscode from "vscode";
import { CheckService } from "./checks/service";
import { Finding } from "./checks/findings";
import { CODES, EngineError } from "./engine/client";
import { FULL_VERSION } from "./engine/locate";
import { ProjectManager } from "./workspace/manager";
import { Project } from "./workspace/project";

export const DOCS = "https://tiffinai.dev/docs";

export interface App {
  context: vscode.ExtensionContext;
  output: vscode.OutputChannel;
  log: (line: string) => void;
  manager: ProjectManager;
  checks: CheckService;
}

type Button = { title: string; run: () => unknown };

/** A message, as far as the user wants to be told (`tiffinai.notifications`). Errors about what they just asked for are
 * always shown: nothing may fail in silence. */
export async function tell(level: "info" | "result" | "warning" | "error", message: string, ...buttons: Button[]): Promise<void> {
  const wanted = vscode.workspace.getConfiguration("tiffinai").get<string>("notifications", "all");
  // "result": how a check ended, which the view and the status bar show too. Any other message with buttons answers a click.
  if (wanted !== "all" && (level === "result" || (level === "info" && !buttons.length))) return;
  const show = level === "info" || level === "result" ? vscode.window.showInformationMessage : level === "warning" ? vscode.window.showWarningMessage : vscode.window.showErrorMessage;
  const picked = await show(message, ...buttons.map((b) => b.title));
  await buttons.find((b) => b.title === picked)?.run();
}

/** Run something the user asked for, and say it if it goes wrong. */
export async function attempt(app: App, what: string, run: () => unknown): Promise<void> {
  try {
    await run();
  } catch (error) {
    const e = error as EngineError;
    if (e.code === CODES.cancelled) return;
    app.log(`${what}: ${e.stack ?? e.message}`);
    void tell("error", `${what}: ${e.message}`, { title: "Show Output", run: () => app.output.show() });
  }
}

/** A project whose engine answers, for a command: ``chosen``, the one of ``uri``, or the one at hand. Says what is
 * wrong if there is none. */
export async function usable(app: App, uri?: vscode.Uri, chosen?: Project): Promise<Project | undefined> {
  if (!vscode.workspace.isTrusted) {
    void tell("warning", "Tiffin AI runs a command in your project, so it waits until you trust this folder.", { title: "Manage Trust", run: () => vscode.commands.executeCommand("workbench.trust.manage") });
    return undefined;
  }
  const project = chosen ?? await app.manager.pick(uri);
  if (!project) {
    void tell("info", "Open a folder on this computer to use Tiffin AI.", { title: "Open Folder", run: () => vscode.commands.executeCommand("vscode.openFolder") });
    return undefined;
  }
  if (await project.ensure()) return project;
  void explain(app, project);
  return undefined;
}

/** Why a project's engine can't be used, with the way out. */
export function explain(app: App, project: Project): Promise<void> {
  const retry = { title: "Retry", run: () => app.manager.retry() };
  if (project.state === "noCli") return tell("warning", "Tiffin AI needs the tiffinai command, which was not found on this computer.", { title: "Install…", run: () => vscode.commands.executeCommand("tiffinai.install") }, retry);
  if (project.state === "incompatible") return tell("warning", "The tiffinai command here is too old for this extension.", { title: "Update…", run: () => vscode.commands.executeCommand("tiffinai.install") }, retry);
  return tell("error", `Tiffin AI is not running in ${project.name}. ${project.problem}`, retry, { title: "Show Output", run: () => app.output.show() });
}

/** Whether this project's tiffinai has what a feature needs. If not, says which version does. */
export function supports(project: Project, method: string, feature: string): boolean {
  if (project.has(method)) return true;
  void tell("warning", `${feature} needs tiffinai ${FULL_VERSION} or later; this is ${project.engineVersion || "older"}. Everything else keeps working.`, { title: "Update…", run: () => vscode.commands.executeCommand("tiffinai.install") });
  return false;
}

/** Progress in the notification area, or quietly in the Tiffin AI view, with a signal that Cancel sets. */
export function withProgress<T>(title: string, run: (signal: AbortSignal) => Promise<T>, quiet = false): Promise<T> {
  const options = quiet ? { location: { viewId: "tiffinai.overview" } } : { location: vscode.ProgressLocation.Notification, title, cancellable: true };
  return Promise.resolve(vscode.window.withProgress(options, (_progress, token) => {
    const abort = new AbortController();
    token.onCancellationRequested(() => abort.abort());
    return run(abort.signal);
  }));
}

/** Every project's findings, each once: two open folders can be parts of the same checkout. */
export function allFindings(app: App): { project: Project; finding: Finding }[] {
  const seen = new Set<string>();
  const out: { project: Project; finding: Finding }[] = [];
  for (const project of app.manager.projects) {
    for (const finding of project.findings.all) {
      const key = `${project.root}\0${finding.key}`;
      if (!seen.has(key)) out.push({ project, finding });
      seen.add(key);
    }
  }
  return out;
}

/** Run tiffinai in a terminal: the command itself, with its arguments as a list, never through a shell. What it prints
 * stays after it ends, except with ``closes``: then the terminal goes with it, and its closing says that it is done. */
export function terminal(app: App, project: Project, name: string, args: string[], closes = false): void {
  const shellPath = app.manager.cli.path;
  if (!shellPath) {
    void explain(app, project);
    return;
  }
  if (closes) {
    vscode.window.createTerminal({ name: `Tiffin AI: ${name}`, shellPath, shellArgs: args, cwd: project.root }).show();
    return;
  }
  const task = new vscode.Task({ type: "tiffinai", args }, vscode.TaskScope.Workspace, name, "Tiffin AI", new vscode.ProcessExecution(shellPath, args, { cwd: project.root }), []);
  task.presentationOptions = { reveal: vscode.TaskRevealKind.Always, focus: true, panel: vscode.TaskPanelKind.Dedicated, clear: true };
  void vscode.tasks.executeTask(task).then(undefined, (error: Error) => tell("error", `tiffinai ${args[0]} could not be started: ${error.message}`));
}

/** Open a file of the project, at a line (1-based) if there is one. */
export async function openAt(project: Project, rel: string, line?: number | null, options: vscode.TextDocumentShowOptions = {}): Promise<vscode.TextEditor | undefined> {
  const file = project.abs(rel);
  if (!file) {
    void tell("warning", `${rel || "This finding"} is not a file of the project.`);
    return undefined;
  }
  try {
    const doc = await vscode.workspace.openTextDocument(vscode.Uri.file(file));
    const at = line ? doc.lineAt(Math.min(line, doc.lineCount) - 1).range : undefined;
    return await vscode.window.showTextDocument(doc, { ...options, ...(at ? { selection: new vscode.Range(at.start, at.start) } : {}) });
  } catch {
    void tell("warning", `${rel} could not be opened. It may have been moved or deleted.`);
    return undefined;
  }
}
