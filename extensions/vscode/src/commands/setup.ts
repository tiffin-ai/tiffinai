// Getting started: installing the tiffinai command in a terminal you can see, setting a project up after a preview of
// every file, and the ways to help. Nothing here installs, writes or opens anything that wasn't asked for.

import { existsSync, readdirSync } from "node:fs";
import { homedir } from "node:os";
import * as vscode from "vscode";
import { App, attempt, DOCS, explain, openAt, tell, usable, withProgress } from "../app";
import { CODES, EngineError } from "../engine/client";
import { versionOf } from "../engine/locate";
import { InitPreview, readHealth, readInitPreview, readSuggestBrief } from "../engine/protocol";
import { projectFrom, refTo } from "../shared/refs";
import { count } from "../shared/util";
import { dropSandbox } from "../webview/sandbox";
import { Project } from "../workspace/project";
import { livePage } from "./pages";
import { Choice, findTools, initArgs, installChoices, OPTIONS, SetupInput, SetupOptions, setupPage } from "./pagesModel";

const run = (command: string, ...args: unknown[]) => vscode.commands.executeCommand(command, ...args);
const browse = (url: string) => vscode.env.openExternal(vscode.Uri.parse(url));
const setSetting = (path: string | undefined) => vscode.workspace.getConfiguration("tiffinai").update("executable", path, vscode.ConfigurationTarget.Global);

// --- the tiffinai command -------------------------------------------------------------------------------------

/** An installation that was started here, in a terminal the user sees. */
interface Job {
  before: string; // the version there was; "" for none
  update: boolean;
  poll?: NodeJS.Timeout;
}

class Installer {
  private jobs = new Map<vscode.Terminal, Job>();
  private looking: Promise<boolean> = Promise.resolve(false); // one after the other, so that it is found, and told, once

  constructor(private app: App) {
    // The command may also be installed in a terminal of the user's own, in this window or another program. Looking is
    // cheap, a few files on the PATH, and is only done while there is none.
    const missing = () => { if (!app.manager.cli.path) void this.look(false); };
    app.context.subscriptions.push(
      vscode.window.onDidChangeWindowState((state) => { if (state.focused) missing(); }),
      vscode.window.onDidCloseTerminal((terminal) => {
        const job = this.jobs.get(terminal);
        if (job) void this.ended(terminal, job);
        else missing();
        this.drop(terminal);
      }),
      { dispose: () => [...this.jobs.keys()].forEach((terminal) => this.drop(terminal)) },
    );
    // Only in terminals with shell integration, and not in every editor made from VS Code.
    if (typeof vscode.window.onDidEndTerminalShellExecution === "function") {
      app.context.subscriptions.push(vscode.window.onDidEndTerminalShellExecution((e) => {
        const job = this.jobs.get(e.terminal);
        if (!job) missing();
        else if (/tiffin/.test(e.execution.commandLine.value)) void this.ended(e.terminal, job, e.exitCode); // not the shell's own start-up commands
      }));
    }
  }

  private drop(terminal: vscode.Terminal): void {
    clearInterval(this.jobs.get(terminal)?.poll);
    this.jobs.delete(terminal);
  }

  /** Type the command in a new terminal and run it there: the user picked it, and sees what it does. */
  async start(command: string, update: boolean): Promise<void> {
    const before = await this.app.manager.version();
    // On Windows an update can't replace a program that runs. Our engines start again when they are needed.
    if (update && process.platform === "win32") {
      for (const project of this.app.manager.projects) project.stopEngines();
      dropSandbox();
    }
    // In the home folder, not the project: some shells run a file of the current folder before one on the PATH.
    const terminal = vscode.window.createTerminal({ name: update ? "Update tiffinai" : "Install tiffinai", cwd: homedir(), iconPath: new vscode.ThemeIcon("cloud-download") });
    const job: Job = { before, update };
    this.jobs.set(terminal, job);
    terminal.show();
    terminal.sendText(command, true);
    if (update) return; // the file is there already, so only the end of the command says anything
    const until = Date.now() + 15 * 60_000;
    job.poll = setInterval(() => {
      if (Date.now() > until) clearInterval(job.poll);
      else if (!this.app.manager.cli.path) void this.look(true);
    }, 4_000);
  }

  /** See whether the command is there now, and say so once when it is. ``ours``: it was installed from here. */
  private look(ours: boolean): Promise<boolean> {
    this.looking = this.looking.then(async () => {
      const { manager } = this.app;
      if (manager.cli.path) return true;
      await manager.lookAgain();
      if (!manager.cli.path) return false;
      const next = ours || this.jobs.size > 0;
      [...this.jobs.keys()].forEach((t) => this.drop(t));
      void attempt(this.app, "tiffinai was found, but could not be used", () => this.found(next));
      return true;
    }).catch((error: Error) => {
      this.app.log(`look again: ${error.message}`);
      return false;
    });
    return this.looking;
  }

  private async ended(terminal: vscode.Terminal, job: Job, exitCode?: number): Promise<void> {
    const { app } = this;
    if (job.update) {
      await app.manager.retry();
      const version = await app.manager.version();
      if (version && version !== job.before) {
        this.drop(terminal);
        await this.found(true, `tiffinai is updated: ${version}${job.before ? `, from ${job.before}` : ""}.`);
      } else if (exitCode !== undefined && version) {
        // A second installation can end well, and the first one still come first.
        const why = exitCode ? "The terminal shows why." : `The command ended, but this is the one that is used: ${app.manager.cli.path}. If the new one is somewhere else, choose it.`;
        void tell("warning", `tiffinai is still ${version}. ${why}`, ...(exitCode ? [] : [{ title: "Set Its Path…", run: () => choosePath(app) }]), { title: "Other Ways", run: () => run("tiffinai.install") }, { title: "Troubleshooting", run: () => run("tiffinai.openTroubleshooting") });
      }
      return;
    }
    if ((await this.look(true)) || exitCode === undefined || !this.jobs.has(terminal)) return;
    const { cli } = app.manager;
    if (!exitCode && cli.path === undefined && cli.problem === "setting") {
      void tell("warning", `The command ended, but your settings still name ${cli.setting}, which is not there. Clear it to use the tiffinai on your PATH.`, { title: "Clear the Setting", run: () => clearPath(app) });
      return;
    }
    const other = { title: "Other Ways", run: () => run("tiffinai.install") };
    if (exitCode) void tell("warning", `The installation ended with exit code ${exitCode}, so there is no tiffinai command yet. The terminal shows why.`, other);
    else {
      void tell("warning", "The command ended, but tiffinai is not on your PATH, nor where uv, pip and pipx put commands. Did pip put it in a virtual environment? VS Code doesn't look in those: install it with uv, or set its path.",
        { title: "Set Its Path…", run: () => choosePath(app) }, other, { title: "Troubleshooting", run: () => run("tiffinai.openTroubleshooting") });
    }
  }

  /** ``ours``: it was installed from here, so what comes next is part of the same thing. */
  private async found(ours: boolean, said?: string): Promise<void> {
    const { manager } = this.app;
    const version = await manager.version();
    const text = said ?? `Found tiffinai${version ? ` ${version}` : ""}.`;
    const project = manager.active;
    if (project) await project.ensure();
    if (project?.state === "incompatible") return explain(this.app, project);
    if (project?.state !== "notSetUp") return tell("info", text);
    if (!ours) return tell("info", `${text} ${project.name} is not set up yet.`, { title: "Set Up This Project", run: () => run("tiffinai.initProject") });
    void tell("info", text);
    await openSetup(this.app, project);
  }

  /** The question: what to do about a missing or old command. */
  async ask(): Promise<void> {
    const { manager } = this.app;
    const version = await manager.version();
    const tools = findTools({ env: process.env, platform: process.platform, home: homedir(), exists: existsSync, folders: (path) => { try { return readdirSync(path); } catch { return []; } } });
    const choices = installChoices(manager.cli, version, tools);
    const picked = await pickChoice(choices, manager.cli.path
      ? { title: `Update tiffinai${version ? ` (this is ${version})` : ""}`, placeHolder: "What you pick runs in a terminal, where you can see and stop it" }
      : { title: "Install tiffinai", placeHolder: "Tiffin AI's checks run on your computer, in the tiffinai command. What you pick runs in a terminal you can see" });
    switch (picked?.id) {
      case "run": return this.start(picked.command as string, !!manager.cli.path);
      case "getUv": return void vscode.env.openExternal(vscode.Uri.parse("https://docs.astral.sh/uv/getting-started/installation/"));
      case "copy": return copyCommand(picked.command as string);
      case "path": return choosePath(this.app);
      case "clearPath": return clearPath(this.app);
      case "setting": return void run("workbench.action.openSettings", "tiffinai.executable");
      case "again": return void run("tiffinai.retry");
      case "help": return void run("tiffinai.openTroubleshooting");
    }
  }
}

/** Search for the command again instead of using a path that is wrong. */
async function clearPath(app: App): Promise<void> {
  await setSetting(undefined);
  await retry(app);
}

async function copyCommand(command: string): Promise<void> {
  await vscode.env.clipboard.writeText(command);
  await tell("info", `Copied: ${command}`);
}

/** Each way to install, with a button to copy its command instead of running it. */
function pickChoice(choices: Choice[], about: { title: string; placeHolder: string }): Promise<Choice | undefined> {
  type Item = vscode.QuickPickItem & { choice?: Choice };
  const pick = vscode.window.createQuickPick<Item>();
  const copy: vscode.QuickInputButton = { iconPath: new vscode.ThemeIcon("copy"), tooltip: "Copy the command" };
  const item = (choice: Choice): Item => ({ label: `$(${choice.icon}) ${choice.label}`, description: choice.description, detail: choice.detail, buttons: choice.id === "run" ? [copy] : [], choice });
  const main = (c: Choice) => c.id === "run" || c.id === "getUv" || c.id === "clearPath" || c.id === "copy";
  pick.items = [...choices.filter(main).map(item), { label: "It is installed already", kind: vscode.QuickPickItemKind.Separator }, ...choices.filter((c) => !main(c)).map(item)];
  pick.title = about.title;
  pick.placeholder = about.placeHolder;
  pick.matchOnDescription = pick.matchOnDetail = pick.ignoreFocusOut = true;
  return new Promise((resolve) => {
    pick.onDidAccept(() => { resolve(pick.selectedItems[0]?.choice); pick.hide(); });
    pick.onDidTriggerItemButton((e) => { if (e.item.choice?.command) void copyCommand(e.item.choice.command); });
    pick.onDidHide(() => { resolve(undefined); pick.dispose(); });
    pick.show();
  });
}

/** Ask for the file, and keep it in the user's own settings if it answers as tiffinai does. */
async function choosePath(app: App): Promise<void> {
  const picked = await vscode.window.showOpenDialog({
    title: "Choose the tiffinai file", openLabel: "Use This File", canSelectMany: false, defaultUri: vscode.Uri.file(app.manager.cli.path ?? homedir()),
    ...(process.platform === "win32" ? { filters: { Programs: ["exe"] } } : {}),
  });
  const file = picked?.[0]?.fsPath;
  if (!file) return;
  if (!/tiffinai/i.test(file.replace(/^.*[\\/]/, ""))) {
    await tell("warning", "That file is not called tiffinai, so it was not used. The command is a file named tiffinai, or tiffinai.exe on Windows.", { title: "Choose Another…", run: () => choosePath(app) });
    return;
  }
  if (vscode.workspace.isTrusted && !(await versionOf(file))) { // nothing is run in a folder you don't trust
    await tell("warning", "That file did not answer with a version, so it was not used.", { title: "Choose Another…", run: () => choosePath(app) });
    return;
  }
  await setSetting(file); // the project manager listens to it, and looks again
  await retry(app);
}

/** Look for the command and start the engine again, and say what came of it. */
async function retry(app: App): Promise<void> {
  const works = await withProgress("Looking for tiffinai", () => app.manager.retry(), true);
  const project = app.manager.active;
  const install = { title: "Install…", run: () => run("tiffinai.install") };
  if (!app.manager.cli.path) {
    const { cli } = app.manager, setting = cli.path === undefined && cli.problem === "setting" ? cli.setting : "";
    return tell("warning", setting ? `Your settings name ${setting}, and it is not there.` : "tiffinai was not found on your PATH, nor where uv, pip and pipx put commands.", install,
      setting ? { title: "Open Setting", run: () => run("workbench.action.openSettings", "tiffinai.executable") } : { title: "Set Its Path…", run: () => choosePath(app) });
  }
  if (!vscode.workspace.isTrusted) return tell("info", "Found tiffinai. It is not run in this folder until you trust it.", { title: "Manage Trust", run: () => run("workbench.trust.manage") });
  if (!project) return tell("info", `Found tiffinai ${await app.manager.version()}. Open a folder to use it.`, { title: "Open Folder", run: () => run("vscode.openFolder") });
  if (!works) return explain(app, project);
  return tell("info", `tiffinai ${project.engineVersion} runs in ${project.name}.`);
}

// --- setting a project up -------------------------------------------------------------------------------------

/** Whether the project has instructions an agent could take checks from. */
async function hasInstructions(project: Project): Promise<boolean> {
  if (!project.has("suggest/brief")) return false;
  try {
    return readSuggestBrief(await project.request("suggest/brief")).files.length > 0;
  } catch {
    return false; // then it is only not offered here
  }
}

/** Colours are for a terminal. NO_COLOR is set too, but what a tool of its own prints may still have them. */
const plain = (text: string): string => text.replace(/\u001b\[[0-9;]*m/g, "").trim();

/** What a project that is set up has now. A team that left something out is not offered it as if it were chosen. */
async function presentOptions(app: App, project: Project): Promise<SetupOptions> {
  const all = { hooks: true, mcp: true, codex: true };
  if (!project.info?.initialized) return all;
  try {
    const items = readHealth(await project.request("doctor/run")).sections.flatMap((s) => s.items);
    const has = (label: string) => items.some((i) => i.label === label && i.status !== "note");
    const codex = { hooks: has("Codex hooks"), mcp: has("MCP server (Codex)") };
    return { hooks: has("Claude Code hooks") || codex.hooks, mcp: has("MCP server (Claude Code)") || codex.mcp, codex: codex.hooks || codex.mcp };
  } catch (error) {
    app.log(`setup: ${(error as Error).message}`);
    return all;
  }
}

async function openSetup(app: App, chosen?: Project): Promise<void> {
  const project = chosen ?? (await usable(app, vscode.window.activeTextEditor?.document.uri));
  if (!project) return;
  const options: SetupOptions = await presentOptions(app, project);
  let step: SetupInput["step"] = "loading", preview: InitPreview | undefined, said: string | undefined, suggest = false, asked = 0;
  const model = () => setupPage({ name: project.name, options, initialized: !!project.info?.initialized, step, preview, said, suggest, offPath: !!app.manager.cli.path && app.manager.cli.from === "known folder" });

  const look = async () => {
    const mine = ++asked;
    [step, preview, said] = ["loading", undefined, undefined];
    page.draw(model());
    let found: InitPreview | undefined, text: string | undefined;
    try {
      if (project.has("init/preview")) found = readInitPreview(await project.request("init/preview", { ...options }, { role: "worker", timeoutMs: 120_000 }));
      else {
        const { code, stdout, stderr } = await project.runCli([...initArgs(options), "--dry-run"], { timeoutMs: 120_000 }); // before 0.15
        text = plain(`${stdout}\n${stderr}`);
        if (code) found = { ok: false, error: text || `tiffinai init --dry-run ended with exit code ${code}.` };
      }
    } catch (error) {
      app.log(`preview of setup: ${(error as Error).message}`);
      found = { ok: false, error: (error as Error).message };
    }
    if (mine !== asked) return; // another choice was made meanwhile, or it is being set up
    [step, preview, said] = ["preview", found, text];
    page.draw(model());
  };

  const apply = async () => {
    if (step !== "preview" || (preview && !preview.ok)) return;
    const changes = preview?.ok ? preview.changes : undefined;
    const what = changes ? `This writes ${count(changes.length, "file")} in ${project.name}, those the preview lists` : `This writes the files the preview lists in ${project.name}`;
    const button = changes && project.info?.initialized ? "Apply Changes" : "Set Up";
    const answer = await vscode.window.showWarningMessage(`Set up Tiffin AI in ${project.name}?`, { modal: true, detail: `${what}, by running tiffinai ${initArgs(options).join(" ")}. What is in your files stays. tiffinai uninstall takes the hooks and the MCP server out again; the .context/ folder stays until you delete it.` }, button);
    if (answer !== button || step !== "preview") return;
    asked++;
    step = "running";
    page.draw(model());
    try {
      const done = await withProgress(`Setting up ${project.name}`, (signal) => project.runCli(initArgs(options), { signal }));
      const text = plain(`${done.stdout}\n${done.stderr}`);
      app.log(`tiffinai ${initArgs(options).join(" ")} in ${project.root}: exit code ${done.code}\n${text}`);
      await project.refresh();
      const ready = !done.code && !!project.info?.initialized;
      if (ready) suggest = await hasInstructions(project);
      [step, said] = [ready ? "done" : "failed", ready ? text : text.split("\n").slice(-12).join("\n")];
    } catch (error) {
      const stopped = (error as EngineError).code === CODES.cancelled;
      if (!stopped) app.log(`setup: ${(error as Error).message}`);
      await project.refresh();
      [step, said] = ["failed", stopped ? "You cancelled it." : (error as Error).message];
    }
    page.draw(model());
  };

  const page = livePage(app, `setup:${project.folder}`, model(), {
    toggle: (arg) => {
      const [key, to] = arg.split(":");
      const option = OPTIONS.find((o) => o === key);
      if (!option || step === "running") return undefined;
      options[option] = to === "on";
      return look();
    },
    preview: () => (step === "running" ? undefined : look()),
    apply,
    open: (file) => openAt(project, file),
    output: () => app.output.show(),
    help: () => run("tiffinai.openTroubleshooting"),
    health: () => run("tiffinai.doctor", refTo(project, {})),
    createRule: () => run("tiffinai.createRule", refTo(project, {})),
    templates: () => run("tiffinai.browseTemplates"),
    suggest: () => run("tiffinai.suggestChecks", refTo(project, {})),
    check: () => run("tiffinai.checkContribution", refTo(project, {})),
  });
  await look();
}

export function register(app: App): void {
  const installer = new Installer(app);
  const command = (name: string, what: string, fn: (arg?: unknown) => unknown) => vscode.commands.registerCommand(`tiffinai.${name}`, (arg?: unknown) => attempt(app, what, () => fn(arg)));
  app.context.subscriptions.push(
    command("getStarted", "The walkthrough could not be opened", () => app.manager.showSteps(() => run("workbench.action.openWalkthrough", "tiffin-ai.tiffinai#start", false))),
    command("install", "That did not work", () => installer.ask()),
    command("retry", "Looking for tiffinai did not work", () => retry(app)),
    command("initProject", "Setup could not be previewed", (arg) => openSetup(app, projectFrom(app, arg))),
    command("previewInit", "Setup could not be previewed", (arg) => openSetup(app, projectFrom(app, arg))),
    command("openDocs", "The documentation could not be opened", () => browse(DOCS)),
    command("openTroubleshooting", "The documentation could not be opened", () => browse(`${DOCS}/first-run#when-something-doesnt-work`)),
    command("openSettings", "The settings could not be opened", () => run("workbench.action.openSettings", "@ext:tiffin-ai.tiffinai")),
    command("showOutput", "The output could not be shown", () => app.output.show()),
  );
}
