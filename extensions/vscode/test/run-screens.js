// Screenshots of the extension at work in VS Code's dark, light and high-contrast themes, and an accessibility check
// (axe-core, WCAG 2.2 A and AA) of every page it shows, run inside the real webviews. Usage:
//   npm run screens -- <output folder> [theme...]
// Each theme has its own window, profile, project and home folder (test/workspaces.js); they run side by side.
// TIFFINAI_EXE and VSCODE_VERSION as for test/run-integration.js.
const fs = require("node:fs");
const path = require("node:path");
const { downloadAndUnzipVSCode, runTests } = require("@vscode/test-electron");
const { prepare, clean, executable } = require("./workspaces.js");

const THEMES = { "dark": "Default Dark Modern", "light": "Default Light Modern", "high-contrast": "Default High Contrast", "high-contrast-light": "Default High Contrast Light" };
const [out, ...wanted] = process.argv.slice(2);
if (!out) {
  console.error("Usage: npm run screens -- <output folder> [theme...]");
  process.exit(2);
}
const keys = wanted.length ? wanted : Object.keys(THEMES);
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
fs.mkdirSync(out, { recursive: true });

async function connect(target) {
  const ws = new WebSocket(target.webSocketDebuggerUrl);
  await new Promise((resolve, reject) => { ws.onopen = resolve; ws.onerror = () => reject(new Error(`no connection to ${target.type}`)); });
  let id = 0;
  const pending = new Map();
  ws.onmessage = (event) => {
    const message = JSON.parse(event.data);
    if (message.id && pending.has(message.id)) { pending.get(message.id)(message); pending.delete(message.id); }
  };
  // A page in the background may never answer: then the others are still looked at.
  const send = (method, params = {}) => new Promise((resolve, reject) => {
    const n = ++id;
    const timer = setTimeout(() => { pending.delete(n); reject(new Error(`${method} got no answer in 15 s`)); }, 15_000);
    pending.set(n, (message) => { clearTimeout(timer); resolve(message); });
    ws.send(JSON.stringify({ id: n, method, params }));
  });
  return { send, close: () => ws.close() };
}

const AXE = fs.readFileSync(require.resolve("axe-core/axe.min.js"), "utf8");
const CHECK = `(async () => {
  const page = document.querySelector("main#app, main#session, #log");
  if (!page || !document.body.offsetWidth) return null;
  const r = await axe.run(document, { runOnly: { type: "tag", values: ["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa"] } });
  const wide = document.documentElement.scrollWidth - document.documentElement.clientWidth;
  return JSON.stringify({ page: document.title, overflow: wide > 1 ? wide : 0,
    violations: r.violations.map(v => ({ id: v.id, impact: v.impact, help: v.help, nodes: v.nodes.length, targets: v.nodes.slice(0, 5).map(n => n.target.join(" ") + ": " + (n.any[0] ? n.any[0].message : n.failureSummary)) })),
    passes: r.passes.length, incomplete: r.incomplete.map(v => ({ id: v.id, targets: v.nodes.slice(0, 5).map(n => n.target.join(" ")) })) });
})()`;

/** Our pages in one debugging target. A webview's page is a frame inside VS Code's own frame: look in each of them, in
 * a script world of its own, so that the page is checked as it ships. */
async function pagesIn(target) {
  const client = await connect(target);
  const found = [];
  try {
    const frames = [];
    const walk = (node) => { frames.push(node.frame); (node.childFrames || []).forEach(walk); };
    const tree = await client.send("Page.getFrameTree");
    if (tree.result) walk(tree.result.frameTree);
    for (const frame of frames) {
      const world = await client.send("Page.createIsolatedWorld", { frameId: frame.id, worldName: "axe-check" });
      const contextId = world.result && world.result.executionContextId;
      if (!contextId) continue;
      await client.send("Runtime.evaluate", { expression: AXE, contextId });
      const answer = await client.send("Runtime.evaluate", { contextId, awaitPromise: true, returnByValue: true, expression: CHECK });
      const value = answer.result && answer.result.result && answer.result.result.value;
      if (value) found.push(JSON.parse(value));
    }
  } finally {
    client.close();
  }
  return found;
}

async function theme(key, vscodeExecutablePath, port) {
  const p = prepare("pictures", executable());
  const signals = path.join(p.base, "signals"), folder = path.join(out, key);
  fs.mkdirSync(signals);
  fs.mkdirSync(folder, { recursive: true });
  const settings = path.join(p.profile, "User", "settings.json");
  fs.writeFileSync(settings, JSON.stringify({ ...JSON.parse(fs.readFileSync(settings, "utf8")), "workbench.colorTheme": THEMES[key], "window.autoDetectColorScheme": false, "window.autoDetectHighContrast": false }));
  const results = {};
  let over = false;
  const run = runTests({
    vscodeExecutablePath,
    extensionDevelopmentPath: path.resolve(__dirname, ".."),
    extensionTestsPath: path.resolve(__dirname, "..", "out", "test", "screens.js"),
    launchArgs: [p.open, `--user-data-dir=${p.profile}`, `--extensions-dir=${path.join(p.base, "x")}`, "--disable-extensions", "--disable-workspace-trust", "--skip-welcome", "--skip-release-notes", `--remote-debugging-port=${port}`],
    extensionTestsEnv: { TIFFINAI_SIGNALS: signals, HOME: p.home, USERPROFILE: p.home },
  }).finally(() => { over = true; });
  const watch = (async () => {
    while (!over) {
      const ready = fs.readdirSync(signals).filter((f) => f.startsWith("ready-")).find((f) => !fs.existsSync(path.join(signals, f.replace("ready-", "shot-"))));
      if (!ready) { await sleep(100); continue; }
      const scene = ready.replace("ready-", "");
      try {
        const targets = await (await fetch(`http://127.0.0.1:${port}/json/list`)).json();
        const main = await connect(targets.find((t) => t.type === "page" && t.url.includes("workbench")));
        await main.send("Emulation.setDeviceMetricsOverride", { width: 1440, height: 900, deviceScaleFactor: 1, mobile: false });
        await sleep(500);
        const shot = await main.send("Page.captureScreenshot", { format: "png" });
        fs.writeFileSync(path.join(folder, `${scene}.png`), Buffer.from(shot.result.data, "base64"));
        main.close();
        results[scene] = [];
        for (const t of targets.filter((t) => t.url.startsWith("vscode-webview://") && t.type !== "service_worker")) {
          results[scene].push(...(await pagesIn(t).catch((error) => [{ page: `${scene}: ${t.title || t.type}`, error: String(error.message ?? error) }])));
        }
      } catch (error) {
        results[scene] = [{ page: scene, error: String(error.message ?? error) }];
      }
      fs.writeFileSync(path.join(signals, `shot-${scene}`), "");
    }
  })();
  let failed = "";
  await run.catch((error) => { failed = String(error.message ?? error); });
  await watch;
  const trouble = path.join(signals, "error.txt");
  if (fs.existsSync(trouble)) failed = fs.readFileSync(trouble, "utf8");
  if (process.env.KEEP) console.log(`${key}: ${p.base}`);
  else clean(p);
  return { theme: key, failed, results };
}

(async () => {
  const vscode = await downloadAndUnzipVSCode({ version: process.env.VSCODE_VERSION || "stable" });
  const queue = keys.map((key, i) => [key, 9333 + i]), all = [];
  await Promise.all([0, 1].map(async () => {
    for (let next = queue.shift(); next; next = queue.shift()) all.push(await theme(next[0], vscode, next[1]));
  }));
  let bad = 0;
  for (const { theme: key, failed, results } of all) {
    const pages = new Map(); // each page once, with everything found on it in any scene
    for (const page of Object.values(results).flat()) {
      const old = pages.get(page.page);
      if (!old || (page.violations?.length ?? 1) >= (old.violations?.length ?? 1)) pages.set(page.page, page);
    }
    const list = [...pages.values()];
    fs.writeFileSync(path.join(out, `axe-${key}.json`), JSON.stringify(list, null, 2) + "\n");
    console.log(`\n${key}: ${Object.keys(results).length} screenshots, ${list.length} pages checked${failed ? `, FAILED: ${failed.split("\n")[0]}` : ""}`);
    if (failed || !list.length) bad++;
    for (const page of list) {
      if (page.error || page.violations.length || page.overflow) bad++;
      console.log(`  ${page.error ? `ERROR ${page.error}` : `${page.violations.length} violations, ${page.passes} rules passed, ${page.incomplete.length} undecided${page.overflow ? `, ${page.overflow}px too wide` : ""}`}  ${page.page}`);
      for (const v of page.violations ?? []) console.log(`      ${v.id} (${v.impact}) x${v.nodes}: ${v.targets.join(" | ").slice(0, 400)}`);
    }
  }
  process.exit(bad ? 1 : 0);
})().catch((error) => { console.error(error); process.exit(1); });
