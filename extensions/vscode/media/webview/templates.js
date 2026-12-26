// @ts-check
// The rule templates: a list to search and filter, each with its example, and the steps to add one. What a template
// says and which files it fits comes from the engine, by way of src/webview/templates.ts.
"use strict";
(() => {
  const root = /** @type {HTMLElement} */ (document.getElementById("app"));
  /** @type {any} */ let model;
  /** What the user chose, kept while the page is hidden. */
  const kept = Object.assign({ search: "", stack: "", kind: "", suggested: false, fresh: false, open: /** @type {string[]} */ ([]) }, host.getState());
  const keep = () => host.setState(kept);
  /** The file of a template that is about to be added, or why there is none. @type {Record<string, any>} */
  const drafts = {};

  const KINDS = /** @type {[string, string][]} */ ([["", "All rule types"], ["grep", "Text on new lines"], ["change", "Another file must change too"]]);

  /** @param {any} t */
  function matches(t) {
    const words = kept.search.toLowerCase().split(/\s+/).filter(Boolean);
    const text = [t.id, t.name, t.description, t.why, t.message, ...t.stacks, ...t.paths].join(" ").toLowerCase();
    return words.every((/** @type {string} */ w) => text.includes(w)) && (!kept.stack || t.stacks.includes(kept.stack)) && (!kept.kind || t.kind === kept.kind)
      && (!kept.suggested || !!t.suggested) && (!kept.fresh || !t.inProject);
  }

  /** @param {string} title @param {{path: string, text: string}[]} files */
  const example = (title, files) => (files.length ? h("div", null, h("h3", null, title), files.map((f) => codeBox(f.text, { label: f.path }))) : null);

  /** @param {any} t */
  function draft(t) {
    const d = drafts[t.id];
    if (!d) return null;
    if (!d.ok) return h("div", { class: "stack", "data-draft": true }, h("p", { class: "error wrap" }, `It can't be added as it is: ${d.error}`),
      h("div", { class: "row" }, button("Customize", () => ask("customize", { id: t.id }), { title: t.name })));
    return h("div", { class: "stack", "data-draft": true }, h("h3", null, `What would be written in ${d.project}`),
      d.none ? h("p", { class: "warn wrap" }, d.none) : null, d.warnings.map((/** @type {string} */ w) => h("p", { class: "warn wrap" }, w)),
      codeBox(d.text, { label: d.path }), h("p", { class: "wrap" }, "It starts on trial: it reports, and blocks nothing. Nothing is written yet."),
      h("div", { class: "row" }, button("Add This Rule…", () => ask("save", { id: t.id }), { primary: !d.none, title: `${t.name}, on trial` }),
        button("Customize", () => ask("customize", { id: t.id }), { title: t.name, primary: !!d.none }),
        button("Not Now", () => { delete drafts[t.id]; redraw(t.id, "add"); }, { title: t.name })));
  }

  /** @param {any} t */
  function card(t) {
    const evidence = t.suggested ? `Suggested here: ${t.suggested}` : t.here;
    const add = t.inProject ? null : h("button", { type: "button", "data-do": "add", on: { click: () => ask("draft", { id: t.id }) },
      "aria-label": `Add to Project: ${t.name}` }, "Add to Project");
    const more = h("details", { open: kept.open.includes(t.id) }, h("summary", { "aria-label": `Preview: ${t.name}` }, "Preview"), h("div", { class: "stack" },
      h("p", { class: "wrap" }, t.does), t.why ? h("p", { class: "wrap" }, h("strong", null, "Why: "), t.why) : null,
      h("p", { class: "wrap" }, h("strong", null, "Files it is about: "), h("code", null, t.paths.join(", ") || "any file")),
        t.limits ? h("p", { class: "wrap" }, h("strong", null, "Good to know: "), t.limits) : null,
      h("div", { class: "split" }, example("A change that breaks it", t.violation), example("The same change, put right", t.correction))));
    more.addEventListener("toggle", () => {
      kept.open = kept.open.filter((/** @type {string} */ id) => id !== t.id).concat(more.open ? [t.id] : []);
      keep();
    });
    return h("section", { "data-id": t.id, "aria-label": t.name }, h("div", { class: "stack" },
      h("div", { class: "row between" }, h("h2", null, t.name), h("span", { class: "row" }, t.stacks.map((/** @type {string} */ s) => h("span", { class: "badge" }, s)))),
      h("p", { class: "wrap" }, t.description), t.inProject ? h("p", { class: "wrap" }, "Already in this project as ",
        button(t.inProject, () => ask("open", { id: t.id }), { link: true, title: "open the rule" }), ".") : evidence ? h("p", { class: "muted wrap" }, evidence) : null,
      more, h("div", { class: "row" }, button("Test", () => ask("test", { id: t.id }), { title: `${t.name}, in the playground` }),
        button("Customize", () => ask("customize", { id: t.id }), { title: t.name }), add), draft(t)));
  }

  const list = h("div"), none = h("p", { class: "hidden" }, "No template matches. Clear a filter, or create a rule of your own.");
  const total = h("p", { class: "muted", role: "status" });

  /** Draw one template again, and keep the keyboard where it was. @param {string} id @param {string} [focus] */
  function redraw(id, focus) {
    const old = list.querySelector(`[data-id="${CSS.escape(id)}"]`), t = model.templates.find((/** @type {any} */ x) => x.id === id);
    if (!old || !t) return;
    const next = card(t), had = old.contains(document.activeElement) ? called(/** @type {Element} */ (document.activeElement)) : "";
    old.replaceWith(next);
    if (had && !focus) {
      const same = [...next.querySelectorAll("button, summary, pre")].find((el) => called(el) === had) || next.querySelector("button");
      /** @type {HTMLElement | null} */ (same)?.focus({ preventScroll: true });
    }
    if (focus) /** @type {HTMLElement | null} */ (next.querySelector(`[data-do="${focus}"]`) || next.querySelector("button"))?.focus();
    return next;
  }

  function show() {
    const some = model.templates.filter(matches);
    fill(list, some.map(card));
    none.classList.toggle("hidden", some.length > 0);
    const text = some.length === model.templates.length ? `${some.length} templates` : `${some.length} of ${model.templates.length} templates`;
    if (total.textContent !== text) total.textContent = text;
  }

  /** What an element is called: enough to find its like after the page was drawn again. @param {Element} el */
  const called = (el) => el.id || el.getAttribute("aria-label") || el.textContent;

  /** @param {any} m */
  function draw(m) {
    const focused = document.activeElement, within = focused?.closest("[data-id]")?.getAttribute("data-id"), name = focused && called(focused);
    model = m;
    const search = h("input", { type: "search", id: "search", value: kept.search, placeholder: "Such as console.log, migration or Python",
      on: { input: () => { kept.search = search.value; changed(); } } });
    const stacks = [...new Set(m.templates.flatMap((/** @type {any} */ t) => t.stacks))].sort();
    if (kept.stack && !stacks.includes(kept.stack)) kept.stack = "";
    /** @param {string} id @param {[string, string][]} options @param {"stack" | "kind"} key */
    const choice = (id, options, key) => {
      const el = h("select", { id, on: { change: () => { kept[key] = el.value; changed(); } } },
        options.map(([value, label]) => h("option", { value, selected: value === kept[key] }, label)));
      return el;
    };
    /** @param {string} label @param {"suggested" | "fresh"} key */
    const only = (label, key) => {
      const el = h("input", { type: "checkbox", id: `only-${key}`, checked: kept[key], on: { change: () => { kept[key] = el.checked; changed(); } } });
      return h("label", { class: "plain row" }, el, label);
    };
    if (!m.project) kept.suggested = kept.fresh = false;
    fill(root, h("h1", null, "Rule Templates"), h("p", { class: "lead wrap" },
      "Rules that many projects want, each tested with the example it shows. Try one, change it, or add it on trial."),
      m.ready ? null : h("div", { class: "row" }, h("span", { class: "muted wrap" },
        m.open ? `${m.open} is not set up yet. You can look at the templates and test them; adding one needs a project that is set up.`
          : "No folder is open. You can look at the templates and test them."),
      m.open ? button("Set Up This Project", () => ask("setup")) : null),
      h("div", { class: "stack" }, h("div", { class: "cards" }, field("Search", search), field("Technology",
        choice("stack", [["", "All technologies"], ...stacks.map((/** @type {any} */ s) => /** @type {[string, string]} */ ([s, s]))], "stack")),
        field("Rule type", choice("kind", KINDS, "kind"))),
      m.project ? h("div", { class: "row" }, only("Suggested here: files match", "suggested"), only("Not in this project", "fresh")) : null,
      h("div", { class: "row between" }, total, button("Open the Playground", () => ask("playground"), { link: true }))), none, list);
    show();
    if (!focused || focused === document.body) return;
    const area = within ? list.querySelector(`[data-id="${CSS.escape(within)}"]`) : root;
    const same = [...(area?.querySelectorAll("button, input, select, summary, pre") ?? [])].find((el) => called(el) === name);
    /** @type {HTMLElement | undefined} */ (same)?.focus({ preventScroll: true });
  }

  const later_ = later(() => show(), 150);
  function changed() {
    keep();
    later_();
  }

  listen({
    templates: draw,
    drafted: (m) => {
      if (!model) return;
      drafts[m.id] = m;
      const card = redraw(m.id);
      const next = /** @type {HTMLElement | null} */ (card?.querySelector("[data-draft] button"));
      next?.scrollIntoView({ block: "nearest" });
      announce(m.ok ? `This is the file that would be written: ${m.path}. ${[m.none, ...m.warnings].join(" ")}` : `It can't be added as it is: ${m.error}`);
    },
    added: (m) => {
      delete drafts[m.id];
      redraw(m.id);
      announce(`Added on trial: ${m.path}`);
    },
    failed: (m) => {
      if (!model) fill(root, h("h1", null, "Rule Templates"), h("p", { class: "error wrap" }, m.text));
      announce(`That did not work: ${m.text}`);
    },
  });
})();
