// @ts-check
// The rule form (src/webview/builder.ts): plain questions on the left, on the right the file they make and places to try
// it. The controls are made once and then left alone, so that the focus and the cursor stay where they are while the
// engine's answers come in. In a function of its own, so that its names meet no other page's.
"use strict";
/* global h, put, fill, icon, button, field, codeBox, announce, later, listen, ask, host */

(() => {
  const app = /** @type {HTMLElement} */ (document.getElementById("app"));
  const command = /mac/i.test(navigator.platform) ? "Cmd" : "Ctrl";
  const FORM = ["literal", "pattern", "require", "message", "why", "paths", "id", "description", "text", "owner", "review_by", "fix_find", "fix_replace"];
  const TEST = ["file", "before", "after", "others"];

  /** What the extension said when it filled the page. @type {any} */
  let start = null;
  /** The controls by name, their boxes with room for an error, and the other parts that change. @type {Record<string, any>} */
  let controls = {};
  /** @type {Record<string, any>} */
  let boxes = {};
  /** @type {Record<string, any>} */
  let ui = {};

  let seq = 0; // of what was typed last: an answer about anything older is dropped
  let idTyped = false;
  let saving = false;
  let testing = false;
  let replaying = false;
  let replayed = false; // with what the rule looks for now
  let looksFor = 0; // goes up when what the rule looks for, or where, changes
  let replayOf = 0; // what it was when the past commits were asked for
  const LOOKS = ["kind", "find", "literal", "pattern", "require", "paths"];
  let loaded = false;
  /** Only what someone typed in shows its error while they type. @type {Set<string>} */
  const touched = new Set();
  /** The last draft that was valid. @type {any} */
  let valid = null;

  /** @param {any} el @param {boolean} on */
  const show = (el, on) => el.classList.toggle("hidden", !on);
  /** @param {string} name @returns {string} */
  const picked = (name) => /** @type {any} */ (app.querySelector(`input[name="${name}"]:checked`))?.value ?? "";
  const checks = () => picked("kind") === "grep" || picked("kind") === "change";

  /** What is in the controls now, as the extension reads it. */
  function filled() {
    /** @type {Record<string, any>} */
    const form = { kind: picked("kind"), find: picked("find"), idTyped, trial: picked("mode") !== "block" };
    for (const name of FORM) form[name] = controls[name].value;
    /** @type {Record<string, any>} */
    const test = {};
    for (const name of TEST) test[name] = controls[name].value;
    return { form, test };
  }

  // --- parts --------------------------------------------------------------------------------------------------------

  /** A labelled control. One line, unless `rows` is given or its text has more: an input would drop the line breaks.
   * @param {string} name @param {string} label @param {string} [help] @param {{rows?: number, code?: boolean, type?: string, placeholder?: string}} [o] */
  function text(name, label, help, o = {}) {
    const value = String(name in start.form ? start.form[name] : start.test[name]);
    const many = !!o.rows || value.includes("\n");
    const common = {
      id: `field-${name}`, class: o.code ? "code" : "", maxlength: start.limits[name], placeholder: o.placeholder, autocomplete: "off", spellcheck: o.code ? "false" : undefined,
      on: { input: () => typed(name) },
    };
    const control = many ? h("textarea", { ...common, rows: o.rows || 2 }) : h("input", { type: o.type || "text", ...common });
    control.value = value;
    controls[name] = control;
    boxes[name] = field(label, control, help);
    return boxes[name];
  }

  /** One of several choices, each with what it means. @param {string} name @param {string} label @param {[string, string, string][]} options @param {string} value */
  function choice(name, label, options, value) {
    return h("div", { class: "field", role: "radiogroup", "aria-labelledby": `${name}-label` }, h("strong", { id: `${name}-label` }, label), options.map(([key, title, help]) => {
      const id = `${name}-${key}`, note = help ? h("div", { class: "help muted", id: `${id}-help` }, help) : null;
      if (note) note.style.marginLeft = "24px";
      return h("div", null, h("div", { class: "row" }, h("input", { type: "radio", name, id, value: key, checked: key === value, "aria-describedby": note ? note.id : undefined, on: { change: () => typed(name) } }), h("label", { for: id, class: "plain" }, title)), note);
    }));
  }

  /** A state with its icon and a sentence. @param {any} el @param {string} state @param {...any} said */
  function say(el, state, ...said) {
    el.className = `row is-${state}`;
    fill(el, icon(state), h("span", { class: "wrap" }, said));
  }

  /** @param {any[]} rows */
  const items = (rows) => h("ul", { class: "items" }, rows.map((r) => h("li", null, r.state ? icon(r.state) : h("span", null),
    h("div", null, h("span", { class: "name" }, r.label), r.stateText ? h("span", null, ` · ${r.stateText}`) : null), h("div", { class: "side" }, r.meta || ""),
    r.detail ? h("div", { class: "more wrap" }, r.detail) : null, r.hint ? h("div", { class: "more wrap" }, r.hint) : null)));

  /** @param {string[]} list */
  const warnings = (list) => list.map((w) => h("div", { class: "warn" }, `${w.charAt(0).toUpperCase()}${w.slice(1)}${/[.!?]$/.test(w) ? "" : "."}`));

  /** @param {string} name @param {string} label @param {string} [help] */
  function relabel(name, label, help) {
    boxes[name].querySelector("label").textContent = label;
    if (help) boxes[name].querySelector(".help").textContent = help;
  }

  // --- the page -----------------------------------------------------------------------------------------------------

  /** @param {any} m */
  function build(m) {
    start = m;
    controls = {};
    boxes = {};
    ui = {};
    idTyped = m.form.idTyped;
    saving = testing = replaying = replayed = false;
    valid = null;
    touched.clear();
    const f = m.form, editing = !!m.editing;

    ui.offer = m.offer ? h("div", { class: "warn" }, h("p", null, `You closed this form ${m.offer.when} with work that was not saved.${m.offer.changed ? " The rule's file has changed since, so look at the difference before you save." : ""}`),
      h("div", { class: "row" }, button("Restore It", () => ask("restore")), button("Discard It", () => { ask("discard"); show(ui.offer, false); ui.first?.focus(); }))) : null;

    // Left: the questions.
    ui.kind = choice("kind", "What should the rule do?", [
      ["grep", "Prevent a pattern", "New lines that contain something are reported, with what to do instead."],
      ["change", "Require a related file change", "When some files change, another must change too: a migration, a test, a changelog entry."],
      ["guidance", "Provide guidance to an agent", "Text for coding agents. Nothing is checked."],
      ["command", "Run an approved project check", "Runs a command such as your linter. This one is written by hand."],
    ], f.kind);
    ui.byHand = h("div", { class: "stack" },
      h("p", { class: "wrap" }, "A rule that runs a command can do anything on the computers of the people who use it. So a person has to write it and read it: this form can't make one, and Tiffin AI never runs its command before each person allowed it with tiffinai approve, in a terminal."),
      h("div", { class: "row" }, button("Open a Rule File to Fill In", () => ask("handWritten"), { primary: true }), button("Read How It Works", () => ask("docs"))));
    ui.find = choice("find", "How to look for it", [
      ["literal", "Literal text", "Found as written. A call such as name() is found with any arguments, and a name must be the whole name: now() is not found in know()."],
      ["regex", "Regular expression", "Python's syntax, tried on one line at a time. Mistakes are shown as you type."],
    ], f.find);
    ui.textMain = h("div");
    ui.textMore = h("div");
    ui.fix = h("div", { class: "stack" }, h("div", { class: "field" }, h("strong", null, "A fix to offer (optional)"),
      h("div", { class: "help muted" }, "Only for a plain swap of one exact text for another. The editor offers it on a flagged line; it is never applied by itself.")),
      text("fix_find", "Text to replace", "It must be on the line exactly once.", { code: true }), text("fix_replace", "Replace it with", undefined, { code: true }));
    ui.hint = h("div", { class: "warn" });
    ui.mode = h("div", { class: "stack" }, choice("mode", "When it finds something", [
      ["trial", "On trial", "It reports what it finds, and blocks nothing. Start here, and see whether it is right."],
      ["block", "Blocking", "A finding fails tiffinai check, and every pull request that runs it."],
    ], f.trial ? "trial" : "block"), ui.hint);
    ui.more = h("details", null, h("summary", null, h("h2", null, "More settings")), h("div", { class: "stack" },
      text("description", "Description", "One line for lists, and for finding the rule from an agent's task. Left empty, it is what to do instead."), ui.textMore,
      text("owner", "Owner", "Who answers for the rule: a person such as @ana, or a team."),
      text("review_by", "Look at it again by", "After this date the rule still works, and Tiffin AI reminds you to look whether it is still right.", { type: /^(\d{4}-\d\d-\d\d)?$/.test(f.review_by) ? "date" : "text" }), ui.fix));
    ui.save = button(editing ? "Save Change…" : "Save Rule", save, { primary: true });
    ui.save.setAttribute("aria-describedby", "save-note");
    ui.save.setAttribute("aria-keyshortcuts", `${command === "Cmd" ? "Meta" : "Control"}+S`);
    ui.saveNote = h("span", { id: "save-note", class: "wrap" });
    ui.kept = h("div", { class: "error hidden" });
    ui.rest = h("div", { class: "stack" }, ui.find,
      text("literal", "Text to look for", undefined, { code: true, placeholder: "datetime.now()" }), text("pattern", "Regular expression to look for", undefined, { code: true, placeholder: "\\bprint\\(" }),
      text("require", "Files that must change too", "Globs, one for each line. One changed file that matches is enough.", { rows: 2, code: true, placeholder: "app/**/migrations/**" }),
      text("message", "What to do instead", "The message of every finding.", { placeholder: "Use clock.now()." }), ui.textMain,
      text("why", "Why it matters", " ", { rows: 2 }), text("paths", "Which files", " ", { rows: 3, code: true }),
      text("id", "Name", editing ? "It stays as it is: links to the rule and its past results go by it. For another name, duplicate the rule." : "The rule's id: findings show it, and it names the file. Suggested until you type one.", { code: true }), ui.mode, ui.more,
      h("div", { class: "row" }, ui.save, ui.saveNote), ui.kept);
    controls.id.readOnly = editing;
    text("text", "Text for agents", "The rule in words, in Markdown. Guidance is sent to agents that work on these files. A rule with a check is not: they can look it up.", { rows: 6 });

    // Right: what it makes, and trying it.
    ui.status = h("div", { class: "row" });
    ui.scope = h("p", { class: "wrap" });
    ui.warnings = h("div", { class: "stack" });
    ui.path = h("span", { class: "wrap" });
    ui.code = h("pre", { tabindex: "0", role: "region", "aria-label": "The rule file" });
    ui.old = h("p", { class: "hidden" }, "This is the last version that was valid.");
    ui.file = h("div", { class: "codebox hidden" }, h("div", { class: "bar" }, ui.path, button("Copy", () => ask("copy", { text: ui.code.textContent }), { title: "the rule file", link: true })), ui.code);
    ui.testStale = h("p", { class: "hidden" }, "The rule or the code has changed since this test.");
    ui.testResult = h("div");
    ui.run = button("Run Test", runTest);
    ui.run.setAttribute("aria-keyshortcuts", `${command === "Cmd" ? "Meta" : "Control"}+Enter`);
    ui.test = h("section", null, h("h2", null, "Test it"), h("p", { class: "muted wrap" }, "Runs the real checker on this code alone. Your files are not touched, and only new lines count."), h("div", { class: "stack" },
      text("file", "File", "Its path decides whether the rule is about it.", { code: true }), text("before", "Code before", "Leave it empty for a new file.", { rows: 4, code: true }),
      text("after", "Code after your change", undefined, { rows: 5, code: true }), text("others", "Other files the change touches", "One for each line, such as a migration.", { rows: 2, code: true }),
      m.can.test ? h("div", { class: "row" }, ui.run, h("span", { class: "muted" }, `${command}+Enter`)) : h("p", null, "Trying a rule on an example needs a newer tiffinai."), ui.testStale, ui.testResult));
    ui.replayStale = h("p", { class: "hidden" }, "The rule has changed since this was worked out.");
    ui.replayResult = h("div");
    ui.replayRun = button("", () => (replaying ? ask("stop") : runReplay()));
    ui.replay = h("section", null, h("div", { class: "row" }, h("h2", null, "Try it on past commits"), h("span", { class: "badge" }, m.badge)),
      h("p", { class: "muted wrap" }, `See which of your last ${m.commits} commits it would have flagged. It reads the history and changes nothing.`),
      h("div", { class: "stack" }, m.can.replay ? h("div", { class: "row" }, ui.replayRun) : h("p", null, "This needs a newer tiffinai."), ui.replayStale, ui.replayResult));
    ui.nothing = h("section", null, h("h2", null, "Nothing to test"), h("p", { class: "wrap" }, "Guidance is text for agents. No code checks it, so there is nothing to try out. Inspect Context shows when an agent gets it."));
    ui.right = h("div", null, h("section", null, h("h2", null, "The rule file"), ui.status, ui.scope, ui.warnings, ui.old, ui.file), ui.test, ui.replay, ui.nothing);

    ui.said = h("p", { class: m.said ? "row is-good" : "hidden" }, m.said ? [icon("good"), h("strong", null, m.said)] : null);
    fill(app, h("h1", null, m.title), h("p", { class: "lead wrap" }, editing ? `You are changing ${m.editing}. You see the difference before anything is written.` : "Say what the rule is about. Nothing is written before you save it.",
      editing ? [" ", button("Open the File", () => ask("openFile"), { link: true })] : null), m.from ? h("p", { class: "muted wrap" }, `Filled in from ${m.from}.`) : null,
    ui.said, ui.offer, h("div", { class: "split" }, h("div", { class: "stack" }, h("section", null, ui.kind), ui.byHand, ui.rest), ui.right));
    say(ui.status, "neutral", "Not checked yet.");
    arrange();
    drawReplayButton();
    if (m.said) announce(m.said);
    ui.first = ["literal", "pattern", "require", "message", "why"].map((n) => controls[n]).find((c) => !c.value && !c.closest(".hidden"));
    if (!editing && !m.offer) (ui.first ?? controls.why).focus();
  }

  /** Show what the chosen kind needs. What it doesn't need keeps its text, in case someone changes their mind. */
  function arrange() {
    const kind = picked("kind"), literal = picked("find") === "literal", check = checks(), change = kind === "change";
    for (const [el, on] of /** @type {[any, boolean][]} */ ([
      [ui.byHand, kind === "command"], [ui.rest, kind !== "command"], [ui.right, kind !== "command"], [ui.find, check], [boxes.literal, check && literal], [boxes.pattern, check && !literal],
      [boxes.require, change], [boxes.message, check], [ui.mode, check], [ui.fix, kind === "grep"], [ui.test, check], [ui.replay, check], [ui.nothing, kind === "guidance"], [ui.textMain, kind === "guidance"], [boxes.others, change],
    ])) show(el, on);
    relabel("why", "Why it matters", check ? "Shown with every finding, for someone who has never seen this project." : "Sent to agents with the text.");
    relabel("paths", change ? "When these files change" : "Which files", `Globs from the project's top folder, one for each line or separated by commas: app/**/*.py. ${change ? "Empty means any change." : check ? "Empty means every text file." : "Empty: agents get it with every task."}`);
    /** @type {HTMLElement} */ (document.getElementById("find-label")).textContent = change ? "Only when a new line has something (optional)" : "How to look for it";
    // For a related change the files come first: they are what sets the rule off.
    const next = change ? ui.find : boxes.id;
    if (boxes.paths.nextElementSibling !== next) next.before(boxes.paths);
    const home = kind === "guidance" ? ui.textMain : ui.textMore;
    if (boxes.text.parentElement !== home) home.append(boxes.text);
    drawHint();
    drawSave();
  }

  function drawHint() {
    const blocks = picked("mode") === "block", look = blocks && !start.wasBlocking && !replayed;
    show(ui.hint, look || (!blocks && start.wasBlocking));
    fill(ui.hint, look ? [h("span", null, "Not tried on past commits yet. A blocking rule that is wrong stops everyone, so look first. "), start.can.replay ? button("Try It Now", () => { ui.replayRun.focus(); if (!replaying) runReplay(); }, { link: true }) : null]
      : "It blocks today. On trial it only reports, and stops nobody.");
  }

  function drawSave() {
    const path = start.editing || valid?.path;
    ui.save.textContent = saving ? "Saving…" : start.editing ? "Save Change…" : "Save Rule";
    ui.saveNote.textContent = start.editing ? `Asks first, then writes ${path}.` : path ? `Goes to ${path}. No other file is changed.` : "Goes to .context/rules/.";
  }

  function drawReplayButton() {
    ui.replayRun.textContent = replaying ? "Stop" : `Try on the Last ${start.commits} Commits`;
  }

  // --- typing -------------------------------------------------------------------------------------------------------

  const send = later(() => ask("change", { seq, round: start.round, ...filled() }), 250);

  /** @param {string} name */
  function typed(name) {
    if (name === "id") idTyped = controls.id.value.trim() !== "";
    if (name === "kind" || name === "find" || name === "mode") arrange();
    touched.add(name);
    seq++;
    show(ui.kept, false);
    show(ui.testStale, !!ui.testResult.firstChild && !testing);
    if (LOOKS.includes(name)) {
      looksFor++;
      replayed = false;
      drawHint();
      show(ui.replayStale, !!ui.replayResult.firstChild && !replaying);
    }
    host.setState({ key: start.key, ...filled() });
    send();
  }

  /** The control an error is about: a pattern made from a literal is wrong in the literal. @param {string} name */
  const about = (name) => (name === "literal" || name === "pattern" ? (picked("find") === "regex" ? "pattern" : "literal") : name in boxes ? name : "");

  /** Put an error on its control, and take the others away. True if it could be shown there.
   * @param {string} name @param {string} text @param {boolean} [always] also if nobody typed there yet */
  function point(name, text, always = false) {
    const target = about(name), shown = !!target && (always || touched.has(target));
    for (const n of FORM) boxes[n].say(shown && n === target ? text : "");
    return shown;
  }

  let toSay = "", lastSaid = "";
  const speak = later(() => {
    if (toSay && toSay !== lastSaid) announce(toSay);
    lastSaid = toSay;
  }, 1200);

  /** @param {any} d */
  function scope(d) {
    const kind = picked("kind");
    if (!controls.paths.value.trim()) return kind === "guidance" ? "About no files in particular: agents get it with every task." : kind === "change" ? "About every change, whatever files are in it." : "About every text file, except the rules themselves.";
    if (!d.files) return "";
    const { matched, of, examples } = d.files, n = (/** @type {number} */ x) => x.toLocaleString("en-US");
    if (!matched) return `Matches none of the project's ${n(of)} files, so today it would be about nothing.`;
    return `Matches ${n(matched)} of ${n(of)} files${examples.length ? `: ${examples.join(", ")}${matched > examples.length ? ", …" : ""}` : ""}`;
  }

  /** @param {any} d */
  function drawDraft(d) {
    if (d.seq !== seq || !start) return;
    if (!idTyped) {
      controls.id.placeholder = d.name;
      if (document.activeElement !== controls.id) controls.id.value = d.name;
    }
    if (!d.ok) {
      const shown = point(d.field, d.error);
      say(ui.status, shown || !d.field ? "warning" : "neutral", shown || !d.field ? "Not valid: " : "Not ready yet: ", d.error);
      show(ui.old, !!valid);
      fill(ui.warnings);
      ui.scope.textContent = "";
      toSay = shown ? d.error : "";
    } else {
      valid = d;
      point("", "");
      say(ui.status, "good", d.same ? "Valid. Nothing is changed yet." : "Valid. Not saved yet.");
      show(ui.old, false);
      show(ui.file, true);
      ui.path.textContent = d.path;
      if (ui.code.textContent !== d.text) ui.code.textContent = d.text;
      ui.scope.textContent = scope(d);
      fill(ui.warnings, warnings(d.warnings));
      toSay = ["The rule is valid.", d.files && !d.files.matched ? ui.scope.textContent : "", ...d.warnings].filter(Boolean).join(" ");
    }
    drawSave();
    speak();
  }

  // --- trying and saving --------------------------------------------------------------------------------------------

  function runTest() {
    if (testing || !start.can.test || !checks()) return;
    testing = true;
    ask("test", { seq, round: start.round, ...filled() });
  }

  function runReplay() {
    if (replaying || !start.can.replay) return;
    replayOf = looksFor;
    ask("replay", { seq, round: start.round, ...filled() });
  }

  function save() {
    if (saving || picked("kind") === "command") return;
    saving = true;
    show(ui.kept, false);
    drawSave();
    ask("save", { seq, round: start.round, ...filled() });
  }

  /** Show an error on its control, wherever that is, and go there. @param {string} name @param {string} text */
  function goTo(name, text) {
    const target = about(name);
    if (!target) return false;
    if (TEST.includes(target)) boxes[target].say(text);
    else point(target, text, true);
    touched.add(target);
    if (ui.more.contains(controls[target])) ui.more.open = true;
    controls[target].focus();
    return true;
  }

  /** @param {any} m */
  function drawTest(m) {
    testing = m.state === "running";
    ui.run.textContent = testing ? "Running…" : "Run Test";
    if (testing) return;
    show(ui.testStale, m.seq !== seq);
    for (const name of TEST) boxes[name].say("");
    const line = h("div");
    if (m.state === "failed") {
      say(line, "warning", "The test did not run: ", m.text);
      fill(ui.testResult, line);
      if (m.field) goTo(m.field, m.text);
      announce(`The test did not run: ${m.text}`);
      return;
    }
    const v = m.view;
    say(line, v.state, h("strong", null, v.headline));
    fill(ui.testResult, line, v.summary && v.summary !== v.headline ? h("p", { class: "wrap" }, v.summary) : null, warnings(v.warnings), v.rows.length ? items(v.rows) : null,
      Object.keys(v.marks).length ? codeBox(m.code, { label: "Code after your change", lineNumbers: true, mark: v.marks }) : null);
    announce(v.headline);
  }

  /** @param {any} m */
  function drawReplay(m) {
    replaying = m.state === "running";
    drawReplayButton();
    const line = h("div");
    if (m.state !== "done") {
      show(ui.replayStale, false);
      const text = replaying ? "Looking at past commits…" : m.state === "stopped" ? "Stopped. Nothing is known about past commits." : `It did not run: ${m.text}`;
      say(line, m.state === "failed" ? "warning" : "neutral", text);
      fill(ui.replayResult, line);
      announce(text);
      return;
    }
    replayed = replayOf === looksFor;
    show(ui.replayStale, !replayed);
    drawHint();
    const v = m.view;
    say(line, v.state, h("strong", null, v.headline));
    fill(ui.replayResult, line, h("dl", { class: "stats" }, v.stats.map((/** @type {any} */ s) => h("div", null, h("dt", null, s.label), h("dd", null, s.value), s.note ? h("dd", { class: "note" }, s.note) : null))),
      v.examples.length ? [h("p", { class: "wrap" }, start.means), items(v.examples), v.more ? h("p", null, v.more) : null] : null, h("ul", null, v.notes.map((/** @type {string} */ n) => h("li", { class: "wrap" }, n))));
    announce(v.headline);
  }

  document.addEventListener("keydown", (event) => {
    if (!start || !(event.ctrlKey || event.metaKey) || event.altKey || event.shiftKey) return;
    const run = event.key === "Enter" ? runTest : event.key.toLowerCase() === "s" ? save : null;
    if (!run) return;
    event.preventDefault();
    event.stopPropagation(); // or VS Code would look for a file to save
    run();
  });

  listen({
    start: (m) => {
      // A page that was closed and built again (a tab moved to another window) has what was typed since in its own state.
      const own = loaded ? null : host.getState();
      loaded = true;
      build(own && own.key === m.key ? { ...m, form: own.form, test: own.test, offer: null, said: "" } : m);
      seq++;
      host.setState({ key: m.key, ...filled() });
      ask("change", { seq, round: start.round, ...filled() });
    },
    draft: drawDraft,
    tested: drawTest,
    replayed: drawReplay,
    kept: (m) => {
      saving = false;
      drawSave();
      if (!m.text) return;
      if (m.field && goTo(m.field, m.text)) {
        announce(`Not saved: ${m.text}`);
        return;
      }
      ui.kept.textContent = `Not saved: ${m.text}`;
      show(ui.kept, true);
      announce(ui.kept.textContent);
    },
    failed: (m) => {
      saving = testing = replaying = false;
      drawSave();
      drawReplayButton();
      ui.run.textContent = "Run Test";
      ui.kept.textContent = `That did not work: ${m.text}`;
      show(ui.kept, true);
      announce(ui.kept.textContent);
    },
  });
})();
