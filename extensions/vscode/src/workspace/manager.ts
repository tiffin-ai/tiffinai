// The projects of the open workspace: one for each folder on disk, each on its own. Knows which one a file belongs to,
// which one the developer is working in, where the tiffinai command is, and starts nothing in a folder that isn't trusted.

import * as path from "node:path";
import * as vscode from "vscode";
import { EngineClient } from "../engine/client";
import { locate, Lookup, versionOf } from "../engine/locate";
import { inside } from "../shared/util";
import { Project, ProjectState } from "./project";

/** What the views have to explain: something about the window, or the state of the project at hand. */
export type ViewState = "noFolder" | "virtual" | "untrusted" | ProjectState;

const STEPS = ["demo", "cli", "setup", "rule", "check"] as const;
export type Step = (typeof STEPS)[number];
const setContext = (key: string, value: unknown) => void vscode.commands.executeCommand("setContext", `tiffinai.${key}`, value);

export class ProjectManager implements vscode.Disposable {
  projects: Project[] = [];
  cli: Lookup = { path: undefined, problem: "missing", setting: "" };
  cliVersion = "";
  private current?: Project;
  private subscriptions: vscode.Disposable[] = [];
  private perProject = new Map<Project, vscode.Disposable>();
  private changed = new vscode.EventEmitter<void>();
  /** Anything about any project changed: its state, rules or findings, or which one is at hand. */
  readonly onDidChange = this.changed.event;
  private rulesChanged = new vscode.EventEmitter<Project>();
  /** A rule file was written, added, renamed or deleted, by whatever program, and the rules were read again. */
  readonly onDidChangeRules = this.rulesChanged.event;
  private coalesced?: NodeJS.Timeout;
  private steps = new Map<Step, boolean>(); // of the walkthrough: which are done
  private guided = false; // the walkthrough was opened from here, and knows of the steps done before
  private disposed = false;
  private log: (line: string) => void;

  constructor(log: (line: string) => void) {
    this.log = (line) => { if (!this.disposed) log(line); }; // an engine can say something while it ends, and then there is nowhere to write it
    this.subscriptions.push(
      vscode.workspace.onDidChangeWorkspaceFolders(() => { this.sync(); if (this.active?.state === "idle") void this.active.ensure(); }),
      vscode.workspace.onDidGrantWorkspaceTrust(() => { this.sync(); void this.active?.ensure(); }),
      vscode.window.onDidChangeActiveTextEditor((editor) => { if (editor) this.use(this.forUri(editor.document.uri)); }),
      vscode.workspace.onDidChangeConfiguration((e) => { if (e.affectsConfiguration("tiffinai.executable")) void this.retry(); }),
    );
    this.look();
    this.sync();
  }

  /** A step of the walkthrough is done, or not any more. VS Code ticks a step only when its context key turns true while
   * the walkthrough is open, so what was done before is told again when it opens. */
  step(step: Step, done = true): void {
    const before = this.steps.get(step);
    this.steps.set(step, done);
    if (done && (this.guided || before === false || step === "demo" || step === "check")) setContext(`step.${step}`, true);
  }

  async showSteps(open: () => Thenable<unknown>): Promise<void> {
    for (const step of STEPS) setContext(`step.${step}`, false);
    await open();
    await new Promise((resolve) => setTimeout(resolve, 1_200)); // it listens a moment after it is shown
    this.guided = true;
    for (const [step, done] of this.steps) if (done) setContext(`step.${step}`, true);
  }

  /** What the views should explain right now. */
  get state(): ViewState {
    const folders = vscode.workspace.workspaceFolders ?? [];
    if (!folders.length) return "noFolder";
    if (!folders.some((f) => f.uri.scheme === "file")) return "virtual";
    if (!vscode.workspace.isTrusted) return "untrusted";
    return this.active?.state ?? "idle";
  }

  /** The project of the file being edited, else the last one that was used, else the first. */
  get active(): Project | undefined {
    return this.current ?? this.projects[0];
  }

  use(project: Project | undefined): void {
    if (!project || project === this.current) return;
    this.current = project;
    if (project.state === "idle") void project.ensure();
    this.notify();
  }

  /** The project a file belongs to: the innermost open folder it is in. */
  forUri(uri: vscode.Uri | undefined): Project | undefined {
    if (uri?.scheme !== "file") return undefined;
    const own = this.projects.filter((p) => inside(p.folder, uri.fsPath)).sort((a, b) => b.folder.length - a.folder.length)[0];
    return own ?? this.projects.find((p) => p.contains(uri.fsPath));
  }

  /** The project a command is about: the one of ``uri``, the only one, the one being edited, or the one that is picked. */
  async pick(uri?: vscode.Uri, ask = false): Promise<Project | undefined> {
    const own = this.forUri(uri);
    if (own) return own;
    if (this.projects.length < 2) return this.projects[0];
    const editing = this.forUri(vscode.window.activeTextEditor?.document.uri);
    if (editing && !ask) return editing;
    const picked = await vscode.window.showQuickPick(this.projects.map((p) => ({ label: p.name, description: p.folder, project: p })), { placeHolder: "Which project?" });
    if (picked) this.use(picked.project);
    return picked?.project;
  }

  /** Look for the tiffinai command again. True if there is one. */
  private look(): boolean {
    this.cli = locate(vscode.workspace.getConfiguration("tiffinai").get<string>("executable", ""));
    this.cliVersion = "";
    return !!this.cli.path;
  }

  /** The version of the command, asked once: also of one that is too old to have an engine. */
  async version(): Promise<string> {
    const { path } = this.cli;
    if (path && !this.cliVersion && vscode.workspace.isTrusted) {
      const version = await versionOf(path);
      if (path !== this.cli.path) return this.version(); // another one was found meanwhile
      this.cliVersion = version;
    }
    return this.cliVersion;
  }

  /** Look for the command again and start every project that was in use. */
  async retry(): Promise<boolean> {
    const found = this.look();
    if (vscode.workspace.isTrusted) await Promise.all(this.projects.filter((p) => p === this.active || p.state !== "idle").map((p) => p.retry()));
    this.notify();
    return found && !!this.active?.usable;
  }

  /** After something was installed: if the command was missing or too old, see whether it is there now. */
  async lookAgain(): Promise<void> {
    if (this.projects.some((p) => p.state === "noCli" || p.state === "incompatible") || (!this.projects.length && !this.cli.path)) {
      if (this.look()) await this.retry();
    }
  }

  private sync(): void {
    const folders = vscode.workspace.isTrusted ? (vscode.workspace.workspaceFolders ?? []).filter((f) => f.uri.scheme === "file") : [];
    const same = (a: string, b: string) => (process.platform === "win32" ? a.toLowerCase() === b.toLowerCase() : a === b);
    for (const project of this.projects.filter((p) => !folders.some((f) => same(f.uri.fsPath, p.folder)))) this.close(project);
    for (const folder of folders) if (!this.projects.some((p) => same(p.folder, folder.uri.fsPath))) this.open(folder);
    this.projects.sort((a, b) => folders.findIndex((f) => same(f.uri.fsPath, a.folder)) - folders.findIndex((f) => same(f.uri.fsPath, b.folder)));
    this.use(this.forUri(vscode.window.activeTextEditor?.document.uri));
    this.notify();
  }

  private open(folder: vscode.WorkspaceFolder): void {
    const project = new Project(folder.name, folder.uri.fsPath, {
      client: (cwd, role, notify) => this.cli.path ? new EngineClient(this.cli.path, cwd, notify, (line) => this.log(`[${folder.name}${role === "main" ? "" : `, ${role}`}] ${line}`)) : undefined,
      executable: () => this.cli.path,
      log: this.log,
    });
    const parts: vscode.Disposable[] = [project.onDidChange(() => this.notify()), project.findings.onDidChange(() => this.notify())];
    let watched = "";
    let rules: vscode.Disposable | undefined;
    let timer: NodeJS.Timeout | undefined;
    const watch = () => {
      if (project.root === watched) return;
      watched = project.root;
      rules?.dispose();
      const watcher = vscode.workspace.createFileSystemWatcher(new vscode.RelativePattern(vscode.Uri.file(project.root), ".context/**"));
      const again = () => {
        clearTimeout(timer);
        timer = setTimeout(() => {
          if (project.state === "idle") return;
          void project.refresh().then(() => { if (this.projects.includes(project)) this.rulesChanged.fire(project); });
        }, 300);
      };
      rules = vscode.Disposable.from(watcher, watcher.onDidChange(again), watcher.onDidCreate(again), watcher.onDidDelete(again));
    };
    watch();
    parts.push(project.onDidChange(watch), { dispose: () => { clearTimeout(timer); rules?.dispose(); } });
    this.projects.push(project);
    this.perProject.set(project, vscode.Disposable.from(...parts));
  }

  private close(project: Project): void {
    this.perProject.get(project)?.dispose();
    this.perProject.delete(project);
    this.projects = this.projects.filter((p) => p !== project);
    if (this.current === project) this.current = undefined;
    project.dispose();
  }

  /** Tell the views, once for a burst of changes, and set what the menus and welcome views depend on. */
  private notify(): void {
    if (this.coalesced || this.disposed) return;
    this.coalesced = setTimeout(() => {
      this.coalesced = undefined;
      const p = this.active;
      const set = setContext;
      this.step("cli", !!this.cli.path);
      this.step("setup", !!p?.info?.initialized);
      this.step("rule", !!p?.checks.length);
      set("state", this.state);
      set("cliFound", !!this.cli.path);
      set("initialized", !!p?.info?.initialized);
      set("hasChecks", !!p?.checks.length);
      set("hasFindings", this.projects.some((x) => x.findings.all.length));
      set("multiRoot", this.projects.length > 1);
      set("showProject", this.projects.some((x) => ["noRules", "noChecks", "ready"].includes(x.state)));
      this.changed.fire();
    }, 30);
  }

  dispose(): void {
    this.disposed = true;
    clearTimeout(this.coalesced);
    for (const project of [...this.projects]) this.close(project);
    vscode.Disposable.from(...this.subscriptions, this.changed, this.rulesChanged).dispose();
  }
}

/** A rule's or finding's file as a Uri, or undefined if its name would leave the project. */
export function uriOf(project: Project, rel: string): vscode.Uri | undefined {
  const file = project.abs(rel);
  return file ? vscode.Uri.file(path.normalize(file)) : undefined;
}
