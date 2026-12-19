// Small helpers without VS Code, so they can be tested on their own.

import { existsSync } from "node:fs";
import { delimiter, join, posix, win32 } from "node:path";

/** Text made safe to put in HTML: the webview shows agent output and rule text, never as markup. */
export function escapeHtml(text: string): string {
  return text.replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c] as string);
}

/** A random nonce for the webview's content security policy. */
export function nonce(random: () => number = Math.random): string {
  const chars = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789";
  return Array.from({ length: 32 }, () => chars[Math.floor(random() * chars.length)]).join("");
}

/** Where the tiffinai command is: the user's own setting if they gave one, else the first on the PATH. */
export function findExecutable(setting: string, env: NodeJS.ProcessEnv = process.env, platform: string = process.platform, exists: (p: string) => boolean = existsSync): string | undefined {
  if (setting.trim()) return exists(setting.trim()) ? setting.trim() : undefined;
  const names = platform === "win32" ? ["tiffinai.exe", "tiffinai.cmd", "tiffinai.bat"] : ["tiffinai"];
  for (const folder of (env.PATH ?? env.Path ?? "").split(delimiter)) {
    for (const name of names) {
      if (folder && exists(join(folder, name))) return join(folder, name);
    }
  }
  return undefined;
}

export interface Violation {
  rule_id: string;
  message: string;
  file: string;
  line: number | null;
  trial?: boolean;
  why?: string | null;
  owner?: string | null;
}

export interface Finding {
  line: number; // 0-based, for the editor
  message: string;
  rule: string;
  severity: "error" | "warning";
  detail: string;
}

/** What `check/file` found, as editor findings. A rule on trial is a warning: it blocks nothing. */
export function findings(violations: Violation[], file: string): Finding[] {
  const norm = (p: string) => p.replace(/\\/g, "/");
  return violations
    .filter((v) => norm(v.file) === norm(file))
    .map((v) => ({
      line: Math.max(0, (v.line ?? 1) - 1),
      message: `[${v.rule_id}] ${v.message}`,
      rule: v.rule_id,
      severity: v.trial ? "warning" : "error",
      detail: [v.why ? `Why: ${v.why}` : "", v.owner ? `Owner: ${v.owner}` : ""].filter(Boolean).join("\n"),
    }));
}

/** Only what the webview may ask for, with strings of a sane length. */
export type FromWebview =
  | { type: "send"; prompt: string }
  | { type: "stop" }
  | { type: "escalate" }
  | { type: "auto"; on: boolean };

export function readWebviewMessage(raw: unknown): FromWebview | undefined {
  if (!raw || typeof raw !== "object") return undefined;
  const m = raw as Record<string, unknown>;
  if (m.type === "send" && typeof m.prompt === "string" && m.prompt.trim() && m.prompt.length <= 50_000) return { type: "send", prompt: m.prompt };
  if (m.type === "stop" || m.type === "escalate") return { type: m.type };
  if (m.type === "auto" && typeof m.on === "boolean") return { type: "auto", on: m.on };
  return undefined;
}

/** Whether ``file`` is inside the project folder ``root``: not a sibling that shares its name's start
 * ("C:\\repo-old" is not in "C:\\repo"), and on Windows whatever the case of the drive letter. */
export function inside(root: string, file: string, platform: string = process.platform): boolean {
  const lib = platform === "win32" ? win32 : posix;
  const fold = (p: string) => (platform === "win32" ? p.toLowerCase() : p);
  const rel = lib.relative(fold(root), fold(file));
  return !!rel && !rel.startsWith("..") && !lib.isAbsolute(rel) && !rel.split(lib.sep).includes(".git");
}

/** Whether it is too soon to start the engine again after it stopped: once every ``gapMs`` at most, so an engine
 * that can't start is not started over and over. */
export function tooSoon(lastStart: number, now: number, gapMs = 10_000): boolean {
  return now - lastStart < gapMs;
}
