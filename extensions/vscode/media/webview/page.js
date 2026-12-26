// @ts-check
// Draws a PageModel (src/webview/page.ts).
"use strict";
/* global h, put, fill, icon, button, codeBox, announce, listen, ask */

const root = /** @type {HTMLElement} */ (document.getElementById("app"));

/** @param {any} a */
const action = (a) => {
  const el = button(a.label, () => ask("action", { id: a.id, arg: a.arg || "" }), { primary: a.primary, title: a.title });
  el.dataset.key = `${a.id} ${a.title || a.arg || ""}`;
  return el;
};
/** The button that had the focus last: drawing the page again must not send a keyboard user back to its top. */
let focused = "";
root.addEventListener("focusin", (e) => { focused = (e.target instanceof HTMLElement && e.target.dataset.key) || ""; });
/** @param {any[]} [actions] */
const actions = (actions) => (actions && actions.length ? h("div", { class: "row" }, actions.map(action)) : null);

/** @param {any} b */
function block(b) {
  switch (b.type) {
    case "text": return h("p", { class: b.muted ? "muted wrap" : "wrap" }, b.text);
    case "list": return h(b.ordered ? "ol" : "ul", null, b.items.map((/** @type {string} */ i) => h("li", { class: "wrap" }, i)));
    case "code": return codeBox(b.text, b);
    case "actions": return actions(b.actions);
    case "empty": return h("div", null, h("h3", null, b.title), h("p", { class: "wrap" }, b.text), actions(b.actions));
    case "stats": return h("dl", { class: "stats" }, b.items.map((/** @type {any} */ s) => h("div", null, h("dt", null, s.label), h("dd", { class: s.state ? `is-${s.state}` : "" }, s.value), s.note ? h("dd", { class: "note", style: undefined }, s.note) : null)));
    case "table": return h("div", { class: "table", tabindex: "0", role: "region", "aria-label": b.columns.join(", ") }, h("table", null,
      h("thead", null, h("tr", null, b.columns.map((/** @type {string} */ c, /** @type {number} */ i) => h("th", { scope: "col", class: (b.numeric || []).includes(i) ? "num" : "" }, c)))),
      h("tbody", null, b.rows.map((/** @type {any[]} */ r) => h("tr", { "data-text": r.join(" ").toLowerCase() }, r.map((c, i) => h("td", { class: (b.numeric || []).includes(i) ? "num" : "wrap" }, typeof c === "number" ? c.toLocaleString("en-US") : c)))))));
    case "rows": return h("ul", { class: "items" }, b.rows.map((/** @type {any} */ r) => h("li", { "data-text": [r.label, r.stateText, r.detail, r.meta, r.hint].join(" ").toLowerCase() },
      r.state ? icon(r.state) : h("span", null), h("div", null, h("span", { class: "name" }, r.label), r.stateText ? h("span", null, ` · ${r.stateText}`) : null), h("div", { class: "side" }, r.meta || ""),
      r.detail ? h("div", { class: "more wrap" }, r.detail) : null, r.hint ? h("div", { class: "more wrap" }, r.hint) : null, r.actions && r.actions.length ? h("div", { class: "more" }, actions(r.actions)) : null)));
    default: return null;
  }
}

/** Whether someone opened or closed a section: kept while the page is drawn again. @type {Record<string, boolean>} */
const opened = {};

/** @param {any} s */
function section(s) {
  const head = [h("h2", null, s.title), s.badge ? [" ", h("span", { class: "badge" }, s.badge)] : null];
  const body = [s.note ? h("p", { class: "muted wrap" }, s.note) : null, s.blocks.map(block)];
  if (s.collapsed === undefined) return h("section", null, h("div", { class: "row" }, head), body);
  const open = s.title in opened ? opened[s.title] : !s.collapsed;
  const details = h("details", { open }, h("summary", null, head), body);
  details.addEventListener("toggle", () => { opened[s.title] = details.open; });
  return h("section", null, details);
}

/** @param {any} model */
function draw(model) {
  const sections = model.sections.map(section);
  const none = h("p", { class: "hidden", role: "status" }, "Nothing matches.");
  const filter = model.filter ? h("input", { type: "search", placeholder: model.filter, "aria-label": model.filter, on: { input: () => {
    const wanted = filter.value.trim().toLowerCase();
    let shown = 0;
    for (const el of root.querySelectorAll("[data-text]")) {
      const match = !wanted || (el.getAttribute("data-text") || "").includes(wanted);
      el.classList.toggle("hidden", !match);
      shown += match ? 1 : 0;
      if (wanted && match) el.closest("details")?.setAttribute("open", "");
    }
    none.classList.toggle("hidden", shown > 0);
  } } }) : null;
  const old = /** @type {HTMLInputElement | null} */ (root.querySelector("input[type=search]"));
  fill(root, h("h1", null, model.title), model.lead ? h("p", { class: "lead wrap" }, model.lead) : null,
    model.state ? h("p", { class: `row is-${model.state.state}` }, icon(model.state.state), h("strong", null, model.state.text)) : null, actions(model.actions), filter, none, sections);
  if (old && filter && old.value) {
    filter.value = old.value;
    filter.dispatchEvent(new Event("input"));
  }
  if (focused && document.activeElement === document.body) {
    for (const el of root.querySelectorAll("button")) if (el.dataset.key === focused) { el.focus(); break; }
  }
  if (model.state) announce(model.state.text);
}

listen({
  page: (m) => draw(m.model),
  failed: (m) => announce(`That did not work: ${m.text}`),
});
