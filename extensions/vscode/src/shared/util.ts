// Small helpers without VS Code, so they can be tested on their own.

import { randomBytes } from "node:crypto";
import { posix, win32 } from "node:path";

/** Text made safe to put in HTML: the webviews show agent output and rule text, never as markup. */
export function escapeHtml(text: string): string {
  return text.replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c] as string);
}

/** A random nonce for a webview's content security policy. */
export function nonce(): string {
  return randomBytes(16).toString("hex");
}

/** Whether ``file`` is inside the project folder ``root``: not a sibling that shares its name's start
 * ("C:\\repo-old" is not in "C:\\repo"), and on Windows whatever the case of the drive letter. */
export function inside(root: string, file: string, platform: string = process.platform): boolean {
  const lib = platform === "win32" ? win32 : posix;
  const fold = (p: string) => (platform === "win32" ? p.toLowerCase() : p);
  const rel = lib.relative(fold(root), fold(file));
  return !!rel && !/^\.\.([\\/]|$)/.test(rel) && !lib.isAbsolute(rel) && !rel.split(lib.sep).includes(".git");
}

/** ``file`` as the engine names it: from the project's root, with /. "" if it is not inside. */
export function relative(root: string, file: string, platform: string = process.platform): string {
  if (!inside(root, file, platform)) return "";
  const lib = platform === "win32" ? win32 : posix;
  const rel = lib.relative(root, file);
  return platform === "win32" ? rel.replace(/\\/g, "/") : rel; // elsewhere a name can have a backslash in it
}

/** A path from the engine or a webview as a file in the project, or undefined if it would leave it. */
export function within(root: string, rel: string, platform: string = process.platform): string | undefined {
  const lib = platform === "win32" ? win32 : posix;
  if (!rel || /[\0]/.test(rel)) return undefined;
  const file = lib.resolve(root, rel);
  return inside(root, file, platform) ? file : undefined;
}

/** The environment for tiffinai. On Windows a program is looked for in the current folder before the PATH, and that folder
 * is a project: with this variable a git.exe in it is not taken for Git (tiffinai 0.15 sees to that itself; the value
 * tells it that we set it). Git's own variables are left out: VS Code has them when `git commit` opened it as an
 * editor, and they would point every project at that one repository. */
export function toolEnvironment(env: NodeJS.ProcessEnv = process.env, platform: string = process.platform): NodeJS.ProcessEnv {
  const out = { ...env };
  for (const name of ["GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_PREFIX", "GIT_COMMON_DIR", "GIT_OBJECT_DIRECTORY"]) delete out[name];
  if (platform === "win32" && !Object.keys(out).some((k) => k.toLowerCase() === "nodefaultcurrentdirectoryinexepath")) out.NoDefaultCurrentDirectoryInExePath = "tiffinai";
  return out;
}

/** "1 rule", "2 rules". */
export function count(n: number, one: string, many = `${one}s`): string {
  return `${n.toLocaleString("en-US")} ${n === 1 ? one : many}`;
}

/** How long ago, in words short enough for the sidebar. */
export function ago(then: number, now: number): string {
  const s = Math.max(0, Math.round((now - then) / 1000));
  if (s < 5) return "just now";
  if (s < 60) return `${s} seconds ago`;
  const m = Math.round(s / 60);
  if (m < 60) return `${count(m, "minute")} ago`;
  const h = Math.round(m / 60);
  return h < 24 ? `${count(h, "hour")} ago` : `${count(Math.round(h / 24), "day")} ago`;
}

/** One line of at most ``max`` characters. */
export function short(text: string, max: number): string {
  const line = text.replace(/\s+/g, " ").trim();
  return line.length <= max ? line : `${line.slice(0, max - 1).trimEnd()}…`;
}

/** Only what the agent session's webview may ask for, with strings of a sane length. */
export type FromSession =
  | { type: "ready" }
  | { type: "send"; prompt: string; override: boolean }
  | { type: "stop" }
  | { type: "escalate"; override: boolean }
  | { type: "new" }
  | { type: "terminal" }
  | { type: "copy"; text: string }
  | { type: "auto"; on: boolean };

export function readSessionMessage(raw: unknown): FromSession | undefined {
  if (!raw || typeof raw !== "object") return undefined;
  const m = raw as Record<string, unknown>;
  if (m.type === "send" && typeof m.prompt === "string" && m.prompt.trim() && m.prompt.length <= 50_000) return { type: "send", prompt: m.prompt, override: m.override === true };
  if (m.type === "copy" && typeof m.text === "string" && m.text.length <= 1_000_000) return { type: "copy", text: m.text };
  if (m.type === "escalate") return { type: "escalate", override: m.override === true };
  if (m.type === "stop" || m.type === "new" || m.type === "terminal" || m.type === "ready") return { type: m.type };
  if (m.type === "auto" && typeof m.on === "boolean") return { type: "auto", on: m.on };
  return undefined;
}
