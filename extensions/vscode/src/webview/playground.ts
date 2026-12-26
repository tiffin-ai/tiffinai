// The rule playground: a rule and an example, tested by the real checker in an engine of our own (sandbox.ts). It
// writes nothing in the project. The page is media/webview/playground.js; what it sends is read in libraryModel.ts.

import * as vscode from "vscode";
import { App, supports, tell, usable } from "../app";
import { CODES, EngineError } from "../engine/client";
import { Draft, readDraft, readExamples, readPlayground } from "../engine/protocol";
import { Ref } from "../shared/refs";
import { count } from "../shared/util";
import { Project } from "../workspace/project";
import { openBuilder } from "./builder";
import { Message, openPanel, Panel } from "./host";
import { guideStep, LIMITS, Play, Problem, readPlay, readRule, Run, sayRule, showRun, Start, startOf, TEST_SECONDS } from "./libraryModel";
import { sandbox } from "./sandbox";

export interface PlayOptions {
  project?: Project; // whose rule or template it is; else the one at hand
  ref?: Ref; // the project's rule that is being tested
  run?: boolean; // test it at once
  guide?: boolean; // the demo's steps above it
}

let bench: Bench | undefined;

/** Open the playground with a rule and an example, or with the first example. False if it can't be shown here. */
export async function openPlayground(app: App, start?: Start, options: PlayOptions = {}): Promise<boolean> {
  const engine = await sandbox(app, "playground/test");
  if (!engine || !supports(engine, "playground/test", "The rule playground")) return false;
  const examples = readExamples(await engine.request("playground/examples")).map(startOf);
  const first = start ?? examples[0];
  if (!first) throw new Error("the engine sent no examples");
  bench?.dispose();
  bench = new Bench(app, options);
  const { onMessage, dispose } = bench;
  const panel = openPanel(app, { id: "playground", title: "Rule Playground", script: "playground", keep: true, onMessage, onClosed: dispose });
  bench.panel = panel;
  void (options.project ?? app.manager.active)?.ensure(); // for the preview: it says so when it is there
  panel.post({ type: "start", start: first, examples, target: bench.target?.name ?? "", limits: { max: LIMITS, seconds: TEST_SECONDS }, run: !!options.run,
    guide: !!options.guide, folder: !!vscode.workspace.workspaceFolders?.length, rule: !!options.ref });
  return true;
}

/** The project a new rule goes into, or undefined after saying what is missing. */
export async function projectForRules(app: App, project?: Project): Promise<Project | undefined> {
  if (!vscode.workspace.workspaceFolders?.length) {
    void tell("info", "Rules are files in a project. Open its folder first.", { title: "Open Folder", run: () => vscode.commands.executeCommand("vscode.openFolder") });
    return undefined;
  }
  const own = project && app.manager.projects.includes(project) && (await project.ensure()) ? project : await usable(app);
  if (!own || own.info?.initialized) return own;
  void tell("info", `Rules are files in a project, and ${own.name} is not set up for them yet. You see every file that would be added before anything changes.`,
    { title: "Set Up This Project", run: () => vscode.commands.executeCommand("tiffinai.initProject") });
  return undefined;
}

/** Where the page's links may lead. */
const PLACES: Record<string, string> = { folder: "vscode.openFolder", setup: "tiffinai.initProject", createRule: "tiffinai.createRule",
  templates: "tiffinai.browseTemplates", terminal: "tiffinai.demoTerminal" };

/** One use of the playground: what was tested last, and the test that runs now. */
class Bench {
  panel?: Panel;
  private last?: Run;
  private step = 1;
  private turn = 0; // the test whose result is still wanted
  private earlier: Promise<unknown> = Promise.resolve();
  private listening: vscode.Disposable;
  private told: string;

  constructor(private app: App, private options: PlayOptions) {
    this.told = this.target?.name ?? "";
    this.listening = app.manager.onDidChange(() => {
      const name = this.target?.name ?? "";
      if (name === this.told) return;
      this.told = name;
      this.panel?.post({ type: "target", target: name }); // the project was set up while the playground was open
    });
  }

  /** The project whose rules this could become one of, if it is set up. */
  get target(): Project | undefined {
    const { manager } = this.app, own = this.options.project;
    const project = own && manager.projects.includes(own) ? own : manager.active;
    return project?.usable && project.info?.initialized ? project : undefined;
  }

  readonly dispose = (): void => {
    this.turn++;
    this.listening.dispose();
  };

  readonly onMessage = async (m: Message, panel: Panel): Promise<void> => {
    const seq = typeof m.seq === "number" ? m.seq : 0;
    switch (m.type) {
      case "run": return this.run(m, seq, panel);
      case "cancel":
        this.turn++;
        return panel.post({ type: "result", seq, ok: false, field: "", error: "Cancelled.", cancelled: true });
      case "fresh": // another example, or the same from its start: nothing to compare with
        this.turn++;
        this.last = undefined;
        this.step = 1;
        return;
      case "draft": return this.draft(m, seq, panel);
      case "create": return this.create(m, panel);
      case "edit": return void (this.options.ref && (await vscode.commands.executeCommand("tiffinai.editRule", this.options.ref)));
      case "go": return void (typeof m.to === "string" && Object.hasOwn(PLACES, m.to) && (await vscode.commands.executeCommand(PLACES[m.to])));
    }
  };

  /** One test after the other, and of those that wait only the newest. One that nobody waits for any more is not ended:
   * the engine stops it after some seconds itself, and then also removes its temporary folder. */
  private async run(m: Message, seq: number, panel: Panel): Promise<void> {
    const turn = ++this.turn, read = readPlay(m), earlier = this.earlier;
    const answer = (result: Record<string, unknown>) => { if (turn === this.turn) panel.post({ type: "result", seq, ...result }); };
    if (!read.ok) return answer({ ...read });
    const test = (async () => {
      await earlier;
      if (turn === this.turn) answer(await this.test(read.play, () => turn === this.turn));
    })();
    this.earlier = test.catch(() => undefined);
    return test;
  }

  private async test(play: Play, wanted: () => boolean): Promise<Record<string, unknown>> {
    const failed = (error: string, field = "") => ({ ok: false, field, error });
    const engine = await sandbox(this.app, "playground/test");
    if (!engine) return failed("The checker is not running, so nothing was tested.");
    try {
      const result = readPlayground(await engine.request("playground/test", { ...play }, { role: "worker", timeoutMs: TEST_SECONDS * 1000 }));
      if (!result.ok || !wanted()) return result.ok ? {} : failed(result.error, result.field);
      const run = { play, result }, shown = showRun(run, this.last);
      this.last = run;
      this.step = guideStep(this.step, result);
      return { ok: true, shown, step: this.step };
    } catch (error) {
      const { code, message } = error as EngineError;
      if (code !== CODES.timeout) return failed(message);
      void engine.retry(); // the engine was ended with the pattern still running; have another ready for the next test
      return failed(`The pattern takes too long: the test was stopped after ${TEST_SECONDS} seconds. A repetition inside a repetition, such as (a+)+, is the usual reason.`, "pattern");
    }
  }

  /** The rule file as it would be written. From the project's engine, which also knows its files and other rules. For a
   * rule that is in the project already from our own, where its name is not taken. */
  private async draft(m: Message, seq: number, panel: Panel): Promise<void> {
    const read = readRule(m.rule);
    let says = "", about = "", warnings: string[] = [];
    const post = (d: Draft | Problem) => panel.post({ type: "draft", seq, says, about, warnings,
      ...(d.ok ? { ok: true, path: d.path, text: d.text } : { ok: false, field: d.field, error: d.error }) });
    if (!read.ok) return post(read);
    says = sayRule(read.rule);
    const ask = async (engine: Project) => readDraft(await engine.request("rules/draft", { ...read.rule }, { timeoutMs: 20_000 }));
    try {
      const project = this.options.ref ? undefined : this.target;
      if (project?.has("rules/draft")) {
        const own = await ask(project);
        if (own.ok) {
          if (own.files) about = `In ${project.name} it is about ${own.files.matched.toLocaleString("en-US")} of ${count(own.files.of, "file")}.`;
          warnings = own.warnings;
          return post(own);
        }
        if (own.field !== "id" || !read.rule.id) return post(own);
        warnings = [`In ${project.name}: ${own.error}`]; // the name is taken: show the file all the same
      }
      const engine = await sandbox(this.app, "rules/draft", true);
      post(engine ? await ask(engine) : { ok: false, field: "", error: "The checker is not running." });
    } catch (error) {
      post({ ok: false, field: "", error: (error as Error).message });
    }
  }

  private async create(m: Message, panel: Panel): Promise<void> {
    const read = readRule(m.rule);
    if (!read.ok) return panel.post({ type: "problem", field: read.field, error: read.error });
    const project = await projectForRules(this.app, this.options.project);
    if (!project) return;
    const files = readPlay(m); // an example that isn't finished is no reason not to make the rule
    const title = typeof m.title === "string" ? m.title.slice(0, 200) : "";
    await openBuilder(this.app, project, {
      fields: this.options.ref ? { ...read.rule, id: "" } : read.rule, ...(files.ok ? { example: { before: files.play.before, after: files.play.after } } : {}), from: title,
    });
  }
}
