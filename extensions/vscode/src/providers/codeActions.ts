// The lightbulb on a finding: the rule's own fix if it defines one and the line still is what was checked, and what
// else can be done about it. Every action only names its finding; the command looks it up again.

import * as vscode from "vscode";
import { App } from "../app";
import { judge } from "../checks/edits";
import { Finding } from "../checks/findings";
import { textOf } from "../commands/findings";
import { short } from "../shared/util";
import { Project } from "../workspace/project";
import { FindingDiagnostic } from "./diagnostics";

interface Here {
  diagnostic: FindingDiagnostic;
  project: Project;
  finding: Finding;
}

export function register(app: App): void {
  const find = (diagnostic: vscode.Diagnostic): Here | undefined => {
    if (!(diagnostic instanceof FindingDiagnostic)) return undefined;
    const project = app.manager.projects.find((p) => p.folder === diagnostic.ref.folder);
    const finding = project?.findings.all.find((f) => f.key === diagnostic.ref.finding);
    return project && finding && { diagnostic, project, finding };
  };

  const action = (title: string, command: string, on: Here[], argument: unknown = on[0].diagnostic.ref): vscode.CodeAction => {
    const a = new vscode.CodeAction(title, vscode.CodeActionKind.QuickFix);
    a.command = { command: `tiffinai.${command}`, title, arguments: [argument] };
    a.diagnostics = on.map((h) => h.diagnostic);
    return a;
  };

  app.context.subscriptions.push(vscode.languages.registerCodeActionsProvider({ scheme: "file" }, {
    provideCodeActions(document, _range, context) {
      if (context.only && !context.only.contains(vscode.CodeActionKind.QuickFix)) return [];
      const here = context.diagnostics.map(find).filter((h): h is Here => !!h).sort((a, b) => a.finding.severity.localeCompare(b.finding.severity));
      if (!here.length) return [];
      const text = here.some((h) => h.finding.fix) ? textOf(app, document) : "unreadable";
      const byResult = new Map<string, Here[]>(); // two rules can ask for the same edit
      for (const h of here) {
        const { fix } = judge(h.finding, text);
        if (fix) byResult.set(fix.after, [...(byResult.get(fix.after) ?? []), h]);
      }
      const fixes = [...byResult].map(([after, on], i) => {
        const a = action(after.trim() ? `Fix: ${short(after, 60)}` : "Fix: remove this text", "applyFix", on);
        a.isPreferred = i === 0;
        return a;
      });
      const byRule = new Map<string, Here[]>();
      for (const h of here) byRule.set(h.finding.ruleId, [...(byRule.get(h.finding.ruleId) ?? []), h]);
      const more = [...byRule].flatMap(([id, on]) => {
        const about = (title: string) => (byRule.size > 1 ? `${title} (${short(id, 40)})` : title);
        const kind = on[0].project.rule(id)?.kind;
        return [
          action(about("Explain This Rule"), "explainRule", on),
          action(about("Open Rule Definition"), "openRule", on),
          action(about("Copy Fix Instructions"), "copyFixInstructions", on),
          action(about("Copy Prompt to Fix"), "copyPromptToFix", on),
          action(about("Show Related Findings"), "relatedFindings", on),
          ...(kind === "grep" || kind === "change" ? [action(about("Test This Rule"), "testRule", on)] : []),
        ];
      });
      return [...fixes, ...more, action("Recheck This File", "checkFile", here, document.uri)];
    },
  }, { providedCodeActionKinds: [vscode.CodeActionKind.QuickFix] }));
}
