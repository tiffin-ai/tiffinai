import * as vscode from "vscode";
import { EngineClient } from "./engine";
import { sessionHtml } from "./sessionHtml";
import { readWebviewMessage } from "./util";

interface TurnResult {
  observed_model: string | null;
  requested_model: string | null;
  model_confirmed: boolean;
  spent: number;
  denied: string[];
  error: string;
  session_id: string | null;
}

/** The managed session: a conversation with Claude Code where each request can get the model it needs. The engine
 * runs it; this view only shows it. The model is shown only once Claude Code has confirmed it. */
export class SessionView implements vscode.WebviewViewProvider {
  private view?: vscode.WebviewView;
  private session?: string;
  private running?: number;
  private auto = true;

  constructor(private engine: () => EngineClient | undefined, private extensionUri: vscode.Uri) {}

  resolveWebviewView(view: vscode.WebviewView): void {
    this.view = view;
    view.webview.options = { enableScripts: true, localResourceRoots: [] };
    view.webview.html = this.html(view.webview);
    view.webview.onDidReceiveMessage((raw) => this.received(raw));
  }

  /** A session/event from the engine: the agent's words and tools, as they come. */
  event(params: Record<string, unknown>): void {
    if (params.session === this.session && typeof params.text === "string") this.post({ type: "agent", text: params.text });
  }

  focus(): void {
    void vscode.commands.executeCommand("tiffinai.session.focus");
  }

  private post(message: Record<string, unknown>): void {
    void this.view?.webview.postMessage(message);
  }

  private async received(raw: unknown): Promise<void> {
    const message = readWebviewMessage(raw);
    const engine = this.engine();
    if (!message || !engine) return;
    if (message.type === "auto") {
      this.auto = message.on;
      this.session = undefined; // the next request starts a session with the new setting
      return;
    }
    if (message.type === "stop") {
      if (this.running !== undefined) engine.cancel(this.running);
      return;
    }
    if (this.running !== undefined) return;
    try {
      if (!this.session) {
        const started = (await engine.request("session/start", { auto: this.auto })) as { session: string };
        this.session = started.session;
      }
      if (message.type === "send") {
        const plan = (await engine.request("route/recommend", { task: message.prompt, map: true })) as {
          complexity: { tier: string };
          recommended: { model: string | null; effort: string | null; keeps_selection: boolean };
        };
        this.post({ type: "you", text: message.prompt });
        this.post({
          type: "plan",
          text: plan.recommended.keeps_selection
            ? `${plan.complexity.tier}: keeps the current model`
            : `${plan.complexity.tier}: ${this.auto ? "asking for" : "would suit"} ${plan.recommended.model} at ${plan.recommended.effort} effort`,
        });
      } else {
        this.post({ type: "plan", text: "Trying the last request again, one tier up" });
      }
      this.running = engine.nextId;
      this.post({ type: "busy", on: true });
      const method = message.type === "send" ? "session/send" : "session/escalate";
      const params = message.type === "send" ? { session: this.session, prompt: message.prompt } : { session: this.session };
      const turn = (await engine.request(method, params, 0)) as TurnResult;
      const facts = [
        turn.observed_model ? `model ${turn.observed_model}${turn.model_confirmed ? " (confirmed)" : ""}` : "model not reported",
        `$${turn.spent.toFixed(3)} so far at API prices (estimate)`,
      ];
      if (turn.denied.length) facts.push(`refused, needs your permission: ${[...new Set(turn.denied)].join(", ")}`);
      if (turn.error) facts.push(`error: ${turn.error}`);
      this.post({ type: "facts", text: facts.join(" · ") });
    } catch (error) {
      this.post({ type: "facts", text: (error as Error).message });
    } finally {
      this.running = undefined;
      this.post({ type: "busy", on: false });
    }
  }

  private html(webview: vscode.Webview): string {
    return sessionHtml(webview.cspSource);
  }
}
