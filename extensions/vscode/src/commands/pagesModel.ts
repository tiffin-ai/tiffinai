// Turns the engine's answers into pages: setup, project health, insights, a context preview, a routing recommendation
// and the rules of a file. Plain Node, so every state can be tested: setup.ts and pages.ts ask, show and act.

import { FULL_VERSION, INSTALL, Lookup, MIN_VERSION, older, onPath, World } from "../engine/locate";
import type { ContextPreview, ContextRule, FileRule, Health, HealthItem, InitPreview, Insights, ReworkRule, ReworkTotal, RoutePlan, RuleInfo } from "../engine/protocol";
import { count, short } from "../shared/util";
import type { Action, Block, PageModel, Row, Section, State } from "../webview/page";
import type { ProjectState } from "../workspace/project";

const n = (value: number): string => value.toLocaleString("en-US");
const tokens = (value: number): string => count(value, "token");
/** What is meant by a token, wherever a number of them is shown. */
const ESTIMATED = "estimated at 4 characters a token";

/** The engine's sentences for people name commands in `backticks`; a page shows text as it is. */
const words = (text: string): string => text.replace(/`([^`\n]+)`/g, "$1");
const sentence = (text: string): string => (text ? `${text[0].toUpperCase()}${text.slice(1).replace(/\.$/, "")}.` : "");

/** A page with one thing to say: that it is being worked out, was cancelled, or failed. */
export function notePage(title: string, said: { state?: State; text: string; detail?: string }, actions: Action[] = []): PageModel {
  return { title, state: { state: said.state ?? "neutral", text: said.text }, ...(said.detail ? { lead: said.detail } : {}), actions, sections: [] };
}

// --- installing -----------------------------------------------------------------------------------------------

export interface Tools {
  uv: boolean; // on the PATH
  pip: "" | "pip" | "pip3"; // the name it has on the PATH
  uvPackages: string[]; // under which of its two names uv installed it, if it did
  pipx: boolean; // pipx installed it
  hasPipx: boolean; // pipx is on the PATH
}

/** Which installers are here, and which of them put tiffinai here. Only looks at whether files exist. */
export function findTools(world: World): Tools {
  const join = (...parts: string[]) => parts.join(world.platform === "win32" ? "\\" : "/");
  const { env, home } = world;
  const uvTools = env.UV_TOOL_DIR || (world.platform === "win32" ? join(env.APPDATA || join(home, "AppData", "Roaming"), "uv", "tools") : join(env.XDG_DATA_HOME || join(home, ".local", "share"), "uv", "tools"));
  const pipxHomes = [env.PIPX_HOME, join(home, ".local", "share", "pipx"), join(home, ".local", "pipx"), join(home, "pipx"), env.LOCALAPPDATA && join(env.LOCALAPPDATA, "pipx", "pipx")];
  return {
    uv: !!onPath("uv", world),
    pip: onPath("pip", world) ? "pip" : onPath("pip3", world) ? "pip3" : "",
    // The project is published as tiffinboxai, and tiffinai installs it: uv upgrades a tool by the name it was installed with.
    uvPackages: ["tiffinboxai", "tiffinai"].filter((name) => world.exists(join(uvTools, name))),
    hasPipx: !!onPath("pipx", world),
    pipx: pipxHomes.some((folder) => !!folder && world.exists(join(folder, "venvs", "tiffinboxai"))),
  };
}

export interface Choice {
  id: "run" | "getUv" | "copy" | "path" | "clearPath" | "setting" | "again" | "help";
  label: string;
  description: string;
  detail: string;
  icon: string; // a codicon
  command?: string; // for "run" and "copy": always one of the commands below, never made from data
}

/** What can be done about a missing or old command, the best way first. */
export function installChoices(cli: Lookup, version: string, tools: Tools, platform: string = process.platform): Choice[] {
  const pip = (command: string) => (tools.pip === "pip3" ? command.replace(/^pip /, "pip3 ") : command);
  const uvUpgrade = tools.uvPackages.length ? `uv tool upgrade ${tools.uvPackages.join(" ")}` : INSTALL.upgradeUv;
  const there = (found: boolean, what: string) => (found ? "" : `${what} was not found on your PATH`);
  const uvHere = there(tools.uv, "uv"), pipHere = there(!!tools.pip, "pip");
  const runs: Choice[] = [];
  const run = (label: string, command: string, detail: string, missing = "") => runs.push({ id: "run", label, command, detail, description: [command, missing].filter(Boolean).join(" · "), icon: "terminal" });
  if (cli.path) {
    const byUv = tools.uvPackages.length > 0;
    const busy = platform === "win32" ? " Close Claude Code, Codex and other VS Code windows first: on Windows they keep tiffinai.exe in use." : "";
    if (byUv) run("Update With uv", uvUpgrade, `uv installed it here, so uv updates it.${busy}`, uvHere);
    if (tools.pipx) run("Update With pipx", "pipx upgrade tiffinboxai", `pipx installed it here, so pipx updates it.${busy}`);
    if (!byUv && !tools.pipx) run("Update With pip", pip(INSTALL.upgradePip), `Updates it in the Python that this pip belongs to.${busy}`, pipHere);
    if (!byUv) run("Install With uv Instead", INSTALL.uv, "uv keeps it apart from your projects' packages. The one you have now stays, and may come first on your PATH.", uvHere);
  } else {
    run("Install With uv", INSTALL.uv, "Keeps it apart from your projects' packages, and brings its own Python if yours is older than 3.10.", uvHere);
    if (tools.hasPipx) run("Install With pipx", INSTALL.pipx, "Keeps it apart from your projects' packages. Needs Python 3.10 or later.");
    // The Python of many Linux systems and of Homebrew takes no packages from pip, so there it is not the way to begin with.
    const refuses = platform === "win32" ? "" : " Many Linux and Homebrew Pythons refuse this (externally-managed-environment): then use uv or pipx.";
    run("Install With pip", pip(INSTALL.pip), `Needs Python 3.10 or later.${refuses} In a virtual environment, VS Code finds it only if you set its path.`, pipHere);
    if (!tools.uv) runs.push(runs.shift() as Choice); // what is here comes first
    if (!tools.uv) runs.splice(tools.hasPipx || (tools.pip && platform === "win32") ? runs.length - 1 : 0, 0, {
      id: "getUv", label: "Get uv First…", description: "docs.astral.sh", detail: "A small installer for Python tools that brings its own Python. Opens its page in your browser; then choose Install With uv here.", icon: "link-external",
    });
  }
  const best = runs[0];
  if (cli.path || tools.uv || tools.hasPipx || (tools.pip && platform === "win32")) best.label += " (recommended)";
  const out: Choice[] = [];
  if (cli.path === undefined && cli.problem === "setting") {
    out.push({ id: "clearPath", label: "Clear the Path in Your Settings", description: short(cli.setting, 80), detail: "Your settings name this file, and it is not there. Without it, your PATH and the folders of uv, pip and pipx are searched.", icon: "clear-all" });
  }
  const first = runs.find((c) => c.command) as Choice;
  out.push(...runs, { id: "copy", label: "Copy the Command", description: first.command ?? "", command: first.command, detail: "To run it yourself, in a terminal of your own.", icon: "copy" });
  out.push(
    { id: "path", label: "Choose the tiffinai File…", description: cli.path ? short(cli.path, 80) : "", detail: "For one that is installed somewhere else. Kept in your own settings, never in the workspace's.", icon: "folder-opened" },
    { id: "setting", label: "Open the Setting", description: "tiffinai.executable", detail: "The full path to the command. Empty: it is searched for.", icon: "gear" },
    { id: "again", label: "Look Again", description: version ? `tiffinai ${version} now` : "", detail: "After you installed or updated it. VS Code does not need to be reloaded.", icon: "refresh" },
    { id: "help", label: "Troubleshooting", description: "tiffinai.dev", detail: "Opens the documentation in your browser.", icon: "question" },
  );
  return out;
}

// --- setting a project up -------------------------------------------------------------------------------------

export interface SetupOptions {
  hooks: boolean;
  mcp: boolean;
  codex: boolean;
  autoImport?: boolean; // undefined: not chosen, so a new project gets it and any other keeps what it has
}
export const OPTIONS = ["hooks", "mcp", "codex", "autoImport"] as const;

/** The same options for the command itself. */
export function initArgs(options: SetupOptions): string[] {
  const flag = (name: string, on: boolean) => (on ? `--${name}` : `--no-${name}`);
  return ["init", flag("hooks", options.hooks), flag("mcp", options.mcp), flag("codex", options.codex), ...(options.autoImport === undefined ? [] : [flag("auto-import", options.autoImport)])];
}

export interface SetupInput {
  name: string;
  options: SetupOptions;
  initialized: boolean; // before it is run, or after, once it is done
  step: "loading" | "preview" | "running" | "done" | "failed";
  preview?: InitPreview;
  said?: string; // an older engine: what `tiffinai init --dry-run` printed; "done" and "failed": what init did
  suggest: boolean; // there are instruction files to take checks from
  offPath?: boolean; // the command was found, but not on the PATH: agents started from here can't run it yet
}

/** For a file the engine gives no reason for: what it is. */
const FILES: Record<string, string> = {
  ".gitignore": "Leaves the local index in .tiffinai/ out of Git.",
  ".context/core.md": "The few things every agent should know: the stack, how to run the tests, the top rules. Not sent until you fill it in.",
  ".context/settings.json": "The project's own Tiffin AI settings, such as whether instruction files are kept in sync.",
  ".context/rules/_example-small-functions.md": "An example. Rule files whose name starts with _ are not used.",
  ".context/rules/_example-no-breakpoints.md": "An example. Rule files whose name starts with _ are not used.",
  ".claude/settings.json": "Claude Code hooks.",
  ".mcp.json": "The tiffinai MCP server, for Claude Code.",
  ".codex/config.toml": "The tiffinai MCP server, for Codex.",
  ".codex/hooks.json": "Codex hooks.",
};

function optionRows(options: SetupOptions, initialized: boolean): Row[] {
  const row = (key: (typeof OPTIONS)[number], label: string, detail: string): Row => {
    const on = options[key];
    if (on === undefined && initialized) {
      return { label, detail, state: "neutral", stateText: "As it is now", actions: [{ id: "toggle", arg: `${key}:on`, label: "Include", title: label }, { id: "toggle", arg: `${key}:off`, label: "Leave Out", title: label }] };
    }
    const included = on ?? true;
    return { label, detail, state: included ? "good" : "neutral", stateText: included ? "Included" : "Left out", actions: [{ id: "toggle", arg: `${key}:${included ? "off" : "on"}`, label: included ? "Leave Out" : "Include", title: label }] };
  };
  return [
    row("hooks", "Hooks for Claude Code and Codex", "Claude Code gets the rules for each file it opens and hears about a finding right after its edit. Codex gets rules with each prompt and shows you the findings after each turn. Both ask you to trust the hooks first."),
    row("mcp", "MCP server", "Lets an agent look up a rule or run the check when it wants to. Claude Code asks you to approve it first."),
    row("codex", "Codex files", options.hooks || options.mcp ? "Writes what is included above for Codex too, in .codex/. Leave it out if nobody here uses Codex." : "Nothing to write for Codex: the hooks and the MCP server are both left out."),
    row("autoImport", "Keep in sync with your instruction files", "Reads CLAUDE.md, AGENTS.md and Cursor rules again when they change. They stay guidance: nothing in them becomes a check by itself."),
  ];
}

export function setupPage(input: SetupInput): PageModel {
  const { step, preview, said, options, initialized } = input;
  const title = "Set Up This Project";
  if (step === "running") return notePage(title, { state: "info", text: `Setting up ${input.name}…`, detail: "tiffinai init is running. What it says is in the Tiffin AI output." }, [{ id: "output", label: "Show Output" }]);
  if (step === "done") {
    const next: Row[] = [
      { label: "Create a rule", detail: "Say what to stop, where, and why. It starts on trial: it reports, and blocks nothing.", actions: [{ id: "createRule", label: "Create Rule", primary: true }] },
      { label: "Start from a template", detail: "Rules for common mistakes, each with an example of a change that breaks it.", actions: [{ id: "templates", label: "Browse Templates" }] },
      ...(input.suggest ? [{ label: "Use the instructions you already have", detail: "Your agent drafts checks from CLAUDE.md or AGENTS.md, and you pick which to keep. Expect a few: most rules need judgment.", actions: [{ id: "suggest", label: "Suggest Checks" }] }] : []),
      { label: "Check your changes", detail: "Checks the lines your work adds, as a pull request would be. Until there is a rule with a check, nothing is checked.", actions: [{ id: "check", label: "Check Changes" }] },
      { label: "Commit the new files", detail: "Then your team gets the same rules. The local index in .tiffinai/ is not one of them: Git ignores it." },
      ...(options.hooks || options.mcp ? [{ label: "If you use an agent", detail: `Open Claude Code in this project and approve its hooks and MCP server when it asks. In Codex, review the hooks once with /hooks.${
        input.offPath ? " Before that, close every VS Code window and open it again: this one does not have tiffinai on its PATH yet." : ""}` }] : []),
    ];
    return {
      title, lead: `Tiffin AI is set up in ${input.name}. Files you had before keep what was in them.`, state: { state: "good", text: "This project is set up" },
      actions: [{ id: "health", label: "Project Health" }],
      sections: [{ title: "What to do next", blocks: [{ type: "rows", rows: next }] }, ...(said ? [{ title: "What tiffinai init did", collapsed: true, blocks: [{ type: "code" as const, text: said, label: "tiffinai init" }] }] : [])],
    };
  }
  if (step === "failed") {
    return {
      title, state: { state: "problem", text: "Setup did not finish" }, lead: "Some files may have been written before it stopped. A new preview shows what is still missing.",
      actions: [{ id: "preview", label: "Preview Again", primary: true }, { id: "output", label: "Show Output" }, { id: "help", label: "Troubleshooting" }],
      sections: [{ title: "The last thing it said", blocks: [{ type: "code", text: said || "Nothing.", label: "tiffinai init" }] }],
    };
  }

  const again: Action = { id: "preview", label: "Preview Again" };
  const choices: Section = {
    title: "What to connect", note: "All of it is optional. Checks in VS Code and with tiffinai check work without any agent.",
    blocks: [{ type: "rows", rows: optionRows(options, initialized) }],
  };
  const page = (state: State, text: string, actions: Action[], files: Section): PageModel => ({
    title, lead: `${input.name}: see every file tiffinai init would add before anything changes. Settings you already have in these files stay.`, state: { state, text }, actions, sections: [choices, files],
  });
  const files = (blocks: Block[], note?: string): Section => ({ title: "Files", ...(note ? { note } : {}), blocks });
  const apply: Action = { id: "apply", label: initialized && preview?.ok ? "Apply These Changes" : "Set Up This Project", primary: true };
  if (step === "loading") return page("neutral", "Working out what would change…", [], files([{ type: "text", text: "Trying it on copies of your files.", muted: true }]));
  if (preview && !preview.ok) return page("problem", "Setup would stop here", [again, { id: "help", label: "Troubleshooting" }], files([{ type: "code", text: preview.error, label: "Why" }]));
  if (preview?.ok) {
    if (!preview.changes.length) {
      return page("good", initialized ? "Already set up: with these choices, nothing would change" : "Nothing would change", [again], files([{ type: "text", text: "Every file is as tiffinai init would leave it." }, ...notes(preview.notes)]));
    }
    const made = preview.changes.filter((c) => c.action === "create").length, changed = preview.changes.length - made;
    const rows = preview.changes.map((c): Row => ({
      label: c.path, stateText: c.action === "create" ? "New file" : "Added to", detail: sentence(words(c.why)) || FILES[c.path] || "Part of the setup.",
      ...(c.action === "change" ? { hint: "What is in it now stays.", actions: [{ id: "open", arg: c.path, label: "Open", title: c.path }] } : {}),
    }));
    const text = `${initialized ? "Already set up. With these choices it would still" : "It would"} ${[made ? `create ${count(made, "file")}` : "", changed ? `add to ${count(changed, "file")}` : ""].filter(Boolean).join(" and ")}`;
    return page("info", text, [apply, again], files([{ type: "rows", rows }, ...notes(preview.notes)], "From a trial run on copies of your files. Nothing has changed yet."));
  }
  return page("info", "Nothing has changed yet", [apply, again], files([{ type: "code", text: said || "tiffinai init --dry-run said nothing.", label: "tiffinai init --dry-run" }], "What this version of tiffinai says it would do."));
}

const notes = (said: string[]): Block[] => said.map((text) => ({ type: "text", text: words(text), muted: true }));

// --- project health -------------------------------------------------------------------------------------------

type Status = "ready" | "attention" | "broken" | "optional" | "unavailable" | "unknown";
/** "attention" and "broken" are both things to put right; the icon says how bad it is. */
const SAY: Record<Status, { state: State; text: string }> = {
  ready: { state: "good", text: "Ready" }, attention: { state: "warning", text: "Needs attention" }, broken: { state: "problem", text: "Needs attention" },
  optional: { state: "info", text: "Optional" }, unavailable: { state: "problem", text: "Unavailable" }, unknown: { state: "neutral", text: "Unknown" },
};

export interface HealthInput {
  trusted: boolean;
  cli: Lookup;
  cliVersion: string;
  project?: { name: string; state: ProjectState; problem: string; engineVersion: string; broken: Record<string, string>; commands: number }; // commands: rules that run one
  health?: Health;
  healthError?: string; // why the doctor gave no answer
}

const ACT = {
  retry: { id: "retry", label: "Retry" }, again: { id: "retry", label: "Look Again" }, install: { id: "install", label: "Install…" }, update: { id: "install", label: "Update…" },
  setup: { id: "setup", label: "Set Up This Project" }, docs: { id: "docs", label: "Open Documentation" }, output: { id: "output", label: "Show Output" }, trust: { id: "trust", label: "Manage Trust" },
  folder: { id: "folder", label: "Open Folder" }, setting: { id: "setting", label: "Open Setting" }, approve: { id: "approve", label: "Review Commands" },
  createRule: { id: "createRule", label: "Create Rule" }, suggest: { id: "suggest", label: "Suggest Checks" },
} satisfies Record<string, Action>;
const open = (path: string, label = `Open ${path}`): Action => ({ id: "open", arg: path, label });

interface Checked {
  row: Row;
  status: Status;
}
const item = (label: string, status: Status, detail: string, actions: Action[] = [], hint = ""): Checked => ({
  status, row: { label, state: SAY[status].state, stateText: SAY[status].text, detail, ...(hint ? { hint } : {}), ...(actions.length ? { actions } : {}) },
});

const WHERE = { setting: "named in your settings", path: "on your PATH", "known folder": "in a folder where uv, pip and pipx put commands" } as const;
/** What needs a newer version, for people: see the methods in docs/engine.md. */
const NEWER = "the rule form, making a rule blocking or putting it on trial, previewing setup file by file, insights, the rules of the current file, templates, the playground and suggestions";

/** What the extension knows by itself: also there when the command is missing, or doesn't answer. */
function connection(input: HealthInput): Checked[] {
  const { cli, project, trusted } = input;
  const version = project?.engineVersion || input.cliVersion;
  const usable = !!project && ["notSetUp", "noRules", "noChecks", "ready"].includes(project.state);
  const out: Checked[] = [];
  if (!trusted) out.push(item("Workspace trust", "attention", "You haven't trusted this folder, so the tiffinai command is not run in it and nothing is checked.", [ACT.trust]));
  else out.push(item("Workspace trust", "ready", project ? "You trust this folder. A command that a rule runs still needs your approval." : "Trusted."));
  if (trusted && !project) out.push(item("Folder", "unavailable", "No folder on this computer is open, so there is no project to check.", [ACT.folder]));

  if (cli.path !== undefined) out.push(item("tiffinai command", "ready", `${version ? `Version ${version}` : "Found"}, ${WHERE[cli.from]}: ${cli.path}`));
  else if (cli.problem === "setting") out.push(item("tiffinai command", "broken", `Your settings name a file that is not there: ${cli.setting}`, [ACT.setting, ACT.install], "Correct tiffinai.executable, or clear it to have the command searched for."));
  else out.push(item("tiffinai command", "unavailable", "Not found on your PATH, nor in the folders where uv, pip and pipx put commands. Every check runs in it, on your computer.", [ACT.install, ACT.again], "If it is in a virtual environment, set its path."));

  if (project?.state === "incompatible") {
    out.push(item("Compatible version", "broken", `This extension needs tiffinai ${MIN_VERSION} or later${version ? `; this is ${version}` : ""}.`, [ACT.update, ACT.again]));
  } else if (!version) out.push(item("Compatible version", "unknown", cli.path ? "The command has not been asked for its version yet." : "Known once the command is found."));
  else if (older(version, MIN_VERSION)) out.push(item("Compatible version", "broken", `This extension needs tiffinai ${MIN_VERSION} or later; this is ${version}.`, [ACT.update, ACT.again]));
  else if (older(version, FULL_VERSION)) out.push(item("Compatible version", "optional", `tiffinai ${version} works. These need ${FULL_VERSION} or later: ${NEWER}.`, [ACT.update]));
  else out.push(item("Compatible version", "ready", `tiffinai ${version} has everything this extension shows.`));

  if (project) {
    if (usable) out.push(item("Engine", "ready", `Running for ${project.name}.`));
    else if (project.state === "failed") out.push(item("Engine", "unavailable", `Not running in ${project.name}, so nothing is checked. ${project.problem}`.trim(), [ACT.retry, ACT.output]));
    else if (project.state === "noCli" || project.state === "incompatible") out.push(item("Engine", "unavailable", "Can't start without a compatible tiffinai command."));
    else out.push(item("Engine", "unknown", project.state === "starting" ? "Starting." : "Not started yet: it starts when it is first needed.", [ACT.retry]));
  }
  return out;
}

/** The file an item of the doctor is about. */
const ABOUT: Record<string, string> = {
  "Claude Code hooks": ".claude/settings.json", "Claude Code rules on opening a file": ".claude/settings.json", "Codex hooks": ".codex/hooks.json",
  "MCP server (Claude Code)": ".mcp.json", "MCP server (Codex)": ".codex/config.toml", "Project core": ".context/core.md",
};
const STATUS: Record<HealthItem["status"], Status> = { ok: "ready", note: "optional", warn: "attention", error: "broken" };
const MOST = 5; // rules or files listed on one item

/** One line of the doctor's answer, with what can be done about it from here. */
export function healthItem(i: HealthItem, broken: Record<string, string> = {}, cli?: Lookup): Checked {
  if (i.label === "tiffinai on PATH" && i.status === "error") {
    // It answers, so it is there: only this window doesn't know the folder. Installing it once more would not help.
    return cli?.path ? item(i.label, "attention", "Installed, but not on the PATH that this VS Code started with. The checks here work; agents started from this window can't run their hooks and MCP server.", [ACT.docs],
      "Close every VS Code window and open it again. If it stays like this, run uv tool update-shell, or pipx ensurepath.") : item(i.label, "broken", words(i.detail), [ACT.install], words(i.fix));
  }
  const status: Status = i.status === "error" && !i.fix ? "unavailable" : STATUS[i.status];
  if (status === "ready") return item(i.label, status, words(i.detail));
  const actions: Action[] = [];
  const file = ABOUT[i.label];
  const setup = i.label === ".context/" || i.label === "Automatic refresh" || (!!file && i.label !== "Project core" && i.status !== "error");
  if (setup) actions.push(ACT.setup);
  if (file && (i.status !== "note" || i.label === "Project core")) actions.push(open(file));
  if (i.label === "Waiting for you") actions.push(ACT.approve);
  if (i.label === "Checks") actions.push(ACT.createRule, ACT.suggest);
  for (const rule of i.rules.filter((r) => r.source).slice(0, MOST)) actions.push(open(rule.source, `Open ${rule.id || rule.source}`));
  let hint = i.label === "Waiting for you" ? "Read each command, then decide in a terminal." : i.fix;
  if (i.label === "Could not be read") {
    const files = Object.entries(broken);
    actions.push(...files.slice(0, MOST).map(([source]) => open(source)));
    if (files.length) hint = files.slice(0, MOST).map(([source, why]) => `${source}: ${why}`).join("\n");
  }
  if (!actions.length && (i.status !== "note" || i.label === "GitHub CLI")) actions.push(ACT.docs);
  return item(i.label, status, words(i.detail), actions, words(hint));
}

/** Why nothing can be checked at all, or "". It is the first thing to say, before how much else there is. */
function blocked({ trusted, cli, project }: HealthInput): string {
  if (!trusted) return "this folder is not trusted";
  if (cli.path === undefined) return cli.problem === "setting" ? "your settings name a file that is not there" : "the tiffinai command was not found";
  if (!project) return "no folder is open";
  return project.state === "incompatible" ? "tiffinai is too old for this extension" : project.state === "failed" ? "the engine is not running" : "";
}

export function healthPage(input: HealthInput): PageModel {
  const own = connection(input);
  const theirs = (input.health?.sections ?? []).map((s) => ({ name: s.name, items: s.items.map((i) => healthItem(i, input.project?.broken, input.cli)) }))
    // The connection above says the version already, if it is the same one.
    .map((s) => (s.name === "Tiffin AI" ? { ...s, items: s.items.filter((c) => c.row.label !== "Version" || c.row.detail !== input.project?.engineVersion) } : s)).filter((s) => s.items.length);
  // The doctor only speaks of approvals when one is missing.
  const commands = input.project?.commands ?? 0, rules = theirs.find((s) => s.name === "Rules");
  if (rules && commands && !rules.items.some((c) => c.row.label === "Waiting for you")) {
    rules.items.push(item("Command approvals", "ready", `${count(commands, "rule runs a command", "rules run commands")}, and you allowed ${commands === 1 ? "it" : "each"} on this computer.`));
  }
  const all = [...own, ...theirs.flatMap((s) => s.items)];
  const how = (...which: Status[]) => all.filter((c) => which.includes(c.status)).length;
  const wrong = how("broken", "unavailable"), look = how("attention");
  const why = blocked(input);
  const state: PageModel["state"] = why ? { state: "problem", text: `Nothing is checked yet: ${why}` }
    : input.project?.state === "notSetUp" ? { state: "warning", text: "This project is not set up yet" }
    : wrong ? { state: "problem", text: `${count(wrong, "thing")} ${wrong === 1 ? "does" : "do"} not work${look ? `, and ${look} more ${look === 1 ? "needs" : "need"} attention` : ""}` }
    : look ? { state: "warning", text: `${count(look, "thing")} ${look === 1 ? "needs" : "need"} attention` }
    : !input.health ? { state: "neutral", text: "Not everything is known yet" }
    : input.project?.state === "noRules" || input.project?.state === "noChecks" ? { state: "info", text: "Nothing to fix, but nothing is checked yet: no rule has a check" }
    : { state: "good", text: "Nothing to fix" };
  // What wants something comes first, by name, and is not said again below.
  const urgent = (c: Checked) => c.status === "broken" || c.status === "unavailable" || c.status === "attention", todo = all.filter(urgent);
  const part = (title: string, items: Checked[], note?: string): Section[] => {
    const rows = items.filter((c) => !urgent(c)).map((c) => c.row);
    return rows.length ? [{ title, ...(note ? { note } : {}), blocks: [{ type: "rows", rows }] }] : [];
  };
  const sections: Section[] = [
    ...(todo.length ? [{ title: "What to do", blocks: [{ type: "rows" as const, rows: todo.map((c) => c.row) }] }] : []),
    ...part("Connection", own, "What the extension sees by itself."),
  ];
  if (input.health) sections.push(...theirs.flatMap((s) => part(s.name, s.items)));
  else {
    sections.push({
      title: "The project", blocks: [{
        type: "empty", title: "Not known yet",
        text: input.healthError ? `tiffinai doctor gave no answer: ${input.healthError}` : "Rules, agents, Git and approvals are looked at by tiffinai doctor. That works once the engine runs.",
        actions: input.healthError ? [ACT.output] : [],
      }],
    });
  }
  return {
    title: "Project Health", lead: `${input.project ? `${input.project.name}: ` : ""}What is set up and what is not. Looking changes nothing, runs no command of the project and asks no network.`, state,
    actions: [{ id: "refresh", label: "Refresh", primary: true }, ...(input.health ? [{ id: "json", label: "View Raw JSON" }] : []), ACT.output, { id: "help", label: "Troubleshooting" }], sections,
  };
}

// --- insights -------------------------------------------------------------------------------------------------

export interface InsightsInput {
  name: string;
  insights: Insights;
  /** The findings of this window, and whether anything was checked in it. */
  now: { blocking: number; trial: number; stale: number; checked: boolean };
}
export const PERIODS = [7, 30, 90] as const;
const MOST_ROWS = 20;

/** "8 of 12 (67%)". A percentage only when there are at least 10 to take one of, as `tiffinai rework` does. */
export function share(part: number, whole: number): string {
  return whole ? `${n(part)} of ${n(whole)}${whole >= 10 ? ` (${Math.round((100 * part) / whole)}%)` : ""}` : "none";
}
const who = (agent: string): string => (agent === "main" ? "Main" : `Helper: ${agent}`);
const mode = (value: string): string => (value === "trial" ? "On trial" : "Blocking");

export function periodActions(days: number): Action[] {
  return PERIODS.map((d) => ({ id: "days", arg: String(d), label: d === days ? `Last ${d} Days (shown)` : `Last ${d} Days`, primary: d === days }));
}

export function insightsPage({ name, insights, now }: InsightsInput): PageModel {
  const { rework, overhead, usage, errors, days } = insights;
  const period = `the last ${days} days`;
  const off = !!rework && !rework.counting;
  const problem = (part: string): Block | undefined => (errors[part] ? { type: "text", text: `Missing: ${errors[part]}` } : undefined);

  // Every number about edits comes from the same counts, so what is missing is said once, and the same everywhere.
  const edits = rework ? rework.block.total.edits + rework.trial.total.edits : 0;
  const since = rework?.firstDay ? `Counted since ${rework.firstDay > insights.since ? rework.firstDay : insights.since}.` : "";
  const nothing: Block = problem("rework") ?? {
    type: "empty", title: "Nothing counted yet",
    text: `This needs three things: Claude Code with the project's hooks, a rule with a check, and an edit by Claude Code to a file that rule is about.${off ? " Counting is also turned off on this computer." : ""} Edits by you, Codex and other agents are not counted.`,
    actions: [ACT.setup, ACT.createRule],
  };
  const both = [...(rework?.block.rules ?? []), ...(rework?.trial.rules ?? [])].filter((r) => r.problems > 0).sort((a, b) => b.problems - a.problems || a.rule.localeCompare(b.rule));
  const table = (columns: string[], rows: (string | number)[][], numeric: number[]): Block[] => [
    { type: "table", columns, rows: rows.slice(0, MOST_ROWS), numeric },
    ...(rows.length > MOST_ROWS ? [{ type: "text" as const, text: `${count(rows.length - MOST_ROWS, "more row")} not shown. tiffinai rework --days ${days} lists all.`, muted: true }] : []),
  ];
  const sides = (rows: [string, (t: ReworkTotal) => string | number][]): Block => ({
    type: "table", columns: ["Number", "Blocking rules", "Rules on trial"], numeric: [1, 2], rows: rows.map(([label, of]) => [label, rework ? of(rework.block.total) : 0, rework ? of(rework.trial.total) : 0]),
  });
  // What is needed is said in the first of these sections; the others only say what they would show.
  const counted = (blocks: () => Block[], would = ""): Block[] => (edits ? blocks() : would ? [{ type: "text", text: `${errors.rework ? "Missing" : "Nothing counted yet"}. ${would}` }] : [nothing]);
  // Who broke it is only worth a column when it wasn't always the main conversation: side by side with code, room is short.
  const helpers = [...both, ...(rework?.recurring ?? [])].some((r) => r.agent !== "main");
  const each = (r: ReworkRule) => [r.rule, mode(r.mode), ...(helpers ? [who(r.agent)] : [])];
  const head = ["Rule", "Mode", ...(helpers ? ["Agent"] : [])];
  const perRule = (columns: string[], found: ReworkRule[], of: (r: ReworkRule) => (string | number)[]): Block[] =>
    table([...head, ...columns], found.map((r) => [...each(r), ...of(r)]), columns.map((_, i) => head.length + i));

  const sections: Section[] = [
    {
      title: "Rules most often broken by Claude Code's edits", badge: "Counted",
      note: `The Claude Code hook checks every edit and adds up what it found. ${since} An edit counts for a rule if it left new lines in a file the rule is about. A problem counts once for as long as it stays, and what a pattern already found in the file before the edit is not counted. A first attempt is an edit of a file in which the rule had nothing open.`.replace("  ", " "),
      blocks: counted(() => (both.length
        ? perRule(["Edits", "First attempts right", "Problems"], both, (r) => [r.edits, share(r.passed, r.first), r.problems])
        : [{ type: "text", text: `${count(edits, "edit")} counted in ${period}, and the rules that ran found no problem in them.` }])),
    },
    {
      title: "Blocking and trial", badge: "Counted",
      note: "The same edits, for rules that block and rules on trial apart. An edit that several rules are about is still one edit. \"Not checked\" is never counted as right: a rule's command may not be allowed here, or did not run to its end.",
      blocks: counted(() => [sides([
        ["Edits they are about", (t) => t.edits], ["Checked by all of them", (t) => t.checked], ["Only some rules ran", (t) => t.partial], ["Not checked", (t) => t.unchecked],
        ["First attempts that broke nothing", (t) => share(t.passed, t.first)], ["Problems", (t) => t.problems],
      ])], "This would compare rules that block with rules on trial."),
    },
    {
      title: "Fixed in the same request, later, or no fix seen", badge: "Counted",
      note: "\"Fixed\" means that a later edit of the file was checked and no longer had the problem: in the same request, before your next prompt. \"No fix seen\" is everything else: still there, committed, gone with its file, or fixed in a way Tiffin AI did not see, such as by you or with a shell command. Claude Code is not asked to fix what a rule on trial finds, so those fixes say nothing about rules that block.",
      blocks: counted(() => (both.length ? [
        sides([["Problems", (t) => t.problems], ["Fixed in the same request", (t) => share(t.same_request, t.problems)], ["Fixed later", (t) => share(t.later, t.problems)], ["No fix seen", (t) => share(t.no_fix_seen, t.problems)]]),
        ...perRule(["Same request", "Later", "No fix seen"], both, (r) => [r.same_request, r.later, r.no_fix_seen]),
      ] : [{ type: "text", text: `No problem was counted in ${period}, so there was none to fix.` }]), "This would show what became of each problem."),
    },
    {
      title: "Broken in more than one request", badge: "Counted",
      note: "What the same kind of agent, the main conversation or one type of helper (subagent), broke in more than one of your requests. Such a rule may need clearer guidance, or the agent may not get it.",
      blocks: counted(() => (rework?.recurring.length
        ? perRule(["Requests", "Problems"], rework.recurring, (r) => [r.requests, r.problems])
        : [{ type: "text", text: `No rule was broken in more than one request in ${period}.` }]), "This would show the mistakes that come back."),
    },
    {
      title: "What Tiffin AI adds to a session", badge: "Estimate",
      note: `Worked out from your rules as they are now, ${ESTIMATED}, for a Claude Code session with the hooks and the MCP server. Lines that say "at most" are upper limits. What is added stays in the conversation and is read again on later turns. Whether a session would have gone better or worse without it, these numbers can't say.`,
      blocks: overhead ? [{
        type: "table", columns: ["When", "Tokens"], numeric: [1], rows: [
          ["Once with the first prompt, and once for each helper: core.md and the rules for the whole project", overhead.start],
          [`When a file they are about is opened: ${count(overhead.byFile.rules, "rule")}, each once, at most`, overhead.byFile.tokens],
          [`With a prompt about their subject: ${count(overhead.byTask.rules, "rule")}, each once, at most`, overhead.byTask.tokens],
          overhead.map === null ? ["The starting map: it is off", 0] : ["With every prompt: the starting map, at most", overhead.map],
          ["From the start: the MCP server's instructions and tool names", overhead.mcpStart],
          ["The MCP tools' definitions: each when it is looked up, or all at the start if Claude Code's tool search is off", overhead.mcpTools],
        ],
      }] : [problem("overhead") ?? { type: "empty", title: "Not known", text: "The size of the rules could not be worked out for this project." }],
    },
    {
      title: "What it added to earlier sessions", badge: "Estimated from transcripts",
      note: `Read from the transcripts Claude Code keeps on this computer, for ${period}, ${ESTIMATED}. MCP tool definitions are not in the transcripts, so they are not in these numbers.`,
      blocks: overhead?.measured && overhead.sessions ? (overhead.measured.length
        ? [{ type: "text", text: `In ${count(overhead.sessions, "session")}:` }, { type: "table", columns: ["What", "Tokens"], numeric: [1], rows: overhead.measured.map((i) => [i.label, i.value]) }]
        : [{ type: "text", text: `In the ${count(overhead.sessions, "session")} found, Tiffin AI added nothing.` }])
        : [problem("overhead") ?? { type: "empty", title: "No sessions to read", text: `There are no Claude Code sessions of this project from ${period} on this computer. They show up here once Claude Code has been used in this folder.` }],
    },
    {
      title: "Usage", badge: "From transcripts",
      note: `What Claude Code wrote down about its own use in this project, in ${period}. Tiffin AI adds it up; it does not say what any of it cost or saved.`,
      blocks: usage && usage.sessions ? [{ type: "text", text: `${count(usage.sessions, "session")}.` }, { type: "table", columns: ["What", "Amount"], numeric: [1], rows: usage.items.map((i) => [i.label, i.value]) }]
        : [problem("usage") ?? { type: "empty", title: "No sessions to read", text: `There are no Claude Code sessions of this project from ${period} on this computer.` }],
    },
    {
      title: "Past commits", badge: "Simulation",
      note: "A replay runs one rule on commits you already have and shows which lines it would have flagged. It shows matches, not mistakes, and says nothing about commits it does not match.",
      blocks: [{ type: "actions", actions: [{ id: "replay", label: "Replay a Rule…" }] }],
    },
    {
      title: "Findings in this window", badge: "Now",
      note: "What checks in this VS Code window found and still shows. It is not part of the counts above.",
      blocks: now.blocking + now.trial ? [
        { type: "stats", items: [{ label: "Blocking", value: n(now.blocking) }, { label: "On trial", value: n(now.trial) }, ...(now.stale ? [{ label: "Of these, out of date", value: n(now.stale), note: "Something changed since. Check again." }] : [])] },
        { type: "actions", actions: [{ id: "findings", label: "Show Findings" }] },
      ] : [{ type: "text", text: now.checked ? "None now. That is about what was checked in this window only: Check Changes looks at everything your work adds." : "Nothing has been checked in this window yet, so nothing is known." }, { type: "actions", actions: [{ id: "check", label: "Check Changes" }] }],
    },
  ];

  const missing = [
    ...(rework?.textOnly.length ? [`Nothing is known about ${count(rework.textOnly.length, "rule")} without a check: ${rework.textOnly.slice(0, 8).join(", ")}${rework.textOnly.length > 8 ? " and more" : ""}.`] : []),
    ...(rework?.skipped ? [`At least ${count(rework.skipped, "edit was", "edits were")} not counted, because the numbers were in use at that moment.`] : []),
    "Only edits made with Claude Code's edit tools are counted, from the day its hooks were set up.",
    "These are counts, not savings: what a correction would have cost you, or whether a problem would have reached review, nobody measured.",
  ];
  sections.push({ title: "What these numbers leave out", blocks: [{ type: "list", items: missing }] });
  if (off) {
    sections.unshift({
      title: "Counting is off", note: "It is your own setting, for every project on this computer. This turns it on again, from then on. It keeps numbers only: never code, file names or prompts.",
      blocks: [{ type: "code", text: "tiffinai settings rework on", label: "Run in a terminal" }, { type: "actions", actions: [{ id: "countingOn", label: "Run It in a Terminal" }] }],
    });
  }
  return {
    title: "Insights", lead: `${name}: what Tiffin AI saw in ${period}. All of it is read from this computer and stays on it.`,
    ...(off ? { state: { state: "warning" as const, text: "Counting is off, so nothing new is added to the numbers about edits" } } : {}),
    actions: [...periodActions(days), { id: "refresh", label: "Refresh" }, { id: "usage", label: "Show Usage in Terminal" }, { id: "measuring", label: "How It Is Measured" }], sections,
  };
}

// --- a context preview ----------------------------------------------------------------------------------------

/** What each delivery means, without its numbers: those come from the engine. */
const DELIVERIES: Record<string, string> = {
  legacy: "The default: core.md and rules about the task with a prompt, then the rules of each file when the agent opens it.",
  comprehensive: "Like the default, with more room for rules.",
  balanced: "Like the default, with less room. A file that is opened again brings nothing new.",
  minimal: "Only rules of priority must, and little room.",
  "enforcement-only": "No guidance is sent by itself. The checks run all the same.",
};

/** ``source``: the file of a rule, or "" when there is none to open. */
export function contextPage(task: string, c: ContextPreview, source: (rule: ContextRule) => string): PageModel {
  const row = (r: ContextRule): Row => {
    const file = r.source || source(r);
    return { label: r.id, detail: words(r.why), ...(r.tokens ? { meta: tokens(r.tokens) } : {}), ...(file ? { actions: [{ id: "open", arg: file, label: "Open", title: r.id }] } : {}) };
  };
  const rules = (title: string, note: string, found: ContextRule[], none: string, collapsed?: boolean): Section => ({
    title: `${title} (${found.length})`, note, ...(collapsed === undefined ? {} : { collapsed }), blocks: found.length ? [{ type: "rows", rows: found.map(row) }] : [{ type: "text", text: none, muted: true }],
  });
  const detailed = c.coreTokens !== null; // from 0.15 the engine also says what is not for this prompt
  return {
    title: "Context Preview", lead: `Task: ${short(task, 2_000)}`,
    state: { state: "info", text: "This is a preview: what the prompt hook would send. Nothing was sent." },
    actions: [{ id: "another", label: "Try Another Task", primary: true }, { id: "refresh", label: "Preview Again" }],
    filter: "Filter rules and files",
    sections: [
      {
        title: "Size and delivery", badge: "Estimate",
        note: "For a new conversation. An agent that has some of these rules already does not get them again.",
        blocks: [{ type: "stats", items: [
          { label: "Tokens", value: c.budget ? `${n(c.tokens)} of ${n(c.budget)}` : n(c.tokens), note: `${ESTIMATED[0].toUpperCase()}${ESTIMATED.slice(1)}${c.coreTokens ? `. core.md is ${n(c.coreTokens)} of them` : ""}` },
          { label: "Rules included", value: n(c.rules.length), ...(c.leftOut.length ? { note: `${n(c.leftOut.length)} more did not fit` } : {}) },
          { label: "Delivery", value: c.delivery || "Not said", note: DELIVERIES[c.delivery] ?? "" },
        ] }],
      },
      rules("Rules included", "Guidance that goes along with this prompt, and why.", c.rules, detailed ? "None. \"Not for this prompt\" says why for each rule." : "None. No rule is about this task, or this delivery sends none."),
      rules("Left out for the budget", "About this task, but there was no room. The agent can ask for each with the MCP tool expand.", c.leftOut, "None: everything about this task fits."),
      ...(detailed ? [rules("Not for this prompt", "Rules that would not go along now, and why. Some come later, when the agent opens a file they are about.", c.notSent, "None.", true)] : []),
      {
        title: `Starting map (${c.map.length})`, note: "Files where the work may begin: a guess from the words of the task and the project's history.",
        blocks: c.map.length ? [{ type: "rows", rows: c.map.map((file) => ({ label: file, actions: [{ id: "open", arg: file, label: "Open", title: file }] })) }]
          : [{ type: "text", text: "None. The map is off unless the project turned it on, and it stays out when the task gives it nothing to go on.", muted: true }],
      },
      { title: "The exact text", blocks: c.text ? [{ type: "code", text: c.text, label: "What the agent would get" }] : [{ type: "empty", title: "Nothing would be sent", text: "No rule goes along with this prompt, and core.md is empty, still the template, or not part of this delivery." }] },
      ...(detailed ? [] : [{ title: "More with a newer tiffinai", blocks: [{ type: "text" as const, text: `tiffinai ${FULL_VERSION} also says which rules are not for this prompt and why, and how many tokens each one takes.` }, { type: "actions" as const, actions: [ACT.update] }] }]),
    ],
  };
}

// --- a routing recommendation ---------------------------------------------------------------------------------

export function routePage(task: string, r: RoutePlan): PageModel {
  const keep = r.keepsSelection || !r.model;
  const why = [...r.reasons, ...r.notes];
  return {
    title: "Routing Recommendation", lead: `Task: ${short(task, 2_000)}`, state: { state: "info", text: "Recommendation only: nothing was changed." },
    actions: [{ id: "another", label: "Try Another Task", primary: true }, { id: "launch", label: "Start Claude Code…", title: "in a terminal, with the model you agree to" }],
    sections: [
      { title: "Recommended", badge: "Heuristic", note: "Worked out on this computer from the words of the task, the files and the rules. No model was asked.", blocks: [{ type: "rows", rows: [keep
        ? { label: "Keep your selection", detail: "Nothing here is a good enough reason to change the model or effort you have now." }
        : { label: r.model, ...(r.effort ? { detail: `At ${r.effort} effort.` } : {}) }] }] },
      { title: "How big the task looks", blocks: [{ type: "stats", items: [
        { label: "Complexity", value: r.tier || "Unclear" },
        { label: "Certainty", value: r.certainty || "Not said", note: "How many signals agreed. Not a probability." },
      ] }] },
      { title: "Risk", blocks: [r.risks.length ? { type: "list", items: r.risks } : { type: "text", text: "None found in the words of the task and the files it names. That doesn't mean there is none." }] },
      { title: "Why", blocks: [why.length ? { type: "list", items: why } : { type: "text", text: "The engine gave no reasons." }] },
    ],
  };
}

// --- the rules of a file --------------------------------------------------------------------------------------

export interface FileRulesInput {
  file: string;
  rules: FileRule[];
  rule: (id: string) => RuleInfo | undefined;
  onSave: boolean; // files are checked when they are saved
  broken: Record<string, string>;
}

export function fileRulesPage(input: FileRulesInput): PageModel {
  const { file, onSave } = input;
  const about = input.rules.filter((r) => r.applies), others = input.rules.filter((r) => !r.applies);
  const kind = (r: FileRule) => input.rule(r.id)?.kind ?? "guidance";
  const row = (r: FileRule): Row => {
    const rule = input.rule(r.id);
    const command = rule?.kind === "lint" || rule?.kind === "script";
    const actions: Action[] = rule ? [{ id: "open", arg: rule.source, label: "Open Rule", title: r.id }, { id: "explain", arg: r.id, label: "Explain", title: r.id }] : [];
    if (command && rule?.allowed === false) actions.unshift({ ...ACT.approve, title: r.id });
    return {
      label: r.id, stateText: rule?.mode === "block" ? "Blocking" : rule?.mode === "trial" ? "On trial" : "Guidance", detail: rule?.description || rule?.message || "",
      hint: [sentence(words(r.why)), command && rule?.command ? `Command: ${rule.command}${rule.allowed === true ? " (allowed by you)" : rule.allowed === false ? " (not allowed yet, so it does not run)" : ""}` : ""].filter(Boolean).join("\n"),
      ...(actions.length ? { actions } : {}),
    };
  };
  const groups: [string, string, FileRule[]][] = [
    [onSave ? "Checked on every save" : "Checked when you check this file", onSave ? "Only the lines you add count." : "Checking on save is off in your settings. Only the lines you add count.", about.filter((r) => kind(r) === "grep")],
    ["Checked with the whole change", "One file can't answer these, such as \"a new field needs a migration\". Check Changes does.", about.filter((r) => kind(r) === "change")],
    ["Runs a command", "Only when you start a check, never on save, and only if you allowed the command.", about.filter((r) => ["lint", "script"].includes(kind(r)))],
    ["Guidance for agents", "Nothing is checked: agents get these as text.", about.filter((r) => kind(r) === "guidance")],
  ];
  const checks = about.filter((r) => kind(r) !== "guidance").length, guidance = about.length - checks;
  const state: PageModel["state"] = checks ? { state: "info", text: `${count(checks, "rule")} with a check ${checks === 1 ? "is" : "are"} about this file${guidance ? `, and ${guidance} for agents only` : ""}` }
    : { state: "neutral", text: guidance ? `Nothing in this file is checked. ${count(guidance, "rule")} about it ${guidance === 1 ? "is" : "are"} guidance for agents` : "No rule is about this file, so nothing in it is checked" };
  const sections: Section[] = groups.filter(([, , found]) => found.length).map(([title, note, found]) => ({ title: `${title} (${found.length})`, note, blocks: [{ type: "rows", rows: found.map(row) }] }));
  if (!checks) {
    sections.push({ title: about.length ? "Check something here" : "No rule applies", blocks: [{ type: "empty", title: "Is there a mistake that keeps coming back in files like this?", text: "Write it down once as a rule. It starts on trial: it reports, and blocks nothing.", actions: [{ ...ACT.createRule, primary: true }, { id: "templates", label: "Browse Templates" }] }] });
  }
  const broken = Object.entries(input.broken);
  if (broken.length) {
    sections.push({ title: `Rules that can't be read (${broken.length})`, note: "Nobody can say which files these are about until they are mended.", blocks: [{ type: "rows", rows: broken.map(([source, why]) => ({ label: source, state: "warning", stateText: "Needs attention", detail: why, actions: [open(source, "Open")] })) }] });
  }
  if (others.length) sections.push({ title: `Not about this file (${others.length})`, collapsed: true, blocks: [{ type: "rows", rows: others.map(row) }] });
  return {
    title: "Rules for This File", lead: `${file}\nWhich rules are about this file, and why. Whether it breaks one is what a check says.`, state,
    actions: [...(checks ? [{ id: "check", label: "Check This File", primary: true }] : []), { id: "openFile", label: "Open File" }, { id: "refresh", label: "Refresh" }],
    filter: "Filter rules", sections,
  };
}
