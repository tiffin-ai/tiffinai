// "Suggest checks from instructions": the project's own coding agent reads CLAUDE.md, AGENTS.md and the like and drafts
// checks; the engine tests each draft (suggest/test); the developer decides. Tiffin AI has no model, and starts no agent
// by itself. The page is media/webview/suggest.js.

import * as fs from "node:fs/promises";
import * as path from "node:path";
import * as vscode from "vscode";
import { App, attempt, openAt, tell, terminal, usable } from "../app";
import { CODES, EngineError } from "../engine/client";
import { FULL_VERSION, older, onPath } from "../engine/locate";
import { readAdded, readSuggestBrief, readSuggestions, SuggestBrief, Suggestion } from "../engine/protocol";
import { count } from "../shared/util";
import { Project } from "../workspace/project";
import { openBuilder } from "./builder";
import { Message, openPanel, Panel } from "./host";
import { MAX_DRAFTS, readId, showSuggestion } from "./libraryModel";
import { projectForRules } from "./playground";

const COMMITS = 200;
const desks = new Map<string, Desk>();

export async function openSuggest(app: App, chosen?: Project): Promise<void> {
  const project = await usable(app, vscode.window.activeTextEditor?.document.uri, chosen);
  if (!project) return;
  if (!project.has("suggest/brief")) return olderEngine(app, project);
  const desk = new Desk(app, project);
  await desk.read();
  desks.get(project.folder)?.dispose();
  desks.set(project.folder, desk);
  const { onMessage, dispose } = desk;
  desk.panel = openPanel(app, { id: `suggest:${project.folder}`, title: "Suggest Checks", script: "suggest", onMessage, onClosed: dispose });
  desk.show();
}

/** 0.14 has the command, and not yet what this page shows. Before that there is neither. */
function olderEngine(app: App, project: Project): Promise<void> {
  const update = { title: "Update…", run: () => vscode.commands.executeCommand("tiffinai.install") };
  if (older(project.engineVersion, "0.14.0")) return tell("warning", `Suggestions need tiffinai 0.14 or later; this is ${project.engineVersion}. Everything else keeps working.`, update);
  return tell("info", `This page needs tiffinai ${FULL_VERSION} or later; this is ${project.engineVersion || "older"}. The command itself works: tiffinai suggest prints a request for your coding agent, which reads your instructions and drafts the checks.`,
    { title: "Run in Terminal", run: () => terminal(app, project, "suggest", ["suggest"]) }, update);
}

class Desk {
  panel?: Panel;
  private brief?: SuggestBrief;
  private file = ""; // the drafts to test: the agent's file, or one that was chosen
  private exists = false;
  private taken = false; // they were read for a test,
  private changedSince = false; // and changed after that
  private tested?: { text: string; suggestions: Suggestion[]; guidance: { quote: string; reason: string }[] };
  private running?: AbortController;
  private watcher?: vscode.Disposable;
  private listening: vscode.Disposable;
  private closed = false;

  constructor(private app: App, private project: Project) {
    this.listening = app.manager.onDidChangeRules((p) => { if (p === project) this.show(); }); // one was added, or taken out again
  }

  readonly dispose = (): void => {
    this.closed = true;
    this.running?.abort();
    this.watcher?.dispose();
    this.listening.dispose();
  };

  async read(): Promise<void> {
    this.brief = readSuggestBrief(await this.project.request("suggest/brief"));
    await this.use(this.file || this.brief.draftsFile);
  }

  /** Take this file for the drafts, and notice when it is written. It may be in the temporary folder: outside the project. */
  private async use(file: string): Promise<void> {
    let at = path.resolve(this.project.root, file);
    // Windows may name the temporary folder in its short form (C:\\Users\\SOMEON~1), which no change is reported for.
    if (!this.project.contains(at)) at = path.join(await fs.realpath(path.dirname(at)).catch(() => path.dirname(at)), path.basename(at));
    if (at !== this.file || !this.watcher) {
      this.file = at;
      this.watcher?.dispose();
      const watcher = vscode.workspace.createFileSystemWatcher(new vscode.RelativePattern(vscode.Uri.file(path.dirname(at)), path.basename(at).replace(/[[\]{}*?]/g, "?")));
      const look = () => void this.look(true);
      this.watcher = vscode.Disposable.from(watcher, watcher.onDidCreate(look), watcher.onDidChange(look), watcher.onDidDelete(look));
      if (this.closed) this.watcher.dispose();
    }
    await this.look(false);
  }

  private async look(changed: boolean): Promise<void> {
    this.exists = await fs.stat(this.file).then((s) => s.isFile(), () => false);
    if (changed) this.changedSince = this.taken && this.exists;
    this.show();
  }

  show(): void {
    const { brief, project, tested } = this;
    if (!brief || !this.panel || this.closed) return;
    const ids = new Set(project.rules.map((r) => r.id));
    this.panel.post({
      type: "state", project: project.name, files: brief.files, prompt: brief.prompt, claude: !!onPath("claude"), draftsFile: project.rel(this.file) || this.file,
      exists: this.exists, changed: this.changedSince,
      tested: tested && { commits: COMMITS, suggestions: tested.suggestions.map((s) => showSuggestion(s, ids)), guidance: tested.guidance },
    });
  }

  readonly onMessage = async (m: Message, panel: Panel): Promise<void> => {
    const draft = this.tested?.suggestions.find((s) => s.id === readId(m.id) && !s.problem);
    switch (m.type) {
      case "claude": return this.startClaude();
      case "openDrafts": return this.openDrafts();
      case "chooseDrafts": return this.choose();
      case "test": return this.test(panel);
      case "cancel": return this.running?.abort();
      case "createRule": return void (await vscode.commands.executeCommand("tiffinai.createRule"));
      case "again": return void (await attempt(this.app, "The instructions could not be read", async () => { await this.read(); }));
      case "source": {
        const known = [...(this.brief?.files.map((f) => f.path) ?? []), ...(this.tested?.suggestions.map((s) => s.source) ?? [])];
        const file = known.find((f) => f && f === readId(m.path));
        return void (file && (await openAt(this.project, file)));
      }
      case "accept": return draft && this.accept(draft, panel);
      case "edit": return draft && this.edit(draft);
      case "openRule": {
        const rule = draft && this.project.rule(draft.id);
        return void (rule && (await openAt(this.project, rule.source)));
      }
    }
  };

  /** Claude Code itself, in a terminal, with the request as one argument. Only when someone clicked for it. */
  private startClaude(): void {
    const claude = onPath("claude"), prompt = this.brief?.prompt;
    if (!claude || !prompt || prompt.startsWith("-")) return; // never an option in place of a request
    vscode.window.createTerminal({ name: "Claude Code: draft checks", shellPath: claude, shellArgs: [prompt], cwd: this.project.root }).show();
  }

  private async openDrafts(): Promise<void> {
    try {
      await vscode.window.showTextDocument(await vscode.workspace.openTextDocument(vscode.Uri.file(this.file)));
    } catch {
      void tell("warning", `${this.file} could not be opened. Has your agent written it?`);
      await this.look(false);
    }
  }

  private async choose(): Promise<void> {
    const [picked] = (await vscode.window.showOpenDialog({ title: "Choose the drafts your agent wrote", openLabel: "Use These Drafts", canSelectMany: false,
      filters: { JSON: ["json"] }, defaultUri: vscode.Uri.file(this.project.root) })) ?? [];
    if (!picked || picked.scheme !== "file") return;
    this.tested = undefined;
    this.taken = this.changedSince = false;
    await this.use(picked.fsPath);
  }

  /** The drafts are read here once, and the same text is tested and added: what was looked at is what is saved, whatever
   * is written to the file meanwhile. */
  private async test(panel: Panel): Promise<void> {
    this.running?.abort();
    const abort = (this.running = new AbortController());
    // Only the newest test says how it ended: the one it replaced was cancelled for it.
    const done = (error = "") => { if (this.running === abort) panel.post({ type: "testing", on: false, error }); };
    panel.post({ type: "testing", on: true, error: "", commits: COMMITS });
    try {
      const size = await fs.stat(this.file).then((s) => s.size, () => -1);
      if (size < 0) return done(`There are no drafts in ${this.file} yet.`);
      if (size > MAX_DRAFTS) return done(`This file is larger than ${count(MAX_DRAFTS / 1000, "kB", "kB")}, too much for a few dozen drafts. Is it the right one?`);
      this.taken = true;
      this.changedSince = false;
      const text = (await fs.readFile(this.file, "utf8")).replace(/^\uFEFF/, "");
      if (!text.trim()) return done("The file is empty. Your agent may still be writing it.");
      const result = readSuggestions(await this.project.request("suggest/test", { text, n: COMMITS }, { role: "worker", timeoutMs: 300_000, signal: abort.signal }));
      if (!result.ok) return done(result.error);
      this.tested = { text, suggestions: result.suggestions, guidance: result.guidance };
      this.show();
      done();
    } catch (error) {
      const { code, message } = error as EngineError;
      done(code === CODES.cancelled ? "Cancelled. No draft was tested." : code === CODES.timeout ? "This took longer than 5 minutes, so it was stopped. A pattern with a repetition inside a repetition is the usual reason." : message);
    } finally {
      if (this.running === abort) this.running = undefined;
    }
  }

  private async accept(s: Suggestion, panel: Panel): Promise<void> {
    if (!this.tested) return;
    const { text } = this.tested;
    if (!(await projectForRules(this.app, this.project))) return;
    const add = "Add on Trial";
    const noisy = s.noisy ? "\n\nIt would have fired often on past commits: look at those before you keep it." : "";
    const said = await vscode.window.showInformationMessage(`Add the rule ${s.id} to ${this.project.name}?`,
      { modal: true, detail: `It writes .context/rules/${s.id}.md, and nothing else. The rule starts on trial: it reports, and blocks nothing.${noisy}` }, add);
    if (said !== add) return;
    const added = readAdded(await this.project.request("suggest/add", { text, ids: [s.id] }));
    if (!added.ok) return panel.post({ type: "refused", id: s.id, error: added.error });
    await this.project.refresh();
    this.show();
    panel.post({ type: "added", id: s.id });
    if (added.saved[0]) await openAt(this.project, added.saved[0], null, { viewColumn: vscode.ViewColumn.Beside });
  }

  private async edit(s: Suggestion): Promise<void> {
    const project = s.rule && (await projectForRules(this.app, this.project));
    if (project && s.rule) await openBuilder(this.app, project, { fields: s.rule, from: `your agent's draft from ${s.source}` });
  }
}
