// The frame every webview panel gets: a page with nothing remote, scripts only with this page's nonce, files only from
// media/webview, and messages that are checked before anything happens. The pages build everything as text nodes, so
// what a project, a rule or an agent wrote is never markup.

import * as vscode from "vscode";
import { App } from "../app";
import { Message, panelHtml, readMessage } from "./html";

export { Message, panelHtml, readMessage } from "./html";
export type Script = "page" | "builder" | "playground" | "templates" | "suggest";

export interface PanelSpec {
  /** One panel for each id: opening it again shows the same one, with the new handlers. */
  id: string;
  title: string;
  script: Script;
  /** What the page may ask. The page is not trusted: check every value. "ready" and "copy" are handled here. */
  onMessage: (message: Message, panel: Panel) => unknown;
  onClosed?: () => void;
  /** Keep the page alive while it is hidden: for a form with someone's unsaved work. */
  keep?: boolean;
  beside?: boolean;
}

export class Panel {
  private waiting: object[] = [];
  private ready = false;
  private latest = new Map<string, object>(); // the last message of each type, for a page that is built again
  closed = false;

  constructor(readonly view: vscode.WebviewPanel, public spec: PanelSpec, app: App) {
    const { webview } = view;
    const media = vscode.Uri.joinPath(app.context.extensionUri, "media", "webview");
    webview.options = { enableScripts: true, enableForms: false, enableCommandUris: false, localResourceRoots: [media] };
    webview.onDidReceiveMessage((raw) => {
      const message = readMessage(raw);
      if (!message) return;
      if (message.type === "ready") {
        const again = this.ready ? [...this.latest.values()] : this.waiting;
        this.ready = true;
        this.waiting = [];
        for (const m of again) void webview.postMessage(m);
      } else if (message.type === "copy" && typeof message.text === "string") {
        void vscode.env.clipboard.writeText(message.text).then(() => this.post({ type: "copied" }));
      } else {
        Promise.resolve().then(() => this.spec.onMessage(message, this)).catch((error: Error) => {
          app.log(`${this.spec.title}: ${error.stack ?? error.message}`);
          this.post({ type: "failed", text: error.message });
        });
      }
    });
    view.onDidDispose(() => {
      this.closed = true;
      if (panels.get(this.spec.id) === this) panels.delete(this.spec.id);
      this.spec.onClosed?.();
    });
    webview.html = panelHtml(webview.cspSource, spec, (name) => webview.asWebviewUri(vscode.Uri.joinPath(media, name)).toString());
  }

  /** Send the page something. What is sent before it is ready waits. */
  post(message: { type: string } & Record<string, unknown>): void {
    if (this.closed) return;
    if (message.type !== "copied" && message.type !== "failed") this.latest.set(message.type, message); // those are about a moment
    if (this.ready) void this.view.webview.postMessage(message);
    else this.waiting.push(message);
  }
}

const panels = new Map<string, Panel>();

export function openPanel(app: App, spec: PanelSpec): Panel {
  const column = spec.beside ? vscode.ViewColumn.Beside : vscode.ViewColumn.Active;
  const old = panels.get(spec.id);
  if (old && !old.closed) {
    old.spec = spec;
    old.view.title = spec.title;
    old.view.reveal(old.view.viewColumn);
    return old;
  }
  const view = vscode.window.createWebviewPanel(`tiffinai.${spec.script}`, spec.title, column, { retainContextWhenHidden: !!spec.keep });
  view.iconPath = vscode.Uri.joinPath(app.context.extensionUri, "media", "icon.png");
  const panel = new Panel(view, spec, app);
  panels.set(spec.id, panel);
  app.context.subscriptions.push(view);
  return panel;
}

/** Give an open panel another id: the form of a new rule edits that rule once it is saved. */
export function renamePanel(panel: Panel, id: string): void {
  if (panels.get(panel.spec.id) === panel) panels.delete(panel.spec.id);
  panel.spec = { ...panel.spec, id };
  panels.set(id, panel);
}

export function panelOf(id: string): Panel | undefined {
  const panel = panels.get(id);
  return panel && !panel.closed ? panel : undefined;
}
