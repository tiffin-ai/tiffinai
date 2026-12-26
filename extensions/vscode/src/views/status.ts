// The status bar: in two words how the file at hand stands, more in its tooltip, and a menu with what can be done now.

import * as vscode from "vscode";
import { App, attempt } from "../app";
import { MenuItem, newestPass, Pass, StatusFacts, statusLines, statusMenu, statusText } from "./model";
import { activeFile, projectFacts, tooltipOf, watch } from "./overview";

export function register(app: App): void {
  const { manager } = app;
  const item = vscode.window.createStatusBarItem("tiffinai.status", vscode.StatusBarAlignment.Left, 50);
  item.name = "Tiffin AI";
  item.command = "tiffinai.showMenu";
  const passes = new Map<string, Pass>(); // by folder: the last check that passed since the window opened

  const facts = (): StatusFacts => {
    const file = activeFile(app), project = file?.project ?? manager.active;
    return { window: manager.state, project: project && projectFacts(app, project), file: file?.facts };
  };
  const update = () => {
    for (const project of manager.projects) {
      const pass = project.usable ? newestPass(projectFacts(app, project), passes.get(project.folder)) : undefined;
      if (pass) passes.set(project.folder, pass);
    }
    const now = facts(), text = statusText(now);
    item.text = `$(${text.icon}) ${text.text}`;
    item.accessibilityInformation = { label: `${text.says}. Opens a menu.`, role: "button" };
    item.tooltip = tooltipOf(statusLines(now, now.project && passes.get(now.project.folder), Date.now()));
    if (vscode.workspace.getConfiguration("tiffinai").get<boolean>("statusBar", true)) item.show();
    else item.hide();
  };

  const menu = async () => {
    const rows: (vscode.QuickPickItem & { own?: MenuItem })[] = [];
    for (const own of statusMenu(facts())) {
      if (own.section) rows.push({ label: own.section, kind: vscode.QuickPickItemKind.Separator });
      rows.push({ label: `$(${own.icon}) ${own.label}`, description: own.detail, own });
    }
    const picked = await vscode.window.showQuickPick(rows, { title: "Tiffin AI", placeHolder: `${statusText(facts()).says}. What next?` });
    if (picked?.own) await vscode.commands.executeCommand(picked.own.command);
  };

  app.context.subscriptions.push(
    item, watch(app, update),
    vscode.workspace.onDidChangeConfiguration((e) => { if (e.affectsConfiguration("tiffinai.statusBar")) update(); }),
    vscode.commands.registerCommand("tiffinai.showMenu", () => attempt(app, "The menu could not be opened", menu)),
    vscode.commands.registerCommand("tiffinai.pickProject", () => attempt(app, "The project could not be switched", () => manager.pick(undefined, true))),
  );
  update();
}
