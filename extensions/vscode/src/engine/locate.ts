// Finding the tiffinai command, without VS Code. It is taken from your own setting, your PATH, or the folders where
// uv, pip and pipx put commands: a VS Code that was already open when you installed it still has the old PATH. Never
// from the project: a repository must not choose what runs on your computer.

import { execFile } from "node:child_process";
import { accessSync, constants, readdirSync, statSync } from "node:fs";
import { homedir } from "node:os";
import { posix, win32 } from "node:path";
import { toolEnvironment } from "../shared/util";

/** The first version with `labs engine`, and the first with everything this extension can show. */
export const MIN_VERSION = "0.12.0";
export const FULL_VERSION = "0.15.0";

/** The package is `tiffinboxai`; the command it installs is `tiffinai`. For uv there is a package of that name too, which
 * brings the first: uv updates and removes a tool by the name it was installed with, and the documentation says
 * `uv tool upgrade tiffinai`. pip and pipx would not update what that package brings. */
export const INSTALL = {
  uv: "uv tool install tiffinai",
  pip: "pip install tiffinboxai",
  pipx: "pipx install tiffinboxai",
  upgradeUv: "uv tool upgrade tiffinai",
  upgradePip: "pip install --upgrade tiffinboxai",
} as const;

export type Lookup = { path: string; from: "setting" | "path" | "known folder" } | { path: undefined; problem: "missing" | "setting"; setting: string };

export interface World {
  env: NodeJS.ProcessEnv;
  platform: string;
  home: string;
  exists: (path: string) => boolean; // a file that can be run: a folder of that name is not the command
  folders: (path: string) => string[]; // the names in a folder; none if it can't be read
}

const real = (): World => ({
  env: process.env,
  platform: process.platform,
  home: homedir(),
  exists: (path) => {
    try {
      accessSync(path, constants.X_OK);
      return statSync(path).isFile();
    } catch {
      return false;
    }
  },
  folders: (path) => {
    try {
      return readdirSync(path);
    } catch {
      return [];
    }
  },
});

/** Where a command is on the PATH, or undefined. Relative PATH entries are skipped: they would depend on the project. */
export function onPath(name: string, world: World = real()): string | undefined {
  const lib = world.platform === "win32" ? win32 : posix;
  const file = world.platform === "win32" ? `${name}.exe` : name;
  for (const folder of (world.env.PATH ?? world.env.Path ?? "").split(lib.delimiter)) {
    const clean = folder.replace(/^"(.*)"$/, "$1");
    if (clean && lib.isAbsolute(clean) && world.exists(lib.join(clean, file))) return lib.join(clean, file);
  }
  return undefined;
}

const newestFirst = (a: string, b: string) => b.localeCompare(a, "en", { numeric: true }); // Python312 before Python39

/** The folders where uv, pip and pipx put commands. */
export function knownFolders(world: World): string[] {
  const lib = world.platform === "win32" ? win32 : posix;
  const { env, home } = world;
  const out = [env.UV_TOOL_BIN_DIR, env.XDG_BIN_HOME, env.PIPX_BIN_DIR, lib.join(home, ".local", "bin")];
  if (world.platform === "win32") {
    // pip --user, then pip of a Python from python.org that was installed without adding it to the PATH.
    for (const python of [env.APPDATA && lib.join(env.APPDATA, "Python"), env.LOCALAPPDATA && lib.join(env.LOCALAPPDATA, "Programs", "Python")]) {
      if (python) out.push(...world.folders(python).filter((n) => /^Python\d+/.test(n)).sort(newestFirst).map((n) => lib.join(python, n, "Scripts")));
    }
  }
  if (world.platform === "darwin") {
    const python = lib.join(home, "Library", "Python");
    out.push(...world.folders(python).sort(newestFirst).map((n) => lib.join(python, n, "bin")), "/opt/homebrew/bin", "/usr/local/bin");
  }
  return out.filter((p): p is string => !!p && lib.isAbsolute(p));
}

export function locate(setting: string, world: World = real()): Lookup {
  const lib = world.platform === "win32" ? win32 : posix;
  const own = setting.trim();
  if (own) return lib.isAbsolute(own) && world.exists(own) ? { path: own, from: "setting" } : { path: undefined, problem: "setting", setting: own };
  const found = onPath("tiffinai", world);
  if (found) return { path: found, from: "path" };
  const file = world.platform === "win32" ? "tiffinai.exe" : "tiffinai";
  const known = knownFolders(world).map((folder) => lib.join(folder, file)).find(world.exists);
  return known ? { path: known, from: "known folder" } : { path: undefined, problem: "missing", setting: "" };
}

/** What `tiffinai --version` says, or "" if it says nothing we can read. */
export function versionOf(executable: string, timeoutMs = 20_000): Promise<string> {
  return new Promise((resolve) => {
    try {
      execFile(executable, ["--version"], { timeout: timeoutMs, windowsHide: true, shell: false, env: toolEnvironment() }, (_error, stdout) => {
        resolve(/(\d+\.\d+\.\d+\S*)/.exec(String(stdout))?.[1] ?? "");
      });
    } catch {
      resolve(""); // a .cmd file on Windows, say: it can't run without a shell
    }
  });
}

/** Whether version ``a`` is older than ``b``. A version that can't be read is not called old. */
export function older(a: string, b: string): boolean {
  const parts = (v: string) => /^(\d+)\.(\d+)\.(\d+)/.exec(v)?.slice(1).map(Number);
  const x = parts(a), y = parts(b);
  if (!x || !y) return false;
  for (let i = 0; i < 3; i++) if (x[i] !== y[i]) return x[i] < y[i];
  return false;
}
