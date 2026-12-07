import { renderSlide, applyStep, settle } from "/web/js/render.js";
const $ = id => document.getElementById(id);
const initial = JSON.parse(document.getElementById("livedeck-data").textContent) || {};
let deck = initial.deck || { slides: [], theme: {} };
let slides = [];
let at = { slide: 0, step: 1 };
let followEditor = (initial.query || {}).follow !== "0";
const stage = document.getElementById("stage");
function visible() { return deck.slides.filter(s => !s.hidden); }
function fit() {
  const k = Math.min($("wrap").clientWidth / 1280, $("wrap").clientHeight / 720);
  fitPreviews();
  stage.style.transform = `scale(${k})`;
  const frame = document.getElementById("frame");
  frame.style.width = `${Math.floor(1280 * k)}px`; frame.style.height = `${Math.floor(720 * k)}px`;
}
function show() {
  slides = visible();
  if (!slides.length) { stage.innerHTML = ""; return; }
  at.slide = Math.max(0, Math.min(at.slide, slides.length - 1));
  const slide = slides[at.slide];
  at.step = Math.max(1, Math.min(at.step, slide.steps || 1));
  const previous = stage.firstElementChild;
  const past = new Set(previous ? [...previous.querySelectorAll(".el:not(.off)")].map(el => el.dataset.el) : []);
  stage.innerHTML = "";
  const section = renderSlide(slide, deck.theme, at.step, { present: true });
  if (previous?.dataset.slide !== slide.id) section.classList.add("slide-enter");
  else for (const el of section.querySelectorAll(".el:not(.off)")) if (!past.has(el.dataset.el)) el.classList.add("step-enter");
  stage.appendChild(section);
  settle(section, slide);
  document.fonts.ready.then(() => settle(section, slide));
  document.getElementById("hud").textContent = `${at.slide + 1} / ${slides.length}${(slide.steps || 1) > 1 ? ` · step ${at.step}/${slide.steps}` : ""} · ${slide.id}`;
  updatePresenter();
  try { localStorage.setItem("livedeck.present.at", JSON.stringify({ id: slide.id, step: at.step })); } catch {}
}
function next() { const s = slides[at.slide]; if (s && at.step < (s.steps || 1)) at.step++; else if (at.slide < slides.length - 1) { at.slide++; at.step = 1; } show(); }
function prev() { const s = slides[at.slide]; if (s && at.step > 1) at.step--; else if (at.slide > 0) { at.slide--; at.step = slides[at.slide].steps || 1; } show(); }
function goto(id, step) { const k = slides.findIndex(s => s.id === id); if (k >= 0) { at.slide = k; at.step = step || 1; show(); } }
function mini(host, slide, step) {
  host.replaceChildren();
  if (!slide) { host.textContent = "End of presentation"; return; }
  const miniStage = document.createElement("div"); miniStage.className = "stage";
  const sec = renderSlide(slide, deck.theme, step, {present:true});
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
function laser() {
  laserOn=!laserOn; $("laser").hidden=!laserOn; $("btn-laser").setAttribute("aria-pressed",laserOn);
}
addEventListener("pointermove",e=>{
  if (e.clientY>innerHeight-90) {
    document.body.classList.add("controls-awake");clearTimeout(controlsTimer);
    controlsTimer=setTimeout(()=>document.body.classList.remove("controls-awake"),1800);
  }
  if (!laserOn) return;
  const dot=$("laser"); dot.style.left=e.clientX+"px"; dot.style.top=e.clientY+"px";
  if (performance.now()-lastTrail>30 && !matchMedia("(prefers-reduced-motion: reduce)").matches) {
    const trail=document.createElement("i");trail.className="laser-trail";trail.style.cssText=dot.style.cssText;
    document.body.append(trail);setTimeout(()=>trail.remove(),350);lastTrail=performance.now();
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
  "btn-white":()=>blank("white"),"btn-black":()=>blank("black"),"btn-full":full,black:()=>blank(),white:()=>blank()})) $(id).onclick=fn;
addEventListener("resize",fit);
addEventListener("keydown",e=>{
  if (e.metaKey || e.ctrlKey || e.altKey || document.querySelector("dialog[open]")) return;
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
$("wrap").onclick=e=>{if(e.clientX>$("wrap").clientWidth/2) next();else prev();};
// follow the editor's current slide/step through BroadcastChannel (same browser) and the server's state over SSE
const chan = ("BroadcastChannel" in window) ? new BroadcastChannel("livedeck") : null;
if (chan) chan.onmessage = (m) => { if (!followEditor) return; const d = m.data || {}; if (d.type === "goto") goto(d.slide, d.step); };
function connect() {
  const es = new EventSource("/events");
  es.addEventListener("deck", (ev) => {
    const payload = JSON.parse(ev.data);
    const current = slides[at.slide];
    deck = payload.deck;
    document.getElementById("off").classList.remove("on");
    show();
    if (current) goto(current.id, at.step);
    if (followEditor && payload.state && payload.state.slide && !chan) goto(payload.state.slide, payload.state.step || 1);
  });
  es.onerror = () => { document.getElementById("off").classList.add("on"); es.close(); setTimeout(connect, 2000); };
}
fit();
try { const saved = JSON.parse(localStorage.getItem("livedeck.present.at") || "null"); slides = visible(); if (saved) goto(saved.id, saved.step); else show(); } catch { show(); }
if (initial.state && initial.state.slide && followEditor) goto(initial.state.slide, initial.state.step || 1);
connect();
