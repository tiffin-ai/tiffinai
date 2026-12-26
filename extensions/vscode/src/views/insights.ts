// The Insights view: a few numbers about the project in use, from the engine's own measurements. Reading them takes a
// moment, so it happens only when the view is open, in the background, and not again for some minutes.

import * as vscode from "vscode";
import { App } from "../app";
import { CODES, EngineError } from "../engine/client";
import { FULL_VERSION } from "../engine/locate";
import { Insights, readInsights } from "../engine/protocol";
import { short } from "../shared/util";
import { Project } from "../workspace/project";
import { insightNodes, Node } from "./model";
import { RowTree, watch } from "./overview";
import { refreshed } from "./rules";

const DAYS = 30;
const FRESH_MS = 10 * 60_000;
// The engine that reads them also runs the checks of the whole change, one thing at a time, and one that takes too long
// is ended. So this waits as long as such a check may take, rather than end it.
const PATIENCE_MS = 900_000;

interface Known {
  at: number;
  reading?: boolean;
  insights?: Insights;
  error?: string;
}

export function register(app: App): void {
  const { manager } = app;
  const known = new Map<string, Known>(); // by folder

  const rows = (): Node[] => {
    const project = manager.active;
    if (!project?.usable) return [{ id: "wait", label: "No project is ready", icon: "info", action: { command: "tiffinai.overview.focus" } }];
    if (!project.has("insights/get")) {
      return [{
        id: "old", label: `Needs tiffinai ${FULL_VERSION}`, description: project.engineVersion ? `this is ${project.engineVersion}` : "",
        icon: "cloud-download", tooltip: [{ text: "Update tiffinai to see its numbers here. Until then, tiffinai rework shows some of them in a terminal." }],
        action: { command: "tiffinai.install" },
      }];
    }
    const own = known.get(project.folder);
    if (own?.insights) return insightNodes(own.insights);
    if (own?.error) return [{
      id: "error", label: "The numbers could not be read", description: short(own.error, 120), icon: "warning",
      tooltip: [{ text: own.error }, { text: "Choose this row to try again." }], action: { command: "tiffinai.refreshRules" },
    }];
    return [{ id: "reading", label: "Reading the numbers…", icon: "loading~spin" }];
  };
  const tree = new RowTree(app, rows);
  const view = vscode.window.createTreeView("tiffinai.insights", { treeDataProvider: tree });
  view.description = `last ${DAYS} days`;

  const read = async (project: Project) => {
    const own = known.get(project.folder);
    if (own?.reading || (own && Date.now() - own.at < FRESH_MS)) return;
    known.set(project.folder, { ...own, at: own?.at ?? 0, reading: true });
    let next: Known;
    try {
      next = { at: Date.now(), insights: readInsights(await project.request("insights/get", { days: DAYS }, { role: "worker", timeoutMs: PATIENCE_MS })) };
    } catch (error) {
      const e = error as EngineError;
      app.log(`insights: ${e.message}`);
      // A cancelled check ends the engine that was reading them: then they are read the next time they are looked at.
      next = e.code === CODES.cancelled ? { at: 0, insights: own?.insights } : { at: Date.now(), insights: own?.insights, error: e.message };
    }
    if (!manager.projects.includes(project)) known.delete(project.folder);
    else known.set(project.folder, next);
    tree.draw();
  };
  let shown: string | undefined;
  const update = () => {
    const project = manager.active;
    if (view.visible && project?.usable && project.has("insights/get") && !app.checks.running(project)) void read(project);
    const title = `last ${DAYS} days${manager.projects.length > 1 && project ? `, ${project.name}` : ""}`;
    if (view.description !== title) view.description = title;
    const key = `${project?.folder}|${project?.state}`;
    if (key !== shown) tree.draw();
    shown = key;
  };
  app.context.subscriptions.push(
    view, tree, watch(app, update), view.onDidChangeVisibility(update),
    manager.onDidChangeRules((project) => known.delete(project.folder)),
    refreshed.event(() => { known.clear(); tree.draw(); update(); }),
    { dispose: () => known.clear() },
  );
}
