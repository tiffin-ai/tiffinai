// What a webview is sent as its page, and which of its messages are read. Plain Node, so that the tests and the
// accessibility check can use exactly what ships.

import { escapeHtml, nonce } from "../shared/util";

export type Message = Record<string, unknown> & { type: string };

/** Messages bigger than this are dropped: no form of ours sends as much. */
const MAX_TEXT = 1_000_000;

export function readMessage(raw: unknown): Message | undefined {
  if (!raw || typeof raw !== "object" || Array.isArray(raw)) return undefined;
  const m = raw as Record<string, unknown>;
  if (typeof m.type !== "string" || m.type.length > 40) return undefined;
  try {
    return JSON.stringify(m).length <= MAX_TEXT ? (m as Message) : undefined;
  } catch {
    return undefined;
  }
}

/** The page: nothing remote, scripts only with its nonce, files only from where VS Code serves them. */
export function panelHtml(cspSource: string, spec: { title: string; script: string }, file: (name: string) => string, n: string = nonce()): string {
  const csp = `default-src 'none'; style-src ${cspSource}; script-src 'nonce-${n}'; img-src ${cspSource}; base-uri 'none'; form-action 'none';`;
  return `<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><meta http-equiv="Content-Security-Policy" content="${csp}">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>${escapeHtml(spec.title)}</title>
<link rel="stylesheet" href="${escapeHtml(file("ui.css"))}"></head>
<body><main id="app" data-page="${escapeHtml(spec.script)}"><p class="muted">Loading…</p></main><div id="live" class="sr" role="status" aria-live="polite"></div>
<script nonce="${n}" src="${escapeHtml(file("ui.js"))}"></script>
<script nonce="${n}" src="${escapeHtml(file(`${spec.script}.js`))}"></script></body></html>`;
}
