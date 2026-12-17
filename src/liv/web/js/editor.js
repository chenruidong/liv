// The editor: one slide on a scaled stage, a filmstrip, speaker notes, lint, and every edit as one op to the server.
import { renderSlide, applyStep, measureSlide, elementMap, drawnRect, settle, isOn, PAGE_W, PAGE_H, esc, fileUrl, textStyle, bulletStyle } from "/web/js/render.js";
import { mountSlideWidgets, unmountSlideWidgets } from "/web/js/widgets.js";

import { objectHandles, editableObject, equalSpacing, hud, hideHud, isLine } from "./canvas.js";
import { navigation } from "./navigation.js";
import { formatPanel } from "./format.js";
import { objectCommands, layerMoves } from "./object-commands.js";
import { initAgentChat } from "./chat.js";
import { initAnimationPane, canStep } from "./animation.js";

const initial = JSON.parse(document.getElementById("liv-data").textContent) || {};
const $ = (id) => document.getElementById(id);
const TALK_TEMPLATES = ["title", "figure", "agenda", "text", "appendix", "free"];
const WEEKLY_TEMPLATES = ["last-week", "this-week", "overview", "point", "summary", "free"];
const weekly = () => S.deck.kind === "weekly";
const templates = () => weekly() ? WEEKLY_TEMPLATES : TALK_TEMPLATES;
const PT = 0.75;                                         // px -> pt

let S = {                                                 // editor state
  payload: initial, deck: initial.deck || { slides: [], theme: {} }, rev: initial.rev || 0,
  slideId: (initial.state && initial.state.slide) || null, step: (initial.state && initial.state.step) || null,
  sel: null, editing: null, interacting: null, scale: 1, measured: {}, lintLocal: [], lintPop: null, seenMessages: initial.rev || 0, thumbCache: {},
  drag: null, pendingNotes: null, multi: null, lintPane: false, lintMark: null,
};
const chan = ("BroadcastChannel" in window) ? new BroadcastChannel("liv") : null;
// What Claude sees: the server's record of the selection (`liv sel` and the prompt hook read it; CONTRACT §3).
// Only the page the user is using writes it, when they select something; the chip in the top bar shows it.
const TAB = "t" + Math.random().toString(36).slice(2, 10);       // this page, in that record
const LINK = { seen: initial.state || {}, open: !!initial.state_open, acted: 0, sent: 0, picked: false, posting: null };

// ------------------------------------------------------------------------------------------------- server ---
async function post(url, body, opts = {}) {
  const r = await fetch(url, {
    method: "POST",
    headers: { "Content-Type": "application/json", "X-Liv": "1" },
    body: JSON.stringify(body || {}),
    ...(opts.keepalive ? { keepalive: true } : {}),
  });
  let j; try { j = await r.json(); } catch { j = { ok: false, error: `HTTP ${r.status}` }; }
  if (j && typeof j === "object" && !("status" in j)) j.status = r.status;
  return j;
}
// The editor shows no status messages: an edit that worked says nothing (the slide shows it, and ⌘Z or Undo in the
// top bar takes it back), and neither does a key that did nothing. Only a failure is a toast, red, with the server's
// reason (a stale `expect`, a 409, a broken deck.yaml). Callers' `{ toastText: false }` is left from when a notice could be asked for.
async function op(o) {
  const run = (S.commit || Promise.resolve()).then(() => post("/api/op", o))
    .then(r => { if (r && r.ok) S.committed = Math.max(S.committed || 0, r.rev || 0); return r; });
  S.commit = run.catch(() => {});
  const res = await run;
  if (!res.ok) { toast(res.error || "that did not work", "error"); return res; }
  return res;
}
// a text's edit is written in order, and an undo waits for it, so Esc and Ctrl-Z at once back out that very edit (an op
// the server has answered but not yet pushed back counts as something to undo: S.committed is its revision)
function commit(o) {
  const run = (S.commit || Promise.resolve()).then(() => post("/api/op", o))
    .then(r => { if (r && r.ok) S.committed = Math.max(S.committed || 0, r.rev || 0); return r; });
  S.commit = run.catch(() => {});
  return run;
}
// with nothing to undo (the button is disabled) ⌘Z / ⌃Z does nothing; a refusal (deck.yaml changed since) is a toast
async function undo() {
  const run = (S.commit || Promise.resolve()).then(async () => {
    if (!S.payload.can_undo && !((S.committed || 0) > S.rev)) return null;
    const r = await post("/api/undo");
    if (r && r.ok) S.committed = Math.max(S.committed || 0, r.rev || 0);
    return r;
  });
  S.commit = run.catch(() => {});
  const r = await run;
  if (r && !r.ok) toast(r.error, "error");
}
async function redo() {
  const run = (S.commit || Promise.resolve()).then(async () => {
    if (!S.payload.can_redo) return null;
    const r = await post("/api/redo");
    if (r && r.ok) S.committed = Math.max(S.committed || 0, r.rev || 0);
    return r;
  });
  S.commit = run.catch(() => {});
  const r = await run;
  if (r && !r.ok) toast(r.error, "error");
}

let eventSource = null;
let reconnectTimer = null;
let pageClosing = false;
let sseLost = false;
function connect() {
  if (pageClosing) return;
  clearTimeout(reconnectTimer);
  reconnectTimer = null;
  const es = new EventSource(`/events?tab=${TAB}`);
  eventSource = es;
  es.addEventListener("deck", (ev) => {
    const reconnected = sseLost;
    sseLost = false;
    $("conn").className = "";
    receive(JSON.parse(ev.data));
    if (reconnected && agentChat) agentChat.refresh();
  });
  es.addEventListener("state", (ev) => { const d = JSON.parse(ev.data); seeState(d.state, d.open, true); });
  es.addEventListener("agent", (ev) => { if (agentChat) agentChat.update(JSON.parse(ev.data)); });
  es.onerror = () => {
    if (pageClosing) return;
    sseLost = true;
    $("conn").className = "off";
    es.close();
    if (eventSource === es) eventSource = null;
    reconnectTimer = setTimeout(connect, 1500);
  };
}

function receive(payload) {
  const prevSlide = current();
  const prevFile = S.payload && S.payload.file;
  const fileChanged = Boolean(prevFile && payload.file && prevFile !== payload.file);
  const hadSlideSel = !fileChanged && nav.hasSelection();
  if (fileChanged) {
    S.slideId = null; S.step = 1; S.sel = null; S.multi = null;
    S.measured = {}; S.interacting = null; S.lintLocal = []; S.lintPop = null; S.lintMark = null;
    S.thumbCache = {}; S.cropKey = null; S.editing = null;
    S.renderedSlideId = null; S.renderedSig = null;
    S.pendingSelection = null; S.pendingSlides = null; S.pendingEdit = null; S.zoom = null;
    S.seenMessages = 0;
    const pdfLink = $("pdf");
    if (pdfLink) { pdfLink.hidden = true; pdfLink.removeAttribute("href"); }
  }
  S.payload = payload; S.deck = payload.deck; S.rev = payload.rev;
  if (S.interacting) {
    const [isid, ieid] = S.interacting.split("/");
    const cur = S.deck.slides.find(s => s.id === isid);
    const iel = cur && elementMap(cur)[ieid];
    if (!cur || !iel || iel.kind !== "html" || iel.locked || payload.untrusted) S.interacting = null;
  }
  // the server's log of changes (an op, an undo, a write by Claude or another editor, a save, an export) is not shown: only errors and explicit notices (e.g. auto-import completion)
  for (const m of payload.messages || []) {
    if (m.rev > S.seenMessages && m.kind === "error") toast(m.text, "error");
    else if (m.rev > S.seenMessages && m.kind === "notice") toast(m.text, "info");
  }
  S.seenMessages = Math.max(S.seenMessages, payload.rev);
  if (!current()) {
    const vis = S.deck.slides || [];
    const idx = !fileChanged && prevSlide ? Math.min(prevSlide.index, vis.length - 1) : 0;
    const nextSlide = vis.length ? vis[idx] : null;
    S.slideId = nextSlide ? nextSlide.id : null;
    S.step = lastStepOf(nextSlide); S.sel = null;
    if (hadSlideSel && S.slideId) nav.selectSlide(S.slideId);
    else nav.clearSelection();
  } else if (fileChanged) {
    nav.clearSelection();
  }
  seeState(payload.state, payload.state_open, true);
  renderAll();
  if (S.pendingSlides) {
    const ids = S.pendingSlides;
    S.pendingSlides = null;
    selectSlidesAfter(ids);
  }
  if (S.pendingSelection) {
    const {sid, ids} = S.pendingSelection;
    S.pendingSelection = null;
    selectAfter(sid, ids);
  }
}

// ------------------------------------------------------------------------------------------------- helpers ---
const current = () => S.deck.slides.find(s => s.id === S.slideId) || null;
const lastStepOf = (slide) => (slide && slide.steps) || 1;
const theme = () => S.deck.theme || {};
const budgets = () => theme().budgets || {};
const floorFor = (slide, el) => el && el.role === "annotation" ? (theme().annotation_floor || 14)
  : slide && slide.template === "appendix" ? (theme().appendix_floor || 14) : (theme().floor || 18);
// The server's findings plus the overflow ones the editor measured itself, minus those the server has repeated since
// (the same slide, element and rule), so a finding is counted, dotted and listed once.
function lintAll() {
  const server = S.payload.lint || [], have = new Set(server.map(l => `${l.slide}|${l.el}|${l.rule}`));
  return server.concat(S.lintLocal.filter(l => !have.has(`${l.slide}|${l.el}|${l.rule}`)));
}
const lintFor = (sid) => lintAll().filter(l => l.slide === sid);
const words = (t) => (t || "").trim().split(/\s+/).filter(Boolean).length;
const selected = () => { const s = current(); if (!s || !S.sel) return null; return elementMap(s)[S.sel] || null; };
// Several elements at once (a drag across empty stage, or Shift-click): S.multi = {slide, ids}, two or more of the
// slide's top-level elements in slide order, while S.sel is null (so the inspector and the one-element keys rest).
// What can join: an element without a parent (a body line stands for its box), with a box or two end points; not the
// page number and not the template's guidance.
const groupable = (el) => !!el && !el.locked && !el.parent && !el.hint && (!!el.box || el.kind === "line" || el.kind === "arrow");
function multi() {                                        // the multi-selection's elements as the slide has them now
  const s = current(); if (!s || !S.multi || S.multi.slide !== s.id) return [];
  const map = elementMap(s); return S.multi.ids.map(id => map[id]).filter(Boolean);
}

const picks = () => multi().length ? multi() : selected() ? [selected()] : [];
function selectAfter(sid, ids) {
  if (current()?.id !== sid) return;
  if (ids.every(id => elementMap(current())[id])) selectMany(ids);
  else S.pendingSelection = {sid, ids};
}
function selectSlidesAfter(ids) {
  if (!ids || !ids.length) return;
  const have = new Set((S.deck.slides || []).map(s => s.id));
  if (ids.every(id => have.has(id))) nav.selectSlides(ids);
  else S.pendingSlides = ids;
}
const CLIP_TAG = "__liv_clipboard__";
let localClip = null;
const deckKey = () => S.payload?.deck_key || S.payload?.file || "";
function makeClipId() {
  if (crypto?.randomUUID) return crypto.randomUUID();
  return `clip-${Date.now()}-${Math.random().toString(36).slice(2, 10)}`;
}
function parseClipEnvelope(text) {
  if (!text || text[0] !== "{") return null;
  try {
    const obj = JSON.parse(text);
    if (obj && obj[CLIP_TAG] === 1 && (obj.kind === "slides" || obj.kind === "elements")) return obj;
  } catch {}
  return null;
}
function copyToClipboard({ isCut = false, clipboardData = null, forceSlides = false } = {}) {
  const slide = current();
  if (!slide) return false;
  const elements = forceSlides ? [] : picks();
  if (elements.length) {
    const copied = commands.snapshotElements(elements);
    if (!copied.length) return false;
    const clipId = makeClipId();
    const env = {
      [CLIP_TAG]: 1, id: clipId, kind: "elements",
      deck_key: deckKey(), source_slide_id: slide.id, was_cut: isCut, items: copied,
    };
    localClip = env;
    const raw = JSON.stringify(env);
    if (clipboardData) clipboardData.setData("text/plain", raw);
    else navigator.clipboard?.writeText(raw).catch(() => {});
    const assets = commands.collectElementAssets(copied);
    const stagePromise = post("/api/clipboard/copy", {
      id: clipId, kind: "elements", source_slide_id: slide.id, was_cut: isCut, items: copied, assets,
    }, { keepalive: true }).catch(() => ({ ok: false }));
    if (isCut && copied.length === elements.length && elements.every(e => !e.locked)) {
      const doRemove = () => (multi().length ? removeMany() : removeSelected());
      if (assets.length) stagePromise.then(() => doRemove());
      else doRemove();
    }
    return true;
  }
  if (isCut && !forceSlides && !nav.hasSelection()) return false;
  const list = nav.targets();
  if (!list.length) return false;
  const slideIds = list.map(s => s.id);
  const clipId = makeClipId();
  const env = {
    [CLIP_TAG]: 1, id: clipId, kind: "slides",
    deck_key: deckKey(), slide_ids: slideIds, was_cut: isCut,
  };
  localClip = env;
  const raw = JSON.stringify(env);
  if (clipboardData) clipboardData.setData("text/plain", raw);
  else navigator.clipboard?.writeText(raw).catch(() => {});
  const stagePromise = post("/api/clipboard/copy", {
    id: clipId, kind: "slides", slide_ids: slideIds, was_cut: isCut,
  }, { keepalive: true }).catch(() => ({ ok: false }));
  if (isCut) {
    const cutRun = (S.commit || Promise.resolve()).then(async () => {
      const staged = await stagePromise;
      if (!staged?.ok) { toast(staged?.error || "Could not cut slide", "error"); return; }
      const total = (S.deck.slides || []).length;
      if (list.length >= total) {
        toast("Copied slide(s); a deck must keep at least one slide");
        return;
      }
      const r = await post("/api/op", list.map(s => ({ op: "remove_slide", slide: s.id })));
      if (r && r.ok) S.committed = Math.max(S.committed || 0, r.rev || 0);
      else if (r && !r.ok) toast(r.error || "Could not cut slide", "error");
    });
    S.commit = cutRun.catch(() => {});
  }
  return true;
}
async function pasteFromEnvelope(env) {
  if (!env) return false;
  if (env.kind === "slides") {
    const t = nav.targets();
    const after = t.length ? t[t.length - 1].id : (current()?.id || null);
    const run = (S.commit || Promise.resolve())
      .then(() => post("/api/clipboard/paste", { clip_id: env.id || null, after }))
      .then(r => { if (r && r.ok) S.committed = Math.max(S.committed || 0, r.rev || 0); return r; });
    S.commit = run.catch(() => {});
    const r = await run;
    if (!r || !r.ok) { toast(r?.error || "Could not paste slide", "error"); return false; }
    if (r.slide_ids?.length) selectSlidesAfter(r.slide_ids);
    return true;
  }
  if (env.kind === "elements") {
    const sameDeck = !env.deck_key || env.deck_key === deckKey();
    const items = env.items || [];
    let assetMap = null;
    if (!sameDeck && env.id && commands.collectElementAssets(items).length) {
      const imp = await post("/api/clipboard/import-assets", { clip_id: env.id });
      if (imp && imp.ok && imp.map) assetMap = imp.map;
    }
    await commands.pasteElements(items, {
      sourceDeckKey: env.deck_key || null,
      sourceSlideId: env.source_slide_id || null,
      wasCut: !!env.was_cut,
      clipId: env.id || null,
      assetMap,
    });
    return true;
  }
  return false;
}
async function pasteFromClipboard() {
  try {
    if (navigator.clipboard?.readText) {
      const txt = await navigator.clipboard.readText();
      const env = parseClipEnvelope(txt);
      if (env) return pasteFromEnvelope(env);
    }
  } catch {}
  const t = nav.targets();
  const after = t.length ? t[t.length - 1].id : (current()?.id || null);
  const run = (S.commit || Promise.resolve())
    .then(() => post("/api/clipboard/paste", { clip_id: null, after }))
    .then(r => { if (r && r.ok && r.rev) S.committed = Math.max(S.committed || 0, r.rev || 0); return r; });
  S.commit = run.catch(() => {});
  const r = await run;
  if (r && r.ok) {
    if (r.kind === "slides") {
      if (r.slide_ids?.length) selectSlidesAfter(r.slide_ids);
      return true;
    }
    if (r.kind === "elements") {
      await commands.pasteElements(r.items || [], {
        sourceDeckKey: r.source_deck_key || null,
        sourceSlideId: r.source_slide_id || null,
        wasCut: !!r.was_cut,
        clipId: r.id || null,
        assetMap: r.map || null,
      });
      return true;
    }
  }
  if (localClip) return pasteFromEnvelope(localClip);
  return false;
}
const commands = objectCommands({current, picks, selectMany, selectAfter, groupable, op,
  duplicateSlides:() => action("duplicate"), remove:() => multi().length ? removeMany() : removeSelected(),
  step:() => S.step, boxOf:(el) => elBox(el, current()), theme, deckKey, agenda:() => S.deck?.agenda || [],
  onCopy:() => copyToClipboard({ isCut: false }),
  onCut:() => copyToClipboard({ isCut: true }),
  onPaste:() => pasteFromClipboard()});
const isCropping = () => { const s = current(), e = selected(); return !!(s && e && e.kind === "image" && S.cropKey === `${s.id}/${e.id}`); };
function toggleCrop() {
  const s = current(), e = selected();
  if (!s || !e || e.kind !== "image" || e.locked) { S.cropKey = null; return; }
  const key = `${s.id}/${e.id}`;
  S.cropKey = S.cropKey === key ? null : key;
  renderOverlay(s); renderInspector();
}
function extraHandles(slide, elements) {
  objectHandles({overlay:$("overlay"), slide, theme:theme(), step:S.step, scale:S.scale, elements, op, redraw:renderSlideView, snap, cropping: elements.length === 1 && isCropping()});
}

function toast(text, kind = "info", action = null) {
  if (!text) return;
  const el = document.createElement("div");
  el.className = "toast" + (kind === "error" ? " error" : "");
  el.innerHTML = `<span>${esc(text)}</span>`;
  if (action) { const b = document.createElement("button"); b.textContent = action.label; b.onclick = () => { el.remove(); action.run(); }; el.appendChild(b); }
  $("toasts").appendChild(el);
  setTimeout(() => el.remove(), kind === "error" ? 9000 : 4500);
  while ($("toasts").children.length > 4) $("toasts").firstElementChild.remove();
}

// -------------------------------------------------------------------------------------------------- render ---
function renderAll() {
  renderBar(); renderFilm(); renderLiteSlides(); renderSlideView(); renderSide(); nav.layers(); anim.render(); nav.refreshFind();
}

function editorTabTitle(deck) {
  const first = deck && Array.isArray(deck.slides) ? deck.slides[0] : null;
  const raw = first && first.title != null ? String(first.title) : "";
  const title = raw.replace(/\s+/g, " ").trim();
  return title ? `${title} - Liv` : "Liv";
}

function renderBar() {
  const p = S.payload, meta = S.deck.meta || {}, isHtml = p.storage === "html";
  document.title = editorTabTitle(S.deck);
  $("deck-title").textContent = meta.title || p.filename || (p.dir || "").split("/").pop() || "";
  const dirtyBadge = $("dirty-badge");
  if (dirtyBadge) {
    dirtyBadge.hidden = !isHtml;
    if (isHtml) {
      if (p.importing) { dirtyBadge.textContent = "Importing…"; dirtyBadge.className = "pill is-dirty"; }
      else if (p.error) { dirtyBadge.textContent = "Error"; dirtyBadge.className = "pill is-conflict"; }
      else if (p.external_conflict) { dirtyBadge.textContent = "Changed on disk"; dirtyBadge.className = "pill is-conflict"; }
      else if (p.dirty) { dirtyBadge.textContent = "• Edited"; dirtyBadge.className = "pill is-dirty"; }
      else { dirtyBadge.textContent = "Saved"; dirtyBadge.className = "pill"; }
      dirtyBadge.title = p.file || "";
    }
  }
  const git = p.git;
  const status = $("status");
  if (isHtml) {
    if (p.importing) { status.textContent = "importing…"; status.className = "pill warn"; }
    else if (p.error) { status.textContent = "deck has an error"; status.className = "pill bad"; }
    else { status.textContent = p.filename || "HTML deck"; status.className = "pill quiet"; }
  } else if (p.error) { status.textContent = "deck.yaml has an error"; status.className = "pill bad"; }
  else if (git) { status.textContent = git.changed ? `unsaved · ${git.branch}` : `saved · ${git.branch} @ ${git.head}`; status.className = "pill " + (git.changed ? "warn" : "ok"); }
  else { status.textContent = "not in git"; status.className = "pill quiet"; }
  status.title = p.file || "";
  renderLintCount();
  $("undo").disabled = !p.can_undo; $("redo").disabled = !p.can_redo;
  if (isHtml) {
    $("save").disabled = false;
    $("save").classList.toggle("is-dirty", !!p.dirty);
    $("save").title = "Save to HTML (⌘S)";
  } else {
    $("save").disabled = !git;
    $("save").classList.remove("is-dirty");
    $("save").title = "Commit deck.yaml to git (⌘S)";
  }
  const rDot = $("remote-dot"), rBtn = $("remote-btn");
  if (rDot) {
    rDot.classList.toggle("is-ready", !!p.remote_configured);
    rDot.classList.toggle("is-off", !p.remote_configured);
  }
  if (rBtn) rBtn.title = p.remote_configured ? "Phone remote configured (R)" : "Phone remote (R)";
  const recBanner = $("recovery-banner");
  if (recBanner) {
    const rec = isHtml ? p.recovery : null;
    recBanner.hidden = !rec;
    if (rec) {
      const opsText = rec.ops != null ? ` (${rec.ops} edit${rec.ops === 1 ? "" : "s"})` : "";
      $("recovery-msg").textContent = `Unsaved edits found from ${rec.at || "an earlier session"}${opsText}.`;
    }
  }
  const confBanner = $("conflict-banner");
  if (confBanner) {
    const conf = isHtml && !!p.external_conflict;
    confBanner.hidden = !conf;
    if (conf) $("conflict-msg").textContent = `${p.filename || "This file"} changed on disk while you have unsaved edits.`;
  }
  const trustBanner = ensureTrustBanner();
  if (trustBanner) {
    trustBanner.hidden = !p.untrusted;
  }
  const importBanner = $("import-banner");
  if (importBanner) {
    importBanner.hidden = !p.importing;
    if (p.importing) $("import-msg").textContent = p.importing.status || `Importing ${p.importing.filename || "presentation"}…`;
  }
  const banner = $("banner");
  banner.hidden = !!p.importing || (!p.error && !(p.findings || []).length);
  banner.textContent = p.error ? `${isHtml ? "deck" : "deck.yaml"} does not load: ${p.error}\nThe slides below are the last version that did; fix the file (or undo) and they follow.`
    : (p.findings || []).map(f => `${f.level}: ${f.slide ? f.slide + ": " : ""}${f.message}${f.line ? ` (line ${f.line})` : ""}`).join("\n");
}

function thumbKey(slide) { return JSON.stringify(slide) + "|" + JSON.stringify(lintFor(slide.id).map(l => l.level)); }

function renderFilm() {
  const box = $("thumbs"), slides = S.deck.slides;
  while (box.children.length > slides.length) box.lastElementChild.remove();
  slides.forEach((slide, k) => {
    let el = box.children[k];
    if (!el) {
      el = document.createElement("div"); el.className = "thumb"; el.draggable = true;
      el.innerHTML = `<div class="mini"><div class="stage"></div></div><div class="cap"></div>`;
      box.appendChild(el);
    }
    el.dataset.id = slide.id; el.dataset.index = k;
    el.classList.toggle("selected", nav.chosen.has(slide.id) && nav.chosen.has(S.slideId));
    el.classList.toggle("active", slide.id === S.slideId);
    el.classList.toggle("hidden-slide", !!slide.hidden);
    const key = thumbKey(slide);
    if (S.thumbCache[k] !== key) {
      const stage = el.querySelector(".stage");
      stage.innerHTML = ""; const sec = renderSlide(slide, theme(), slide.steps || 1, { thumb: true }); stage.appendChild(sec); settle(sec, slide);
      const lint = lintFor(slide.id), lvl = lint.some(l => l.level === "error") ? "error" : lint.some(l => l.level === "warning") ? "warning" : "";
      el.querySelector(".cap").innerHTML = `<b>${slide.number ?? "–"}</b><span>${esc(slide.id)}</span>${(slide.steps || 1) > 1 ? `<span>·${slide.steps} steps</span>` : ""}${lvl ? `<span class="dot ${lvl}" title="${lint.length} lint finding(s)"></span>` : ""}`;
      S.thumbCache[k] = key;
    }
    fitThumb(el);
  });
}
function fitThumb(el) {
  const mini = el.querySelector(".mini"), stage = mini.querySelector(".stage");
  const k = mini.clientWidth / 1280;
  stage.style.transform = `scale(${k})`;
}

function renderLiteSlides() {
  const bar = $("lite-slides");
  if (!bar) return;
  const on = document.body.classList.contains("lite");
  bar.hidden = !on;
  if (!on) return;
  const slides = S.deck.slides || [];
  let pills = bar.querySelector(".lite-pills");
  if (!pills) {
    bar.innerHTML =
      `<button type="button" class="lite-nav-btn phone-only" data-lite-nav="-1" aria-label="Previous slide" title="Previous slide">‹</button>` +
      `<div class="lite-pills"></div>` +
      `<button type="button" class="lite-nav-btn phone-only" data-lite-nav="1" aria-label="Next slide" title="Next slide">›</button>` +
      `<div class="lite-steps" hidden></div>`;
    pills = bar.querySelector(".lite-pills");
    bar.querySelectorAll("[data-lite-nav]").forEach((navBtn) => {
      navBtn.onclick = () => gotoSlide(Number(navBtn.dataset.liteNav));
    });
  }
  const activeIdx = slides.findIndex((s) => s.id === S.slideId);
  const prevBtn = bar.querySelector('[data-lite-nav="-1"]');
  const nextBtn = bar.querySelector('[data-lite-nav="1"]');
  if (prevBtn) prevBtn.disabled = activeIdx <= 0;
  if (nextBtn) nextBtn.disabled = activeIdx < 0 || activeIdx >= slides.length - 1;
  const html = slides.map((slide, k) => {
    const active = slide.id === S.slideId;
    const num = slide.number ?? (k + 1);
    const title = slide.title || slide.id || `Slide ${num}`;
    return `<button type="button" class="lite-slide-pill${active ? " is-active" : ""}${slide.hidden ? " is-hidden" : ""}" data-lite-slide="${esc(slide.id)}" aria-current="${active ? "page" : "false"}" title="${esc(title)}">Slide ${esc(num)}</button>`;
  }).join("");
  if (pills.dataset.html !== html) {
    pills.dataset.html = html;
    pills.innerHTML = html;
    pills.querySelectorAll("[data-lite-slide]").forEach((btn) => {
      btn.onclick = () => jump(btn.dataset.liteSlide);
    });
  }
  const activeBtn = pills.querySelector(".lite-slide-pill.is-active");
  if (activeBtn && typeof activeBtn.scrollIntoView === "function") {
    activeBtn.scrollIntoView({ block: "nearest", inline: "nearest" });
  }
  const stepWrap = bar.querySelector(".lite-steps");
  const cur = current();
  const totalSteps = (cur && cur.steps) || 1;
  if (totalSteps > 1) {
    stepWrap.hidden = false;
    stepWrap.innerHTML =
      `<span>Step ${S.step}/${totalSteps}</span>` +
      `<button type="button" class="btn small" data-lite-step="-1" title="Previous step (,)"${S.step <= 1 ? " disabled" : ""}>◀</button>` +
      `<button type="button" class="btn small" data-lite-step="1" title="Next step (.)"${S.step >= totalSteps ? " disabled" : ""}>▶</button>`;
    stepWrap.querySelectorAll("[data-lite-step]").forEach((b) => {
      b.onclick = () => setStep(S.step + Number(b.dataset.liteStep));
    });
  } else {
    stepWrap.hidden = true;
    stepWrap.innerHTML = "";
  }
}

function fitStage() {
  const wrap = $("stage-wrap"), box = $("stage-box");
  const cs = getComputedStyle(wrap);
  const padX = (parseFloat(cs.paddingLeft) || 0) + (parseFloat(cs.paddingRight) || 0);
  const padY = (parseFloat(cs.paddingTop) || 0) + (parseFloat(cs.paddingBottom) || 0);
  const availW = Math.max(120, wrap.clientWidth - padX - 4);
  let k;
  if (document.body.classList.contains("phone") && document.body.classList.contains("lite")) {
    const vh = (window.visualViewport ? window.visualViewport.height : window.innerHeight) || 700;
    const maxH = document.body.classList.contains("kb-open")
      ? Math.max(104, vh * 0.28)
      : Math.max(140, Math.min(320, vh * 0.38));
    k = Math.max(0.08, Math.min(availW / 1280, maxH / 720));
  } else {
    const availH = Math.max(80, wrap.clientHeight - padY - 4);
    k = S.zoom || Math.max(0.1, Math.min(availW / 1280, availH / 720));
  }
  S.scale = k;
  box.style.width = `${1280 * k}px`; box.style.height = `${720 * k}px`;
  $("stage").style.transform = `scale(${k})`;
  $("zoom").textContent = `${Math.round(k * 100)}%`;
}

function renderSlideView(force = false) {
  const slide = current();
  const stage = $("stage");
  if (S.editing) { S.deferred = true; return; }
  pruneMulti();
  fitStage();
  if (!slide) {
    unmountSlideWidgets(stage);
    S.renderedSlideId = null; S.renderedSig = null;
    stage.innerHTML = ""; $("overlay").innerHTML = ""; $("slide-head").style.visibility = "hidden";
    return;
  }
  $("slide-head").style.visibility = "";
  S.step = Math.max(1, Math.min(S.step, slide.steps || 1));
  const th = theme();
  const sig = JSON.stringify([slide, th, !S.payload?.untrusted]);
  const prevSection = stage.firstElementChild;
  const reuse = !force && prevSection && prevSection.dataset.slide === slide.id && S.renderedSlideId === slide.id && S.renderedSig === sig;
  let section;
  if (reuse) {
    section = prevSection;
    applyStep(section, S.step);
    settle(section, slide);
    S.renderedStep = S.step;
  } else {
    unmountSlideWidgets(stage);
    stage.innerHTML = "";
    FIG.before = false;
    section = renderSlide(slide, th, S.step, { editor: true });
    stage.appendChild(section);
    settle(section, slide);
    S.renderedSlideId = slide.id;
    S.renderedSig = sig;
    S.renderedStep = S.step;
  }
  for (const n of section.querySelectorAll(".el-html")) {
    n.classList.toggle("is-interacting", S.interacting === `${slide.id}/${n.dataset.el}`);
  }
  mountSlideWidgets(stage, slide, S.step, {
    mode: "edit",
    trusted: !S.payload?.untrusted,
    onError: () => { if (current()?.id === slide.id) measureCurrent(slide); },
  });
  $("slide-no").textContent = slide.number != null ? `${slide.number}` : "hidden";
  $("slide-id").textContent = `${slide.id} · ${slide.template}${slide.extends ? ` ← ${slide.extends}` : ""}`;
  const tsel = $("template");
  tsel.innerHTML = templates().concat(templates().includes(slide.template) ? [] : [slide.template]).map(t => `<option value="${t}"${t === slide.template ? " selected" : ""}>${t}</option>`).join("");
  let fsel = $("focus");
  if (slide.template === "agenda") {
    if (!fsel) { fsel = document.createElement("select"); fsel.id = "focus"; fsel.className = "btn small"; fsel.title = "Agenda item in focus (⌥-click an item does the same)"; tsel.after(fsel); }
    fsel.innerHTML = `<option value="">no focus</option>` + (S.deck.agenda || []).map(a => `<option value="${esc(a.id)}"${slide.focus === a.id ? " selected" : ""}>focus: ${esc(a.text.slice(0, 32))}</option>`).join("");
    fsel.onchange = () => op({ op: "set_focus", slide: slide.id, focus: fsel.value || null });
  } else if (fsel) fsel.remove();
  document.querySelector('[data-act="hide"]').textContent = slide.hidden ? "Show" : "Hide";
  renderSteps(slide);
  anim.render();
  measureCurrent(slide);
  renderOverlay(slide);
  renderSlideBadges(slide);
  if (chan) chan.postMessage({ type: "goto", slide: slide.id, step: S.step });
  scheduleState(); renderChip();
  if (!$("back-row").hidden) renderBackRow();
}

function renderSteps(slide) {
  const n = slide.steps || 1;
  $("step-dots").innerHTML = Array.from({ length: n }, (_, i) => `<span class="sd${i + 1 === S.step ? " on" : ""}" data-step="${i + 1}" title="step ${i + 1}"></span>`).join("");
  $("step-label").textContent = n > 1 ? `step ${S.step} of ${n}` : "one step (select an element and press 2–9 to make a build)";
}

function localOverflowExcess(slide, eid, rec) {
  const h = Number(rec && rec.content_h);
  if (!Number.isFinite(h)) return null;
  const el = elementMap(slide)[eid];
  const box = (rec && rec.box) || (el && el.box);
  const bh = Array.isArray(box) && box.length === 4 ? Number(box[3]) : NaN;
  return Number.isFinite(bh) ? Math.round(Math.max(0, h - bh) * 10) / 10 : Math.round(h * 10) / 10;
}
function isLocallyDismissed(slide, rule, eid, rec) {
  const entries = (slide && slide.lint_dismissed) || [];
  for (const d of entries) {
    if (!d || d.rule !== rule || (d.el || null) !== (eid || null)) continue;
    if (d.value == null) return true;
    if (rule === "overflow") {
      const ex = localOverflowExcess(slide, eid, rec);
      const base = Number(d.value);
      if (ex != null && Number.isFinite(base) && ex > base + 4) continue;
      return true;
    }
    if (rule === "widget_syntax") {
      if (String(rec?.widget_error || "") === String(d.value)) return true;
    }
  }
  return false;
}
function measureCurrent(slide) {
  const section = $("stage").querySelector(".slide");
  if (!section) return;
  const m = measureSlide(section, slide);
  S.measured[slide.id] = { steps: slide.steps || 1, elements: m };
  // local overflow findings so badges are instant; the server lint adds the rest
  S.lintLocal = [];
  for (const [eid, rec] of Object.entries(m)) {
    if (rec.overflow && !isLocallyDismissed(slide, "overflow", eid, rec)) {
      S.lintLocal.push({ slide: slide.id, el: eid, rule: "overflow", level: "error", value: rec.content_h, message: `${eid}: the text does not fit its box (${Math.round(rec.content_h)} pt tall)`, fix: { op: "demote_to_notes", at: `${slide.id}/${eid}` }, local: true });
    }
    if (rec.widget_error && !isLocallyDismissed(slide, "widget_syntax", eid, rec)) {
      S.lintLocal.push({ slide: slide.id, el: eid, rule: "widget_syntax", level: "error", value: rec.widget_error, message: `widget script error: ${rec.widget_error}`, local: true });
    }
  }
  renderLintCount();                                      // the count and the pane hold the overflow measured just now
  scheduleLayoutPost();
}

let layoutTimer = null;
function scheduleLayoutPost() {
  clearTimeout(layoutTimer);
  layoutTimer = setTimeout(async () => {
    const res = await post("/api/layout", { rev: S.rev, ua: navigator.userAgent, scale: 1, slides: S.measured });
    if (res && res.ok) renderBar();
  }, 500);
}
// The selection record. A page posts it when the user acted in it (a click or a key: how long ago goes with it),
// when it holds the record and its selection changed by itself (the element was removed, an op selected
// what it made), or to take over the record of a page that is closed, when it shows the same selection (a reload) or
// the record names a slide or an element that is gone. A re-render after a deck change and a page in the background
// post nothing.
// Several selected elements are `selections` (their ids, in slide order) with `selection` null (CONTRACT §3).
const view = () => {
  const many = multi().map(e => e.id);
  const one = many.length === 1 ? many[0] : !many.length && selected() ? S.sel : null;
  return { slide: current() ? S.slideId : null, step: S.step, selection: one, selections: many.length > 1 ? many : null };
};
const sameView = (a, b) => (a.slide ?? null) === (b.slide ?? null) && (a.step ?? 1) === (b.step ?? 1) && (a.selection ?? null) === (b.selection ?? null)
  && JSON.stringify(a.selections ?? null) === JSON.stringify(b.selections ?? null);
function recordStands() {
  const slide = S.deck.slides.find(s => s.id === LINK.seen.slide);
  return !!slide && (!LINK.seen.selection || !!elementMap(slide)[LINK.seen.selection])
    && (LINK.seen.selections || []).every(id => !!elementMap(slide)[id]);
}
function intent() {                                       // what this page would record now, or null
  const now = view(), mine = LINK.seen.tab === TAB, same = sameView(now, LINK.seen);
  if (LINK.acted > LINK.sent && (!same || !mine || LINK.picked)) return { ...now, tab: TAB, ago: Date.now() - LINK.acted };
  if (mine && !same) return { ...now, tab: TAB };
  if (!mine && !LINK.open && (same || !recordStands())) return { ...now, tab: TAB, adopt: true };
  return null;
}
function seeState(st, open, stream = false) {            // the event stream is in order; a post's answer may come late
  if (!st || (!stream && (st.n || 0) < (LINK.seen.n || 0))) return;
  LINK.seen = st; LINK.open = !!open; renderChip();
  if (stream && intent()) scheduleState();               // the page that held the record closed: this one may take it
}
function noteAction() { LINK.acted = Date.now(); scheduleState(); renderChip(); }
addEventListener("pointerdown", noteAction, true);
addEventListener("keydown", noteAction, true);
let stateTimer = null;
async function flushState() {
  clearTimeout(stateTimer);
  stateTimer = null;
  const body = intent();
  LINK.sent = LINK.acted; LINK.picked = false;
  if (!body) { renderChip(); return; }
  LINK.posting = body;
  const r = await post("/api/state", body).catch(() => null);
  LINK.posting = null;
  if (r && r.ok) seeState(r.state, r.open);
  renderChip();
}
function scheduleState() {
  clearTimeout(stateTimer);
  stateTimer = setTimeout(() => { flushState(); }, 400);
}
let phoneMulti = false;
// Keep the Agent chat selection chip in sync with the recorded selection (`/api/state` / `liv sel`).
function renderChip() {
  const clearBtn = $("phone-clear-sel");
  if (clearBtn) clearBtn.hidden = !(S.sel || multi().length > 0);
  const multiBtn = $("phone-multi-btn");
  if (multiBtn) {
    multiBtn.classList.toggle("is-active", phoneMulti);
    multiBtn.setAttribute("aria-pressed", String(phoneMulti));
  }
  if (!agentChat) return;
  const due = intent() || LINK.posting, st = due || LINK.seen || {};
  const slide = S.deck.slides.find(s => s.id === st.slide);
  const many = st.selections || [];
  const what = many.length ? `${many.length} elements` : st.selection;
  const shortSel = !slide ? "nothing selected" : `${slide.number != null ? "p" + slide.number + " " : ""}${slide.id}${what ? " / " + what : ""}`;
  agentChat.setSelection(shortSel);
}

function pxBox(box) { const k = S.scale / PT; return { left: box[0] * k, top: box[1] * k, width: box[2] * k, height: box[3] * k }; }
function elBox(el, slide) {
  if (el.box) return el.box;
  if (el.kind === "line" || el.kind === "arrow") { const [x1, y1] = el.start, [x2, y2] = el.end; return [Math.min(x1, x2), Math.min(y1, y2), Math.abs(x2 - x1) || 1, Math.abs(y2 - y1) || 1]; }
  const node = $("stage").querySelector(`.el[data-el="${CSS.escape(el.id)}"]`);
  if (node) { const r = node.getBoundingClientRect(), sr = $("stage").getBoundingClientRect(); const k = PT / S.scale; return [(r.left - sr.left) * k, (r.top - sr.top) * k, r.width * k, r.height * k]; }
  return null;
}

function renderOverlay(slide) {
  const ov = $("overlay"); ov.innerHTML = "";
  const map = elementMap(slide);
  // a placeholder for a missing title; a takeaway is optional, so it has none (the "+ takeaway" button adds it)
  for (const eid of ["title", "subtitle"]) {
    const el = map[eid];
    if (!el || el.text.trim() || (eid === "subtitle" && !weekly())) continue;
    const box = pxBox(el.box);
    const ph = document.createElement("div"); ph.className = "placeholder";
    ph.textContent = weekly() ? (eid === "title" ? "Section: double-click" : "Point: a few words, double-click") : slide.template === "title" ? "Title" : "Claim: what should they remember? Double-click";
    Object.assign(ph.style, { left: `${box.left}px`, top: `${box.top}px`, width: `${box.width}px`, height: `${box.height}px`, fontSize: `${Math.max(11, 22 * S.scale)}px` });
    ph.ondblclick = () => { if (!isPhoneMode()) startEdit(eid); };
    ph.onclick = () => select(eid);
    ov.appendChild(ph);
  }
  // lint dots: one per element, at its worst level, just outside the box's top-right corner (the resize handle sits on
  // the corner itself). A click selects the element and opens the note that says what the findings are (renderLintPop).
  const dotted = new Map();
  for (const f of lintFor(slide.id)) if (f.el && map[f.el]) dotted.set(f.el, (dotted.get(f.el) || []).concat(f));
  for (const [eid, fs] of dotted) {
    if (!isOn(map[eid], S.step)) continue;
    const box = elBox(map[eid], slide); if (!box) continue;
    const p = pxBox(box), level = lintLevel(fs);
    const dot = document.createElement("div"); dot.className = `lint-dot dot ${level}`; dot.dataset.el = eid;
    dot.title = fs.map(f => f.message).join("\n") + "\n(click for details)";
    dot.setAttribute("role", "button"); dot.setAttribute("aria-label", `${fs.length} lint finding${fs.length > 1 ? "s" : ""} on ${eid}`);
    Object.assign(dot.style, { left: `${p.left + p.width + LINT_DOT_GAP}px`, top: `${p.top - LINT_DOT_GAP}px` });
    dot.onclick = () => {
      const again = S.lintPop && S.lintPop.slide === slide.id && S.lintPop.el === eid;
      S.lintPop = again ? null : { slide: slide.id, el: eid };
      select(eid);
    };
    ov.appendChild(dot);
  }
  drawLintMark(ov, slide, map);
  renderLintPop();
  // a figure being redrawn, or showing its previous drawing
  for (const fel of slide.elements.filter(e => e.kind === "image" && e.box)) {
    const key = figKey(slide, fel), sel = S.sel === fel.id;
    if (FIG.busy !== key && !(FIG.before && sel)) continue;
    const p = pxBox(drawnRect(fel));
    const tag = document.createElement("div"); tag.className = "fig-tag" + (FIG.busy === key ? " busy" : " before");
    tag.textContent = FIG.busy === key ? "drawing…" : "before (B: after)";
    Object.assign(tag.style, { left: `${p.left + 6}px`, top: `${p.top + 6}px` });
    ov.appendChild(tag);
  }
  // selection
  if (multi().length > 1) return renderManyOverlay(ov, slide);
  const el = selected();
  if (el && isOn(el, S.step)) {
    const box = elBox(el, slide); if (!box) return;
    const p = pxBox(box);
    const sel = document.createElement("div"); sel.className = "sel" + (el.kind === "image" ? " image" : "");
    Object.assign(sel.style, { left: `${p.left}px`, top: `${p.top}px`, width: `${p.width}px`, height: `${p.height}px` });
    ov.appendChild(sel);
    if (el.locked) return;
    if (editableObject(el)) extraHandles(slide,[el]);
    if (!isCropping() && el.kind !== "line" && el.kind !== "arrow" && !el.parent && !el.hint) {
      for (const h of ["nw", "n", "ne", "e", "se", "s", "sw", "w"]) {
        const hd = document.createElement("div"); hd.className = "handle"; hd.dataset.h = h;
        const cx = h.includes("w") ? 0 : h.includes("e") ? 1 : 0.5, cy = h.includes("n") ? 0 : h.includes("s") ? 1 : 0.5;
        Object.assign(hd.style, { left: `${p.left + cx * p.width}px`, top: `${p.top + cy * p.height}px`, cursor: `${h}-resize` });
        hd.onpointerdown = (e) => startDrag(e, el, h);
        ov.appendChild(hd);
      }
    }
  }
}

// ------------------------------------------------------------------------------------------------ lint note ---
// What a click on a lint dot (or on the slide's error / warning badge) shows: a note next to it with each finding's
// level, rule and message, and its fix when it carries one. A note about one element or slide (the deck's whole list is
// the lint pane below): it closes on Esc, on a click anywhere else, on another slide and when its findings are gone,
// and nothing in it blocks anything (lint is a badge).
// The open note is S.lintPop = {slide, el | null, badge}; the stage and the slide menu are rebuilt often, so every
// rebuild ends in renderLintPop(), which finds the anchor again.
const LINT_DOT_GAP = 8;                                           // px: the dot sits outside the corner, off the resize handle
const LEVEL_RANK = { error: 0, warning: 1, info: 2 };
const lintLevel = (fs) => fs.reduce((w, f) => (LEVEL_RANK[f.level] ?? 3) < (LEVEL_RANK[w] ?? 3) ? f.level : w, "info");
function fixLabel(f) {
  const fix = f.fix || {}, id = String(fix.at || "").split("/").pop();
  switch (fix.op) {
    case "demote_to_notes": return `Move ${id} to the notes`;
    case "set_style": return fix.style && fix.style.size === null ? `Reset the size of ${id}` : `Reset the style of ${id}`;
    case "reset_box": return `Reset the box of ${id}`;
    case "set_step": return `Show ${id} from step ${fix.step}`;
    case "set_takeaway": return "Add a takeaway";
    default: return fix.op;
  }
}
const findingTarget = (f) => f.el || (f.step != null ? `step ${f.step}` : "");
function dismissOpFor(f) {
  const payload = { op: "dismiss_lint", slide: f.slide, rule: f.rule };
  if (f.el) payload.el = f.el;
  if (f.step != null) payload.step = f.step;
  if (f.local) {
    payload.level = f.level;
    if (f.rule === "overflow") {
      const slide = (S.deck.slides || []).find(s => s.id === f.slide);
      const rec = (S.measured[f.slide]?.elements || {})[f.el];
      const ex = slide ? localOverflowExcess(slide, f.el, rec) : null;
      if (ex != null) payload.value = ex;
    } else if (f.value != null) {
      payload.value = f.value;
    }
  }
  return payload;
}
function restoreOpFor(f) {
  const payload = { op: "restore_lint", slide: f.slide, rule: f.rule };
  if (f.el) payload.el = f.el;
  if (f.step != null) payload.step = f.step;
  return payload;
}
function visibleAtStep(slide, el, step) {
  if (!isOn(el, step)) return false;
  if (el.parent) {
    const parent = elementMap(slide)[el.parent];
    if (parent && !isOn(parent, step)) return false;
  }
  return true;
}
function lintItems(slide, eid) {
  return lintFor(slide.id).filter(f => !eid || f.el === eid)
    .map((f, i) => [f, i]).sort((a, b) => (LEVEL_RANK[a[0].level] ?? 3) - (LEVEL_RANK[b[0].level] ?? 3) || a[1] - b[1]).map(x => x[0]);
}
function closeLintPop() { S.lintPop = null; renderLintPop(); }
function renderLintPop() {
  const pop = $("lint-pop"), want = S.lintPop, slide = current();
  const hide = () => { S.lintPop = null; pop.hidden = true; pop.innerHTML = ""; delete pop.dataset.sig; };
  if (!want) return hide();
  if (!slide || want.slide !== slide.id || document.body.classList.contains("talk")) return hide();
  const items = lintItems(slide, want.el);
  const anchor = want.el ? $("overlay").querySelector(`.lint-dot[data-el="${CSS.escape(want.el)}"]`)
    : $("slide-badges").querySelector(`[data-lint="${want.badge}"]`) || $("slide-badges").querySelector("[data-lint]");
  if (!items.length || !anchor) return hide();
  const sig = JSON.stringify([want, items.map(f => [f.level, f.rule, f.el, f.step ?? null, f.message, f.fix && !f.local ? fixLabel(f) : null])]);
  if (pop.dataset.sig !== sig) {                                  // unchanged: only move it, so a click on its button is not lost to a rebuild
    pop.dataset.sig = sig;
    const n = items.length, where = want.el ? `on <b>${esc(want.el)}</b>` : `on slide <b>${esc(slide.id)}</b>`;
    pop.innerHTML = `<div class="lp-head"><span>Lint: ${n} finding${n > 1 ? "s" : ""} ${where}</span><button class="lp-x" data-close title="Close (Esc)" aria-label="Close">×</button></div>`
      + `<div class="lp-list">` + items.map((f, i) => {
        const target = !want.el ? findingTarget(f) : "";
        const fixBtn = f.fix && !f.local ? `<button class="btn small" type="button" data-fix="${i}">${esc(fixLabel(f))}</button>` : "";
        const dismissBtn = `<button class="btn small ghost lp-dismiss" type="button" data-dismiss="${i}" title="Dismiss this finding (reappears if it worsens or the item changes materially)">Dismiss</button>`;
        return `<div class="lp-item ${esc(f.level)}"><div class="lp-line"><span class="lp-level ${esc(f.level)}">${esc(f.level)}</span><span class="lp-rule mono">${esc(f.rule)}</span>${target ? `<span class="lp-on">${esc(target)}</span>` : ""}</div>`
          + `<div class="lp-msg">${esc(f.message)}</div><div class="lp-fix">${fixBtn}${dismissBtn}</div></div>`;
      }).join("") + `</div>`
      + `<div class="lp-foot">Lint is a badge: it never blocks editing, presenting or export.</div>`;
    pop.onclick = (e) => {
      if (e.target.closest("[data-close]")) return closeLintPop();
      const d = e.target.closest("[data-dismiss]");
      if (d) { op(dismissOpFor(items[+d.dataset.dismiss])); return; }
      const b = e.target.closest("[data-fix]"); if (!b) return;
      op(items[+b.dataset.fix].fix).then(r => { if (r && r.ok) closeLintPop(); });
    };
  }
  pop.hidden = false;
  const r = anchor.getBoundingClientRect(), w = pop.offsetWidth, h = pop.offsetHeight, vw = innerWidth, vh = innerHeight, m = 12;
  const left = Math.max(m, Math.min(vw - w - m, r.left + r.width / 2 - 24));      // the caret is 24 px in from the left edge, unless the viewport pushes it
  const below = r.bottom + 10 + h <= vh - m || r.top - 10 - h < m;
  const top = below ? Math.min(r.bottom + 10, Math.max(m, vh - h - m)) : r.top - 10 - h;
  Object.assign(pop.style, { left: `${left}px`, top: `${top}px` });
  pop.classList.toggle("above", !below);
  pop.style.setProperty("--caret", `${Math.max(14, Math.min(w - 14, r.left + r.width / 2 - left))}px`);
}
document.addEventListener("pointerdown", (e) => {                  // anywhere but the note, a dot or a badge closes it
  if (S.lintPop && !e.target.closest("#lint-pop, .lint-dot, [data-lint]")) closeLintPop();
}, true);

// ------------------------------------------------------------------------------------------------ lint pane ---
// The deck's errors and warnings (what the top-bar count counts), in a column of their own that a click on the count
// opens (S.lintPane): by slide in deck order, errors first, each with its fix when it carries one. A click on a finding
// goes to its slide (at a step that shows its element), selects the element and marks the finding:
// S.lintMark = {slide, el | null, rule, level, key, base}, a ring renderOverlay draws round the element, or round the
// whole slide for a finding of the slide (the word budget). A click anywhere on the canvas, Esc, another slide or the
// finding going away clears the mark; the pane stays open until its × or the count again closes it, so one finding
// after another can be shown and fixed. Like the note, nothing in it blocks anything.
const PANE_LEVELS = new Set(["error", "warning"]);
const lintKey = (f) => `${f.slide}|${f.el ?? ""}|${f.step ?? ""}|${f.rule}`;
const countText = (e, w) => e || w ? `${e ? e + " error" + (e > 1 ? "s" : "") : ""}${e && w ? " · " : ""}${w ? w + " warning" + (w > 1 ? "s" : "") : ""}` : "lint clean";
let paneItems = new Map();                                        // the listed findings by their item's key
let paneDismissed = new Map();                                    // dismissed findings by their item's key
function renderLintCount() {
  const lint = lintAll();
  const e = lint.filter(l => l.level === "error").length, w = lint.filter(l => l.level === "warning").length;
  const ls = $("lint-sum");
  ls.textContent = countText(e, w);
  ls.className = "pill " + (e ? "bad" : w ? "warn" : "ok");
  renderLintPane();
}
function paneFindings() {
  const order = new Map(S.deck.slides.map((s, i) => [s.id, i]));
  return lintAll().filter(f => PANE_LEVELS.has(f.level)).map((f, i) => [f, i])
    .sort((a, b) => (order.get(a[0].slide) ?? -1) - (order.get(b[0].slide) ?? -1) || LEVEL_RANK[a[0].level] - LEVEL_RANK[b[0].level] || a[1] - b[1])
    .map(x => x[0]);
}
function paneDismissedFindings() {
  const order = new Map(S.deck.slides.map((s, i) => [s.id, i]));
  return (S.payload.lint_dismissed || []).map((f, i) => [f, i])
    .sort((a, b) => (order.get(a[0].slide) ?? -1) - (order.get(b[0].slide) ?? -1) || (LEVEL_RANK[a[0].level] ?? 3) - (LEVEL_RANK[b[0].level] ?? 3) || a[1] - b[1])
    .map(x => x[0]);
}
const slideTitle = (slide) => ((slide && elementMap(slide).title) || {}).text || "";
function renderLintPane() {
  const pane = $("lint-pane"), list = $("lint-pane-list"); if (!pane || !list) return;
  $("lint-sum").setAttribute("aria-expanded", String(!!S.lintPane));
  pane.hidden = !S.lintPane;
  if (!S.lintPane) return;
  const slides = new Map(S.deck.slides.map(s => [s.id, s])), seen = new Map();
  const keyed = paneFindings().map(f => { const k = lintKey(f), n = seen.get(k) || 0; seen.set(k, n + 1); return [n ? `${k}|${n}` : k, f]; });
  const dSeen = new Map();
  const dKeyed = paneDismissedFindings().map(f => { const k = lintKey(f), n = dSeen.get(k) || 0; dSeen.set(k, n + 1); return [n ? `${k}|${n}` : k, f]; });
  const sig = JSON.stringify([
    keyed.map(([k, f]) => { const s = slides.get(f.slide); return [k, f.level, f.message, f.fix && !f.local ? fixLabel(f) : null, s ? [s.number, slideTitle(s)] : null]; }),
    dKeyed.map(([k, f]) => { const s = slides.get(f.slide); return [k, f.level, f.message, s ? [s.number, slideTitle(s)] : null]; }),
  ]);
  if (list.dataset.sig !== sig) {                                 // unchanged: kept, so a click on it is not lost to a rebuild
    const prevDet = list.querySelector("details.lpn-dismissed");
    if (prevDet) S.lintDismissedOpen = prevDet.open;
    list.dataset.sig = sig;
    paneItems = new Map(keyed);
    paneDismissed = new Map(dKeyed);
    const e = keyed.filter(([, f]) => f.level === "error").length;
    $("lint-pane-count").textContent = countText(e, keyed.length - e);
    let html = "", group;
    for (const [k, f] of keyed) {
      if (f.slide !== group) {
        const s = slides.get(f.slide);
        html += `${group === undefined ? "" : "</div>"}<div class="lpn-group" data-slide="${esc(f.slide)}"><div class="lpn-slide"${s && s.number == null ? ' title="hidden slide"' : ""}>`
          + `<b>${s && s.number != null ? s.number : "–"}</b><span class="mono">${esc(f.slide)}</span><span class="lpn-title">${esc(slideTitle(s))}</span></div>`;
        group = f.slide;
      }
      const target = findingTarget(f);
      const fixBtn = f.fix && !f.local ? `<button class="btn small" type="button" data-fix>${esc(fixLabel(f))}</button>` : "";
      const agentBtn = `<button class="btn small lpn-agent" type="button" data-agent-fix="1" title="Ask the Agent to fix this finding">Fix with agent</button>`;
      const dismissBtn = `<button class="btn small ghost lp-dismiss" type="button" data-dismiss="1" title="Dismiss this finding (reappears if it worsens or the item changes materially)">Dismiss</button>`;
      html += `<div class="lpn-item ${esc(f.level)}" role="button" tabindex="0" data-key="${esc(k)}" title="Show it on its slide">`
        + `<div class="lp-line"><span class="lp-level ${esc(f.level)}">${esc(f.level)}</span><span class="lp-rule mono">${esc(f.rule)}</span>${target ? `<span class="lp-on">${esc(target)}</span>` : ""}</div>`
        + `<div class="lp-msg">${esc(f.message)}</div><div class="lp-fix">${fixBtn}${agentBtn}${dismissBtn}</div></div>`;
    }
    let body = group === undefined ? `<div class="lpn-empty">No errors or warnings in this deck.</div>` : html + "</div>";
    if (dKeyed.length) {
      body += `<details class="lpn-dismissed"${S.lintDismissedOpen ? " open" : ""}><summary>Dismissed (${dKeyed.length})</summary><div class="lpn-dismissed-list">`
        + dKeyed.map(([k, f]) => {
          const s = slides.get(f.slide);
          const loc = [s && s.number != null ? `p${s.number}` : f.slide, findingTarget(f)].filter(Boolean).join(" · ");
          return `<div class="lpn-dismissed-item" data-dkey="${esc(k)}">`
            + `<div class="lp-line"><span class="lp-level ${esc(f.level)}">${esc(f.level)}</span><span class="lp-rule mono">${esc(f.rule)}</span>${loc ? `<span class="lp-on">${esc(loc)}</span>` : ""}</div>`
            + `<div class="lp-msg">${esc(f.message)}</div>`
            + `<div class="lp-fix"><button class="btn small" type="button" data-restore="1">Restore</button></div></div>`;
        }).join("") + `</div></details>`;
    }
    list.innerHTML = body;
  }
  markPaneItem();
}
function markPaneItem() {
  const k = S.lintMark && S.lintMark.key;
  $("lint-pane-list").querySelectorAll(".lpn-item").forEach(n => n.classList.toggle("is-marked", !!k && n.dataset.key === k));
}
function toggleLintPane(force) {
  const open = typeof force === "boolean" ? force : !S.lintPane;
  if (open === S.lintPane) return;
  S.lintPane = open;
  if (!open) clearLintMark();
  renderLintPane();
  setTimeout(() => { fitStage(); renderOverlay(current() || { elements: [] }); }, 20);
}
// go to the finding's slide, at the current step when it shows the element, else at the element's first step
function showFinding(f, key, mark = true) {
  const slide = S.deck.slides.find(s => s.id === f.slide); if (!slide) return;
  const el = f.el ? elementMap(slide)[f.el] || null : null;
  const shownAt = (step) => !el || visibleAtStep(slide, el, step);
  const step = f.step != null ? f.step : (slide.id === S.slideId && shownAt(S.step) ? S.step : el ? (el.step || 1) : lastStepOf(slide));
  S.lintPop = null;
  S.lintMark = mark ? { slide: slide.id, el: el ? el.id : null, step: f.step ?? null, rule: f.rule, level: f.level, key, base: lintKey(f) } : null;
  jump(slide.id, step);
  if (el) select(el.id);
  const th = $("thumbs").querySelector(`.thumb[data-id="${CSS.escape(slide.id)}"]`); if (th) th.scrollIntoView({ block: "nearest" });
  markPaneItem();
}
function drawLintMark(ov, slide, map) {
  const m = S.lintMark; if (!m) return;
  if (m.slide !== slide.id || !lintAll().some(f => lintKey(f) === m.base)) { S.lintMark = null; markPaneItem(); return; }
  if (m.step != null && m.step !== S.step) return;
  const el = m.el ? map[m.el] : null, box = el ? elBox(el, slide) : null;
  const ring = document.createElement("div"); ring.className = `lint-mark ${m.level}${box ? "" : " whole"}`; ring.dataset.key = m.key;
  const pad = 4; let top = 0;
  if (box) {
    const p = pxBox(box); top = p.top - pad;
    Object.assign(ring.style, { left: `${p.left - pad}px`, top: `${top}px`, width: `${p.width + 2 * pad}px`, height: `${p.height + 2 * pad}px` });
  }
  // its tag goes above the ring, on the stage or in the grey above it, and inside when the canvas has no room there
  if ($("stage-box").getBoundingClientRect().top + top - $("stage-wrap").getBoundingClientRect().top < 24) ring.classList.add("tag-in");
  const tag = document.createElement("span"); tag.className = "lint-mark-tag";
  tag.textContent = `${m.level} · ${m.rule}${m.step != null ? ` · step ${m.step}` : ""}`;
  ring.appendChild(tag); ov.appendChild(ring);
}
function clearLintMark() {
  if (!S.lintMark) return;
  S.lintMark = null;
  $("overlay").querySelectorAll(".lint-mark").forEach(n => n.remove());
  markPaneItem();
}
$("lint-sum").onclick = () => toggleLintPane();
$("lint-pane-close").onclick = () => toggleLintPane(false);
$("lint-pane-list").addEventListener("click", async (e) => {
  const restoreBtn = e.target.closest("[data-restore]");
  if (restoreBtn) {
    const dItem = restoreBtn.closest(".lpn-dismissed-item"), df = dItem && paneDismissed.get(dItem.dataset.dkey);
    if (df) op(restoreOpFor(df));
    return;
  }
  const item = e.target.closest(".lpn-item"), f = item && paneItems.get(item.dataset.key); if (!f) return;
  const dismissBtn = e.target.closest("[data-dismiss]");
  if (dismissBtn) {
    if (S.lintMark && S.lintMark.key === item.dataset.key) clearLintMark();
    op(dismissOpFor(f));
    return;
  }
  const agentFix = e.target.closest("[data-agent-fix]");
  if (agentFix) {
    showFinding(f, item.dataset.key, true);
    await flushState();
    const target = `${f.slide}${f.el ? "/" + f.el : ""}`;
    const prompt = `Fix lint ${f.level} (${f.rule}) on ${target}: ${f.message}`;
    if (agentChat && agentChat.sendPrompt) await agentChat.sendPrompt(prompt);
    return;
  }
  const fix = e.target.closest("[data-fix]");
  showFinding(f, item.dataset.key, !fix);                         // a fix: its slide, unmarked (the finding goes)
  if (fix) op(f.fix);
});
$("lint-pane-list").addEventListener("keydown", (e) => {          // Enter / Space: the item's click; ↑ ↓: the one before / after
  const item = e.target.closest(".lpn-item"); if (!item) return;
  if (e.key === "ArrowUp" || e.key === "ArrowDown") {             // not the editor's nudge of the element it selected
    e.preventDefault(); e.stopPropagation();
    const all = [...$("lint-pane-list").querySelectorAll(".lpn-item")], next = all[all.indexOf(item) + (e.key === "ArrowUp" ? -1 : 1)];
    if (next) { next.focus(); next.click(); }
    return;
  }
  if (e.key !== "Enter" && e.key !== " ") return;
  e.stopPropagation();
  if (e.target.closest("button")) return;                         // the fix button clicks itself
  e.preventDefault(); item.click();
});
$("stage-wrap").addEventListener("pointerdown", () => clearLintMark(), true);   // a click anywhere on the canvas

function select(eid) {
  nav.clearSelection();
  const slide = current();
  if (S.interacting && (!slide || S.interacting !== `${slide.id}/${eid}`)) exitInteract();
  S.sel = eid; S.multi = null; LINK.picked = true;
  if (!slide) return;
  $("stage").querySelectorAll(".el.selected").forEach(n => n.classList.remove("selected"));
  if (eid) { const n = $("stage").querySelector(`.el[data-el="${CSS.escape(eid)}"]`); if (n) n.classList.add("selected"); }
  renderOverlay(slide); renderInspector(); anim.render(); scheduleState(); renderChip();
}

// --------------------------------------------------------------------------------------------- side panel ---
function renderSide() {
  const slide = current();
  renderInspector();
  const notesMeta = $("notes-meta");
  if (!slide) {
    $("notes").value = "";
    $("sources").innerHTML = "";
    if (notesMeta) notesMeta.textContent = "optional";
    return;
  }
  const takeaway = document.querySelector('#slide-head [data-act="insert-takeaway"]');      // only figure and free slides have one
  const canTake = !weekly() && (slide.template === "figure" || slide.template === "free"), hasTake = !!elementMap(slide).takeaway;
  takeaway.hidden = weekly();
  takeaway.disabled = !canTake || hasTake;
  takeaway.title = !canTake ? "Takeaways go on figure and free slides" : hasTake ? "This slide already has a takeaway" : "Add the takeaway bar (figure and free slides)";
  const bullet = document.querySelector('#slide-head [data-act="insert-bullet"]');
  const bulleted = WEEKLY_TEMPLATES.includes(slide.template) || slide.template === "text" || slide.template === "appendix";
  bullet.hidden = !bulleted;
  bullet.disabled = false;
  bullet.title = drawnFromSections(slide) ? "Add a point below the selected line (this slide is drawn from the deck's sections; Tab / Shift-Tab: point or section)"
    : "Add a bullet at the current step (Tab / Shift-Tab: sub-bullet or not)";
  if (document.activeElement !== $("notes")) $("notes").value = slide.notes || "";
  $("notes").dataset.expect = slide.notes || "";
  if (notesMeta) notesMeta.textContent = (slide.notes || "").trim() ? "has notes" : "optional";
  const src = slide.sources || [];
  $("sources").innerHTML = src.length ? `<div class="muted">Sources (speaker layer)</div>` + src.map(s => `<div><b>${esc(s.id)}</b>: ${esc([s.source, s.recipe ? "recipe " + JSON.stringify(s.recipe) : ""].filter(Boolean).join(" · ") || "no source recorded")}</div>`).join("") : "";
  renderSlideBadges(slide);
}
function renderSlideBadges(slide) {
  const badges = $("slide-badges");
  if (!slide || !badges) return;
  const lint = lintFor(slide.id);
  const e = lint.filter(l => l.level === "error").length, w = lint.filter(l => l.level === "warning").length;
  const aud = slide.elements
    .filter(x => x.kind === "text" && !x.hint && !["cite", "number"].includes(x.role) && visibleAtStep(slide, x, S.step))
    .reduce((n, x) => n + words(x.text), 0);
  const steps = slide.steps || 1;
  const scope = steps > 1 ? `on step ${S.step} of ${steps}` : "on the audience layer";
  const warn = budgets().words_warn || 30, err = budgets().words_error || 50;
  const exempt = ["text", "appendix", "agenda"].includes(slide.template);
  const cls = !exempt && aud > err ? " error" : !exempt && aud > warn ? " warning" : "";
  badges.innerHTML = `<span class="badge${cls}" title="words ${scope} (warn above ${warn}, error above ${err})">${aud} words</span>`
    + (e ? `<span class="badge error" data-lint="error" title="Click to read the findings">${e} error${e > 1 ? "s" : ""}</span>` : "")
    + (w ? `<span class="badge warning" data-lint="warning" title="Click to read the findings">${w} warning${w > 1 ? "s" : ""}</span>` : "");
  badges.querySelectorAll("[data-lint]").forEach(b => b.onclick = () => {
    const again = S.lintPop && S.lintPop.slide === slide.id && !S.lintPop.el && S.lintPop.badge === b.dataset.lint;
    S.lintPop = again ? null : { slide: slide.id, el: null, badge: b.dataset.lint };
    renderLintPop();
  });
  renderLintPop();
}

function isInteracting(slide, el) {
  return !!(slide && el && el.kind === "html" && S.interacting === `${slide.id}/${el.id}`);
}
function enterInteract(slide, el) {
  if (!slide || !el || el.kind !== "html" || el.locked || S.payload?.untrusted) return;
  S.interacting = `${slide.id}/${el.id}`;
  if (S.sel !== el.id) {
    S.sel = el.id; S.multi = null; LINK.picked = true;
    $("stage").querySelectorAll(".el.selected").forEach(n => n.classList.remove("selected"));
    const node = $("stage").querySelector(`.el[data-el="${CSS.escape(el.id)}"]`);
    if (node) node.classList.add("selected");
    scheduleState(); renderChip();
  }
  $("stage").querySelectorAll(".el-html").forEach(n => n.classList.toggle("is-interacting", n.dataset.el === el.id));
  renderOverlay(slide);
  renderInspector(true);
}
function exitInteract() {
  if (!S.interacting) return;
  S.interacting = null;
  $("stage").querySelectorAll(".el-html.is-interacting").forEach(n => n.classList.remove("is-interacting"));
  const slide = current();
  if (slide) renderOverlay(slide);
  renderInspector(true);
}
function toggleInteract(el) {
  const slide = current();
  if (!slide || !el) return;
  if (isInteracting(slide, el)) exitInteract();
  else enterInteract(slide, el);
}
function ensureTrustBanner() {
  let tb = $("trust-banner");
  if (tb) return tb;
  const head = $("slide-head");
  if (!head || !head.parentNode) return null;
  tb = document.createElement("div");
  tb.id = "trust-banner";
  tb.className = "work-banner is-trust";
  tb.hidden = true;
  tb.innerHTML = `<span id="trust-msg">Widget scripts in this file are disabled until trusted.</span>`
    + `<span class="banner-actions">`
    + `<button id="btn-trust-allow" class="btn small primary" type="button">Allow &amp; Run Scripts</button>`
    + `<button id="btn-trust-inspect" class="btn small" type="button">Inspect Scripts</button>`
    + `</span>`;
  head.parentNode.insertBefore(tb, head);
  $("btn-trust-allow").onclick = async () => {
    const r = await post("/api/trust", {});
    if (!r.ok) return toast(r.error || "Trust approval failed", "error");
    await refreshDeckNow();
  };
  $("btn-trust-inspect").onclick = () => {
    const slides = S.deck.slides || [];
    const cur = current();
    const hasWidget = (sl) => (sl?.elements || []).find(e => e.kind === "html");
    let targetSlide = cur && hasWidget(cur) ? cur : slides.find(sl => !!hasWidget(sl));
    if (!targetSlide) return;
    const targetEl = hasWidget(targetSlide);
    if (targetSlide.id !== cur?.id) {
      S.slideId = targetSlide.id;
      S.step = targetEl.step || 1;
      S.sel = targetEl.id;
      S.multi = null;
      renderAll();
    } else {
      select(targetEl.id);
    }
    $("ins-widget-code")?.scrollIntoView({ block: "nearest" });
  };
  return tb;
}

function renderAgendaControls(panel, slide) {
  const wrap = document.createElement("div");
  wrap.id = "agenda-controls";
  wrap.className = "agenda-controls";
  const agenda = (S.deck.agenda || []).map(a => ({ id: a.id, text: a.text }));

  const head = document.createElement("div");
  head.className = "agenda-head";
  head.innerHTML = `<span class="agenda-title">Agenda items</span><span class="muted">${agenda.length}</span>`;
  wrap.append(head);

  const list = document.createElement("div");
  list.className = "agenda-list";
  if (!agenda.length) {
    const empty = document.createElement("div");
    empty.className = "muted agenda-empty";
    empty.textContent = "No agenda items yet.";
    list.append(empty);
  } else {
    agenda.forEach((item, idx) => {
      const row = document.createElement("div");
      const focused = slide.focus === item.id;
      row.className = "agenda-row" + (focused ? " is-focus" : "");
      row.dataset.agendaId = item.id;

      const labelBtn = document.createElement("button");
      labelBtn.type = "button";
      labelBtn.className = "agenda-item-btn";
      labelBtn.title = focused ? `Focused: ${item.text} (click to clear focus)` : `Focus "${item.text}" on this slide`;
      labelBtn.textContent = item.text || item.id;
      labelBtn.onclick = () => op({ op: "set_focus", slide: slide.id, focus: focused ? null : item.id });

      const upBtn = document.createElement("button");
      upBtn.type = "button";
      upBtn.className = "btn small agenda-up";
      upBtn.textContent = "↑";
      upBtn.title = "Move item up";
      upBtn.disabled = idx === 0;
      upBtn.onclick = () => {
        if (idx <= 0) return;
        const next = agenda.slice();
        [next[idx - 1], next[idx]] = [next[idx], next[idx - 1]];
        op({ op: "set_agenda", agenda: next });
      };

      const dnBtn = document.createElement("button");
      dnBtn.type = "button";
      dnBtn.className = "btn small agenda-down";
      dnBtn.textContent = "↓";
      dnBtn.title = "Move item down";
      dnBtn.disabled = idx === agenda.length - 1;
      dnBtn.onclick = () => {
        if (idx >= agenda.length - 1) return;
        const next = agenda.slice();
        [next[idx], next[idx + 1]] = [next[idx + 1], next[idx]];
        op({ op: "set_agenda", agenda: next });
      };

      const rmBtn = document.createElement("button");
      rmBtn.type = "button";
      rmBtn.className = "btn small danger agenda-rm";
      rmBtn.textContent = "×";
      rmBtn.title = `Remove "${item.text || item.id}"`;
      rmBtn.onclick = () => {
        const next = agenda.filter((_, j) => j !== idx);
        if (S.sel === `items.${item.id}`) S.sel = null;
        op({ op: "set_agenda", agenda: next });
      };

      row.append(labelBtn, upBtn, dnBtn, rmBtn);
      list.append(row);
    });
  }
  wrap.append(list);

  const addRow = document.createElement("div");
  addRow.className = "actions agenda-add-row";
  const addBtn = document.createElement("button");
  addBtn.type = "button";
  addBtn.id = "agenda-add-item";
  addBtn.className = "btn small";
  addBtn.textContent = "+ Add agenda item";
  addBtn.onclick = () => {
    const taken = new Set(agenda.map(a => a.id));
    let n = agenda.length + 1;
    let id = `section-${n}`;
    while (taken.has(id)) { n += 1; id = `section-${n}`; }
    const next = agenda.concat([{ id, text: "New section" }]);
    op({ op: "set_agenda", agenda: next });
  };
  addRow.append(addBtn);
  wrap.append(addRow);

  const actRow = document.createElement("div");
  actRow.className = "actions agenda-actions";

  const secBtn = document.createElement("button");
  secBtn.type = "button";
  secBtn.id = "agenda-ensure-sections";
  secBtn.className = "btn small";
  secBtn.textContent = "Section slides";
  secBtn.title = "Insert a highlighted agenda slide for each item";
  secBtn.onclick = () => op({ op: "ensure_section_slides" });

  const syncBtn = document.createElement("button");
  syncBtn.type = "button";
  syncBtn.id = "agenda-sync-layout";
  syncBtn.className = "btn small";
  syncBtn.textContent = "Sync layout";
  syncBtn.title = "Copy this slide's item layout to all agenda slides";
  syncBtn.onclick = () => op({ op: "sync_agenda_layout", slide: slide.id });

  const resetBtn = document.createElement("button");
  resetBtn.type = "button";
  resetBtn.id = "agenda-reset-layout";
  resetBtn.className = "btn small";
  resetBtn.textContent = "Reset layout";
  resetBtn.title = "Reset pinned item positions on all agenda slides";
  resetBtn.onclick = () => op({ op: "sync_agenda_layout", slide: slide.id, reset: true });

  actRow.append(secBtn, syncBtn, resetBtn);
  wrap.append(actRow);
  panel.append(wrap);
}

function renderInspector(force = false) {
  const slide = current(), el = selected(), panel = $("inspector");
  const curKey = `${slide?.id || ""}:${el?.id || ""}:${multi().map(e => e.id).join(",")}:${isInteracting(slide, el)}:${el?.html || ""}:${el?.css || ""}:${el?.js || ""}:${el?.locked || ""}`;
  if (!force && S._inspectedKey === curKey && document.activeElement && panel.contains(document.activeElement) && document.activeElement.closest("#ins-widget-code")) {
    return;
  }
  S._inspectedKey = curKey;
  renderBasicInspector();
  if (selected()?.locked) panel.replaceChildren();
  formatPanel({panel,slide,els:picks(),theme:theme(),deck:S.deck,cropping:isCropping(),toggleCrop,commands,op,interacting:isInteracting(slide,el),toggleInteract});
  if (slide && slide.template === "agenda") renderAgendaControls(panel, slide);
}
function renderBasicInspector() {
  if (multi().length > 1) return renderManyInspector();
  const slide = current(), el = selected(), box = $("inspector");
  $("sel-id").textContent = el ? el.id : "";
  if (!slide || !el) { $("panel-figure").hidden = true; box.innerHTML = `<div class="muted">Click an element on the slide. Double-click text to edit it. Drag to move, handles resize.</div>`; return; }
  if (el.hint) {
    $("panel-figure").hidden = true;
    box.innerHTML = `<div class="muted">The template's guidance: shown in the editor only, never printed or presented. It goes away when the slide has bullets.</div>
      <div class="actions"><button class="btn small danger" id="ins-remove" title="⌫">Remove</button></div>`;
    $("ins-remove").onclick = () => removeSelected();
    return;
  }
  const b = elBox(el, slide) || [0, 0, 0, 0];
  const st = el.style || {};
  const geo = (el.kind === "line" || el.kind === "arrow") ? `<div class="row"><label>from</label>${el.start.map(v => Math.round(v)).join(", ")} <label>to</label>${el.end.map(v => Math.round(v)).join(", ")}</div>`
    : `<div class="row"><label>x</label><input type="number" data-k="0" value="${Math.round(b[0])}"><label>y</label><input type="number" data-k="1" value="${Math.round(b[1])}"><label>w</label><input type="number" data-k="2" value="${Math.round(b[2])}"><label>h</label><input type="number" data-k="3" value="${Math.round(b[3])}"></div>`;
  const font = el.kind === "text" ? `<div class="row"><label>size</label><input type="number" id="ins-size" value="${st.size}" min="${floorFor(slide, el)}" step="2"><span class="muted">pt (floor ${floorFor(slide, el)})</span>
      <select id="ins-align" class="btn small"><option value="left"${st.align === "left" ? " selected" : ""}>left</option><option value="center"${st.align === "center" ? " selected" : ""}>center</option><option value="right"${st.align === "right" ? " selected" : ""}>right</option></select>
      <button class="btn small" id="ins-bold" title="bold">${st.weight === "bold" ? "Regular" : "Bold"}</button><button class="btn small" id="ins-italic">${st.italic ? "Upright" : "Italic"}</button></div>` : "";
  const stepRow = (el.id !== "number" && el.id !== "title" && el.role !== "agenda") ? `<div class="row"><label>step</label><input type="number" id="ins-step" value="${el.step || 1}" min="1" max="9"><label>until</label><input type="number" id="ins-until" value="${el.until || ""}" min="2" max="10" placeholder="–"><span class="muted">shows from step; hidden from until</span></div>` : "";
  const img = el.kind === "image" ? `<div class="row"><span class="muted mono">${esc(el.src || "")}${el.natural ? ` · ${el.natural[0]}×${el.natural[1]} px` : ""}</span></div>
      <div class="row"><input type="text" class="wide" id="ins-source" placeholder="source (where this figure comes from; speaker layer)" value="${esc(el.source || "")}"></div>` : "";
  const text = el.kind === "text" ? `<div class="row"><span class="muted">${words(el.text)} words · ${esc(el.role)}${slide.template === "point" && el.id === "subtitle" && weekly() ? " · this slide only: a new point on This week, or the point beside it when the text is the same (rename a point for all its slides on This week)" : el.deck_level ? " · the deck's sections: every slide that shows it changes" : ""}</span></div>` : "";
  const pnControls = el.id === "number" ? (() => {
    const th = theme(), curStyle = (th.page_number_style || "text").toLowerCase(), curFmt = th.page_number_format || "{i}";
    return `<div class="row"><label>style</label><select id="ins-pn-style" class="btn small"><option value="text"${curStyle === "text" ? " selected" : ""}>Text</option><option value="progress"${curStyle === "progress" || curStyle === "bar" ? " selected" : ""}>Progress bar</option><option value="dots"${curStyle === "dots" ? " selected" : ""}>Dots</option></select>` +
      (curStyle === "text" ? `<label>fmt</label><input type="text" id="ins-pn-fmt" value="${esc(curFmt)}" title="Use {i} for slide number, {n} for total slides" style="width:76px">` : "") +
      `</div><div class="actions"><button class="btn small" id="ins-pn-all" title="Apply this box &amp; style to every slide">Apply to all slides</button><button class="btn small danger" id="ins-pn-hide-all" title="Turn off page numbers across the whole deck">Hide on all</button></div>`;
  })() : "";
  const figpanel = el.kind === "image" && el.role === "figure";
  $("panel-figure").hidden = !figpanel;
  box.innerHTML = geo + font + pnControls + stepRow + img + text + `<div class="actions">
      ${el.pinned ? `<button class="btn small" id="ins-reset">Reset box (0)</button>` : `<span class="muted">template box</span>`}
      ${el.kind === "text" && el.role !== "takeaway" && el.id !== "number" ? `<button class="btn small" id="ins-demote" title="N">To notes</button><button class="btn small" id="ins-promote" title="T">To takeaway</button>` : ""}
      <button class="btn small danger" id="ins-remove" title="⌫">${el.id === "number" ? "Hide on slide" : "Remove"}</button></div>`;
  box.querySelectorAll("input[data-k]").forEach(inp => inp.onchange = () => { const nb = b.slice(); nb[+inp.dataset.k] = parseFloat(inp.value) || 0; setBox(el, nb); });
  const size = $("ins-size"); if (size) size.onchange = () => setSize(el, parseFloat(size.value));
  const align = $("ins-align"); if (align) align.onchange = () => op({ op: "set_style", at: `${slide.id}/${el.id}`, style: { align: align.value } }, { toastText: false });
  const bold = $("ins-bold"); if (bold) bold.onclick = () => op({ op: "set_style", at: `${slide.id}/${el.id}`, style: { weight: st.weight === "bold" ? "normal" : "bold" } }, { toastText: false });
  const ital = $("ins-italic"); if (ital) ital.onclick = () => op({ op: "set_style", at: `${slide.id}/${el.id}`, style: { italic: !st.italic } }, { toastText: false });
  const stp = $("ins-step"); if (stp) stp.onchange = () => op({ op: "set_step", at: `${slide.id}/${el.id}`, step: parseInt(stp.value, 10) || 1 }, { toastText: false });
  const unt = $("ins-until"); if (unt) unt.onchange = () => op({ op: "set_step", at: `${slide.id}/${el.id}`, until: unt.value ? parseInt(unt.value, 10) : null }, { toastText: false });
  const src = $("ins-source"); if (src) src.onchange = () => op({ op: "set_figure", at: `${slide.id}/${el.id}`, source: src.value || null }, { toastText: false });
  const reset = $("ins-reset"); if (reset) reset.onclick = () => op({ op: "reset_box", at: `${slide.id}/${el.id}` });
  const dem = $("ins-demote"); if (dem) dem.onclick = () => demote();
  const pro = $("ins-promote"); if (pro) pro.onclick = () => promote();
  const rem = $("ins-remove"); if (rem) rem.onclick = () => removeSelected();
  const pnStyle = $("ins-pn-style");
  if (pnStyle) pnStyle.onchange = () => {
    const v = pnStyle.value;
    const patch = { page_number_style: v, boxes: { number: v === "progress" ? [0, 535, 960, 5] : v === "dots" ? [0, 520, 960, 14] : [0, 516, 960, 18] } };
    if (v === "text") patch.roles = { number: { align: "center" } };
    const ops = [{ op: "set_theme", theme: patch }];
    if (el.pinned) ops.push({ op: "reset_box", at: `${slide.id}/number` });
    op(ops);
  };
  const pnFmt = $("ins-pn-fmt");
  if (pnFmt) pnFmt.onchange = () => op({ op: "set_theme", theme: { page_number_format: pnFmt.value || "{i}" } });
  const pnAll = $("ins-pn-all");
  if (pnAll) pnAll.onclick = () => {
    const patch = { boxes: { number: b.map(v => Math.round(v * 10) / 10) } };
    if (el.kind === "text" && el.style) {
      patch.roles = { number: { size: el.style.size, family: el.style.family, weight: el.style.weight, italic: !!el.style.italic, align: el.style.align, color: el.style.color } };
    }
    const ops = [{ op: "set_theme", theme: patch }];
    if (el.pinned) ops.push({ op: "reset_box", at: `${slide.id}/number` });
    op(ops);
  };
  const pnHideAll = $("ins-pn-hide-all");
  if (pnHideAll) pnHideAll.onclick = () => op({ op: "set_theme", theme: { page_numbers: false } });
  if (figpanel) renderFigurePanel(slide, el);
}

// ------------------------------------------------------------------------------------------ figure settings ---
// The selected figure's settings, as the deck's figure provider reads them from the code that draws it. A change
// redraws the figure on the server (which keeps the value in that code, or in the recipe) and the new file arrives with
// the next deck push. B shows the drawing the last redraw replaced.
const FIG = { info: {}, busy: null, pending: null, report: {}, before: false };
const figKey = (slide, el) => `${slide.id}/${el.id}`;
const figQuery = (slide, el) => `slide=${encodeURIComponent(slide.id)}&figure=${encodeURIComponent(el.id)}`;

async function loadFigure(slide, el) {
  const key = figKey(slide, el), version = el.version || "";
  const have = FIG.info[key];
  if (have && have.version === version) return;
  FIG.info[key] = { version, data: have ? have.data : null, loading: true };
  const data = await fetch(`/api/figure?${figQuery(slide, el)}`).then(r => r.json()).catch(e => ({ ok: false, error: String(e) }));
  if (!FIG.info[key] || FIG.info[key].version !== version) return;          // a newer drawing arrived meanwhile
  FIG.info[key] = { version, data };
  const s = current(), sel = selected();
  if (s && sel && figKey(s, sel) === key) renderFigurePanel(s, sel);
}

function figControl(s, i) {
  const v = s.value, label = esc(s.label || s.name);
  const title = esc(`${s.name}${"default" in s ? ` · default ${JSON.stringify(s.default)}` : ""}${s.in ? ` · ${s.in}` : ""}`);
  const row = (inner) => `<div class="frow" title="${title}"><label>${label}</label>${inner}</div>`;
  if (Array.isArray(s.choices)) return row(`<select data-fs="${i}" class="btn small">${s.choices.map(c => `<option value="${esc(JSON.stringify(c))}"${JSON.stringify(c) === JSON.stringify(v) ? " selected" : ""}>${esc(String(c))}</option>`).join("")}</select>`);
  if (typeof v === "boolean") return row(`<input type="checkbox" data-fs="${i}"${v ? " checked" : ""}>`);
  if (typeof v === "number" && s.min != null && s.max != null) return row(`<input type="range" data-fs="${i}" min="${s.min}" max="${s.max}" step="${s.step || "any"}" value="${v}"><input type="number" data-fs="${i}" step="${s.step || "any"}" value="${v}">`);
  if (typeof v === "number") return row(`<input type="number" data-fs="${i}" step="${s.step || "any"}" value="${v}">`);
  if (typeof v === "string" && /^#[0-9a-fA-F]{6}$/.test(v)) return row(`<input type="color" data-fs="${i}" value="${v}"><span class="mono muted">${esc(v)}</span>`);
  if (typeof v === "string") return row(`<input type="text" data-fs="${i}" value="${esc(v)}">`);
  return row(`<input type="text" class="json" data-fs="${i}" value="${esc(JSON.stringify(v))}">`);
}

function figValue(s, inp) {
  if (inp.type === "checkbox") return inp.checked;
  if (inp.tagName === "SELECT") return JSON.parse(inp.value);
  if (inp.type === "range" || inp.type === "number") { const x = parseFloat(inp.value); return Number.isFinite(x) ? x : s.value; }
  if (inp.classList.contains("json")) { try { return JSON.parse(inp.value); } catch { return inp.value; } }
  return inp.value;
}

const relPath = (p) => { const d = S.payload.dir || ""; return p && p.startsWith(d + "/") ? p.slice(d.length + 1) : p && p.includes("/live/") ? "../live/" + p.split("/live/").pop() : p || "?"; };

function renderFigurePanel(slide, el) {
  const box = $("figpanel"); if (!box) return;
  const key = figKey(slide, el), entry = FIG.info[key];
  if (!entry || entry.version !== (el.version || "")) loadFigure(slide, el);
  const data = entry && entry.data;
  if (!data) { box.innerHTML = `<h4>Figure settings</h4><div class="muted">Reading the code that draws it…</div>`; return; }
  const info = data.provider;
  if (!info) { box.innerHTML = `<h4>Figure settings</h4><div class="muted">${esc(data.error || data.provider_error || "No figure_provider in deck.yaml, so liv cannot redraw this figure.")}</div>`; return; }
  const settings = info.settings || [];
  const declared = settings.map((s, i) => [s, i]).filter(([s]) => s.label || s.min != null || Array.isArray(s.choices));
  const rest = settings.map((s, i) => [s, i]).filter(([s]) => !(s.label || s.min != null || Array.isArray(s.choices)));
  const entryAt = info.entry ? `${relPath(info.entry.file)}:${info.entry.line}` : "";
  const cache = info.cache, check = (cache && cache.check) || {};
  const cacheRow = cache ? `<div class="fcache muted" title="${esc(cache.source || "")}">cache ${esc(cache.dir)} · ${cache.built ? (check.ok ? "redraws the original exactly" : check.pixels_changed != null ? `${check.pixels_changed} px differ from the original` : check.error ? "check failed" : "not checked") : "not built: the drawing code is not in the cache yet"}${cache.commit ? ` · ${esc(cache.commit)}` : ""}</div>` : "";
  const fns = (info.functions || []).map(f => `${f.name} ${relPath(f.file).split("/").pop()}:${f.line}`).join(" → ");
  const rep = FIG.report[key];
  const pct = (d) => d && d.changed != null && d.pixels ? `${(100 * d.changed / d.pixels).toFixed(1)}% of pixels changed` : d && d.size_before ? "size changed" : "";
  const busy = FIG.busy === key;
  box.innerHTML = `<h4>Figure settings <span class="muted">${data.kept_in === "code" ? "kept in the code" : "kept in deck.yaml recipe"}</span><button class="btn small ghost" id="fig-refresh" title="Read the settings from the code again">↻</button></h4>
    ${cacheRow}<div class="fcode mono" title="${esc(info.entry ? info.entry.code : "")}">${esc(entryAt)}${fns ? `<br>${esc(fns)}` : ""}</div>
    ${declared.map(([s, i]) => figControl(s, i)).join("") || `<div class="muted">No declared settings yet: ask Claude for one (it adds a keyword and a SETTINGS entry).</div>`}
    ${rest.length ? `<details${FIG.open ? " open" : ""}><summary class="muted">${rest.length} more setting${rest.length > 1 ? "s" : ""}</summary>${rest.map(([s, i]) => figControl(s, i)).join("")}</details>` : ""}
    <div class="fstatus${busy ? " busy" : ""}">${busy ? "drawing…" : rep ? `redrawn in ${rep.seconds} s · ${pct(rep.diff)}${rep.code ? ` · written into ${esc(relPath(rep.code.file).split("/").pop())}:${rep.code.line}` : ""}` : ""}</div>
    <div class="actions">${data.history ? `<button class="btn small" id="fig-before" title="Show the drawing the last redraw replaced (B)">Before / after (B)</button><button class="btn small" id="fig-undo" title="Put back the previous drawing and its settings">Undo redraw</button>` : ""}</div>`;
  const det = box.querySelector("details"); if (det) det.ontoggle = () => { FIG.open = det.open; };
  box.querySelectorAll("[data-fs]").forEach(inp => {
    const s = settings[+inp.dataset.fs];
    if (inp.type === "range") inp.oninput = () => { const n = inp.parentElement.querySelector('input[type="number"]'); if (n) n.value = inp.value; };
    if (inp.type === "color") inp.oninput = () => { const m = inp.parentElement.querySelector(".mono"); if (m) m.textContent = inp.value; };
    inp.onchange = () => {
      const value = figValue(s, inp);
      if (JSON.stringify(value) === JSON.stringify(s.value)) return;
      s.value = value;
      setFigure(slide, el, { [s.name]: value });
    };
    inp.onkeydown = (e) => e.stopPropagation();
  });
  const rf = $("fig-refresh"); if (rf) rf.onclick = () => { delete FIG.info[key]; renderFigurePanel(slide, el); };
  const bf = $("fig-before"); if (bf) bf.onclick = () => toggleBefore();
  const un = $("fig-undo"); if (un) un.onclick = () => undoFigure(slide, el);
}

async function setFigure(slide, el, values) {
  const key = figKey(slide, el);
  if (FIG.busy) { FIG.pending = { slide, el, values: { ...(FIG.pending && FIG.pending.key === key ? FIG.pending.values : {}), ...values }, key }; return; }
  FIG.busy = key; FIG.before = false;
  renderOverlay(current() || slide); renderFigurePanel(slide, el);
  const r = await post("/api/figure/set", { slide: slide.id, figure: el.id, set: values });
  FIG.busy = null;
  if (r.ok) FIG.report[key] = r.report; else { toast(r.error || "the redraw failed", "error"); delete FIG.info[key]; }
  const s = current(), sel = selected();
  if (s) renderOverlay(s);
  if (s && sel && figKey(s, sel) === key) renderFigurePanel(s, sel);
  if (FIG.pending) { const p = FIG.pending; FIG.pending = null; setFigure(p.slide, p.el, p.values); }
}

async function undoFigure(slide, el) {
  const key = figKey(slide, el);
  if (FIG.busy) return;                                    // a redraw is still running
  FIG.busy = key; renderOverlay(slide);
  const r = await post("/api/figure/undo", { slide: slide.id, figure: el.id });
  FIG.busy = null; delete FIG.report[key];
  if (!r.ok) toast(r.error || "undo failed", "error");
  const s = current(); if (s) renderOverlay(s);
}

function toggleBefore() {
  const slide = current(), el = selected(); if (!slide || !el || el.kind !== "image") return;
  const node = $("stage").querySelector(`.el[data-el="${CSS.escape(el.id)}"]`); const img = node && node.querySelector("img"); if (!img) return;
  if (FIG.before) { FIG.before = false; return renderSlideView(true); }
  const probe = new Image();
  probe.onload = () => {
    FIG.before = true;
    const clip = node.querySelector(".clip");
    if (clip) Object.assign(clip.style, { left: "0", top: "0", width: "100%", height: "100%" });
    Object.assign(img.style, { left: "0", top: "0", width: "100%", height: "100%", objectFit: "contain" });
    img.src = probe.src;
    renderOverlay(slide);
  };
  probe.onerror = () => {};                                // no earlier drawing of this figure yet: nothing to show
  probe.src = `/api/figure/before?${figQuery(slide, el)}&t=${Date.now()}`;
}

// ------------------------------------------------------------------------------------------------- editing ---
function startEdit(eid) {
  const slide = current(); if (!slide) return;
  const el = elementMap(slide)[eid]; if (!el || el.locked || el.kind !== "text" || el.id === "number" || el.hint) return;
  const node = $("stage").querySelector(`.el[data-el="${CSS.escape(eid)}"]`); if (!node) return;
  if (node.classList.contains("off") || node.closest(".off")) return;        // hidden at this step: nothing to edit
  const txt = node.querySelector(".txt"); if (!txt) return;
  if (S.editing) { if (S.editing.body) return; finishEdit(true); }
  select(eid);
  // one plain text while edited, the newlines in it: paragraphs with bullets (.para) and numbers kept on one line (.nb)
  // are spans, and a newline typed inside a nowrap .nb would read back as a space
  if (txt.firstElementChild) txt.textContent = txt.textContent;
  txt.contentEditable = "plaintext-only";
  if (txt.contentEditable !== "plaintext-only") txt.contentEditable = "true";
  txt.spellcheck = true;
  node.classList.add("editing"); $("stage").classList.add("editing");
  // expect what is on screen (the DOM may already show a commit the server has not pushed back yet)
  S.editing = { eid, node, txt, original: txt.textContent, slide: slide.id };
  txt.focus();
  const range = document.createRange(); range.selectNodeContents(txt);
  if (txt.textContent !== "…") range.collapse(false);                   // a new line's placeholder: selected, typing replaces it
  const sel = getSelection(); sel.removeAllRanges(); sel.addRange(range);
  if (S.typeAhead) { const t = S.typeAhead.text; S.typeAhead = null; if (t) document.execCommand("insertText", false, t); }
  // Enter: a new line. In a slide's own bullets that is a new bullet with the caret in it (toBodyEdit), in This week /
  // Overview a new point after this line; elsewhere, and Shift-Enter in a bullet, a line break in the text. Esc,
  // Cmd/Ctrl-Enter, Tab or a click outside: done, the text kept. Ctrl-Z or Cmd-Z backs the whole edit out (the text as
  // it was, nothing written); right after the edit it undoes it (one op).
  txt.onkeydown = (e) => {
    const mod = e.metaKey || e.ctrlKey;
    if (mod && !e.shiftKey && e.key.toLowerCase() === "z") { e.preventDefault(); finishEdit(false); }
    else if (e.key === "Escape" || (e.key === "Enter" && mod)) { e.preventDefault(); finishEdit(true); }
    else if (e.key === "Enter" && !e.shiftKey && el.parent === "body" && !el.deck_level && ownBody(slide)) { e.preventDefault(); toBodyEdit(slide, el); }
    else if (e.key === "Enter" && !e.shiftKey && el.deck_level && el.bullet) { e.preventDefault(); newPointAfter(slide); }
    else if (e.key === "Enter") { e.preventDefault(); document.execCommand("insertLineBreak"); }
    else if (e.key === "Tab" && el.bullet && weekly()) { e.preventDefault(); finishEdit(true).then(() => shiftLevel(eid, e.shiftKey, true)); }
    else if (e.key === "Tab") { e.preventDefault(); finishEdit(true).then(() => cycle(e.shiftKey ? -1 : 1)); }
    e.stopPropagation();
  };
  txt.onpaste = (e) => { e.preventDefault(); document.execCommand("insertText", false, (e.clipboardData.getData("text/plain") || "").replace(/\r/g, "")); };
  txt.oninput = () => { const slideNow = current(); if (slideNow) { measureLive(node, el, slide); } };
  txt.onblur = () => setTimeout(() => { if (S.editing && S.editing.txt === txt) finishEdit(true); }, 0);
}
function measureLive(node, el, slide) {
  const txt = node.querySelector(".txt");
  const h = (node.classList.contains("role-takeaway") ? node.querySelector(".bar") : txt).scrollHeight * PT;
  const over = el.box ? h > el.box[3] + 0.75 : false;
  node.classList.toggle("overflow", over);
  const n = words(txt.innerText);
  $("slide-badges").querySelector(".badge").textContent = `${n} words in this box`;
}
async function finishEdit(keep) {
  const ed = S.editing; if (!ed) return;
  if (ed.body) return finishBodyEdit(keep);
  S.editing = null;
  const text = ed.txt.innerText.replace(/ /g, " ").replace(/\n+$/, "");
  ed.txt.contentEditable = "false"; ed.txt.removeAttribute("contenteditable");
  ed.node.classList.remove("editing"); $("stage").classList.remove("editing");
  if (keep && text !== ed.original) {
    const res = await commit({ op: "set_text", at: `${ed.slide}/${ed.eid}`, text, expect: ed.original });
    if (!res.ok) {
      renderSlideView(true);
      toast(`Not saved (${res.error || "refused"}). Your text: “${text.slice(0, 80)}${text.length > 80 ? "…" : ""}”`, "error",
        { label: "Apply anyway", run: () => op({ op: "set_text", at: `${ed.slide}/${ed.eid}`, text }) });
    }
  } else {
    renderSlideView(true);
  }
  if (S.deferred) { S.deferred = false; renderAll(); }
}
// the text being edited before and after the caret (a selection is what the Enter replaces)
function splitAtCaret(txt) {
  const sel = getSelection(), all = txt.textContent;
  if (!sel.rangeCount || !txt.contains(sel.getRangeAt(0).startContainer)) return [all, ""];
  const r = sel.getRangeAt(0), a = document.createRange(), b = document.createRange();
  a.selectNodeContents(txt); a.setEnd(r.startContainer, r.startOffset);
  b.selectNodeContents(txt); b.setStart(r.endContainer, r.endOffset);
  return [a.toString(), b.toString()];
}
// Enter in one of a slide's own bullets edited alone: a new bullet below it (the text after the caret goes with it),
// the caret in it, and typing goes on there; Enter again, Backspace at a line's start, Tab and the arrows work as in
// the box's editor, which runs underneath ("lines": no box outline, the line being typed tinted as an edited text), so
// the bullets are written once when done (set_body) and Ctrl-Z backs them all out. When done the bullet with the caret
// is the selection, not the box.
function toBodyEdit(slide, el) {
  const ed = S.editing; if (!ed || ed.body) return;
  const [before, after] = splitAtCaret(ed.txt);
  S.editing = null;
  ed.txt.onblur = null; ed.txt.contentEditable = "false"; ed.txt.removeAttribute("contenteditable");
  ed.node.classList.remove("editing"); $("stage").classList.remove("editing");
  startBodyEdit(slide, 0, 0, { k: +el.id.split(".")[1], text: before + after, at: before.length });
  if (S.editing && S.editing.body) document.execCommand("insertParagraph");
}
// Enter in a This week or Overview line (drawn from the deck's sections): the line keeps the text before the caret and
// a new point after it takes the rest (what + bullet adds: on Overview the rest is its sentence, on This week its label).
// With nothing before the caret (Enter at a line's start, or on a new point's "…") the line stays as it is, so no
// label is emptied. Keys typed before the new point opens are kept for it (S.typeAhead).
async function newPointAfter(slide) {
  const ed = S.editing; if (!ed || ed.body) return;
  const [before, after] = splitAtCaret(ed.txt), split = !!before.trim(), rest = split ? after.trim() : "";
  if (split) ed.txt.textContent = before;
  S.typeAhead = { text: "", until: performance.now() + 3000 };
  await finishEdit(true);
  if (slide.template === "overview") await addPoint(slide, "…", rest);
  else await addPoint(slide, rest || "…");
  if (!S.pendingEdit) S.typeAhead = null;
}
addEventListener("keydown", (e) => {
  const t = S.typeAhead; if (!t || S.editing) return;
  if (performance.now() > t.until) { S.typeAhead = null; return; }
  if (e.key.length === 1 && !e.metaKey && !e.ctrlKey) t.text += e.key;
  e.preventDefault(); e.stopImmediatePropagation();
}, true);
function cycle(dir) {
  const slide = current(); if (!slide) return;
  const ids = slide.elements.filter(e => e.kind === "text" && e.id !== "number" && !$("stage").querySelector(`.el[data-el="${CSS.escape(e.id)}"]`)?.closest(".off")).map(e => e.id);
  if (!ids.length) return;
  const k = Math.max(0, ids.indexOf(S.sel)); const next = ids[(k + dir + ids.length) % ids.length];
  startEdit(next);
}

// a selected text box clicked again: its bullets as one text (Enter: a new bullet; Shift-Enter: a line break in the
// bullet; Backspace at a line's start joins it to the line above; Tab / Shift-Tab: in and out on weekly decks; Esc,
// Cmd/Ctrl-Enter or a click outside: done, one op, one undo; Ctrl-Z or Cmd-Z: all of it backed out)
function ownBody(slide) {
  const g = elementMap(slide).body, lines = (slide.elements || []).filter(e => e.parent === "body");
  return g && g.kind === "group" && lines.length && !lines.some(e => e.deck_level || e.hint) ? g : null;
}
function lineStyle(base, level) {
  const roles = theme().roles || {}, two = roles.body2 || {};
  const st = level === 2 ? { ...base, size: two.size || base.size, leading: two.leading || base.leading, italic: two.italic ?? base.italic, weight: two.weight || base.weight } : base;
  const indent2 = (theme().weekly || {}).indent2 || 24;
  return textStyle(st) + (weekly() ? `;${bulletStyle(st, indent2 * (level - 1), (theme().weekly || {}).indent || 24)}` : "");
}
// `carry` {k, text, at}: a bullet that was being edited alone (toBodyEdit), shown with what was typed, the caret at `at`
function startBodyEdit(slide, x, y, carry = null) {
  if (S.editing || !ownBody(slide)) return;
  const node = $("stage").querySelector('.el[data-el="body"]'); if (!node) return;
  const lines = slide.elements.filter(e => e.parent === "body");
  const base = (lines.find(l => (l.level || 1) === 1) || lines[0]).style || {};
  S.editing = { body: true, node, slide: slide.id, lines, base, bullet: !!carry };
  node.style.setProperty("--gap", getComputedStyle(node).rowGap);
  node.classList.remove("off");
  node.innerHTML = lines.map((l, k) => `<div class="bline${weekly() ? " dot" : ""}" data-k="${k}" data-level="${l.level || 1}" data-step="${l.step || 1}"${l.until ? ` data-until="${l.until}"` : ""} style="${lineStyle(base, l.level || 1)}">${esc(carry && carry.k === k ? carry.text : l.text) || "<br>"}</div>`).join("");
  node.classList.add("body-edit", "editing"); $("stage").classList.add("editing");
  node.classList.toggle("lines", !!carry);
  node.contentEditable = "true"; node.spellcheck = true;
  $("overlay").querySelectorAll(carry ? ".handle, .sel" : ".handle").forEach(h => h.remove());
  node.focus();
  const range = document.caretRangeFromPoint && document.caretRangeFromPoint(x, y), sel = getSelection();
  sel.removeAllRanges();
  const line = carry && node.querySelector(`.bline[data-k="${carry.k}"]`);
  if (line) { const t = line.firstChild, r = document.createRange(); if (t && t.nodeType === 3) r.setStart(t, Math.min(carry.at, t.length)); else r.setStart(line, 0); r.collapse(true); sel.addRange(r); }
  else if (range && node.contains(range.startContainer)) sel.addRange(range);
  else { const r = document.createRange(); r.selectNodeContents(node.lastElementChild || node); r.collapse(false); sel.addRange(r); }
  const block = () => { const a = getSelection().anchorNode; const b = a && (a.nodeType === 1 ? a : a.parentElement); return b && b.closest(".bline"); };
  const mark = () => {                                     // the line the caret is in: tinted (lines mode), selected when done
    const b = block(); if (!b || !node.contains(b) || !S.editing || S.editing.node !== node) return;
    S.editing.cur = b; node.querySelectorAll(".bline.cur").forEach(x => x !== b && x.classList.remove("cur")); b.classList.add("cur");
  };
  node.onkeyup = node.onmouseup = node.oninput = mark; mark();
  node.onkeydown = (e) => {
    if ((e.metaKey || e.ctrlKey) && !e.shiftKey && e.key.toLowerCase() === "z") { e.preventDefault(); finishBodyEdit(false); }   // backs it all out
    else if (e.key === "Escape" || (e.key === "Enter" && (e.metaKey || e.ctrlKey))) { e.preventDefault(); node.blur(); }
    else if (e.key === "Enter" && e.shiftKey) { e.preventDefault(); document.execCommand("insertLineBreak"); }   // a line break in the bullet
    else if (e.key === "Tab") {
      e.preventDefault();
      const b = block(); if (!b || !weekly()) return;
      const level = Math.max(1, Math.min(2, (+b.dataset.level || 1) + (e.shiftKey ? -1 : 1)));
      b.dataset.level = String(level); b.setAttribute("style", lineStyle(base, level));
    }
    e.stopPropagation();
  };
  node.onpaste = (e) => { e.preventDefault(); document.execCommand("insertText", false, (e.clipboardData.getData("text/plain") || "").replace(/\r/g, "")); };
  node.onblur = () => setTimeout(() => { if (S.editing && S.editing.node === node) finishBodyEdit(true); }, 0);
}
async function finishBodyEdit(keep) {
  const ed = S.editing; if (!ed || !ed.body) return;
  S.editing = null;
  const node = ed.node;
  node.contentEditable = "false"; node.removeAttribute("contenteditable"); node.onkeydown = node.onpaste = node.onblur = node.onkeyup = node.onmouseup = node.oninput = null;
  node.classList.remove("body-edit", "editing", "lines"); $("stage").classList.remove("editing");
  const blocks = [];                                       // each line as typed, with the line it came from (data-k)
  for (const c of node.childNodes) {
    const text = (c.nodeType === 3 ? c.textContent : c.innerText || "").replace(/\u00a0/g, " ").trim();   // its line breaks stay
    const d = c.nodeType === 1 ? c.dataset : {};
    blocks.push({ text, k: d.k != null ? +d.k : null, level: +(d.level || 1), step: +(d.step || 1), until: d.until ? +d.until : null, cur: c === ed.cur });
  }
  const seen = new Set();                                  // a split line: the half that kept its text keeps its keys
  const order = blocks.map((b, i) => i).sort((i, j) => (blocks[j].text === (ed.lines[blocks[j].k] || {}).text) - (blocks[i].text === (ed.lines[blocks[i].k] || {}).text));
  for (const i of order) { const b = blocks[i]; if (b.k == null || !b.text || seen.has(b.k)) b.k = null; else seen.add(b.k); }
  const lines = blocks.filter(b => b.text).map(b => ({ text: b.text, level: b.level, step: b.step, ...(b.until ? { until: b.until } : {}), ...(b.k != null ? { from: b.k } : {}) }));
  const same = lines.length === ed.lines.length && lines.every((l, k) => l.from === k && l.text === ed.lines[k].text && l.level === (ed.lines[k].level || 1));
  if (keep && !same) {
    const r = await commit({ op: "set_body", slide: ed.slide, lines, expect: ed.lines.map(l => l.text) });
    if (!r.ok) toast(`Not saved (${r.error || "refused"})`, "error");
  }
  if (keep && ed.bullet) {                                 // begun by Enter in a bullet: the bullet with the caret is selected
    const i = blocks.findIndex(b => b.cur), n = blocks.slice(0, i + 1).filter(b => b.text).length;
    if (i >= 0) S.sel = n ? `body.${n - 1}` : null;
  }
  renderSlideView(true);
  if (ed.bullet) select(S.sel);
  if (S.deferred) { S.deferred = false; renderAll(); }
}

async function setBox(el, box) {
  const slide = current(); if (!slide || !el) return;
  const r = [Math.round(box[0] * 2) / 2, Math.round(box[1] * 2) / 2, Math.max(8, Math.round(box[2] * 2) / 2), Math.max(8, Math.round(box[3] * 2) / 2)];
  const expect = el.pinned || el.extra ? el.box : null;
  el.box = r; el.pinned = true;                           // optimistic: the next key press builds on this value
  await op({ op: "set_box", at: `${slide.id}/${el.id}`, box: r, expect }, { toastText: false });
}
async function setPoints(el, start, end) {
  const slide = current(); if (!slide || !el) return;
  const expect = [el.start, el.end];
  el.start = start; el.end = end;
  await op({ op: "set_points", at: `${slide.id}/${el.id}`, from: start, to: end, expect }, { toastText: false });
}
async function setSize(el, size) {
  const slide = current(); if (!slide || !el) return;
  const floor = ["cite", "number"].includes(el.role) ? 8 : floorFor(slide, el);
  const v = Math.max(floor, Math.min(96, size));
  if (el.style) el.style.size = v;                         // optimistic, so [ [ [ steps 24 -> 18
  await op({ op: "set_style", at: `${slide.id}/${el.id}`, style: { size: v } }, { toastText: false });
}
async function demote() {
  const slide = current(), el = selected(); if (!slide || !el || el.kind !== "text") return;
  await op({ op: "demote_to_notes", at: `${slide.id}/${el.id}`, expect: el.text }); S.sel = null;
}
async function promote() {
  const slide = current(), el = selected(); if (!slide || !el || el.kind !== "text") return;
  await op({ op: "promote_to_takeaway", at: `${slide.id}/${el.id}`, expect: el.text }); S.sel = "takeaway";
}
async function spill() {
  const slide = current(), el = selected(); if (!slide) return;
  await op(el && el.kind === "text" ? { op: "spill_to_appendix", slide: slide.id, at: `${slide.id}/${el.id}` } : { op: "spill_to_appendix", slide: slide.id });
}
async function removeSelected() {
  const slide = current(), el = selected(); if (!slide || !el || el.locked) return;
  if (el.role === "agenda" && !el.extra) {
    const m = el.id.match(/^items\.(.+)$/);
    if (m) {
      const remaining = (S.deck.agenda || []).filter(a => a.id !== m[1]).map(a => ({ id: a.id, text: a.text }));
      S.sel = null;
      await op({ op: "set_agenda", agenda: remaining });
      return;
    }
  }
  await op({ op: "remove_element", at: `${slide.id}/${el.id}`, expect: el.kind === "text" && !el.hint ? el.text : undefined }); S.sel = null;
}

// ------------------------------------------------------------------------------------------- drag and resize ---
function startDrag(e, el, handle, onClick = null) {
  if (e.button !== 0) return;
  const slide = current(); if (!slide) return;
  const box = elBox(el, slide); if (!box) return;
  e.preventDefault(); e.stopPropagation();
  const k = PT / S.scale;                                 // px -> pt at the current zoom
  const node = $("stage").querySelector(`.el[data-el="${CSS.escape(el.id)}"]`);
  const others = slide.elements.filter(o => o.id !== el.id && !o.parent && o.kind !== "line" && o.kind !== "arrow" && o.box).map(o => o.box);
  S.drag = { el, handle, startX: e.clientX, startY: e.clientY, box: box.slice(), node, others, moved: false, aspect: box[2] / box[3] };
  const move = (ev) => {
    const d = S.drag; if (!d) return;
    let dx = (ev.clientX - d.startX) * k, dy = (ev.clientY - d.startY) * k;
    if (!d.moved && Math.hypot(ev.clientX - d.startX, ev.clientY - d.startY) < 3) return;   // a click, not a move
    d.moved = true;
    let [x, y, w, h] = d.box;
    const constrain = !handle && ev.shiftKey;
    const axis = Math.abs(dx) >= Math.abs(dy) ? 0 : 1;
    if (constrain) { if (axis === 0) dy = 0; else dx = 0; }
    if (!handle) { x += dx; y += dy; }
    else {
      if (handle.includes("e")) w += dx; if (handle.includes("s")) h += dy;
      if (handle.includes("w")) { x += dx; w -= dx; } if (handle.includes("n")) { y += dy; h -= dy; }
      if (el.kind === "image" || ev.shiftKey) {            // keep aspect
        if (handle.length === 2) { h = w / d.aspect; if (handle.includes("n")) y = d.box[1] + d.box[3] - h; }
        else if (handle === "e" || handle === "w") { h = w / d.aspect; } else { w = h * d.aspect; }
      }
      w = Math.max(8, w); h = Math.max(8, h);
    }
    const snapped = snap([x, y, w, h], d.others, !handle, handle);
    const bars = !handle && !constrain ? equalSpacing(snapped.box, d.others, 4 / Math.max(S.scale, 0.3)) : [];
    if (constrain) snapped.box[1 - axis] = d.box[1 - axis];
    hud(ev, (handle ? snapped.box.slice(2) : snapped.box.slice(0,2)).map(Math.round).join(handle ? " × " : ", "));
    d.current = snapped.box;
    const p = pxBox(snapped.box);
    Object.assign(d.node.style, { left: `${snapped.box[0]}pt`, top: `${snapped.box[1]}pt`, width: `${snapped.box[2]}pt`, height: `${snapped.box[3]}pt` });
    const sel = $("overlay").querySelector(".sel"); if (sel) Object.assign(sel.style, { left: `${p.left}px`, top: `${p.top}px`, width: `${p.width}px`, height: `${p.height}px` });
    $("overlay").querySelectorAll(".handle, .guide, .spacing-guide").forEach(n => n.remove());
    for (const g of snapped.guides) { const gl = document.createElement("div"); gl.className = `guide ${g.axis}`; gl.style[g.axis === "v" ? "left" : "top"] = `${g.pos * S.scale / PT}px`; $("overlay").appendChild(gl); }
    for (const bar of bars) {
      const sg = document.createElement("div"); sg.className = "spacing-guide";
      Object.assign(sg.style, bar.axis === 0
        ? { left: `${bar.a * S.scale / PT}px`, top: `${bar.c * S.scale / PT}px`, width: `${Math.max(1, (bar.b - bar.a) * S.scale / PT)}px`, height: "2px" }
        : { top: `${bar.a * S.scale / PT}px`, left: `${bar.c * S.scale / PT}px`, height: `${Math.max(1, (bar.b - bar.a) * S.scale / PT)}px`, width: "2px" });
      $("overlay").appendChild(sg);
    }
  };
  const up = async (ev) => {
    removeEventListener("pointermove", move); removeEventListener("pointerup", up);
    const d = S.drag; S.drag = null;
    if (!d) return;
    hideHud();
    if (d.moved && d.current && !handle && e.altKey) { renderSlideView(true); await commands.paste([el],d.current[0]-box[0],d.current[1]-box[1]); }
    else if (d.moved && d.current) await setBox(d.el, d.current);
    else { renderOverlay(slide); if (onClick) onClick(ev); }
  };
  addEventListener("pointermove", move); addEventListener("pointerup", up);
}
function snap(box, others, moving, handle = "se") {
  const th = theme(), m = th.margin || 48, tol = 5 / Math.max(S.scale, 0.3);
  let [x, y, w, h] = box;
  const xs = [m, PAGE_W - m, PAGE_W / 2], ys = [m, PAGE_H - m, PAGE_H / 2, (th.bands || {}).content_top || 116, (th.bands || {}).bar_top || 440];
  for (const o of others) { xs.push(o[0], o[0] + o[2], o[0] + o[2] / 2); ys.push(o[1], o[1] + o[3], o[1] + o[3] / 2); }
  const guides = [];
  const cand = (edges, targets) => { let best = null; for (const [e, offset] of edges) for (const t of targets) { const d = t - e; if (Math.abs(d) < tol && (!best || Math.abs(d) < Math.abs(best.d))) best = { d, t, offset }; } return best; };
  if (moving) {
    const sx = cand([[x, 0], [x + w, w], [x + w / 2, w / 2]], xs); if (sx) { x += sx.d; guides.push({ axis: "v", pos: sx.t }); }
    const sy = cand([[y, 0], [y + h, h], [y + h / 2, h / 2]], ys); if (sy) { y += sy.d; guides.push({ axis: "h", pos: sy.t }); }
  } else {
    if (/[we]/.test(handle)) {
      const west = handle.includes("w"), sx = cand([[west ? x : x+w,0]],xs);
      if (sx && w + (west ? -sx.d : sx.d) > 0) { if (west) x += sx.d; w += west ? -sx.d : sx.d; guides.push({axis:"v",pos:sx.t}); }
    }
    if (/[ns]/.test(handle)) {
      const north = handle.includes("n"), sy = cand([[north ? y : y+h,0]],ys);
      if (sy && h + (north ? -sy.d : sy.d) > 0) { if (north) y += sy.d; h += north ? -sy.d : sy.d; guides.push({axis:"h",pos:sy.t}); }
    }
  }
  return { box: [x, y, w, h], guides };
}

// --------------------------------------------------------------------------------------- several at once ---
// A drag that starts on empty stage (or on the grey around the slide) draws a rectangle and selects every element
// with a part in it (so a slide-wide band or background shape is taken often: the user's choice, DESIGN 26); Shift
// keeps what was selected and adds to it, Shift-click adds or drops one element. Several selected move
// together (a drag of any of them, the arrow keys) and go together (Delete): each is one op list, so one write and one
// undo, and every op carries what this page saw (`expect`).
const placePx = (n, p) => Object.assign(n.style, { left: `${p.left}px`, top: `${p.top}px`, width: `${p.width}px`, height: `${p.height}px` });
function unionBox(boxes) {
  const x = Math.min(...boxes.map(b => b[0])), y = Math.min(...boxes.map(b => b[1]));
  return [x, y, Math.max(...boxes.map(b => b[0] + b[2])) - x, Math.max(...boxes.map(b => b[1] + b[3])) - y];
}
function topOf(node, slide) {                             // the element a click on this node selects among several
  const map = elementMap(slide); let el = map[node.dataset.el];
  while (el && el.parent) el = map[el.parent];
  return el || null;
}
function selectionIds(slide) {                            // what is selected now, as ids that can join several
  const many = multi(); if (many.length) return many.map(e => e.id);
  const map = elementMap(slide); let el = selected();
  while (el && el.parent) el = map[el.parent];
  return groupable(el) ? [el.id] : [];
}
function selectMany(ids) {
  nav.clearSelection();
  const slide = current(); if (!slide) return;
  const want = new Set(ids), keep = slide.elements.filter(e => want.has(e.id) && groupable(e)).map(e => e.id);
  if (keep.length < 2) return select(keep[0] || null);
  S.sel = null; S.multi = { slide: slide.id, ids: keep }; LINK.picked = true;
  $("stage").querySelectorAll(".el.selected").forEach(n => n.classList.remove("selected"));
  renderOverlay(slide); renderInspector(); anim.render(); scheduleState(); renderChip();
}
function pruneMulti() {                                   // another slide, or some of them gone: what is left of it
  if (!S.multi) return;
  const left = multi().map(e => e.id);
  if (left.length > 1) { S.multi.ids = left; return; }
  S.multi = null; if (left.length === 1) S.sel = left[0];
}
function touched(slide, r) {                              // the elements with a part in the rectangle r (pt)
  return slide.elements.filter(el => groupable(el) && isOn(el, S.step)).filter(el => {
    const b = elBox(el, slide);
    return b && b[0] < r[0] + r[2] && b[0] + b[2] > r[0] && b[1] < r[1] + r[3] && b[1] + b[3] > r[1];
  });
}
function renderManyOverlay(ov, slide) {
  const boxes = [], vis = multi().filter(el => isOn(el, S.step));
  for (const el of vis) {
    const box = elBox(el, slide); if (!box) continue;
    boxes.push(box);
    const d = document.createElement("div"); d.className = "sel many" + (el.kind === "image" ? " image" : ""); d.dataset.el = el.id;
    placePx(d, pxBox(box)); ov.appendChild(d);
  }
  if (!boxes.length) return;
  const g = document.createElement("div"); g.className = "sel-group"; placePx(g, pxBox(unionBox(boxes))); ov.appendChild(g);
  extraHandles(slide,vis);
}
function renderManyInspector() {
  const many = multi();
  $("sel-id").textContent = `${many.length} elements`;
  $("panel-figure").hidden = true;
  const buildable = many.filter(canStep);
  const steps = [...new Set(buildable.map(e => e.step || 1))];
  const untils = [...new Set(buildable.map(e => e.until ?? null))];
  const sameStep = steps.length === 1 ? steps[0] : "";
  const sameUntil = untils.length === 1 && untils[0] != null ? untils[0] : "";
  const stepRow = buildable.length ? `<div class="row"><label>step</label><input type="number" id="ins-step" value="${sameStep}" placeholder="–" min="1" max="9"><label>until</label><input type="number" id="ins-until" value="${sameUntil}" placeholder="–" min="2" max="10"><span class="muted">for ${buildable.length} selected</span></div>` : "";
  $("inspector").innerHTML = `<div class="row"><span class="mono">${many.map(e => esc(e.id)).join(", ")}</span></div>
    ${stepRow}
    <div class="muted">Drag one of them to move them all; arrows nudge them (⇧ 10 pt); ⌫ removes them; ⇧-click adds or drops one; Esc selects none. Each is one undo.</div>
    <div class="actions"><button class="btn small danger" id="ins-remove" title="⌫">Remove ${many.length}</button></div>`;
  const stp = $("ins-step");
  if (stp) stp.onchange = () => {
    const v = parseInt(stp.value, 10);
    if (!v || v < 1 || v > 9) return;
    op(buildable.map(e => ({ op: "set_step", at: `${current().id}/${e.id}`, step: v })), { toastText: false });
  };
  const unt = $("ins-until");
  if (unt) unt.onchange = () => {
    const v = unt.value ? parseInt(unt.value, 10) : null;
    op(buildable.map(e => ({ op: "set_step", at: `${current().id}/${e.id}`, until: v })), { toastText: false });
  };
  $("ins-remove").onclick = () => removeMany();
}
// Shift-click: an element in or out of the selection. A press on one of several selected: they move together, and
// a click without a move selects that one alone. Anything else is the click of one element (false).
function pickMany(e, node, slide) {
  if (e.button !== 0) return false;
  const top = topOf(node, slide);
  if (e.shiftKey) {
    e.preventDefault();
    if (!groupable(top)) return true;                     // the page number, the guidance: they do not join
    const ids = selectionIds(slide), k = ids.indexOf(top.id);
    if (k >= 0) {
      ids.splice(k, 1);
      startGroupDrag(e, slide, multi().length > 1 ? multi() : [top], () => selectMany(ids));
    } else {
      ids.push(top.id);
      selectMany(ids);
    }
    return true;
  }
  if (top?.group && !top.locked) {
    const members = slide.elements.filter(el => el.group === top.group && groupable(el));
    selectMany(members.map(el => el.id));
    startGroupDrag(e,slide,members); return true;
  }
  const many = multi();
  if (many.length > 1 && top && many.some(m => m.id === top.id)) { startGroupDrag(e, slide, many, () => select(top.id)); return true; }
  return false;
}
function startMarquee(e, slide) {
  if (e.button !== 0) return;
  const active = document.activeElement;                  // no text selection while dragging, but a click still takes
  if (active && active !== document.body && active.blur) active.blur();     // the focus from the notes, as it did
  e.preventDefault();
  const base = e.shiftKey ? selectionIds(slide) : [], x0 = e.clientX, y0 = e.clientY;
  let rect = null;
  const move = (ev) => {
    if (!rect && Math.hypot(ev.clientX - x0, ev.clientY - y0) < 3) return;       // a click, not a drag
    const ob = $("stage-box").getBoundingClientRect(), k = PT / S.scale, ov = $("overlay");
    const l = Math.min(x0, ev.clientX) - ob.left, t = Math.min(y0, ev.clientY) - ob.top, w = Math.abs(ev.clientX - x0), h = Math.abs(ev.clientY - y0);
    rect = [l * k, t * k, w * k, h * k];
    let m = ov.querySelector(".marquee"); if (!m) { m = document.createElement("div"); m.className = "marquee"; ov.appendChild(m); }
    placePx(m, { left: l, top: t, width: w, height: h });
    ov.querySelectorAll(".sel.hit").forEach(n => n.remove());
    for (const el of touched(slide, rect)) {
      if (base.includes(el.id)) continue;
      const d = document.createElement("div"); d.className = "sel hit"; placePx(d, pxBox(elBox(el, slide))); ov.appendChild(d);
    }
  };
  const up = () => {
    removeEventListener("pointermove", move); removeEventListener("pointerup", up);
    $("overlay").querySelectorAll(".marquee, .sel.hit").forEach(n => n.remove());
    if (rect) selectMany(base.concat(touched(current() || slide, rect).map(el => el.id)));
  };
  addEventListener("pointermove", move); addEventListener("pointerup", up);
}
// Moves every element by (dx, dy) pt as one op list: set_box or set_points, each with the value it had. The move is
// rounded once (to 0.5 pt) and added to every element as it is, so they keep their sizes and their places to each
// other (a 3 pt bar of an imported deck stays 3 pt). The new values are kept at once so a key held down builds on
// them, and put back if the server refuses.
async function moveMany(slide, els, dx, dy) {
  const mx = Math.round(dx * 2) / 2, my = Math.round(dy * 2) / 2, ops = [], before = [];
  if (!mx && !my) return null;
  for (const el of els) {
    const at = `${slide.id}/${el.id}`;
    if (el.kind === "line" || el.kind === "arrow") {
      const from = [el.start[0] + mx, el.start[1] + my], to = [el.end[0] + mx, el.end[1] + my];
      ops.push({ op: "set_points", at, from, to, expect: [el.start, el.end] });
      before.push([el, { start: el.start, end: el.end }]); el.start = from; el.end = to;
    } else if (el.box) {
      const b = el.box, box = [b[0] + mx, b[1] + my, b[2], b[3]];
      ops.push({ op: "set_box", at, box, expect: el.pinned || el.extra ? b : null });
      before.push([el, { box: b, pinned: el.pinned }]); el.box = box; el.pinned = true;
    }
  }
  if (!ops.length) return null;
  const r = await op(ops, { toastText: false });
  if (!r.ok) { for (const [el, was] of before) Object.assign(el, was); renderSlideView(true); }
  else S.seenMessages = Math.max(S.seenMessages, r.rev || 0);     // no echo: a box per element is a wall of text
  return r;
}
function startGroupDrag(e, slide, many, onClick) {
  e.preventDefault(); e.stopPropagation();
  const k = PT / S.scale, ids = new Set(many.map(m => m.id));
  const items = many.map(el => ({ el, box: elBox(el, slide), line: el.kind === "line" || el.kind === "arrow",
    node: $("stage").querySelector(`.el[data-el="${CSS.escape(el.id)}"]`) })).filter(it => it.box);
  if (!items.length) return;
  const u = unionBox(items.map(it => it.box));
  const others = slide.elements.filter(o => !ids.has(o.id) && !o.parent && o.kind !== "line" && o.kind !== "arrow" && o.box).map(o => o.box);
  const x0 = e.clientX, y0 = e.clientY;
  let moved = false, dx = 0, dy = 0;
  S.drag = { many: true };
  const move = (ev) => {
    if (!moved && Math.hypot(ev.clientX - x0, ev.clientY - y0) < 3) return;      // a click, not a move
    moved = true;
    const snapped = snap([u[0] + (ev.clientX - x0) * k, u[1] + (ev.clientY - y0) * k, u[2], u[3]], others, true);
    dx = snapped.box[0] - u[0]; dy = snapped.box[1] - u[1];
    if (ev.shiftKey) {
      if (Math.abs(ev.clientX-x0) >= Math.abs(ev.clientY-y0)) dy = 0;
      else dx = 0;
      snapped.box[0] = u[0]+dx; snapped.box[1] = u[1]+dy;
    }
    hud(ev,snapped.box.slice(0,2).map(Math.round).join(", "));
    const ov = $("overlay");
    for (const it of items) {
      if (it.node) { if (it.line) it.node.style.transform = `translate(${dx}pt, ${dy}pt)`; else Object.assign(it.node.style, { left: `${it.box[0] + dx}pt`, top: `${it.box[1] + dy}pt` }); }
      const d = ov.querySelector(`.sel.many[data-el="${CSS.escape(it.el.id)}"]`);
      if (d) placePx(d, pxBox([it.box[0] + dx, it.box[1] + dy, it.box[2], it.box[3]]));
    }
    const g = ov.querySelector(".sel-group"); if (g) placePx(g, pxBox(snapped.box));
    ov.querySelectorAll(".guide").forEach(n => n.remove());
    for (const gd of snapped.guides) { const gl = document.createElement("div"); gl.className = `guide ${gd.axis}`; gl.style[gd.axis === "v" ? "left" : "top"] = `${gd.pos * S.scale / PT}px`; ov.appendChild(gl); }
  };
  const up = async () => {
    removeEventListener("pointermove", move); removeEventListener("pointerup", up);
    S.drag = null;
    $("overlay").querySelectorAll(".guide").forEach(n => n.remove());
    hideHud();
    if (!moved) return onClick && onClick();
    if (e.altKey) { renderSlideView(true); return commands.paste(many,dx,dy); }
    if (!(await moveMany(slide, items.map(it => it.el), dx, dy))) renderSlideView(true);   // snapped back where it was
  };
  addEventListener("pointermove", move); addEventListener("pointerup", up);
}
function nudgeMany(e) {
  const slide = current(); if (!slide) return;
  const d = e.shiftKey ? 10 : 1, dx = e.key === "ArrowRight" ? d : e.key === "ArrowLeft" ? -d : 0, dy = e.key === "ArrowDown" ? d : e.key === "ArrowUp" ? -d : 0;
  return moveMany(slide, multi(), dx, dy);
}
// Delete with several selected: one list of remove_element, last first (an id that counts places, extra<k>,
// figure<k>, stays right while the ones after it go), a label left to its figure. Each is `optional`: what cannot be
// removed from this slide (a text drawn from the deck's sections or inherited from the slide it extends, a template's
// own heading, the agenda's asides) or was changed by someone else since (`expect`) is kept, and stays selected.
async function removeMany() {
  const slide = current(), many = multi(); if (!slide || many.length < 2) return;
  const ids = new Set(many.map(el => el.id)), order = slide.elements.map(el => el.id);
  const gone = many.filter(el => !(el.id.startsWith("label.") && ids.has(el.id.slice(6))))
    .sort((a, b) => order.indexOf(b.id) - order.indexOf(a.id));
  const agendaRm = new Set();
  const ops = [];
  for (const el of gone) {
    const m = el.role === "agenda" && !el.extra && el.id.match(/^items\.(.+)$/);
    if (m) { agendaRm.add(m[1]); continue; }
    ops.push({ op: "remove_element", at: `${slide.id}/${el.id}`, optional: true,
      expect: el.kind === "text" && !el.hint ? el.text : undefined });
  }
  if (agendaRm.size) {
    const remaining = (S.deck.agenda || []).filter(a => !agendaRm.has(a.id)).map(a => ({ id: a.id, text: a.text }));
    ops.push({ op: "set_agenda", agenda: remaining });
  }
  if (!ops.length) return;
  const r = await op(ops, { toastText: false });
  if (!r.ok) return;
  S.seenMessages = Math.max(S.seenMessages, r.rev || 0);  // no message on success, nor the server's echo of it
  selectMany((r.summary || "").split("; ").map(s => s.match(/^kept [^/]+\/(.+?): /)).filter(Boolean).map(m => m[1]));   // what was kept
}

// --------------------------------------------------------------------------------------------------- stage ---
document.addEventListener("pointerdown", (e) => {
  if (nav.hasSelection() && e.target.closest("#stage-wrap, #lint-pane, #side, #agent-panel")) nav.clearSelection();
  if (!S.interacting) return;
  if (e.target.closest("#stage .el-html.is-interacting, #ins-interact, #ins-widget-code")) return;
  exitInteract();
}, true);
$("stage").addEventListener("pointerdown", (e) => {
  if (isPhoneMode() || S.editing || e.button !== 0) return;
  const node = e.target.closest(".el"); const slide = current(); if (!slide) return;
  if (S.interacting && node && node.classList.contains("el-html") && S.interacting === `${slide.id}/${node.dataset.el}`) return;
  if (!node) { if (!e.shiftKey) select(null); return startMarquee(e, slide); }
  if (elementMap(slide)[node.dataset.el]?.locked) { select(node.dataset.el); return; }
  if (pickMany(e, node, slide)) return;                   // Shift-click, or a drag of one of several selected
  const was = S.sel;
  let eid = node.dataset.el;
  const group = node.closest(".el-group"); if (group && node !== group && e.detail < 2 && !node.matches(".el-text")) eid = group.dataset.el;
  if (group && was === "body" && group.dataset.el === "body" && ownBody(slide)) eid = "body";   // the box is selected: keep it
  const el = elementMap(slide)[eid];
  select(eid);
  if (el?.locked) return;
  const again = was === eid && e.detail < 2 && el && !el.hint && el.id !== "number";
  const edit = !again ? null : eid === "body" && ownBody(slide) ? (ev) => startBodyEdit(slide, ev.clientX, ev.clientY)
    : el.kind === "text" && !(el.extra && slide.template === "free") ? () => startEdit(eid) : null;
  if (el && !el.parent && !el.hint && el.kind !== "line" && el.kind !== "arrow") startDrag(e, el, null, edit);
  else if (el && (el.kind === "line" || el.kind === "arrow")) startGroupDrag(e,slide,[el]);
  else if (el && el.deck_level && el.bullet && ["this-week", "overview"].includes(slide.template)) startItemDrag(e, el, slide, edit);
  else if (edit) addEventListener("pointerup", (ev) => edit(ev), { once: true });
});
$("stage-wrap").addEventListener("pointerdown", (e) => {     // the grey around the slide: a click selects none, a drag selects
  if (isPhoneMode() || S.editing || e.target.closest("#stage-box")) return;
  const slide = current(); if (!slide) return;
  if (!e.shiftKey) select(null);
  startMarquee(e, slide);
});
// Phone view: horizontal swipe flips slides; tap selects/toggles elements without accidental drag or inline text edit.
function resolvePhoneTapId(target, slide) {
  const node = target?.closest?.(".el");
  if (!node || !slide) return null;
  let eid = node.dataset.el;
  const group = node.closest(".el-group");
  if (group && node !== group && !node.matches(".el-text")) eid = group.dataset.el;
  return elementMap(slide)[eid] ? eid : null;
}
function handlePhoneTap(target) {
  const slide = current();
  if (!slide) return;
  const eid = resolvePhoneTapId(target, slide);
  if (!eid) {
    select(null);
    return;
  }
  if (phoneMulti) {
    const curIds = picks().map(x => x.id);
    const has = curIds.includes(eid);
    const nextIds = has ? curIds.filter(id => id !== eid) : curIds.concat([eid]);
    if (nextIds.length > 1) selectMany(nextIds);
    else select(nextIds[0] || null);
    return;
  }
  if (S.sel === eid && !multi().length) select(null);
  else select(eid);
}
$("stage-wrap").addEventListener("pointerdown", (e) => {
  if (!isPhoneMode() || S.editing) return;
  if (e.pointerType === "mouse" && e.button !== 0) return;
  const pointerId = e.pointerId;
  const startX = e.clientX, startY = e.clientY;
  const target = e.target;
  let dx = 0, dy = 0, swiping = false;
  const move = (ev) => {
    if (ev.pointerId !== pointerId) return;
    dx = ev.clientX - startX;
    dy = ev.clientY - startY;
    if (Math.abs(dx) > 12 && Math.abs(dx) > Math.abs(dy) * 1.2) swiping = true;
  };
  const end = (ev) => {
    if (ev.pointerId !== pointerId) return;
    removeEventListener("pointermove", move);
    removeEventListener("pointerup", end);
    removeEventListener("pointercancel", end);
    if (ev.type === "pointercancel") return;
    dx = ev.clientX - startX;
    dy = ev.clientY - startY;
    if ((swiping || Math.abs(dx) >= 44) && Math.abs(dx) >= 44 && Math.abs(dx) > Math.abs(dy) * 1.3) {
      gotoSlide(dx < 0 ? 1 : -1);
    } else if (Math.hypot(dx, dy) < 14) {
      handlePhoneTap(target);
    }
  };
  addEventListener("pointermove", move);
  addEventListener("pointerup", end);
  addEventListener("pointercancel", end);
});
if ($("phone-multi-btn")) {
  $("phone-multi-btn").onclick = () => {
    phoneMulti = !phoneMulti;
    renderChip();
  };
}
if ($("phone-clear-sel")) {
  $("phone-clear-sel").onclick = () => {
    phoneMulti = false;
    select(null);
  };
}
$("stage").addEventListener("dblclick", (e) => {
  if (isPhoneMode() || S.editing) return;
  const htmlNode = e.target.closest(".el-html");
  if (htmlNode && !S.interacting) {
    const slide = current();
    const el = slide && elementMap(slide)[htmlNode.dataset.el];
    if (el && !el.locked) { e.preventDefault(); enterInteract(slide, el); }
    return;
  }
  const node = e.target.closest(".el-text");
  if (node) startEdit(node.dataset.el);
});
$("step-dots").addEventListener("click", (e) => { const d = e.target.closest(".sd"); if (d) setStep(+d.dataset.step); });
$("template").onchange = async (e) => { const slide = current(); if (slide) await op({ op: "set_template", slide: slide.id, template: e.target.value }); };
document.querySelectorAll("#slide-head [data-act], #steps [data-act]").forEach(b => b.onclick = () => action(b.dataset.act));

async function action(act) {
  const slide = current();
  if (act.startsWith("zoom-")) {
    S.zoom = act === "zoom-fit" ? null : act === "zoom-100" ? 1 : Math.min(4,Math.max(0.1,S.scale * (act === "zoom-in" ? 1.25 : 0.8)));
    fitStage(); renderOverlay(slide); return;
  }
  if (act === "animation-pane") { openAnimation(); return; }
  if (act === "prev-step") { if (S.step > 1) { S.step--; renderLiteSlides(); renderSlideView(); } else gotoSlide(-1, true); }
  else if (act === "next-step") { if (slide && S.step < (slide.steps || 1)) { S.step++; renderLiteSlides(); renderSlideView(); } else gotoSlide(1); }
  else if (!slide) return;
  else if (act === "insert-text") { const r = await op({ op: "add_element", slide: slide.id, element: { type: "text", text: "Text", box: [360, 240, 240, 48], style: { size: 22 } } }); if (r.ok) { S.pendingEdit = r.summary.match(/text (\S+) added/)?.[1]; } }
  else if (act === "insert-bullet") {
    if (drawnFromSections(slide)) return addPoint(slide);
    const r = await op({ op: "add_line", slide: slide.id, text: "…", step: S.step > 1 ? S.step : undefined }, { toastText: false });
    const m = r.ok && r.summary.match(/bullet (body\.\d+) added/); if (m) { S.sel = m[1]; S.pendingEdit = m[1]; }
  }
  else if (act === "insert-takeaway") {
    if (elementMap(slide).takeaway) return select("takeaway");
    const r = await op({ op: "set_takeaway", slide: slide.id, text: "So what…", expect: "" }, { toastText: false });
    if (r.ok) { S.sel = "takeaway"; S.pendingEdit = "takeaway"; }
  }
  else if (["insert-arrow","insert-line","insert-rect","insert-rounded","insert-pill","insert-ellipse"].includes(act)) {
    const kind = act.slice(7);
    const element = kind === "arrow" || kind === "line"
      ? { type: kind, from: [300, 300], to: [500, 220] }
      : { type: "rect", fill: "accent",
          box: kind === "ellipse" ? [408, 198, 144, 144] : kind === "pill" ? [400, 246, 160, 48] : [370, 215, 220, 110],
          ...(kind === "rounded" ? { radius: 12 } : kind === "pill" || kind === "ellipse" ? { radius: 999 } : {}) };
    const r = await op({op:"add_element",slide:slide.id,element});
    if (r.ok) selectAfter(slide.id,[r.summary.match(/ (\S+) added$/)[1]]);
  }
  else if (act === "insert-figure") pickFigure(slide);
  else if (["duplicate","hide","delete-slide"].includes(act)) return nav.slideAction(act);
}
// This week and Overview without bullets of their own are drawn from the deck's sections: + bullet adds a point there
function drawnFromSections(slide) {
  return weekly() && ["this-week", "overview"].includes(slide.template) && !(slide.elements || []).some(e => e.id.startsWith("body."));
}
async function addPoint(slide, label = "…", text = "") {
  const real = (S.deck.sections || []).filter(x => !x.example);
  let sec = null, after = null;
  const item = S.sel && S.sel.match(/^items\.([^.]+)(?:\.(.+))?$/), sentence = S.sel && S.sel.match(/^points\.(.+)$/);
  if (slide.template === "overview") { sec = real.find(x => x.id === slide.section); after = sentence ? sentence[1] : null; }
  else if (item) { sec = real.find(x => x.id === item[1]); after = item[2] || null; }
  sec = sec || real[real.length - 1];
  if (!sec) {                                              // no section yet: the bullet is one
    const r = await op({ op: "add_section", title: "…" }, { toastText: false });
    const m = r.ok && r.summary.match(/section (\S+) added/); if (m && slide.template === "this-week") { S.sel = `items.${m[1]}`; S.pendingEdit = S.sel; }
    return;
  }
  const r = await op({ op: "add_point", section: sec.id, label, ...(text ? { text } : {}), ...(after ? { after } : {}) }, { toastText: false });
  const m = r.ok && r.summary.match(/point (\S+) added to section (\S+)/);
  if (m) { S.sel = slide.template === "overview" ? `points.${m[1]}` : `items.${m[2]}.${m[1]}`; S.pendingEdit = S.sel; }
}
// Tab / Shift-Tab: a bullet one level in or out (weekly decks); on This week that turns a point into a section and back
async function shiftLevel(eid, out, reopen = false) {
  const slide = current(); if (!slide) return false;
  const el = elementMap(slide)[eid]; if (!el || !el.bullet || !weekly()) return false;
  if (slide.template === "overview" && eid.startsWith("points.")) return true;   // one level: each is a point's sentence
  const level = Math.max(1, Math.min(2, (el.level || 1) + (out ? -1 : 1)));
  if (level === (el.level || 1)) { if (reopen) startEdit(eid); return true; }
  const r = await op({ op: "set_level", at: `${slide.id}/${eid}`, level }, { toastText: false });
  const m = r.ok && r.summary.match(/=> (\S+)$/);
  if (m) { S.sel = m[1]; if (reopen) S.pendingEdit = m[1]; }
  else if (reopen && !r.ok) startEdit(eid);
  return true;
}
// Option-Up / Option-Down (or a drag) on This week and Overview: a point or a section one place up or down, its slides
// with it (on This week a point crosses into the section next to it; Overview lines stay in their section)
const realSections = () => (S.deck.sections || []).filter(x => !x.example);
function itemMove(slide, eid, dir) {
  const secs = realSections(), item = eid.match(/^items\.([^.]+)(?:\.(.+))?$/), sentence = eid.match(/^points\.(.+)$/);
  const within = (sec, pid) => {
    const ids = sec.points.map(p => p.id), k = ids.indexOf(pid);
    if (k < 0) return null;
    if (dir < 0 && k > 0) return { op: "move_point", point: pid, section: sec.id, after: k > 1 ? ids[k - 2] : null };
    if (dir > 0 && k < ids.length - 1) return { op: "move_point", point: pid, section: sec.id, after: ids[k + 1] };
    return null;
  };
  if (slide.template === "overview" && sentence) {
    const sec = secs.find(x => x.id === slide.section);
    return (sec && within(sec, sentence[1])) || `The ${dir < 0 ? "first" : "last"} point of this section: on This week, ⌥${dir < 0 ? "↑" : "↓"} takes it into the section ${dir < 0 ? "before" : "after"}`;
  }
  if (slide.template !== "this-week" || !item) return null;
  const si = secs.findIndex(x => x.id === item[1]); if (si < 0) return null;
  if (!item[2]) {                                          // a section: past its neighbour, with its points and slides
    if (si + dir < 0 || si + dir >= secs.length) return `The ${dir < 0 ? "first" : "last"} section already`;
    return { op: "move_section", section: secs[si].id, after: dir < 0 ? (si > 1 ? secs[si - 2].id : null) : secs[si + 1].id };
  }
  const o = within(secs[si], item[2]); if (o) return o;
  if (dir < 0 && si > 0) { const up = secs[si - 1]; return { op: "move_point", point: item[2], section: up.id, after: up.points.length ? up.points[up.points.length - 1].id : null }; }
  if (dir > 0 && si < secs.length - 1) return { op: "move_point", point: item[2], section: secs[si + 1].id, after: null };
  return `The ${dir < 0 ? "first" : "last"} point already`;
}
async function moveItem(o, slide, eid) {
  const r = await op(o, { toastText: false });
  if (!r.ok) return;
  const m = r.summary.match(/=> (\S+)$/), id = slide.template === "overview" ? eid : m && m[1];
  if (id) { S.sel = id; const s = current(); if (s && elementMap(s)[id]) select(id); }
}
async function nudgeItem(eid, dir) {
  const slide = current(); if (!slide) return;
  const o = itemMove(slide, eid, dir);
  if (o && typeof o === "object") return moveItem(o, slide, eid);   // a string says why it cannot move: not shown
}
// drag a This week or Overview line: a bar shows where it goes; on drop the point or section moves, its slides with it
function startItemDrag(e, el, slide, onClick = null) {
  if (e.button !== 0) return;
  const parse = (id) => { const m = id.match(/^items\.([^.]+)(?:\.(.+))?$/); return m ? { sec: m[1], pt: m[2] || null } : { sec: slide.section, pt: id.replace(/^points\./, "") }; };
  const rows = [...$("stage").querySelectorAll(".el.bullet.deck-level")].filter(n => !n.closest(".off")).map(n => ({ id: n.dataset.el, node: n, ...parse(n.dataset.el) }));
  const me = parse(el.id), section = slide.template === "this-week" && !me.pt;
  const mine = (r) => section ? r.sec === me.sec : r.id === el.id;
  const rest = rows.filter(r => !mine(r)); if (!rest.length) return;
  const y0 = e.clientY; let target = null, moved = false;
  const gaps = () => {                                     // [y, op] for every place it can go (client px)
    const box = (r) => r.node.getBoundingClientRect(), out = [];
    if (section) {
      const heads = rest.filter(r => !r.pt);
      heads.forEach((h, k) => out.push([box(h).top - 3, { op: "move_section", section: me.sec, after: k ? heads[k - 1].sec : null }]));
      out.push([box(rest[rest.length - 1]).bottom + 3, { op: "move_section", section: me.sec, after: heads.length ? heads[heads.length - 1].sec : null }]);
    } else {
      if (slide.template === "overview") out.push([box(rest[0]).top - 3, { op: "move_point", point: me.pt, section: me.sec, after: null }]);
      for (const r of rest) out.push([box(r).bottom + 3, { op: "move_point", point: me.pt, section: r.sec, after: r.pt }]);
    }
    return out;
  };
  const move = (ev) => {
    if (!moved && Math.abs(ev.clientY - y0) < 4) return;
    moved = true;
    const all = gaps(); if (!all.length) return;
    const [y, o] = all.reduce((a, b) => Math.abs(b[0] - ev.clientY) < Math.abs(a[0] - ev.clientY) ? b : a);
    target = o;
    rows.filter(mine).forEach(r => r.node.classList.add("item-dragging"));
    const ov = $("overlay"), ob = ov.getBoundingClientRect(), lb = rest[0].node.closest(".el-group")?.getBoundingClientRect() || rest[0].node.getBoundingClientRect();
    let bar = ov.querySelector(".item-drop"); if (!bar) { bar = document.createElement("div"); bar.className = "item-drop"; ov.appendChild(bar); }
    Object.assign(bar.style, { left: `${lb.left - ob.left}px`, width: `${lb.width}px`, top: `${y - ob.top - 1.5}px` });
  };
  const up = async () => {
    removeEventListener("pointermove", move); removeEventListener("pointerup", up);
    $("overlay").querySelector(".item-drop")?.remove();
    rows.forEach(r => r.node.classList.remove("item-dragging"));
    if (!moved && onClick) return onClick();
    if (!moved || !target) return;
    const secs = realSections(), sec = secs.find(x => x.id === me.sec);
    if (section) { const k = secs.findIndex(x => x.id === me.sec); if ((k > 0 ? secs[k - 1].id : null) === target.after) return; }
    else if (sec) { const ids = sec.points.map(p => p.id), k = ids.indexOf(me.pt); if (target.section === me.sec && (k > 0 ? ids[k - 1] : null) === target.after) return; }
    await moveItem(target, slide, el.id);
  };
  e.preventDefault();
  addEventListener("pointermove", move); addEventListener("pointerup", up);
}
function onSlideSwitched(prevId, nextId) {
  if (!prevId || !nextId || prevId === nextId) return;
  phoneMulti = false;
  renderChip();
  if (isPhoneMode() && agentChat) agentChat.handleSlideSwitch(nextId);
}
function gotoSlide(dir, lastStep = true, range = false) {
  const slides = S.deck.slides; const k = slides.findIndex(s => s.id === S.slideId);
  const n = Math.max(0, Math.min(slides.length - 1, k + dir));
  if (n === k) return;
  const prevId = S.slideId;
  const keepSlideSel = nav.hasSelection();
  exitInteract();
  S.slideId = slides[n].id; S.step = lastStep ? lastStepOf(slides[n]) : 1; S.sel = null; S.multi = null;
  if (keepSlideSel) nav.selectSlide(S.slideId, range);
  renderAll();
  const th = $("thumbs").children[n]; if (th) th.scrollIntoView({ block: "nearest" });
  onSlideSwitched(prevId, S.slideId);
}
async function pickFigure(slide) {
  const r = await fetch("/api/files").then(r => r.json()).catch(() => null);
  const files = (r && r.files) || [];
  const choice = prompt(`Figure file, relative to the deck folder (recent: ${files.slice(0, 6).map(f => f.path).join(", ")}).\nOr drop an image file onto the slide.`, files[0] ? files[0].path : "figures/");
  if (!choice) return;
  await op({ op: "add_figure", slide: slide.id, src: choice.trim() });
}

// drag-and-drop images from the Finder onto the slide (copied into figures/) or onto the filmstrip (new slide each)
for (const target of [$("stage-wrap"), $("film")]) {
  target.addEventListener("dragover", (e) => { if ([...e.dataTransfer.types].includes("Files")) { e.preventDefault(); document.body.classList.add("drop-target"); } });
  target.addEventListener("dragleave", () => document.body.classList.remove("drop-target"));
  target.addEventListener("drop", async (e) => {
    if (![...e.dataTransfer.types].includes("Files")) return;
    e.preventDefault(); document.body.classList.remove("drop-target");
    const files = [...e.dataTransfer.files].filter(f => /^image\//.test(f.type));
    for (const file of files) {
      const data = await new Promise(r => { const fr = new FileReader(); fr.onload = () => r(fr.result); fr.readAsDataURL(file); });
      const up = await post("/api/upload", { name: file.name, data });
      if (!up.ok) { toast(up.error, "error"); continue; }
      const slide = current();
      if (target === $("film") || !slide) await op({ op: "add_slide", after: slide ? slide.id : null, slide: { template: "figure", title: "Claim…", figure: up.path } });
      else await op({ op: "add_figure", slide: slide.id, src: up.path });
    }
  });
}

// --------------------------------------------------------------------------------------------- filmstrip ---
let dragFrom = null;
$("thumbs").addEventListener("click", (e) => { const t = e.target.closest(".thumb"); if (!t) return; nav.chooseSlide(t.dataset.id,e.shiftKey); });
$("thumbs").addEventListener("dragstart", (e) => { const t = e.target.closest(".thumb"); if (!t) return; dragFrom = +t.dataset.index; t.classList.add("dragging"); e.dataTransfer.effectAllowed = "move"; e.dataTransfer.setData("text/plain", t.dataset.id); });
function dropIndex(y) { const th = [...$("thumbs").children]; const k = th.findIndex(t => { const r = t.getBoundingClientRect(); return y < r.top + r.height / 2; }); return k === -1 ? th.length : k; }
$("thumbs").addEventListener("dragover", (e) => {
  if (dragFrom == null) return; e.preventDefault(); e.dataTransfer.dropEffect = "move";
  const th = [...$("thumbs").children], k = dropIndex(e.clientY), box = $("thumbs").getBoundingClientRect();
  let line = $("drop-line"); if (!line) { line = document.createElement("div"); line.id = "drop-line"; $("thumbs").appendChild(line); }
  const y = k < th.length ? th[k].getBoundingClientRect().top - 6 : th[th.length - 1].getBoundingClientRect().bottom + 4;
  line.style.top = `${y - box.top}px`;
});
$("thumbs").addEventListener("dragend", () => { dragFrom = null; document.querySelectorAll(".thumb.dragging").forEach(t => t.classList.remove("dragging")); $("drop-line")?.remove(); });
$("thumbs").addEventListener("drop", async (e) => {
  if (dragFrom == null) return; e.preventDefault(); $("drop-line")?.remove();
  const from = dragFrom; dragFrom = null;
  const k = dropIndex(e.clientY), to = k > from ? k - 1 : k;
  if (to === from) return;
  const slide = S.deck.slides[from]; if (!slide) return;
  await op({ op: "move_slide", slide: slide.id, to });
});
$("add-slide").onclick = async () => {
  const slide = current();
  let o = { op: "add_slide", after: slide ? slide.id : null };
  if (weekly()) {                                          // a weekly deck grows by points (and sections)
    const real = (S.deck.sections || []).filter(x => !x.example);
    const sec = (slide && real.find(x => x.id === slide.section)) || real[real.length - 1];
    o = sec ? { op: "add_point", section: sec.id, label: "New point", ...(slide && slide.point && slide.section === sec.id ? { after: slide.point } : {}) } : { op: "add_section", title: "New section" };
  }
  const r = await op(o);
  if (r.ok) { const m = r.summary.match(/^p\d+ (\S+):/); if (m) { S.slideId = m[1]; S.step = 1; } }
};

// ----------------------------------------------------------------------------------------------- notes ---
let notesTimer = null;
let notesFlushing = null;
async function flushNotes() {
  clearTimeout(notesTimer);
  notesTimer = null;
  if (notesFlushing) await notesFlushing;
  const slide = current();
  if (!slide) return;
  const notesEl = $("notes");
  const text = notesEl.value;
  const expectText = notesEl.dataset.expect || "";
  if (text === expectText) return;
  notesFlushing = op({ op: "set_notes", slide: slide.id, text, expect: expectText }, { toastText: false })
    .then((r) => {
      if (r && r.ok) notesEl.dataset.expect = text;
      return r;
    })
    .finally(() => { notesFlushing = null; });
  return await notesFlushing;
}
async function flushPendingEdits() {
  if (S.editing) await finishEdit(true);
  await flushNotes();
  if (S.commit) await S.commit;
}
function collectPendingCloseOps() {
  const ops = [];
  const ed = S.editing;
  if (ed) {
    S.editing = null;
    if (ed.body) {
      const blocks = [];
      for (const c of ed.node.childNodes) {
        const text = (c.nodeType === 3 ? c.textContent : c.innerText || "").replace(/\u00a0/g, " ").trim();
        const d = c.nodeType === 1 ? c.dataset : {};
        blocks.push({ text, k: d.k != null ? +d.k : null, level: +(d.level || 1), step: +(d.step || 1), until: d.until ? +d.until : null });
      }
      const seen = new Set();
      const order = blocks.map((b, i) => i).sort((i, j) => (blocks[j].text === (ed.lines[blocks[j].k] || {}).text) - (blocks[i].text === (ed.lines[blocks[i].k] || {}).text));
      for (const i of order) { const b = blocks[i]; if (b.k == null || !b.text || seen.has(b.k)) b.k = null; else seen.add(b.k); }
      const lines = blocks.filter(b => b.text).map(b => ({ text: b.text, level: b.level, step: b.step, ...(b.until ? { until: b.until } : {}), ...(b.k != null ? { from: b.k } : {}) }));
      const same = lines.length === ed.lines.length && lines.every((l, k) => l.from === k && l.text === ed.lines[k].text && l.level === (ed.lines[k].level || 1));
      if (!same) ops.push({ op: "set_body", slide: ed.slide, lines, expect: ed.lines.map(l => l.text) });
    } else {
      const text = ed.txt.innerText.replace(/\u00a0/g, " ").replace(/\n+$/, "");
      if (text !== ed.original) ops.push({ op: "set_text", at: `${ed.slide}/${ed.eid}`, text, expect: ed.original });
    }
  }
  clearTimeout(notesTimer);
  notesTimer = null;
  const slide = current();
  const notesEl = $("notes");
  if (slide && notesEl) {
    const text = notesEl.value;
    const expectText = notesEl.dataset.expect || "";
    if (text !== expectText) {
      notesEl.dataset.expect = text;
      ops.push({ op: "set_notes", slide: slide.id, text, expect: expectText });
    }
  }
  return ops;
}
let closeSent = false;
function notifyPageClose() {
  if (closeSent) return;
  closeSent = true;
  pageClosing = true;
  clearTimeout(reconnectTimer);
  reconnectTimer = null;
  if (eventSource) {
    try { eventSource.close(); } catch {}
    eventSource = null;
  }
  const ops = collectPendingCloseOps();
  try {
    fetch("/api/page-close", {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-Liv": "1" },
      body: JSON.stringify({ tab: TAB, ops }),
      keepalive: true,
    }).catch(() => {});
  } catch {}
}
window.addEventListener("pagehide", notifyPageClose);
window.addEventListener("pageshow", (ev) => {
  if (ev.persisted && pageClosing) {
    closeSent = false;
    pageClosing = false;
    connect();
  }
});
window.__livFlush = flushPendingEdits;
$("notes").addEventListener("input", () => {
  if ($("notes-meta")) $("notes-meta").textContent = $("notes").value.trim() ? "has notes" : "optional";
  clearTimeout(notesTimer);
  notesTimer = setTimeout(() => { flushNotes(); }, 600);
});
$("notes").addEventListener("blur", () => { flushNotes(); });

// ------------------------------------------------------------------------------------------------- toolbar ---
function closeFileMenu() {
  const menu = $("file-menu"), btn = $("file-menu-btn");
  if (!menu) return;
  menu.hidden = true;
  if (btn) btn.setAttribute("aria-expanded", "false");
}
function toggleFileMenu() {
  const menu = $("file-menu"), btn = $("file-menu-btn");
  if (!menu) return;
  const open = menu.hidden;
  menu.hidden = !open;
  if (btn) btn.setAttribute("aria-expanded", String(open));
  if (open) menu.querySelector("button")?.focus();
}
if ($("file-menu-btn")) {
  $("file-menu-btn").onclick = (e) => { e.stopPropagation(); toggleFileMenu(); };
  document.addEventListener("pointerdown", (e) => {
    if (!$("file-menu").hidden && !e.target.closest("#file-menu-wrap")) closeFileMenu();
  });
  $("file-menu").addEventListener("keydown", (e) => {
    const items = [...$("file-menu").querySelectorAll("button")];
    if (e.key === "Escape") { e.preventDefault(); e.stopPropagation(); closeFileMenu(); $("file-menu-btn").focus(); }
    else if (e.key === "ArrowDown" || e.key === "ArrowUp") {
      e.preventDefault();
      const idx = items.indexOf(document.activeElement);
      const next = (idx + items.length + (e.key === "ArrowDown" ? 1 : -1)) % items.length;
      items[next]?.focus();
    }
  });
  $("menu-new").onclick = () => { closeFileMenu(); newDeck(); };
  $("menu-open").onclick = () => { closeFileMenu(); openDeck(); };
  $("menu-save").onclick = () => { closeFileMenu(); save(); };
  $("menu-save-as").onclick = () => { closeFileMenu(); saveAs(); };
  $("menu-export-html").onclick = () => { closeFileMenu(); openExportDialog("html-public"); };
  $("menu-export-pdf").onclick = () => { closeFileMenu(); openExportDialog("pdf"); };
}
function suggestSiblingPath(name) {
  const f = S.payload?.file || "";
  const idx = f.lastIndexOf("/");
  const dir = idx >= 0 ? f.slice(0, idx) : (S.payload?.dir || "");
  return dir ? `${dir}/${name}` : name;
}
function showPathDialog({ title, desc = "", defaultValue = "", okLabel = "OK", showExportOpts = false }) {
  return new Promise((resolve) => {
    const dlg = $("path-dialog"), form = $("path-dialog-form"), input = $("path-dialog-input");
    const optsBox = $("path-dialog-opts"), stripChk = $("path-dialog-strip-notes"), compactChk = $("path-dialog-compact");
    $("path-dialog-title").textContent = title;
    $("path-dialog-desc").textContent = desc;
    $("path-dialog-ok").textContent = okLabel;
    input.value = defaultValue;
    optsBox.hidden = !showExportOpts;
    if (stripChk) stripChk.checked = false;
    if (compactChk) compactChk.checked = false;
    let settled = false;
    const finish = (val) => {
      if (settled) return;
      settled = true;
      dlg.removeEventListener("close", onClose);
      form.onsubmit = null;
      $("path-dialog-cancel").onclick = null;
      if (dlg.open) dlg.close();
      resolve(val);
    };
    const onClose = () => finish(null);
    dlg.addEventListener("close", onClose);
    $("path-dialog-cancel").onclick = () => finish(null);
    form.onsubmit = (e) => {
      e.preventDefault();
      const val = input.value.trim();
      if (!val) return;
      finish(showExportOpts ? { path: val, strip_notes: !!stripChk?.checked, compact: !!compactChk?.checked } : val);
    };
    dlg.showModal();
    input.focus();
    input.select();
  });
}
async function askOpenPath({ prompt: promptText, defaultPath = "" }) {
  const d = await post("/api/dialog/open", { prompt: promptText });
  if (d.cancelled) return null;
  if (d.path) return d.path;
  return await showPathDialog({ title: "Open deck", desc: promptText || "Enter path to a .html deck or deck folder.", defaultValue: defaultPath, okLabel: "Open" });
}
async function askSavePath({ prompt: promptText, defaultName = "deck.html", defaultPath = "", okLabel = "Save", showExportOpts = false }) {
  const d = await post("/api/dialog/save", { prompt: promptText, defaultName });
  if (d.cancelled) return null;
  if (d.path) return showExportOpts ? { path: d.path, strip_notes: false, compact: false } : d.path;
  return await showPathDialog({ title: promptText || "Choose file path", desc: "Enter destination .html path.", defaultValue: defaultPath || suggestSiblingPath(defaultName), okLabel, showExportOpts });
}
async function refreshDeckNow() {
  const fresh = await fetch("/api/deck").then(r => r.json()).catch(() => null);
  if (fresh && fresh.deck) receive(fresh);
}
function ensureRemoteDialog() {
  let dlg = $("remote-dialog");
  if (dlg) return dlg;
  dlg = document.createElement("dialog");
  dlg.id = "remote-dialog";
  dlg.setAttribute("aria-label", "Phone remote");
  dlg.innerHTML = `<button class="dialog-close" id="remote-dialog-x" aria-label="Close">×</button>`
    + `<h3>Phone Remote</h3>`
    + `<div id="remote-dialog-status" class="muted"></div>`
    + `<div id="remote-dialog-meta" class="remote-meta"></div>`
    + `<div class="dialog-actions">`
    + `<button type="button" id="remote-open-present" class="btn primary">Open Projector</button>`
    + `<button type="button" id="remote-open-sim" class="btn">Phone Simulator</button>`
    + `<span class="grow"></span>`
    + `<button type="button" id="remote-dialog-close" class="btn">Close</button>`
    + `</div>`;
  document.body.appendChild(dlg);
  $("remote-dialog-x").onclick = () => dlg.close();
  $("remote-dialog-close").onclick = () => dlg.close();
  $("remote-open-present").onclick = () => { dlg.close(); window.open("/present", "liv-present", "width=1280,height=720"); };
  $("remote-open-sim").onclick = () => { dlg.close(); window.open("/present?remote=sim", "liv-present", "width=1280,height=720"); };
  return dlg;
}
async function openRemote() {
  const dlg = ensureRemoteDialog();
  const info = await fetch("/api/remote-info").then(r => r.ok ? r.json() : null).catch(() => null);
  const configured = info ? !!info.configured : !!S.payload?.remote_configured;
  $("remote-dialog-status").textContent = configured
    ? "Phone remote credentials configured. Open the projector window (or press R there) to pair your phone."
    : "No remote relay configured yet. You can still test slide & widget controls in the Phone Simulator.";
  const meta = $("remote-dialog-meta");
  const roomLine = info?.room ? `<div><b>Derived room:</b> <span class="mono">${esc(info.room)}</span></div>` : "";
  const modeLine = `<div><b>Mode:</b> ${info?.persistent ? "Persistent key" : configured ? "Session / relay" : "Local Simulator"}</div>`;
  const statusLine = `<div><b>Status:</b> ${configured ? "Configured" : "Not configured"}</div>`;
  meta.innerHTML = statusLine + modeLine + roomLine;
  dlg.showModal();
}

$("undo").onclick = undo; $("redo").onclick = redo;
$("present").onclick = () => window.open("/present", "liv-present", "width=1280,height=720");
if ($("remote-btn")) $("remote-btn").onclick = openRemote;
$("export").onclick = () => openExportDialog();
$("save").onclick = () => save(false);
$("view").onclick = toggleView;
$("help").onclick = () => { $("help-box").hidden = !$("help-box").hidden; };
$("help-close").onclick = () => { $("help-box").hidden = true; };
if ($("btn-recover-apply")) $("btn-recover-apply").onclick = async () => {
  const r = await post("/api/recover", { action: "apply" });
  if (!r.ok) return toast(r.error || "Recovery failed", "error");
  await refreshDeckNow();
};
if ($("btn-recover-discard")) $("btn-recover-discard").onclick = async () => {
  const r = await post("/api/recover", { action: "discard" });
  if (!r.ok) return toast(r.error || "Discard failed", "error");
  await refreshDeckNow();
};
if ($("btn-conflict-reload")) $("btn-conflict-reload").onclick = async () => {
  const r = await post("/api/open", { path: S.payload.file, discard: true });
  if (!r.ok) return toast(r.error || "Reload failed", "error");
  await refreshDeckNow();
};
if ($("btn-conflict-saveas")) $("btn-conflict-saveas").onclick = () => saveAs();
if ($("btn-conflict-force")) $("btn-conflict-force").onclick = () => save(true);

let lastExportFormat = "pdf";
function defaultExportPath(fmt, { handout = false } = {}) {
  const isHtml = S.payload?.storage === "html";
  const dir = S.payload?.dir || "";
  const folderName = dir ? dir.replace(/\/+$/, "").split("/").pop() : "deck";
  const stem = isHtml
    ? ((S.payload?.filename || "deck.html").replace(/\.html?$/i, "") || "deck")
    : (folderName || "deck");
  if (fmt === "pdf") {
    const name = `${stem}${handout ? "-handout" : ""}.pdf`;
    return isHtml ? suggestSiblingPath(name) : (dir ? `${dir}/build/${name}` : `build/${name}`);
  }
  if (fmt === "html-private") {
    if (!isHtml && S.payload?.synced_html) return S.payload.synced_html;
    const name = isHtml ? `${stem}-export.html` : `${stem}.html`;
    return isHtml ? suggestSiblingPath(name) : (dir ? `${dir}/${name}` : name);
  }
  const name = `${stem}-public.html`;
  return isHtml ? suggestSiblingPath(name) : (dir ? `${dir}/${name}` : name);
}
function selectedExportFormat() {
  const checked = $("export-dialog")?.querySelector('input[name="export-format"]:checked');
  return checked ? checked.value : "pdf";
}
function updateExportDialogState({ resetPath = false } = {}) {
  const dlg = $("export-dialog");
  if (!dlg) return;
  const fmt = selectedExportFormat();
  const isPdf = fmt === "pdf";
  const isPublic = fmt === "html-public";
  const pdfOpts = $("export-opts-pdf"), htmlOpts = $("export-opts-html");
  const stripWrap = $("export-opt-strip-notes-wrap");
  if (pdfOpts) pdfOpts.hidden = !isPdf;
  if (htmlOpts) htmlOpts.hidden = isPdf;
  if (stripWrap) stripWrap.hidden = !isPublic;
  const pathInput = $("export-path-input");
  if (pathInput && (resetPath || pathInput.dataset.edited !== "1")) {
    pathInput.value = defaultExportPath(fmt, { handout: !!$("export-opt-handout")?.checked });
    pathInput.dataset.edited = "0";
  }
  const okBtn = $("export-dialog-ok");
  if (okBtn && !okBtn.disabled) {
    okBtn.textContent = isPdf ? "Export PDF" : (isPublic ? "Export Public HTML" : "Export Private HTML");
  }
}
async function openExportDialog(initialFormat) {
  await flushPendingEdits();
  const dlg = $("export-dialog");
  if (!dlg) return exportPdf();
  const fmt = initialFormat || lastExportFormat || "pdf";
  const radio = dlg.querySelector(`input[name="export-format"][value="${fmt}"]`);
  if (radio) radio.checked = true;
  const syncBanner = $("export-sync-banner"), syncText = $("export-sync-text");
  if (syncBanner && syncText) {
    if (S.payload?.storage !== "html" && S.payload?.synced_html) {
      syncText.textContent = `Auto-synced HTML (private): ${S.payload.synced_html_name || S.payload.synced_html}`;
      syncBanner.hidden = false;
    } else {
      syncBanner.hidden = true;
    }
  }
  const resBox = $("export-result");
  if (resBox) { resBox.hidden = true; resBox.classList.remove("is-error"); }
  const stripChk = $("export-opt-strip-notes"), compactChk = $("export-opt-compact");
  const finalChk = $("export-opt-final"), handoutChk = $("export-opt-handout");
  if (stripChk) stripChk.checked = false;
  if (compactChk) compactChk.checked = false;
  if (finalChk) finalChk.checked = false;
  if (handoutChk) handoutChk.checked = false;
  updateExportDialogState({ resetPath: true });
  if (!dlg.open) dlg.showModal();
  (radio || $("export-dialog-ok"))?.focus();
}
function initExportDialog() {
  const dlg = $("export-dialog"), form = $("export-dialog-form");
  if (!dlg || !form) return;
  const pathInput = $("export-path-input");
  const okBtn = $("export-dialog-ok");
  const cancelBtn = $("export-dialog-cancel");
  const browseBtn = $("export-browse-btn");
  const resBox = $("export-result"), resText = $("export-result-text");
  const resOpen = $("export-result-open"), resDownload = $("export-result-download");
  const handoutChk = $("export-opt-handout");
  for (const r of dlg.querySelectorAll('input[name="export-format"]')) {
    r.onchange = () => {
      if (resBox) { resBox.hidden = true; resBox.classList.remove("is-error"); }
      updateExportDialogState({ resetPath: true });
    };
  }
  if (handoutChk) handoutChk.onchange = () => updateExportDialogState({ resetPath: false });
  if (pathInput) pathInput.oninput = () => { pathInput.dataset.edited = "1"; };
  if (cancelBtn) cancelBtn.onclick = () => dlg.close();
  if (browseBtn) browseBtn.onclick = async () => {
    const fmt = selectedExportFormat();
    const cur = (pathInput?.value || "").trim();
    const defName = cur ? cur.split("/").pop() : defaultExportPath(fmt).split("/").pop();
    const d = await post("/api/dialog/save", { prompt: "Export destination", defaultName: defName });
    if (d && d.path && pathInput) {
      pathInput.value = d.path;
      pathInput.dataset.edited = "1";
    }
  };
  form.onsubmit = async (e) => {
    e.preventDefault();
    if (okBtn.disabled) return;
    await flushPendingEdits();
    const fmt = selectedExportFormat();
    lastExportFormat = fmt;
    const outPath = (pathInput?.value || "").trim();
    const toolbarBtn = $("export");
    okBtn.disabled = true; okBtn.textContent = "Exporting…";
    if (toolbarBtn) { toolbarBtn.disabled = true; toolbarBtn.textContent = "Exporting…"; }
    if (resBox) { resBox.hidden = true; resBox.classList.remove("is-error"); }
    let r;
    try {
      if (fmt === "pdf") {
        r = await post("/api/export", {
          final: !!$("export-opt-final")?.checked,
          handout: !!$("export-opt-handout")?.checked,
          ...(outPath ? { out: outPath } : {}),
        });
      } else {
        const isPublic = fmt === "html-public";
        r = await post("/api/export-html", {
          ...(outPath ? { out: outPath } : {}),
          public: isPublic,
          strip_notes: isPublic && !!$("export-opt-strip-notes")?.checked,
          compact: !!$("export-opt-compact")?.checked,
        });
      }
    } catch (error) {
      r = { ok: false, error: `the export did not finish (${error.message})` };
    }
    okBtn.disabled = false;
    if (toolbarBtn) { toolbarBtn.disabled = false; toolbarBtn.textContent = "Export"; }
    updateExportDialogState({ resetPath: false });
    if (!r || !r.ok) {
      if (resBox && resText) {
        resBox.hidden = false;
        resBox.classList.add("is-error");
        resText.textContent = r?.error || "Export failed";
        if (resOpen) resOpen.hidden = true;
        if (resDownload) resDownload.hidden = true;
      } else {
        toast(r?.error || "Export failed", "error");
      }
      return;
    }
    const stamp = Date.now();
    if (fmt === "pdf") {
      const link = $("pdf");
      const rel = r.pdf && S.payload.dir && r.pdf.startsWith(S.payload.dir + "/") ? r.pdf.slice(S.payload.dir.length + 1) : null;
      const openHref = (S.payload?.storage !== "html" && rel) ? `${fileUrl(rel)}?v=${stamp}` : (r.url ? `${r.url}?v=${stamp}` : "");
      if (link && openHref) {
        link.hidden = false;
        link.href = openHref;
        link.title = `${rel || r.pdf || "deck.pdf"} · ${r.pages ?? "?"} pages · exported in ${r.seconds} s`;
      }
      if (resBox && resText) {
        const fname = (r.pdf || "deck.pdf").split("/").pop();
        const mb = typeof r.bytes === "number" ? ` · ${(r.bytes / 1e6).toFixed(1)} MB` : "";
        resText.textContent = `Exported ${fname} (${r.pages ?? "?"} pages${mb}, ${r.seconds} s)`;
        if (resOpen) { resOpen.hidden = !openHref; if (openHref) resOpen.href = openHref; }
        if (resDownload) {
          const dl = r.download_url ? `${r.download_url}&v=${stamp}` : openHref;
          resDownload.hidden = !dl;
          if (dl) resDownload.href = dl;
        }
        resBox.hidden = false;
      }
    } else {
      const filePath = r.html || r.file || outPath || "deck.html";
      const fname = filePath.split("/").pop();
      const mb = typeof r.bytes === "number" ? ` (${(r.bytes / 1e6).toFixed(2)} MB` : " (";
      const tag = r.leaks_checked ? ", leaks checked)" : ")";
      if (resBox && resText) {
        resText.textContent = `Exported ${fname}${mb}${tag}`;
        const openUrl = r.url ? `${r.url}?v=${stamp}` : "";
        const dlUrl = r.download_url ? `${r.download_url}&v=${stamp}` : "";
        if (resOpen) { resOpen.hidden = !openUrl; if (openUrl) resOpen.href = openUrl; }
        if (resDownload) { resDownload.hidden = !dlUrl; if (dlUrl) resDownload.href = dlUrl; }
        resBox.hidden = false;
      }
    }
  };
}
initExportDialog();

// no toast: direct PDF export helper kept for programmatic callers
async function exportPdf() {
  const btn = $("export"), link = $("pdf"); if (btn.disabled) return;
  await flushPendingEdits();
  btn.disabled = true; btn.textContent = "Exporting…";
  let r;
  try { r = await post("/api/export", {}); } catch (error) { r = { ok: false, error: `the export did not finish (${error.message})` }; }
  btn.disabled = false; btn.textContent = "Export";
  if (!r.ok) return toast(r.error, "error");
  const rel = r.pdf && S.payload.dir && r.pdf.startsWith(S.payload.dir + "/") ? r.pdf.slice(S.payload.dir.length + 1) : null;
  if (S.payload?.storage !== "html" && rel) {
    link.hidden = false;
    link.href = `${fileUrl(rel)}?v=${Date.now()}`;
    link.title = `${rel} · ${r.pages ?? "?"} pages · exported in ${r.seconds} s`;
  } else if (r.url) {
    link.hidden = false;
    link.href = `${r.url}${r.url.includes("?") ? "&" : "?"}v=${Date.now()}`;
    link.title = `${r.pdf || "deck.pdf"} · ${r.pages ?? "?"} pages · exported in ${r.seconds} s`;
  } else {
    link.hidden = !rel;
    if (rel) { link.href = `${fileUrl(rel)}?v=${Date.now()}`; link.title = `${rel} · ${r.pages ?? "?"} pages · exported in ${r.seconds} s`; }
  }
}
async function save(force = false) {
  await flushPendingEdits();
  if (S.payload?.storage === "html") {
    const r = await post("/api/save", force ? { force: true } : {});
    if (r.conflict || (r.status === 409 && /conflict|changed on disk/i.test(r.error || ""))) {
      S.payload.external_conflict = true;
      renderBar();
      toast(r.error || "File changed on disk", "error");
      return r;
    }
    if (!r.ok) { toast(r.error || "Save failed", "error"); return r; }
    await refreshDeckNow();
    return r;
  }
  const msg = prompt("Commit message (empty: the edits since the last commit)", "");
  if (msg === null) return;
  const r = await post("/api/save", { message: msg });
  if (!r.ok) toast(r.error, "error");                     // the status pill shows the new commit
  return r;
}
async function saveAs() {
  await flushPendingEdits();
  const curName = S.payload?.filename || "deck.html";
  const stem = curName.replace(/\.html?$/i, "") || "deck";
  const defaultName = `${stem}-copy.html`;
  const target = await askSavePath({ prompt: "Save As…", defaultName, defaultPath: suggestSiblingPath(defaultName), okLabel: "Save As" });
  if (!target) return null;
  const r = await post("/api/save-as", { path: target });
  if (!r.ok) { toast(r.error || "Save As failed", "error"); return r; }
  await refreshDeckNow();
  return r;
}
async function newDeck() {
  await flushPendingEdits();
  if (S.payload?.storage === "html" && S.payload?.dirty && !confirm("Discard unsaved edits and create a new deck?")) return null;
  const target = await askSavePath({ prompt: "New HTML Deck", defaultName: "untitled.html", defaultPath: suggestSiblingPath("untitled.html"), okLabel: "Create" });
  if (!target) return null;
  const r = await post("/api/new", { path: target, discard: true });
  if (!r.ok) { toast(r.error || "Could not create deck", "error"); return r; }
  await refreshDeckNow();
  return r;
}
async function openDeck() {
  await flushPendingEdits();
  if (S.payload?.storage === "html" && S.payload?.dirty && !confirm("Discard unsaved edits and open another deck?")) return null;
  const target = await askOpenPath({ prompt: "Open liv .html file or folder", defaultPath: S.payload?.file || "" });
  if (!target) return null;
  const r = await post("/api/open", { path: target, discard: true });
  if (!r.ok) { toast(r.error || "Could not open deck", "error"); return r; }
  await refreshDeckNow();
  return r;
}
async function exportPublicHtml() {
  await flushPendingEdits();
  const curName = S.payload?.filename || "deck.html";
  const stem = curName.replace(/\.html?$/i, "") || "deck";
  const defaultName = `${stem}-public.html`;
  const choice = await askSavePath({ prompt: "Export Public HTML", defaultName, defaultPath: suggestSiblingPath(defaultName), okLabel: "Export HTML", showExportOpts: true });
  if (!choice) return null;
  const path = typeof choice === "string" ? choice : choice.path;
  const opts = typeof choice === "object" ? choice : {};
  const r = await post("/api/export-html", { out: path, public: true, strip_notes: !!opts.strip_notes, compact: !!opts.compact });
  if (!r.ok) { toast(r.error || "Public HTML export failed", "error"); return r; }
  toast(`Exported public HTML to ${r.html || path}`);
  return r;
}
function toggleProperties(force) {
  const side = $("side"), btn = $("props-btn");
  if (!side) return;
  const open = typeof force === "boolean" ? force : side.hidden;
  side.hidden = !open;
  if (btn) {
    btn.classList.toggle("is-active", open);
    btn.setAttribute("aria-pressed", String(open));
  }
  setTimeout(() => { fitStage(); renderOverlay(current() || { elements: [] }); }, 20);
}
if ($("props-btn")) $("props-btn").onclick = () => toggleProperties();
if ($("props-close")) $("props-close").onclick = () => toggleProperties(false);
function toggleView() {
  if (document.body.classList.contains("lite")) return;
  document.body.classList.toggle("talk");
  $("view").textContent = document.body.classList.contains("talk") ? "Work view" : "Talk view";
  setTimeout(() => renderSlideView(), 50);
}
function isPhoneMode() {
  return document.body.classList.contains("phone");
}
const URL_PARAMS = new URLSearchParams(location.search);
const PHONE_PARAM = URL_PARAMS.get("phone");
const LITE_PARAM = URL_PARAMS.get("lite");
const phoneMql = window.matchMedia ? window.matchMedia("(max-width: 768px)") : null;
function shouldBePhone() {
  if (PHONE_PARAM === "1") return true;
  if (PHONE_PARAM === "0") return false;
  return phoneMql ? phoneMql.matches : window.innerWidth <= 768;
}
function syncViewportMetrics() {
  if (!isPhoneMode()) {
    document.documentElement.style.removeProperty("--vvh");
    document.body.classList.remove("kb-open");
    return;
  }
  const vv = window.visualViewport;
  const vh = vv ? Math.round(vv.height) : window.innerHeight;
  document.documentElement.style.setProperty("--vvh", `${vh}px`);
  const kbOpen = !!(vv && (window.innerHeight - vv.height > 120 || vv.height < window.innerHeight * 0.78));
  document.body.classList.toggle("kb-open", kbOpen);
  if (vv && vv.offsetTop > 0) window.scrollTo(0, 0);
  fitStage();
  renderOverlay(current() || { elements: [] });
}
function updateLiteBtnLabel() {
  const btn = $("lite-btn");
  if (!btn) return;
  const on = document.body.classList.contains("lite");
  btn.textContent = on ? (isPhoneMode() ? "Full" : "Full editor") : "Lite";
}
function syncPhoneMode({ autoLite = false } = {}) {
  const on = shouldBePhone();
  const was = isPhoneMode();
  document.body.classList.toggle("phone", on);
  if (on && autoLite && LITE_PARAM !== "0" && !document.body.classList.contains("lite")) {
    toggleLite(true);
  }
  updateLiteBtnLabel();
  if (agentChat && agentChat.syncControls) agentChat.syncControls();
  renderLiteSlides();
  syncViewportMetrics();
  if (on !== was) setTimeout(() => { fitStage(); renderOverlay(current() || { elements: [] }); }, 20);
}
let liteSaved = null;
function toggleLite(force) {
  const cur = document.body.classList.contains("lite");
  const on = typeof force === "boolean" ? force : !cur;
  if (on === cur) return;
  const btn = $("lite-btn");
  if (on) {
    liteSaved = {
      propsOpen: $("side") ? !$("side").hidden : false,
      agentOpen: agentChat ? agentChat.isOpen() : false,
      talkMode: document.body.classList.contains("talk"),
    };
    if (document.body.classList.contains("talk")) {
      document.body.classList.remove("talk");
      $("view").textContent = "Talk view";
    }
    if (S.lintPane) toggleLintPane(false);
    if ($("help-box")) $("help-box").hidden = true;
    if ($("back-row")) $("back-row").hidden = true;
    if ($("file-menu") && !$("file-menu").hidden) closeFileMenu();
    toggleProperties(false);
    document.body.classList.add("lite");
    if (agentChat) agentChat.toggle(true, { jobs: false, focus: !isPhoneMode() });
    if (btn) {
      updateLiteBtnLabel();
      btn.classList.add("is-active");
      btn.setAttribute("aria-pressed", "true");
      btn.title = "Return to full editor (⇧⌘L)";
    }
    renderLiteSlides();
  } else {
    document.body.classList.remove("lite");
    renderLiteSlides();
    if (btn) {
      updateLiteBtnLabel();
      btn.classList.remove("is-active");
      btn.setAttribute("aria-pressed", "false");
      btn.title = "Lite mode: focused agent editing (⇧⌘L)";
    }
    const prev = liteSaved;
    liteSaved = null;
    if (prev) {
      toggleProperties(prev.propsOpen);
      if (agentChat) agentChat.toggle(prev.agentOpen);
      if (prev.talkMode) {
        document.body.classList.add("talk");
        $("view").textContent = "Work view";
      }
    }
  }
  setTimeout(() => { renderFilm(); syncViewportMetrics(); fitStage(); renderOverlay(current() || { elements: [] }); }, 20);
}
if ($("lite-btn")) $("lite-btn").onclick = () => toggleLite();
function renderBackRow() { const slide = current(); const st = $("back-stage"); st.innerHTML = ""; if (slide) { const sec = renderSlide(slide, theme(), S.step, { thumb: true }); st.appendChild(sec); settle(sec, slide); } }

// -------------------------------------------------------------------------------------------------- keys ---
document.addEventListener("keydown", async (e) => {
  const mod = e.metaKey || e.ctrlKey;
  const inField = e.target.closest("input, textarea, select, [contenteditable]");
  if (document.querySelector("dialog[open]")) return;
  if (mod && e.shiftKey && e.key.toLowerCase() === "l") { e.preventDefault(); toggleLite(); return; }
  if (mod && !e.shiftKey && e.key.toLowerCase() === "j") {
    e.preventDefault();
    if (document.body.classList.contains("lite")) { const inp = $("agent-input"); if (inp && !inp.disabled) inp.focus(); return; }
    if (agentChat) agentChat.toggle();
    return;
  }
  if (mod && !e.shiftKey && e.code === "Backslash") {
    if (document.body.classList.contains("lite")) return;
    e.preventDefault(); toggleProperties(); return;
  }
  if (mod && !inField && !S.editing && ["KeyF","KeyK"].includes(e.code)) {
    e.preventDefault(); return e.code === "KeyF" ? nav.findOpen() : nav.palette();
  }
  if (mod && e.key.toLowerCase() === "s") { e.preventDefault(); return e.shiftKey ? saveAs() : save(); }
  if (mod && !e.shiftKey && e.key.toLowerCase() === "o") { e.preventDefault(); return openDeck(); }
  if (mod && e.key.toLowerCase() === "e") { e.preventDefault(); return openExportDialog(); }
  if (S.interacting) {
    if (e.key === "Escape") {
      e.preventDefault(); e.stopPropagation();
      if (document.activeElement && $("stage").contains(document.activeElement)) document.activeElement.blur();
      exitInteract();
    }
    return;
  }
  if (inField || S.editing) { if (e.key === "Escape" && inField) e.target.blur(); return; }
  if (mod && e.key.toLowerCase() === "z") { e.preventDefault(); return e.shiftKey ? redo() : undo(); }
  if (mod) {
    const key = e.code, shortcuts = {KeyD:"duplicate-selection",KeyA:"select-all",
      KeyC:e.altKey?"copy-style":null,KeyV:e.altKey?"paste-style":null,KeyB:"bold",KeyI:"italic",KeyU:"underline",
      KeyG:e.shiftKey?"ungroup":"group",KeyL:"toggle-lock",BracketRight:e.shiftKey?"bring-front":"bring-forward",
      BracketLeft:e.shiftKey?"send-back":"send-backward",Equal:"zoom-in",Minus:"zoom-out",Digit0:"zoom-fit"};
    if (shortcuts[key]) { e.preventDefault(); const act=shortcuts[key]; return act.startsWith("zoom-") ? action(act) : commands.run(act); }
  }
  if (e.altKey && e.code === "KeyN" && !mod) { e.preventDefault(); return $("add-slide").onclick(); }
  const slide = current(), el = selected();
  if (e.altKey && !mod && /^Digit[1-6]$/.test(e.code) && slide) { e.preventDefault(); return op({ op: "set_template", slide: slide.id, template: templates()[+e.code.slice(5) - 1] }); }
  if (el?.locked && !["Escape","PageUp","PageDown"].includes(e.key)) return;
  switch (e.key) {
    case "Tab": e.preventDefault(); if (el && el.bullet && weekly()) return shiftLevel(el.id, e.shiftKey); return toggleView();
    case "Escape": if ($("file-menu") && !$("file-menu").hidden) { closeFileMenu(); return; } if (S.lintPop) return closeLintPop(); if (S.lintMark) return clearLintMark(); if (isCropping()) { S.cropKey = null; renderOverlay(slide); renderInspector(); return; } $("help-box").hidden = true; if (!$("back-row").hidden) $("back-row").hidden = true; return select(null);
    case "Enter": if (el && el.kind === "text") { e.preventDefault(); startEdit(el.id); } return;
    case ",": case "PageUp": e.preventDefault(); return action("prev-step");
    case ".": case "PageDown": case " ": e.preventDefault(); return action("next-step");
    case "ArrowUp": case "ArrowDown": case "ArrowLeft": case "ArrowRight": {
      if (e.altKey && !mod && (e.key === "ArrowUp" || e.key === "ArrowDown") && el && el.deck_level && el.bullet) { e.preventDefault(); return nudgeItem(el.id, e.key === "ArrowUp" ? -1 : 1); }
      if (el && (el.kind === "line" || el.kind === "arrow")) {
        e.preventDefault();
        const d = e.shiftKey ? 10 : 1, dx = e.key === "ArrowRight" ? d : e.key === "ArrowLeft" ? -d : 0, dy = e.key === "ArrowDown" ? d : e.key === "ArrowUp" ? -d : 0;
        return setPoints(el, [el.start[0] + dx, el.start[1] + dy], [el.end[0] + dx, el.end[1] + dy]);
      }
      if (multi().length > 1) { e.preventDefault(); if (!mod) nudgeMany(e); return; }   // several: they move together (no resize)
      if (!el || !el.box || el.parent) { if (e.key === "ArrowUp" || e.key === "ArrowDown") { e.preventDefault(); gotoSlide(e.key === "ArrowUp" ? -1 : 1, true, e.shiftKey); } return; }
      e.preventDefault();
      const d = e.shiftKey ? 10 : 1, b = el.box.slice();
      if (mod) { if (e.key === "ArrowRight") b[2] += d; if (e.key === "ArrowLeft") b[2] -= d; if (e.key === "ArrowDown") b[3] += d; if (e.key === "ArrowUp") b[3] -= d; }
      else { if (e.key === "ArrowRight") b[0] += d; if (e.key === "ArrowLeft") b[0] -= d; if (e.key === "ArrowDown") b[1] += d; if (e.key === "ArrowUp") b[1] -= d; }
      return setBox(el, b);
    }
    case "[": case "]": if (el && el.kind === "text") { e.preventDefault(); return setSize(el, (el.style.size || 22) + (e.key === "]" ? 2 : -2)); } return;
    case "0": if (el && el.pinned && slide) { e.preventDefault(); return op({ op: "reset_box", at: `${slide.id}/${el.id}` }); } return;
    case "Backspace": case "Delete": if (el) { e.preventDefault(); return removeSelected(); } if (multi().length > 1) { e.preventDefault(); return removeMany(); } if (nav.hasSelection()) { e.preventDefault(); return nav.slideAction("delete-slide"); } return;
    case "n": case "N": if (!mod) { e.preventDefault(); return demote(); } return;
    case "t": case "T": if (!mod) { e.preventDefault(); return promote(); } return;
    case "a": case "A": if (!mod) { e.preventDefault(); return spill(); } return;
    case "p": case "P": if (!mod) { e.preventDefault(); return $("present").onclick(); } return;
    case "r": case "R": if (!mod) { e.preventDefault(); return openRemote(); } return;
    case "b": case "B": if (!mod && el && el.kind === "image") { e.preventDefault(); return toggleBefore(); } return;
    case "z": case "Z": if (!mod) { e.preventDefault(); $("back-row").hidden = !$("back-row").hidden; if (!$("back-row").hidden) renderBackRow(); } return;
    case "?": $("help-box").hidden = !$("help-box").hidden; return;
    default:
      if (/^[1-9]$/.test(e.key) && slide) {
        const targets = multi().length > 1 ? multi().filter(canStep) : (el && canStep(el) ? [el] : []);
        if (targets.length) {
          e.preventDefault();
          return op(targets.map(t => ({ op: "set_step", at: `${slide.id}/${t.id}`, step: +e.key })));
        }
      }
      if (e.key.toLowerCase() === "s" && e.shiftKey && !mod && slide) { e.preventDefault(); const at = elementMap(slide).body ? "body" : elementMap(slide)["asides.0"] ? "asides" : null; if (at) return op({ op: "split_steps", at: `${slide.id}/${at}` }); }
  }
});
function canHandleClipboard(e, isRead = false) {
  if (document.querySelector("dialog[open]") || S.interacting || S.editing) return false;
  if (e.target && e.target.closest && e.target.closest("input, textarea, select, [contenteditable]")) return false;
  // Text highlighted outside the slide (the agent chat, the properties panel, a lint message) copies as text, even
  // while an element is selected; a click on the slide or the thumbnails clears such a highlight (below), so ⌘C
  // after picking an element still copies the element.
  if (!isRead && window.getSelection && outsideTextSelection()) return false;
  return true;
}
function outsideTextSelection() {
  const sel = window.getSelection();
  if (!sel || sel.isCollapsed || !sel.toString().trim()) return null;
  const node = sel.anchorNode?.nodeType === 1 ? sel.anchorNode : sel.anchorNode?.parentElement;
  return node?.closest?.("#thumbs, #stage-wrap") ? null : sel;
}
for (const id of ["stage-wrap", "thumbs"]) {
  $(id)?.addEventListener("pointerdown", () => { if (!S.editing) outsideTextSelection()?.removeAllRanges(); }, true);
}
document.addEventListener("copy", (e) => {
  if (!canHandleClipboard(e, false)) return;
  if (copyToClipboard({ isCut: false, clipboardData: e.clipboardData })) e.preventDefault();
});
document.addEventListener("cut", (e) => {
  if (!canHandleClipboard(e, false)) return;
  if (copyToClipboard({ isCut: true, clipboardData: e.clipboardData })) e.preventDefault();
});
document.addEventListener("paste", (e) => {
  if (!canHandleClipboard(e, true)) return;
  const txt = e.clipboardData?.getData("text/plain") || "";
  const env = parseClipEnvelope(txt);
  if (!env) return;
  e.preventDefault();
  pasteFromEnvelope(env);
});
addEventListener("resize", () => { syncPhoneMode(); fitStage(); renderOverlay(current() || { elements: [] }); document.querySelectorAll(".thumb").forEach(fitThumb); });
if (phoneMql && phoneMql.addEventListener) phoneMql.addEventListener("change", () => syncPhoneMode({ autoLite: true }));
if (window.visualViewport) window.visualViewport.addEventListener("resize", () => syncViewportMetrics());

// agenda items: click sets focus on agenda slides
$("stage").addEventListener("click", async (e) => {
  const slide = current(); if (!slide || slide.template !== "agenda") return;
  const node = e.target.closest(".el.role-agenda"); if (!node || S.drag) return;
  const id = node.dataset.el.replace(/^items\./, "");
  if (slide.focus !== id && e.altKey) await op({ op: "set_focus", slide: slide.id, focus: id });
});

// after a render, open an edit box on a freshly added element
const observer = new MutationObserver(() => { if (S.pendingEdit && !S.editing) { const id = S.pendingEdit; S.pendingEdit = null; const slide = current(); if (slide && elementMap(slide)[id]) startEdit(id); } });
observer.observe($("stage"), { childList: true });

// ⌘/Ctrl + wheel zooms; Space + drag pans when zoomed in
$("stage-wrap").addEventListener("wheel", (e) => {
  if (e.ctrlKey || e.metaKey) { e.preventDefault(); action(e.deltaY < 0 ? "zoom-in" : "zoom-out"); }
}, { passive: false });
let panHeld = false;
addEventListener("keydown", (e) => {
  if (e.code === "Space" && S.zoom && S.zoom > 0 && !S.editing && !S.interacting && !e.target.closest("input,textarea,select,[contenteditable]") && !document.querySelector("dialog[open]")) {
    e.preventDefault(); panHeld = true; $("stage-wrap").classList.add("pannable");
  }
}, true);
const stopPan = () => { panHeld = false; $("stage-wrap").classList.remove("pannable"); };
addEventListener("keyup", (e) => { if (e.code === "Space") stopPan(); });
addEventListener("blur", stopPan);
$("stage-wrap").addEventListener("pointerdown", (e) => {
  if (!panHeld || e.button !== 0) return;
  e.preventDefault(); e.stopImmediatePropagation();
  const wrap = $("stage-wrap"), sx = wrap.scrollLeft, sy = wrap.scrollTop, x0 = e.clientX, y0 = e.clientY;
  const move = (ev) => { wrap.scrollLeft = sx - (ev.clientX - x0); wrap.scrollTop = sy - (ev.clientY - y0); };
  const up = () => { removeEventListener("pointermove", move); removeEventListener("pointerup", up); };
  addEventListener("pointermove", move); addEventListener("pointerup", up);
}, true);

// ---------------------------------------------------------------------------------------------------- go ---
const agentChat = initAgentChat({
  post,
  toast,
  flushState,
  onToggle: () => { setTimeout(() => { fitStage(); renderOverlay(current() || { elements: [] }); }, 20); },
});
function setStep(s) {
  const slide = current(); if (!slide) return;
  const clamped = Math.max(1, Math.min(s, slide.steps || 1));
  if (S.step === clamped) return;
  S.step = clamped;
  renderLiteSlides();
  renderSlideView();
}
function openAnimation() {
  toggleProperties(true);
  anim.open();
}
function jump(id, step = null) {
  const prevId = S.slideId;
  exitInteract();
  const target = S.deck.slides.find(s => s.id === id);
  S.slideId = id; S.step = step != null ? step : lastStepOf(target); S.sel = null; S.multi = null;
  renderAll();
  onSlideSwitched(prevId, S.slideId);
}
const anim = initAnimationPane({ current, step: () => S.step, setStep, picks, select, selectMany, groupable, op });
const nav = navigation({state:S,current,select,selectMany,picks,action,op,commands,renderFilm,jump,setStep,openAnimation,
  copySlides:() => copyToClipboard({ isCut: false, forceSlides: true }),
  cutSlides:() => copyToClipboard({ isCut: true, forceSlides: true }),
  pasteSlides:() => pasteFromClipboard(),
  remove:()=>multi().length ? removeMany() : removeSelected()});
document.querySelector('[data-act="grid"]').onclick = nav.grid;
if (!current() && S.deck.slides.length) {
  S.slideId = S.deck.slides[0].id;
  S.step = lastStepOf(S.deck.slides[0]);
} else if (S.step == null) {
  S.step = lastStepOf(current());
}
{ // a reload keeps the selection when its element is still on the slide
  const st = initial.state || {}, slide = current();
  if (slide && st.slide === slide.id && st.selection && elementMap(slide)[st.selection]) S.sel = st.selection;
  else if (slide && st.slide === slide.id && (st.selections || []).length > 1 && st.selections.every(id => elementMap(slide)[id])) S.multi = { slide: slide.id, ids: st.selections.slice() };
}
renderAll();
syncPhoneMode({ autoLite: true });
if (LITE_PARAM === "1") toggleLite(true);
document.fonts.ready.then(() => renderSlideView());
connect();
