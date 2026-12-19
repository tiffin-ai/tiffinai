// The session view's page, without VS Code, so that the accessibility check can load exactly what ships.

import { nonce } from "./util";

/** ``cspSource``: the webview's own origin, for images. ``n``: the nonce for this page's one style and one script. */
export function sessionHtml(cspSource: string, n: string = nonce()): string {
  // Nothing remote, no inline code without the nonce, no frames, no forms posting anywhere.
  const csp = `default-src 'none'; style-src 'nonce-${n}'; script-src 'nonce-${n}'; img-src ${cspSource};`;
  return `<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><meta http-equiv="Content-Security-Policy" content="${csp}">
<title>Tiffin AI agent session</title>
<meta name="viewport" content="width=device-width, initial-scale=1">
<style nonce="${n}">
body { font-family: var(--vscode-font-family); font-size: var(--vscode-font-size); color: var(--vscode-foreground); padding: 0 8px;
  background: var(--vscode-sideBar-background, var(--vscode-editor-background)); }
#log { display: flex; flex-direction: column; gap: 6px; margin-bottom: 8px; }
.you { font-weight: 600; }
.intro, .plan, .facts { color: var(--vscode-foreground); }
.plan, .facts { font-style: italic; }
label.field { display: block; font-weight: 600; margin-bottom: 2px; }
.agent { white-space: pre-wrap; overflow-wrap: anywhere; }
textarea { width: 100%; box-sizing: border-box; min-height: 4em; resize: vertical; color: var(--vscode-input-foreground);
  background: var(--vscode-input-background); border: 1px solid var(--vscode-input-border, transparent); font: inherit; }
textarea:focus, button:focus-visible, input:focus-visible { outline: 1px solid var(--vscode-focusBorder); }
.row { display: flex; gap: 6px; align-items: center; margin-top: 6px; flex-wrap: wrap; }
button { color: var(--vscode-button-foreground); background: var(--vscode-button-background); border: 1px solid var(--vscode-button-border, var(--vscode-contrastBorder, transparent)); padding: 4px 10px; cursor: pointer; }
button.secondary { color: var(--vscode-foreground); background: transparent; border: 1px solid var(--vscode-button-border, var(--vscode-foreground)); }
button:disabled { opacity: 0.6; cursor: default; }
@media (prefers-reduced-motion: reduce) { * { transition: none !important; animation: none !important; } }
</style></head>
<body>
<p class="intro">Each request runs Claude Code on this project. Claude Code's permissions apply: what would need your approval is refused and listed.</p>
<div id="log" role="log" aria-live="polite"></div>
<label for="prompt" class="field">Request</label>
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
