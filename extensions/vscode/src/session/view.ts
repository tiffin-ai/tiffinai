// The Agent Session view and the commands around Claude Code. Experimental, and optional: nothing else needs it. The
// engine starts Claude Code and chooses the model (`labs engine`); this shows the conversation of the project at hand.

import * as vscode from "vscode";
import { App, attempt, tell, terminal, usable } from "../app";
import { CODES, EngineError } from "../engine/client";
import { onPath } from "../engine/locate";
import { FromSession, readSessionMessage } from "../shared/util";
import { Project } from "../workspace/project";
import { sessionHtml } from "./html";
import { asArgument, CLAUDE_CODE, Conversation, LONGEST, resumable, ToPage } from "./turns";

const VIEW = "tiffinai.session";

const claude = () => onPath("claude");

function missing(): Promise<void> {
  return tell("warning", "Claude Code was not found on this computer. If you just installed it, restart VS Code. Everything else in Tiffin AI works without it.",
    { title: "Get Claude Code", run: () => vscode.env.openExternal(vscode.Uri.parse(CLAUDE_CODE)) });
}

class SessionView implements vscode.WebviewViewProvider {
  private view?: vscode.WebviewView;
  private ready = false;
  private focusing = false; // someone asked for the view: put the cursor in it once it is there
  private conversations = new Map<Project, Conversation>();
  private places = new WeakMap<Project, number>();
  private nextPlace = 1;
  private shown?: Conversation;
  private named = "";
  /** Changes that wait to be sent together: a quick agent says many things a second. */
  private waiting = new Map<number, Extract<ToPage, { type: "items" }>["items"][number]>();
  private timer?: NodeJS.Timeout;

  constructor(private app: App) {}

  resolveWebviewView(view: vscode.WebviewView): void {
    this.view = view;
    this.ready = false;
    const { webview } = view;
    const media = vscode.Uri.joinPath(this.app.context.extensionUri, "media", "webview");
    webview.options = { enableScripts: true, enableForms: false, enableCommandUris: false, localResourceRoots: [media] };
    const parts = [
      webview.onDidReceiveMessage((raw) => {
        const message = readSessionMessage(raw);
        if (message) void attempt(this.app, "The agent session could not do that", () => this.received(message));
      }),
      // A hidden page may miss what was sent to it, so it gets everything again.
      view.onDidChangeVisibility(() => { if (view.visible) this.showAll(); }),
    ];
    view.onDidDispose(() => {
      vscode.Disposable.from(...parts).dispose();
      if (this.view !== view) return;
      this.view = undefined;
      this.ready = false;
    });
    webview.html = sessionHtml(webview.cspSource, (name) => webview.asWebviewUri(vscode.Uri.joinPath(media, name)).toString());
  }

  /** The conversation of the project at hand, which is the one shown. */
  private current(): Conversation | undefined {
    const project = this.app.manager.active;
    return project && this.of(project);
  }

  private of(project: Project): Conversation {
    const known = this.conversations.get(project);
    return known ?? this.start(project);
  }

  private start(project: Project, auto = true): Conversation {
    if (!this.places.has(project)) this.places.set(project, this.nextPlace++);
    const { app } = this;
    const conversation: Conversation = new Conversation({
      place: this.places.get(project) as number,
      engine: async () => {
        if (!(await project.ensure())) throw new EngineError(CODES.stopped, project.problem || (app.manager.cli.path ? "Tiffin AI is not running in this project" : "the tiffinai command was not found"));
        return project.sessionEngine();
      },
      route: (task) => project.request("route/recommend", { task, map: true }),
      claude: () => !!claude(),
      name: () => (app.manager.projects.length > 1 ? project.name : ""),
      post: (message) => { if (conversation === this.shown) this.post(message); },
      log: app.log,
      limit: process.platform === "win32" ? LONGEST.win32 : LONGEST.other,
    }, auto);
    this.conversations.set(project, conversation);
    project.onSession = (params) => conversation.event(params);
    return conversation;
  }

  /** Another project came to hand, or one was closed. */
  sync(): void {
    const { projects, active } = this.app.manager;
    for (const [project, conversation] of this.conversations) {
      if (projects.includes(project)) continue;
      conversation.dispose();
      this.conversations.delete(project);
    }
    const name = projects.length > 1 && active ? active.name : "";
    if (this.ready && (this.current() !== this.shown || name !== this.named)) this.showAll();
  }

  private showAll(): void {
    if (!this.ready) return;
    this.shown = this.current();
    this.named = this.shown?.bar().project ?? "";
    if (this.view) this.view.description = this.named || undefined;
    clearTimeout(this.timer);
    this.waiting.clear();
    if (this.shown) this.post(this.shown.state());
    if (this.focusing) void this.view?.webview.postMessage({ type: "focus" });
    this.focusing = false;
  }

  private post(message: ToPage): void {
    if (!this.ready) return;
    if (message.type === "items") {
      for (const item of message.items) this.waiting.set(item.id, item);
      this.timer ??= setTimeout(() => this.flush(), 60);
      return;
    }
    this.flush();
    void this.view?.webview.postMessage(message);
  }

  private flush(): void {
    clearTimeout(this.timer);
    this.timer = undefined;
    if (!this.waiting.size) return;
    void this.view?.webview.postMessage({ type: "items", items: [...this.waiting.values()] });
    this.waiting.clear();
  }

  private async received(message: FromSession): Promise<void> {
    if (message.type === "ready") {
      this.ready = true;
      return this.showAll();
    }
    if (message.type === "copy") {
      await vscode.env.clipboard.writeText(message.text);
      vscode.window.setStatusBarMessage("Tiffin AI: Copied", 2_000);
      void this.view?.webview.postMessage({ type: "copied" });
      return;
    }
    // What the page shows is what its buttons are about, also if another project has come to hand meanwhile.
    const conversation = this.shown;
    if (!conversation) {
      if (message.type === "send") this.post({ type: "draft", text: message.prompt });
      await usable(this.app); // says what is missing
      return;
    }
    switch (message.type) {
      case "send": return conversation.send(message.prompt, message.override);
      case "stop": return conversation.stop();
      case "escalate": return conversation.escalate(message.override);
      case "auto": return conversation.setAuto(message.on);
      case "new": return this.renew();
      case "terminal": return this.terminal(conversation);
    }
  }

  /** Start over in the project at hand. */
  async renew(): Promise<void> {
    const project = this.app.manager.active;
    if (!project) return;
    const old = this.conversations.get(project);
    if (old?.busy) {
      const picked = await vscode.window.showWarningMessage("Claude Code is still working on a request.",
        { modal: true, detail: "A new conversation stops it. What it already changed in your files stays." }, "Stop and Start New");
      if (!picked) return;
    }
    // Asked for long enough ago that another one may have been started since.
    if (this.conversations.get(project) !== old) return;
    old?.dispose();
    this.start(project, old?.automatic);
    this.showAll();
  }

  /** Claude Code as itself, where it can ask for permission: with this conversation, if it has one. */
  private async terminal(conversation: Conversation): Promise<void> {
    const project = [...this.conversations].find(([, c]) => c === conversation)?.[0];
    const id = conversation.resumeId;
    if (!project || !resumable(id)) return void vscode.commands.executeCommand("tiffinai.launchClaude");
    if (conversation.busy) return tell("info", "Claude Code is still working on a request of this conversation. Stop it, or wait until it is done.", { title: "Stop", run: () => conversation.stop() });
    const shellPath = claude();
    if (!shellPath) return missing();
    vscode.window.createTerminal({ name: "Tiffin AI: Claude Code", shellPath, shellArgs: ["--resume", id], cwd: project.root }).show();
  }

  /** Show the view with the cursor in its box. */
  async open(): Promise<void> {
    if (!vscode.workspace.getConfiguration("tiffinai").get<boolean>("agentSession", true)) {
      return tell("info", "The agent session is turned off in your settings.", { title: "Open Settings", run: () => vscode.commands.executeCommand("workbench.action.openSettings", "tiffinai.agentSession") });
    }
    const { active } = this.app.manager;
    const project = active && (await active.ensure()) ? active : await usable(this.app);
    if (!project) return;
    if (project.state === "notSetUp" && !this.app.manager.projects.some((p) => p.info?.initialized)) {
      return tell("info", "The agent session is there once this project is set up for Tiffin AI.", { title: "Set Up This Project", run: () => vscode.commands.executeCommand("tiffinai.initProject") });
    }
    this.app.manager.use(project);
    this.focusing = true;
    await vscode.commands.executeCommand(`${VIEW}.focus`);
    if (this.ready) this.showAll();
  }

  dispose(): void {
    clearTimeout(this.timer);
    for (const conversation of this.conversations.values()) conversation.dispose();
    this.conversations.clear();
  }
}

/** Claude Code in a terminal, with the model and effort the task needs: `tiffinai labs launch` works them out. */
async function launchClaude(app: App): Promise<void> {
  const project = await usable(app);
  if (!project) return;
  if (!claude()) return missing();
  const task = await vscode.window.showInputBox({
    title: "Start Claude Code With the Right Model", prompt: "The task to start with. Leave it empty to describe it in Claude Code.", placeHolder: "Add pagination to the users endpoint", ignoreFocusOut: true,
  });
  if (task === undefined) return;
  terminal(app, project, "Claude Code", ["labs", "launch", ...(task.trim() ? [asArgument(task.trim())] : [])], true);
}

export function register(app: App): void {
  const view = new SessionView(app);
  const command = (name: string, what: string, run: () => unknown) => vscode.commands.registerCommand(`tiffinai.${name}`, () => attempt(app, what, run));
  app.context.subscriptions.push(
    view,
    vscode.window.registerWebviewViewProvider(VIEW, view, { webviewOptions: { retainContextWhenHidden: true } }),
    app.manager.onDidChange(() => view.sync()),
    command("startSession", "The agent session could not be opened", () => view.open()),
    command("newSession", "A new agent session could not be started", () => view.renew()),
    command("launchClaude", "Claude Code could not be started", () => launchClaude(app)),
  );
}
