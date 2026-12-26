// Puts the parts together. Each part registers its own commands, views and listeners; what they share is in `App`.

import * as vscode from "vscode";
import { App, attempt } from "./app";
import { CheckService } from "./checks/service";
import * as checkCommands from "./commands/checks";
import * as findingCommands from "./commands/findings";
import * as libraryCommands from "./commands/library";
import * as pageCommands from "./commands/pages";
import * as ruleCommands from "./commands/rules";
import * as setupCommands from "./commands/setup";
import * as codeActions from "./providers/codeActions";
import * as decorations from "./providers/decorations";
import * as diagnostics from "./providers/diagnostics";
import * as hover from "./providers/hover";
import * as ruleFiles from "./providers/ruleFiles";
import * as session from "./session/view";
import * as findingsView from "./views/findings";
import * as insightsView from "./views/insights";
import * as overviewView from "./views/overview";
import * as rulesView from "./views/rules";
import * as status from "./views/status";
import { ProjectManager } from "./workspace/manager";

/** For the tests that run inside VS Code: the parts, to look at. Nothing else uses it. */
export interface Api {
  app: App;
  activatedIn: number; // milliseconds
}

let running: App | undefined;

export function activate(context: vscode.ExtensionContext): Api {
  const started = performance.now();
  const output = vscode.window.createOutputChannel("Tiffin AI");
  const log = (line: string) => output.appendLine(`${new Date().toISOString().slice(11, 19)} ${line}`);
  const manager = new ProjectManager(log);
  const checks = new CheckService(manager, log);
  const app: App = (running = { context, output, log, manager, checks });
  context.subscriptions.push(output, manager, checks);
  for (const part of [diagnostics, codeActions, hover, decorations, ruleFiles, overviewView, findingsView, rulesView, insightsView, status, checkCommands, findingCommands, ruleCommands, libraryCommands, setupCommands, pageCommands, session]) part.register(app);
  // Only the project at hand is started, and only if it is set up: opening a folder without rules costs nothing.
  void attempt(app, "Tiffin AI could not start", () => manager.active?.ensure());
  return { app, activatedIn: performance.now() - started };
}

export function deactivate(): void {
  running?.checks.dispose();
  running?.manager.dispose();
  running = undefined;
}
