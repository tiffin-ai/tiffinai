// The Findings view: what the checks found in every open project, each finding once, then what is broken and what was
// not checked. Without findings it says which of the two is true: nothing was found, or nothing was looked at.

import * as vscode from "vscode";
import { allFindings, App, attempt } from "../app";
import { Finding, GroupBy } from "../checks/findings";
import { findingsTree, sayScope } from "./model";
import { projectFacts, RowTree, watch } from "./overview";

const GROUPS: { by: GroupBy; label: string; detail: string }[] = [
  { by: "severity", label: "Severity", detail: "Blocking findings first, then those from rules on trial" },
  { by: "file", label: "File", detail: "By the file they are in" },
  { by: "rule", label: "Rule", detail: "By the rule they break" },
];

function groupBy(): GroupBy {
  const by = vscode.workspace.getConfiguration("tiffinai").get<string>("findings.groupBy", "severity");
  return GROUPS.find((g) => g.by === by)?.by ?? "severity";
}

async function chooseGroup(): Promise<void> {
  const now = groupBy();
  const picked = await vscode.window.showQuickPick(
    GROUPS.map((g) => ({ ...g, description: g.by === now ? "now" : "" })),
    { title: "Group Findings By", placeHolder: "How the Findings view groups what was found" }
  );
  if (!picked || picked.by === now) return;
  const config = vscode.workspace.getConfiguration("tiffinai");
  // Written where it is set now, so that the choice is not hidden behind a workspace's own.
  const target = config.inspect("findings.groupBy")?.workspaceValue === undefined ? vscode.ConfigurationTarget.Global : vscode.ConfigurationTarget.Workspace;
  await config.update("findings.groupBy", picked.by, target);
}

export function register(app: App): void {
  const { manager, checks } = app;
  const listed = () => {
    const by = new Map<string, Finding[]>();
    for (const { project, finding } of allFindings(app)) by.set(project.folder, [...(by.get(project.folder) ?? []), finding]);
    return (folder: string) => by.get(folder) ?? [];
  };
  const tree = new RowTree(app, () => findingsTree(manager.projects.map((p) => projectFacts(app, p)), listed(), groupBy()));
  const view = vscode.window.createTreeView("tiffinai.findings", { treeDataProvider: tree });
  const update = () => {
    const [only] = manager.projects;
    view.description = manager.projects.length === 1 && only.findings.all.length ? sayScope(only.findings.all, checks.last(only)) : undefined;
    tree.draw();
  };
  app.context.subscriptions.push(
    view, tree, watch(app, update),
    vscode.workspace.onDidChangeConfiguration((e) => { if (e.affectsConfiguration("tiffinai.findings.groupBy")) tree.draw(); }),
    vscode.commands.registerCommand("tiffinai.groupFindings", () => attempt(app, "The grouping could not be changed", chooseGroup)),
    // Without a project that is set up there is no Findings view; the overview says what to do then.
    vscode.commands.registerCommand(
      "tiffinai.showFindings",
      () => vscode.commands.executeCommand(manager.projects.some((p) => ["noRules", "noChecks", "ready"].includes(p.state)) ? "tiffinai.findings.focus" : "tiffinai.overview.focus")
    ),
  );
  update();
}
