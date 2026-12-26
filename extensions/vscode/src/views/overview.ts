// The Overview: how the project and the file at hand stand, in a few rows that each do something. Also what the other
// views share: a tree drawn from the rows of model.ts, the facts those are made of, and when to draw again.

import * as vscode from "vscode";
import { allFindings, App } from "../app";
import { count } from "../shared/util";
import { uriOf } from "../workspace/manager";
import { Project } from "../workspace/project";
import { Action, FileFacts, Line, Node, overview, ProjectFacts, Tint } from "./model";

const REFRESH_MS = 30_000; // how often "2 minutes ago" is written again while it can be seen

// --- the facts --------------------------------------------------------------------------------------------------

export function projectFacts(app: App, project: Project): ProjectFacts {
  const files = vscode.workspace.textDocuments.flatMap((doc) => {
    const status = app.checks.status(doc.uri), rel = status && app.manager.forUri(doc.uri) === project ? project.rel(doc.uri.fsPath) : "";
    return status && rel ? [{ rel, status }] : [];
  });
  return {
    name: project.name, folder: project.folder, state: project.state, problem: project.problem, version: project.engineVersion, rules: project.rules, broken: project.broken,
    findings: project.findings.all, last: app.checks.last(project), running: app.checks.running(project), files,
  };
}

/** The file in the active editor, if it is one that is checked: a file of a project, and not one of its rules. */
export function activeFile(app: App): { project: Project; facts: FileFacts } | undefined {
  const doc = vscode.window.activeTextEditor?.document;
  const project = app.manager.forUri(doc?.uri), rel = doc && project?.rel(doc.uri.fsPath);
  if (!doc || !project || !rel || rel.startsWith(".context/")) return undefined;
  return { project, facts: { rel, dirty: doc.isDirty, status: app.checks.status(doc.uri), findings: project.findings.of(rel) } };
}

/** Call ``update`` after anything the views show changed, once for a burst of changes. */
export function watch(app: App, update: () => void): vscode.Disposable {
  let timer: NodeJS.Timeout | undefined;
  const soon = () => {
    timer ??= setTimeout(() => {
      timer = undefined;
      update();
    }, 50);
  };
  // Typing changes nothing here, except when it makes a saved file unsaved.
  const unsaved = new WeakMap<vscode.TextDocument, boolean>();
  const typed = (doc: vscode.TextDocument) => {
    if (unsaved.get(doc) === doc.isDirty) return;
    unsaved.set(doc, doc.isDirty);
    if (doc === vscode.window.activeTextEditor?.document) soon();
  };
  return vscode.Disposable.from(
    app.manager.onDidChange(soon), app.checks.onDidChange(soon), vscode.window.onDidChangeActiveTextEditor(soon), vscode.workspace.onDidChangeTextDocument((e) => typed(e.document)),
    vscode.workspace.onDidSaveTextDocument(typed), { dispose: () => clearTimeout(timer) },
  );
}

// --- a tree of rows ---------------------------------------------------------------------------------------------

const COLORS: Record<Tint, string> = {
  error: "problemsErrorIcon.foreground", warning: "problemsWarningIcon.foreground", good: "testing.iconPassed", muted: "disabledForeground",
};

/** Lines as a tooltip. Their text is shown as it is written: nothing in a rule or a file name becomes a link or markup. */
export function tooltipOf(lines: Line[]): vscode.MarkdownString {
  const md = new vscode.MarkdownString();
  // appendText makes every space one that can't break, so a sentence would never wrap: words are added one by one.
  const plain = (text: string) => text.split(/\s+/).filter(Boolean).forEach((word, i) => {
    if (i) md.appendMarkdown(" ");
    md.appendText(word);
  });
  lines.filter((l) => l.text.trim()).forEach((line, i) => {
    if (i) md.appendMarkdown("\n\n");
    if (line.label) md.appendMarkdown(`**${line.label}:** `);
    plain(line.text);
  });
  return md;
}

export class RowTree implements vscode.TreeDataProvider<Node>, vscode.Disposable {
  private changed = new vscode.EventEmitter<void>();
  readonly onDidChangeTreeData = this.changed.event;
  private parents = new WeakMap<Node, Node>();
  /** The rows at the top, as they were last drawn. */
  top: Node[] = [];

  /** ``opened`` is called when the rows below one are needed. */
  constructor(private app: App, private rows: () => Node[], private opened: (row: Node) => void = () => undefined) {}

  draw(): void {
    this.changed.fire();
  }

  getChildren(row?: Node): Node[] {
    if (!row) return (this.top = this.rows());
    this.opened(row);
    for (const child of row.children ?? []) this.parents.set(child, row);
    return row.children ?? [];
  }

  getParent(row: Node): Node | undefined {
    return this.parents.get(row);
  }

  getTreeItem(row: Node): vscode.TreeItem {
    const { Expanded, Collapsed, None } = vscode.TreeItemCollapsibleState;
    const item = new vscode.TreeItem(row.label, row.children?.length ? (row.expanded ? Expanded : Collapsed) : None);
    item.id = row.id;
    item.description = row.description || undefined;
    if (row.icon) item.iconPath = new vscode.ThemeIcon(row.icon, row.tint && new vscode.ThemeColor(COLORS[row.tint]));
    item.tooltip = row.tooltip?.length ? tooltipOf(row.tooltip) : row.description ? `${row.label}: ${row.description}` : row.label;
    if (row.says) item.accessibilityInformation = { label: row.says };
    item.contextValue = row.context;
    item.command = row.action && this.command(row.label, row.action);
    return item;
  }

  private command(title: string, action: Action): vscode.Command | undefined {
    if ("command" in action) return { title, command: action.command, arguments: action.args };
    const project = this.app.manager.projects.find((p) => p.folder === action.folder), uri = project && uriOf(project, action.open);
    if (!uri) return undefined; // not a file of the project: there is nothing to open
    const at = new vscode.Position(Math.max(0, (action.line ?? 1) - 1), 0);
    return { title, command: "vscode.open", arguments: action.line ? [uri, { selection: new vscode.Range(at, at) }] : [uri] };
  }

  dispose(): void {
    this.changed.dispose();
  }
}

// --- the view ---------------------------------------------------------------------------------------------------

export function register(app: App): void {
  const { manager, checks } = app;
  const rows = () => {
    const file = activeFile(app);
    return overview(
      manager.state, manager.projects.map((p) => projectFacts(app, p)), manager.active?.folder,
      file && file.project === manager.active ? file.facts : undefined, Date.now()
    );
  };
  const tree = new RowTree(app, rows, (row) => {
    // Opening the row of a project is what starts its engine.
    const project = row.ref && manager.projects.find((p) => p.folder === row.ref?.folder);
    if (project?.state === "idle") void project.ensure();
  });
  const view = vscode.window.createTreeView("tiffinai.overview", { treeDataProvider: tree });

  let checking: boolean | undefined;
  let shown = manager.active;
  const update = () => {
    const now = manager.projects.some((p) => checks.running(p));
    if (now !== checking) void vscode.commands.executeCommand("setContext", "tiffinai.checking", (checking = now));
    const blocking = allFindings(app).filter(({ finding }) => finding.severity === "blocking").length;
    if ((view.badge?.value ?? 0) !== blocking) view.badge = blocking ? { value: blocking, tooltip: count(blocking, "blocking finding") } : undefined;
    tree.draw();
    if (manager.active === shown) return;
    shown = manager.active;
    // Among several projects, the one in use is the one that is open.
    const row = view.visible && manager.projects.length > 1 ? tree.top.find((r) => r.ref?.folder === shown?.folder) : undefined;
    if (row) view.reveal(row, { select: false, focus: false, expand: true }).then(undefined, () => undefined); // it can be gone by then
  };

  let clock: NodeJS.Timeout | undefined;
  const tick = () => {
    clearInterval(clock);
    clock = view.visible ? setInterval(() => tree.draw(), REFRESH_MS) : undefined;
  };
  app.context.subscriptions.push(
    view, tree, watch(app, update), view.onDidChangeVisibility(() => { tick(); if (view.visible) tree.draw(); }), { dispose: () => clearInterval(clock) },
  );
  tick();
  update();
}
