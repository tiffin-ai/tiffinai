// The rule form: one page for a new rule, and one for each rule that is being edited. The engine writes the text, checks
// it and says what it is about; this carries the form to it and the answers back. A new rule is saved by the engine,
// which never writes over a file. A change to an existing one is shown as a difference first, and then made in the
// editor, so that it can be undone.

import * as vscode from "vscode";
import { App, DOCS, openAt, supports, tell } from "../app";
import { CODES, EngineError } from "../engine/client";
import { Draft, readDraft, readPlayground, readReplay, readRuleFile, readSaved, RuleFields } from "../engine/protocol";
import { refTo } from "../shared/refs";
import { ago } from "../shared/util";
import { uriOf } from "../workspace/manager";
import { Project } from "../workspace/project";
import {
  commandRule, exampleFile, fieldsOf, Files, filesOf, Form, formOf, freeId, FromBuilder, Kept, LIMITS, minimalEdit, Newest, normal, readBuilderMessage, readKept, REPLAY_BADGE, REPLAY_MEANS, replayView, sameCheck, sayChange, splitList, suggestId, takenIds, TestCase, testOf, testView, TooLong, tooLong,
} from "./builderModel";
import { openPanel, renamePanel, Panel, panelOf } from "./host";

export const REPLAY_COMMITS = 200;
const PREVIEW = "tiffinai-preview"; // the scheme of a rule's text that is not saved yet
const SLOW_PATTERN = "A pattern with repeats inside repeats, such as (a+)+, can do that: make it simpler.";

export interface BuilderStart {
  /** What to fill in. A new rule starts on trial unless this says otherwise. */
  fields?: Partial<RuleFields>;
  /** The file of the rule to edit, from the project's root. */
  replaces?: string;
  /** A change to try the rule on: files by their path, or the text of one file. */
  example?: { before?: Files; after?: Files; file?: string };
  /** What it was filled in from, for people: "the template use-clock". */
  from?: string;
}

/** The rule file being edited, as it was read. */
interface Base {
  source: string;
  text: string;
  fields: RuleFields;
}

/** For a message about a rule that is edited in its file. */
export const docsButton = { title: "How Rule Files Work", run: () => vscode.env.openExternal(vscode.Uri.parse(`${DOCS}/rules`)) };

/** Whether this project's tiffinai can fill in the form and check it as it is typed (0.15). */
export const canBuild = (project: Project): boolean => project.has("rules/read") && project.has("rules/draft");

/** True, with the way out, when the project has no .context/ folder to put a rule in. */
export function needsSetup(project: Project): boolean {
  if (project.info?.initialized) return false;
  void tell("info", `${project.name} is not set up for Tiffin AI yet: rules are kept in a .context/ folder, which it doesn't have.`, { title: "Set Up This Project", run: () => vscode.commands.executeCommand("tiffinai.initProject") });
  return true;
}

const builders = new Map<string, Builder>();

/** Open the form: empty, filled in, or with a rule that is there already. */
export async function openBuilder(app: App, project: Project, start: BuilderStart = {}): Promise<void> {
  if (needsSetup(project)) return;
  if (!canBuild(project)) {
    supports(project, "rules/read", "The rule form");
    return;
  }
  let base: Base | undefined;
  if (start.replaces) {
    base = await readBase(project, start.replaces);
    if (!base) return;
  }
  const id = `builder:${project.folder}:${base?.source ?? "new"}`, old = panelOf(id) ? builders.get(id) : undefined;
  if (old && !start.fields && !start.example && (old.dirty || (!base && !old.saved))) {
    old.reveal();
    return;
  }
  if (old?.dirty) {
    const over = "Start Over";
    if ((await vscode.window.showWarningMessage("The rule form is open with work that is not saved. Fill it in again?", { modal: true, detail: "What you typed there is lost." }, over)) !== over) {
      old.reveal();
      return;
    }
  }
  old?.dispose();
  const builder = new Builder(app, project, id, start, base);
  builders.set(id, builder);
  builder.open();
}

/** Read a rule file for the form. If the form would lose something of it, open the file itself and say why. */
async function readBase(project: Project, source: string): Promise<Base | undefined> {
  const file = readRuleFile(await project.request("rules/read", { source }));
  if (file.ok && file.editable && file.fields) return { source: file.source || source, text: file.text, fields: file.fields };
  await openAt(project, source);
  void tell("info", file.ok ? `This rule is edited in its file, because the form would lose part of it: ${file.reason || "it holds something the form can't show"}` : `This rule can't be read, so it is put right in its file: ${file.error}`, docsButton);
  return undefined;
}

class Builder {
  dirty = false;
  saved = false;
  private panel?: Panel;
  private form: Form;
  private test: TestCase;
  private untouched?: string; // the form as the page first sent it back
  private offer?: Kept;
  private from: string;
  private saving = false;
  private replayed = false;
  private replaying?: AbortController;
  private testing?: AbortController;
  private gone = false;
  private round = 0; // goes up when the page is filled again: what it sent before that is about another form
  private readonly key = Math.random().toString(36).slice(2); // so that a page that is built again knows its own state
  private drafts = new Newest<{ seq: number; form: Form }>(async ({ seq, form }, outdated) => {
    const draft = await this.draft(form);
    if (!outdated()) this.showDraft(seq, draft, form);
  });

  constructor(private app: App, private project: Project, private id: string, start: BuilderStart, private base?: Base) {
    const fields = { ...base?.fields, ...start.fields };
    if (!base && fields.id) fields.id = freeId(fields.id, takenIds(project.rules, project.broken)); // a template that is here already
    this.form = formOf(fields, !!fields.id);
    this.test = testOf(start.example, splitList(this.form.paths));
    this.from = start.from ?? "";
    if (!start.fields && !start.example) this.offer = readKept(app.context.workspaceState.get(this.store));
  }

  private get store(): string {
    return `tiffinai.builder:${this.project.folder}:${this.base?.source ?? "new"}`; // by the file: a new rule becomes one when it is saved
  }

  private keep(kept: Kept | undefined): void {
    void this.app.context.workspaceState.update(this.store, kept);
  }

  private get title(): string {
    const name = this.base ? `Edit ${this.base.fields.id}` : "New Rule";
    return this.app.manager.projects.length > 1 ? `${name} (${this.project.name})` : name;
  }

  open(): void {
    this.panel = openPanel(this.app, {
      id: this.id, title: this.title, script: "builder", keep: true,
      onMessage: (raw) => {
        const m = readBuilderMessage(raw), long = m ? undefined : tooLong(raw);
        return m ? this.message(m) : long && this.refuseLong(long);
      },
      onClosed: () => this.dispose(),
    });
    this.start();
  }

  reveal(): void {
    this.panel?.view.reveal(this.panel.view.viewColumn);
  }

  /** Fill the page: when it opens, when kept work is restored, and when the rule was saved. */
  private start(said = ""): void {
    if (this.panel) this.panel.view.title = this.title;
    this.post({
      type: "start", key: this.key, round: ++this.round, title: this.base ? `Edit ${this.base.fields.id}` : "New rule", form: this.form, test: this.test, limits: LIMITS, editing: this.base?.source ?? "", from: this.from, said,
      wasBlocking: !!this.base && this.base.fields.kind !== "guidance" && !this.base.fields.trial, commits: REPLAY_COMMITS, badge: REPLAY_BADGE, means: REPLAY_MEANS,
      can: { test: this.project.has("playground/test"), replay: this.project.has("rules/replay") },
      offer: this.offer ? { when: ago(this.offer.at, Date.now()), changed: normal(this.offer.base) !== normal(this.base?.text ?? "") } : null,
    });
  }

  private rename(id: string): void {
    if (id === this.id || !this.panel || this.gone) return;
    panelOf(id)?.view.dispose();
    if (builders.get(this.id) === this) builders.delete(this.id);
    builders.set((this.id = id), this);
    renamePanel(this.panel, id);
  }

  private post(message: { type: string } & Record<string, unknown>): void {
    if (!this.gone) this.panel?.post(message);
  }

  dispose(): void {
    this.gone = true;
    this.drafts.clear();
    this.replaying?.abort();
    this.testing?.abort();
    if (builders.get(this.id) === this) builders.delete(this.id);
  }

  /** A text is longer than the form takes, such as one from a rule file: say so where it is, or the page would wait. */
  private refuseLong({ type, seq, field, text }: TooLong): void {
    if (type === "test") this.post({ type: "tested", seq, state: "failed", text, field });
    else if (type === "replay") this.post({ type: "replayed", state: "failed", text, field });
    else this.post({ type: "draft", seq, ok: false, field, error: text, name: this.base?.fields.id ?? "" });
    if (type === "save") this.post({ type: "kept", seq, text, field });
  }

  private async message(m: FromBuilder): Promise<void> {
    if ("form" in m && m.round !== this.round) return;
    switch (m.type) {
      case "change": return this.changed(m.seq, m.form, m.test);
      case "test": return this.runTest(m.seq, m.form, m.test);
      case "replay": return this.replay(m.form);
      case "stop": return this.replaying?.abort();
      case "save": return this.save(m.seq, m.form, m.test);
      case "restore": case "discard": {
        const offer = this.offer;
        this.offer = undefined;
        if (m.type === "discard" && !this.dirty) this.keep(undefined);
        if (m.type === "discard" || !offer) return;
        [this.form, this.test, this.untouched] = [offer.form, offer.test, ""];
        return this.start("Your unsaved work is back.");
      }
      case "handWritten": return openRuleText(this.project, "linter-passes", commandRule);
      case "docs": return void docsButton.run();
      case "openFile": return this.base && void (await openAt(this.project, this.base.source));
    }
  }

  private changed(seq: number, form: Form, test: TestCase): void {
    [this.form, this.test] = [form, test];
    const now = JSON.stringify({ ...form, id: form.idTyped ? form.id : "" });
    this.untouched ??= now;
    const dirty = now !== this.untouched;
    if (dirty) this.keep({ form, test, at: Date.now(), base: this.base?.text ?? "" });
    else if (this.dirty) this.keep(undefined);
    this.dirty = dirty;
    if (form.kind !== "command") this.drafts.push({ seq, form });
  }

  // --- what the engine says of it ---------------------------------------------------------------------------------

  /** The rule file the form makes. The engine suggests a name until someone types one. */
  private async draft(form: Form): Promise<Draft> {
    const ask = async (id: string) => readDraft(await this.project.request("rules/draft", { ...fieldsOf(form, id), ...(this.base ? { replaces: this.base.source } : {}) }, { timeoutMs: 30_000 }));
    try {
      if (form.idTyped && form.id.trim()) return await ask(form.id.trim());
      if (this.base) return await ask(this.base.fields.id);
      const taken = takenIds(this.project.rules, this.project.broken);
      if (form.kind === "grep" && form.find === "literal") {
        const suggested = await ask("");
        if (suggested.ok ? !taken.includes(suggested.id) : suggested.field !== "id") return suggested;
      }
      return await ask(freeId(suggestId(form), taken));
    } catch (error) {
      this.app.log(`rule form: ${(error as Error).message}`);
      return { ok: false, field: "", error: (error as EngineError).code === CODES.timeout ? `Checking this took too long. ${SLOW_PATTERN}` : (error as Error).message };
    }
  }

  private showDraft(seq: number, draft: Draft, form: Form): void {
    const name = draft.ok ? draft.id : this.base?.fields.id ?? freeId(suggestId(form), takenIds(this.project.rules, this.project.broken));
    this.post({ type: "draft", seq, ...draft, name, ...(draft.ok ? { path: this.base?.source ?? draft.path, same: !!this.base && this.unchanged(this.base, form) } : {}) });
  }

  /** Whether the form still says what the rule's file says, however that is written there. */
  private unchanged(base: Base, form: Form): boolean {
    return JSON.stringify(fieldsOf(form, base.fields.id)) === JSON.stringify(fieldsOf(formOf(base.fields)));
  }

  /** Why the engine for slow work can't take this now. It does one thing at a time, and stopping one stops the other. */
  private busy(): string {
    if (this.replaying) return "The rule is being tried on past commits. Wait for that, or stop it, and try again.";
    if (this.testing) return "A test is still running. Wait for it and try again.";
    return this.app.checks.running(this.project) ? "Your changes are being checked. Wait for that, or cancel it, and try again." : "";
  }

  private failure(error: unknown, slow: string): string {
    const e = error as EngineError;
    this.app.log(`rule form: ${e.message}`);
    return e.code === CODES.timeout ? slow : e.code === CODES.cancelled ? "It was stopped before it finished." : e.message;
  }

  private async runTest(seq: number, form: Form, test: TestCase): Promise<void> {
    const failed = (text: string, field = "") => this.post({ type: "tested", seq, state: "failed", text, field });
    if (!test.file.trim()) return failed("Say which file the code is in, such as app/orders.py.", "file");
    if (!test.after.trim()) return failed("Put some code in “Code after your change” first, such as a line the rule should catch.", "after");
    const busy = this.busy();
    if (busy) return failed(busy);
    this.post({ type: "tested", seq, state: "running" });
    const abort = (this.testing = new AbortController());
    try {
      const rule = fieldsOf(form, form.id.trim() || freeId(suggestId(form), []));
      const result = readPlayground(await this.project.request("playground/test", { rule, ...filesOf(test) }, { role: "worker", timeoutMs: 30_000, signal: abort.signal }));
      if (!result.ok) return failed(result.error, result.field === "files" ? "file" : result.field);
      this.post({ type: "tested", seq, state: "done", view: testView(result, test.file), code: test.after });
    } catch (error) {
      failed(this.failure(error, `The test took too long, so it was stopped. ${SLOW_PATTERN}`));
    } finally {
      this.testing = undefined;
    }
  }

  private async replay(form: Form): Promise<void> {
    const failed = (text: string, field = "") => this.post({ type: "replayed", state: "failed", text, field });
    if (this.project.info?.git === false) return failed("This project is not in a git repository, so it has no past commits.");
    const busy = this.busy();
    if (busy) return failed(busy);
    this.post({ type: "replayed", state: "running" });
    const abort = (this.replaying = new AbortController());
    try {
      const rule = fieldsOf(form, form.id.trim() || freeId(suggestId(form), []));
      const result = readReplay(await this.project.request("rules/replay", { rule, n: REPLAY_COMMITS }, { role: "worker", timeoutMs: 300_000, signal: abort.signal }));
      if (!result.ok) return failed(result.error);
      this.replayed = sameCheck(form, this.form);
      this.post({ type: "replayed", state: "done", view: replayView(result) });
    } catch (error) {
      if (abort.signal.aborted) this.post({ type: "replayed", state: "stopped" });
      else failed(this.failure(error, `This took longer than five minutes, so it was stopped. ${SLOW_PATTERN}`));
    } finally {
      this.replaying = undefined;
    }
  }

  // --- saving -----------------------------------------------------------------------------------------------------

  private async save(seq: number, form: Form, test: TestCase): Promise<void> {
    if (this.saving || form.kind === "command") return;
    this.saving = true;
    [this.form, this.test] = [form, test];
    const refused = (text = "", field = "") => this.post({ type: "kept", seq, text, field });
    try {
      const draft = await this.draft(form);
      this.showDraft(seq, draft, form);
      if (!draft.ok) return refused(draft.error, draft.field);
      await (this.base ? this.change(this.base, form, draft, refused) : this.create(form, draft, refused));
    } catch (error) {
      refused(this.failure(error, "Saving took too long. Look whether the file is there before you try again."));
    } finally {
      this.saving = false;
    }
  }

  private async create(form: Form, draft: Draft & { ok: true }, refused: (text?: string, field?: string) => void): Promise<void> {
    const { project } = this, fields = fieldsOf(form, draft.id);
    const saved = readSaved(await project.request("rules/save", { ...fields }));
    if (!saved.ok) return refused(saved.error, saved.field);
    await this.settled(saved.path, fields);
    await openAt(project, saved.path, null, { preview: false });
    const means = fields.kind === "guidance" ? "is saved. Agents get it when they work on its files; nothing is checked." : fields.trial ? "is saved, on trial: it reports what it finds, and blocks nothing." : "is saved, and it blocks: a finding fails tiffinai check.";
    const replay = { title: "Replay on Past Commits", run: () => vscode.commands.executeCommand("tiffinai.replayRule", refTo(project, { rule: draft.id })) };
    void tell("info", `${draft.id} ${means}`, ...(fields.kind === "guidance" || this.replayed || project.info?.git === false ? [] : [replay]));
  }

  /** Show what would change, ask, and make the change in the editor. */
  private async change(base: Base, form: Form, draft: Draft & { ok: true }, refused: (text?: string, field?: string) => void): Promise<void> {
    if (this.unchanged(base, form) || normal(draft.text) === normal(base.text)) return refused("Nothing is different from the file yet.");
    const uri = uriOf(this.project, base.source);
    if (!uri) return refused(`${base.source} is not a file of the project.`);
    if (!(await stillSays(uri, base.text))) return this.conflict(base, refused);
    const fields = fieldsOf(form, draft.id), preview = showPreview(base.source, draft.text);
    await vscode.commands.executeCommand("vscode.diff", uri, preview.uri, `${draft.id}: the file ↔ your change`, { preview: true });
    const yes = "Save Change";
    const picked = await vscode.window.showWarningMessage(`Save this change to ${base.source}?`, { modal: true, detail: [sayChange(base.fields, fields), "The difference is shown in the editor. You can undo the change there."].filter(Boolean).join("\n\n") }, yes);
    await preview.close();
    this.reveal();
    if (picked !== yes) return refused();
    const written = await replaceText(uri, base.text, draft.text);
    if (written === "changed") return this.conflict(base, refused);
    if (written === "failed") return refused(`${base.source} could not be saved. If it is open with your change in it, save it there.`);
    await this.settled(base.source, fields);
    void tell("info", `${base.source} is saved.`);
  }

  private conflict(base: Base, refused: (text?: string) => void): void {
    refused(`${base.source} has changed since this form read it, so nothing was saved.`);
    void tell(
      "warning", `${base.source} has changed since the rule form read it. Nothing was saved, so that no other change is lost.`,
      { title: "Open the File", run: () => openAt(this.project, base.source) },
      { title: "Read It Again", run: () => { this.dirty = false; return openBuilder(this.app, this.project, { replaces: base.source }); } }, // what was typed is offered there
    );
  }

  /** The rule is in its file now: from here on the page edits that file. */
  private async settled(path: string, fields: RuleFields): Promise<void> {
    this.keep(undefined);
    [this.dirty, this.saved, this.untouched, this.from] = [false, true, undefined, ""];
    await this.project.refresh();
    const file = readRuleFile(await this.project.request("rules/read", { source: path }));
    if (!file.ok || !file.editable || !file.fields) {
      this.panel?.view.dispose();
      return;
    }
    this.base = { source: file.source || path, text: file.text, fields: file.fields };
    this.form = formOf(file.fields, true);
    this.rename(`builder:${this.project.folder}:${this.base.source}`); // so that Create Rule opens a new form, not this one
    this.start(`Saved in ${path}. ${fields.kind === "guidance" ? "It is text for agents: nothing is checked." : fields.trial ? "It is on trial: it reports, and blocks nothing." : "It blocks."}`);
  }
}

// --- rule files -------------------------------------------------------------------------------------------------

const previews = new Map<string, string>();
let previewed = 0;

/** Serves the text of a rule that is not saved yet, for the right side of a difference. */
export function registerPreviews(app: App): void {
  app.context.subscriptions.push(vscode.workspace.registerTextDocumentContentProvider(PREVIEW, { provideTextDocumentContent: (uri) => previews.get(uri.toString()) ?? "" }));
}

function showPreview(source: string, text: string): { uri: vscode.Uri; close: () => Promise<void> } {
  const uri = vscode.Uri.from({ scheme: PREVIEW, path: `/${source}`, query: String(++previewed) });
  previews.set(uri.toString(), text);
  const close = async () => {
    const tab = vscode.window.tabGroups.all.flatMap((g) => g.tabs).find((t) => t.input instanceof vscode.TabInputTextDiff && t.input.modified.toString() === uri.toString());
    if (tab) await vscode.window.tabGroups.close(tab, true);
    previews.delete(uri.toString());
  };
  return { uri, close };
}

/** Whether a file still holds ``text``: on disk, and in the editor if it is open there with changes. */
async function stillSays(uri: vscode.Uri, text: string): Promise<boolean> {
  try {
    const disk = new TextDecoder().decode(await vscode.workspace.fs.readFile(uri)), doc = await vscode.workspace.openTextDocument(uri);
    return normal(disk) === normal(text) && normal(doc.getText()) === normal(text);
  } catch {
    return false; // deleted, or it can't be read
  }
}

/** Put ``text`` in a file through the editor, so that undo works, if it still holds ``before``. */
export async function replaceText(uri: vscode.Uri, before: string, text: string): Promise<"saved" | "changed" | "failed"> {
  if (!(await stillSays(uri, before))) return "changed";
  const doc = await vscode.workspace.openTextDocument(uri), now = doc.getText();
  const edit = minimalEdit(now, normal(text).replace(/\n/g, doc.eol === vscode.EndOfLine.CRLF ? "\r\n" : "\n"));
  const change = new vscode.WorkspaceEdit();
  change.replace(uri, new vscode.Range(doc.positionAt(edit.start), doc.positionAt(edit.end)), edit.text);
  return (await vscode.workspace.applyEdit(change)) && (await doc.save()) ? "saved" : "failed";
}

/** Open a rule file that is not on disk yet, to look at and save by hand. Its name is one that is free. */
export async function openRuleText(project: Project, wanted: string, text: (id: string) => string): Promise<void> {
  const taken = takenIds(project.rules, project.broken);
  let id = freeId(wanted, taken), uri: vscode.Uri | undefined;
  for (;;) {
    uri = uriOf(project, `.context/rules/${id}.md`);
    if (!uri) return void tell("warning", `${id} can't be the name of a rule file.`);
    const there = await vscode.workspace.fs.stat(uri).then(() => true, () => false);
    if (!there) break;
    taken.push(id);
    id = freeId(id, taken);
  }
  const doc = await vscode.workspace.openTextDocument(uri.with({ scheme: "untitled" }));
  const editor = await vscode.window.showTextDocument(doc, { preview: false });
  if (!doc.getText()) await editor.edit((e) => e.insert(new vscode.Position(0, 0), text(id)));
}

/** A test's first values for a line someone selected. */
export const selected = (file: string, line: string, paths: string): BuilderStart["example"] => ({ file: file || exampleFile(splitList(paths)), before: "", after: line });
