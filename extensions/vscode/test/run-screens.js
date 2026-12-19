// Screenshots of the extension in VS Code's dark, light and high-contrast themes, and an accessibility check of its
// session view (axe-core, run inside the real webview). Usage:
//   node test/run-screens.js <workspace> <user-data-dir> <output folder>
// Needs a VS Code test build (downloaded once into .vscode-test/) and the tiffinai engine on the PATH or in settings.
const fs = require("node:fs");
const path = require("node:path");
const { runTests } = require("@vscode/test-electron");

const [workspace, userData, out] = process.argv.slice(2);
const PORT = 9333;
const signals = path.join(out, "signals");
fs.mkdirSync(signals, { recursive: true });
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

async function cdp(target) {
  const ws = new WebSocket(target.webSocketDebuggerUrl);
  await new Promise((resolve, reject) => { ws.onopen = resolve; ws.onerror = reject; });
  let id = 0;
  const pending = new Map();
  ws.onmessage = (event) => {
    const message = JSON.parse(event.data);
    if (message.id && pending.has(message.id)) { pending.get(message.id)(message); pending.delete(message.id); }
  };
  const send = (method, params = {}) => new Promise((resolve) => { const n = ++id; pending.set(n, resolve); ws.send(JSON.stringify({ id: n, method, params })); });
  return { send, close: () => ws.close() };
}

async function targets() {
  return (await fetch(`http://127.0.0.1:${PORT}/json/list`)).json();
}

async function axeIn(target) {
  // A webview's page sits in a frame inside VS Code's own webview frame: run axe in each frame of the target, in a
  // world of its own, and keep the one that holds the session view.
  const client = await cdp(target);
  const axe = fs.readFileSync(require.resolve("axe-core/axe.min.js"), "utf8");
  const frames = [];
  const walk = (node) => { frames.push(node.frame); (node.childFrames || []).forEach(walk); };
  const tree = await client.send("Page.getFrameTree");
  if (tree.result) walk(tree.result.frameTree);
  let result = null;
  for (const frame of frames) {
    const world = await client.send("Page.createIsolatedWorld", { frameId: frame.id, worldName: "axe-check" });
    const contextId = world.result && world.result.executionContextId;
    if (!contextId) continue;
    await client.send("Runtime.evaluate", { expression: axe, contextId });
    const found = await client.send("Runtime.evaluate", {
      contextId, awaitPromise: true, returnByValue: true,
      expression: `(async () => {
        if (!document.getElementById("prompt")) return null;
        const r = await axe.run(document, { runOnly: { type: "tag", values: ["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa"] } });
        return JSON.stringify({ violations: r.violations.map(v => ({ id: v.id, impact: v.impact, help: v.help, nodes: v.nodes.length,
          targets: v.nodes.slice(0, 3).map(n => n.target.join(" ")) })), passes: r.passes.map(v => v.id), incomplete: r.incomplete.map(v => v.id) });
      })()`,
    });
    const value = found.result && found.result.result && found.result.result.value;
    if (value) result = JSON.parse(value);
  }
  client.close();
  return result;
}

async function shoot(key) {
  const all = await targets();
  const page = all.find((t) => t.type === "page" && t.url.includes("workbench"));
  const client = await cdp(page);
  const shot = await client.send("Page.captureScreenshot", { format: "png" });
  fs.writeFileSync(path.join(out, `vscode-${key}.png`), Buffer.from(shot.result.data, "base64"));
  client.close();
  let checked = null;
  for (const t of all.filter((t) => t.url.startsWith("vscode-webview://") || t.type === "iframe")) {
    try {
      checked = (await axeIn(t)) ?? checked;
    } catch (error) {
      console.error(`axe in ${t.type}: ${error.message}`);
    }
  }
  fs.writeFileSync(path.join(out, `axe-${key}.json`), JSON.stringify(checked, null, 2));
}

async function watch() {
  for (const key of ["high-contrast", "dark", "light"]) {
    for (let i = 0; i < 900 && !fs.existsSync(path.join(signals, `ready-${key}`)); i++) await sleep(200);
    await shoot(key);
    fs.writeFileSync(path.join(signals, `shot-${key}`), "");
    console.log(`captured ${key}`);
  }
}

const done = runTests({
  extensionDevelopmentPath: path.resolve(__dirname, ".."),
  extensionTestsPath: path.resolve(__dirname, "..", "out", "test", "screens.js"),
  launchArgs: [workspace, `--user-data-dir=${userData}`, "--disable-extensions", "--disable-workspace-trust", "--skip-welcome",
    "--skip-release-notes", `--remote-debugging-port=${PORT}`],
  extensionTestsEnv: { TIFFINAI_SIGNALS: signals },
});
Promise.all([done, watch()]).then(() => process.exit(0), (error) => { console.error(error); process.exit(1); });
