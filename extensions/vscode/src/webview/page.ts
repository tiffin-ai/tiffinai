// A page made of plain parts (text, rows, tables, numbers, code), for everything that is mostly to read: project
// health, insights, a context preview, a check's details, a rule explained. The extension says what is on it, and
// media/webview/page.js draws it. A button on it can only do what was given in `handlers`.

import { App } from "../app";
import { openPanel, Panel } from "./host";

export type State = "good" | "problem" | "warning" | "neutral" | "info";

export interface Action {
  id: string; // a key of `handlers`
  label: string;
  arg?: string; // given to the handler
  primary?: boolean;
  title?: string; // more about it, for a tooltip and screen readers
}

export type Block =
  | { type: "text"; text: string; muted?: boolean }
  | { type: "rows"; rows: Row[] }
  | { type: "table"; columns: string[]; rows: (string | number)[][]; numeric?: number[] } // numeric: columns aligned right
  | { type: "stats"; items: { label: string; value: string; note?: string; state?: State }[] }
  | { type: "code"; text: string; label?: string; lineNumbers?: boolean }
  | { type: "list"; items: string[]; ordered?: boolean }
  | { type: "empty"; title: string; text: string; actions?: Action[] }
  | { type: "actions"; actions: Action[] };

export interface Row {
  label: string;
  state?: State; // shown as an icon with a word for it, never by colour alone
  stateText?: string; // that word, such as "Ready"
  detail?: string;
  meta?: string; // small print on the right, such as a file or a number of tokens
  hint?: string; // what to do about it
  actions?: Action[];
}

export interface Section {
  title: string;
  badge?: string; // such as "Estimate", "Measured"
  note?: string;
  collapsed?: boolean; // starts closed; leave out for a section that can't be closed
  blocks: Block[];
}

export interface PageModel {
  title: string;
  lead?: string; // one or two sentences below the title
  state?: { state: State; text: string }; // the outcome, in a line of its own
  actions?: Action[];
  filter?: string; // a placeholder: gives a box that filters the rows
  sections: Section[];
}

export type Handlers = Record<string, (arg: string) => unknown>;

export function showPage(app: App, id: string, model: PageModel, handlers: Handlers, options: { beside?: boolean; onClosed?: () => void } = {}): Panel {
  const panel = openPanel(app, {
    id: `page:${id}`, title: model.title, script: "page", ...options,
    onMessage: (m) => {
      const handler = m.type === "action" && typeof m.id === "string" && Object.prototype.hasOwnProperty.call(handlers, m.id) ? handlers[m.id] : undefined;
      return handler?.(typeof m.arg === "string" ? m.arg : "");
    },
  });
  panel.post({ type: "page", model });
  return panel;
}
