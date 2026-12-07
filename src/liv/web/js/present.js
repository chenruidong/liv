import { renderSlide, applyStep, settle } from "/web/js/render.js";
import { mountSlideWidgets, unmountSlideWidgets, dispatchWidgetAction, activeSlideControls } from "/web/js/widgets.js";
const $ = id => document.getElementById(id);
const isStandalone = !!(window.__LIV_STANDALONE__ || location.protocol === "file:");
function readJsonEl(id) {
  const node = $(id);
  if (!node) return null;
  try { return JSON.parse(node.textContent || "null"); } catch { return null; }
}
const initial = readJsonEl("liv-data") || {};
let isUntrusted = !isStandalone && Boolean(initial.untrusted);
if (isStandalone) {
  if (!window.__LIV_ASSETS__) window.__LIV_ASSETS__ = readJsonEl("liv-assets") || {};
  const rawDoc = window.__LIV_DOC__ || readJsonEl("liv-doc");
  if (rawDoc && !window.__LIV_ASSET_INDEX__) window.__LIV_ASSET_INDEX__ = rawDoc.asset_index || {};
}
let deck = initial.deck
  || (isStandalone ? (window.__LIV_RESOLVED__ || readJsonEl("liv-resolved") || window.__LIV_DOC__ || readJsonEl("liv-doc")) : null)
  || { slides: [], theme: {} };
if (!Array.isArray(deck.slides)) deck = { slides: [], theme: deck.theme || {} };
let slides = [];
let at = { slide: 0, step: 1 };
let followEditor = !isStandalone && (initial.query || {}).follow !== "0";
const storageKey = isStandalone ? `liv.present.at:${location.pathname}` : "liv.present.at";
const stage = document.getElementById("stage");
function visible() { return deck.slides.filter(s => !s.hidden); }
function fit() {
  const k = Math.min($("wrap").clientWidth / 1280, $("wrap").clientHeight / 720);
  fitPreviews();
  stage.style.transform = `scale(${k})`;
  const frame = document.getElementById("frame");
  frame.style.width = `${Math.floor(1280 * k)}px`; frame.style.height = `${Math.floor(720 * k)}px`;
}
function show(forceRemount = false) {
  slides = visible();
  if (!slides.length) { unmountSlideWidgets(stage); stage.innerHTML = ""; return; }
  at.slide = Math.max(0, Math.min(at.slide, slides.length - 1));
  const slide = slides[at.slide];
  at.step = Math.max(1, Math.min(at.step, slide.steps || 1));
  const previous = stage.firstElementChild;
  const sameSlide = !forceRemount && previous && previous.dataset.slide === slide.id;
  const past = new Set(previous ? [...previous.querySelectorAll(".el:not(.off)")].map(el => el.dataset.el) : []);
  let section;
  if (sameSlide) {
    section = previous;
    section.classList.remove("slide-enter");
    applyStep(section, at.step);
    for (const el of section.querySelectorAll(".el")) {
      el.classList.remove("step-enter");
      if (!el.classList.contains("off") && !past.has(el.dataset.el)) el.classList.add("step-enter");
    }
  } else {
    unmountSlideWidgets(stage);
    stage.innerHTML = "";
    section = renderSlide(slide, deck.theme, at.step, { present: true });
    section.classList.add("slide-enter");
    stage.appendChild(section);
  }
  settle(section, slide);
  mountSlideWidgets(stage, slide, at.step, {
    mode: "present",
    trusted: isStandalone ? true : !isUntrusted,
    remote: window.__livRemote,
    onControls: () => window.__livRemote?.sync?.(),
  });
  document.fonts.ready.then(() => settle(section, slide));
  document.getElementById("hud").textContent = `${at.slide + 1} / ${slides.length}${(slide.steps || 1) > 1 ? ` · step ${at.step}/${slide.steps}` : ""} · ${slide.id}`;
  updatePresenter();
  try { localStorage.setItem(storageKey, JSON.stringify({ id: slide.id, step: at.step })); } catch {}
  window.__livRemote?.sync?.();
}
function next() { const s = slides[at.slide]; if (s && at.step < (s.steps || 1)) at.step++; else if (at.slide < slides.length - 1) { at.slide++; at.step = 1; } show(); }
function prev() { const s = slides[at.slide]; if (s && at.step > 1) at.step--; else if (at.slide > 0) { at.slide--; at.step = slides[at.slide].steps || 1; } show(); }
function goto(id, step) {
  const k = slides.findIndex(s => s.id === id);
  if (k >= 0) { at.slide = k; at.step = step || 1; show(); }
  else if (!stage.firstElementChild && slides.length) { show(); }
}
function mini(host, slide, step) {
  host.replaceChildren();
  if (!slide) { host.textContent = "End of presentation"; return; }
  const miniStage = document.createElement("div"); miniStage.className = "stage";
  const sec = renderSlide(slide, deck.theme, step, { present: true, thumb: true });
  miniStage.append(sec); host.append(miniStage);
  miniStage.style.transform = "scale("+host.clientWidth/1280+")"; settle(sec,slide);
}
function fitPreviews() {
  document.querySelectorAll(".preview > .stage").forEach(n=>n.style.transform = "scale("+n.parentElement.clientWidth/1280+")");
}
function updatePresenter() {
  if ($("presenter-panel").hidden) return;
  const slide=slides[at.slide], build=slide && at.step < slide.steps;
  mini($("pres-next"),build ? slide : slides[at.slide+1],build ? at.step+1 : 1);
  $("pres-notes").textContent = slide?.notes || "No speaker notes";
}
function presenter() {
  const on = document.body.classList.toggle("presenter");
  $("presenter-panel").hidden = !on; $("btn-presenter").setAttribute("aria-pressed",on);
  fit(); updatePresenter(); tick();
}
let started = performance.now(), elapsed = 0;
function tick() {
  const ms = elapsed+(started === null ? 0 : performance.now()-started);
  const seconds = Math.floor(ms/1000);
  $("pres-timer").textContent = Math.floor(seconds/60)+":"+String(seconds%60).padStart(2,"0");
  $("pres-clock").textContent = new Date().toLocaleTimeString();
}
$("pause-timer").onclick = () => {
  if (started === null) started = performance.now();
  else {elapsed += performance.now()-started; started=null;}
  $("pause-timer").textContent = started === null ? "Resume":"Pause"; tick();
};
$("reset-timer").onclick = () => {elapsed=0; if(started!==null) started=performance.now(); tick();};
setInterval(()=>{if (!$("presenter-panel").hidden) tick();},250);
function blank(color) {
  for (const id of ["black","white"]) $(id).classList.toggle("on",id===color && !$(id).classList.contains("on"));
}
let laserOn=false, lastTrail=0, controlsTimer;
const frameNode = $("frame"), laserNode = $("laser");
if (frameNode && laserNode && laserNode.parentElement !== frameNode) frameNode.appendChild(laserNode);
if (frameNode && "MutationObserver" in window) {
  new MutationObserver(() => {
    const srLaser = frameNode.querySelector(".sr-laser.visible");
    if (srLaser && laserNode) laserNode.hidden = true;
  }).observe(frameNode, { subtree: true, childList: true, attributes: true, attributeFilter: ["class"] });
}
function laser() {
  laserOn=!laserOn;
  if (laserNode) laserNode.hidden=!laserOn;
  if (!laserOn) window.__livRemote?.hideLaser?.();
  $("btn-laser").setAttribute("aria-pressed",laserOn);
}
addEventListener("pointermove",e=>{
  if (e.clientY>innerHeight-90) {
    document.body.classList.add("controls-awake");clearTimeout(controlsTimer);
    controlsTimer=setTimeout(()=>document.body.classList.remove("controls-awake"),1800);
  }
  if (!laserOn || !laserNode || e.target?.closest?.(".sr-sim-drawer, .sr-modal-bg")) return;
  window.__livRemote?.hideLaser?.();
  if (frameNode && laserNode.parentElement === frameNode) {
    const r = frameNode.getBoundingClientRect();
    const inside = e.clientX >= r.left && e.clientX <= r.right && e.clientY >= r.top && e.clientY <= r.bottom;
    laserNode.hidden = !inside;
    if (!inside) return;
    laserNode.style.left = (e.clientX - r.left) + "px";
    laserNode.style.top = (e.clientY - r.top) + "px";
  } else {
    laserNode.hidden = false;
    laserNode.style.left=e.clientX+"px"; laserNode.style.top=e.clientY+"px";
  }
  if (performance.now()-lastTrail>30 && !matchMedia("(prefers-reduced-motion: reduce)").matches) {
    const trail=document.createElement("i");trail.className="laser-trail";trail.style.cssText=laserNode.style.cssText;
    (frameNode && laserNode.parentElement === frameNode ? frameNode : document.body).append(trail);
    setTimeout(()=>trail.remove(),350);lastTrail=performance.now();
  }
});
function overview() {
  if (!slides.length) return;
  const dlg=$("slide-overview"); if (dlg.open) {dlg.close();return;}
  dlg.showModal(); const cards=$("overview-cards"); cards.replaceChildren();
  slides.forEach((s,i)=>{
    const b=document.createElement("button"); b.className="ov-card";
    const host=document.createElement("div");host.className="preview";
    b.append(host,document.createTextNode((i+1)+" · "+(s.title || s.id)));cards.append(b);
    mini(host,s,1);b.onclick=()=>{dlg.close();goto(s.id,1);};
  });
}
function jumpInput() {
  if (!slides.length) return;
  const input=$("goto-input"); input.max=slides.length;input.value=at.slide+1;
  $("goto-dialog").showModal();input.focus();input.select();
}
$("goto-dialog").querySelector("form").onsubmit=e=>{
  e.preventDefault();const s=slides[$("goto-input").valueAsNumber-1];
  if(s){$("goto-dialog").close();goto(s.id,1);}
};
const full = () => document.fullscreenElement ? document.exitFullscreen() : document.documentElement.requestFullscreen();
for (const [id,fn] of Object.entries({"btn-prev":prev,"btn-next":next,hud:overview,"btn-presenter":presenter,"btn-laser":laser,
  "btn-white":()=>blank("white"),"btn-black":()=>blank("black"),"btn-full":full,black:()=>blank(),white:()=>blank()})) {
  if ($(id)) $(id).onclick=fn;
}
const remoteBtn = $("btn-remote");
const remoteDot = $("remote-dot");
if (!window.SlideRemote) {
  if (remoteBtn) remoteBtn.hidden = true;
} else {
  window.__livRemote = window.SlideRemote.init({
    stageSelector: "#frame",
    fullscreenSelector: "#wrap",
    bindKeyR: true,
    getState: () => {
      const slide = slides[at.slide];
      const steps = slide?.steps || 1;
      const sec = [slide?.section, steps > 1 ? `step ${at.step}/${steps}` : ""].filter(Boolean).join(" · ");
      return {
        index: at.slide,
        id: at.slide + 1,
        slideId: slide?.id,
        total: slides.length,
        slideTitles: slides.map(s => s.title || s.id),
        section: sec,
        title: slide?.title || slide?.id || "",
        notes: slide?.notes || "",
        controls: activeSlideControls(stage, slide) || null,
      };
    },
    onNav: (action, index) => {
      if (action === "next") next();
      else if (action === "prev") prev();
      else if (action === "goto" && slides[index]) goto(slides[index].id, 1);
    },
    onAction: (action, payload) => {
      dispatchWidgetAction(stage, action, payload);
      window.__livRemote?.sync?.();
    },
    onStatusChange: ({ status, remotes }) => {
      if (!remoteDot) return;
      const paired = (remotes || 0) > 0;
      const relay = !paired && status === "connected";
      remoteDot.classList.toggle("paired", paired);
      remoteDot.classList.toggle("is-paired", paired);
      remoteDot.classList.toggle("relay", relay);
      remoteDot.classList.toggle("is-relay", relay);
      if (paired) remoteDot.dataset.status = "paired";
      else if (relay) remoteDot.dataset.status = "relay";
      else delete remoteDot.dataset.status;
    },
  });
  if (remoteBtn) remoteBtn.onclick = () => window.__livRemote?.openModal?.();
  if ((initial.query && initial.query.remote === "sim") || new URLSearchParams(location.search).get("remote") === "sim") {
    window.__livRemote?.openSimulator?.();
  }
}
addEventListener("resize",fit);
addEventListener("keydown",e=>{
  if (e.metaKey || e.ctrlKey || e.altKey || document.querySelector("dialog[open]") || document.querySelector(".sr-modal-bg")) return;
  if (e.target.closest("input, textarea, select, [contenteditable]")) return;
  const key=e.key.toLowerCase();
  if (document.querySelector("#white.on,#black.on")) {
    if (["escape","b","w"].includes(key)) blank(key==="escape"?null:key==="b"?"black":"white");
    return;
  }
  if (e.target.closest("button") && [" ","enter"].includes(key)) return;
  const keys = {arrowright:next," ":next,pagedown:next,arrowdown:next,arrowleft:prev,pageup:prev,arrowup:prev,backspace:prev,
    home:()=>goto(slides[0]?.id,1),end:()=>goto(slides.at(-1)?.id,1),g:jumpInput,o:overview,n:presenter,p:laser,
    w:()=>blank("white"),b:()=>blank("black"),f:full,l:e.shiftKey?laser:()=>{followEditor=!followEditor;$("hud").textContent+=followEditor?" · following editor":" · free";}};
  if(keys[key]) {e.preventDefault();keys[key]();}
});
$("wrap").onclick=e=>{
  if (e.target.closest(".el-html, #controls, #presenter-panel, dialog")) return;
  if(e.clientX>$("wrap").clientWidth/2) next();else prev();
};
// follow the editor's current slide/step through BroadcastChannel (same browser) and the server's state over SSE
const chan = (!isStandalone && "BroadcastChannel" in window) ? new BroadcastChannel("liv") : null;
if (chan) chan.onmessage = (m) => { if (!followEditor) return; const d = m.data || {}; if (d.type === "goto") goto(d.slide, d.step); };
let activeEventSource = null;
let reconnectTimer = null;
let pageClosing = false;
function connect() {
  if (isStandalone || pageClosing) return;
  clearTimeout(reconnectTimer);
  reconnectTimer = null;
  const es = new EventSource("/events");
  activeEventSource = es;
  es.addEventListener("deck", (ev) => {
    const payload = JSON.parse(ev.data);
    const current = slides[at.slide];
    deck = payload.deck;
    isUntrusted = !isStandalone && Boolean(payload.untrusted);
    const offEl = $("off");
    if (offEl) offEl.classList.remove("on");
    show(true);
    if (current) goto(current.id, at.step);
    if (followEditor && payload.state && payload.state.slide && !chan) goto(payload.state.slide, payload.state.step || 1);
  });
  es.onerror = () => {
    if (pageClosing) return;
    const offEl = $("off");
    if (offEl) offEl.classList.add("on");
    es.close();
    if (activeEventSource === es) activeEventSource = null;
    reconnectTimer = setTimeout(connect, 2000);
  };
}
if (!isStandalone) {
  window.addEventListener("pagehide", () => {
    pageClosing = true;
    clearTimeout(reconnectTimer);
    reconnectTimer = null;
    if (activeEventSource) {
      try { activeEventSource.close(); } catch {}
      activeEventSource = null;
    }
  });
  window.addEventListener("pageshow", (ev) => {
    if (ev.persisted && pageClosing) {
      pageClosing = false;
      connect();
    }
  });
}
fit();
try { const saved = JSON.parse(localStorage.getItem(storageKey) || "null"); slides = visible(); if (saved && slides.some(s => s.id === saved.id)) goto(saved.id, saved.step); else show(); } catch { show(); }
if (!isStandalone && initial.state && initial.state.slide && followEditor) goto(initial.state.slide, initial.state.step || 1);
if (!isStandalone) connect();
