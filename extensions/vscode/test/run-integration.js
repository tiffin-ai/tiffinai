// Downloads a VS Code build for tests (once, into .vscode-test/) and runs test/integration.ts in it, with a profile of
// its own. Usage: node test/run-integration.js <workspace> <user-data-dir> <result.json>
const path = require("node:path");
const { runTests } = require("@vscode/test-electron");
const [workspace, userData, result] = process.argv.slice(2);
runTests({
  extensionDevelopmentPath: path.resolve(__dirname, ".."),
  extensionTestsPath: path.resolve(__dirname, "..", "out", "test", "integration.js"),
  launchArgs: [workspace, `--user-data-dir=${userData}`, "--disable-extensions", "--disable-workspace-trust", "--skip-welcome", "--skip-release-notes"],
  extensionTestsEnv: { TIFFINAI_TEST_OUT: result },
}).then(() => process.exit(0), (error) => { console.error(error); process.exit(1); });
