// Projects for the tests that run inside VS Code: each scenario gets a folder of its own with everything it needs
// (git repositories, a VS Code profile, a home folder), so nothing of yours is read or written.
const { execFileSync } = require("node:child_process");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");

const write = (root, files) => {
  for (const [rel, text] of Object.entries(files)) {
    const file = path.join(root, rel);
    fs.mkdirSync(path.dirname(file), { recursive: true });
    fs.writeFileSync(file, text);
  }
};

function git(root, ...args) {
  const none = process.platform === "win32" ? "nul" : "/dev/null";
  execFileSync("git", args, {
    cwd: root, stdio: "ignore",
    env: { ...process.env, GIT_CONFIG_GLOBAL: none, GIT_CONFIG_NOSYSTEM: "1", GIT_AUTHOR_NAME: "t", GIT_AUTHOR_EMAIL: "t@example.invalid", GIT_COMMITTER_NAME: "t", GIT_COMMITTER_EMAIL: "t@example.invalid" },
  });
}

const rule = (id, settings, body) => `---\nid: ${id}\n${settings}\n---\n${body}\n`;

const CLOCK = rule("use-clock", `description: Use clock.now() for timestamps, not datetime.now()
paths: ["app/**/*.py"]
why: Tests freeze the clock; datetime.now() makes them flaky.
owner: "@ana"
enforce:
  kind: grep
  pattern: '(?<![\\w.])datetime\\.now\\('
  message: Use clock.now() from app/clock.py.
  fix: {find: "datetime.now(", replace: "clock.now("}`, "Call `clock.now()` for every timestamp in app code.");
const PRINT = rule("no-print", `description: Use the logger, not print()
paths: ["app/**/*.py"]
why: print() output never reaches the logs in production.
enforce:
  kind: grep
  pattern: '^\\s*print\\('
  message: Use the logger, not print().
  mode: trial  # some scripts print on purpose`, "Get a logger with `logging.getLogger(__name__)`.");
const MIGRATION = rule("model-needs-migration", `description: A model change comes with its migration
paths: ["app/models/**"]
why: A model change without a migration breaks the next deploy.
enforce:
  kind: change
  require: ["app/migrations/**"]
  message: Changed a model? Add a migration in app/migrations/.`, "Add the migration in the same change as the model.");
const LINT = (marker) => rule("lint-passes", `description: The linter passes
paths: ["app/**/*.py"]
why: The build fails otherwise.
enforce:
  kind: lint
  cmd: node -e "require('fs').writeFileSync('${marker}', 'ran')"
  message: Fix what the linter reports.`, "Run the linter.");
const STYLE = rule("small-functions", `description: Keep functions small
paths: ["app/billing/**"]
why: Small functions are easier to change safely.`, "Prefer functions under 40 lines.");

const CODE = {
  "app/clock.py": "from datetime import datetime\n\n\ndef now():\n    return datetime.now()\n",
  "app/billing/refunds.py": "from datetime import datetime\n\n\ndef issue(refund):\n    refund.done = True\n",
  "app/billing/invoices.py": "from datetime import datetime\n\n\ndef stamp(invoice):\n    invoice.sent_at = datetime.now()  # written before the rule\n",
  "app/models/user.py": "class User:\n    name: str\n",
  "app/migrations/0001_users.py": "# creates the users table\n",
  "README.md": "# Shop\n",
};

/** A git repository with a commit. */
function repository(root, files) {
  fs.mkdirSync(root, { recursive: true });
  write(root, { ".gitattributes": "* -text\n", ...files });
  git(root, "init", "-q", "-b", "main");
  git(root, "add", "-A");
  git(root, "commit", "-q", "-m", "A small shop");
  return root;
}

const RULES = { ".context/rules/use-clock.md": CLOCK, ".context/rules/no-print.md": PRINT, ".context/rules/model-needs-migration.md": MIGRATION, ".context/rules/small-functions.md": STYLE };

/** What each scenario opens. ``make`` builds it in ``base`` and returns what to open and the settings of the profile. */
const SCENARIOS = {
  // Everyday work, in a folder with spaces in its name.
  project: { make: (base) => ({ open: repository(path.join(base, "my shop"), { ...CODE, ...RULES }) }) },
  // The same with a rule that runs a command, for the screenshots.
  pictures: { only: "screens", make: (base) => ({ open: repository(path.join(base, "shop"), { ...CODE, ...RULES, ".context/rules/lint.md": LINT("ran.txt").replace(/cmd: .*/, "cmd: ruff check --output-format concise {files}") }) }) },
  // A rule that runs a command, one that is broken, and an instruction file.
  mixed: {
    make: (base) => ({ open: repository(path.join(base, "mixed"), { ...CODE, ...RULES, ".context/rules/lint.md": LINT("ran.txt"), ".context/rules/broken.md": "---\nid: broken\nenforce: {kind: grep}\n---\nNo pattern.\n", "CLAUDE.md": "# Shop\n\n- Never use `eval()` in app code.\n- Keep functions small.\n" }) }),
  },
  // Two repositories, and a folder inside the first one's checkout.
  multi: {
    make: (base) => {
      const a = repository(path.join(base, "Shop A"), { ...CODE, ...RULES });
      const b = repository(path.join(base, "shop-b"), { "app/a.py": "x = 0\n", ".context/rules/no-todo.md": rule("no-todo", "paths: ['app/**']\nwhy: Track work in issues.\nenforce: {kind: grep, pattern: 'TODO', message: 'Open an issue instead.'}", "No TODOs.") });
      const file = path.join(base, "both.code-workspace");
      fs.writeFileSync(file, JSON.stringify({ folders: [{ path: a }, { path: b }, { path: path.join(a, "app", "billing") }] }));
      return { open: file };
    },
  },
  // Not set up yet.
  fresh: { make: (base) => ({ open: repository(path.join(base, "fresh"), { ...CODE, "CLAUDE.md": "# Shop\n\n- Never use `eval()` in app code.\n" }) }) },
  // No folder at all.
  nofolder: { make: () => ({ open: undefined }) },
  // No tiffinai command until a setting names one.
  nocli: { make: (base) => ({ open: repository(path.join(base, "nocli"), { ...CODE, ...RULES }), settings: { "tiffinai.executable": path.join(base, "nothing-here", "tiffinai.exe") } }) },
  // A tiffinai from before the extension's newer pages (TIFFINAI_OLD_EXE; skipped without one).
  older: { old: true, make: (base) => ({ open: repository(path.join(base, "older"), { ...CODE, ...RULES, ".context/rules/lint.md": LINT("ran.txt") }) }) },
  // Restricted Mode. VS Code trusts everything while it runs extension tests, so this one is watched from outside.
  untrusted: { outside: true, make: (base) => ({ open: repository(path.join(base, "untrusted"), { ...CODE, ...RULES }) }) },
};

/** Build one scenario in a new temporary folder. */
function prepare(name, executable) {
  const base = fs.realpathSync.native(fs.mkdtempSync(path.join(os.tmpdir(), `tiffin-${name}-`)));
  const made = SCENARIOS[name].make(base);
  const profile = path.join(base, "p"), home = path.join(base, "home");
  fs.mkdirSync(home, { recursive: true });
  write(profile, {
    "User/settings.json": JSON.stringify({
      "tiffinai.executable": executable, "window.commandCenter": false, "workbench.startupEditor": "none", "extensions.ignoreRecommendations": true, "telemetry.telemetryLevel": "off", "update.mode": "none",
      "security.workspace.trust.startupPrompt": "never", "security.workspace.trust.banner": "never", "git.openRepositoryInParentFolders": "never", "chat.commandCenter.enabled": false, "chat.disableAIFeatures": true,
      "workbench.secondarySideBar.defaultVisibility": "hidden", "files.simpleDialog.enable": true, "window.restoreWindows": "none", "security.workspace.trust.untrustedFiles": "open", ...made.settings,
    }, null, 2),
  });
  return { base, profile, home, open: made.open, outside: !!SCENARIOS[name].outside, executable };
}

function clean(prepared) {
  try {
    fs.rmSync(prepared.base, { recursive: true, force: true, maxRetries: 5, retryDelay: 300 });
  } catch (error) {
    console.error(`Could not remove ${prepared.base}: ${error.message}`);
  }
}

/** The tiffinai to test with: TIFFINAI_EXE, else this checkout's own environment. */
function executable() {
  const own = process.env.TIFFINAI_EXE || path.resolve(__dirname, "..", "..", "..", ".venv", ...(process.platform === "win32" ? ["Scripts", "tiffinai.exe"] : ["bin", "tiffinai"]));
  if (!fs.existsSync(own)) throw new Error(`No tiffinai at ${own}. Run uv sync, or set TIFFINAI_EXE.`);
  return own;
}

/** The older tiffinai to test with, or undefined. */
function older() {
  const exe = process.env.TIFFINAI_OLD_EXE;
  if (exe && !fs.existsSync(exe)) throw new Error(`No tiffinai at ${exe} (TIFFINAI_OLD_EXE).`);
  return exe;
}

module.exports = { SCENARIOS, older, prepare, clean, executable, repository, write, git, CODE, RULES };
