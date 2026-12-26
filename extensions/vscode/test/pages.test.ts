import assert from "node:assert/strict";
import { posix, win32 } from "node:path";
import { test } from "node:test";
import {
  contextPage, fileRulesPage, findTools, HealthInput, healthItem, healthPage, initArgs, insightsPage, InsightsInput, installChoices, routePage, setupPage, SetupInput, share, Tools,
} from "../src/commands/pagesModel";
import { Lookup, INSTALL, World } from "../src/engine/locate";
import { FileRule, Health, Insights, readContext, readFileRules, readHealth, readInitPreview, readInsights, readRoute, readRules, RuleInfo } from "../src/engine/protocol";
import type { Action, Block, PageModel, Row } from "../src/webview/page";

const blocks = (page: PageModel): Block[] => page.sections.flatMap((s) => s.blocks);
const rows = (page: PageModel, title?: string): Row[] => page.sections.filter((s) => !title || s.title.startsWith(title)).flatMap((s) => s.blocks).flatMap((b) => (b.type === "rows" ? b.rows : []));
const row = (page: PageModel, label: string): Row => rows(page).find((r) => r.label === label) ?? assert.fail(`no row ${label}`);
const section = (page: PageModel, title: string) => page.sections.find((s) => s.title.startsWith(title)) ?? assert.fail(`no section ${title}`);
const ids = (actions: Action[] = []) => actions.map((a) => a.id);
const text = (page: unknown) => JSON.stringify(page);

// --- installing ---------------------------------------------------------------------------------------------------

const NO_TOOLS: Tools = { uv: false, pip: "", uvPackages: [], pipx: false, hasPipx: false };
const MISSING = { path: undefined, problem: "missing", setting: "" } as const;
const FOUND = { path: "/home/me/.local/bin/tiffinai", from: "known folder" } as const;

function world(platform: string, files: string[], env: NodeJS.ProcessEnv): World {
  return { platform, env, home: platform === "win32" ? "C:\\Users\\me" : "/home/me", exists: (p) => files.includes(p), folders: () => [] };
}

test("installing offers uv first, says what is missing, and only ever runs our own commands", () => {
  const both = installChoices(MISSING, "", { ...NO_TOOLS, uv: true, pip: "pip" }, "linux");
  assert.deepEqual(both.filter((c) => c.id === "run").map((c) => [c.label, c.command]), [["Install With uv (recommended)", INSTALL.uv], ["Install With pip", INSTALL.pip]]);
  assert.deepEqual(both.map((c) => c.id), ["run", "run", "copy", "path", "setting", "again", "help"]);
  assert.equal(both.find((c) => c.id === "copy")?.command, INSTALL.uv);

  const pip = installChoices(MISSING, "", { ...NO_TOOLS, pip: "pip" }, "win32");
  assert.deepEqual(pip.slice(0, 3).map((c) => c.label), ["Install With pip (recommended)", "Get uv First…", "Install With uv"]);
  assert.equal(pip[0].command, "pip install tiffinboxai");
  assert.match(pip[2].description, /uv was not found on your PATH/);

  // The Python of many Linux systems takes nothing from pip, so there it is not what to begin with.
  const linux = installChoices(MISSING, "", { ...NO_TOOLS, pip: "pip3" }, "linux");
  assert.deepEqual(linux.slice(0, 2).map((c) => [c.label, c.command]), [["Get uv First…", undefined], ["Install With pip", "pip3 install tiffinboxai"]]);
  assert.match(linux[1].detail, /externally-managed-environment/);
  assert.equal(linux.find((c) => c.id === "copy")?.command, "pip3 install tiffinboxai");
  const pipx = installChoices(MISSING, "", { ...NO_TOOLS, pip: "pip3", hasPipx: true }, "linux");
  assert.deepEqual([pipx[0].label, pipx[0].command], ["Install With pipx (recommended)", INSTALL.pipx]);

  const none = installChoices(MISSING, "", NO_TOOLS, "linux");
  assert.ok(none.every((c) => !c.label.includes("recommended")));
  assert.equal(none[0].id, "getUv"); // with neither there is still a way on
});

test("an update goes by the tool and the name it was installed with", () => {
  const command = (tools: Partial<Tools>, platform = "linux") => installChoices(FOUND, "0.11.0", { ...NO_TOOLS, ...tools }, platform)[0];
  assert.equal(command({ uv: true, uvPackages: ["tiffinboxai"] }).command, "uv tool upgrade tiffinboxai");
  assert.equal(command({ uv: true, uvPackages: ["tiffinai"] }).command, "uv tool upgrade tiffinai");
  assert.equal(command({ uv: true, uvPackages: ["tiffinboxai", "tiffinai"] }).command, "uv tool upgrade tiffinboxai tiffinai");
  assert.equal(command({ pipx: true, pip: "pip" }).command, "pipx upgrade tiffinboxai");
  assert.equal(command({ uv: true, pip: "pip" }).command, INSTALL.upgradePip);
  assert.match(command({ uvPackages: ["tiffinboxai"] }, "win32").detail, /Close Claude Code/);
  assert.doesNotMatch(command({ uvPackages: ["tiffinboxai"] }).detail, /Close Claude Code/);
});

test("a wrong path in the settings is cleared first: nothing that is installed would be found", () => {
  const choices = installChoices({ path: undefined, problem: "setting", setting: "/old/tiffinai" }, "", { ...NO_TOOLS, uv: true }, "linux");
  assert.equal(choices[0].id, "clearPath");
  assert.match(choices[0].description, /\/old\/tiffinai/);
});

test("installers are found on the PATH, and what they installed in their own folders", () => {
  const linux = findTools(world("linux", ["/usr/bin/uv", "/usr/bin/pip3", "/home/me/.local/share/uv/tools/tiffinai", "/home/me/.local/share/pipx/venvs/tiffinboxai"], { PATH: "/usr/bin" }));
  assert.deepEqual(linux, { uv: true, pip: "pip3", uvPackages: ["tiffinai"], hasPipx: false, pipx: true });
  const windows = findTools(world("win32", ["C:\\uv\\uv.exe", "C:\\Users\\me\\AppData\\Roaming\\uv\\tools\\tiffinboxai"], { Path: ["C:\\uv", "tools"].join(win32.delimiter), APPDATA: "C:\\Users\\me\\AppData\\Roaming" }));
  assert.deepEqual(windows, { uv: true, pip: "", uvPackages: ["tiffinboxai"], hasPipx: false, pipx: false });
  const elsewhere = findTools(world("linux", ["/t/tiffinboxai"], { PATH: ["/usr/bin", "bin"].join(posix.delimiter), UV_TOOL_DIR: "/t" }));
  assert.deepEqual(elsewhere.uvPackages, ["tiffinboxai"]);
});

// --- setting up -----------------------------------------------------------------------------------------------------

const ALL = { hooks: true, mcp: true, codex: true };
const setup = (more: Partial<SetupInput> = {}): PageModel => setupPage({ name: "shop", options: ALL, initialized: false, step: "preview", suggest: false, ...more });
const PREVIEW = readInitPreview({ ok: true, root: "/shop", notes: ["It also builds a local index."], changes: [
  { action: "create", path: ".context/core.md", why: "" }, { action: "change", path: ".claude/settings.json", why: "Claude Code hooks" },
] });

test("setup shows every file, what for, and that what is there stays", () => {
  const page = setup({ preview: PREVIEW });
  assert.equal(page.state?.text, "It would create 1 file and add to 1 file");
  assert.deepEqual(ids(page.actions), ["apply", "preview"]);
  const [core, settings] = rows(page, "Files");
  assert.deepEqual([core.label, core.stateText], [".context/core.md", "New file"]);
  assert.match(core.detail ?? "", /every agent should know/);
  assert.equal(settings.detail, "Claude Code hooks.");
  assert.deepEqual([settings.stateText, settings.hint, ids(settings.actions)], ["Added to", "What is in it now stays.", ["open"]]);
  assert.match(text(page), /local index/);
});

test("setup's options are choices with a way back, and become the command's own flags", () => {
  const page = setup({ preview: PREVIEW, options: { ...ALL, mcp: false } });
  const [hooks, mcp, , sync] = rows(page, "What to connect");
  assert.deepEqual([hooks.stateText, hooks.actions?.[0].arg], ["Included", "hooks:off"]);
  assert.deepEqual([mcp.stateText, mcp.actions?.[0].arg], ["Left out", "mcp:on"]);
  assert.equal(sync.stateText, "Included");
  // A project that is set up keeps its own choice until someone makes another.
  const later = rows(setup({ initialized: true, preview: PREVIEW }), "What to connect")[3];
  assert.deepEqual([later.stateText, later.actions?.map((a) => a.arg)], ["As it is now", ["autoImport:on", "autoImport:off"]]);
  assert.deepEqual(initArgs(ALL), ["init", "--hooks", "--mcp", "--codex"]);
  assert.deepEqual(initArgs({ hooks: false, mcp: false, codex: false, autoImport: false }), ["init", "--no-hooks", "--no-mcp", "--no-codex", "--no-auto-import"]);
});

test("setup says when nothing would change, when it would stop, and what an older version says", () => {
  const same = setup({ initialized: true, preview: readInitPreview({ ok: true, root: "/shop", notes: [], changes: [] }) });
  assert.match(same.state?.text ?? "", /nothing would change/);
  assert.ok(!ids(same.actions).includes("apply"));
  const stops = setup({ preview: { ok: false, error: ".mcp.json can't be read" } });
  assert.equal(stops.state?.state, "problem");
  assert.ok(!ids(stops.actions).includes("apply") && text(stops).includes(".mcp.json can't be read"));
  const older = setup({ said: "`tiffinai init` in /shop would:\n  create .context/core.md" });
  assert.ok(ids(older.actions).includes("apply") && blocks(older).some((b) => b.type === "code" && b.text.includes("create .context/core.md")));
  assert.equal(setup({ step: "loading" }).state?.state, "neutral");
});

test("only a setup that finished looks finished", () => {
  const done = setup({ step: "done", initialized: true, said: "added hooks", suggest: true });
  assert.equal(done.state?.state, "good");
  assert.deepEqual(rows(done).flatMap((r) => ids(r.actions)), ["createRule", "templates", "suggest", "check"]);
  assert.ok(!text(setup({ step: "done", initialized: true })).includes("Suggest Checks"));
  const failed = setup({ step: "failed", said: "Setup could not finish: disk full" });
  assert.equal(failed.state?.state, "problem");
  assert.ok(ids(failed.actions).includes("output") && text(failed).includes("disk full"));
});

// --- project health ---------------------------------------------------------------------------------------------------

const PROJECT = { name: "shop", state: "ready", problem: "", engineVersion: "0.15.0", broken: {}, commands: 0 } as const;
const health = (more: Partial<HealthInput> = {}) => healthPage({ trusted: true, cli: { path: "/bin/tiffinai", from: "path" }, cliVersion: "", project: PROJECT, ...more });
const doctor = (...items: object[]): Health => readHealth({ version: "0.15.0", status: "ok", sections: [{ name: "Project", items }] });

test("project health is useful without the command", () => {
  const page = health({ cli: MISSING, project: { ...PROJECT, state: "noCli", engineVersion: "" } });
  assert.deepEqual(page.state, { state: "problem", text: "Nothing is checked yet: the tiffinai command was not found" });
  const command = row(page, "tiffinai command");
  assert.deepEqual([command.stateText, ids(command.actions)], ["Unavailable", ["install", "retry"]]);
  assert.equal(row(page, "Compatible version").stateText, "Unknown");
  assert.equal(row(page, "Engine").stateText, "Unavailable");
  assert.ok(blocks(page).some((b) => b.type === "empty" && b.title === "Not known yet"));
  assert.ok(!ids(page.actions).includes("json")); // there is no answer to show

  const setting = row(health({ cli: { path: undefined, problem: "setting", setting: "/old/tiffinai" } }), "tiffinai command");
  assert.ok(setting.stateText === "Needs attention" && setting.detail?.includes("/old/tiffinai"));
});

test("project health says what an untrusted folder, no folder, an old version and a failed engine need", () => {
  assert.deepEqual(ids(row(health({ trusted: false, project: undefined }), "Workspace trust").actions), ["trust"]);
  assert.deepEqual(ids(row(health({ project: undefined }), "Folder").actions), ["folder"]);
  const incompatible = row(health({ cliVersion: "0.11.0", project: { ...PROJECT, state: "incompatible", engineVersion: "" } }), "Compatible version");
  assert.ok(incompatible.stateText === "Needs attention" && incompatible.detail?.includes("0.11.0") && ids(incompatible.actions).includes("install"));
  const older = row(health({ project: { ...PROJECT, engineVersion: "0.13.1" } }), "Compatible version");
  assert.ok(older.stateText === "Optional" && older.detail?.includes("0.15.0"));
  const failed = row(health({ project: { ...PROJECT, state: "failed", problem: "It kept stopping." } }), "Engine");
  assert.deepEqual([failed.stateText, ids(failed.actions)], ["Unavailable", ["retry", "output"]]);
});

test("each status of the doctor has its own word, and only a good one looks good", () => {
  const said = (status: string, fix = "") => { const { row: r } = healthItem({ label: "X", status: status as "ok", detail: "", fix, rules: [] }); return [r.stateText, r.state]; };
  assert.deepEqual(said("ok"), ["Ready", "good"]);
  assert.deepEqual(said("note"), ["Optional", "info"]);
  assert.deepEqual(said("warn", "Do it."), ["Needs attention", "warning"]);
  assert.deepEqual(said("error", "Do it."), ["Needs attention", "problem"]);
  assert.deepEqual(said("error"), ["Unavailable", "problem"]);
  assert.equal(health({ health: doctor({ label: "Git", status: "ok", detail: "a git repository" }) }).state?.state, "good");
  assert.equal(health().state?.state, "neutral"); // nobody asked the doctor yet
  assert.equal(health({ healthError: "it timed out" }).state?.state, "neutral");
  assert.equal(health({ health: doctor({ label: "Drafts", status: "note", detail: "1 not in use" }) }).state?.state, "good");
  assert.deepEqual(health({ health: doctor({ label: "MCP", status: "error", detail: "", fix: "Fix it" }, { label: "Git", status: "warn", detail: "" }) }).state, { state: "problem", text: "1 thing does not work, and 1 more needs attention" });
  const fine = doctor({ label: "Git", status: "ok", detail: "" });
  assert.deepEqual(health({ health: fine, project: { ...PROJECT, state: "noChecks" } }).state, { state: "info", text: "Nothing to fix, but nothing is checked yet: no rule has a check" });
  assert.equal(health({ health: fine, project: { ...PROJECT, state: "notSetUp" } }).state?.text, "This project is not set up yet");
  assert.deepEqual(health({ health: doctor({ label: "Git", status: "warn", detail: "", fix: "Run git init" }) }).state, { state: "warning", text: "1 thing needs attention" });
});

test("what needs doing in the doctor's answer can be done from the page", () => {
  const page = health({
    project: { ...PROJECT, broken: { ".context/rules/bad.md": "line 3: not YAML" } },
    health: doctor(
      { label: ".context/", status: "error", detail: "missing", fix: "Run `tiffinai init`." }, { label: "Claude Code hooks", status: "note", detail: "not set up", fix: "" },
      { label: "Codex hooks", status: "error", detail: "can't be read", fix: "Fix it." }, { label: "Waiting for you", status: "warn", detail: "lint", fix: "Read them." },
      { label: "Review overdue", status: "warn", detail: "1 rule", fix: "Ask the owner.", rules: [{ id: "use-clock", source: ".context/rules/use-clock.md" }] },
      { label: "Could not be read", status: "warn", detail: "bad.md", fix: "`tiffinai build` says why." }, { label: "Something new", status: "warn", detail: "?", fix: "Look." },
    ),
  });
  assert.deepEqual(ids(row(page, ".context/").actions), ["setup"]);
  assert.deepEqual(ids(row(page, "Claude Code hooks").actions), ["setup"]);
  assert.deepEqual(row(page, "Codex hooks").actions?.map((a) => [a.id, a.arg]), [["open", ".codex/hooks.json"]]);
  assert.deepEqual(ids(row(page, "Waiting for you").actions), ["approve"]);
  assert.equal(row(page, "Review overdue").actions?.[0].arg, ".context/rules/use-clock.md");
  assert.deepEqual([row(page, "Could not be read").actions?.[0].arg, row(page, "Could not be read").hint], [".context/rules/bad.md", ".context/rules/bad.md: line 3: not YAML"]);
  assert.deepEqual(ids(row(page, "Something new").actions), ["docs"]);
  assert.ok(ids(page.actions).includes("json"));
});

test("approvals are said to be there only when the doctor misses none", () => {
  const rules = (...items: object[]) => readHealth({ version: "", status: "ok", sections: [{ name: "Rules", items: [{ label: "Checks", status: "ok", detail: "2" }, ...items] }] });
  assert.match(row(health({ health: rules(), project: { ...PROJECT, commands: 2 } }), "Command approvals").detail ?? "", /2 rules run commands, and you allowed each/);
  const waiting = health({ health: rules({ label: "Waiting for you", status: "warn", detail: "lint", fix: "" }), project: { ...PROJECT, commands: 2 } });
  assert.ok(!rows(waiting).some((r) => r.label === "Command approvals"));
  assert.ok(!rows(health({ health: rules() })).some((r) => r.label === "Command approvals")); // no rule runs one
});

// --- insights -----------------------------------------------------------------------------------------------------------

const ZERO = { edits: 0, checked: 0, partial: 0, unchecked: 0, first: 0, passed: 0, problems: 0, same_request: 0, later: 0, no_fix_seen: 0 };
const SIDE = { total: ZERO, rules: [] as object[] };
const insights = (rework: object | null, more: object = {}): Insights => readInsights({
  days: 30, since: "2026-11-28", rework: rework && { counting: true, first_day: "2026-12-01", block: SIDE, trial: SIDE, recurring: [], text_only: [], skipped: 0, ...rework }, overhead: null, usage: null, errors: {}, ...more,
});
const NOW: InsightsInput["now"] = { blocking: 0, trial: 0, stale: 0, checked: false };
const show = (i: Insights, now = NOW) => insightsPage({ name: "shop", insights: i, now });
const rule = (name: string, more: object) => ({ rule: name, agent: "main", mode: "block", edits: 0, first: 0, passed: 0, problems: 0, same_request: 0, later: 0, no_fix_seen: 0, requests: 0, ...more });

test("insights without data explain what is needed, and show no numbers", () => {
  const page = show(insights(null));
  const first = section(page, "Rules most often broken").blocks[0];
  assert.ok(first.type === "empty" && /hooks/.test(first.text) && /rule with a check/.test(first.text));
  assert.equal(blocks(page).filter((b) => b.type === "empty" && b.title === "Nothing counted yet").length, 1); // said once
  assert.ok(!blocks(page).some((b) => b.type === "table" || b.type === "stats"));
  assert.ok(!/\d%/.test(text(page)));
  assert.match(text(section(page, "Findings in this window")), /Nothing has been checked in this window yet/);
  assert.match(text(show(insights(null, { errors: { rework: "The counts could not be read: locked" } }))), /Missing: The counts could not be read: locked/);
});

test("insights say when counting is off, and how to turn it on", () => {
  const page = show(insights({ counting: false }));
  assert.match(page.state?.text ?? "", /Counting is off/);
  assert.equal(page.sections[0].title, "Counting is off");
  assert.ok(page.sections[0].blocks.some((b) => b.type === "code" && b.text === "tiffinai settings rework on"));
  assert.equal(show(insights({})).state, undefined);
});

test("a percentage needs ten to take one of", () => {
  assert.deepEqual([share(3, 0), share(3, 9), share(8, 12)], ["none", "3 of 9", "8 of 12 (67%)"]);
  const few = insights({ block: { total: { ...ZERO, edits: 6, checked: 6, first: 5, passed: 4, problems: 3, same_request: 2, no_fix_seen: 1 }, rules: [rule("use-clock", { edits: 6, first: 5, passed: 4, problems: 3, same_request: 2, no_fix_seen: 1 })] } });
  assert.ok(!/\d%/.test(text(show(few))) && text(show(few)).includes("4 of 5"));
  const many = insights({ block: { total: { ...ZERO, edits: 20, checked: 20, first: 12, passed: 8, problems: 4 }, rules: [rule("use-clock", { edits: 20, first: 12, passed: 8, problems: 4 })] } });
  assert.match(text(show(many)), /8 of 12 \(67%\)/);
  const table = section(show(many), "Rules most often broken").blocks[0];
  assert.ok(table.type === "table" && !table.columns.includes("Agent") && table.numeric?.join() === "2,3,4"); // only the main conversation: nothing to tell apart
});

test("insights keep blocking and trial, counts and estimates apart, and claim no savings", () => {
  const total = { ...ZERO, edits: 5, checked: 5, first: 5, passed: 3, problems: 2, same_request: 1, no_fix_seen: 1 };
  const page = show(insights({
    block: { total, rules: [rule("quiet", { edits: 5 }), rule("use-clock", { edits: 5, problems: 2, first: 5, passed: 3, same_request: 1, no_fix_seen: 1 })] },
    trial: { total: { ...ZERO, edits: 1, problems: 7 }, rules: [rule("no-print", { mode: "trial", agent: "reviewer", problems: 7, edits: 1 })] },
    recurring: [rule("use-clock", { requests: 2, problems: 2 })], text_only: ["be-kind"], skipped: 2,
  }, {
    overhead: { start: 400, by_file: { rules: 3, tokens: 900 }, by_task: { rules: 1, tokens: 90 }, map: null, mcp_start: 200, mcp_tools: 700, measured: [{ label: "with your prompts", value: 12_000 }], sessions: 4 },
    usage: { sessions: 4, items: [{ label: "Prompts you typed", value: 31 }] },
  }), { blocking: 1, trial: 2, stale: 1, checked: true });
  const broken = section(page, "Rules most often broken").blocks[0];
  assert.ok(broken.type === "table");
  assert.deepEqual(broken.rows.map((r) => [r[0], r[1], r[2]]), [["no-print", "On trial", "Helper: reviewer"], ["use-clock", "Blocking", "Main"]]); // a rule nobody broke is not in it
  assert.deepEqual([section(page, "What Tiffin AI adds").badge, section(page, "What it added").badge, section(page, "Past commits").badge, section(page, "Findings").badge], ["Estimate", "Estimated from transcripts", "Simulation", "Now"]);
  assert.ok(page.sections.filter((s) => s.badge).every((s) => s.note), "every number says how it is made");
  assert.match(text(section(page, "What these numbers leave out")), /1 rule without a check: be-kind.*At least 2 edits were not counted/);
  assert.match(page.lead ?? "", /stays on it/);
  assert.ok(!/time saved|money|score|productiv|complian/i.test(text(page)));
});

// --- a context preview, a recommendation, the rules of a file ----------------------------------------------------------

test("a context preview never says that something was sent", () => {
  const c = readContext({
    delivery: "balanced", text: "Project rules", tokens: 312, budget: 1000, core_tokens: 100, map: ["app/billing/refunds.py"],
    rules: [{ id: "use-clock", why: "matches the task text", source: ".context/rules/use-clock.md", tokens: 40 }], left_out: [{ id: "long-one", why: "did not fit the budget", source: "", tokens: 900 }],
    not_sent: [{ id: "no-print", why: "is checked as code, not sent as text", source: ".context/rules/no-print.md", tokens: 0 }],
  });
  const page = contextPage("Refund twice", c, () => "");
  assert.match(page.state?.text ?? "", /preview.*Nothing was sent/);
  assert.match(page.lead ?? "", /Refund twice/);
  assert.match(text(section(page, "Size")), /312 of 1,000.*4 characters a token/);
  assert.equal(section(page, "Not for this prompt (1)").collapsed, true);
  assert.deepEqual(rows(page, "Rules included").map((r) => [r.meta, r.actions?.[0].arg]), [["40 tokens", ".context/rules/use-clock.md"]]);
  assert.equal(rows(page, "Left out")[0].actions, undefined); // it has no file to open
  assert.ok(page.filter && blocks(page).some((b) => b.type === "code" && b.text === "Project rules"));
});

test("a context preview of an older engine, or of nothing, says so", () => {
  const page = contextPage("x", readContext({ delivery: "enforcement-only", text: "", tokens: 0, budget: 0, rules: [{ id: "a", why: "w" }], left_out: [], map: [] }), (r) => `.context/rules/${r.id}.md`);
  assert.ok(!page.sections.some((s) => s.title.startsWith("Not for this prompt")));
  assert.match(text(page), /tiffinai 0\.15\.0 also says/);
  assert.equal(rows(page, "Rules included")[0].actions?.[0].arg, ".context/rules/a.md");
  assert.ok(blocks(page).some((b) => b.type === "empty" && b.title === "Nothing would be sent"));
  assert.match(text(section(page, "Size")), /The checks run all the same/);
});

test("a routing recommendation is only that", () => {
  const plan = { complexity: { tier: "small", certainty: "low", risks: [], reasons: ["one file"] }, recommended: { model: "claude-haiku-5", effort: "low", keeps_selection: false }, notes: ["Your limit is high."] };
  const page = routePage("Fix a typo", readRoute(plan));
  assert.match(page.state?.text ?? "", /nothing was changed/);
  assert.equal(rows(page)[0].label, "claude-haiku-5");
  assert.match(text(page), /one file.*Your limit is high/);
  assert.equal(rows(routePage("x", readRoute({ ...plan, recommended: { model: null, effort: null, keeps_selection: true } })))[0].label, "Keep your selection");
});

const RULES: RuleInfo[] = readRules({ broken: {}, rules: [
  { id: "use-clock", source: ".context/rules/use-clock.md", kind: "grep", mode: "block" }, { id: "needs-migration", source: ".context/rules/m.md", kind: "change", mode: "trial" },
  { id: "lint", source: ".context/rules/lint.md", kind: "lint", mode: "block", command: "ruff check {files}", allowed: false }, { id: "be-kind", source: ".context/rules/k.md", kind: "guidance", mode: null },
] }).rules;
const fileRules = (which: Record<string, boolean>, more: object = {}) => fileRulesPage({
  file: "app/a.py", rules: readFileRules({ path: "app/a.py", rules: Object.entries(which).map(([id, applies]) => ({ id, applies, why: applies ? "matches app/**" : "its paths don't match" })) }).rules as FileRule[],
  rule: (id) => RULES.find((r) => r.id === id), onSave: true, broken: {}, ...more,
});

test("the rules of a file are grouped by when they are checked", () => {
  const page = fileRules({ "use-clock": true, "needs-migration": true, lint: true, "be-kind": true });
  assert.deepEqual(page.sections.map((s) => [s.title, rows(page, s.title).map((r) => r.label)]), [
    ["Checked on every save (1)", ["use-clock"]], ["Checked with the whole change (1)", ["needs-migration"]], ["Runs a command (1)", ["lint"]], ["Guidance for agents (1)", ["be-kind"]],
  ]);
  assert.equal(page.state?.text, "3 rules with a check are about this file, and 1 for agents only");
  assert.match(row(page, "use-clock").hint ?? "", /^Matches app\/\*\*\./);
  assert.equal(row(page, "needs-migration").stateText, "On trial");
  assert.ok(ids(row(page, "lint").actions).includes("approve") && /not allowed yet/.test(row(page, "lint").hint ?? ""));
  assert.equal(fileRules({ "use-clock": true }, { onSave: false }).sections[0].title, "Checked when you check this file (1)");
});

test("a file without a rule is not made to look checked", () => {
  const none = fileRules({ "use-clock": false });
  assert.deepEqual([none.state?.state, none.state?.text], ["neutral", "No rule is about this file, so nothing in it is checked"]);
  assert.ok(blocks(none).some((b) => b.type === "empty" && ids(b.actions).includes("createRule")));
  assert.equal(section(none, "Not about this file (1)").collapsed, true);
  assert.ok(!ids(none.actions).includes("check"));
  const guidance = fileRules({ "be-kind": true });
  assert.match(guidance.state?.text ?? "", /Nothing in this file is checked/);
  const broken = fileRules({}, { broken: { ".context/rules/bad.md": "not YAML" } });
  assert.equal(rows(broken, "Rules that can't be read")[0].actions?.[0].arg, ".context/rules/bad.md");
});

test("a command that is only missing from this window's PATH is not offered for installing once more", () => {
  const input = (cli: Lookup): HealthInput => ({
    trusted: true, cli, cliVersion: "0.15.0", project: { name: "shop", state: "ready", problem: "", engineVersion: "0.15.0", broken: {}, commands: 0 },
    health: { version: "0.15.0", status: "error", sections: [{ name: "Tiffin AI", items: [{ label: "Version", status: "ok", detail: "0.15.0", fix: "", rules: [] }] }, { name: "Agents", items: [
      { label: "tiffinai on PATH", status: "error", detail: "not found: agents can't run it", fix: "Install it for your user: `uv tool install tiffinai`.", rules: [] }] }] },
  });
  const page = healthPage(input({ path: "/home/me/.local/bin/tiffinai", from: "known folder" }));
  assert.equal(page.state?.text, "1 thing needs attention");
  const [first] = page.sections;
  const rows = first.blocks[0].type === "rows" ? first.blocks[0].rows : [];
  assert.equal(first.title, "What to do"); // by name, and before what is fine
  assert.match(rows[0].hint ?? "", /open it again/);
  assert.ok(!rows[0].actions?.some((a) => a.id === "install"));
  assert.ok(!page.sections.slice(1).some((s) => JSON.stringify(s).includes("on PATH")), "and not said twice");
  assert.ok(!JSON.stringify(page.sections.slice(1)).includes('"label":"Version"'), "nor the version");
});
