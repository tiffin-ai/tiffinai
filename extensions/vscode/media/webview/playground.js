// @ts-check
// The rule playground: a rule, the files of a change before and after, and what the real checker says about them. The
// page only collects and shows. Every result comes from the engine, by way of src/webview/playground.ts.
"use strict";
(() => {
  const root = /** @type {HTMLElement} */ (document.getElementById("app"));
  const BAR = "Nothing is written in your project, and no command of it runs.";

  /** What is being tried: as it was given, for Reset. @type {any} */ let start;
  /** @type {any[]} */ let examples = [];
  /** @type {any} */ let given; // what the playground was opened with
  let target = "";
  /** @type {{max: Record<string, number>, seconds: number}} */ let limits = { max: {}, seconds: 30 };
  let seq = 0, drafts = 0, made_ = 0;
  /** @type {any} */ let form;
  /** @type {any} */ let files;
  /** @type {any} */ let parts;
  /** @type {any} */ let guide;
  /** @type {any} */ let slow;
  let follow = false;

  /** @param {string[]} lines */
  const joined = (lines) => lines.join("\n");
  /** @param {string} text */
  const split = (text) => text.split("\n").map((line) => line.trim()).filter(Boolean);
  /** @param {[string, string][]} options @param {string} value @param {() => void} change */
  const choice = (options, value, change) => h("select", { on: { change } }, options.map(([v, label]) => h("option", { value: v, selected: v === value }, label)));
  /** @param {string} value @param {() => void} input @param {object} [more] */
  const line = (value, input, more = {}) => h("input", { type: "text", spellcheck: "false", autocomplete: "off", value, on: { input }, ...more });
  /** @param {string} value @param {number} rows @param {() => void} input @param {object} [more] */
  const area = (value, rows, input, more = {}) => h("textarea", { class: "code", rows, spellcheck: "false", wrap: "off", value, on: { input }, ...more });

  // --- the rule -------------------------------------------------------------------------------------------------

  /** @param {any} rule */
  function ruleForm(rule) {
    const kind = choice([["grep", "Looks for something on new lines"], ["change", "Asks for another file to change too"]], rule.kind, () => { shape(); edited(); });
    const how = choice([["literal", "Text, as written"], ["pattern", "Regular expression (Python)"]], rule.literal ? "literal" : "pattern", () => edited());
    const find = line(rule.literal || rule.pattern, () => edited(), { class: "code" });
    const message = line(rule.message, () => edited());
    const paths = area(joined(rule.paths), 2, () => edited());
    const require = area(joined(rule.require), 2, () => edited());
    const mode = choice([["trial", "On trial: it reports, and blocks nothing"], ["block", "Blocking: a finding has to be fixed"]], rule.trial ? "trial" : "block", () => edited());
    const id = line(rule.id, () => edited(), { class: "code" }), why = line(rule.why, () => edited());
    const box = {
      kind: field("What the rule does", kind), how: field("Look for", how), find: field("What to find", find), message: field("What to do instead", message, "The message of every finding."),
      paths: field("Files it is about", paths, "One glob on each line, such as app/**/*.py."), require: field("Files that must change too", require,
        "One glob on each line. A change to one of them is enough."),
      mode: field("Mode", mode), id: field("Rule's name", id), why: field("Why it exists", why),
    };
    const more = h("details", null, h("summary", null, "Name and reason"), h("div", { class: "stack" }, box.id, box.why));
    const findLabel = box.find.querySelector("label");
    const shape = () => {
      box.require.classList.toggle("hidden", kind.value !== "change");
      findLabel.textContent = kind.value === "change" ? "Only when a new line has (empty: on any change)" : "What to find";
    };
    shape();
    /** Which control an error is about. @type {Record<string, any>} */
    const where = { kind: box.kind, literal: box.find, pattern: box.find, message: box.message, paths: box.paths, require: box.require, trial: box.mode, id: box.id, why: box.why };
    return {
      el: h("div", { class: "stack" }, box.kind, box.how, box.find, box.message, box.paths, box.require, box.mode, more),
      read: () => ({
        ...rule, kind: kind.value, literal: how.value === "literal" ? find.value : "", pattern: how.value === "pattern" ? find.value : "", message: message.value, paths: split(paths.value),
        require: kind.value === "change" ? split(require.value) : [], trial: mode.value === "trial", id: id.value.trim(), why: why.value,
      }),
      /** @param {string} name @param {string} text @param {boolean} focus @returns {boolean} whether the form has that control */
      say(name, text, focus) {
        const at = where[name];
        if (!at) return false;
        at.say(text);
        if (name === "id" || name === "why") more.open = true;
        if (focus) at.querySelector("input, select, textarea").focus();
        return true;
      },
      /** @param {string} name */
      empty: (name) => !where[name]?.querySelector("input, select, textarea").value.trim(),
      quiet: () => { for (const at of new Set(Object.values(where))) at.say(""); },
    };
  }

  // --- the files -----------------------------------------------------------------------------------------------

  /** @param {{path: string, before: string | null, after: string}[]} all */
  function fileList(all) {
    /** @type {any[]} */ let rows = [];
    const list = h("div", { class: "stack" }), problem = h("p", { class: "error hidden", role: "alert" });
    const add = button("Add a File", () => {
      const row = make({ path: "", before: "", after: "" });
      rows.push(row);
      list.append(row.el);
      name();
      row.path.focus();
      edited();
    });
    const name = () => {
      rows.forEach((row, i) => { row.legend.textContent = `File ${i + 1}`; });
      add.disabled = rows.length >= (limits.max.files || 20);
    };
    /** @param {{path: string, before: string | null, after: string}} f */
    function make(f) {
      const tall = Math.min(16, Math.max(5, ...[f.before || "", f.after].map((t) => t.split("\n").length)));
      const path = line(f.path, () => edited(), { class: "code" });
      const before = area(f.before || "", tall, () => edited()), after = area(f.after, tall, () => edited());
      const fresh = h("input", { type: "checkbox", checked: f.before === null, on: { change: () => { show(); edited(); } } });
      const box = { path: field("File name", path), before: field("Before", before), after: field("After your change", after) };
      const show = () => box.before.classList.toggle("hidden", fresh.checked);
      show();
      const legend = h("h3", { id: `file-${++made_}` }, "File");
      const el = h("section", { role: "group", "aria-labelledby": legend.id }, legend, h("div", { class: "stack" }, box.path,
        h("label", { class: "plain row" }, fresh, "A new file: the project does not have it yet"), h("div", { class: "split" }, box.before, box.after),
        h("div", { class: "row" }, button("Remove This File", () => {
          rows = rows.filter((row) => row !== made);
          el.remove();
          name();
          edited();
          add.focus();
          announce("File removed");
        }, { link: true }))));
      const made = { el, legend, path, box, read: () => ({ path: path.value, before: fresh.checked ? null : before.value, after: after.value }) };
      return made;
    }
    rows = all.map(make);
    fill(list, rows.map((row) => row.el));
    name();
    return {
      el: h("div", { class: "stack" }, list, problem, h("div", { class: "row" }, add)),
      read: () => rows.map((row) => row.read()),
      /** @param {string} at such as "files.0.path", or "files" @param {string} text @param {boolean} focus */
      say(at, text, focus) {
        const [, n, side] = at.split(".");
        const box = n === undefined ? undefined : rows[Number(n)]?.box[side];
        if (box) {
          box.say(text);
          if (focus) box.querySelector("input, textarea").focus();
        } else {
          problem.textContent = text;
          problem.classList.toggle("hidden", !text);
        }
      },
      quiet() {
        for (const row of rows) for (const box of Object.values(row.box)) /** @type {any} */ (box).say("");
        problem.classList.add("hidden");
      },
    };
  }

  /** The files of an example, those that change first. @param {Record<string, string>} before @param {Record<string, string>} after */
  const asFiles = (before, after) => Object.entries(after).map(([path, text]) => ({ path, before: Object.hasOwn(before, path) ? before[path] : null, after: text }))
    .sort((a, b) => Number(a.before === a.after) - Number(b.before === b.after));

  // --- asking ---------------------------------------------------------------------------------------------------

  function edited() {
    form.quiet();
    files.quiet();
    parts.stale.classList.toggle("hidden", !parts.shown);
    draft();
  }
  const draft = later(() => ask("draft", { seq: ++drafts, rule: form.read() }), 400);

  /** @param {boolean} [show] bring the result into view: not when the demo's steps show it */
  function run(show = false) {
    follow = show;
    const all = files.read();
    const size = all.reduce((/** @type {number} */ n, /** @type {any} */ f) => n + (f.before || "").length + f.after.length, 0);
    form.quiet();
    files.quiet();
    if (size > (limits.max.all || Infinity)) { // the extension would say the same, but so much can't even be sent
      files.say("files", `Together the files are too much for an example: at most ${limits.max.all.toLocaleString("en-US")} characters.`, false);
      return;
    }
    ask("run", { seq: ++seq, rule: form.read(), files: all });
    clearTimeout(slow);
    slow = setTimeout(() => { // most tests are done before anyone could read this
      parts.busy.classList.remove("hidden");
      announce("Testing…");
    }, 400);
  }

  /** @param {boolean} [show] */
  function applyFix(show = false) {
    if (!start.fixed) return;
    files = fileList(asFiles(start.before, start.fixed));
    fill(parts.files, files.el);
    run(show);
  }

  // --- the page --------------------------------------------------------------------------------------------------

  /** @param {any} next */
  function load(next) {
    start = next;
    seq++;
    clearTimeout(slow);
    form = ruleForm(start.rule);
    files = fileList(asFiles(start.before, start.after));
    fill(parts.form, form.el);
    fill(parts.files, files.el);
    fill(parts.note, start.note || "");
    fill(parts.preview);
    fill(parts.result, h("p", { class: "muted" }, "Not tested yet."));
    parts.shown = false;
    parts.stale.classList.add("hidden");
    parts.busy.classList.add("hidden");
    parts.fix.classList.toggle("hidden", !start.fixed);
    guide?.at(1);
    ask("draft", { seq: ++drafts, rule: form.read() });
  }

  /** @param {any} m */
  function draw(m) {
    ({ examples, target, limits } = m);
    given = m.start;
    const own = examples.some((e) => e.id && e.id === given.id);
    /** @type {[string, string][]} */ const titles = examples.map((e) => [e.id, e.title]);
    if (!own) titles.unshift(["", `${given.title} (what you opened)`]);
    const pick = choice(titles, given.id, () => {
      ask("fresh");
      load(examples.find((e) => e.id === pick.value) || given);
      announce(`Example: ${start.title}`);
    });
    parts = {
      form: h("div"), files: h("div"), note: h("p", { class: "muted wrap" }), preview: h("div"), result: h("div", { class: "stack" }), shown: false, box: /** @type {any} */ (undefined),
      stale: h("p", { class: "warn hidden" }, "You changed something since this test. Run it again to see what that does."),
      busy: h("div", { class: "row hidden" }, h("span", null, "Testing…"), button("Cancel", () => ask("cancel", { seq }))),
      fix: button("Apply Example Fix", () => applyFix(true), { title: "puts the corrected files under After, and runs the test" }),
      create: button("Create Rule From Example", () => ask("create", { rule: form.read(), files: files.read(), title: start.title }),
        { title: "opens the rule builder with this rule and example" }),
    };
    parts.box = h("section", { "aria-label": "Result" }, h("h2", null, "Result"), parts.stale, parts.result);
    guide = m.guide ? steps(m.folder) : undefined;
    fill(root, h("h1", null, "Rule Playground"), h("p", { class: "lead wrap" }, `Try a rule on an example, with the real checker. ${BAR}`), guide?.el,
      h("div", { class: "stack" }, field("Example", pick), parts.note),
      h("div", { class: "split" },
        h("section", { "aria-label": "The rule" }, h("h2", null, "The rule"), parts.form),
        h("section", { "aria-label": "Rule file" }, h("h2", null, "The file it makes"), parts.preview)),
      h("section", { "aria-label": "The change" }, h("h2", null, "The change"), h("p", { class: "muted wrap" },
        "Only lines that are new under After count, as in a real change."), parts.files),
      h("section", { "aria-label": "Test" }, h("div", { class: "row" }, button("Run Test", () => run(true), { primary: true, title: "Ctrl+Enter or Cmd+Enter" }), parts.fix,
        button("Reset", () => { ask("fresh"); load(start); announce("Back to the example as it was."); }),
          m.rule ? button("Edit the Project's Rule", () => ask("edit")) : null, parts.create), parts.busy),
      parts.box);
    load(given);
    if (m.run) run();
  }

  root.addEventListener("keydown", (event) => {
    if (event.key !== "Enter" || !(event.ctrlKey || event.metaKey) || !form) return;
    event.preventDefault();
    run(true);
  });

  // --- the demo's guide -----------------------------------------------------------------------------------------

  /** @param {boolean} folder whether one is open: without it there is nothing to set up */
  function steps(folder) {
    const texts = [`A rule says how this project does things: ${given.rule.description || given.title}.`,
      "A change breaks it, and the checker looks at its new lines.", "Put it right.", "The checker looks at the change again.", "Now yours."];
    const next = target ? null : folder ? button("Set Up This Project", () => ask("go", { to: "setup" }), { primary: true }) : button("Open Folder",
      () => ask("go", { to: "folder" }), { primary: true });
    const under = [null, h("p", { class: "row hidden" }), h("div", { class: "row" }, button("Apply Example Fix", () => applyFix())), h("p", { class: "row hidden" }),
      h("div", { class: "row" }, next, button("Create Rule", () => ask("go", { to: "createRule" })), button("Browse Templates", () => ask("go", { to: "templates" })))];
    const items = texts.map((text, i) => {
      const said = h("span", { class: "muted" }, "");
      return { said, el: h("li", { class: "wrap" }, text, " ", said, under[i]) };
    });
    const box = h("section", { "aria-label": "The demo, step by step" }, h("div", { class: "row between" }, h("h2", null, "The demo, step by step"),
      button("Hide", () => { box.remove(); guide = undefined; }, { link: true, title: "the steps of the demo" })),
      h("ol", { class: "steps" }, items.map((item) => item.el)),
      h("p", { class: "muted" }, "Every result is the checker's own, on this example. ", button("Run the full demo in a terminal", () => ask("go", { to: "terminal" }), { link: true })));
    /** What the checker said, under its step. @param {number} step @param {string} tone @param {string} text */
    const say = (step, tone, text) => {
      const el = /** @type {HTMLElement} */ (under[step]);
      el.className = `row is-${tone}${text ? "" : " hidden"}`;
      fill(el, icon(tone), h("span", null, text));
    };
    /** @param {number} now the step that is next, from 0 @param {any} [r] the result that led there */
    const at = (now, r) => {
      items.forEach((item, i) => {
        item.said.textContent = i < now ? "Done." : i === now ? "You are here." : "";
        item.el.classList.toggle("current", i === now);
        if (i === now) item.el.setAttribute("aria-current", "step");
        else item.el.removeAttribute("aria-current");
      });
      const f = r?.findings[0];
      if (f) say(1, "problem", `${r.label}: ${f.where}. ${f.message}`);
      else if (now === 1) say(1, "neutral", "");
      if (now === 4 && r) say(3, r.tone, `${r.label}. ${r.changes.join(" ")}`);
      else say(3, "neutral", "");
    };
    at(1);
    return { el: box, at, ready: () => next?.classList.toggle("hidden", !!target) };
  }

  // --- answers --------------------------------------------------------------------------------------------------

  /** @param {any} m */
  function drafted(m) {
    if (m.seq !== drafts) return;
    // What someone has not filled in yet is not marked as wrong while they type elsewhere.
    if (!m.ok && m.field && !form.empty(m.field)) form.say(m.field, m.error, false);
    fill(parts.preview, m.says ? h("p", { class: "wrap" }, m.says) : null, m.about ? h("p", { class: "muted wrap" }, m.about) : null,
      m.ok ? codeBox(m.text, { label: m.path }) : h("p", { class: "muted wrap" }, `No file yet: ${m.error}`),
      m.warnings.map((/** @type {string} */ w) => h("p", { class: "warn wrap" }, w)));
  }

  /** @param {any} f */
  const shownFile = (f) => {
    const pre = h("pre", { tabindex: "0", role: "region", "aria-label": `${f.path} after the change` });
    for (const l of f.lines) {
      if (l.skipped) put(pre, h("span", { class: "line muted" }, `… ${l.skipped.toLocaleString("en-US")} more line${l.skipped === 1 ? "" : "s"}`), "\n");
      else put(pre, h("span", { class: `line${l.isNew ? " added" : ""}${l.flagged ? " marked" : ""}` }, h("span", { class: "n" }, l.n),
        h("span", { class: "tag" }, l.isNew ? "new  " : "     "), l.text, l.said ? h("span", { class: "said" }, `  ← ${l.said}`) : null), "\n");
    }
    return h("div", { class: "codebox" }, h("div", { class: "bar" }, h("span", null, f.path), h("span", { class: "muted" }, f.status)), pre);
  };
  /** @param {string} title @param {any} items */
  const titled = (title, items) => h("div", null, h("h3", null, title), items);

  /** @param {any} m */
  function tested(m) {
    if (m.seq !== seq) return;
    clearTimeout(slow);
    parts.busy.classList.add("hidden");
    parts.stale.classList.add("hidden");
    if (!m.ok) {
      parts.shown = false;
      if (m.cancelled) fill(parts.result, h("p", { class: "muted" }, "Cancelled. Nothing was tested."));
      else fill(parts.result, h("p", { class: "row is-warning" }, icon("warning"), h("strong", null, "Not tested")), h("p", { class: "wrap" }, m.error));
      if (m.field.startsWith("files")) files.say(m.field, m.error, true);
      else form.say(m.field, m.error, true);
      announce(m.cancelled ? "Cancelled" : `Not tested: ${m.error}`);
      return;
    }
    const r = m.shown;
    parts.shown = true;
    fill(parts.result,
      h("div", null, h("p", { class: `row is-${r.tone}` }, icon(r.tone), h("strong", null, r.label)), h("p", { class: "wrap" }, r.verdict),
        r.summary && r.summary !== r.verdict ? h("p", { class: "muted wrap" }, r.summary) : null),
      r.changes.length ? titled("Compared with the last test", h("ul", null, r.changes.map((/** @type {string} */ c) => h("li", { class: "wrap" }, c)))) : null,
      r.findings.length ? titled("Why it triggered", h("ul", { class: "items" }, r.findings.map((/** @type {any} */ f) => h("li", null,
        icon(f.trial ? "warning" : "problem"), h("span", { class: "name" }, f.message), h("span", { class: "side" }, f.trial ? "on trial" : "blocking"),
        h("span", { class: "more" }, `${f.where}. ${f.because}`), f.why ? h("span", { class: "more" }, `Why the rule exists: ${f.why}`) : null)))) : null,
      r.ignored.length ? titled("Matched, but does not count", h("ul", { class: "items" }, r.ignored.map((/** @type {any} */ i) => h("li", null, icon("neutral"),
        h("code", null, i.text.trim()), h("span", { class: "side" }, i.where), i.reason ? h("span", { class: "more" }, i.reason) : null)))) : null,
      h("div", null, h("h3", null, "The files after the change"), r.files.map(shownFile)),
      r.warnings.map((/** @type {string} */ w) => h("p", { class: "warn wrap" }, w)));
    guide?.at(m.step, r);
    if (follow) parts.box.scrollIntoView({ block: "nearest" });
    announce([r.label, r.verdict, ...r.changes].join(". ").replace(/\.\./g, "."));
  }

  listen({
    start: draw,
    draft: drafted,
    result: tested,
    target: (m) => {
      target = m.target;
      guide?.ready();
      if (form) draft(); // the project's engine knows more about the rule file than one without a project
    },
    problem: (m) => { form?.say(m.field, m.error, true); announce(m.error); },
    failed: (m) => {
      if (!parts) fill(root, h("h1", null, "Rule Playground"), h("p", { class: "error wrap" }, m.text));
      else fill(parts.result, h("p", { class: "error wrap" }, `That did not work: ${m.text}`));
      announce(`That did not work: ${m.text}`);
    },
  });
})();
