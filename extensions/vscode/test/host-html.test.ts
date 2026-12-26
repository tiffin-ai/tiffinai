import assert from "node:assert/strict";
import { test } from "node:test";
import { toolEnvironment } from "../src/shared/util";
import { panelHtml, readMessage } from "../src/webview/html";

const SOURCE = "https://*.vscode-cdn.net";
const html = (title: string, script = "page") => panelHtml(SOURCE, { title, script }, (name) => `${SOURCE}/media/${name}`);

test("a page loads nothing from elsewhere and runs only its own scripts", () => {
  const page = html("Project Health");
  const csp = /http-equiv="Content-Security-Policy" content="([^"]+)"/.exec(page)![1];
  const rules = Object.fromEntries(csp.split(";").filter((r) => r.trim()).map((r) => { const [name, ...values] = r.trim().split(/\s+/); return [name, values.join(" ")]; }));
  const nonce = /nonce="([0-9a-f]{32})"/.exec(page)![1];
  assert.deepEqual(rules, { "default-src": "'none'", "style-src": SOURCE, "script-src": `'nonce-${nonce}'`, "img-src": SOURCE, "base-uri": "'none'", "form-action": "'none'" });
  const scripts = page.split("\n").filter((line) => line.toLowerCase().includes("<script")).join("\n");
  assert.equal(scripts, ["ui", "page"].map((name) => `<script nonce="${nonce}" src="${SOURCE}/media/${name}.js"></script>`).join("\n").concat("</body></html>"));
  assert.doesNotMatch(page, /\son\w+=|style=|javascript:/i);
  assert.notEqual(/nonce="(\w+)"/.exec(html("Project Health"))![1], nonce, "each page has its own nonce");
});

test("a page has a language, a title and a place for what is announced", () => {
  const page = html("Insights", "builder");
  assert.match(page, /^<!DOCTYPE html>\n<html lang="en">/);
  assert.match(page, /<title>Insights<\/title>/);
  assert.match(page, /<main id="app" data-page="builder">/);
  assert.match(page, /id="live"[^>]*role="status"[^>]*aria-live="polite"/);
  assert.match(page, /media\/builder\.js"/);
});

test("a rule's name in the title is text, not markup", () => {
  const page = html(`</title><script>alert("x")</script>`);
  assert.ok(page.includes("<title>&lt;/title&gt;&lt;script&gt;alert(&quot;x&quot;)&lt;/script&gt;</title>"));
  assert.equal(page.match(/<script/g)!.length, 2);
});

test("only messages with a type and of a sane size are read", () => {
  assert.deepEqual(readMessage({ type: "action", id: "retry" }), { type: "action", id: "retry" });
  const round: Record<string, unknown> = { type: "action" };
  round.self = round;
  const odd = [undefined, null, "ready", 7, [], [{ type: "ready" }], {}, { type: 1 }, { type: "x".repeat(41) }, { type: "save", text: "x".repeat(1_000_001) }, round, { type: "x", n: 1n }];
  for (const [i, raw] of odd.entries()) assert.equal(readMessage(raw), undefined, `message ${i}`);
});

test("tiffinai starts without git's own variables, and on Windows without programs of the project", () => {
  const env = { PATH: "x", GIT_DIR: "/other/.git", GIT_INDEX_FILE: ".git/next-index-1.lock", GIT_PREFIX: "", GIT_AUTHOR_NAME: "Ana" };
  assert.deepEqual(toolEnvironment(env, "linux"), { PATH: "x", GIT_AUTHOR_NAME: "Ana" });
  assert.equal(toolEnvironment(env, "win32").NoDefaultCurrentDirectoryInExePath, "tiffinai");
  assert.equal(toolEnvironment({ NODEFAULTCURRENTDIRECTORYINEXEPATH: "1" }, "win32").NoDefaultCurrentDirectoryInExePath, undefined); // yours stays
});
