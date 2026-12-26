// What the tests of the engine and the projects share: clients that talk to test/fake-engine.js instead of tiffinai.

import { spawn } from "node:child_process";
import * as fs from "node:fs";
import * as os from "node:os";
import * as path from "node:path";
import { EngineClient } from "../src/engine/client";
import { Role } from "../src/workspace/project";

export const FAKE = path.join(process.cwd(), "test", "fake-engine.js");

export type Env = Record<string, string>;

/** Starts the fake engine where tiffinai would be started. It is a node script, so node runs it. */
export const fakeSpawn = (env: Env = {}) =>
  ((_exe: string, args: string[], options: object) => spawn(process.execPath, [FAKE, ...args], { ...options, env: { ...process.env, ...env } })) as unknown as typeof spawn;

export function fakeClient(env: Env = {}, cwd = process.cwd()) {
  const notes: [string, Record<string, unknown>][] = [], logs: string[] = [];
  const client = new EngineClient("tiffinai", cwd, (method, params) => notes.push([method, params]), (line) => logs.push(line), fakeSpawn(env));
  return { client, notes, logs };
}

/** What a Project needs, with the fake engine. ``env`` can be changed between starts. */
export function fakeDeps(env: Env = {}) {
  const made: { role: Role; client: EngineClient }[] = [], logs: string[] = [];
  const found: { path: string | undefined } = { path: process.execPath };
  return {
    env, made, logs, found,
    deps: {
      client: (cwd: string, role: Role, notify: (method: string, params: Record<string, unknown>) => void) => {
        if (!found.path) return undefined;
        const client = new EngineClient(found.path, cwd, notify, (line) => logs.push(line), fakeSpawn({ ...(role === "session" ? {} : { FAKE_IN_TURN: "1" }), ...env }));
        made.push({ role, client });
        return client;
      },
      executable: () => found.path,
      log: (line: string) => void logs.push(line),
    },
  };
}

/** Whether a process is still there. One that ended and was not collected yet (in a container without an init) is not. */
export function alive(pid: number | undefined): boolean {
  if (!pid) return false;
  try {
    process.kill(pid, 0);
    return process.platform !== "linux" || !/\) [ZX] /.test(fs.readFileSync(`/proc/${pid}/stat`, "utf8"));
  } catch {
    return false;
  }
}

export const sleep = (ms: number) => new Promise<void>((resolve) => setTimeout(resolve, ms));

export async function until<T>(what: string, look: () => T | undefined | false | "" | 0, ms = 10_000): Promise<T> {
  for (const end = Date.now() + ms; ; await sleep(10)) {
    const found = look();
    if (found) return found;
    if (Date.now() > end) throw new Error(`Waited ${ms} ms for ${what}.`);
  }
}

const folders: string[] = [];
process.on("exit", () => {
  for (const f of folders) {
    try {
      fs.rmSync(f, { recursive: true, force: true });
    } catch {
      // the system clears its temporary folder
    }
  }
});

/** A folder of its own, by the name that links in it would be resolved to. It goes when the tests are done. */
export function folder(name = "tiffinai test "): string {
  const made = fs.realpathSync.native(fs.mkdtempSync(path.join(os.tmpdir(), name)));
  folders.push(made);
  return made;
}

export function write(file: string, text: string): string {
  fs.mkdirSync(path.dirname(file), { recursive: true });
  fs.writeFileSync(file, text);
  return file;
}
