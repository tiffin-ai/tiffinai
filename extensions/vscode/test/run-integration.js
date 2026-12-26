// Runs test/integration.ts inside VS Code with the real tiffinai engine, once for each scenario in test/workspaces.js,
// a few at a time. Each has its own window, profile, project and home folder. Usage:
//   npm run test:integration -- [scenario...]
// TIFFINAI_EXE picks the tiffinai to test with (default: this checkout's .venv), TIFFINAI_OLD_EXE one from before 0.15
// for the scenario "older", VSCODE_VERSION the VS Code build
// (default: stable; downloaded once into .vscode-test/), KEEP=1 keeps the folders.
const fs = require("node:fs");
const path = require("node:path");
const { downloadAndUnzipVSCode, runTests } = require("@vscode/test-electron");
const { SCENARIOS, prepare, clean, executable, older } = require("./workspaces.js");
const { restricted } = require("./restricted.js");

const AT_ONCE = Number(process.env.AT_ONCE) || 3;
const wanted = process.argv.slice(2);
const names = wanted.length ? wanted : Object.keys(SCENARIOS).filter((name) => !SCENARIOS[name].only);

async function one(name, vscodeExecutablePath) {
  if (SCENARIOS[name].old && !older()) return { name, ok: true, skipped: "no TIFFINAI_OLD_EXE" };
  const p = prepare(name, SCENARIOS[name].old ? older() : executable());
  const result = path.join(p.base, "result.json");
  const started = Date.now();
  let failed = "";
  // Without CI's own variables: there nobody can have said yes to a rule's command, so none ever runs. Here someone did.
  if (p.outside) {
    const checks = await restricted(p, vscodeExecutablePath);
    clean(p);
    return { name, seconds: Math.round((Date.now() - started) / 1000), checks, ok: checks.length > 0 && checks.every((c) => c.ok) };
  }
  try {
    await runTests({
      vscodeExecutablePath,
      extensionDevelopmentPath: path.resolve(__dirname, ".."),
      extensionTestsPath: path.resolve(__dirname, "..", "out", "test", "integration.js"),
      launchArgs: [...(p.open ? [p.open] : []), `--user-data-dir=${p.profile}`, `--extensions-dir=${path.join(p.base, "x")}`, "--disable-extensions", "--skip-welcome", "--skip-release-notes", "--disable-gpu", "--disable-workspace-trust"],
      extensionTestsEnv: { TIFFINAI_SCENARIO: name, TIFFINAI_TEST_OUT: result, TIFFINAI_TEST_EXE: p.executable, HOME: p.home, USERPROFILE: p.home, ELECTRON_RUN_AS_NODE: undefined,
        CI: undefined, GITHUB_ACTIONS: undefined },
    });
  } catch (error) {
    failed = String(error.message ?? error);
  }
  const report = fs.existsSync(result) ? JSON.parse(fs.readFileSync(result, "utf8")) : { ok: false, error: `no result: ${failed}` };
  if (process.env.KEEP) console.log(`${name}: ${p.base}`);
  else clean(p);
  return { name, seconds: Math.round((Date.now() - started) / 1000), ...report, ok: report.ok === true && !failed };
}

(async () => {
  const vscode = await downloadAndUnzipVSCode({ version: process.env.VSCODE_VERSION || "stable" });
  const queue = [...names], results = [];
  await Promise.all(Array.from({ length: Math.min(AT_ONCE, queue.length) }, async () => {
    for (let name = queue.shift(); name; name = queue.shift()) results.push(await one(name, vscode));
  }));
  for (const r of results.sort((a, b) => names.indexOf(a.name) - names.indexOf(b.name))) {
    if (r.skipped) {
      console.log(`\nskipped ${r.name}: ${r.skipped}`);
      continue;
    }
    console.log(`\n${r.ok ? "ok  " : "FAIL"} ${r.name} (${r.seconds} s, VS Code ${r.vscode ?? "?"}, tiffinai ${r.engine ?? "?"})`);
    for (const c of r.checks ?? []) console.log(`  ${c.ok ? "ok  " : "FAIL"} ${c.name}${c.ms > 1500 ? ` (${(c.ms / 1000).toFixed(1)} s)` : ""}${c.ok ? "" : `\n       ${c.error}`}`);
    for (const [k, v] of Object.entries(r.measured ?? {})) console.log(`  ${k}: ${v}`);
    if (r.error) console.log(`  ${r.error}`);
  }
  if (process.env.TIFFINAI_RESULTS) fs.writeFileSync(process.env.TIFFINAI_RESULTS, JSON.stringify(results, null, 2));
  process.exit(results.every((r) => r.ok) ? 0 : 1);
})().catch((error) => { console.error(error); process.exit(1); });
