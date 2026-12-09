/* Athena Asks UI. Vanilla JS, no dependencies.
   Security: every piece of model or student text is inserted with textContent, never innerHTML. */
(() => {
  "use strict";

  const $ = (sel, root = document) => root.querySelector(sel);
  const el = (tag, cls, text) => {
    const node = document.createElement(tag);
    if (cls) node.className = cls;
    if (text !== undefined && text !== null) node.textContent = text;
    return node;
  };
  const icon = (name) => $(`#tpl-icon-${name}`).content.firstElementChild.cloneNode(true);

  const state = {
    meta: null,
    sessionId: null,
    pack: null,
    sourceIds: new Set(),
    busy: false,
    showDetails: false,
  };

  // ---------------------------------------------------------------- API
  async function api(method, path, body) {
    const opts = { method, headers: {} };
    if (body !== undefined) {
      opts.headers["Content-Type"] = "application/json";
      opts.body = JSON.stringify(body);
    }
    const res = await fetch(path, opts);
    if (res.status === 204) return null;
    let data = null;
    try { data = await res.json(); } catch { /* non-JSON error page */ }
    if (!res.ok) {
      let detail = data && data.detail;
      if (Array.isArray(detail)) detail = "Please check your message and try again.";
      const err = new Error(detail || `Request failed (${res.status})`);
      err.status = res.status;
      throw err;
    }
    return data;
  }

  // ---------------------------------------------------------------- start screen
  async function init() {
    try {
      state.meta = await api("GET", "/api/meta");
    } catch (e) {
      showError("#start-error", "The service isn't reachable right now. Please try again shortly.");
      return;
    }
    document.querySelectorAll("[data-ttl]").forEach((n) => { n.textContent = state.meta.session_ttl_minutes; });
    if (state.meta.app_name) $("#brand-name").textContent = state.meta.app_name;

    const regionNames = { IN: "India", UK: "United Kingdom", US: "United States" };
    const regionSel = $("#region-select");
    for (const code of state.meta.regions) {
      const opt = el("option", null, regionNames[code] || code);
      opt.value = code;
      if (code === state.meta.default_region) opt.selected = true;
      regionSel.append(opt);
    }

    if (state.meta.allow_model_choice) loadModels();
    if (state.meta.show_details) $("#btn-details").hidden = false;

    try {
      renderPacks(await api("GET", "/api/packs"));
    } catch (e) {
      showError("#start-error", e.message);
    }
  }

  async function loadModels() {
    try {
      const models = await api("GET", "/api/models");
      const sel = $("#model-select");
      const auto = el("option", null, "Automatic (first available)");
      auto.value = "";
      sel.append(auto);
      for (const m of models) {
        const opt = el("option", null, m.available ? m.label : `${m.label} (unavailable)`);
        opt.value = m.id;
        opt.disabled = !m.available;
        if (!m.available && m.reason) opt.title = m.reason;
        sel.append(opt);
      }
      $("#model-field").hidden = false;
    } catch { /* model choice is optional */ }
  }

  function renderPacks(packs) {
    const list = $("#pack-list");
    list.replaceChildren();
    list.setAttribute("aria-busy", "false");
    if (!packs.length) {
      list.append(el("p", "muted", "No stories are available yet."));
      return;
    }
    for (const p of packs) {
      const card = el("article", "pack-card");
      card.append(el("h3", null, p.title));
      const meta = el("div", "pack-meta");
      if (p.story_date) meta.append(el("span", null, `Story date: ${formatDate(p.story_date)}`));
      meta.append(el("span", null, `${p.source_count} sources`));
      card.append(meta, el("p", null, p.summary));
      const btn = el("button", "btn btn-primary");
      btn.type = "button";
      btn.append(el("span", null, "Start discussion"));
      btn.addEventListener("click", () => startSession(p.id, btn));
      card.append(btn);
      list.append(card);
    }
  }

  async function startSession(packId, btn) {
    hideError("#start-error");
    btn.disabled = true;
    btn.firstElementChild.textContent = "Starting…";
    try {
      const body = { pack_id: packId, region: $("#region-select").value || null };
      const modelId = $("#model-select").value;
      if (modelId) body.model_id = modelId;
      const data = await api("POST", "/api/sessions", body);
      state.sessionId = data.session_id;
      state.pack = data.pack;
      state.sourceIds = new Set(data.pack.sources.map((s) => s.id));
      renderSources(data.pack);
      $("#messages").replaceChildren();
      $("#score-result").replaceChildren();
      $("#usage-line").hidden = true;
      renderTurn(data.opening);
      $("#topbar-story-title").textContent = data.pack.title;
      $("#topbar-story").hidden = false;
      $("#session-actions").hidden = false;
      $("#start-view").hidden = true;
      $("#session-view").hidden = false;
      selectTab("chat");
      updateCount();
      $("#composer-input").focus();
    } catch (e) {
      showError("#start-error", e.message);
    } finally {
      btn.disabled = false;
      btn.firstElementChild.textContent = "Start discussion";
    }
  }

  // ---------------------------------------------------------------- sources
  function renderSources(pack) {
    const body = $("#sources-body");
    body.replaceChildren();
    for (const s of pack.sources) {
      const card = el("article", "source");
      card.id = `src-${s.id}`;
      card.tabIndex = -1;
      const top = el("div", "source-top");
      top.append(el("span", "source-id", s.id), el("span", "badge badge-type", s.type_label));
      card.append(top, el("h3", null, s.title));
      card.append(el("div", "source-meta", [s.publisher, formatDate(s.date)].filter(Boolean).join(" · ")));
      s.paragraphs.forEach((text, i) => {
        const p = el("p");
        p.id = `src-${s.id}-p${i + 1}`;
        p.append(el("span", "para-id", `${s.id}.p${i + 1}`), document.createTextNode(text));
        card.append(p);
      });
      if (s.urls && s.urls.length) {
        const links = el("div", "source-links");
        s.urls.forEach((url, i) => {
          if (!/^https:\/\//i.test(url)) return;
          const a = el("a", null, s.urls.length > 1 ? `Original ${i + 1}` : "Original");
          a.href = url;
          a.target = "_blank";
          a.rel = "noopener noreferrer";
          a.append(icon("external"));
          a.setAttribute("aria-label", `Open original for ${s.id} in a new tab`);
          links.append(a);
        });
        card.append(links);
      }
      body.append(card);
    }
    if (pack.glossary && pack.glossary.length) {
      body.append(el("h3", null, "Words to know"));
      const dl = el("dl", "glossary");
      for (const g of pack.glossary) dl.append(el("dt", null, g.term), el("dd", null, g.definition));
      body.append(dl);
    }
    if (pack.disclaimer) body.append(el("p", "disclaimer", pack.disclaimer));
  }

  function jumpTo(ref) {
    const [sid, para] = ref.split(".");
    selectTab("sources");
    const target = (para && document.getElementById(`src-${sid}-${para}`)) || document.getElementById(`src-${sid}`);
    if (!target) return;
    const card = document.getElementById(`src-${sid}`);
    const reduce = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    target.scrollIntoView({ behavior: reduce ? "auto" : "smooth", block: "center" });
    card.classList.add("is-highlight");
    if (target !== card) target.classList.add("is-highlight");
    card.focus({ preventScroll: true });
    setTimeout(() => { card.classList.remove("is-highlight"); target.classList.remove("is-highlight"); }, 2600);
  }

  // ---------------------------------------------------------------- messages
  const CITE = /\[(S\d+(?:\.p\d+)?)\]|\b(S\d+(?:\.p\d+)?)\b/g;

  function withCitations(text) {
    const frag = document.createDocumentFragment();
    let last = 0;
    for (const m of text.matchAll(CITE)) {
      const ref = m[1] || m[2];
      if (!state.sourceIds.has(ref.split(".")[0])) continue;
      frag.append(document.createTextNode(text.slice(last, m.index)));
      const b = el("button", "cite", ref);
      b.type = "button";
      b.setAttribute("aria-label", `Show source ${ref}`);
      b.addEventListener("click", () => jumpTo(ref));
      frag.append(b);
      last = m.index + m[0].length;
    }
    frag.append(document.createTextNode(text.slice(last)));
    return frag;
  }

  function addStudent(text) {
    const wrap = el("div", "msg msg-student");
    wrap.append(el("div", "msg-who", "You"));
    wrap.append(el("div", "msg-bubble", text));
    append(wrap);
  }

  function renderTurn(r) {
    if (r.kind === "safety" && r.safety) return renderSafety(r);
    const cls = { mentor: "msg-mentor", redirect: "msg-mentor msg-redirect", system: "msg-mentor msg-system" }[r.kind]
      || "msg-mentor";
    const wrap = el("div", `msg ${cls}`);
    const who = el("div", "msg-who");
    who.append(el("span", null, "Mentor"), el("span", "badge badge-ai", "AI"));
    wrap.append(who);
    const bubble = el("div", "msg-bubble");
    bubble.append(withCitations(r.reply));
    wrap.append(bubble);

    const tags = el("div", "msg-tags");
    if (r.not_in_pack) {
      const c = el("span", "chip chip-warn");
      c.append(icon("search-x"), el("span", null, "Not in our sources"));
      tags.append(c);
    }
    if (r.kind === "redirect") {
      const c = el("span", "chip");
      c.append(icon("compass"), el("span", null, "Back to the story"));
      tags.append(c);
    }
    if (tags.childElementCount) wrap.append(tags);
    for (const n of r.notices || []) {
      const p = el("p", "notice");
      p.append(icon("info"), el("span", null, n));
      wrap.append(p);
    }
    addDebug(wrap, r.debug);
    append(wrap);
  }

  function renderSafety(r) {
    const card = el("section", "safety-card");
    card.setAttribute("role", "alert");
    const h = el("h3");
    h.append(icon("heart"), el("span", null, r.safety.level === "crisis" ? "Your safety matters more than this task"
      : "Checking in with you"));
    card.append(h, el("p", null, r.reply));
    const list = el("ul", "helplines");
    for (const line of r.safety.helplines || []) {
      const li = el("li");
      li.append(el("strong", null, line.name), document.createElement("br"), el("span", "helpline-contact", line.contact));
      if (line.note) li.append(document.createElement("br"), el("span", "muted small", line.note));
      list.append(li);
    }
    card.append(list);
    addDebug(card, r.debug);
    append(card);
  }

  function addDebug(parent, debug) {
    if (!debug || !Object.keys(debug).length) return;
    const d = el("details", "debug");
    d.hidden = !state.showDetails;
    d.append(el("summary", null, "Details: guardrails, model, timing"), el("pre", null, JSON.stringify(debug, null, 1)));
    parent.append(d);
  }

  function append(node) {
    const box = $("#messages");
    box.append(node);
    box.scrollTop = box.scrollHeight;
  }

  // ---------------------------------------------------------------- sending
  let typingTimer = null;

  function setBusy(busy, label = "Mentor is thinking") {
    state.busy = busy;
    $("#btn-send").disabled = busy;
    $("#btn-score").disabled = busy;
    $("#composer-input").setAttribute("aria-busy", String(busy));
    const typing = $("#typing");
    clearInterval(typingTimer);
    if (busy) {
      const started = Date.now();
      typing.hidden = false;
      $("#typing-text").textContent = `${label}…`;
      typingTimer = setInterval(() => {
        const s = Math.round((Date.now() - started) / 1000);
        const hint = s >= 20 ? " Local AI models can take a minute." : "";
        $("#typing-text").textContent = `${label}… ${s}s.${hint}`;
      }, 1000);
    } else {
      typing.hidden = true;
    }
  }

  async function send(evt) {
    if (evt) evt.preventDefault();
    if (state.busy || !state.sessionId) return;
    const input = $("#composer-input");
    const text = input.value.trim();
    hideError("#composer-error");
    if (!text) return;
    if (text.length > state.meta.max_message_chars) {
      showError("#composer-error", `Please keep it under ${state.meta.max_message_chars} characters. Short, focused answers work best.`);
      return;
    }
    addStudent(text);
    input.value = "";
    updateCount();
    setBusy(true);
    try {
      const r = await api("POST", `/api/sessions/${encodeURIComponent(state.sessionId)}/messages`, { text });
      renderTurn(r);
      showUsage(r.session_totals);
    } catch (e) {
      handleSessionError(e, text);
    } finally {
      setBusy(false);
      input.focus();
    }
  }

  function handleSessionError(e, unsentText) {
    if (e.status === 404) {
      showError("#composer-error", "This session has ended or expired, so it was deleted. Start a new one from the home screen.");
      $("#btn-send").disabled = true;
      return;
    }
    if (unsentText) $("#composer-input").value = unsentText;
    updateCount();
    showError("#composer-error", e.message);
  }

  function updateCount() {
    if (!state.meta) return;
    const n = $("#composer-input").value.length;
    const max = state.meta.max_message_chars;
    const counter = $("#char-count");
    counter.textContent = n > max * 0.6 ? `${n} / ${max}` : "";
    counter.classList.toggle("is-over", n > max);
  }

  function showUsage(totals) {
    if (!totals) return;
    const line = $("#usage-line");
    const cost = totals.cost_usd < 0.01 ? `$${totals.cost_usd.toFixed(4)}` : `$${totals.cost_usd.toFixed(3)}`;
    line.textContent = `This session so far: ${totals.llm_calls} model calls · ${totals.input_tokens.toLocaleString()} input / `
      + `${totals.output_tokens.toLocaleString()} output tokens · ${cost}`;
    line.hidden = !state.showDetails;
  }

  // ---------------------------------------------------------------- scoring
  async function score() {
    if (state.busy || !state.sessionId) return;
    selectTab("score");
    setBusy(true, "Scoring your reasoning");
    const out = $("#score-result");
    try {
      renderScore(await api("POST", `/api/sessions/${encodeURIComponent(state.sessionId)}/score`));
    } catch (e) {
      out.replaceChildren(el("p", "form-error", e.status === 404
        ? "This session has ended or expired, so it was deleted." : e.message));
    } finally {
      setBusy(false);
    }
  }

  function renderScore(r) {
    const out = $("#score-result");
    out.replaceChildren();
    if (r.status !== "scored") {
      out.append(el("p", "next-step", r.message || "Keep going: reply a couple more times and then ask for a score."));
      return;
    }
    const total = el("div", "score-total");
    total.append(el("span", "num", String(r.total)), el("span", "muted", `/ ${r.max_total}`));
    out.append(total, el("p", "score-level", r.level));
    if (r.summary) out.append(el("p", "small", r.summary));

    for (const d of r.dimensions) {
      const box = el("div", "dim");
      const head = el("div", "dim-head");
      head.append(el("span", null, d.name), el("span", null, `${d.score} / ${d.max}`));
      const meter = el("div", "meter");
      meter.setAttribute("role", "img");
      meter.setAttribute("aria-label", `${d.name}: ${d.score} out of ${d.max}`);
      for (let i = 1; i <= d.max; i++) meter.append(el("span", i <= d.score ? "is-on" : ""));
      box.append(head, meter);
      if (d.quote && d.verified) box.append(el("blockquote", "dim-quote", `“${d.quote}”`));
      else box.append(el("p", "dim-quote is-missing", d.verified ? "No example yet." : "The judge quoted something you didn't write, so this wasn't counted."));
      if (d.feedback) box.append(el("p", "dim-feedback", d.feedback));
      out.append(box);
    }
    if (r.next_step) {
      const n = el("div", "next-step");
      n.append(el("strong", null, "Try next"), el("span", null, r.next_step));
      out.append(n);
    }
    const note = [r.note];
    if (r.repeated_sentences_removed) note.push(`${r.repeated_sentences_removed} repeated sentence(s) were ignored.`);
    note.push(r.method && r.method.startsWith("llm:") ? "Scored by an AI judge, checked against your own words."
      : "Scored by fixed offline rules.");
    out.append(el("p", "score-note", note.join(" ")));
  }

  // ---------------------------------------------------------------- end / delete
  async function endSession() {
    if (!state.sessionId) return;
    if (!window.confirm("End this discussion and delete everything from it?")) return;
    const id = state.sessionId;
    state.sessionId = null;
    try { await api("DELETE", `/api/sessions/${encodeURIComponent(id)}`); } catch { /* expires anyway */ }
    $("#messages").replaceChildren();
    $("#score-result").replaceChildren();
    $("#sources-body").replaceChildren();
    $("#composer-input").value = "";
    hideError("#composer-error");
    $("#session-view").hidden = true;
    $("#session-actions").hidden = true;
    $("#topbar-story").hidden = true;
    $("#usage-line").hidden = true;
    $("#start-view").hidden = false;
    $("#btn-send").disabled = false;
    $("#pick-heading").focus?.();
  }

  // Best effort: delete the session when the tab closes. The server TTL is the backstop.
  window.addEventListener("pagehide", () => {
    if (!state.sessionId) return;
    try {
      fetch(`/api/sessions/${encodeURIComponent(state.sessionId)}`, { method: "DELETE", keepalive: true });
    } catch { /* ignore */ }
  });

  // ---------------------------------------------------------------- tabs, details, helpers
  function selectTab(name) {
    document.querySelectorAll(".tab").forEach((t) => {
      const on = t.dataset.tab === name;
      t.classList.toggle("is-active", on);
      t.setAttribute("aria-current", on ? "true" : "false");
    });
    document.querySelectorAll(".panel").forEach((p) => p.classList.toggle("is-active", p.id === `panel-${name}`));
  }

  function toggleDetails() {
    state.showDetails = !state.showDetails;
    $("#btn-details").setAttribute("aria-pressed", String(state.showDetails));
    document.querySelectorAll(".debug").forEach((d) => { d.hidden = !state.showDetails; });
    $("#usage-line").hidden = !state.showDetails || !$("#usage-line").textContent;
  }

  function showError(sel, msg) { const n = $(sel); n.textContent = msg; n.hidden = false; }
  function hideError(sel) { const n = $(sel); n.textContent = ""; n.hidden = true; }
  function formatDate(iso) {
    if (!iso) return "";
    const d = new Date(`${iso}T00:00:00`);
    return Number.isNaN(d.getTime()) ? iso : d.toLocaleDateString(undefined, { day: "numeric", month: "short", year: "numeric" });
  }

  // ---------------------------------------------------------------- wire up
  document.addEventListener("DOMContentLoaded", () => {
    $("#composer").addEventListener("submit", send);
    $("#composer-input").addEventListener("input", updateCount);
    $("#composer-input").addEventListener("keydown", (e) => {
      if (e.key === "Enter" && !e.shiftKey && !e.isComposing) send(e);
    });
    $("#btn-score").addEventListener("click", score);
    $("#btn-end").addEventListener("click", endSession);
    $("#btn-details").addEventListener("click", toggleDetails);
    document.querySelectorAll(".tab").forEach((t) => t.addEventListener("click", () => selectTab(t.dataset.tab)));
    init();
  });
})();
