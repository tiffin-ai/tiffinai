// @ts-check
// The agent session's page. Draws what src/session/turns.ts sends (its ToPage), as text: what an agent wrote is never
// markup. It keeps only what someone typed and which long answers they opened.
"use strict";
/* global h, put, fill, icon, button, codeBox, announce, listen, ask */

(() => {
  /** @param {string} id @returns {any} */
  const get = (id) => document.getElementById(id);
  const log = get("log"), prompt = get("prompt"), send = get("send"), stop = get("stop"), auto = get("auto"), retry = get("retry"), latest = get("latest");
  const working = get("working"), status = get("status"), problem = get("problem"), label = get("for");

  const MAC = /Mac/i.test(navigator.userAgent);
  get("keys").textContent = `${MAC ? "Cmd" : "Ctrl"}+Enter sends`;

  /** @type {any} */ let bar = { project: "", auto: true, elapsed: null, stopping: false, retry: false, claude: true, limit: 50000 };
  /** @type {any[]} */ let items = [];
  let place = 0, conversation = 0; // which project is shown, and which conversation of it
  let dropped = false;
  let started = 0; // when the running request began, by this page's clock
  /** The elements of the items shown. @type {Map<number, any>} */
  const drawn = new Map();
  /** Long answers someone opened. @type {Set<string>} */
  const opened = new Set();
  /** What was typed for the other projects. @type {Map<number, string>} */
  const drafts = new Map();

  // --- scrolling: follow the conversation only while its end is in view -----------------------------------------------

  let following = true;
  // In a low view the page scrolls as a whole (session.css): two bars inside one another can't be used with a wheel.
  const low = window.matchMedia("(max-height: 420px)");
  const pane = () => /** @type {HTMLElement} */ (low.matches ? document.scrollingElement || document.documentElement : log);
  const atEnd = () => pane().scrollHeight - pane().scrollTop - pane().clientHeight < 30;
  const toEnd = () => { pane().scrollTop = pane().scrollHeight; following = true; latest.classList.add("hidden"); showStatus(); };
  const scrolled = () => { following = atEnd(); if (following) { latest.classList.add("hidden"); showStatus(); } };
  log.addEventListener("scroll", scrolled);
  document.addEventListener("scroll", scrolled);
  new ResizeObserver(() => { if (following && items.length) pane().scrollTop = pane().scrollHeight; }).observe(log);

  /** Change what is shown without moving what is being read. @param {() => void} change */
  function keeping(change) {
    const follow = following;
    change();
    if (follow) toEnd();
    else {
      latest.classList.remove("hidden");
      showStatus();
    }
  }

  // --- the conversation -----------------------------------------------------------------------------------------------

  /** @param {any} part */
  function drawPart(part) {
    if (part.type === "text") return h("p", { class: "said" }, part.text);
    if (part.type === "tools") return h("p", { class: "tools" }, "Used ", part.tools.map((/** @type {any} */ t) => (t.times > 1 ? `${t.name} ×${t.times}` : t.name)).join(", "));
    const name = part.lang ? `Code (${part.lang})` : "Code";
    const box = codeBox(part.text, { label: part.cut ? `${name}, its first lines` : name });
    if (part.cut) box.querySelector("button").remove(); // a copy must be the whole block
    return box;
  }

  /** Draw parts into a box, and leave alone what did not change: someone may be selecting text in it. @param {any} box @param {any[]} parts */
  function drawParts(box, parts) {
    const old = box.known || [];
    const now = parts.map((part, i) => { const key = JSON.stringify(part); return old[i] && old[i].key === key ? old[i] : { key, el: drawPart(part) }; });
    now.forEach(({ el }, i) => {
      const there = box.childNodes[i];
      if (!there) box.append(el);
      else if (there !== el) box.replaceChild(el, there);
    });
    while (box.childNodes.length > now.length) box.lastChild.remove();
    box.known = now;
  }

  /** @param {number} n */
  const linesOf = (n) => `${n.toLocaleString("en-US")} ${n === 1 ? "line" : "lines"}`;

  /** @param {any} item @param {any} el */
  function drawAnswer(item, el) {
    const key = `${conversation}:${item.id}`;
    const whole = !item.fold || opened.has(key);
    /** @param {boolean} open */
    const turn = (open) => () => {
      if (open) opened.add(key);
      else opened.delete(key);
      drawAnswer(item, el);
      el.focus({ preventScroll: true });
      if (!open) el.scrollIntoView({ block: "nearest" });
      following = atEnd();
    };
    const all = () => button("Show all", turn(true), { link: true, title: linesOf(item.fold.lines) });
    if (!el.body) {
      el.top = h("div");
      el.body = h("div");
      el.bottom = h("div");
      el.copy = h("span");
      fill(el, h("header", null, h("h2", null, "Claude Code"), el.copy), el.top, el.body, el.bottom);
    }
    fill(el.copy, item.done && item.text ? button("Copy", () => ask("copy", { text: item.text }), { link: true, title: "the whole answer" }) : null);
    fill(el.top, !whole && item.fold.before ? h("div", { class: "folded" }, `${linesOf(item.fold.before)} before this`, all()) : null);
    drawParts(el.body, whole ? item.parts : item.fold.shown);
    fill(el.bottom,
      !whole && item.fold.after ? h("div", { class: "folded" }, `${linesOf(item.fold.after)} more`, all()) : null,
      whole && item.fold ? h("div", { class: "folded" }, button("Show less", turn(false), { link: true, title: "of this answer" })) : null,
      item.truncated ? h("p", { class: "tools" }, "The rest of this answer is too long to show here.") : null);
  }

  /** @param {any} item @param {any} [el] the element it has */
  function draw(item, el) {
    if (item.kind === "agent") {
      const mine = el || h("article", { class: "item agent", tabindex: "-1", "aria-label": "Claude Code" });
      drawAnswer(item, mine);
      return mine;
    }
    if (item.kind === "you") {
      return h("article", { class: "item you", "aria-label": "You" },
        h("header", null, h("h2", null, "You"), button("Use again", () => { prompt.value = item.text; typed(); prompt.focus(); }, { link: true, title: "put this request in the box" })),
        h("p", { class: "said", tabindex: item.text.length > 600 ? "0" : undefined }, item.text)); // a long one scrolls
    }
    const act = item.action === "override" ? button("Send Anyway", () => submit(item.prompt, true), { title: "go over your budget for this request" })
      : item.action === "stronger" ? button("Try Anyway", () => { ask("escalate", { override: true }); prompt.focus(); toEnd(); }, { title: "go over your budget for this request" })
      : item.action === "terminal" ? button("Open Claude Code in a Terminal", () => ask("terminal")) : null;
    const plain = item.tone === "neutral"; // no picture for what is only said
    return h("div", { class: plain ? "item note plain" : "item note" }, plain ? null : icon(item.tone), h("p", { class: "said" }, item.text), act ? h("div", { class: "row" }, act) : null);
  }

  /** What this is, before the first request. */
  function welcome() {
    return h("div", { class: "start" },
      h("h2", null, "Ask Claude Code about this project"),
      h("p", null, "Optional and experimental. Rules, checks and findings work without it."),
      bar.claude ? null : h("div", { class: "warn" }, "Claude Code was not found on this computer. This view needs it, installed and signed in. If you just installed it, restart VS Code.",
        h("div", { class: "row" }, h("a", { href: "https://claude.com/claude-code" }, "Get Claude Code"), button("Look Again", () => { looking = true; ask("ready"); }))),
      h("ul", null,
        h("li", null, "Each request runs Claude Code on this project. It can read and edit files here, within its own permissions."),
        h("li", null, "Requests, and what Claude Code reads for them, go to Anthropic through Claude Code. Nothing is sent before you choose Send."),
        h("li", null, "It can't ask you for permission in the middle of a request. What would need it is refused and listed."),
        h("li", null, "Tiffin AI recommends a model for each request, within your limits. A model is shown as used only once Claude Code confirms it."),
        h("li", null, "Chats you started elsewhere, in Claude Code, Codex or Cursor, can't be controlled from here."),
        h("li", null, "The conversation is shown until this window closes; Tiffin AI saves none of it. Claude Code keeps its own history.")),
      button("Start Claude Code in a Terminal", () => ask("terminal"), { title: "it can ask for your permission there" }));
  }

  let looking = false; // someone asked to look for Claude Code again: say what came of it

  function drawAll() {
    drawn.clear();
    fill(log, dropped ? h("p", null, "Earlier messages are no longer shown.") : null, items.some((i) => i.kind === "you") ? null : welcome());
    for (const item of items) {
      const el = draw(item);
      drawn.set(item.id, el);
      log.append(el);
    }
  }

  // --- the request ----------------------------------------------------------------------------------------------------

  /** The box grows with what is typed, up to 40% of the view, and then scrolls. */
  function typed() {
    prompt.style.height = "auto";
    prompt.style.height = `${prompt.scrollHeight + 2}px`;
    const long = prompt.value.length > bar.limit;
    problem.textContent = long ? `This has ${prompt.value.length.toLocaleString("en-US")} characters; a request can have ${bar.limit.toLocaleString("en-US")}. Put the long part in a file and name the file.` : "";
    problem.classList.toggle("hidden", !long);
    prompt.setAttribute("aria-invalid", String(long));
    send.disabled = bar.elapsed !== null || long || !prompt.value.trim();
  }

  /** @param {string} text @param {boolean} override */
  function submit(text, override) {
    if (bar.elapsed !== null || !text.trim() || text.length > bar.limit) return;
    ask("send", { prompt: text, override });
    if (prompt.value.trim() === text.trim()) prompt.value = ""; // it comes back if it is not answered
    typed();
    prompt.focus();
    toEnd();
  }

  send.addEventListener("click", () => submit(prompt.value.trim(), false));
  prompt.addEventListener("input", typed);
  prompt.addEventListener("keydown", (/** @type {KeyboardEvent} */ e) => {
    if (e.key !== "Enter" || !(e.ctrlKey || e.metaKey) || e.isComposing) return;
    e.preventDefault();
    submit(prompt.value.trim(), false);
  });
  const halt = () => { ask("stop"); prompt.focus(); };
  stop.addEventListener("click", halt);
  document.addEventListener("keydown", (e) => { if (e.key === "Escape" && !e.isComposing && bar.elapsed !== null && !bar.stopping) halt(); });
  retry.addEventListener("click", () => { ask("escalate"); prompt.focus(); toEnd(); });
  auto.addEventListener("change", () => ask("auto", { on: auto.checked }));
  latest.addEventListener("click", () => { toEnd(); log.focus({ preventScroll: true }); });
  window.addEventListener("resize", typed);

  // --- progress: only the time, since nothing else is known -----------------------------------------------------------

  /** @param {number} ms */
  function time(ms) {
    const s = Math.max(0, Math.floor(ms / 1000));
    return s < 60 ? `${s} s` : `${Math.floor(s / 60)} min ${s % 60} s`;
  }

  function showStatus() {
    const busy = bar.elapsed !== null;
    working.textContent = busy ? `${bar.stopping ? "Stopping" : "Working"}… ${time(Date.now() - started)}` : "";
    status.classList.toggle("hidden", !busy && latest.classList.contains("hidden"));
  }
  setInterval(() => { if (bar.elapsed !== null) showStatus(); }, 1000);

  /** @param {any} next */
  function showBar(next) {
    const was = bar;
    bar = next;
    const busy = bar.elapsed !== null;
    if (busy) started = Date.now() - bar.elapsed;
    label.textContent = bar.project ? `Request for ${bar.project}` : "Request";
    prompt.placeholder = "What should Claude Code do or explain?";
    const leaving = document.activeElement === stop || document.activeElement === retry;
    stop.classList.toggle("hidden", !busy);
    stop.disabled = bar.stopping;
    retry.classList.toggle("hidden", busy || !bar.retry);
    auto.checked = bar.auto;
    auto.disabled = busy;
    typed();
    showStatus();
    if (leaving) prompt.focus(); // the button that had the focus is gone
    if (busy && was.elapsed === null) announce("Working");
    else if (busy && bar.stopping && !was.stopping) announce("Stopping");
  }

  listen({
    state: (m) => {
      if (m.place !== place) {
        drafts.set(place, prompt.value);
        prompt.value = drafts.get(m.place) || "";
        place = m.place;
      }
      if (m.conversation !== conversation) following = true;
      conversation = m.conversation;
      const at = pane().scrollTop, follow = following, reading = log.contains(document.activeElement);
      items = m.items;
      dropped = m.dropped;
      showBar(m.bar);
      drawAll();
      // The welcome is read from its start, a conversation from its end, or from where someone was reading.
      if (!items.length) pane().scrollTop = 0;
      else if (follow) toEnd();
      else pane().scrollTop = at;
      if (reading && document.activeElement === document.body) log.focus({ preventScroll: true }); // what had the focus was drawn again
      if (looking) announce(bar.claude ? "Claude Code was found" : "Claude Code was not found");
      looking = false;
    },
    items: (m) => {
      keeping(() => {
        for (const item of m.items) {
          const at = items.findIndex((i) => i.id === item.id);
          if (at < 0) items.push(item);
          else items[at] = item;
          if (at < 0 && item.kind === "you" && !drawn.size) fill(log); // the welcome has been read
          const old = drawn.get(item.id);
          const el = draw(item, old);
          if (!old) log.append(el);
          else if (old !== el) old.replaceWith(el);
          drawn.set(item.id, el);
        }
      });
    },
    bar: (m) => showBar(m.bar),
    draft: (m) => {
      if (prompt.value.trim()) return; // something new is being written: "Use again" brings the old one back
      prompt.value = m.text;
      typed();
    },
    say: (m) => announce(m.text),
    focus: () => prompt.focus(),
  });
})();
