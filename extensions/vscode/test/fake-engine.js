// Answers like `tiffinai labs engine`, for the client's tests. FAKE_PROTOCOL sets the version it claims.
const readline = require("node:readline");
const send = (m) => process.stdout.write(JSON.stringify(m) + "\n");
readline.createInterface({ input: process.stdin }).on("line", (line) => {
  const m = JSON.parse(line);
  if (m.method === "initialize") send({ jsonrpc: "2.0", id: m.id, result: { protocolVersion: process.env.FAKE_PROTOCOL || "1.0", engine: "9.9.9", methods: ["project/info"] } });
  else if (m.method === "project/info") {
    send({ jsonrpc: "2.0", method: "session/event", params: { text: "héllo" } });
    process.stderr.write("a note for people\n");
    process.stdout.write("not json\n");
    send({ jsonrpc: "2.0", id: m.id, result: { root: process.cwd() } });
  } else if (m.method === "die") process.exit(3);
  else if (m.method === "slow") { /* never answers */ }
  else if (m.method === "shutdown") { send({ jsonrpc: "2.0", id: m.id, result: null }); process.exit(0); }
  else if (m.id !== undefined) send({ jsonrpc: "2.0", id: m.id, error: { code: -32601, message: `No method ${m.method}.` } });
});
