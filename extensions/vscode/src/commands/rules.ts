// Writing and managing rules: the commands that open the form, change a rule's mode, try it on past commits, copy and
// delete it. Nothing here weakens a rule without saying so first, and files are changed through the editor, so that
// it can be undone.

import * as vscode from "vscode";
import { App, attempt, openAt, supports, tell, terminal, usable, withProgress } from "../app";
import { CODES, EngineError } from "../engine/client";
import { FULL_VERSION } from "../engine/locate";
import { readDraft, readModeChange, readReplay, readRuleFile, readSaved, Replay, ReplayResult, RuleInfo } from "../engine/protocol";
import { projectFrom, refTo, ruleFor } from "../shared/refs";
import { count } from "../shared/util";
import { canBuild, docsButton, needsSetup, openBuilder, openRuleText, registerPreviews, replaceText, REPLAY_COMMITS, selected } from "../webview/builder";
import { formOf, freeId, lineOfSetting, normal, pathsFor, REPLAY_BADGE, REPLAY_MEANS, replayView, RUNS_COMMAND, splitList, suggestId, takenIds } from "../webview/builderModel";
import { panelOf } from "../webview/host";
import { Action, PageModel, showPage } from "../webview/page";
import { uriOf } from "../workspace/manager";
import { Project } from "../workspace/project";

const MORE_COMMITS = 1000; // the most the engine looks at
const MAX_SELECTED = 200;

/** Rules tried on past commits since they last changed, to say so where it helps to decide. By project and id. */
const tried = new Map<string, { commits: number; flagged: number }>();
/** What the pages about past commits show, to draw them again when the rule's mode changes. */
const shown = new Map<string, Replay>();
const triedKey = (project: Project, id: string) => `${project.folder}\0${id}`;

export function register(app: App): void {
  const command = (name: string, what: string, run: (arg: unknown) => unknown) =>
    app.context.subscriptions.push(vscode.commands.registerCommand(`tiffinai.${name}`, (arg?: unknown) => attempt(app, what, () => run(arg))));
  registerPreviews(app);
  app.context.subscriptions.push(app.manager.onDidChangeRules((project) => {
    for (const key of [...tried.keys()]) if (key.startsWith(`${project.folder}\0`)) tried.delete(key);
  }));

  command("createRule", "The rule form could not open", (arg) => createRule(app, projectFrom(app, arg)));
  command("ruleFromSelection", "The rule could not be made", () => ruleFromSelection(app));
  command("editRule", "The rule could not be opened", (arg) => editRule(app, arg));
  command("duplicateRule", "The rule could not be duplicated", (arg) => duplicateRule(app, arg));
  command("copyRule", "The rule could not be copied", (arg) => copyRule(app, arg));
  command("openRule", "The rule could not be opened", (arg) => openRule(app, arg));
  command("trialRule", "The rule's mode was not changed", (arg) => trialRule(app, arg));
  command("blockRule", "The rule's mode was not changed", (arg) => blockRule(app, arg));
  command("deleteRule", "The rule was not deleted", (arg) => deleteRule(app, arg));
  command("replayRule", "The rule could not be tried on past commits", (arg) => replayRule(app, arg));
}

// --- making rules -----------------------------------------------------------------------------------------------

async function createRule(app: App, chosen?: Project): Promise<void> {
  const project = await usable(app, vscode.window.activeTextEditor?.document.uri, chosen);
  if (!project || needsSetup(project)) return;
  if (canBuild(project)) await openBuilder(app, project);
  else terminal(app, project, "rule add", ["rule", "add"], true); // before 0.15 it asks the same questions there
}

async function ruleFromSelection(app: App): Promise<void> {
  const editor = vscode.window.activeTextEditor;
  if (!editor || editor.selection.isEmpty) {
    void tell("warning", "Select a short piece of code first, such as datetime.now().");
    return;
  }
  const text = editor.document.getText(editor.selection).trim();
  if (!text || /[\r\n]/.test(text) || text.length > MAX_SELECTED) {
    void tell("warning", `Select one short piece of a line, such as datetime.now(), to make a rule that looks for it. ${text ? "That was too long." : "That was empty."}`);
    return;
  }
  const project = await usable(app, editor.document.uri);
  if (!project || needsSetup(project)) return;
  const file = project.rel(editor.document.uri.fsPath), paths = pathsFor(file), line = editor.document.lineAt(editor.selection.start.line).text;
  if (!canBuild(project)) return askForRule(project, text, paths);
  await openBuilder(app, project, { fields: { kind: "grep", literal: text, paths: paths ? [paths] : [] }, example: selected(file, line, paths), from: file ? `your selection in ${file}` : "your selection" });
}

/** The same with an engine before 0.15, which can't fill in the form: one question after the other. */
async function askForRule(project: Project, literal: string, scope: string): Promise<void> {
  const step = (n: number, prompt: string, options: vscode.InputBoxOptions) =>
    vscode.window.showInputBox({ title: `Create Rule From Selection (${n} of 3)`, prompt, ignoreFocusOut: true, ...options });
  const needed = (what: string) => (value: string) => (value.trim() ? undefined : what);
  const message = await step(1, `What to do instead of ${literal}`, { placeHolder: "Use clock.now().", validateInput: needed("Say what to do instead: it is the message of every finding.") });
  if (!message) return;
  const why = await step(2, "Why it matters (shown with every finding)", { placeHolder: "Tests freeze the clock.", validateInput: needed("Say why the rule matters: it is shown with every finding.") });
  if (!why) return;
  const paths = await step(3, "Which files it is about (globs, separated by commas)", { value: scope });
  if (paths === undefined) return;
  const id = freeId(suggestId(formOf({ kind: "grep", literal, message })), takenIds(project.rules, project.broken));
  const asked = { id, literal, message, why, paths: splitList(paths) };
  const draft = readDraft(await project.request("rules/draft", asked));
  if (!draft.ok) {
    void tell("error", draft.error);
    return;
  }
  const doc = await vscode.workspace.openTextDocument({ language: "markdown", content: draft.text });
  await vscode.window.showTextDocument(doc, { preview: true, viewColumn: vscode.ViewColumn.Beside });
  const detail = ["It is shown in the editor. On trial it reports what it finds and blocks nothing.", ...draft.warnings].join("\n");
  if ((await vscode.window.showInformationMessage(`Save ${draft.path}, on trial?`, { modal: true, detail }, "Save")) !== "Save") return;
  const saved = readSaved(await project.request("rules/save", asked));
  if (!saved.ok) {
    void tell("error", saved.error);
    return;
  }
  await project.refresh();
  await openAt(project, saved.path, null, { preview: false });
  void tell("info", `${id} is saved, on trial: it reports what it finds, and blocks nothing.`, { title: "Replay on Past Commits", run: () => vscode.commands.executeCommand("tiffinai.replayRule", refTo(project, { rule: id })) });
}

async function editRule(app: App, arg: unknown): Promise<void> {
  const found = await ruleFor(app, arg);
  if (!found) return;
  const { project, rule } = found;
  if (RUNS_COMMAND.includes(rule.kind)) {
    await openAt(project, rule.source);
    void tell("info", `${rule.id} runs a command, so it is edited in its file, by someone who reads the command. After a change to the command, each person allows it again with tiffinai approve.`, docsButton);
  } else if (!canBuild(project)) {
    await openAt(project, rule.source);
    void tell("info", `The rule form needs tiffinai ${FULL_VERSION} or later, so this is the rule's file.`, { title: "Update…", run: () => vscode.commands.executeCommand("tiffinai.install") });
  } else {
    await openBuilder(app, project, { replaces: rule.source });
  }
}

async function duplicateRule(app: App, arg: unknown): Promise<void> {
  const found = await ruleFor(app, arg, undefined, "Which rule should be duplicated?");
  if (!found) return;
  const { project, rule } = found;
  if (!supports(project, "rules/read", "Duplicating a rule")) return;
  const file = readRuleFile(await project.request("rules/read", { source: rule.source }));
  if (!file.ok) throw new Error(file.error);
  const id = freeId(rule.id, takenIds(project.rules, project.broken));
  if (file.editable && file.fields) {
    await openBuilder(app, project, { fields: { ...file.fields, id, trial: true }, from: `a copy of ${rule.id}` });
    return;
  }
  // The form would lose something, so the copy is made of the file itself: only its name changes.
  await openRuleText(project, id, (name) => renamed(file.text, name));
  void tell("info", `This copy of ${rule.id} is not saved yet. It opened as a file, because the form would lose part of it: ${file.reason}`, docsButton);
}

/** A rule file's text with another id, and all else as it was. Without an id of its own, a rule has its file's name. */
function renamed(text: string, id: string): string {
  const lines = normal(text).split("\n"), at = lineOfSetting(lines, "id");
  if (at > 0) lines[at] = `id: ${id}`;
  return lines.join("\n");
}

async function copyRule(app: App, arg: unknown): Promise<void> {
  const found = await ruleFor(app, arg, undefined, "Which rule should be copied?");
  const uri = found && uriOf(found.project, found.rule.source);
  if (!uri) return;
  await vscode.env.clipboard.writeText(new TextDecoder().decode(await vscode.workspace.fs.readFile(uri)));
  vscode.window.setStatusBarMessage(`$(check) Copied ${found.rule.id}`, 4_000);
}

async function openRule(app: App, arg: unknown): Promise<void> {
  const found = await ruleFor(app, arg);
  if (found) await openAt(found.project, found.rule.source);
}

// --- trial and blocking -------------------------------------------------------------------------------------------

async function trialRule(app: App, arg: unknown): Promise<void> {
  const found = await ruleFor(app, arg, (r) => r.mode === "block", "Which rule should only report?");
  if (!found) return;
  const { project, rule } = found;
  if (rule.mode !== "block") {
    void tell("warning", rule.mode ? `${rule.id} is on trial already: it reports, and blocks nothing.` : `${rule.id} is guidance: nothing is checked, so it has no mode.`);
    return;
  }
  if (await byHand(project, rule)) return;
  const yes = "Put on Trial";
  const detail = "It stops blocking for everyone who gets this file: tiffinai check and pull requests that run it no longer fail because of it. It still reports what it finds.";
  if ((await vscode.window.showWarningMessage(`Stop ${rule.id} from blocking?`, { modal: true, detail }, yes)) === yes) await setMode(app, project, rule, "trial");
}

async function blockRule(app: App, arg: unknown): Promise<void> {
  const found = await ruleFor(app, arg, (r) => r.mode === "trial", "Which rule should block?");
  if (!found) return;
  const { project, rule } = found;
  if (rule.mode !== "trial") {
    void tell("warning", rule.mode ? `${rule.id} blocks already.` : `${rule.id} is guidance: nothing is checked, so it can't block.`);
    return;
  }
  if (await byHand(project, rule)) return;
  const past = tried.get(triedKey(project, rule.id)), replayable = !RUNS_COMMAND.includes(rule.kind) && project.info?.git !== false;
  const look = "See What It Would Have Flagged", yes = "Make Blocking";
  const detail = [
    "A finding will then fail tiffinai check, and every pull request that runs it, for everyone who gets this file.",
    past ? `You tried it on past commits: it would have flagged ${past.flagged.toLocaleString("en-US")} of ${count(past.commits, "commit")}. If any of those were fine, make the rule narrower first.`
      : replayable ? "Look first at what it would have flagged in past commits: a rule that is wrong stops everyone."
      : RUNS_COMMAND.includes(rule.kind) ? "It runs a command, so it can't be tried on past commits. Check Changes shows what it finds now." : "This project is not in a git repository, so the rule can't be tried on past commits.",
  ].join("\n\n");
  const picked = await vscode.window.showWarningMessage(`Make ${rule.id} blocking?`, { modal: true, detail }, ...(replayable ? [look, yes] : [yes]));
  if (picked === look) await replay(app, project, rule, REPLAY_COMMITS);
  else if (picked === yes) await setMode(app, project, rule, "block");
}

/** With an engine before 0.15, a mode is changed by hand: says so, and opens the file at the place. */
async function byHand(project: Project, rule: RuleInfo): Promise<boolean> {
  if (supports(project, "rules/mode", "Changing a rule's mode from here")) return false;
  const editor = await openAt(project, rule.source), lines = editor?.document.getText().split(/\r?\n/) ?? [];
  const at = Math.max(lineOfSetting(lines, "enforce.mode"), lineOfSetting(lines, "enforce"));
  if (at > 0) await openAt(project, rule.source, at + 1);
  return true;
}

/** Change only the mode in a rule's file. The engine says how the file looks then; the editor makes the change. */
async function setMode(app: App, project: Project, rule: RuleInfo, mode: "block" | "trial"): Promise<void> {
  const uri = uriOf(project, rule.source);
  if (!uri) throw new Error(`${rule.source} is not a file of the project.`);
  const change = readModeChange(await project.request("rules/mode", { source: rule.source, mode }));
  if (!change.ok) {
    await openAt(project, rule.source);
    void tell("warning", change.error);
    return;
  }
  const written = await replaceText(uri, change.before, change.text);
  if (written !== "saved") {
    void tell("warning", written === "changed" ? `${rule.source} has changes that are not saved, so its mode was not changed. Save it and try again.` : `${rule.source} could not be saved, so look at it in the editor.`, { title: "Open the File", run: () => openAt(project, rule.source) });
    return;
  }
  await project.refresh();
  app.log(`${rule.id}: ${mode === "block" ? "made blocking" : "put on trial"}`);
  void tell("info", mode === "block" ? `${rule.id} blocks from now on. Commit ${rule.source}, and it does so for everyone.` : `${rule.id} is on trial: it reports, and blocks nothing.`);
  const page = pageOf(project, rule.id), past = shown.get(page), now = project.rule(rule.id);
  if (past && now) panelOf(`page:${page}`)?.post({ type: "page", model: replayPage(project, now, past) }); // its button is about the other mode now
}

// --- deleting -----------------------------------------------------------------------------------------------------

async function deleteRule(app: App, arg: unknown): Promise<void> {
  const found = await ruleFor(app, arg, undefined, "Which rule should be deleted?");
  if (!found) return;
  const { project, rule } = found, uri = uriOf(project, rule.source);
  if (!uri) throw new Error(`${rule.source} is not a file of the project.`);
  const about = rule.paths.length ? `in ${rule.paths.join(", ")}` : "in every file";
  const loses = rule.mode === "block" ? `Nothing will stop anyone from breaking it ${about}: this rule blocks today.` : rule.mode === "trial" ? `New lines ${about} are no longer checked for it.` : "Agents no longer get this text.";
  const yes = "Move to Trash", ever = "Delete Permanently";
  if ((await vscode.window.showWarningMessage(`Delete ${rule.source}?`, { modal: true, detail: `${loses}\n\nIf the file is committed, others keep the rule until you commit this.` }, yes)) !== yes) return;
  try {
    await vscode.workspace.fs.delete(uri, { useTrash: true });
  } catch (error) {
    app.log(`trash: ${(error as Error).message}`);
    if (!(await vscode.workspace.fs.stat(uri).then(() => true, () => false))) throw new Error(`${rule.source} is not there any more.`);
    if ((await vscode.window.showWarningMessage(`${rule.source} could not be moved to the trash. Delete it permanently?`, { modal: true, detail: "It can't be restored from the trash then." }, ever)) !== ever) return;
    await vscode.workspace.fs.delete(uri);
  }
  await project.refresh();
  void tell("info", `${rule.id} is deleted.`);
}

// --- past commits -------------------------------------------------------------------------------------------------

async function replayRule(app: App, arg: unknown): Promise<void> {
  const found = await ruleFor(app, arg, (r) => !!r.mode && !RUNS_COMMAND.includes(r.kind), "Which rule should be tried on past commits?");
  if (!found) return;
  const { project, rule } = found;
  if (!rule.mode || RUNS_COMMAND.includes(rule.kind)) {
    void tell("warning", rule.mode ? `${rule.id} runs a command, and commands can't be tried on past commits.` : `${rule.id} is guidance: nothing is checked, so there is nothing to try.`);
    return;
  }
  await replay(app, project, rule, REPLAY_COMMITS);
}

const pageOf = (project: Project, id: string) => `replay:${project.folder}:${id}`;

async function replay(app: App, project: Project, rule: RuleInfo, n: number): Promise<void> {
  if (app.checks.running(project)) { // one engine does both, and stopping one of them would stop the other
    void tell("warning", "Your changes are being checked. Try the rule on past commits when that is done.");
    return;
  }
  const result = await withProgress(`Trying ${rule.id} on the last ${n.toLocaleString("en-US")} commits`, (signal) => askReplay(project, rule.id, n, signal));
  if (!result.ok) {
    void tell("warning", result.error, { title: "Open Rule", run: () => openAt(project, rule.source) });
    return;
  }
  tried.set(triedKey(project, rule.id), { commits: result.commits, flagged: result.flaggedTotal });
  shown.set(pageOf(project, rule.id), result);
  const ref = refTo(project, { rule: rule.id }), start = (name: string) => () => vscode.commands.executeCommand(`tiffinai.${name}`, ref);
  showPage(app, pageOf(project, rule.id), replayPage(project, rule, result), {
    more: () => attempt(app, "The rule could not be tried on past commits", () => replay(app, project, project.rule(rule.id) ?? rule, MORE_COMMITS)),
    again: () => attempt(app, "The rule could not be tried on past commits", () => replay(app, project, project.rule(rule.id) ?? rule, n)),
    open: start("openRule"), edit: start("editRule"), block: start("blockRule"),
  }, { onClosed: () => shown.delete(pageOf(project, rule.id)) });
}

async function askReplay(project: Project, id: string, n: number, signal: AbortSignal): Promise<ReplayResult> {
  if (project.has("rules/replay")) return readReplay(await project.request("rules/replay", { id, n }, { role: "worker", timeoutMs: 300_000, signal }));
  // Before 0.15 the engine can't: the command itself can, and gives the same as JSON.
  const done = await project.runCli(["replay", "--json", "-n", String(n), "--", id], { signal, timeoutMs: 300_000 });
  if (done.code) return { ok: false, error: done.stderr.trim() || "The rule could not be tried on past commits." };
  try {
    return readReplay(JSON.parse(done.stdout));
  } catch (error) {
    throw error instanceof EngineError ? error : new EngineError(CODES.malformed, "tiffinai replay gave an answer this extension can't read.");
  }
}

function replayPage(project: Project, rule: RuleInfo, result: Replay): PageModel {
  const view = replayView(result), many = result.asked < MORE_COMMITS && result.commits >= result.asked;
  const actions: Action[] = [
    ...(rule.mode === "trial" ? [{ id: "block", label: "Make Blocking…", title: "asks first" }] : []), { id: "edit", label: "Edit Rule" }, { id: "open", label: "Open Rule File" },
    ...(many ? [{ id: "more", label: `Look at ${MORE_COMMITS.toLocaleString("en-US")} Commits` }] : []), { id: "again", label: "Run Again" },
  ];
  return {
    title: `${rule.id} on past commits`,
    lead: `What this rule would have said about past commits of ${project.name}, each checked on the lines it added. It is ${rule.mode === "block" ? "blocking" : "on trial"} now, and nothing was changed.`,
    state: { state: view.state, text: view.headline }, actions,
    sections: [
      { title: "What it found", badge: REPLAY_BADGE, blocks: [{ type: "stats", items: view.stats }] },
      ...(view.examples.length ? [{ title: "Commits it would have flagged", note: REPLAY_MEANS, blocks: [{ type: "rows" as const, rows: view.examples }, ...(view.more ? [{ type: "text" as const, text: view.more, muted: true }] : [])] }] : []),
      { title: "What this can't tell you", blocks: [{ type: "list", items: view.notes }] },
    ],
  };
}
