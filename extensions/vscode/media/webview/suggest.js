// @ts-check
// Checks from the project's own instructions, in three steps: what the agent reads, asking it, and its drafts with what
// the checker found out about each. The page says what the extension knows (src/webview/suggest.ts) and decides nothing.
"use strict";
(() => {
  const root = /** @type {HTMLElement} */ (document.getElementById("app"));
  /** @type {any} */ let state;
  let testing = { on: false, error: "", commits: 200 };
  /** Drafts that were discarded here: hidden, and nothing else. By what they say: a new draft can have an old one's name. */
  const kept = Object.assign({ hidden: /** @type {string[]} */ ([]) }, host.getState());
  /** Why a draft could not be added. @type {Record<string, string>} */
  const refused = {};
  const number = (/** @type {number} */ n) => n.toLocaleString("en-US");

  /** @param {any} s */
  const mark = (s) => `${s.id}\n${s.text}`;

  /** @param {any} s @param {boolean} on */
  function hide(s, on) {
    const { id } = s;
    kept.hidden = kept.hidden.filter((/** @type {string} */ x) => x !== mark(s)).concat(on ? [mark(s)] : []);
    host.setState(kept);
    draw();
    announce(on ? `${id} is discarded: it is hidden here, and nothing was saved.` : `${id} is back.`);
    /** @type {HTMLElement | null} */ (root.querySelector(on ? "#discarded summary" : `[data-id="${CSS.escape(id)}"] button`))?.focus();
  }

  // --- 1 and 2: the instructions, and the request --------------------------------------------------------------

  const instructions = () => h("section", { "aria-label": "Step 1" }, h("h2", null, "1. What your agent reads"),
    h("ul", { class: "items" }, state.files.map((/** @type {any} */ f) => h("li", null, h("span"),
      h("div", null, button(f.path, () => ask("source", { path: f.path }), { link: true, title: "open the file" })),
      h("span", { class: "side muted" }, `about ${number(f.tokens)} tokens`)))));

  const none = () => h("section", null, h("h2", null, "No instructions found"),
    h("p", { class: "wrap" }, "These files count: CLAUDE.md, AGENTS.md, .cursorrules, .github/copilot-instructions.md, and the Markdown files in .claude/rules/ and .cursor/rules/. Without them there is nothing to take rules from."),
    h("p", { class: "wrap" }, "You can still write a rule yourself."), h("div", { class: "row" }, button("Create Rule", () => ask("createRule"), { primary: true }),
      button("Look Again", () => ask("again"))));

  const request = () => h("section", { "aria-label": "Step 2" }, h("div", { class: "stack" }, h("h2", null, "2. Ask your coding agent"),
    h("p", { class: "wrap" }, "Give your agent this request, in this project. The command prints what to look for and the format. ",
      "The agent writes its drafts to a file, and they show up below."),
    codeBox(state.prompt, { label: "The request" }),
    h("div", { class: "row" }, button("Copy the Request", () => ask("copy", { text: state.prompt }), { primary: !state.exists && !state.claude }),
      state.claude ? button("Start Claude Code With It", () => ask("claude"), { primary: !state.exists, title: "in a terminal, with your own account and settings" }) : null),
    h("p", { class: "muted wrap" }, state.claude
      ? "Claude Code was found on this computer. It starts only when you choose it, in a terminal, with your own account and settings."
      : "Any coding agent that can run a command and write a file will do.")));

  // --- 3: the drafts ---------------------------------------------------------------------------------------------

  function drafts() {
    const file = state.draftsFile;
    const said = !state.exists ? `No drafts yet. When your agent has written ${file}, this page says so.`
      : state.changed ? `The drafts in ${file} changed since the last test.` : state.tested ? `Tested: the drafts in ${file}.` : `The drafts are there: ${file}.`;
    return h("section", { "aria-label": "Step 3" }, h("div", { class: "stack" }, h("h2", null, "3. Test the drafts, and decide"),
      h("p", { class: "wrap" }, "The checker tries each draft on its own examples and on the last 200 commits. Nothing is saved until you accept it."),
      h("p", { class: "wrap" }, h("strong", null, said)),
      h("div", { class: "row" }, button("Test Drafts", () => ask("test"), { primary: state.exists && (!state.tested || state.changed), disabled: !state.exists }),
        state.exists ? button("Open the Drafts File", () => ask("openDrafts")) : null, button("Choose a Drafts File…", () => ask("chooseDrafts"))),
      testing.on ? h("div", { class: "row" }, h("span", null,
        `Testing every draft on its examples and on the last ${testing.commits} commits. This can take a minute.`), button("Cancel", () => ask("cancel"))) : null,
      testing.error ? h("p", { class: "error wrap" }, testing.error) : null, state.tested ? results(state.tested) : null));
  }

  /** @param {any} s */
  function suggestion(s) {
    return h("section", { "data-id": s.id, "aria-label": s.id }, h("div", { class: "stack" }, h("h3", null, s.id),
      h("p", { class: "wrap" }, `"${s.quote}" `, s.source ? ["From ", button(s.source, () => ask("source", { path: s.source }), { link: true, title: "open the file" }), "."] : null),
      s.flags ? h("p", { class: "wrap" }, h("strong", null, "Flags: "), s.flags) : null,
      s.noisy ? h("p", { class: "warn wrap" }, "It would have fired often: look before you keep it. Either the check is too wide, or the project does not follow this rule.") : null,
      s.warnings.map((/** @type {string} */ w) => h("p", { class: "warn wrap" }, w)),
      h("div", null, h("strong", null, "On past commits"), s.evidence.map((/** @type {string} */ e) => h("p", { class: "wrap" }, e))),
      s.examples.length ? h("details", null, h("summary", null, `The newest ${s.examples.length === 1 ? "commit" : `${s.examples.length} commits`} it would have flagged`),
        h("ul", null, s.examples.map((/** @type {any} */ e) => h("li", { class: "wrap" }, e.commit,
          e.hits.map((/** @type {string} */ hit) => h("div", null, h("code", null, hit))))))) : null,
      h("details", null, h("summary", null, "The file it would write"), codeBox(s.text, { label: s.file })),
      refused[s.id] ? h("p", { class: "error wrap" }, `It was not added: ${refused[s.id]}`) : null,
      s.added ? h("p", { class: "row" }, h("strong", null, "In this project now."), button("Open Rule", () => ask("openRule", { id: s.id }), { title: s.id }))
        : h("div", { class: "row" }, button("Accept…", () => ask("accept", { id: s.id }), { title: `${s.id}, on trial` }),
          button("Edit", () => ask("edit", { id: s.id }), { title: s.id }), button("Discard", () => hide(s, true), { title: s.id }))));
  }

  /** @param {any} tested */
  function results(tested) {
    const good = tested.suggestions.filter((/** @type {any} */ s) => !s.problem), bad = tested.suggestions.filter((/** @type {any} */ s) => s.problem);
    const shown = good.filter((/** @type {any} */ s) => !kept.hidden.includes(mark(s))), hidden = good.filter((/** @type {any} */ s) => kept.hidden.includes(mark(s)));
    return h("div", null, h("p", { class: "wrap" }, h("strong", null,
      good.length ? `${good.length} draft${good.length === 1 ? "" : "s"} passed ${good.length === 1 ? "its" : "their"} own examples. ` : "No draft can be offered. "), "These are drafts by your agent, not facts. Read each before you keep it."),
      shown.map(suggestion),
      hidden.length ? h("details", { id: "discarded" }, h("summary", null, `Discarded here: ${hidden.length}`),
        h("ul", { class: "items" }, hidden.map((/** @type {any} */ s) => h("li", null, h("span"), h("span", { class: "name" }, s.id),
        button("Undo", () => hide(s, false), { title: s.id }))))) : null,
      bad.length ? h("section", null, h("h3", null, "Refused by the checker"), h("p", { class: "wrap" }, "Your agent can correct these, and write the file again."),
        h("ul", { class: "items" }, bad.map((/** @type {any} */ s) => h("li", null, icon("warning"), h("span", { class: "name" }, s.id || "(no name)"), h("span"),
        h("span", { class: "more" }, s.problem), s.quote ? h("span", { class: "more muted" }, `"${s.quote}"`) : null)))) : null,
      tested.guidance.length ? h("section", null, h("h3", null, "Rules that stay guidance"), h("p", { class: "wrap" },
        "Your agent says that no check can decide these. Agents go on reading them, and nothing is checked."),
        h("ul", { class: "items" }, tested.guidance.map((/** @type {any} */ g) => h("li", null, icon("info"), h("span", null, `"${g.quote}"`), h("span"),
          h("span", { class: "more muted" }, g.reason || "No reason given."))))) : null);
  }

  // --- the page --------------------------------------------------------------------------------------------------

  /** What an element is called: enough to find its like after the page was drawn again. @param {Element} el */
  const called = (el) => el.getAttribute("aria-label") || el.textContent;

  function draw() {
    if (!state) return;
    const focused = document.activeElement, within = focused?.closest("[data-id]")?.getAttribute("data-id"), name = focused && called(focused);
    const open = new Set([...root.querySelectorAll("details[open]")].map(known));
    fill(root, h("h1", null, "Suggest Checks"),
      h("p", { class: "lead wrap" }, `Turn the rules ${state.project} already wrote for its agents into checks. Tiffin AI has no model: your own coding agent reads the instructions and drafts the checks, the checker tests them, and you decide which to keep.`),
      state.files.length ? [instructions(), request(), drafts()] : none());
    for (const details of root.querySelectorAll("details")) if (open.has(known(details))) details.open = true;
    if (!focused || focused === document.body) return;
    const area = within ? root.querySelector(`[data-id="${CSS.escape(within)}"]`) : root;
    const same = [...(area?.querySelectorAll("button, summary, pre") ?? [])].find((el) => called(el) === name);
    /** @type {HTMLElement | undefined} */ (same)?.focus({ preventScroll: true });
  }
  /** @param {Element} details */
  const known = (details) => details.id || `${details.closest("[data-id]")?.getAttribute("data-id")} ${details.querySelector("summary")?.textContent}`;

  listen({
    state: (m) => {
      const before = state;
      state = m;
      draw();
      if (before && m.exists && (!before.exists || (m.changed && !before.changed))) announce(m.changed ? "The drafts changed. Test them again." : "Your agent's drafts are there. You can test them now.");
    },
    testing: (m) => {
      const ended = testing.on && !m.on;
      testing = { ...testing, ...m };
      draw();
      if (m.on) announce("Testing the drafts…");
      else if (m.error) announce(m.error);
      else if (ended && state?.tested) announce(`Tested. ${state.tested.suggestions.filter((/** @type {any} */ s) => !s.problem).length} of ${state.tested.suggestions.length} drafts can be offered.`);
    },
    refused: (m) => { refused[m.id] = m.error; draw(); announce(`${m.id} was not added: ${m.error}`); },
    added: (m) => { delete refused[m.id]; draw(); announce(`${m.id} was added, on trial.`); },
    failed: (m) => {
      testing = { ...testing, on: false, error: `That did not work: ${m.text}` };
      if (state) draw();
      else fill(root, h("h1", null, "Suggest Checks"), h("p", { class: "error wrap" }, m.text));
      announce(testing.error);
    },
  });
})();
