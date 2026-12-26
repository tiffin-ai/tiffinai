// The findings in the editor and the Problems panel: one collection for all projects, a copy of their findings and
// nothing more. Each diagnostic knows its finding, for the lightbulb and the hover.

import * as vscode from "vscode";
import { allFindings, App } from "../app";
import { Finding } from "../checks/findings";
import { Ref, refTo } from "../shared/refs";
import { uriOf } from "../workspace/manager";
import { Project } from "../workspace/project";

const WHOLE_LINE = 1_000; // characters to underline while the file is not open, so the line's end is not known

export class FindingDiagnostic extends vscode.Diagnostic {
  /** ``text``: the line as it was when this was placed, if the file was open. */
  constructor(range: vscode.Range, message: string, severity: vscode.DiagnosticSeverity, readonly ref: Ref, readonly text?: string) {
    super(range, message, severity);
  }
}

/** The findings on a line of a document, without those whose line is another one by now. */
export function findingsAt(document: vscode.TextDocument, line: number): FindingDiagnostic[] {
  return vscode.languages.getDiagnostics(document.uri).filter((d): d is FindingDiagnostic =>
    d instanceof FindingDiagnostic && d.range.start.line === line && (d.text === undefined || d.text === document.lineAt(line).text));
}

/** What to do, why, and what it means for the contribution. The rule's name is the diagnostic's code. */
function messageOf(f: Finding, unsaved: boolean): string {
  return [
    f.message, ...(f.why ? [`Why: ${f.why}`] : []),
    ...(f.severity === "trial" ? ["On trial: it blocks nothing."] : []), ...(f.stale ? ["Out of date: check again."] : []),
    ...(unsaved && f.line ? [`Line ${f.line} of the saved version: this file has unsaved changes.`] : []),
  ].join("\n");
}

function diagnosticOf(project: Project, f: Finding, doc: vscode.TextDocument | undefined): FindingDiagnostic {
  const wanted = (f.line ?? 1) - 1;
  const line = doc?.lineAt(Math.min(wanted, doc.lineCount - 1));
  const range = line
    ? new vscode.Range(line.lineNumber, line.isEmptyOrWhitespace ? 0 : line.firstNonWhitespaceCharacterIndex, line.lineNumber, line.range.end.character)
    : new vscode.Range(wanted, 0, wanted, WHOLE_LINE);
  const severity = f.severity === "blocking" ? vscode.DiagnosticSeverity.Error : vscode.DiagnosticSeverity.Warning;
  const d = new FindingDiagnostic(range, messageOf(f, !!doc?.isDirty), severity, refTo(project, { finding: f }), line?.text);
  d.source = "Tiffin AI";
  const source = project.rule(f.ruleId)?.source, target = source ? uriOf(project, source) : undefined;
  d.code = target ? { value: f.ruleId, target } : f.ruleId;
  return d;
}

export function register(app: App): void {
  const collection = vscode.languages.createDiagnosticCollection("tiffinai");
  let shown = new Map<string, { said: string; lines: string; unsaved: boolean }>(); // Uri -> what it shows

  /** Show the findings as they are now. Files with nothing new are left alone: the editor has moved their marks along
   * with the text, and setting them again would put them back on the old lines. ``opened``: place this one again. */
  const show = (opened?: vscode.TextDocument) => {
    const byFile = new Map<string, { uri: vscode.Uri; found: { project: Project; finding: Finding }[] }>();
    for (const { project, finding } of allFindings(app)) {
      const uri = finding.file ? uriOf(project, finding.file) : undefined;
      if (!uri) continue; // about no file of the project: the Findings view shows it
      const key = uri.toString(), of = byFile.get(key) ?? { uri, found: [] };
      of.found.push({ project, finding });
      byFile.set(key, of);
    }
    const now: typeof shown = new Map();
    for (const [key, { uri, found }] of byFile) {
      const said = JSON.stringify(found.map(({ project, finding: f }) => [project.folder, f.key, f.severity, f.why, f.stale, project.rule(f.ruleId)?.source]));
      const doc = vscode.workspace.textDocuments.find((d) => d.uri.toString() === key), unsaved = !!doc?.isDirty;
      const was = shown.get(key), lines = doc ? JSON.stringify(found.map(({ finding: f }) => f.line && f.line <= doc.lineCount ? doc.lineAt(f.line - 1).text : "")) : "";
      // The same finding on a line that reads differently now is placed again, once the file is saved.
      if (was?.said === said && opened?.uri.toString() !== key && (unsaved || (!was.unsaved && was.lines === lines))) {
        now.set(key, was);
        continue;
      }
      now.set(key, { said, lines, unsaved });
      collection.set(uri, found.map(({ project, finding }) => diagnosticOf(project, finding, doc)));
    }
    for (const key of shown.keys()) if (!now.has(key)) collection.delete(vscode.Uri.parse(key, true));
    shown = now;
  };

  app.context.subscriptions.push(
    collection, app.manager.onDidChange(() => show()),
    vscode.workspace.onDidOpenTextDocument((doc) => { if (shown.has(doc.uri.toString())) show(doc); }),
  );
  show();
}
