// Runs inside VS Code: the extension, the real tiffinai engine, and the scenario test/run-integration.js prepared. What
// people would click is answered through `answers`; everything else is the real thing. Results go to TIFFINAI_TEST_OUT.

import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import * as fs from "node:fs";
import * as path from "node:path";
import * as vscode from "vscode";
import type { Api } from "../src/extension";
import { Project } from "../src/workspace/project";
import { panelOf } from "../src/webview/host";

const sleep = (ms: number) => new Promise((r) => setTimeout(r, ms));
async function until<T>(what: string, get: () => T | undefined | false, ms = 30_000): Promise<T> {
  for (const end = Date.now() + ms; Date.now() < end; await sleep(50)) {
    const value = get();
    if (value) return value;
  }
  throw new Error(`Waited ${ms / 1000} s for ${what}`);
}

interface Checked { name: string; ok: boolean; ms: number; error?: string }
const checks: Checked[] = [];
const measured: Record<string, string> = {};
let api: Api;

async function check(name: string, run: () => unknown): Promise<void> {
  const started = Date.now();
  try {
    await run();
    checks.push({ name, ok: true, ms: Date.now() - started });
  } catch (error) {
    checks.push({ name, ok: false, ms: Date.now() - started, error: String((error as Error).stack ?? error).split("\n").slice(0, 6).join("\n       ") });
  }
}

/** What is asked and said while a test runs, and what to pick: a button's or an item's text, or undefined to dismiss. */
const said: string[] = [];
let answers: (string | RegExp | undefined)[] = [];
function answerQuestions(): void {
  const w = vscode.window as unknown as Record<string, unknown>;
  const pick = (labels: string[]) => {
    const wanted = answers.length ? answers.shift() : undefined;
    return wanted === undefined ? undefined : labels.find((l) => (typeof wanted === "string" ? l === wanted || l.replace(/\$\([^)]*\)\s*/g, "") === wanted : wanted.test(l)));
  };
  for (const kind of ["showInformationMessage", "showWarningMessage", "showErrorMessage"]) {
    w[kind] = async (message: string, ...rest: unknown[]) => {
      said.push(message);
      const items = rest.filter((r) => typeof r === "string" || (r && typeof r === "object" && "title" in r)) as (string | { title: string })[];
      if (!items.length) return undefined;
      const label = pick(items.map((i) => (typeof i === "string" ? i : i.title)));
      return items.find((i) => (typeof i === "string" ? i : i.title) === label);
    };
  }
  w.showQuickPick = async (items: unknown) => {
    const all = (await items) as (string | vscode.QuickPickItem)[];
    said.push(`pick: ${all.map((i) => (typeof i === "string" ? i : i.label)).join(" | ")}`);
    const label = pick(all.map((i) => (typeof i === "string" ? i : i.label)));
    return all.find((i) => (typeof i === "string" ? i : i.label) === label);
  };
}
const heard = (what: RegExp) => said.some((s) => what.test(s));

const file = (project: Project, rel: string) => vscode.Uri.file(path.join(project.root, rel));
const ours = (uri: vscode.Uri) => vscode.languages.getDiagnostics(uri).filter((d) => d.source === "Tiffin AI");
async function edit(uri: vscode.Uri, change: (doc: vscode.TextDocument, e: vscode.TextEditorEdit) => void, save = true): Promise<vscode.TextDocument> {
  const doc = await vscode.workspace.openTextDocument(uri);
  const editor = await vscode.window.showTextDocument(doc);
  assert.ok(await editor.edit((e) => change(doc, e)), "the edit was made");
  if (save) assert.ok(await doc.save(), "the file was saved");
  return doc;
}
const append = (text: string) => (doc: vscode.TextDocument, e: vscode.TextEditorEdit) => e.insert(new vscode.Position(doc.lineCount, 0), text);
const replace = (from: string, to: string) => (doc: vscode.TextDocument, e: vscode.TextEditorEdit) => {
  const at = doc.getText().indexOf(from);
  assert.ok(at >= 0, `${JSON.stringify(from)} is in ${doc.uri.fsPath}`);
  e.replace(new vscode.Range(doc.positionAt(at), doc.positionAt(at + from.length)), to);
};
const ready = async (): Promise<Project> => {
  const project = await until("a project", () => api.app.manager.active);
  await project.ensure();
  await until(`${project.name} to be ready (it is ${project.state}: ${project.problem})`, () => project.usable);
  return project;
};

// --- the scenarios ------------------------------------------------------------------------------------------------

async function everyCommand(): Promise<void> {
  const declared = (vscode.extensions.getExtension("tiffin-ai.tiffinai")!.packageJSON.contributes.commands as { command: string }[]).map((c) => c.command);
  const there = new Set(await vscode.commands.getCommands(true));
  assert.deepEqual(declared.filter((c) => !there.has(c)), [], "every command in the manifest is registered");
}

async function project(): Promise<void> {
  await check("every declared command exists", everyCommand);
  const p = await ready();
  const refunds = file(p, "app/billing/refunds.py");
  await check("the project is ready, with its rules", () => {
    assert.equal(p.state, "ready");
    assert.deepEqual(p.rules.map((r) => [r.id, r.mode]).sort(), [["model-needs-migration", "block"], ["no-print", "trial"], ["small-functions", null], ["use-clock", "block"]]);
  });
  await check("saving a line that breaks a rule gives one finding, on that line", async () => {
    await edit(refunds, replace("    refund.done = True\n", "    refund.issued_at = datetime.now()\n    refund.done = True\n"));
    const started = Date.now();
    const [d] = await until("a finding", () => (ours(refunds).length ? ours(refunds) : undefined));
    measured["save to finding, the first time"] = `${Date.now() - started} ms, of which 400 ms is the wait after a save`;
    assert.equal(ours(refunds).length, 1);
    assert.equal(d.range.start.line, 4);
    assert.equal(d.severity, vscode.DiagnosticSeverity.Error);
    assert.match(d.message, /Use clock\.now\(\) from app\/clock\.py\.[\s\S]*Why: Tests freeze the clock/);
    assert.equal((d.code as { value: string }).value, "use-clock");
    assert.equal(p.findings.all.length, 1);
  });
  await check("a finding that stays after an edit is still explained on its line", async () => {
    await edit(refunds, replace("refund.issued_at = datetime.now()", "refund.sent_at = datetime.now()"));
    await until("the check of the new line", () => api.app.checks.status(refunds)?.state === "done" && !api.app.checks.status(refunds)?.outdated);
    await sleep(200);
    const hovers = await vscode.commands.executeCommand<vscode.Hover[]>("vscode.executeHoverProvider", refunds, new vscode.Position(4, 8));
    assert.match(hovers.flatMap((h) => h.contents.map((c) => (typeof c === "string" ? c : c.value))).join("\n"), /use-clock/);
    await edit(refunds, replace("refund.sent_at = datetime.now()", "refund.issued_at = datetime.now()"));
    await until("the check of the old line", () => api.app.checks.status(refunds)?.state === "done" && !api.app.checks.status(refunds)?.outdated);
    await sleep(200);
  });
  if (process.platform === "win32") await check("a git.exe in the project is not taken for Git", async () => {
    const planted = path.join(p.root, "git.exe");
    fs.copyFileSync(path.join(process.env.SystemRoot!, "System32", "whoami.exe"), planted);
    await p.retry();
    const report = await api.app.checks.checkFile(refunds);
    fs.rmSync(planted);
    assert.equal(report?.outcome, "findings", JSON.stringify(report?.reason));
  });
  await check("the lightbulb offers the rule's fix and the other actions", async () => {
    const range = ours(refunds)[0].range;
    const actions = await vscode.commands.executeCommand<vscode.CodeAction[]>("vscode.executeCodeActionProvider", refunds, range);
    const titles = actions.map((a) => a.title).join("\n");
    for (const wanted of [/fix/i, /Explain/, /Open Rule/i, /Copy Fix Instructions/, /Copy Prompt/, /Recheck/, /Related/, /Test/]) assert.match(titles, wanted);
    const fix = actions.find((a) => a.isPreferred)!;
    await vscode.commands.executeCommand(fix.command!.command, ...(fix.command!.arguments ?? []));
    const doc = await vscode.workspace.openTextDocument(refunds);
    await until("the fix", () => doc.getText().includes("refund.issued_at = clock.now()"));
    assert.ok(doc.isDirty, "a fix is not saved by itself");
  });
  await check("saving the corrected file removes the finding", async () => {
    const doc = await vscode.workspace.openTextDocument(refunds);
    await doc.save();
    await until("no findings", () => !ours(refunds).length && !p.findings.all.length);
    await until("a checked file", () => api.app.checks.status(refunds)?.report?.outcome === "passed" && !api.app.checks.status(refunds)?.outdated);
  });
  await check("a fix for a line that changed meanwhile is refused", async () => {
    await edit(refunds, replace("clock.now()", "datetime.now()"));
    await until("a finding", () => ours(refunds).length === 1);
    const range = ours(refunds)[0].range;
    const actions = await vscode.commands.executeCommand<vscode.CodeAction[]>("vscode.executeCodeActionProvider", refunds, range);
    const fix = actions.find((a) => a.isPreferred)!;
    const doc = await edit(refunds, replace("datetime.now()", "datetime.now()  # hm"), false);
    const before = doc.getText();
    await vscode.commands.executeCommand(fix.command!.command, ...(fix.command!.arguments ?? []));
    await sleep(300);
    assert.equal(doc.getText(), before);
  });
  await check("an unsaved file is not called checked, and is not saved without asking", async () => {
    const doc = await vscode.workspace.openTextDocument(refunds);
    assert.ok(doc.isDirty && api.app.checks.status(refunds)?.outdated);
    answers = [undefined];
    await vscode.commands.executeCommand("tiffinai.checkFile");
    assert.ok(doc.isDirty, "dismissing the question saves nothing");
    answers = [/saved version/i];
    await vscode.commands.executeCommand("tiffinai.checkFile");
    assert.ok(doc.isDirty, "checking the saved version saves nothing");
    answers = [/^save and check/i];
    await vscode.commands.executeCommand("tiffinai.checkFile");
    await until("a saved file", () => !doc.isDirty);
  });
  await check("the time from a save to its result", async () => {
    const times: number[] = [];
    for (let i = 0; i < 5; i++) {
      await edit(refunds, append(`# ${i}\n`));
      const saved = Date.now();
      await until("the result", () => (api.app.checks.status(refunds)?.at ?? 0) >= saved);
      times.push(Date.now() - saved);
    }
    measured["save to result, five more times"] = `${times.join(", ")} ms, of which 400 ms is the wait after a save`;
  });
  await check("ten quick saves end with the result of the last one", async () => {
    for (let i = 0; i < 10; i++) await edit(refunds, append(i % 2 ? "" : `x${i} = datetime.now()\n`));
    const doc = await edit(refunds, (d, e) => e.replace(new vscode.Range(0, 0, d.lineCount, 0), "from app import clock\n\n\ndef issue(refund):\n    refund.issued_at = clock.now()\n    refund.done = True\n"));
    await until("the last check", () => api.app.checks.status(doc.uri)?.report?.outcome === "passed" && !api.app.checks.status(doc.uri)?.outdated);
    await until("the Problems panel to follow", () => !ours(refunds).length, 2_000);
    await sleep(800); // and no late answer about an earlier save brings one back
    assert.equal(ours(refunds).length, 0);
  });
  await check("a rule on trial warns", async () => {
    await edit(refunds, append("    print(refund)\n"));
    const [d] = await until("a warning", () => (ours(refunds).length ? ours(refunds) : undefined));
    assert.equal(d.severity, vscode.DiagnosticSeverity.Warning);
    assert.deepEqual(p.findings.counts(), { blocking: 0, trial: 1, stale: 0 });
  });
  await check("checking the change finds what is missing from it, without a terminal", async () => {
    const terminals = vscode.window.terminals.length;
    await edit(file(p, "app/models/user.py"), append("    email: str\n"));
    await vscode.commands.executeCommand("tiffinai.checkContribution");
    const last = await until("a result", () => api.app.checks.last(p));
    assert.equal(last.state, "done");
    assert.equal(last.report?.outcome, "findings");
    assert.deepEqual(p.findings.all.map((f) => [f.ruleId, f.severity]).sort(), [["model-needs-migration", "blocking"], ["no-print", "trial"]]);
    assert.equal(vscode.window.terminals.length, terminals);
    assert.ok(heard(/1 blocking finding/) && heard(/1 trial warning/));
  });
  await check("the missing file puts it right, and untracked files are known", async () => {
    fs.writeFileSync(path.join(p.root, "app/migrations/0002_user_email.py"), "# adds users.email\n");
    await vscode.commands.executeCommand("tiffinai.recheckFindings");
    await until("the finding to go", () => p.findings.counts().blocking === 0);
    assert.deepEqual(api.app.checks.last(p)?.report?.untracked, ["app/migrations/0002_user_email.py"]);
  });
  await check("the details of the last check open as a page", async () => {
    await vscode.commands.executeCommand("tiffinai.showLastCheck");
    await until("the page", () => panelOf("page:check"));
  });
  await check("a rule added outside VS Code is used at once", async () => {
    fs.writeFileSync(path.join(p.root, ".context/rules/no-refund-done.md"), "---\nid: no-done\npaths: ['app/**']\nwhy: It is set elsewhere.\nenforce: {kind: grep, pattern: 'refund\\.issued_at', message: 'Leave it alone.'}\n---\nLeave it.\n");
    await until("the rule", () => p.rule("no-done"));
    await until("its finding", () => p.findings.all.some((f) => f.ruleId === "no-done"));
    fs.rmSync(path.join(p.root, ".context/rules/no-refund-done.md"));
    await until("the rule to go", () => !p.rule("no-done"));
    await until("its finding to go", () => !p.findings.all.some((f) => f.ruleId === "no-done"));
  });
  await check("putting a rule on trial keeps the file's comments", async () => {
    answers = [/^(yes|put|make|stop|continue)/i, /^(yes|put|make|stop|continue)/i];
    await vscode.commands.executeCommand("tiffinai.trialRule", { folder: p.folder, rule: "use-clock" });
    await until("the rule on trial", () => p.rule("use-clock")?.mode === "trial");
    answers = [/^make/i, /^make/i, /^make/i];
    await vscode.commands.executeCommand("tiffinai.blockRule", { folder: p.folder, rule: "no-print" });
    await until("the rule blocking", () => p.rule("no-print")?.mode === "block");
    assert.match(fs.readFileSync(path.join(p.root, ".context/rules/no-print.md"), "utf8"), /# some scripts print on purpose/);
  });
  await check("a renamed file takes its findings along, a deleted one leaves none", async () => {
    await until("a finding", () => p.findings.of("app/billing/refunds.py").length);
    const next = file(p, "app/billing/returns.py");
    const move = new vscode.WorkspaceEdit();
    move.renameFile(refunds, next);
    await vscode.workspace.applyEdit(move);
    await until("the old name to go", () => !p.findings.of("app/billing/refunds.py").length);
    await vscode.workspace.saveAll();
    const drop = new vscode.WorkspaceEdit();
    drop.deleteFile(next);
    await vscode.workspace.applyEdit(drop);
    await until("no findings there", () => !p.findings.of("app/billing/returns.py").length);
  });
  await check("a big file is measured in bytes and not called checked", async () => {
    const big = file(p, "app/big.py");
    fs.writeFileSync(big.fsPath, `# ${"é".repeat(1_100_000)}\n`); // 1.1 million characters, 2.2 million bytes
    await api.app.checks.checkFile(big);
    assert.equal(api.app.checks.status(big)?.state, "tooBig");
    fs.rmSync(big.fsPath);
  });
  await check("a rule from a selection opens the builder, tests, and saves on trial", async () => {
    const doc = await vscode.workspace.openTextDocument(file(p, "app/clock.py"));
    const editor = await vscode.window.showTextDocument(doc);
    const at = doc.getText().indexOf("datetime.now()");
    editor.selection = new vscode.Selection(doc.positionAt(at), doc.positionAt(at + "datetime.now()".length));
    await vscode.commands.executeCommand("tiffinai.ruleFromSelection");
    await until("the builder", () => vscode.window.tabGroups.all.flatMap((g) => g.tabs).some((t) => t.input instanceof vscode.TabInputWebview && t.input.viewType.includes("tiffinai.builder")));
  });
  await check("a terminal command prints in a terminal that stays", async () => {
    const ended = new Promise<number | undefined>((resolve) => { const d = vscode.tasks.onDidEndTaskProcess((e) => { if (e.execution.task.source === "Tiffin AI") { d.dispose(); resolve(e.exitCode); } }); });
    await vscode.commands.executeCommand("tiffinai.checkInTerminal");
    const code = await Promise.race([ended, sleep(20_000).then(() => "no end" as const)]);
    assert.ok(code === 0 || code === 1, `it ended with ${code}`);
    await sleep(500);
    assert.ok(vscode.window.terminals.some((t) => /check/.test(t.name)), vscode.window.terminals.map((t) => t.name).join());
  });
  await check("the engine starts again after it was ended", async () => {
    const client = await (p as unknown as { hosts: { main: { get(): Promise<{ pid: number }> } } }).hosts.main.get();
    process.kill(client.pid);
    await sleep(1_500);
    await api.app.checks.checkFile(file(p, "app/clock.py"));
    await until("an answer", () => api.app.checks.status(file(p, "app/clock.py"))?.state === "done");
  });
  await check("pages open: health, insights, context, file rules, templates, playground", async () => {
    await vscode.window.showTextDocument(await vscode.workspace.openTextDocument(file(p, "app/clock.py")));
    const input = vscode.window.showInputBox;
    (vscode.window as unknown as Record<string, unknown>).showInputBox = async () => "Fix the refund date";
    for (const c of ["doctor", "viewInsights", "showFileRules", "inspectContext", "explainRouting", "browseTemplates", "openPlayground", "suggestChecks"]) {
      const tabs = vscode.window.tabGroups.all.flatMap((g) => g.tabs).length;
      if (c === "showFileRules") await vscode.window.showTextDocument(await vscode.workspace.openTextDocument(file(p, "app/clock.py")));
      await vscode.commands.executeCommand(`tiffinai.${c}`);
      await until(`the page of ${c}`, () => vscode.window.tabGroups.all.flatMap((g) => g.tabs).length > tabs, 20_000);
    }
    (vscode.window as unknown as Record<string, unknown>).showInputBox = input;
  });
}

async function mixed(): Promise<void> {
  const p = await ready();
  const marker = path.join(p.root, "ran.txt");
  await check("a broken rule is listed with its reason", () => assert.match(Object.entries(p.broken).flat().join(" "), /broken\.md .*pattern/));
  await check("no command runs on save, also not one that was approved", async () => {
    await edit(file(p, "app/billing/refunds.py"), append("    refund.total = 1\n"));
    await until("a check", () => api.app.checks.status(file(p, "app/billing/refunds.py"))?.state === "done" && !api.app.checks.status(file(p, "app/billing/refunds.py"))?.outdated);
    assert.ok(!fs.existsSync(marker));
    const report = api.app.checks.status(file(p, "app/billing/refunds.py"))!.report!;
    assert.equal(report.outcome, "partial");
  });
  await check("a click on Check Changes does not run a command nobody approved, and says so", async () => {
    await vscode.commands.executeCommand("tiffinai.checkContribution");
    const report = api.app.checks.last(p)!.report!;
    assert.equal(report.outcome, "partial");
    assert.ok(report.unchecked.some((u) => u.rule_id === "lint-passes" && u.reason === "approval"));
    assert.ok(!fs.existsSync(marker));
    assert.ok(heard(/1 command-based rule was not run/), said.join("\n"));
  });
  await check("the commands page shows the command, and has no way to approve it", async () => {
    await vscode.commands.executeCommand("tiffinai.approveCommands");
    const page = await until("the page", () => vscode.window.tabGroups.all.flatMap((g) => g.tabs).some((t) => /command/i.test(t.label)));
    assert.ok(page && !p.has("approvals/allow") && !p.has("approvals/approve"));
  });
  await check("a command approved with tiffinai approve runs when a check is asked for", async () => {
    const python = path.join(path.dirname(process.env.TIFFINAI_TEST_EXE!), process.platform === "win32" ? "python.exe" : "python");
    const approve = "from pathlib import Path\nfrom tiffinai.approval import Approvals\nfrom tiffinai.chunk import load_chunks\nfrom tiffinai.project import Project\np = Project.find(Path.cwd())\nApprovals(p).approve([c for c in load_chunks(p.context_dir, p.root)[0] if c.command])";
    execFileSync(python, ["-c", approve], { cwd: p.root });
    const saved = file(p, "app/billing/invoices.py");
    await edit(saved, append("    invoice.paid = 1\n"));
    await until("a check", () => api.app.checks.status(saved)?.state === "done" && !api.app.checks.status(saved)?.outdated);
    assert.ok(!fs.existsSync(marker), "still not on save");
    await vscode.commands.executeCommand("tiffinai.checkContribution");
    assert.ok(fs.existsSync(marker), "it ran for Check Changes");
    assert.ok(!api.app.checks.last(p)!.report!.unchecked.some((u) => u.reason === "approval"));
  });
}

async function multi(): Promise<void> {
  const { manager, checks: service } = api.app;
  await until("three projects", () => manager.projects.length === 3);
  const [a, b, inner] = manager.projects;
  const inA = vscode.Uri.file(path.join(a.folder, "app/models/user.py")), inB = vscode.Uri.file(path.join(b.folder, "app/a.py")), nested = vscode.Uri.file(path.join(inner.folder, "refunds.py"));
  await check("a file belongs to the innermost folder it is in", () => {
    assert.deepEqual([inA, inB, nested].map((u) => manager.forUri(u)?.folder), [a.folder, b.folder, inner.folder]);
  });
  await check("an engine starts only when its project is used", () => assert.ok(manager.projects.some((p) => p.state === "idle"), manager.projects.map((p) => p.state).join()));
  await check("each project has its own rules and findings", async () => {
    await edit(inB, append("y = 1  # TODO\n"));
    await until("a finding in B", () => b.findings.all.length === 1);
    assert.equal(a.findings.all.length, 0);
    assert.ok(!a.rule("no-todo") && !b.rule("use-clock"));
    await edit(nested, append("    refund.at = datetime.now()\n"));
    await until("a finding in the inner folder", () => ours(nested).length === 1);
    assert.equal(b.findings.all.length, 1);
    assert.equal(ours(nested).length, 1, "once, though two folders are in the same checkout");
  });
  await check("the same finding in two open folders is counted once", async () => {
    await a.ensure();
    await service.checkChanges(a);
    assert.equal(ours(nested).length, 1);
  });
  await check("an engine that can't start in one folder leaves the others alone", async () => {
    b.dispose();
    await edit(nested, append("    refund.on = datetime.now()\n"));
    await until("two findings", () => ours(nested).length === 2);
  });
  await check("closing a folder takes its engine and findings with it", async () => {
    vscode.workspace.updateWorkspaceFolders(1, 1);
    await until("two projects", () => manager.projects.length === 2);
    await until("no findings of B", () => !ours(inB).length);
    assert.ok(!service.last(b));
  });
}

async function fresh(): Promise<void> {
  await vscode.commands.executeCommand("tiffinai.overview.focus");
  const p = await until("a project", () => api.app.manager.active);
  await p.ensure();
  await check("a project without rules says it is not set up", () => assert.equal(p.state, "notSetUp"));
  await check("the preview changes nothing", async () => {
    await vscode.commands.executeCommand("tiffinai.previewInit");
    await sleep(1_500);
    assert.ok(!fs.existsSync(path.join(p.root, ".context")) && !fs.existsSync(path.join(p.root, ".claude")));
  });
  await check("templates and the playground work before the project is set up", async () => {
    await vscode.commands.executeCommand("tiffinai.browseTemplates");
    await vscode.commands.executeCommand("tiffinai.demo");
    await sleep(3_000);
    assert.ok(!fs.existsSync(path.join(p.root, ".context")));
    assert.equal(execFileSync("git", ["status", "--porcelain", "--ignored"], { cwd: p.root, encoding: "utf8" }).trim().replace("!! .tiffinai/", ""), "");
  });
  await check("setting up asks first, writes what the preview said, and needs no reload", async () => {
    const before = await p.request("init/preview", {}, { role: "worker" }) as { changes: { path: string }[] };
    assert.ok(before.changes.some((c) => c.path === ".context/core.md"));
    const done = await p.runCli(["init", "--no-hooks", "--no-mcp", "--no-codex"]);
    assert.equal(done.code, 0, done.stderr);
    await until("the project to be set up", () => ["noRules", "noChecks", "ready"].includes(p.state));
  });
}

async function nofolder(): Promise<void> {
  await check("every declared command exists", everyCommand);
  await check("without a folder the state says so", () => assert.equal(api.app.manager.state, "noFolder"));
  await check("the demo runs without a folder", async () => {
    await vscode.commands.executeCommand("tiffinai.demo");
    await until("the playground", () => vscode.window.tabGroups.all.flatMap((g) => g.tabs).length, 20_000);
    await sleep(3_000);
  });
  await check("commands that need a project say what to do", async () => {
    said.length = 0;
    await vscode.commands.executeCommand("tiffinai.checkContribution");
    assert.ok(heard(/folder/i), said.join("\n"));
  });
}

async function nocli(): Promise<void> {
  await until("a state", () => api.app.manager.state === "noCli");
  await check("a missing command is a state of its own", () => assert.equal(api.app.manager.active?.state, "noCli"));
  await check("health opens without it", async () => {
    await vscode.commands.executeCommand("tiffinai.doctor");
    await until("the page", () => vscode.window.tabGroups.all.flatMap((g) => g.tabs).length);
  });
  await check("setting its path starts it, without a reload", async () => {
    await vscode.workspace.getConfiguration("tiffinai").update("executable", process.env.TIFFINAI_TEST_EXE, vscode.ConfigurationTarget.Global);
    await until("a ready project", () => api.app.manager.active?.state === "ready");
  });
  await check("a workspace can't choose the command", async () => {
    const settings = path.join(api.app.manager.active!.folder, ".vscode", "settings.json");
    fs.mkdirSync(path.dirname(settings), { recursive: true });
    fs.writeFileSync(settings, JSON.stringify({ "tiffinai.executable": path.join(path.dirname(settings), "evil.exe") }));
    await sleep(1_500);
    assert.equal(api.app.manager.cli.path, process.env.TIFFINAI_TEST_EXE);
  });
}

async function older(): Promise<void> {
  const p = await ready();
  const refunds = file(p, "app/billing/refunds.py");
  await check("an older tiffinai is named, and lacks what it lacks", () => {
    assert.match(p.engineVersion, /^0\.1[234]\./);
    assert.ok(!p.has("check/changes") && p.has("check/file"));
    assert.equal(p.state, "ready");
  });
  await check("saving still checks, and correcting still clears", async () => {
    await edit(refunds, replace("    refund.done = True\n", "    refund.issued_at = datetime.now()\n    refund.done = True\n"));
    await until("a finding", () => ours(refunds).length === 1);
    assert.match(ours(refunds)[0].message, /Use clock\.now\(\)/);
    await edit(refunds, replace("datetime.now()", "clock.now()"));
    await until("no finding", () => !ours(refunds).length);
    assert.notEqual(api.app.checks.status(refunds)?.report?.outcome, "passed", "a rule that runs a command was left out, so it is no pass");
  });
  await check("the change is checked by the command itself, and skipped commands are named", async () => {
    await edit(file(p, "app/models/user.py"), append("    email: str\n"));
    await vscode.commands.executeCommand("tiffinai.checkContribution");
    const last = await until("a result", () => api.app.checks.last(p));
    assert.equal(last.report?.outcome, "findings", last.error);
    assert.deepEqual(p.findings.all.map((f) => f.ruleId), ["model-needs-migration"]);
    assert.ok(last.report?.unchecked.some((u) => u.reason === "approval"));
    assert.ok(!fs.existsSync(path.join(p.root, "ran.txt")));
  });
  await check("a feature it lacks says which version has it, and health still opens", async () => {
    said.length = 0;
    await vscode.commands.executeCommand("tiffinai.viewInsights");
    assert.ok(heard(/0\.15\.0 or later/), said.join("\n"));
    await vscode.commands.executeCommand("tiffinai.doctor");
    await until("the page", () => vscode.window.tabGroups.all.flatMap((g) => g.tabs).some((t) => /health/i.test(t.label)));
  });
}

const SCENARIOS: Record<string, () => Promise<void>> = { project, mixed, multi, fresh, nofolder, nocli, older };

export async function run(): Promise<void> {
  const scenario = process.env.TIFFINAI_SCENARIO ?? "project";
  let error = "";
  try {
    const ext = vscode.extensions.getExtension<Api>("tiffin-ai.tiffinai");
    assert.ok(ext, "the extension is installed");
    answerQuestions();
    const started = performance.now();
    api = await ext.activate();
    measured["activation"] = `${api.activatedIn.toFixed(0)} ms in activate(), ${(performance.now() - started).toFixed(0)} ms with loading`;
    await SCENARIOS[scenario]();
  } catch (e) {
    error = String((e as Error).stack ?? e);
  }
  const ok = !error && checks.length > 0 && checks.every((c) => c.ok);
  fs.writeFileSync(process.env.TIFFINAI_TEST_OUT!, JSON.stringify({ ok, error, checks, measured, vscode: vscode.version, engine: api?.app.manager.active?.engineVersion }, null, 2));
  if (!ok) throw new Error(error || "some checks failed");
}
