import * as path from "node:path";
import * as vscode from "vscode";
import { EngineClient, EngineError } from "./engine";
import { SessionView } from "./session";
import { findExecutable, findings, inside, tooSoon, Violation } from "./util";

interface Rule {
  id: string;
  source: string;
  kind: string;
  mode: "block" | "trial" | null;
  paths: string[];
  owner: string | null;
  review_by: string | null;
  why: string;
  description: string;
}

let engine: EngineClient | undefined;
let root = "";
let executable = "";
let rules: Rule[] = [];
let broken: Record<string, string> = {};
let lastStart = 0;
const MAX_CHECK_BYTES = 2_000_000; // a bigger file is not checked as you save: run tiffinai check for it
const output = vscode.window.createOutputChannel("Tiffin AI");

export async function activate(context: vscode.ExtensionContext): Promise<void> {
  const folder = vscode.workspace.workspaceFolders?.[0];
  if (!folder || folder.uri.scheme !== "file") return;
  root = folder.uri.fsPath;
  const diagnostics = vscode.languages.createDiagnosticCollection("tiffinai");
  const tree = new RulesTree();
  const session = new SessionView(() => engine, context.extensionUri);
  const status = vscode.window.createStatusBarItem(vscode.StatusBarAlignment.Left, 50);
  status.command = "tiffinai.doctor";
  context.subscriptions.push(diagnostics, status, output, vscode.window.registerTreeDataProvider("tiffinai.rules", tree),
    vscode.window.registerWebviewViewProvider("tiffinai.session", session, { webviewOptions: { retainContextWhenHidden: true } }));

  const found = findExecutable(vscode.workspace.getConfiguration("tiffinai").get<string>("executable", ""));
  if (!found) {
    status.text = "$(warning) Tiffin AI not found";
    status.tooltip = "The tiffinai command is not on the PATH. Install it, or set its path in Tiffin AI's settings.";
    status.command = "tiffinai.openSettings";
    status.show();
    void vscode.window.showWarningMessage("Tiffin AI needs the tiffinai command: pip install tiffinboxai, or uv tool install tiffinboxai.", "How to install", "Set its path")
      .then((choice) => {
        if (choice === "How to install") void vscode.env.openExternal(vscode.Uri.parse("https://tiffinai.dev/docs/first-run"));
        if (choice === "Set its path") void vscode.commands.executeCommand("tiffinai.openSettings");
      });
  } else {
    executable = found;
    startEngine = async () => {
      lastStart = Date.now();
      const client = new EngineClient(found, root, (method, params) => {
        if (method === "session/event") session.event(params);
      }, (line) => output.appendLine(line));
      try {
        const started = await client.start();
        engine = client;
        output.appendLine(`Tiffin AI engine ${started.engine} (${found})`);
        await refresh(tree, status);
        return true;
      } catch (error) {
        engine = undefined;
        status.text = "$(warning) Tiffin AI";
        status.tooltip = (error as Error).message;
        status.show();
        void vscode.window.showErrorMessage(`Tiffin AI: ${(error as Error).message} This extension needs tiffinai 0.12 or later.`);
        return false;
      }
    };
    await startEngine();
  }

  const pendingChecks = new Map<string, NodeJS.Timeout>();
  const check = async (doc: vscode.TextDocument) => {
    if (doc.uri.scheme !== "file" || !inside(root, doc.uri.fsPath)) return;
    if (doc.getText().length > MAX_CHECK_BYTES) {
      output.appendLine(`Not checked as you save, too big: ${doc.uri.fsPath}. tiffinai check covers it.`);
      return;
    }
    const e = await alive();
    if (!e) return;
    const version = doc.version;
    try {
      const result = (await e.request("check/file", { path: doc.uri.fsPath })) as { violations: Violation[] };
      if (doc.version !== version) return; // edited again since: the next save checks it
      const rel = path.relative(root, doc.uri.fsPath).replace(/\\/g, "/");
      diagnostics.set(doc.uri, findings(result.violations ?? [], rel).map((f) => {
        const line = Math.min(f.line, doc.lineCount - 1);
        const d = new vscode.Diagnostic(doc.lineAt(line).range, f.detail ? `${f.message}\n${f.detail}` : f.message,
          f.severity === "error" ? vscode.DiagnosticSeverity.Error : vscode.DiagnosticSeverity.Warning);
        d.source = "Tiffin AI";
        const rule = rules.find((r) => r.id === f.rule);
        d.code = rule ? { value: f.rule, target: vscode.Uri.file(path.join(root, rule.source)) } : f.rule;
        return d;
      }));
    } catch (error) {
      output.appendLine(`check ${doc.uri.fsPath}: ${(error as Error).message}`);
    }
  };
  // Findings worked out under rules that have since changed: check those files again.
  const recheck = async () => {
    await refresh(tree, status);
    for (const doc of vscode.workspace.textDocuments) if (diagnostics.has(doc.uri)) await check(doc);
  };
  context.subscriptions.push(vscode.workspace.onDidSaveTextDocument((doc) => {
    if (doc.uri.fsPath.includes(`${path.sep}.context${path.sep}`)) { void recheck(); return; }
    if (!vscode.workspace.getConfiguration("tiffinai").get<boolean>("checkOnSave", true)) return;
    clearTimeout(pendingChecks.get(doc.uri.toString()));
    pendingChecks.set(doc.uri.toString(), setTimeout(() => void check(doc), 400));
  }), vscode.workspace.onDidCloseTextDocument((doc) => diagnostics.delete(doc.uri)),
  vscode.workspace.onDidChangeConfiguration((e) => { if (e.affectsConfiguration("tiffinai.statusBar")) void refresh(tree, status); }),
  vscode.workspace.onDidChangeWorkspaceFolders(() => {
    // Findings belong to the project they came from; a different first folder is a different project.
    if (vscode.workspace.workspaceFolders?.[0]?.uri.fsPath === root) return;
    diagnostics.clear();
    engine?.stop();
    engine = undefined;
    void vscode.window.showInformationMessage("Tiffin AI works on the first folder of the workspace, which changed. Reload the window to use the new one.", "Reload")
      .then((choice) => { if (choice === "Reload") void vscode.commands.executeCommand("workbench.action.reloadWindow"); });
  }));

  const command = (name: string, fn: (...args: never[]) => unknown) => context.subscriptions.push(vscode.commands.registerCommand(name, fn));
  command("tiffinai.refreshRules", () => refresh(tree, status));
  command("tiffinai.checkFile", () => { const doc = vscode.window.activeTextEditor?.document; if (doc) void check(doc); });
  command("tiffinai.checkContribution", () => terminal("Tiffin AI: check", ["check"]));
  command("tiffinai.initProject", () => terminal("Tiffin AI: init", ["init"]));
  command("tiffinai.previewInit", () => terminal("Tiffin AI: init --dry-run", ["init", "--dry-run"]));
  command("tiffinai.demo", () => terminal("Tiffin AI: demo", ["demo"]));
  command("tiffinai.createRule", () => terminal("Tiffin AI: rule add", ["rule", "add"]));
  command("tiffinai.showUsage", () => terminal("Tiffin AI: usage", ["labs", "report"]));
  command("tiffinai.openSettings", () => vscode.commands.executeCommand("workbench.action.openSettings", "tiffinai"));
  command("tiffinai.startSession", () => session.focus());
  command("tiffinai.replayRule", async (item?: RuleItem) => {
    const id = item?.rule.id ?? (await vscode.window.showQuickPick(rules.filter((r) => r.mode).map((r) => r.id), { placeHolder: "Which rule?" }));
    if (id) terminal(`Tiffin AI: replay ${id}`, ["replay", id]);
  });
  command("tiffinai.launchClaude", async () => {
    const task = await vscode.window.showInputBox({ prompt: "The task to start Claude Code with", placeHolder: "Add pagination to the users endpoint" });
    if (task !== undefined) terminal("Tiffin AI: Claude Code", ["labs", "launch", ...(task ? [task] : [])]);
  });
  command("tiffinai.doctor", () => need(async (e) => show("Tiffin AI doctor", "json", JSON.stringify(await e.request("doctor/run"), null, 2))));
  command("tiffinai.inspectContext", () => need(async (e) => {
    const task = await vscode.window.showInputBox({ prompt: "A task, as you would give it to the agent" });
    if (!task) return;
    const c = (await e.request("context/preview", { task })) as { delivery: string; text: string; tokens: number; budget: number; rules: { id: string; why: string }[]; left_out: { id: string; why: string }[]; map: string[] };
    await show("Tiffin AI context", "markdown", [
      `# What the prompt hook would send`, ``, `Delivery **${c.delivery}**: about ${c.tokens} of ${c.budget} tokens (estimated at 4 characters a token).`, ``,
      `## Rules included`, ...(c.rules.length ? c.rules.map((r) => `- \`${r.id}\`: ${r.why}`) : ["- none"]), ``,
      `## Left out`, ...(c.left_out.length ? c.left_out.map((r) => `- \`${r.id}\`: ${r.why}, available on request (expand)`) : ["- none"]), ``,
      ...(c.map.length ? [`## Starting map`, ...c.map.map((m) => `- ${m}`), ``] : []),
      `## The text`, ``, "```", c.text || "(nothing)", "```",
    ].join("\n"));
  }));
  command("tiffinai.explainRouting", () => need(async (e) => {
    const task = await vscode.window.showInputBox({ prompt: "A task, to see which model and effort it needs" });
    if (!task) return;
    const r = (await e.request("route/recommend", { task })) as { complexity: { tier: string; certainty: string; risks: string[]; reasons: string[] }; recommended: { tier: string | null; model: string | null; effort: string | null; keeps_selection: boolean }; notes: string[] };
    await show("Tiffin AI routing", "markdown", [
      `# Routing recommendation`, ``, `**Complexity:** ${r.complexity.tier} (certainty ${r.complexity.certainty}, a heuristic)`, ``,
      `**Risk:** ${r.complexity.risks.join(", ") || "none found"}`, ``,
      `**Recommended:** ${r.recommended.keeps_selection ? "keep your selection" : `${r.recommended.model} at ${r.recommended.effort} effort`}`, ``,
      `## Why`, ...r.complexity.reasons.concat(r.notes).map((x) => `- ${x}`), ``, `Recommendation only: nothing was changed.`,
    ].join("\n"));
  }));
  command("tiffinai.ruleFromSelection", () => need(async (e) => {
    const editor = vscode.window.activeTextEditor;
    const selected = editor?.document.getText(editor.selection).trim();
    if (!editor || !selected) return;
    if (selected.includes("\n") || selected.length > 200) {
      void vscode.window.showWarningMessage("Select one short piece of code, such as datetime.now(), to make a rule that looks for it.");
      return;
    }
    const message = await vscode.window.showInputBox({ prompt: `What to do instead of ${selected}`, placeHolder: "Use clock.now()." });
    if (!message) return;
    const why = await vscode.window.showInputBox({ prompt: "Why it matters (shown with every finding)", placeHolder: "Tests freeze the clock." });
    if (!why) return;
    const ext = path.extname(editor.document.uri.fsPath);
    const scope = await vscode.window.showInputBox({ prompt: "Which files it is about (comma-separated globs)", value: ext ? `**/*${ext}` : "" });
    if (scope === undefined) return;
    const asked = { literal: selected, message, why, paths: scope.split(",").map((s) => s.trim()).filter(Boolean) };
    const draft = (await e.request("rules/draft", asked)) as { ok: boolean; error?: string; path?: string; text?: string; warnings?: string[] };
    if (!draft.ok) { void vscode.window.showErrorMessage(`Tiffin AI: ${draft.error}`); return; }
    await show(`Tiffin AI rule ${draft.path}`, "markdown", draft.text ?? "");
    const warnings = draft.warnings?.length ? ` ${draft.warnings.join(" ")}` : "";
    const choice = await vscode.window.showInformationMessage(`Save ${draft.path}, on trial (it blocks nothing until you say)?${warnings}`, { modal: true }, "Save");
    if (choice !== "Save") return;
    const saved = (await e.request("rules/save", asked)) as { ok: boolean; error?: string; path?: string };
    if (!saved.ok || !saved.path) { void vscode.window.showErrorMessage(`Tiffin AI: ${saved.error}`); return; }
    await vscode.window.showTextDocument(vscode.Uri.file(path.join(root, saved.path)));
    await refresh(tree, status);
    const id = path.basename(saved.path, ".md");
    if ((await vscode.window.showInformationMessage(`See what ${id} would have found in past commits?`, "Replay")) === "Replay") terminal(`Tiffin AI: replay ${id}`, ["replay", id]);
  }));
  context.subscriptions.push({ dispose: () => engine?.stop() });
}

export function deactivate(): void {
  engine?.stop();
}

let startEngine: (() => Promise<boolean>) | undefined;

/** The engine, started again if it stopped (at most once every ten seconds); undefined if it can't run. */
async function alive(): Promise<EngineClient | undefined> {
  if (engine?.running) return engine;
  if (!startEngine || tooSoon(lastStart, Date.now())) return undefined;
  output.appendLine("The Tiffin AI engine had stopped; starting it again.");
  engine?.stop();
  return (await startEngine()) ? engine : undefined;
}

async function need(fn: (e: EngineClient) => Promise<void>): Promise<void> {
  const e = await alive();
  if (!e) {
    void vscode.window.showWarningMessage("Tiffin AI is not running: see the Tiffin AI output for why.");
    return;
  }
  try {
    await fn(e);
  } catch (error) {
    const message = error instanceof EngineError ? error.message : String(error);
    void vscode.window.showErrorMessage(`Tiffin AI: ${message}`);
  }
}

async function show(title: string, language: string, content: string): Promise<void> {
  const doc = await vscode.workspace.openTextDocument({ language, content });
  await vscode.window.showTextDocument(doc, { preview: true, viewColumn: vscode.ViewColumn.Beside });
  output.appendLine(`Opened ${title}`);
}

/** Run tiffinai in a terminal: the executable itself, with its arguments as a list, never through a shell. */
function terminal(name: string, args: string[]): void {
  if (!executable) {
    void vscode.window.showWarningMessage("Tiffin AI: the tiffinai command was not found.");
    return;
  }
  vscode.window.createTerminal({ name, shellPath: executable, shellArgs: args, cwd: root }).show();
}

async function refresh(tree: RulesTree, status: vscode.StatusBarItem): Promise<void> {
  if (!engine) return;
  try {
    const listed = (await engine.request("rules/list")) as { rules: Rule[]; broken: Record<string, string> };
    rules = listed.rules;
    broken = listed.broken;
    tree.changed();
    const info = (await engine.request("project/info")) as { delivery: string; routing: { mode: string } };
    const checks = rules.filter((r) => r.mode).length;
    status.text = `$(checklist) Tiffin · ${checks} check${checks === 1 ? "" : "s"}${Object.keys(broken).length ? " · $(warning)" : ""}`;
    status.tooltip = `${rules.length} rules, ${checks} with checks. Delivery: ${info.delivery}. Routing: ${info.routing.mode}. Click for doctor.`;
    if (vscode.workspace.getConfiguration("tiffinai").get<boolean>("statusBar", true)) status.show();
    else status.hide();
  } catch (error) {
    output.appendLine(`refresh: ${(error as Error).message}`);
  }
}

class RuleItem extends vscode.TreeItem {
  constructor(public rule: Rule) {
    super(rule.id, vscode.TreeItemCollapsibleState.None);
    this.description = `${rule.mode ? `${rule.kind}${rule.mode === "trial" ? ", on trial" : ""}` : "guidance"} · ${rule.paths.join(", ") || "every file"}`;
    const overdue = rule.review_by && rule.review_by < new Date().toISOString().slice(0, 10);
    this.tooltip = new vscode.MarkdownString([
      rule.description || rule.id, rule.why ? `\n\n**Why:** ${rule.why}` : "", rule.owner ? `\n\n**Owner:** ${rule.owner}` : "",
      rule.review_by ? `\n\n**Review by:** ${rule.review_by}${overdue ? " (overdue)" : ""}` : "",
    ].join(""));
    this.tooltip.isTrusted = false; // rule text is shown, never run
    this.contextValue = rule.mode ? "checked" : "guidance";
    this.iconPath = new vscode.ThemeIcon(rule.mode === "block" ? "shield" : rule.mode === "trial" ? "beaker" : "book");
    this.command = { command: "vscode.open", title: "Open rule", arguments: [vscode.Uri.file(path.join(root, rule.source))] };
  }
}

class GroupItem extends vscode.TreeItem {
  constructor(label: string, public children: vscode.TreeItem[]) {
    super(`${label} (${children.length})`, children.length ? vscode.TreeItemCollapsibleState.Expanded : vscode.TreeItemCollapsibleState.None);
  }
}

class RulesTree implements vscode.TreeDataProvider<vscode.TreeItem> {
  private emitter = new vscode.EventEmitter<void>();
  onDidChangeTreeData = this.emitter.event;

  changed(): void {
    this.emitter.fire();
  }

  getTreeItem(item: vscode.TreeItem): vscode.TreeItem {
    return item;
  }

  getChildren(item?: vscode.TreeItem): vscode.TreeItem[] {
    if (item instanceof GroupItem) return item.children;
    if (item) return [];
    if (!rules.length && !Object.keys(broken).length) return []; // the welcome view says what to do
    const groups = [
      new GroupItem("Checks that block", rules.filter((r) => r.mode === "block").map((r) => new RuleItem(r))),
      new GroupItem("Checks on trial", rules.filter((r) => r.mode === "trial").map((r) => new RuleItem(r))),
      new GroupItem("Guidance", rules.filter((r) => !r.mode).map((r) => new RuleItem(r))),
    ];
    const brokenItems = Object.entries(broken).map(([source, reason]) => {
      const t = new vscode.TreeItem(source);
      t.description = reason;
      t.iconPath = new vscode.ThemeIcon("warning");
      t.command = { command: "vscode.open", title: "Open", arguments: [vscode.Uri.file(path.join(root, source))] };
      return t;
    });
    if (brokenItems.length) groups.push(new GroupItem("Broken (not checked)", brokenItems));
    return groups;
  }
}
