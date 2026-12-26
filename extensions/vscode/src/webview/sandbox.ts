// An engine in an empty folder of the extension's own, for what needs no project: trying a rule on an example, reading
// the templates, the demo. Tests always run here, never in a project's engine: a pattern that takes too long ends this
// one, and a check of the project that is running goes on.

import * as fs from "node:fs/promises";
import * as path from "node:path";
import * as vscode from "vscode";
import { App, explain, tell } from "../app";
import { EngineClient } from "../engine/client";
import { Project } from "../workspace/project";

let own: { project: Project; cli: string | undefined } | undefined;

/** Nothing runs in a folder that is not trusted, not even an engine of our own. Without a folder there is no question. */
export function trusted(quiet = false): boolean {
  if (vscode.workspace.isTrusted || !vscode.workspace.workspaceFolders?.length) return true;
  if (!quiet) void tell("warning", "Tiffin AI runs its command on your computer, so it waits until you trust this folder.",
    { title: "Manage Trust", run: () => vscode.commands.executeCommand("workbench.trust.manage") });
  return false;
}

/** The folder, made if it isn't there, and a project in it. Starts nothing yet. */
export async function sandboxProject(app: App): Promise<Project> {
  const cli = app.manager.cli.path;
  if (own && own.cli !== cli) dropSandbox(); // another tiffinai than the one it runs
  if (own) return own.project;
  const folder = path.join(app.context.globalStorageUri.fsPath, "playground");
  await fs.mkdir(folder, { recursive: true });
  if (own) return (own as { project: Project }).project; // made by another call meanwhile
  const project = new Project("Playground", folder, {
    client: (cwd, role, notify) => (cli ? new EngineClient(cli, cwd, notify, (line) => app.log(`[Playground${role === "main" ? "" : `, ${role}`}] ${line}`)) : undefined),
    executable: () => cli,
    log: app.log,
  });
  own = { project, cli };
  return project;
}

/** The same with an engine that answers and has ``method``. Undefined, after saying why, when there is no engine; one
 * that is too old is given as it is, for the caller to say what it can do instead. ``quiet``: for what nobody clicked. */
export async function sandbox(app: App, method: string, quiet = false): Promise<Project | undefined> {
  if (!trusted(quiet)) return undefined;
  const project = await sandboxProject(app);
  let works = project.state === "failed" ? await project.retry() : await project.ensure();
  if (works && !project.has(method)) works = await project.retry(); // tiffinai may have been updated since it started
  if (works) return project;
  if (!quiet) void explain(app, project);
  return undefined;
}

export function dropSandbox(): void {
  own?.project.dispose();
  own = undefined;
}
