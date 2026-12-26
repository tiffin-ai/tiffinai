// @ts-check
// Shared by every Tiffin AI page. Builds elements from text: nothing from a project, a rule or an agent is ever markup.
"use strict";

/** @type {any} */
const host = /** @type {any} */ (window).acquireVsCodeApi();

/** Ask the extension something. @param {string} type @param {object} [more] */
function ask(type, more = {}) {
  host.postMessage({ type, ...more });
}

/** An element. Props: `class`, `on` ({event: listener}), `data`, attributes; `true` sets an empty one, `false` none.
 * @param {string} tag @param {Record<string, any> | null} [props] @param {...any} children @returns {any} */
function h(tag, props, ...children) {
  const el = document.createElement(tag);
  for (const [key, value] of Object.entries(props || {})) {
    if (value === undefined || value === null || value === false) continue;
    if (key === "on") for (const [event, listener] of Object.entries(value)) el.addEventListener(event, listener);
    else if (key === "class") el.className = value;
    else if (key === "value") /** @type {any} */ (el).value = value;
    else if (key === "checked" || key === "disabled" || key === "selected" || key === "open" || key === "indeterminate") /** @type {any} */ (el)[key] = !!value;
    else el.setAttribute(key, value === true ? "" : String(value));
  }
  put(el, ...children);
  return el;
}

/** Add children: elements, texts, lists of them; nothing for null, undefined and false. @param {Element} el @param {...any} children */
function put(el, ...children) {
  for (const child of children.flat(Infinity)) {
    if (child === null || child === undefined || child === false) continue;
    el.append(child instanceof Node ? child : document.createTextNode(String(child)));
  }
  return el;
}

/** Replace what an element holds. @param {Element} el @param {...any} children */
function fill(el, ...children) {
  el.replaceChildren();
  return put(el, ...children);
}

const SHAPES = /** @type {Record<string, string>} */ ({
  good: "M8 1.5a6.5 6.5 0 1 0 0 13 6.5 6.5 0 0 0 0-13Zm3.3 4.8-4 4.2-2.6-2.4",
  problem: "M8 1.5a6.5 6.5 0 1 0 0 13 6.5 6.5 0 0 0 0-13ZM5.6 5.6l4.8 4.8m0-4.8-4.8 4.8",
  warning: "M8 2 1.6 13.5h12.8L8 2Zm0 4.2v3.6m0 1.6v.4",
  neutral: "M8 1.5a6.5 6.5 0 1 0 0 13 6.5 6.5 0 0 0 0-13ZM5 8h6",
  info: "M8 1.5a6.5 6.5 0 1 0 0 13 6.5 6.5 0 0 0 0-13Zm0 5.7v4M8 4.6v.4",
});

/** A small picture for a state. It is hidden from screen readers: a word next to it says the same.
 * @param {string} state */
function icon(state) {
  const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  svg.setAttribute("viewBox", "0 0 16 16");
  svg.setAttribute("class", `icon is-${state}`);
  svg.setAttribute("aria-hidden", "true");
  const path = document.createElementNS("http://www.w3.org/2000/svg", "path");
  path.setAttribute("d", SHAPES[state] || SHAPES.neutral);
  for (const [k, v] of Object.entries({ fill: "none", stroke: "currentColor", "stroke-width": "1.3", "stroke-linecap": "round", "stroke-linejoin": "round" })) path.setAttribute(k, v);
  svg.append(path);
  return svg;
}

/** @param {string} label @param {() => void} run @param {{primary?: boolean, link?: boolean, title?: string, disabled?: boolean, id?: string}} [o] */
function button(label, run, o = {}) {
  return h("button", { type: "button", class: o.primary ? "primary" : o.link ? "link" : "", title: o.title, "aria-label": o.title ? `${label}: ${o.title}` : undefined, disabled: o.disabled, id: o.id, on: { click: run } }, label);
}

let ids = 0;
/** A labelled control with help and room for an error. @param {string} label @param {any} control @param {string} [help] */
function field(label, control, help) {
  const id = control.id || `f${++ids}`;
  control.id = id;
  const note = help ? h("div", { class: "help muted", id: `${id}-help` }, help) : null;
  const problem = h("div", { class: "error hidden", id: `${id}-error` });
  control.setAttribute("aria-describedby", [note && note.id, problem.id].filter(Boolean).join(" "));
  const box = h("div", { class: "field" }, h("label", { for: id }, label), note, control, problem);
  /** @param {string} text "" when it is right */
  box.say = (text) => {
    control.setAttribute("aria-invalid", text ? "true" : "false");
    problem.classList.toggle("hidden", !text);
    problem.textContent = text;
  };
  return box;
}

/** Code with a label and a copy button. `lines`: numbers to show, or true to count from 1; `mark`: lines to point out, with why.
 * @param {string} text @param {{label?: string, lineNumbers?: boolean, mark?: Record<number, string>}} [o] */
function codeBox(text, o = {}) {
  const pre = h("pre", { tabindex: "0", role: "region", "aria-label": o.label || "Code" });
  if (o.lineNumbers || o.mark) {
    text.split("\n").forEach((line, i) => {
      const said = o.mark && o.mark[i + 1];
      put(pre, h("span", { class: said ? "line marked" : "line" }, h("span", { class: "n", "aria-hidden": "true" }, i + 1), line, said ? h("span", { class: "said" }, `  ← ${said}`) : null), "\n");
    });
  } else put(pre, text);
  return h("div", { class: "codebox" }, h("div", { class: "bar" }, h("span", null, o.label || ""), button("Copy", () => ask("copy", { text }), { title: o.label || "this text", link: true })), pre);
}

/** Tell people who use a screen reader what changed. @param {string} text */
function announce(text) {
  const live = document.getElementById("live");
  if (live) live.textContent = live.textContent === text ? `${text} ` : text;
}

/** Run ``run`` once calls stop coming for ``ms``. @param {() => void} run @param {number} ms */
function later(run, ms) {
  /** @type {any} */ let timer;
  return () => { clearTimeout(timer); timer = setTimeout(run, ms); };
}

/** Listen to the extension: one handler for each type of message. Says that the page is ready. @param {Record<string, (m: any) => void>} handlers */
function listen(handlers) {
  const known = new Map(Object.entries(handlers)); // a Map has no names of its own, as an object does ("constructor")
  window.addEventListener("message", (event) => {
    const m = event.data || {}, handler = known.get(m.type);
    if (m.type === "copied") announce("Copied");
    else if (typeof handler === "function") handler(m);
  });
  ask("ready");
}
