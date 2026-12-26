// The Project Rules view: every rule by what it does, with a filter for when there are many. Which rules are about the
// file in the editor is asked of the engine: globs are matched in one place only.

import * as vscode from "vscode";
import { App, attempt, supports, tell } from "../app";
import { readFileRules } from "../engine/protocol";
import { Emitter } from "../shared/event";
import { Project } from "../workspace/project";
import { FilterChoice, filterChoices, isFiltered, RuleFilter, rulesTree } from "./model";
import { projectFacts, RowTree, watch } from "./overview";

/** Someone asked to read everything again: for what a view keeps for a while. */
export const refreshed = new Emitter<void>();

interface About {
  folder: string;
  rel: string;
  ids: ReadonlySet<string>;
  error?: string;
}

type Item = vscode.QuickPickItem & { next?: RuleFilter };

/** Ask for one thing to filter by. What is typed can be searched for as it is, or narrows the choices. */
function choose(choices: FilterChoice[], now: RuleFilter): Promise<RuleFilter | undefined> {
  return new Promise((resolve) => {
    const pick = vscode.window.createQuickPick<Item>();
    let chosen: RuleFilter | undefined;
    const items = (typed: string): Item[] => {
      const out: Item[] = [];
      if (typed) out.push({ label: `$(search) Rules With “${typed}”`, description: "in the id, text, paths or owner", alwaysShow: true, next: { ...now, text: typed } });
      if (now.text) out.push({ label: `$(search) “${now.text}”`, description: "on, choose to take it out", next: { ...now, text: undefined } });
      let section = "";
      for (const c of choices) {
        if (c.section !== section) out.push({ label: (section = c.section), kind: vscode.QuickPickItemKind.Separator });
        out.push({ label: `$(${c.icon}) ${c.label}`, description: c.description, next: c.next });
      }
      if (isFiltered(now)) out.push({ label: "", kind: vscode.QuickPickItemKind.Separator }, { label: "$(clear-all) Clear Rule Filter", next: {} });
      return out;
    };
    pick.title = "Filter Rules";
    pick.placeholder = "Type to search the rules, or choose what to show";
    pick.matchOnDescription = true;
    pick.items = items("");
    pick.onDidChangeValue((value) => { pick.items = items(value.trim()); });
    pick.onDidAccept(() => {
      chosen = pick.selectedItems[0]?.next;
      pick.hide();
    });
    pick.onDidHide(() => {
      pick.dispose();
      resolve(chosen);
    });
    pick.show();
  });
}

export function register(app: App): void {
  const { manager } = app;
  let filter: RuleFilter = {};
  let about: About | undefined; // the rules about the file in the editor, while the filter needs them
  let asked = 0;
  const seen = () => rulesTree(manager.projects.map((p) => projectFacts(app, p)), filter, about);
  const tree = new RowTree(app, () => seen().nodes);
  const view = vscode.window.createTreeView("tiffinai.rules", { treeDataProvider: tree });

  const update = () => {
    view.message = isFiltered(filter) ? seen().message || undefined : undefined;
    tree.draw();
  };
  const current = (): { project: Project; rel: string; path: string } | undefined => {
    const uri = vscode.window.activeTextEditor?.document.uri, project = manager.forUri(uri), rel = uri && project?.rel(uri.fsPath);
    return uri && project && rel ? { project, rel, path: uri.fsPath } : undefined;
  };
  /** Ask which rules are about the file in the editor. Without one (a panel has the focus) the last file stays. */
  const follow = async () => {
    const file = current();
    if (!filter.file || !file) return;
    const mine = ++asked, base = { folder: file.project.folder, rel: file.rel };
    let next: About;
    try {
      if (!(await file.project.ensure())) return;
      const read = readFileRules(await file.project.request("rules/forFile", { path: file.path }));
      next = { ...base, ids: new Set(read.rules.filter((r) => r.applies).map((r) => r.id)) };
    } catch (error) {
      app.log(`rules about ${file.rel}: ${(error as Error).message}`);
      next = { ...base, ids: new Set(), error: (error as Error).message };
    }
    if (mine !== asked) return; // another file is in the editor by now
    about = next;
    update();
  };
  const set = async (next: RuleFilter) => {
    filter = Object.fromEntries(Object.entries(next).filter(([, value]) => value)) as RuleFilter;
    void vscode.commands.executeCommand("setContext", "tiffinai.rulesFiltered", isFiltered(filter));
    if (filter.file) await follow();
    else about = undefined;
    update();
  };

  const filterRules = async () => {
    const projects = manager.projects.filter((p) => p.usable), rules = projects.flatMap((p) => p.rules);
    const broken = Object.fromEntries(projects.flatMap((p) => Object.entries(p.broken).map(([source, why]) => [`${p.folder}/${source}`, why])));
    if (!rules.length && !Object.keys(broken).length) {
      await tell("info", "There are no rules to filter yet.", { title: "Create Rule", run: () => vscode.commands.executeCommand("tiffinai.createRule") });
      return;
    }
    const file = current(), next = await choose(filterChoices(rules, broken, filter, file?.rel), filter);
    if (!next) return;
    if (next.file && !filter.file && file && !supports(file.project, "rules/forFile", "Showing only the rules about a file")) return;
    await set(next);
    await vscode.commands.executeCommand("tiffinai.rules.focus");
  };

  /** Read everything again. A project whose engine is not there is looked for again too. */
  const refresh = async () => {
    if (manager.projects.some((p) => p.state === "noCli" || p.state === "incompatible")) await manager.retry();
    else await Promise.all(manager.projects.map((p) => (p.state === "failed" ? p.retry() : p.state === "idle" ? undefined : p.refresh())));
    refreshed.fire();
    await follow();
    update();
  };

  app.context.subscriptions.push(
    view, tree, watch(app, update),
    vscode.window.onDidChangeActiveTextEditor(() => void follow()),
    manager.onDidChangeRules(() => void follow()),
    vscode.commands.registerCommand("tiffinai.filterRules", () => attempt(app, "The rules could not be filtered", filterRules)),
    vscode.commands.registerCommand("tiffinai.clearRuleFilter", () => attempt(app, "The filter could not be cleared", () => set({}))),
    vscode.commands.registerCommand(
      "tiffinai.refreshRules",
      () => attempt(app, "The rules could not be read again", () => vscode.window.withProgress({ location: { viewId: "tiffinai.overview" } }, refresh))
    ),
  );
  void vscode.commands.executeCommand("setContext", "tiffinai.rulesFiltered", false);
  update();
}
