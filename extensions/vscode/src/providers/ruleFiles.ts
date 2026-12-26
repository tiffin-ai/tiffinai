// Help for writing a rule file by hand: what its settings are and may say, what is wrong with it as the engine last read
// it, and what can be done with it. Everything comes from the text and from what is known already: the engine is not
// asked while someone types.

import * as vscode from "vscode";
import { App, DOCS } from "../app";
import { refTo } from "../shared/refs";
import { count } from "../shared/util";
import { canBuild } from "../webview/builder";
import { lineOfProblem, lineOfSetting, RUNS_COMMAND, settingAt, SKELETONS, spotAt } from "../webview/builderModel";
import { uriOf } from "../workspace/manager";
import { Project } from "../workspace/project";

const PATTERN = "**/.context/**/*.md";
const FILES: vscode.DocumentSelector = [{ scheme: "file", pattern: PATTERN }, { scheme: "untitled", pattern: PATTERN }];
const linesOf = (doc: vscode.TextDocument): string[] => doc.getText().split(/\r?\n/);
/** core.md is text for agents, and no rule. */
const isCore = (doc: vscode.TextDocument): boolean => /[\\/]\.context[\\/]core\.md$/.test(doc.uri.path);

export function register(app: App): void {
  const problems = vscode.languages.createDiagnosticCollection("tiffinai-rules");
  const lenses = new Lenses(app);
  let shown = "";
  const show = () => {
    const found = diagnose(app), now = JSON.stringify(found.map(([uri, list]) => [uri.toString(), list.map((d) => [d.message, d.range.start.line])]));
    if (now === shown) return;
    shown = now;
    problems.clear();
    problems.set(found);
  };
  const isRule = (doc: vscode.TextDocument) => vscode.languages.match(FILES, doc) > 0;
  app.context.subscriptions.push(
    problems, lenses,
    vscode.languages.registerCompletionItemProvider(FILES, { provideCompletionItems: complete }, ":", " ", "{", ","),
    vscode.languages.registerHoverProvider(FILES, { provideHover: explain }),
    vscode.languages.registerCodeLensProvider(FILES, lenses),
    app.manager.onDidChange(() => { show(); lenses.changed.fire(); }),
    vscode.workspace.onDidOpenTextDocument((doc) => { if (isRule(doc)) show(); }), // now its lines are known
    vscode.workspace.onDidSaveTextDocument((doc) => { if (isRule(doc)) lenses.changed.fire(); }),
    vscode.workspace.onDidChangeTextDocument((e) => { if (e.contentChanges.length && isRule(e.document)) lenses.changed.fire(); }),
  );
  show();
}

// --- completions and hovers ---------------------------------------------------------------------------------------

function complete(doc: vscode.TextDocument, at: vscode.Position, _token: vscode.CancellationToken, context: vscode.CompletionContext): vscode.CompletionItem[] | undefined {
  if (isCore(doc)) return undefined;
  const lines = linesOf(doc);
  if (!lines.some((l, i) => l.trim() && i !== at.line) && /^-{0,3}$/.test(lines[at.line].trim())) return skeletons(doc, at);
  const spot = spotAt(lines, at.line, at.character);
  if (!spot) return undefined;
  const typed = new vscode.Range(at.translate(0, -spot.prefix.length), at);
  if (spot.key) {
    const setting = Object.prototype.hasOwnProperty.call(spot.settings, spot.key) ? spot.settings[spot.key] : undefined;
    if (!setting?.values || !/^\w*$/.test(spot.prefix)) return undefined;
    const gap = /:$/.test(lines[at.line].slice(0, at.character)) ? " " : "";
    return Object.entries(setting.values).map(([value, means], i) => {
      const item = new vscode.CompletionItem(value, vscode.CompletionItemKind.EnumMember);
      Object.assign(item, { detail: means, insertText: gap + value, filterText: gap + value, range: typed, sortText: String(i) });
      return item;
    });
  }
  if (context.triggerCharacter && context.triggerCharacter !== "{" && context.triggerCharacter !== ",") return undefined;
  if (!/^\w*$/.test(spot.prefix)) return undefined;
  return Object.entries(spot.settings).filter(([name]) => !spot.used.includes(name)).map(([name, setting], i) => {
    const item = new vscode.CompletionItem(name, vscode.CompletionItemKind.Property);
    const value = name === "enforce" ? "\n  kind: ${1|grep,change,lint,script|}\n  $0" : setting.values ? ` \${1|${Object.keys(setting.values).join(",")}|}` : setting.insert ?? " $0";
    Object.assign(item, { detail: setting.doc, documentation: about(name), insertText: new vscode.SnippetString(`${name}:${value}`), range: typed, sortText: String(i).padStart(2, "0") });
    return item;
  });
}

function skeletons(doc: vscode.TextDocument, at: vscode.Position): vscode.CompletionItem[] {
  return SKELETONS.map(({ label, detail, body }, i) => {
    const item = new vscode.CompletionItem(label, vscode.CompletionItemKind.Snippet);
    const line = doc.lineAt(at.line);
    Object.assign(item, { detail, insertText: new vscode.SnippetString(body), range: line.range, filterText: `${line.text}${label}`, sortText: String(i) });
    return item;
  });
}

/** A setting's page in the docs. Only our own words and link, so nothing of the file is markup. */
function about(name: string): vscode.MarkdownString {
  return new vscode.MarkdownString(`[\`${name}\` in the docs](${DOCS}/rules)`);
}

function explain(doc: vscode.TextDocument, at: vscode.Position): vscode.Hover | undefined {
  const found = isCore(doc) ? undefined : settingAt(linesOf(doc), at.line, at.character);
  if (!found) return undefined;
  const { name, setting } = found, values = Object.entries(setting.values ?? {}).map(([value, means]) => `- \`${value}\`: ${means}`);
  const text = [`**${name}**: ${setting.doc}`, ...(values.length ? [values.join("\n")] : []), `[Rule files in the docs](${DOCS}/rules)`].join("\n\n");
  return new vscode.Hover(new vscode.MarkdownString(text), new vscode.Range(at.line, found.start, at.line, found.end));
}

// --- problems -----------------------------------------------------------------------------------------------------

/** What the engine said about each project's rule files when it last read them, and reviews that are due. */
function diagnose(app: App): [vscode.Uri, vscode.Diagnostic[]][] {
  const found = new Map<string, [vscode.Uri, vscode.Diagnostic[]]>();
  const add = (project: Project, source: string, line: (lines: string[]) => number, message: string, severity: vscode.DiagnosticSeverity) => {
    const uri = source.endsWith(".md") ? uriOf(project, source) : undefined;
    if (!uri) return;
    // Only an open file has its lines at hand. The others show it on the first one, until they are opened.
    const doc = vscode.workspace.textDocuments.find((d) => d.uri.toString() === uri.toString());
    const at = doc ? Math.min(Math.max(0, line(linesOf(doc))), doc.lineCount - 1) : 0;
    const d = new vscode.Diagnostic(doc ? doc.lineAt(at).range : new vscode.Range(0, 0, 0, 200), message, severity);
    d.source = "Tiffin AI rules";
    const own = found.get(uri.toString()) ?? [uri, []];
    if (!own[1].some((o) => o.message === d.message)) own[1].push(d); // two open folders can be parts of one checkout
    found.set(uri.toString(), own);
  };
  for (const project of app.manager.projects) {
    for (const [source, reason] of Object.entries(project.broken)) {
      add(project, source, (lines) => lineOfProblem(lines, reason), `This rule can't be read, so nothing is checked for it: ${reason}`, vscode.DiagnosticSeverity.Error);
    }
    for (const rule of project.rules.filter((r) => r.overdue)) {
      add(project, rule.source, (lines) => lineOfSetting(lines, "review_by"), `${rule.id} was due for another look on ${rule.review_by}${rule.owner ? ` (owner: ${rule.owner})` : ""}. Keep it and set a later date, change it, or delete it. Until then it works as before.`, vscode.DiagnosticSeverity.Information);
    }
  }
  return [...found.values()];
}

// --- what can be done ---------------------------------------------------------------------------------------------

/** Links above a rule. They are about the file as it is saved, which is what the engine reads. */
class Lenses implements vscode.CodeLensProvider, vscode.Disposable {
  readonly changed = new vscode.EventEmitter<void>();
  readonly onDidChangeCodeLenses = this.changed.event;

  constructor(private app: App) {}

  provideCodeLenses(doc: vscode.TextDocument): vscode.CodeLens[] {
    const project = this.app.manager.forUri(doc.uri), top = new vscode.Range(0, 0, 0, 0);
    const lens = (title: string, command: string, tooltip: string, ...args: unknown[]) => new vscode.CodeLens(top, { title, command, tooltip, arguments: args });
    const rule = project?.rules.find((r) => r.source === project.rel(doc.uri.fsPath));
    if (!project || !rule) return [];
    if (doc.isDirty) return [lens("Save to test or replay this version", "workbench.action.files.save", "Tiffin AI reads the file as it is saved")];
    const ref = refTo(project, { rule: rule.id }), reads = rule.mode && !RUNS_COMMAND.includes(rule.kind), found = project.findings.all.filter((f) => f.ruleId === rule.id).length;
    return [
      ...(reads ? [lens("Test", "tiffinai.testRule", "Try this rule on an example", ref), lens("Replay", "tiffinai.replayRule", "See which past commits it would have flagged", ref)] : []),
      ...(rule.mode === "trial" ? [lens("Make Blocking…", "tiffinai.blockRule", "On trial now: it reports, and blocks nothing", ref)] : []),
      ...(rule.mode === "block" ? [lens("Put on Trial…", "tiffinai.trialRule", "It blocks now: a finding fails tiffinai check", ref)] : []),
      ...(!RUNS_COMMAND.includes(rule.kind) && canBuild(project) ? [lens("Open in Builder", "tiffinai.editRule", "Edit this rule in the form", ref)] : []),
      ...(found ? [lens(count(found, "finding"), "tiffinai.showFindings", "Show the findings")] : []),
    ];
  }

  dispose(): void {
    this.changed.dispose();
  }
}
