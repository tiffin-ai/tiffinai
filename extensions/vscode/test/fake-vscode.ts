// As much of the vscode module as the project manager and the checks use, so that they can be tested without VS Code.
// Import this file before the code to test: it answers `import * as vscode from "vscode"` from then on.

import * as fs from "node:fs";
import Module from "node:module";
import { posix, win32 } from "node:path";

type Listener<T> = (value: T) => unknown;
const windows = process.platform === "win32";

export class EventEmitter<T> {
  listeners = new Set<Listener<T>>();
  readonly event = (listener: Listener<T>) => {
    this.listeners.add(listener);
    return new Disposable(() => this.listeners.delete(listener));
  };
  fire(value: T): void {
    for (const listener of [...this.listeners]) listener(value);
  }
  dispose(): void {
    this.listeners.clear();
  }
}

export class Disposable {
  constructor(private run: () => unknown) {}
  dispose(): void {
    this.run();
  }
  static from(...all: { dispose(): unknown }[]): Disposable {
    return new Disposable(() => all.forEach((d) => d.dispose()));
  }
}

export class Uri {
  private constructor(readonly scheme: string, readonly path: string) {}
  static file(file: string): Uri {
    const slashed = windows ? file.replace(/\\/g, "/") : file;
    return new Uri("file", (slashed.startsWith("/") ? slashed : `/${slashed}`).replace(/^\/[A-Z]:/, (drive) => drive.toLowerCase()));
  }
  static parse(text: string): Uri {
    const [, scheme, rest] = /^([\w-]+):\/\/(.*)$/.exec(text)!;
    return new Uri(scheme, decodeURIComponent(rest));
  }
  get fsPath(): string {
    return windows ? win32.normalize(this.path.replace(/^\/([a-z]:)/, "$1")) : posix.normalize(this.path);
  }
  toString(): string {
    return `${this.scheme}://${this.path.split("/").map(encodeURIComponent).join("/")}`;
  }
}

export class RelativePattern {
  constructor(readonly baseUri: Uri, readonly pattern: string) {}
}

export class Doc {
  version = 1;
  isDirty = false;
  languageId = "python";
  constructor(public uri: Uri, public text: string) {}
  getText(): string {
    return this.text;
  }
}

class Watcher {
  readonly change = new EventEmitter<Uri>();
  readonly create = new EventEmitter<Uri>();
  readonly delete = new EventEmitter<Uri>();
  onDidChange = this.change.event;
  onDidCreate = this.create.event;
  onDidDelete = this.delete.event;
  disposed = false;
  constructor(readonly pattern: string | RelativePattern) {}
  dispose(): void {
    this.disposed = true;
    for (const e of [this.change, this.create, this.delete]) e.dispose();
  }
}

const events = {
  save: new EventEmitter<Doc>(), change: new EventEmitter<{ document: Doc; contentChanges: object[] }>(), close: new EventEmitter<Doc>(), delete: new EventEmitter<{ files: Uri[] }>(),
  rename: new EventEmitter<{ files: { oldUri: Uri; newUri: Uri }[] }>(), folders: new EventEmitter<object>(), trust: new EventEmitter<void>(), config: new EventEmitter<{ affectsConfiguration: (name: string) => boolean }>(),
  editor: new EventEmitter<{ document: Doc } | undefined>(),
};
export const settings = new Map<string, unknown>();
export const contexts = new Map<string, unknown>(); // what setContext was told
export const watchers: Watcher[] = [];

export const workspace = {
  textDocuments: [] as Doc[],
  workspaceFolders: undefined as { uri: Uri; name: string }[] | undefined,
  isTrusted: true,
  getConfiguration: (section: string) => ({ get: (name: string, otherwise?: unknown) => (settings.has(`${section}.${name}`) ? settings.get(`${section}.${name}`) : otherwise) }),
  createFileSystemWatcher: (pattern: string | RelativePattern) => {
    const w = new Watcher(pattern);
    watchers.push(w);
    return w;
  },
  onDidSaveTextDocument: events.save.event, onDidChangeTextDocument: events.change.event, onDidCloseTextDocument: events.close.event, onDidDeleteFiles: events.delete.event,
  onDidRenameFiles: events.rename.event, onDidChangeWorkspaceFolders: events.folders.event, onDidGrantWorkspaceTrust: events.trust.event, onDidChangeConfiguration: events.config.event,
};
export const window = {
  activeTextEditor: undefined as { document: Doc } | undefined,
  onDidChangeActiveTextEditor: events.editor.event,
  picks: [] as string[], // what the next questions are answered with
  showQuickPick: async (items: { label: string }[]) => items.find((i) => i.label === window.picks[0]) && items.find((i) => i.label === window.picks.shift()),
};
export const commands = {
  executeCommand: async (name: string, key: string, value: unknown) => { if (name === "setContext") contexts.set(key, value); },
};

/** How many listeners are left: none may stay behind when everything was disposed. */
export const listening = () => [...Object.values(events), ...watchers.flatMap((w) => [w.change, w.create, w.delete])].reduce((n, e) => n + e.listeners.size, 0) + watchers.filter((w) => !w.disposed).length;

/** What a person or another program does. Files are real; the events are what VS Code sends for it. */
export const user = {
  open(file: string): Doc {
    const doc = new Doc(Uri.file(file), fs.readFileSync(file, "utf8"));
    workspace.textDocuments.push(doc);
    window.activeTextEditor = { document: doc };
    events.editor.fire(window.activeTextEditor);
    return doc;
  },
  type(doc: Doc, text: string): void {
    doc.text = text;
    doc.version++;
    doc.isDirty = text !== fs.readFileSync(doc.uri.fsPath, "utf8");
    events.change.fire({ document: doc, contentChanges: [{}] });
  },
  save(doc: Doc, text = doc.text): void {
    if (text !== doc.text) user.type(doc, text);
    const file = doc.uri.fsPath;
    user.write(file, text);
    doc.isDirty = false;
    events.change.fire({ document: doc, contentChanges: [] });
    events.save.fire(doc);
  },
  close(doc: Doc): void {
    workspace.textDocuments = workspace.textDocuments.filter((d) => d !== doc);
    events.close.fire(doc);
  },
  language(doc: Doc, id: string): void {
    doc.languageId = id;
    events.close.fire(doc); // VS Code says that it was closed and opened, while it is still in the list
  },
  /** Write a file without any event. Its time differs from before, whatever the disk's clock can tell apart. */
  write(file: string, text: string): void {
    const before = fs.statSync(file, { throwIfNoEntry: false })?.mtimeMs ?? 0;
    fs.writeFileSync(file, text);
    const now = fs.statSync(file).mtimeMs;
    if (now <= before) fs.utimesSync(file, new Date(), new Date(before + 10));
  },
  /** Another program writes a file: VS Code's watchers tell, and a document that is open and not edited is read again. */
  outside(file: string, text: string): void {
    user.write(file, text);
    const uri = Uri.file(file), doc = workspace.textDocuments.find((d) => d.uri.toString() === uri.toString());
    if (doc && !doc.isDirty) user.type(doc, text);
    user.seen("change", file);
  },
  seen(what: "change" | "create" | "delete", file: string): void {
    const uri = Uri.file(file);
    for (const w of watchers) {
      const matches = w.pattern instanceof RelativePattern ? uri.path.startsWith(`${w.pattern.baseUri.path}/.context/`) : true; // the two patterns there are
      if (matches && !w.disposed) w[what].fire(uri);
    }
  },
  delete(file: string): void {
    fs.rmSync(file, { recursive: true });
    events.delete.fire({ files: [Uri.file(file)] });
  },
  rename(from: string, to: string): void {
    fs.renameSync(from, to);
    const open = workspace.textDocuments.find((d) => d.uri.fsPath === Uri.file(from).fsPath);
    events.rename.fire({ files: [{ oldUri: Uri.file(from), newUri: Uri.file(to) }] });
    if (open) {
      user.close(open);
      user.open(to);
    }
  },
  folders(...folders: string[]): void {
    workspace.workspaceFolders = folders.map((f) => ({ uri: Uri.file(f), name: win32.basename(f) }));
    events.folders.fire({});
  },
  trust(): void {
    workspace.isTrusted = true;
    events.trust.fire();
  },
  set(name: string, value: unknown): void {
    settings.set(name, value);
    events.config.fire({ affectsConfiguration: (n) => name === n || name.startsWith(`${n}.`) });
  },
};

export function reset(): void {
  workspace.textDocuments = [];
  workspace.workspaceFolders = undefined;
  workspace.isTrusted = true;
  window.activeTextEditor = undefined;
  window.picks = [];
  settings.clear();
  contexts.clear();
  watchers.length = 0;
}

const loader = Module as unknown as { _load: (request: string, ...rest: unknown[]) => unknown };
const load = loader._load;
loader._load = function (request, ...rest) {
  return request === "vscode" ? exports : load.call(this, request, ...rest);
};
