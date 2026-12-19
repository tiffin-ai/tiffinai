// Runs inside VS Code (code --extensionTestsPath): the extension, the real tiffinai engine and a project with a rule.
// It saves a line that breaks the rule and waits for the finding. Results go to TIFFINAI_TEST_OUT.

import assert from "node:assert/strict";
import * as fs from "node:fs";
import * as path from "node:path";
import * as vscode from "vscode";

const sleep = (ms: number) => new Promise((r) => setTimeout(r, ms));

export async function run(): Promise<void> {
  const out = process.env.TIFFINAI_TEST_OUT ?? "";
  const report: Record<string, unknown> = {};
  try {
    const ext = vscode.extensions.getExtension("tiffin-ai.tiffinai");
    assert.ok(ext, "the extension is installed");
    await ext.activate();
    report.activated = ext.isActive;
    const commands = await vscode.commands.getCommands(true);
    const ours = commands.filter((c) => c.startsWith("tiffinai."));
    report.commands = ours.length;
    for (const c of ["tiffinai.checkFile", "tiffinai.inspectContext", "tiffinai.ruleFromSelection", "tiffinai.startSession", "tiffinai.explainRouting"]) {
      assert.ok(ours.includes(c), `${c} is registered`);
    }
    const root = vscode.workspace.workspaceFolders![0].uri.fsPath;
    const doc = await vscode.workspace.openTextDocument(path.join(root, "app", "a.py"));
    const editor = await vscode.window.showTextDocument(doc);
    await editor.edit((e) => e.insert(new vscode.Position(doc.lineCount, 0), "x = 1  # TODO\n"));
    await doc.save();
    let found: vscode.Diagnostic[] = [];
    for (let i = 0; i < 150 && !found.length; i++) {
      await sleep(200);
      found = vscode.languages.getDiagnostics(doc.uri).filter((d) => d.source === "Tiffin AI");
    }
    report.diagnostics = found.map((d) => ({ message: d.message, line: d.range.start.line, severity: d.severity }));
    assert.ok(found.length === 1, "one finding after saving");
    assert.match(found[0].message, /^\[no-todo\] .+\nWhy: Track work in issues\.$/);
    assert.equal(found[0].range.start.line, doc.lineCount - 2);
    report.ok = true;
  } catch (error) {
    report.ok = false;
    report.error = String(error);
    throw error;
  } finally {
    if (out) fs.writeFileSync(out, JSON.stringify(report, null, 2));
  }
}
