// The rule templates, as the engine lists them (templates/list): there is no second list of them here. The page is
// media/webview/templates.js; it only names a template, and what is written is what the engine sent.

import * as vscode from "vscode";
import { App, attempt, openAt, supports, tell } from "../app";
import { readDraft, readSaved, readTemplates, TemplateInfo } from "../engine/protocol";
import { Project } from "../workspace/project";
import { openBuilder } from "./builder";
import { Message, openPanel, Panel } from "./host";
import { nameOf, NO_FILES_YET, readId, showTemplate, startOfTemplate } from "./libraryModel";
import { openPlayground, projectForRules } from "./playground";
import { sandbox, trusted } from "./sandbox";

let shelf: Shelf | undefined;

export async function openTemplates(app: App): Promise<void> {
  if (!trusted()) return;
  const next = new Shelf(app);
  if (!(await next.read())) return next.dispose();
  shelf?.dispose();
  shelf = next;
  const { onMessage, dispose } = next;
  next.panel = openPanel(app, { id: "templates", title: "Rule Templates", script: "templates", onMessage, onClosed: dispose });
  next.show();
}

class Shelf {
  panel?: Panel;
  private templates: TemplateInfo[] = [];
  private project?: Project; // whose files and rules the page speaks of; none: only the templates themselves
  private listening: vscode.Disposable;
  private state = "";

  constructor(private app: App) {
    const { manager } = app;
    // A rule that was added or deleted changes what is "in this project"; so does setting it up.
    this.listening = vscode.Disposable.from(
      manager.onDidChangeRules((project) => { if (project === this.project) void this.again(); }),
      manager.onDidChange(() => { if (this.panel && this.now() !== this.state) void this.again(); }),
    );
  }

  readonly dispose = (): void => this.listening.dispose();

  private now(): string {
    const p = this.project ?? this.app.manager.active;
    return p ? `${p.folder} ${p.usable} ${p.info?.initialized}` : "";
  }

  /** Ask for the templates: in the project if its engine answers, for what fits its files, else in a folder of our own.
   * Also in a project that isn't set up, if git can list its files: walking any other folder could take minutes. */
  async read(quiet = false): Promise<boolean> {
    const at = this.project ?? this.app.manager.active;
    this.project = at && (await at.ensure()) && (at.info?.initialized || at.info?.git) ? at : undefined;
    const engine = this.project ?? (await sandbox(this.app, "templates/list", quiet));
    if (!engine || !supports(engine, "templates/list", "The template library")) return false;
    this.templates = readTemplates(await engine.request("templates/list"));
    this.state = this.now();
    return true;
  }

  private async again(): Promise<void> {
    await attempt(this.app, "The templates could not be read again", async () => { if (await this.read(true)) this.show(); });
  }

  show(): void {
    const open = this.project ?? this.app.manager.active;
    this.panel?.post({ type: "templates", open: open?.name ?? "", project: this.project?.name ?? "", ready: !!open?.info?.initialized,
      templates: this.templates.map((t) => showTemplate(t, !!this.project)) });
  }

  readonly onMessage = async (m: Message, panel: Panel): Promise<void> => {
    if (m.type === "playground") return void (await openPlayground(this.app));
    if (m.type === "setup") return void (await vscode.commands.executeCommand("tiffinai.initProject"));
    const id = readId(m.id), template = this.templates.find((t) => t.id === id);
    if (!template) return;
    switch (m.type) {
      case "test": return void (await openPlayground(this.app, startOfTemplate(template), { project: this.project, run: true }));
      case "customize": return this.customize(template);
      case "draft": return void (await this.draft(template, panel));
      case "save": return this.save(template, panel);
      case "open": {
        const rule = this.project?.rule(template.inProject);
        if (this.project && rule) await openAt(this.project, rule.source);
      }
    }
  };

  private async customize(t: TemplateInfo): Promise<void> {
    const project = await projectForRules(this.app, this.project);
    if (project) await openBuilder(this.app, project, { fields: { ...t.rule, trial: true }, example: { before: t.before, after: { ...t.before, ...t.bad } },
      from: `the template ${nameOf(t.id)}` });
  }

  /** The file it would write, to look at before anything is asked. */
  private async draft(t: TemplateInfo, panel: Panel): Promise<Project | undefined> {
    const project = await projectForRules(this.app, this.project);
    if (!project) return undefined;
    const d = readDraft(await project.request("rules/draft", { ...t.rule, trial: true }));
    const none = d.ok && d.files && !d.files.matched ? NO_FILES_YET : "";
    panel.post({ type: "drafted", id: t.id, project: project.name, none, ...(d.ok ? { ok: true, path: d.path, text: d.text, warnings: d.warnings } : { ok: false, error: d.error }) });
    return d.ok ? project : undefined;
  }

  private async save(t: TemplateInfo, panel: Panel): Promise<void> {
    const project = await this.draft(t, panel); // again: the project may have changed since it was shown
    if (!project) return;
    const add = "Add on Trial";
    const none = t.matches || project !== this.project ? "" : `\n\n${NO_FILES_YET}`;
    const said = await vscode.window.showInformationMessage(`Add the rule ${t.id} to ${project.name}?`,
      { modal: true, detail: `It writes .context/rules/${t.id}.md, and nothing else. The rule starts on trial: it reports, and blocks nothing.${none}` }, add);
    if (said !== add) return;
    const saved = readSaved(await project.request("rules/save", { ...t.rule, trial: true }));
    if (!saved.ok) return panel.post({ type: "drafted", id: t.id, project: project.name, none: "", ok: false, error: saved.error });
    await project.refresh();
    await this.again();
    panel.post({ type: "added", id: t.id, path: saved.path });
    await openAt(project, saved.path, null, { viewColumn: vscode.ViewColumn.Beside });
    void tell("info", `${t.id} is on trial in ${project.name}. It checks new lines, and blocks nothing.`);
  }
}
