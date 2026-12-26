// A finding's message after the end of its line, for those who want it (`tiffinai.editorDecorations`, off by default).
// Only findings that are current are written: a note beside a line that has moved would be about the wrong code.

import * as vscode from "vscode";
import { App } from "../app";
import { lineNotes } from "../views/model";

export function register(app: App): void {
  const { manager, checks } = app;
  let look: vscode.TextEditorDecorationType | undefined;
  let own: vscode.Disposable | undefined;
  let timer: NodeJS.Timeout | undefined;

  const draw = (editor: vscode.TextEditor, edited: Map<string, number>) => {
    const uri = editor.document.uri, project = manager.forUri(uri), rel = project?.rel(uri.fsPath);
    if (!look) return;
    if (!project || !rel) {
      editor.setDecorations(look, []);
      return;
    }
    const at = edited.get(uri.toString());
    if (at !== undefined) {
      // Edited since: VS Code moves the notes along with their lines. They are written again once a check has seen the edit.
      const status = checks.status(uri), last = checks.last(project);
      const seen = !editor.document.isDirty && ((status?.state === "done" && !status.outdated && status.at >= at) || (last?.state === "done" && !last.outdated && last.at >= at));
      if (!seen) return;
      edited.delete(uri.toString());
    }
    editor.setDecorations(look, lineNotes(project.findings.of(rel)).filter((n) => n.line <= editor.document.lineCount).map((n) => ({
      range: editor.document.lineAt(n.line - 1).range, renderOptions: { after: { contentText: n.text } },
    })));
  };

  const start = () => {
    const edited = new Map<string, number>(); // when each open file was last edited, until a check has seen it
    for (const doc of vscode.workspace.textDocuments) if (doc.isDirty) edited.set(doc.uri.toString(), Date.now());
    look = vscode.window.createTextEditorDecorationType({
      after: { color: new vscode.ThemeColor("editorCodeLens.foreground"), margin: "0 0 0 2em" }, rangeBehavior: vscode.DecorationRangeBehavior.ClosedOpen,
    });
    const all = () => vscode.window.visibleTextEditors.forEach((editor) => draw(editor, edited));
    const soon = () => {
      timer ??= setTimeout(() => {
        timer = undefined;
        all();
      }, 50);
    };
    own = vscode.Disposable.from(
      look, manager.onDidChange(soon), checks.onDidChange(soon), vscode.window.onDidChangeVisibleTextEditors(soon),
      vscode.workspace.onDidChangeTextDocument((e) => { if (e.contentChanges.length) edited.set(e.document.uri.toString(), Date.now()); }),
      vscode.workspace.onDidCloseTextDocument((doc) => edited.delete(doc.uri.toString())),
    );
    all();
  };
  const stop = () => {
    clearTimeout(timer);
    timer = undefined;
    own?.dispose(); // with the decorations themselves
    own = look = undefined;
  };
  const apply = () => {
    const on = vscode.workspace.getConfiguration("tiffinai").get<boolean>("editorDecorations", false);
    if (on && !own) start();
    else if (!on && own) stop();
  };

  app.context.subscriptions.push(vscode.workspace.onDidChangeConfiguration((e) => { if (e.affectsConfiguration("tiffinai.editorDecorations")) apply(); }), { dispose: stop });
  apply();
}
