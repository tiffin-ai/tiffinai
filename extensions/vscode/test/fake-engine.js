// Stands in for the tiffinai command in the tests: answers like `tiffinai labs engine`, and can misbehave on purpose.
//   FAKE_PROTOCOL, FAKE_VERSION   what it says of itself
//   FAKE_START                    "noCommand", "noCommandAscii" and "traceback": ends at once, saying so. "garbage": greets with nonsense.
//                                 "hang": never greets. "slow": greets after a while.
//   FAKE_ANSWERS                  JSON: method -> its answer, or a file with that JSON, read again for each request
//   FAKE_IN_TURN                  "1": like tiffinai, it reads the next request when it has answered the one before
const fs = require("node:fs");
const { spawn } = require("node:child_process");
const { FAKE_PROTOCOL = "1.0", FAKE_VERSION = "9.9.9", FAKE_START = "", FAKE_ANSWERS = "{}", FAKE_IN_TURN } = process.env;
const answers = () => {
  for (;;) {
    try {
      return JSON.parse(FAKE_ANSWERS.startsWith("{") ? FAKE_ANSWERS : fs.readFileSync(FAKE_ANSWERS, "utf8"));
    } catch {
      // the test is writing it at this moment
    }
  }
};

const out = (text) => process.stdout.write(text);
const waiting = [];
let current;
const send = (m) => {
  out(JSON.stringify(m) + "\n");
  if (m.id === undefined || m.id !== current) return;
  current = undefined;
  next();
};
const answer = (id, result) => send({ jsonrpc: "2.0", id, result });
const later = (ms, run) => setTimeout(run, ms);

const METHODS = {
  initialize(id) {
    if (FAKE_START === "hang") return;
    if (FAKE_START === "garbage") return answer(id, { hello: "world" });
    const greet = () => answer(id, { protocolVersion: FAKE_PROTOCOL, engine: FAKE_VERSION, methods: ["project/info", "rules/list", ...Object.keys(answers())] });
    if (FAKE_START === "slow") later(400, greet);
    else greet();
  },
  "project/info"(id) {
    send({ jsonrpc: "2.0", method: "session/event", params: { text: "héllo" } });
    process.stderr.write("a note for people\n");
    out("not json\n");
    answer(id, { root: process.cwd(), initialized: true, git: true });
  },
  "rules/list": (id) => answer(id, { rules: [], broken: {} }),
  echo: (id, params) => answer(id, { ...params, pid: process.pid }),
  sleep: (id, { ms }) => later(ms, () => answer(id, { pid: process.pid })),
  slow() {}, // never answers
  die: () => process.exit(3),
  /** Says why on its way out, in the same breath. */
  complain() { process.stderr.write("out of memory\n", () => process.exit(4)); },
  /** Its answer and its end come together: the answer still counts. */
  lastWords(id) { process.stdout.write(JSON.stringify({ jsonrpc: "2.0", id, result: "done" }) + "\n", () => process.exit(0)); },
  /** Starts a command that goes on for a minute, says its process id, and waits for it. */
  command(id) {
    const child = spawn(process.execPath, ["-e", "setTimeout(() => {}, 60000)"], { stdio: "ignore" });
    send({ jsonrpc: "2.0", method: "session/event", params: { pid: child.pid } });
    child.on("exit", () => answer(id, null));
  },
  /** Doesn't hear that it should stop. */
  deaf(id) { setInterval(() => undefined, 1000); METHODS.shutdown = () => undefined; answer(id, { pid: process.pid }); },
  /** An answer in pieces that cut its characters in two. */
  pieces(id) {
    const bytes = Buffer.from(JSON.stringify({ jsonrpc: "2.0", id, result: "é€😀" }) + "\n");
    let i = 0;
    const next = () => { if (i < bytes.length) process.stdout.write(bytes.subarray(i, ++i), () => later(1, next)); };
    next();
  },
  /** Broken lines, answers to nobody and an answer that says nothing, before the right one. */
  noise(id) {
    out(`{"jsonrpc": "2.0", "id": ${id}, "resu\nnull\n[]\n42\n{}\n`);
    answer(id + 1000, "for nobody");
    answer("7", "for nobody");
    answer(id, "right");
  },
  nothing: (id) => send({ jsonrpc: "2.0", id }),
  oddError: (id) => send({ jsonrpc: "2.0", id, error: { message: 12 } }),
  shutdown(id) { answer(id, null); process.exit(0); },
};

if (FAKE_START.startsWith("noCommand")) { // framed as Typer does it, on Windows without the special characters
  const framed = `Usage: tiffinai labs [OPTIONS] COMMAND [ARGS]...\nTry 'tiffinai labs --help' for help.\n╭─ Error ${"─".repeat(68)}╮\n│ No such command 'engine'.${" ".repeat(50)}│\n╰${"─".repeat(76)}╯\n`;
  process.stderr.write(FAKE_START === "noCommand" ? framed : framed.replace(/[╭╮╰╯]/g, "+").replace(/│/g, "|").replace(/─/g, "-"), () => process.exit(2));
} else if (FAKE_START === "traceback") {
  const frames = Array.from({ length: 7 }, (_, i) => `  File "/usr/lib/python3/site-packages/a/long/enough/path/to/fill/the/message/module${i}.py", line ${i}\n`);
  process.stderr.write(`Traceback (most recent call last):\n${frames.join("")}ModuleNotFoundError: No module named 'yaml'\n`, () => process.exit(1));
} else {
  require("node:readline").createInterface({ input: process.stdin }).on("line", (line) => { waiting.push(JSON.parse(line)); next(); });
}

function next() {
  while (waiting.length && current === undefined) {
    const m = waiting.shift();
    if (FAKE_IN_TURN) current = m.id;
    const scripted = m.method !== "initialize" && m.method !== "shutdown" ? answers()[m.method] : undefined;
    if (scripted !== undefined) answer(m.id, scripted);
    else if (METHODS[m.method]) METHODS[m.method](m.id, m.params || {});
    else if (m.id !== undefined) send({ jsonrpc: "2.0", id: m.id, error: { code: -32601, message: `No method ${m.method}.` } });
  }
}
