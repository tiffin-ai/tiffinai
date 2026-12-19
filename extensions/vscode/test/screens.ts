// Runs inside VS Code for test/run-screens.js: shows the extension's views with a real finding, in each theme, and
// waits while the runner outside takes a screenshot and checks accessibility through Chromium's debugging port.

import * as fs from "node:fs";
import * as path from "node:path";
import * as vscode from "vscode";

const sleep = (ms: number) => new Promise((r) => setTimeout(r, ms));
const THEMES: [string, string][] = [["high-contrast", "Default High Contrast"], ["dark", "Default Dark Modern"], ["light", "Default Light Modern"]];

export async function run(): Promise<void> {
  const signals = process.env.TIFFINAI_SIGNALS ?? "";
  try {
    await show(signals);
  } catch (error) {
    fs.writeFileSync(path.join(signals, "error.txt"), String((error as Error).stack ?? error));
    throw error;
  }
}

async function show(signals: string): Promise<void> {
  const ext = vscode.extensions.getExtension("tiffin-ai.tiffinai");
  await ext?.activate();
  const root = vscode.workspace.workspaceFolders![0].uri.fsPath;
  const doc = await vscode.workspace.openTextDocument(path.join(root, "app", "a.py"));
  const editor = await vscode.window.showTextDocument(doc);
  await editor.edit((e) => e.insert(new vscode.Position(doc.lineCount, 0), "x = 1  # TODO: track this\n"));
  await doc.save();
  for (let i = 0; i < 150 && !vscode.languages.getDiagnostics(doc.uri).length; i++) await sleep(200);
  await vscode.commands.executeCommand("workbench.view.extension.tiffinai");
  await vscode.commands.executeCommand("workbench.actions.view.problems");
  await vscode.commands.executeCommand("tiffinai.session.focus");
  await vscode.window.showTextDocument(doc, { preserveFocus: false });
  editor.selection = new vscode.Selection(doc.lineCount - 2, 0, doc.lineCount - 2, 0);
  for (const [key, theme] of THEMES) {
    fs.appendFileSync(path.join(signals, "steps.txt"), `theme ${theme}\n`);
    await vscode.workspace.getConfiguration().update("workbench.colorTheme", theme, vscode.ConfigurationTarget.Global);
    fs.appendFileSync(path.join(signals, "steps.txt"), `set ${vscode.workspace.getConfiguration().get("workbench.colorTheme")}\n`);
    await sleep(2500);
    fs.writeFileSync(path.join(signals, `ready-${key}`), "");
    for (let i = 0; i < 600 && !fs.existsSync(path.join(signals, `shot-${key}`)); i++) await sleep(200);
  }
}
