// Runs the checks: a file when it is saved or when asked, and the whole change when asked. Decides what a result may
// replace, and drops results that came too late. The engine reads files from disk, so an unsaved editor is never
// presented as checked.

import * as fs from "node:fs/promises";
import * as vscode from "vscode";
import { CODES, EngineError } from "../engine/client";
import { CheckReport, readReport } from "../engine/protocol";
import { ProjectManager } from "../workspace/manager";
import { Project } from "../workspace/project";
import { CheckQueue } from "./queue";

export const MAX_CHECK_BYTES = 2_000_000; // a bigger file is not checked as you save: Check Changes covers it
const MAX_RECHECKS = 50; // files checked again by themselves after a rule changed, or after another program wrote them

/** What is known about one file. */
export interface FileStatus {
  state: "checking" | "done" | "tooBig" | "failed";
  report?: CheckReport; // the last one that came back, also while it is checked again
  at: number; // when it did
  error: string;
  outdated: boolean; // the file was edited or a rule changed since
}

/** The last check of a project's change, or of files that were picked. */
export interface LastCheck {
  report?: CheckReport;
  at: number;
  state: "done" | "cancelled" | "failed";
  error: string;
  outdated: boolean;
  asked: ChangesOptions;
}

export interface ChangesOptions {
  /** Only these files, from the project's root. Rules about the whole change can't be checked then. */
  files?: string[];
  /** The branch or commit to compare with. Default: the project's main branch, as in `tiffinai check`. */
  base?: string;
}

interface PerProject {
  queue: CheckQueue;
  last?: LastCheck;
  running?: AbortController;
  began: number; // when the last check of the change that came to its end started
  written: Map<string, vscode.Uri>; // files that were written while the change is being checked
  rules: number; // goes up when the rules change
}

export class CheckService implements vscode.Disposable {
  private files = new Map<string, FileStatus>(); // by Uri
  private read = new Map<string, number>(); // when the version of a file was written that is checked, or was the last time
  private disposed = false;
  private perProject = new Map<Project, PerProject>();
  private changed = new vscode.EventEmitter<void>();
  /** A check started, ended or went out of date. */
  readonly onDidChange = this.changed.event;
  private subscriptions: vscode.Disposable[];

  constructor(private manager: ProjectManager, private log: (line: string) => void) {
    // Other programs write files too: an agent, a formatter, git.
    const disk = vscode.workspace.createFileSystemWatcher("**/*");
    const written = (uri: vscode.Uri) => void this.touched(uri);
    this.subscriptions = [
      disk, disk.onDidChange(written), disk.onDidCreate(written), disk.onDidDelete(written),
      vscode.workspace.onDidSaveTextDocument((doc) => this.written(doc.uri)),
      vscode.workspace.onDidChangeTextDocument((e) => { if (e.contentChanges.length) void this.edited(e.document); }),
      vscode.workspace.onDidCloseTextDocument((doc) => this.closed(doc.uri)),
      vscode.workspace.onDidDeleteFiles((e) => e.files.forEach((uri) => this.removed(uri))),
      vscode.workspace.onDidRenameFiles((e) => e.files.forEach(({ oldUri, newUri }) => this.renamed(oldUri, newUri))),
      manager.onDidChangeRules((project) => this.rulesChanged(project)),
      manager.onDidChange(() => this.dropClosed()),
    ];
  }

  private of(project: Project): PerProject {
    let own = this.perProject.get(project);
    if (!own) {
      const run = async (key: string) => {
        const uri = vscode.Uri.parse(key, true);
        await this.run(project, uri);
        if (!this.docOf(uri)) this.files.delete(key); // closed: its findings are kept, and nothing shows its status
      };
      own = { queue: new CheckQueue(run), began: 0, written: new Map(), rules: 0 };
      this.perProject.set(project, own);
    }
    return own;
  }

  /** The projects that a result is about: two open folders can be parts of the same checkout. */
  private sharing(project: Project): Project[] {
    return this.manager.projects.filter((p) => p === project || p.root === project.root);
  }

  private dropClosed(): void {
    let any = false;
    for (const [project, own] of this.perProject) {
      if (this.manager.projects.includes(project)) continue;
      any = true;
      own.queue.dispose();
      own.running?.abort();
      this.perProject.delete(project);
    }
    if (!any) return;
    for (const key of [...this.files.keys(), ...this.read.keys()]) {
      if (this.manager.forUri(vscode.Uri.parse(key, true))) continue;
      this.files.delete(key);
      this.read.delete(key);
    }
  }

  status(uri: vscode.Uri | undefined): FileStatus | undefined {
    return uri && this.files.get(uri.toString());
  }

  last(project: Project | undefined): LastCheck | undefined {
    return project && this.perProject.get(project)?.last;
  }

  /** Whether the project's change is being checked. */
  running(project: Project | undefined): boolean {
    return !!project && !!this.perProject.get(project)?.running;
  }

  cancel(project: Project | undefined): void {
    if (project) this.perProject.get(project)?.running?.abort();
  }

  // --- one file ------------------------------------------------------------------------------------------------

  /** A file was written, so what is known is about the version before: check it again, if saving a file does that. A
   * formatter or `git checkout` can write thousands: then only as many as MAX_RECHECKS, and the rest is marked. */
  private written(uri: vscode.Uri): void {
    const project = this.manager.forUri(uri), file = project?.rel(uri.fsPath);
    if (!project || !file) return;
    for (const p of this.sharing(project)) {
      const own = this.perProject.get(p);
      if (own?.running) own.written.set(uri.toString(), uri);
      if (own?.last) own.last.outdated = true;
    }
    if (file.startsWith(".context/")) return; // the manager watches the rule files
    this.outdate(uri);
    const known = this.docOf(uri) || this.sharing(project).some((p) => p.findings.of(file).length);
    if (!this.onSave(uri) || !known || (!this.docOf(uri) && this.of(project).queue.waiting >= MAX_RECHECKS)) {
      this.stale(project, file);
      this.changed.fire();
      return;
    }
    const delay = Math.min(5_000, Math.max(100, vscode.workspace.getConfiguration("tiffinai", uri).get<number>("checkOnSaveDelay", 400)));
    this.of(project).queue.schedule(uri.toString(), delay);
  }

  /** Something wrote a file, or deleted it. Only files that something is known about matter, and a write that VS Code
   * told us about already, or that a check has read since, is nothing new. When a folder is deleted, VS Code only tells
   * about the folder, so its files' folders count as known too. */
  private async touched(uri: vscode.Uri): Promise<void> {
    const project = this.manager.forUri(uri), file = project?.rel(uri.fsPath);
    if (!project || !file || file.startsWith(".context/")) return;
    const key = uri.toString(), all = this.sharing(project).map((p) => ({ p, own: this.perProject.get(p) }));
    const status = this.files.has(key);
    const inChange = all.some(({ p, own }) => (own?.last?.report && !own.last.outdated && places(own.last.report).has(fold(file))) || p.findings.has(file));
    if ((!status && !inChange) || this.perProject.get(project)?.queue.has(key)) return;
    const now = await stat(uri.fsPath);
    if (this.disposed || !this.manager.projects.includes(project)) return;
    if (now === "gone") this.removed(uri);
    else if (typeof now === "object" && now.file && now.mtimeMs !== this.read.get(key) && (status || all.some(({ own }) => now.mtimeMs > (own?.began ?? 0)))) this.written(uri);
  }

  /** The text in the editor changed: by typing, or because the file was written or put back and VS Code read it again. */
  private async edited(doc: vscode.TextDocument): Promise<void> {
    this.outdate(doc.uri);
    const project = this.manager.forUri(doc.uri);
    if (doc.isDirty || !project) return;
    const now = await stat(doc.uri.fsPath);
    if (typeof now !== "object" || doc.isDirty || this.disposed) return;
    const key = doc.uri.toString();
    if (now.mtimeMs !== this.read.get(key)) this.written(doc.uri);
    else if (this.manager.projects.includes(project) && this.onSave(doc.uri)) this.of(project).queue.schedule(key, 400); // undone: say again what is known
  }

  /** Check a file as it is on disk. Undefined if it could not be, or if it changed meanwhile. */
  checkFile(uri: vscode.Uri): Promise<CheckReport | undefined> {
    const project = this.manager.forUri(uri);
    if (!project) return Promise.resolve(undefined);
    this.perProject.get(project)?.queue.drop(uri.toString()); // this is the check it waits for
    return this.run(project, uri);
  }

  private async run(project: Project, uri: vscode.Uri): Promise<CheckReport | undefined> {
    const key = uri.toString(), old = this.files.get(key), own = this.of(project), rules = own.rules;
    const put = (status: Partial<FileStatus>) => {
      this.files.set(key, { state: "done", report: old?.report, at: old?.at ?? 0, error: "", outdated: true, ...status });
      this.changed.fire();
    };
    const failed = (error: string) => {
      put({ state: "failed", error });
      this.stale(project, project.rel(uri.fsPath));
      return undefined;
    };
    const before = await stat(uri.fsPath); // bytes, as on disk: the text's length would count an "é" as one
    if (!this.manager.projects.includes(project)) return undefined;
    if (before === "gone") {
      this.removed(uri);
      return undefined;
    }
    if (typeof before === "string") return failed(before);
    this.read.set(key, before.mtimeMs);
    if (before.size > MAX_CHECK_BYTES) {
      put({ state: "tooBig" });
      this.stale(project, project.rel(uri.fsPath));
      return undefined;
    }
    put({ state: "checking" });
    try {
      if (!(await project.ensure())) return this.manager.projects.includes(project) ? failed(project.problem || "The Tiffin AI engine is not running.") : this.leave(key);
      const report = readReport(await project.request("check/file", { path: uri.fsPath }, { timeoutMs: 30_000 }));
      // The engine follows links, and names the file by where it really is.
      const file = project.rel(await fs.realpath(uri.fsPath).catch(() => uri.fsPath)) || project.rel(uri.fsPath);
      const after = await stat(uri.fsPath);
      if (!this.manager.projects.includes(project)) return this.leave(key);
      if (!file) return failed(`${uri.fsPath} is not in ${project.root}, where tiffinai finds the project.`);
      if (typeof after === "string" || after.mtimeMs !== before.mtimeMs || after.size !== before.size) {
        put({ state: "done" }); // written again while it was checked: this result is about a version that is gone
        own.queue.schedule(key, 400);
        return undefined;
      }
      for (const p of this.sharing(project)) if (p === project || p.findings.of(file).length) p.findings.setFile(file, report);
      this.files.set(key, { state: "done", report, at: Date.now(), error: "", outdated: !!this.docOf(uri)?.isDirty || own.rules !== rules });
      this.changed.fire();
      return report;
    } catch (error) {
      if (!this.manager.projects.includes(project)) return this.leave(key);
      this.note(`check ${project.rel(uri.fsPath)}: ${(error as Error).message}`);
      return failed((error as Error).message);
    }
  }

  /** The project was closed while its file was checked. */
  private leave(key: string): undefined {
    this.files.delete(key);
    this.read.delete(key);
    return undefined;
  }

  private note(line: string): void {
    if (!this.disposed) this.log(line);
  }

  private docOf(uri: vscode.Uri): vscode.TextDocument | undefined {
    const key = uri.toString();
    return vscode.workspace.textDocuments.find((d) => d.uri.toString() === key);
  }

  private outdate(uri: vscode.Uri): void {
    const status = this.files.get(uri.toString());
    if (!status || status.outdated) return;
    status.outdated = true;
    this.changed.fire();
  }

  /** What was found in a file is about a version of it that is gone, and nobody checked the new one. */
  private stale(project: Project, file: string): void {
    if (file) for (const p of this.sharing(project)) p.findings.staleIn([file]);
  }

  /** A document was closed. If it was just saved, it is checked now: what was found in it is still in the list. */
  private closed(uri: vscode.Uri): void {
    if (this.docOf(uri)) return; // it is still open: only its language was changed
    const project = this.manager.forUri(uri);
    if (project) this.perProject.get(project)?.queue.hurry(uri.toString());
    if (this.files.delete(uri.toString())) this.changed.fire();
  }

  private removed(uri: vscode.Uri): void {
    const key = uri.toString();
    const project = this.manager.forUri(uri), file = project?.rel(uri.fsPath);
    if (project && file) {
      this.perProject.get(project)?.queue.drop(key);
      for (const p of this.sharing(project)) {
        const own = this.perProject.get(p);
        if (own?.running) own.written.set(key, uri);
        if (own?.last) own.last.outdated = true;
        p.findings.remove(file);
      }
    }
    this.read.delete(key);
    this.files.delete(key);
    this.changed.fire();
  }

  /** A file or folder has another name. What was found in it goes, and is looked for again under the new name. */
  private renamed(from: vscode.Uri, to: vscode.Uri): void {
    const project = this.manager.forUri(from), old = project?.rel(from.fsPath);
    const known = this.files.has(from.toString()) || !!this.docOf(to);
    const found = project && old ? project.findings.files.filter((f) => f.toLowerCase() === old.toLowerCase() || f.toLowerCase().startsWith(`${old.toLowerCase()}/`)) : [];
    this.removed(from);
    const again = new Map(found.map((f) => vscode.Uri.file(to.fsPath + f.slice((old as string).length))).concat(known ? [to] : []).map((uri) => [uri.toString(), uri]));
    for (const [key, uri] of again) {
      const now = this.manager.forUri(uri);
      if (now?.usable && this.onSave(uri)) this.of(now).queue.schedule(key, 400);
    }
  }

  private onSave(uri: vscode.Uri): boolean {
    return vscode.workspace.getConfiguration("tiffinai", uri).get<boolean>("checkOnSave", true);
  }

  /** The rules are not the ones the results came from: say so, and check the files that are open or had findings again. */
  private rulesChanged(project: Project): void {
    if (!this.manager.projects.includes(project)) return;
    const own = this.of(project);
    own.rules++;
    if (own.last) own.last.outdated = true;
    const open = vscode.workspace.textDocuments.filter((d) => this.manager.forUri(d.uri) === project && this.files.has(d.uri.toString())).map((d) => d.uri);
    for (const uri of open) this.outdate(uri);
    project.findings.markStale();
    this.changed.fire();
    if (!project.usable || !this.onSave(vscode.Uri.file(project.folder))) return;
    const found = project.findings.files.map((f) => project.abs(f)).filter((f): f is string => !!f).map((f) => vscode.Uri.file(f));
    const again = new Map([...open, ...found].map((uri) => [uri.toString(), uri]));
    [...again.keys()].slice(0, MAX_RECHECKS).forEach((key) => own.queue.schedule(key, 100));
  }

  // --- the whole change ------------------------------------------------------------------------------------------

  /** Check what the change adds, or only some files, as `tiffinai check` does. Runs the commands you allowed with
   * `tiffinai approve`, and no others. A second call while one runs gives undefined. */
  async checkChanges(project: Project, asked: ChangesOptions = {}, signal?: AbortSignal): Promise<LastCheck | undefined> {
    const own = this.of(project);
    if (own.running) return undefined;
    const abort = (own.running = new AbortController());
    const cancel = () => abort.abort();
    signal?.addEventListener("abort", cancel, { once: true });
    if (signal?.aborted) abort.abort();
    own.written.clear();
    const began = Date.now(), rules = own.rules;
    this.changed.fire();
    const end = (last: Partial<LastCheck>): LastCheck => {
      signal?.removeEventListener("abort", cancel);
      own.running = undefined;
      const result: LastCheck = { at: Date.now(), state: "done", error: "", outdated: own.rules !== rules, asked, ...last };
      const written = [...own.written.values()];
      own.written.clear();
      if (this.manager.projects.includes(project)) {
        own.last = result.state === "done" ? result : { ...result, report: own.last?.report, outdated: true };
        if (result.state === "done") own.began = began;
        for (const uri of result.state === "done" ? written : []) this.written(uri); // nobody knows which version of it this check saw
        this.changed.fire();
      }
      return result;
    };
    try {
      if (!(await project.ensure())) return end({ state: "failed", error: project.problem || "The Tiffin AI engine is not running." });
      const report = await this.changesReport(project, asked, abort.signal);
      if (this.manager.projects.includes(project)) {
        for (const p of this.sharing(project)) if (p === project || p.findings.all.length) p.findings.setChanges(report, asked.files);
      }
      return end({ report });
    } catch (error) {
      const e = error as EngineError;
      if (e.code === CODES.cancelled || abort.signal.aborted) return end({ state: "cancelled", error: "Cancelled." });
      this.note(`check: ${e.message}`);
      return end({ state: "failed", error: e.message });
    }
  }

  private async changesReport(project: Project, asked: ChangesOptions, signal: AbortSignal): Promise<CheckReport> {
    if (project.has("check/changes")) {
      const params = { runCommands: true, ...(asked.files ? { paths: asked.files } : {}), ...(asked.base ? { base: asked.base } : {}) };
      return readReport(await project.request("check/changes", params, { role: "worker", timeoutMs: 900_000, signal }));
    }
    // Before 0.15 the engine can't: the command itself can, and says the same as JSON.
    const args = ["check", "--format", "json", ...(asked.base ? ["--base", asked.base] : []), ...(asked.files ? ["--", ...asked.files] : [])];
    const done = await project.runCli(args, { signal, timeoutMs: 900_000 });
    if (done.code > 1 && !done.stdout.trim()) throw new EngineError(CODES.stopped, done.stderr.trim() || "Nothing was checked.");
    let raw: unknown;
    try {
      raw = JSON.parse(done.stdout);
    } catch {
      throw new EngineError(CODES.malformed, "tiffinai check gave an answer this extension can't read.");
    }
    return readReport(raw);
  }

  /** Check each file with findings again. Gives how many were, when it was stopped before the end fewer than there are. */
  async recheck(project: Project, signal?: AbortSignal): Promise<number> {
    let done = 0;
    for (const file of project.findings.files) {
      if (signal?.aborted) break;
      const path = project.abs(file);
      if (path) await this.checkFile(vscode.Uri.file(path));
      done++;
    }
    return done;
  }

  dispose(): void {
    this.disposed = true;
    for (const own of this.perProject.values()) {
      own.queue.dispose();
      own.running?.abort();
    }
    this.perProject.clear();
    vscode.Disposable.from(...this.subscriptions, this.changed).dispose();
  }
}

const fold = (file: string) => (process.platform === "win32" || process.platform === "darwin" ? file.toLowerCase() : file);
const known = new WeakMap<CheckReport, Set<string>>();

/** The files a check looked at, and the folders they are in. Asked for every file any program writes, so kept. */
function places(report: CheckReport): Set<string> {
  let all = known.get(report);
  if (!all) {
    all = new Set();
    for (const file of report.files) {
      for (let at = fold(file); at && !all.has(at); at = at.slice(0, Math.max(0, at.lastIndexOf("/")))) all.add(at);
    }
    known.set(report, all);
  }
  return all;
}

/** A file's size and time, "gone" if there is no such file, or what is wrong. */
async function stat(file: string): Promise<{ size: number; mtimeMs: number; file: boolean } | string> {
  try {
    const s = await fs.stat(file);
    return { size: s.size, mtimeMs: s.mtimeMs, file: s.isFile() };
  } catch (error) {
    const { code, message } = error as NodeJS.ErrnoException;
    return code === "ENOENT" || code === "ENOTDIR" ? "gone" : message;
  }
}
