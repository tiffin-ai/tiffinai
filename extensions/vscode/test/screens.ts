// Runs inside VS Code for test/run-screens.js: brings the extension into each state worth looking at, with the real
// engine and real findings, and waits while the runner outside takes a screenshot and checks the pages.

import * as fs from "node:fs";
import * as path from "node:path";
import * as vscode from "vscode";
import type { Api } from "../src/extension";

const sleep = (ms: number) => new Promise((r) => setTimeout(r, ms));
const signals = process.env.TIFFINAI_SIGNALS ?? "";
const run_ = (command: string, ...args: unknown[]) => vscode.commands.executeCommand(command, ...args);

async function shoot(scene: string, settle = 1_200): Promise<void> {
  await sleep(settle);
  await run_("notifications.clearAll"); // VS Code's own, about the extensions that are off here
  fs.writeFileSync(path.join(signals, `ready-${scene}`), "");
  for (let i = 0; i < 600 && !fs.existsSync(path.join(signals, `shot-${scene}`)); i++) await sleep(100);
}

export async function run(): Promise<void> {
  try {
    await show();
  } catch (error) {
    fs.writeFileSync(path.join(signals, "error.txt"), String((error as Error).stack ?? error));
    throw error;
  }
}

async function show(): Promise<void> {
  const w = vscode.window as unknown as Record<string, unknown>;
  w.showInformationMessage = w.showWarningMessage = async () => undefined; // no toasts over the pictures
  w.showInputBox = async () => "Add a refund date to the billing report";
  const { app } = (await vscode.extensions.getExtension<Api>("tiffin-ai.tiffinai")!.activate()) as Api;
  const project = app.manager.active!;
  await project.ensure();
  const root = project.root;
  const open = async (rel: string) => vscode.window.showTextDocument(await vscode.workspace.openTextDocument(path.join(root, rel)), { preview: false });

  // A change with a blocking finding, one on trial and one about what is missing.
  const editor = await open("app/billing/refunds.py");
  await editor.edit((e) => e.replace(new vscode.Range(0, 0, 99, 0), "from datetime import datetime\n\n\ndef issue(refund):\n    refund.issued_at = datetime.now()\n    print(\"issued\", refund.id)\n    refund.done = True\n"));
  await editor.document.save();
  await fs.promises.appendFile(path.join(root, "app/models/user.py"), "    email: str\n");
  await run_("workbench.view.extension.tiffinai");
  await app.checks.checkChanges(project);
  await run_("workbench.actions.view.problems");
  await open("app/billing/refunds.py");
  editor.selection = new vscode.Selection(4, 4, 4, 4);
  await run_("tiffinai.findings.focus");
  await run_("workbench.action.focusActiveEditorGroup");
  await shoot("findings", 2_500);

  await run_("editor.action.quickFix");
  await shoot("quick-fix");
  await run_("hideCodeActionWidget").then(undefined, () => undefined);
  await run_("workbench.action.closePanel");

  const doc = await open("app/clock.py");
  const at = doc.document.getText().indexOf("datetime.now()");
  doc.selection = new vscode.Selection(doc.document.positionAt(at), doc.document.positionAt(at + 14));
  await run_("tiffinai.ruleFromSelection");
  await shoot("rule-builder", 3_500);
  await run_("tiffinai.duplicateRule", { folder: project.folder, rule: "use-clock" });
  await shoot("rule-form", 3_500); // the same form, filled in
  await run_("tiffinai.demo");
  await shoot("playground", 5_000);
  await run_("tiffinai.browseTemplates");
  await shoot("templates", 3_000);
  await run_("tiffinai.suggestChecks");
  await shoot("suggest", 3_000);
  await run_("tiffinai.showLastCheck");
  await shoot("check-details", 2_000);
  await run_("tiffinai.explainRule", { folder: project.folder, rule: "use-clock" });
  await shoot("rule", 2_000);
  await run_("tiffinai.approveCommands");
  await shoot("commands", 2_000);
  await run_("tiffinai.doctor");
  await shoot("health", 4_000);
  await run_("tiffinai.viewInsights");
  await shoot("insights", 5_000);
  await run_("tiffinai.inspectContext");
  await shoot("context", 4_000);
  await run_("tiffinai.explainRouting");
  await shoot("routing", 4_000);
  await open("app/billing/refunds.py");
  await run_("tiffinai.showFileRules");
  await shoot("file-rules", 2_500);
  await run_("tiffinai.replayRule", { folder: project.folder, rule: "use-clock" });
  await shoot("replay", 3_000);
  await run_("tiffinai.previewInit");
  await shoot("setup", 3_500);
  await run_("tiffinai.getStarted");
  await shoot("walkthrough", 3_000);

  // The narrowest the sidebar gets, with every view open.
  await open("app/billing/refunds.py");
  await run_("tiffinai.session.focus");
  await shoot("session", 2_500);
  await run_("tiffinai.overview.focus");
  for (let i = 0; i < 8; i++) await run_("workbench.action.decreaseViewSize");
  await shoot("narrow", 1_500);
}
