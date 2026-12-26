// Ways to meet rules without writing one: the demo, the playground, the templates, and checks drafted from the
// project's own instructions.

import * as vscode from "vscode";
import { App, attempt, explain, supports, tell, terminal, usable } from "../app";
import { FULL_VERSION } from "../engine/locate";
import { readRuleFile, RuleFields, RuleInfo } from "../engine/protocol";
import { projectFrom, readRef, Ref, refTo, ruleFor } from "../shared/refs";
import { cantTry, fieldsOf, startOfRule } from "../webview/libraryModel";
import { openPlayground } from "../webview/playground";
import { dropSandbox, sandbox, sandboxProject, trusted } from "../webview/sandbox";
import { openSuggest } from "../webview/suggest";
import { openTemplates } from "../webview/templates";
import { Project } from "../workspace/project";

export function register(app: App): void {
  const command = (name: string, what: string, run: (arg?: unknown) => unknown) => vscode.commands.registerCommand(`tiffinai.${name}`, (arg?: unknown) => attempt(app, what, () => run(arg)));
  /** Starting an engine takes a moment: the status bar says that something is coming. */
  const soon = <T>(run: () => Promise<T>) => vscode.window.withProgress({ location: vscode.ProgressLocation.Window, title: "Tiffin AI: opening" }, run);
  app.context.subscriptions.push(
    command("openPlayground", "The playground could not be opened", () => soon(() => openPlayground(app))),
    command("testRule", "The rule could not be tested", (arg) => testRule(app, arg)),
    command("browseTemplates", "The templates could not be shown", () => soon(() => openTemplates(app))),
    command("suggestChecks", "Suggestions could not be shown", (arg) => soon(() => openSuggest(app, projectFrom(app, arg)))),
    command("demo", "The demo could not be shown", () => soon(() => demo(app))),
    command("demoTerminal", "The demo could not be started", () => demoTerminal(app)),
    { dispose: dropSandbox },
  );
}

/** The first example, already tested, with a step by step guide above it. An older tiffinai shows its own demo. */
async function demo(app: App): Promise<void> {
  const engine = await sandbox(app, "playground/test");
  if (!engine) return;
  if (engine.has("playground/test")) {
    await openPlayground(app, undefined, { run: true, guide: true });
    return app.manager.step("demo");
  }
  void tell("info", `The demo runs in a terminal. The interactive one, in the editor, needs tiffinai ${FULL_VERSION} or later; this is ${engine.engineVersion || "older"}.`, { title: "Update…", run: () => vscode.commands.executeCommand("tiffinai.install") });
  await demoTerminal(app);
}

/** `tiffinai demo`: it works in a temporary folder of its own, and is started in ours, so it needs no project. */
async function demoTerminal(app: App): Promise<void> {
  if (!trusted()) return;
  const project = await sandboxProject(app);
  if (app.manager.cli.path) {
    terminal(app, project, "demo", ["demo"]);
    return app.manager.step("demo");
  }
  await project.ensure(); // finds out that the command is missing, for the message
  await explain(app, project);
}

/** The playground with a rule of the project, on the line it flagged last if there is one. */
async function testRule(app: App, arg: unknown): Promise<void> {
  if (!readRef(arg) && !app.manager.active?.usable && !(await usable(app, vscode.window.activeTextEditor?.document.uri))) return; // it says what is missing
  const found = await ruleFor(app, arg, (r) => r.kind === "grep" || r.kind === "change", "Which rule do you want to test?");
  if (!found) return;
  const { project, rule } = found, why = cantTry(rule);
  if (why) return tell("info", why, ...(rule.mode ? [{ title: "Check Changes", run: () => vscode.commands.executeCommand("tiffinai.checkContribution") }] : []));
  if (!supports(project, "playground/test", "The rule playground")) return;
  const line = await flaggedLine(project, rule, readRef(arg));
  await openPlayground(app, startOfRule(await fieldsFrom(project, rule), line), { project, ref: refTo(project, { rule: rule.id }), run: !!line });
}

async function fieldsFrom(project: Project, rule: RuleInfo): Promise<RuleFields> {
  if (project.has("rules/read")) {
    const file = readRuleFile(await project.request("rules/read", { source: rule.source }));
    if (file.ok && file.fields) return file.fields;
  }
  return fieldsOf(rule);
}

/** The line of the finding it was started from, else of the rule's first finding. Only that line, as it is now. */
async function flaggedLine(project: Project, rule: RuleInfo, ref: Ref | undefined): Promise<{ file: string; text: string } | undefined> {
  const all = project.findings.all.filter((f) => f.ruleId === rule.id && f.file && f.line);
  const finding = all.find((f) => f.key === ref?.finding) ?? all.find((f) => !f.stale) ?? all[0];
  const file = finding && project.abs(finding.file);
  if (!finding?.line || !file) return undefined;
  try {
    const doc = await vscode.workspace.openTextDocument(vscode.Uri.file(file));
    const text = finding.line <= doc.lineCount ? doc.lineAt(finding.line - 1).text : "";
    return text.trim() && text.length <= 1_000 ? { file: finding.file, text } : undefined;
  } catch {
    return undefined; // it was deleted since
  }
}
