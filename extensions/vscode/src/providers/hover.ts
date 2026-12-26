// One line more in the editor's hover on a line with a finding: whether it blocks, and what you can do. What is wrong
// and why are in the diagnostic's own message, which the same hover shows.

import * as vscode from "vscode";
import { App } from "../app";
import { commandLink } from "../checks/edits";
import { findingsAt } from "./diagnostics";

const LINKS = [["Explain", "tiffinai.explainRule"], ["Open rule", "tiffinai.openRule"], ["Copy fix instructions", "tiffinai.copyFixInstructions"]] as const;

export function register(app: App): void {
  app.context.subscriptions.push(vscode.languages.registerHoverProvider({ scheme: "file" }, {
    provideHover(document, position) {
      const here = findingsAt(document, position.line);
      if (!here.length) return undefined;
      const said = here.map((d) => {
        const text = new vscode.MarkdownString();
        text.isTrusted = { enabledCommands: LINKS.map(([, command]) => command) };
        text.appendText(d.ref.rule ?? ""); // a rule's name is the project's: text, never markup
        const mode = d.severity === vscode.DiagnosticSeverity.Error ? "Blocking" : "On trial";
        text.appendMarkdown(` · ${[mode, ...LINKS.map(([title, command]) => `[${title}](${commandLink(command, d.ref)})`)].join(" · ")}`);
        return text;
      });
      return new vscode.Hover(said, here[0].range);
    },
  }));
}
