import * as vscode from "vscode";
import { EngineClient } from "./engine";
import { nonce, readWebviewMessage } from "./util";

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
    const n = nonce();
    // Nothing remote, no inline code without the nonce, no frames, no forms posting anywhere.
    const csp = `default-src 'none'; style-src 'nonce-${n}'; script-src 'nonce-${n}'; img-src ${webview.cspSource};`;
    return `<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><meta http-equiv="Content-Security-Policy" content="${csp}">
<meta name="viewport" content="width=device-width, initial-scale=1">
<style nonce="${n}">
  body { font-family: var(--vscode-font-family); font-size: var(--vscode-font-size); color: var(--vscode-foreground); padding: 0 8px; }
  #log { display: flex; flex-direction: column; gap: 6px; margin-bottom: 8px; }
  .you { font-weight: 600; }
  .plan, .facts { color: var(--vscode-descriptionForeground); font-size: 0.92em; }
  .agent { white-space: pre-wrap; overflow-wrap: anywhere; }
  textarea { width: 100%; box-sizing: border-box; min-height: 4em; resize: vertical; color: var(--vscode-input-foreground);
    background: var(--vscode-input-background); border: 1px solid var(--vscode-input-border, transparent); font: inherit; }
  textarea:focus, button:focus-visible, input:focus-visible { outline: 1px solid var(--vscode-focusBorder); }
  .row { display: flex; gap: 6px; align-items: center; margin-top: 6px; flex-wrap: wrap; }
  button { color: var(--vscode-button-foreground); background: var(--vscode-button-background); border: none; padding: 4px 10px; cursor: pointer; }
  button.secondary { color: var(--vscode-button-secondaryForeground); background: var(--vscode-button-secondaryBackground); }
  button:disabled { opacity: 0.6; cursor: default; }
  @media (prefers-reduced-motion: reduce) { * { transition: none !important; animation: none !important; } }
</style></head>
<body>
  <p class="plan">Each request runs Claude Code on this project. Claude Code's permissions apply: what would need your approval is refused and listed.</p>
  <div id="log" role="log" aria-live="polite"></div>
  <label for="prompt" class="plan">Request</label>
  <textarea id="prompt" placeholder="Ask anything about this project"></textarea>
  <div class="row">
    <button id="send">Send</button>
    <button id="stop" class="secondary" disabled>Stop</button>
    <button id="escalate" class="secondary">Try again, one tier up</button>
    <label><input type="checkbox" id="auto" checked> Choose the model for each request</label>
  </div>
<script nonce="${n}">
  const vscode = acquireVsCodeApi();
  const log = document.getElementById("log");
  const prompt = document.getElementById("prompt");
  const send = document.getElementById("send"), stop = document.getElementById("stop");
  function add(kind, text) {
    const div = document.createElement("div");
    div.className = kind;
    div.textContent = text; // text, never markup
    log.appendChild(div);
    div.scrollIntoView({ block: "end" });
  }
  send.addEventListener("click", () => {
    const text = prompt.value.trim();
    if (text) { vscode.postMessage({ type: "send", prompt: text }); prompt.value = ""; }
  });
  prompt.addEventListener("keydown", (e) => { if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) send.click(); });
  stop.addEventListener("click", () => vscode.postMessage({ type: "stop" }));
  document.getElementById("escalate").addEventListener("click", () => vscode.postMessage({ type: "escalate" }));
  document.getElementById("auto").addEventListener("change", (e) => vscode.postMessage({ type: "auto", on: e.target.checked }));
  window.addEventListener("message", (event) => {
    const m = event.data || {};
    if (m.type === "busy") { send.disabled = !!m.on; stop.disabled = !m.on; return; }
    if (["you", "plan", "agent", "facts"].includes(m.type) && typeof m.text === "string") add(m.type, m.text);
  });
</script>
</body></html>`;
  }
}
