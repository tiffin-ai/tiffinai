// The pages that are mostly to read: project health, insights, a context preview, a routing recommendation and the
// rules of the current file. This asks the engine and does what the buttons say; pagesModel.ts says what is on them.

import * as vscode from "vscode";
import { allFindings, App, attempt, DOCS, openAt, supports, tell, terminal, usable, withProgress } from "../app";
import { CODES, EngineError } from "../engine/client";
import { Health, Insights, readContext, readFileRules, readHealth, readInsights, readRoute } from "../engine/protocol";
import { projectFrom, refTo } from "../shared/refs";
import { Panel } from "../webview/host";
import { Handlers, PageModel, showPage } from "../webview/page";
import { Project } from "../workspace/project";
import { contextPage, fileRulesPage, healthPage, insightsPage, notePage, PERIODS, routePage } from "./pagesModel";

const run = (command: string, ...args: unknown[]) => vscode.commands.executeCommand(command, ...args);
const browse = (url: string) => vscode.env.openExternal(vscode.Uri.parse(url));

const ends = new Map<string, () => void>(); // what to clean up when a page closes or another takes its place

export interface LivePage {
  /** Draw it again where it is: an answer that comes late must not pull anyone back to it. */
  draw(model: PageModel): void;
  /** Still open, and not used for something else since. */
  readonly live: boolean;
}

export function livePage(app: App, id: string, first: PageModel, handlers: Handlers, onEnd: () => void = () => undefined): LivePage {
  ends.get(id)?.();
  ends.set(id, onEnd);
  const panel: Panel = showPage(app, id, first, handlers, { onClosed: () => { if (ends.get(id) === onEnd) ends.delete(id); onEnd(); } });
  const mine = panel.spec;
  const live = () => !panel.closed && panel.spec === mine;
  return { get live() { return live(); }, draw: (model) => { if (live()) panel.post({ type: "page", model }); } };
}

/** Ask the project's worker, for what can take a while. Cancel ends that process, but not while it also checks the
 * change: then its answer is only left unread, and it gets the time to finish that check first. */
export function askWorker(app: App, project: Project, method: string, params: Record<string, unknown>, signal: AbortSignal): Promise<unknown> {
  const busy = app.checks.running(project);
  const answer = project.request(method, params, { role: "worker", timeoutMs: busy ? 1_200_000 : 180_000, ...(busy ? {} : { signal }) });
  return new Promise((resolve, reject) => {
    const cancelled = () => reject(new EngineError(CODES.cancelled, "Cancelled."));
    if (signal.aborted) cancelled();
    signal.addEventListener("abort", cancelled, { once: true });
    answer.then(resolve, reject);
  });
}

/** Ask for a task. It is used for this one question and kept nowhere. */
function askTask(title: string, value = ""): Thenable<string | undefined> {
  return vscode.window.showInputBox({
    title, value, prompt: "The task, as you would give it to an agent. It stays on this computer and is not stored.", placeHolder: "Add pagination to the users endpoint",
    validateInput: (text) => (text.length > 20_000 ? "That is too long for a task." : undefined),
  }).then((text) => text?.trim() || undefined);
}

// --- project health -------------------------------------------------------------------------------------------

/** The project a page is about, also when its engine can't run. False: several are open and none was picked. */
async function anyProject(app: App): Promise<Project | undefined | false> {
  const project = await app.manager.pick(vscode.window.activeTextEditor?.document.uri);
  return project ?? (app.manager.projects.length ? false : undefined);
}

async function openHealth(app: App, documents: HealthDocuments, chosen?: Project): Promise<void> {
  const first = chosen ?? await anyProject(app);
  if (first === false) return;
  let project = first; // there may be none until the folder is trusted, and it may be closed while the page is open
  let health: Health | undefined, healthError = "", loading = false, seen = "";
  const looks = () => [vscode.workspace.isTrusted, app.manager.cli.path, app.manager.projects.length, project?.state, project?.engineVersion, project?.rules.length, Object.keys(project?.broken ?? {}).length].join("|");
  const model = () => healthPage({
    trusted: vscode.workspace.isTrusted, cli: app.manager.cli, cliVersion: app.manager.cliVersion, health, healthError: healthError || undefined,
    project: project && { name: project.name, state: project.state, problem: project.problem, engineVersion: project.engineVersion, broken: project.broken, commands: project.rules.filter((r) => r.command).length },
  });
  const load = async () => {
    if (loading) return;
    loading = true;
    if (!project || !app.manager.projects.includes(project)) project = app.manager.active;
    [health, healthError] = [undefined, ""];
    try {
      if (await project?.ensure()) health = readHealth(await project?.request("doctor/run"));
      else if (!project?.engineVersion) await app.manager.version(); // too old for an engine, but it has a version
    } catch (error) {
      healthError = (error as Error).message;
      app.log(`doctor: ${healthError}`);
    } finally {
      loading = false;
    }
    seen = looks();
    page.draw(model());
  };
  // Something was installed, set up or mended meanwhile: say so without being asked.
  const listener = app.manager.onDidChange(() => { if (!loading && looks() !== seen && project?.state !== "starting") void load(); });
  const page = livePage(app, `health:${project?.folder ?? ""}`, model(), {
    refresh: load,
    retry: () => run("tiffinai.retry").then(load),
    json: () => project && showHealthJson(documents, project),
    install: () => run("tiffinai.install"),
    setup: () => run("tiffinai.previewInit", project && refTo(project, {})),
    setting: () => run("workbench.action.openSettings", "tiffinai.executable"),
    trust: () => run("workbench.trust.manage"),
    folder: () => run("vscode.openFolder"),
    approve: () => run("tiffinai.approveCommands", project && refTo(project, {})),
    createRule: () => run("tiffinai.createRule", project && refTo(project, {})),
    suggest: () => run("tiffinai.suggestChecks", project && refTo(project, {})),
    docs: () => run("tiffinai.openDocs"),
    help: () => run("tiffinai.openTroubleshooting"),
    output: () => app.output.show(),
    open: (file) => project && openAt(project, file),
  }, () => listener.dispose());
  await load();
}

const JSON_SCHEME = "tiffinai-health";
/** The doctor's answers as documents that can't be edited or saved over something. */
class HealthDocuments implements vscode.TextDocumentContentProvider {
  private texts = new Map<string, string>();
  private changed = new vscode.EventEmitter<vscode.Uri>();
  readonly onDidChange = this.changed.event;

  provideTextDocumentContent(uri: vscode.Uri): string {
    return this.texts.get(uri.toString()) ?? JSON.stringify({ note: "This answer was not kept. Choose Tiffin AI: Show Project Health as JSON again." }, null, 2);
  }

  async show(name: string, text: string): Promise<void> {
    const uri = vscode.Uri.from({ scheme: JSON_SCHEME, path: `/Project health of ${name.replace(/[\\/:*?"<>|#]/g, "-")}.json` });
    this.texts.set(uri.toString(), text);
    this.changed.fire(uri);
    await vscode.window.showTextDocument(await vscode.workspace.openTextDocument(uri), { preview: true });
  }

  forget(uri: vscode.Uri): void {
    if (uri.scheme === JSON_SCHEME) this.texts.delete(uri.toString());
  }
}

async function showHealthJson(documents: HealthDocuments, project: Project): Promise<void> {
  await documents.show(project.name, JSON.stringify(await project.request("doctor/run"), null, 2));
}

// --- insights -------------------------------------------------------------------------------------------------

async function openInsights(app: App): Promise<void> {
  const project = await usable(app, vscode.window.activeTextEditor?.document.uri);
  if (!project || !supports(project, "insights/get", "Insights")) return;
  let days = 30, reading: AbortController | undefined, insights: Insights | undefined;
  const waiting = () => notePage("Insights", { text: `Reading the last ${days} days…`, detail: `${project.name}: adding up what Tiffin AI counted, and Claude Code's transcripts on this computer. With many sessions this can take a minute.` }, [{ id: "cancel", label: "Cancel" }]);
  const now = () => ({
    ...project.findings.counts(),
    checked: !!app.checks.last(project)?.report || vscode.workspace.textDocuments.some((d) => app.manager.forUri(d.uri) === project && !!app.checks.status(d.uri)?.report),
  });
  let shown = "";
  const show = (read: Insights) => {
    const current = now();
    shown = JSON.stringify(current);
    page.draw(insightsPage({ name: project.name, insights: read, now: current }));
  };
  const load = async () => {
    const mine = (reading = new AbortController());
    insights = undefined;
    page.draw(waiting());
    try {
      const read = readInsights(await askWorker(app, project, "insights/get", { days }, mine.signal));
      if (reading !== mine) return;
      insights = { ...read, days };
      show(insights);
    } catch (error) {
      if (reading !== mine) return;
      const e = error as EngineError, stopped = e.code === CODES.cancelled;
      if (!stopped) app.log(`insights: ${e.message}`);
      page.draw(notePage("Insights", stopped ? { text: "Cancelled, so there is nothing to show" } : { state: "problem", text: "The numbers could not be read", detail: e.message },
        [...PERIODS.map((d) => ({ id: "days", arg: String(d), label: `Last ${d} Days` })), ...(stopped ? [] : [{ id: "output", label: "Show Output" }])]));
    } finally {
      if (reading === mine) reading = undefined;
    }
  };
  // The findings on it are those of now, so they follow the checks; the counts are read when asked.
  const listener = app.manager.onDidChange(() => { if (insights && !reading && JSON.stringify(now()) !== shown) show(insights); });
  const page = livePage(app, `insights:${project.folder}`, waiting(), {
    days: (arg) => {
      const asked = PERIODS.find((d) => String(d) === arg);
      if (!asked || reading) return undefined;
      days = asked;
      return load();
    },
    refresh: () => (reading ? undefined : load()),
    cancel: () => reading?.abort(),
    setup: () => run("tiffinai.previewInit", refTo(project, {})),
    createRule: () => run("tiffinai.createRule", refTo(project, {})),
    replay: () => run("tiffinai.replayRule"),
    findings: () => run("tiffinai.showFindings"),
    check: () => run("tiffinai.checkContribution", refTo(project, {})),
    usage: () => terminal(app, project, "usage", ["labs", "report"]),
    countingOn: () => terminal(app, project, "count edits", ["settings", "rework", "on"]),
    measuring: () => browse(`${DOCS}/measuring`),
    output: () => app.output.show(),
  }, () => listener.dispose());
  await load();
}

async function showUsage(app: App): Promise<void> {
  const project = await usable(app, vscode.window.activeTextEditor?.document.uri);
  if (project) terminal(app, project, "usage", ["labs", "report"]);
}

// --- what an agent would get, and which model it would need -----------------------------------------------------

async function inspectContext(app: App, project?: Project, before = ""): Promise<void> {
  const where = project ?? (await usable(app, vscode.window.activeTextEditor?.document.uri));
  const task = where && (await askTask("Inspect Context", before));
  if (!where || !task) return;
  const read = async () => {
    const preview = readContext(await withProgress("Working out what an agent would get", (signal) => askWorker(app, where, "context/preview", { task }, signal)));
    return contextPage(task, preview, (rule) => where.rule(rule.id)?.source ?? "");
  };
  const page = livePage(app, `context:${where.folder}`, await read(), {
    another: () => attempt(app, "The context could not be previewed", () => inspectContext(app, where, task)),
    refresh: () => attempt(app, "The context could not be previewed", async () => page.draw(await read())),
    open: (file) => openAt(where, file.replace(/#.*$/, "")), // a section of an instruction file: its file
    install: () => run("tiffinai.install"),
  });
}

async function explainRouting(app: App, project?: Project, before = ""): Promise<void> {
  const where = project ?? (await usable(app, vscode.window.activeTextEditor?.document.uri));
  const task = where && (await askTask("Explain Routing Decision", before));
  if (!where || !task) return;
  const plan = readRoute(await withProgress("Looking at the task", (signal) => askWorker(app, where, "route/recommend", { task }, signal)));
  livePage(app, `route:${where.folder}`, routePage(task, plan), {
    another: () => attempt(app, "The task could not be looked at", () => explainRouting(app, where, task)),
    launch: () => run("tiffinai.launchClaude"),
  });
}

// --- the rules of the current file ------------------------------------------------------------------------------

async function showFileRules(app: App, arg: unknown): Promise<void> {
  const uri = arg instanceof vscode.Uri ? arg : vscode.window.activeTextEditor?.document.uri;
  if (!uri || uri.scheme !== "file") {
    void tell("info", uri ? "Save this file in the project first: rules go by a file's path." : "Open a file to see which rules are about it.", { title: "Open File", run: () => run("workbench.action.quickOpen") });
    return;
  }
  const project = await usable(app, uri);
  if (!project || !supports(project, "rules/forFile", "Showing the rules of a file")) return;
  if (!project.rel(uri.fsPath)) {
    void tell("info", "This file is not in an open project, so none of its rules are about it.");
    return;
  }
  const read = async () => {
    const answer = readFileRules(await project.request("rules/forFile", { path: uri.fsPath }));
    return fileRulesPage({
      file: answer.path || project.rel(uri.fsPath), rules: answer.rules, rule: (id) => project.rule(id), broken: project.broken,
      onSave: vscode.workspace.getConfiguration("tiffinai", uri).get<boolean>("checkOnSave", true),
    });
  };
  const again = () => attempt(app, "The rules of the file could not be read", async () => page.draw(await read()));
  const first = await read();
  const listener = app.manager.onDidChangeRules((changed) => { if (changed === project) void again(); });
  const page = livePage(app, "fileRules", first, {
    refresh: again,
    check: () => run("tiffinai.checkFile", uri),
    openFile: () => openAt(project, project.rel(uri.fsPath)),
    open: (file) => openAt(project, file),
    explain: (id) => { if (project.rule(id)) return run("tiffinai.explainRule", refTo(project, { rule: id })); return undefined; },
    approve: () => run("tiffinai.approveCommands"),
    createRule: () => run("tiffinai.createRule", refTo(project, {})),
    templates: () => run("tiffinai.browseTemplates"),
  }, () => listener.dispose());
}

export function register(app: App): void {
  const documents = new HealthDocuments();
  const command = (name: string, what: string, fn: (arg: unknown) => unknown) => vscode.commands.registerCommand(`tiffinai.${name}`, (arg: unknown) => attempt(app, what, () => fn(arg)));
  app.context.subscriptions.push(
    vscode.workspace.registerTextDocumentContentProvider(JSON_SCHEME, documents), vscode.workspace.onDidCloseTextDocument((doc) => documents.forget(doc.uri)),
    command("doctor", "Project health could not be shown", (arg) => openHealth(app, documents, projectFrom(app, arg))),
    command("doctorJson", "Project health could not be read", async () => {
      const project = await usable(app, vscode.window.activeTextEditor?.document.uri);
      if (project) await showHealthJson(documents, project);
    }),
    command("viewInsights", "Insights could not be shown", () => openInsights(app)),
    command("showUsage", "Usage could not be shown", () => showUsage(app)),
    command("inspectContext", "The context could not be previewed", () => inspectContext(app)),
    command("explainRouting", "The task could not be looked at", () => explainRouting(app)),
    command("showFileRules", "The rules of this file could not be read", (arg) => showFileRules(app, arg)),
  );
}
