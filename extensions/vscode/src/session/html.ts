// The agent session's page, without VS Code, so that the tests and the accessibility check can load exactly what ships.
// Its controls are here; media/webview/session.js fills in the conversation, as text.

import { escapeHtml, nonce } from "../shared/util";

/** ``cspSource``: the webview's own origin. ``file``: the address of a file in media/webview. ``n``: this page's nonce. */
export function sessionHtml(cspSource: string, file: (name: string) => string, n: string = nonce()): string {
  // Nothing remote, no inline code or style, no frames, no forms posting anywhere: only our own files.
  const csp = `default-src 'none'; style-src ${cspSource}; script-src 'nonce-${n}'; img-src ${cspSource}; base-uri 'none'; form-action 'none';`;
  const at = (name: string) => escapeHtml(file(name));
  return `<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><meta http-equiv="Content-Security-Policy" content="${csp}">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>Tiffin AI agent session</title>
<link rel="stylesheet" href="${at("ui.css")}"><link rel="stylesheet" href="${at("session.css")}"></head>
<body>
<main>
<h1 class="sr">Agent session</h1>
<div id="log" role="log" aria-live="off" aria-label="Conversation" tabindex="0"></div>
<div id="ask" role="group" aria-labelledby="for">
  <p id="status" class="row between hidden"><span id="working"></span><button type="button" id="latest" class="link hidden">Go to the latest</button></p>
  <label id="for" for="prompt">Request</label>
  <textarea id="prompt" rows="2" aria-describedby="keys problem" spellcheck="true"></textarea>
  <p id="problem" class="error hidden"></p>
  <div class="row">
    <button type="button" id="send" class="primary">Send</button>
    <button type="button" id="stop" class="hidden">Stop</button>
    <span id="keys" class="keys">Ctrl+Enter sends</span>
  </div>
  <label class="plain choice"><input type="checkbox" id="auto" checked> <span>Choose the model for each request</span></label>
  <button type="button" id="retry" class="link hidden">Try again on a stronger model</button>
</div>
</main>
<div id="live" class="sr" role="status" aria-live="polite"></div>
<script nonce="${n}" src="${at("ui.js")}"></script>
<script nonce="${n}" src="${at("session.js")}"></script>
</body></html>`;
}
