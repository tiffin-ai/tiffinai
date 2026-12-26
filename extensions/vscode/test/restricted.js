// Restricted Mode, watched from outside: VS Code trusts every folder while it runs extension tests, so this starts it as
// a person would, opens the Tiffin AI view through Chromium's debugging port, and looks at what is shown and at which
// processes were started.
const { execFileSync, spawn } = require("node:child_process");
const path = require("node:path");

const PORT = 9390;
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

/** Every process below ``pid``: its name and command line. */
function below(pid) {
  let all;
  if (process.platform === "win32") {
    const out = execFileSync("powershell", ["-NoProfile", "-Command", "Get-CimInstance Win32_Process | Select-Object ProcessId,ParentProcessId,CommandLine | ConvertTo-Json -Compress"], { encoding: "utf8", maxBuffer: 64_000_000 });
    all = JSON.parse(out).map((p) => ({ pid: p.ProcessId, parent: p.ParentProcessId, line: p.CommandLine ?? "" }));
  } else {
    all = execFileSync("ps", ["-eo", "pid=,ppid=,args="], { encoding: "utf8" }).split("\n").map((l) => /^\s*(\d+)\s+(\d+)\s+(.*)$/.exec(l)).filter(Boolean).map((m) => ({ pid: +m[1], parent: +m[2], line: m[3] }));
  }
  const found = [], look = [pid];
  while (look.length) {
    const parent = look.pop();
    for (const p of all.filter((x) => x.parent === parent && x.pid !== parent)) { found.push(p); look.push(p.pid); }
  }
  return found;
}

async function evaluate(expression) {
  const targets = await (await fetch(`http://127.0.0.1:${PORT}/json/list`)).json();
  const page = targets.find((t) => t.type === "page" && t.url.includes("workbench"));
  if (!page) return undefined;
  const ws = new WebSocket(page.webSocketDebuggerUrl);
  await new Promise((resolve, reject) => { ws.onopen = resolve; ws.onerror = reject; });
  const answer = await new Promise((resolve) => {
    ws.onmessage = (e) => resolve(JSON.parse(e.data));
    ws.send(JSON.stringify({ id: 1, method: "Runtime.evaluate", params: { expression, returnByValue: true } }));
  });
  ws.close();
  return answer.result?.result?.value;
}

async function until(get, ms) {
  for (const end = Date.now() + ms; Date.now() < end; await sleep(300)) {
    const value = await get().catch(() => undefined);
    if (value) return value;
  }
  return undefined;
}

async function restricted(p, vscode) {
  const checks = [];
  const env = { ...process.env, HOME: p.home, USERPROFILE: p.home };
  delete env.ELECTRON_RUN_AS_NODE;
  const child = spawn(vscode, [p.open, `--user-data-dir=${p.profile}`, `--extensions-dir=${path.join(p.base, "x")}`, `--extensionDevelopmentPath=${path.resolve(__dirname, "..")}`, "--disable-extensions", "--skip-welcome",
    "--skip-release-notes", "--disable-gpu", "--no-sandbox", `--remote-debugging-port=${PORT}`], { env, stdio: "ignore", detached: process.platform !== "win32" });
  try {
    const opened = await until(() => evaluate(`(() => { const a = [...document.querySelectorAll(".activitybar a.action-label")].find((x) => /Tiffin AI/.test(x.getAttribute("aria-label") || "")); if (a) a.click(); return !!a; })()`), 60_000);
    checks.push({ name: "the Tiffin AI view is there in Restricted Mode", ok: !!opened, ms: 0, error: "it was not found in the activity bar" });
    const text = await until(() => evaluate(`(() => { const t = document.querySelector(".sidebar")?.innerText || ""; return /trust/i.test(t) ? t : ""; })()`), 30_000);
    checks.push({ name: "it says that nothing is checked until the folder is trusted", ok: /nothing is checked until you trust this folder/.test(text ?? ""), ms: 0, error: `the sidebar says: ${text}` });
    await sleep(3_000);
    const started = below(child.pid).filter((x) => /tiffinai(\.exe)?["']?\s+(labs|check|init|--version)/i.test(x.line));
    checks.push({ name: "no tiffinai process was started", ok: started.length === 0, ms: 0, error: started.map((x) => x.line).join("\n") });
  } catch (error) {
    checks.push({ name: "Restricted Mode", ok: false, ms: 0, error: String(error) });
  } finally {
    if (process.platform === "win32") spawn("taskkill", ["/pid", String(child.pid), "/T", "/F"], { stdio: "ignore" });
    else { try { process.kill(-child.pid, "SIGKILL"); } catch { /* it ended already */ } }
    await sleep(1_500);
  }
  return checks;
}

module.exports = { restricted, below };
