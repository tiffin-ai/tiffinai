import assert from "node:assert/strict";
import * as fs from "node:fs";
import * as path from "node:path";
import { test } from "node:test";
import { FULL_VERSION, INSTALL, knownFolders, locate, MIN_VERSION, older, onPath, versionOf, World } from "../src/engine/locate";
import { folder, write } from "./fakes";

/** A computer with these files and folders, and what its environment says. */
function computer(platform: string, env: Record<string, string>, files: string[], folders: Record<string, string[]> = {}): World {
  return { env, platform, home: platform === "win32" ? "C:\\Users\\Ana B" : "/home/ana", exists: (p) => files.includes(p), folders: (p) => folders[p] ?? [] };
}

test("the command is found on the PATH, on both kinds of systems", () => {
  assert.deepEqual(locate("", computer("linux", { PATH: "/usr/bin:/opt/my tools/bin" }, ["/opt/my tools/bin/tiffinai"])), { path: "/opt/my tools/bin/tiffinai", from: "path" });
  const windows = computer("win32", { Path: 'C:\\Windows;"C:\\Tools\\tiffin ai"' }, ["C:\\Tools\\tiffin ai\\tiffinai.exe"]);
  assert.deepEqual(locate("", windows), { path: "C:\\Tools\\tiffin ai\\tiffinai.exe", from: "path" });
  assert.equal(onPath("uv", windows), undefined);
  assert.equal(onPath("tiffinai", computer("linux", {}, [])), undefined);
});

test("a folder of the project on the PATH is never looked in", () => {
  const files = ["bin/tiffinai", "./tiffinai", "tiffinai", "/tiffinai", "node_modules/.bin/tiffinai"];
  assert.deepEqual(locate("", computer("linux", { PATH: "bin:.::./:node_modules/.bin" }, files)), { path: undefined, problem: "missing", setting: "" });
  assert.equal(onPath("tiffinai", computer("win32", { PATH: ".;;bin;..\\tools" }, ["tiffinai.exe", ".\\tiffinai.exe", "bin\\tiffinai.exe", "..\\tools\\tiffinai.exe"])), undefined);
});

test("your own setting comes first, and a wrong one is said, not passed over", () => {
  const world = computer("win32", { PATH: "C:\\bin" }, ["C:\\bin\\tiffinai.exe", "D:\\my tools\\tiffinai.exe", "tools\\tiffinai.exe"]);
  assert.deepEqual(locate(" D:\\my tools\\tiffinai.exe ", world), { path: "D:\\my tools\\tiffinai.exe", from: "setting" });
  assert.deepEqual(locate("D:\\gone\\tiffinai.exe", world), { path: undefined, problem: "setting", setting: "D:\\gone\\tiffinai.exe" });
  assert.deepEqual(locate("tools\\tiffinai.exe", world), { path: undefined, problem: "setting", setting: "tools\\tiffinai.exe" }, "a relative path would be the project's");
  assert.deepEqual(locate("tiffinai", computer("linux", { PATH: "/bin" }, ["/bin/tiffinai", "tiffinai"])), { path: undefined, problem: "setting", setting: "tiffinai" });
});

test("a command installed while VS Code was open is found where uv, pip and pipx put it", () => {
  assert.deepEqual(locate("", computer("linux", { PATH: "/usr/bin" }, ["/home/ana/.local/bin/tiffinai"])), { path: "/home/ana/.local/bin/tiffinai", from: "known folder" });
  assert.deepEqual(locate("", computer("linux", { PATH: "/usr/bin", UV_TOOL_BIN_DIR: "/data/uv" }, ["/data/uv/tiffinai", "/home/ana/.local/bin/tiffinai"])).path, "/data/uv/tiffinai");
  assert.equal(locate("", computer("linux", { UV_TOOL_BIN_DIR: "bin" }, ["bin/tiffinai"])).path, undefined);
  const env = { APPDATA: "C:\\Users\\Ana B\\AppData\\Roaming", LOCALAPPDATA: "C:\\Users\\Ana B\\AppData\\Local" };
  const pythons = { [`${env.APPDATA}\\Python`]: ["Python39", "Python312", "share"], [`${env.LOCALAPPDATA}\\Programs\\Python`]: ["Launcher", "Python313"] };
  const windows = computer("win32", env, [`${env.APPDATA}\\Python\\Python39\\Scripts\\tiffinai.exe`, `${env.APPDATA}\\Python\\Python312\\Scripts\\tiffinai.exe`], pythons);
  assert.equal(locate("", windows).path, `${env.APPDATA}\\Python\\Python312\\Scripts\\tiffinai.exe`, "3.12 is newer than 3.9");
  assert.deepEqual(knownFolders(windows), ["C:\\Users\\Ana B\\.local\\bin", `${env.APPDATA}\\Python\\Python312\\Scripts`, `${env.APPDATA}\\Python\\Python39\\Scripts`, `${env.LOCALAPPDATA}\\Programs\\Python\\Python313\\Scripts`]);
  const mac = { ...computer("darwin", {}, ["/opt/homebrew/bin/tiffinai"], { "/Users/ana/Library/Python": ["3.9", "3.12"] }), home: "/Users/ana" };
  assert.equal(locate("", mac).path, "/opt/homebrew/bin/tiffinai");
  assert.deepEqual(knownFolders(mac).slice(1, 3), ["/Users/ana/Library/Python/3.12/bin", "/Users/ana/Library/Python/3.9/bin"]);
});

test("a folder that is called tiffinai is not the command", (t) => {
  const root = folder(), saved = { ...process.env };
  t.after(() => { process.env.PATH = saved.PATH; fs.rmSync(root, { recursive: true, force: true }); });
  const name = process.platform === "win32" ? "tiffinai.exe" : "tiffinai";
  fs.mkdirSync(path.join(root, "one", name), { recursive: true });
  const real = write(path.join(root, "two", name), "");
  process.env.PATH = [path.join(root, "one"), path.join(root, "two")].join(path.delimiter);
  assert.equal(onPath("tiffinai"), process.platform === "win32" ? real : undefined, "nor is a file that can't be run");
  fs.chmodSync(real, 0o755);
  assert.equal(onPath("tiffinai"), real);
  assert.equal(locate(path.join(root, "one", name)).path, undefined);
});

test("versions are compared as numbers", () => {
  assert.equal(older("0.9.0", "0.12.0"), true);
  assert.equal(older("0.12.0", MIN_VERSION), false);
  assert.equal(older("0.14.3", FULL_VERSION), true);
  assert.equal(older("0.15.0rc1", FULL_VERSION), false);
  assert.equal(older("1.0.0", "0.99.99"), false);
  assert.equal(older("", FULL_VERSION), false, "a version nobody can read is not called old");
  assert.equal(older("9.9", "10.0.0"), false);
});

test("the version is what the command says, or nothing", async () => {
  assert.equal(await versionOf(process.execPath), process.versions.node); // any command that knows --version will do
  assert.equal(await versionOf(path.join(folder(), "tiffinai")), "");
});

test("uv installs and updates it under the name the documentation uses, the others under the package's", () => {
  assert.deepEqual([INSTALL.uv, INSTALL.upgradeUv], ["uv tool install tiffinai", "uv tool upgrade tiffinai"]);
  for (const command of [INSTALL.pip, INSTALL.pipx, INSTALL.upgradePip]) assert.match(command, /\btiffinboxai$/);
});
