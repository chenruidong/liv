import { renderSlide, settle, isOn } from "./render.js";
import { editableObject } from "./canvas.js";
import { layerMoves } from "./object-commands.js";

const $ = id => document.getElementById(id);
function button(label, run) {
  const n = document.createElement("button"); n.type = "button"; n.className = "btn small"; n.textContent = label; n.onclick = run; return n;
}
function fuzzy(name, query) {
  let pos = -1;
  for (const c of query.toLowerCase()) { pos = name.toLowerCase().indexOf(c,pos+1); if (pos < 0) return false; }
  return true;
}
export function navigation({state,current,select,selectMany,picks,jump,action,op,commands,remove,renderFilm,setStep,openAnimation,copySlides,cutSlides,pasteSlides}) {
  const chosen = new Set();
  let anchor = null, dragged = null, cursor = 0;
  const slides = () => state.deck.slides;
  function selectSlide(id, range=false) {
    const start = slides().findIndex(s=>s.id === anchor), end = slides().findIndex(s=>s.id === id);
    chosen.clear();
    if (range && start >= 0 && end >= 0) slides().slice(Math.min(start,end),Math.max(start,end)+1).forEach(s => chosen.add(s.id));
    else if (end >= 0) {anchor = id; chosen.add(id);}
  }
  function selectSlides(ids) {
    const valid = (ids || []).filter(id => slides().some(s => s.id === id));
    if (!valid.length) return;
    chosen.clear();
    anchor = valid[0];
    valid.forEach(id => chosen.add(id));
    jump(valid[0]);
  }
  function chooseSlide(id, range=false) {
    selectSlide(id, range);
    jump(id);
  }
  function hasSelection() {
    return chosen.has(current()?.id);
  }
  function clearSelection() {
    if (!chosen.size) return;
    chosen.clear();
    anchor = null;
    document.querySelectorAll("#thumbs .thumb.selected").forEach(n => n.classList.remove("selected"));
  }
  function targets() {
    return hasSelection() ? slides().filter(s => chosen.has(s.id)) : [current()].filter(Boolean);
  }
  function slideAction(act) {
    const list = targets(); if (!list.length) return;
    if (act === "new-slide") return $("add-slide").click();
    if (act === "copy-slides") return copySlides?.();
    if (act === "cut-slides") return cutSlides?.();
    if (act === "paste-slides") return pasteSlides?.();
    if (act === "move-up" || act === "move-down") {
      const dir = act === "move-up" ? -1 : 1;
      if (!slides()[list[0].index+dir] || !slides()[list.at(-1).index+dir]) return;
      if (dir > 0) list.reverse();
      return op(list.map(s=>({op:"move_slide",slide:s.id,to:s.index+dir})));
    }
    const hidden = list.some(s=>!s.hidden);
    return op(list.map(s=>act === "hide" ? {op:"set_hidden",slide:s.id,hidden} :
      {op:act === "duplicate" ? "duplicate_slide":"remove_slide",slide:s.id}));
  }
  function selectObject(el) {
    if (el && !isOn(el, state.step) && setStep) setStep(el.step || 1);
    if (el.group && !el.locked) selectMany(current().elements.filter(e=>e.group === el.group && !e.locked).map(e=>e.id));
    else select(el.id);
  }
  function layers() {
    const list = $("layers-list"); list.replaceChildren();
    for (const el of (current()?.elements || []).slice().reverse()) {
      const item = document.createElement("div"); item.className = "layer-item"; item.dataset.el = el.id;
      const label = el.text?.split("\n")[0] || el.id;
      const pick = button(label,()=>selectObject(el)); pick.classList.add("layer-name");
      pick.title = el.kind+" · "+el.id;
      const meta = document.createElement("small");
      meta.textContent = el.kind + (el.step > 1 || el.until ? " · "+(el.step || 1)+"–"+(el.until ? el.until-1:"end") : "");
      item.append(pick,meta);
      if (editableObject(el)) {
        for (const [label,to] of [["↑","forward"],["↓","backward"]]) {
          const b = button(label,()=>op({op:"reorder_element",at:current().id+"/"+el.id,to}));
          b.disabled = !!el.locked; b.title = "Move "+to; item.append(b);
        }
        const b = button(el.locked?"Unlock":"Lock",()=>op(commands.deco(el,{locked:el.locked?null:true})));
        item.append(b);
      }
      item.onclick = e => {if (!e.target.closest("button")) selectObject(el);};
      item.onmouseenter = () => { document.querySelector(`#stage .el[data-el="${CSS.escape(el.id)}"]`)?.classList.add("layer-hover"); };
      item.onmouseleave = () => { document.querySelector(`#stage .el[data-el="${CSS.escape(el.id)}"]`)?.classList.remove("layer-hover"); };
      list.append(item);
    }
  }
  const menu = $("ctx-menu");
  function closeMenu() { menu.hidden = true; }
  function openMenu(ev,entries) {
    ev.preventDefault(); menu.replaceChildren(); menu.hidden = false;
    for (const [label,run] of entries) {
      const b = button(label,()=>{closeMenu();run();}); b.setAttribute("role","menuitem"); menu.append(b);
    }
    menu.style.left = Math.max(4,Math.min(innerWidth-menu.offsetWidth-4,ev.clientX))+"px";
    menu.style.top = Math.max(4,Math.min(innerHeight-menu.offsetHeight-4,ev.clientY))+"px";
    menu.firstElementChild?.focus();
  }
  document.addEventListener("pointerdown",e=>{if (!menu.contains(e.target)) closeMenu();});
  menu.onkeydown = e=>{
    if (e.key === "Escape") {e.stopPropagation(); closeMenu();}
    if (!["ArrowUp","ArrowDown"].includes(e.key)) return;
    e.preventDefault(); e.stopPropagation();
    const b = [...menu.children], i = b.indexOf(document.activeElement); b[(i+b.length+(e.key==="ArrowDown"?1:-1))%b.length].focus();
  };
  $("stage").addEventListener("contextmenu",ev=>{
    if (state.editing) return;
    const id = ev.target.closest(".el")?.dataset.el, el = current()?.elements.find(e=>e.id===id);
    if (el && !picks().some(e=>e.id===id)) selectObject(el);
    else if (!el) select(null);
    const acts = !el ? ["paste"] : el.locked ? ["toggle-lock","copy"] :
      ["duplicate-selection","copy","cut","paste",...Object.keys(layerMoves),"group","ungroup","toggle-lock","copy-style","paste-style","delete"];
    openMenu(ev,acts.map(a=>[a === "toggle-lock" ? el.locked?"Unlock":"Lock" : a.replace("-selection","").replaceAll("-"," "),()=>a==="delete"?remove():commands.run(a)]));
  });
  $("thumbs").oncontextmenu = ev=>{
    const t = ev.target.closest(".thumb"); if (!t) return;
    if (!chosen.has(t.dataset.id)) chooseSlide(t.dataset.id);
    openMenu(ev,[["New slide","new-slide"],["Copy","copy-slides"],["Cut","cut-slides"],["Paste","paste-slides"],["Duplicate","duplicate"],["Move up","move-up"],["Move down","move-down"],["Hide / show","hide"],["Delete","delete-slide"]].map(([name,a])=>[name,()=>slideAction(a)]));
  };
  function grid() {
    const dlg = $("slide-grid"), content = dlg.querySelector(".grid-content"); content.replaceChildren(); dlg.showModal();
    for (const s of slides()) {
      const card = button((s.number ?? "Hidden")+" · "+(s.title || s.id),()=>{dlg.close();chooseSlide(s.id);});
      card.className = "grid-card"; card.draggable = true;
      const mini = document.createElement("div"); mini.className = "grid-mini";
      const stage = document.createElement("div"); stage.className = "stage"; mini.append(stage); card.prepend(mini); content.append(card);
      const sec = renderSlide(s,state.deck.theme,s.steps,{thumb:true}); stage.append(sec); stage.style.transform = "scale("+mini.clientWidth/1280+")"; settle(sec,s);
      card.ondragstart = e=>{dragged = s.id;e.dataTransfer.setData("text/plain",s.id);};
      card.ondragover = e=>e.preventDefault();
      card.ondrop = async e=>{e.preventDefault(); if (dragged && dragged!==s.id) {await op({op:"move_slide",slide:dragged,to:s.index});dlg.close();} dragged=null;};
      card.ondragend = ()=>{dragged=null;};
    }
  }
  function matches() {
    const q = $("find-input").value.toLowerCase(), found = [];
    if (!q) return found;
    for (const slide of slides()) for (const el of slide.elements) {
      if (el.kind!=="text" || el.computed || !el.path || el.locked) continue;
      const text = el.text.toLowerCase();
      for (let pos = text.indexOf(q); pos>=0; pos=text.indexOf(q,pos+q.length)) found.push({slide,el,pos,len:q.length});
    }
    return found;
  }
  function find(dir=0, navigate=true) {
    const hits = matches(); cursor = hits.length ? (cursor+dir+hits.length)%hits.length : 0;
    $("find-count").textContent = hits.length ? (cursor+1)+" of "+hits.length : "0 matches";
    if (hits.length && navigate) { const {slide,el} = hits[cursor]; jump(slide.id,el.step); select(el.id); }
    return hits;
  }
  async function replace(all) {
    const hits = find(0,false), chosen = all ? hits.slice().reverse() : hits.slice(cursor,cursor+1);
    const changes = new Map(), replacement = $("replace-input").value;
    for (const {slide,el,pos,len} of chosen) {
      const key = el.deck_level ? JSON.stringify(el.path) : slide.id+"/"+el.id;
      let change = changes.get(key);
      if (!change) {change = {op:"set_text",at:slide.id+"/"+el.id,text:el.text,expect:el.text}; changes.set(key,change);}
      if (change.at !== slide.id+"/"+el.id) continue;
      change.text = change.text.slice(0,pos)+replacement+change.text.slice(pos+len);
    }
    if (changes.size) await op([...changes.values()]);
  }
  $("find-input").oninput = ()=>{cursor=0;find();};
  $("find-prev").onclick = ()=>find(-1); $("find-next").onclick = ()=>find(1);
  $("replace-one").onclick = ()=>replace(false); $("replace-all").onclick = ()=>replace(true);
  function findOpen() { $("find-dialog").showModal(); $("find-input").focus(); $("find-input").select(); find(0,false); }
  const actions = new Map();
  for (const a of ["insert-text","insert-rect","insert-rounded","insert-pill","insert-ellipse","insert-line","insert-arrow","insert-figure","insert-takeaway","insert-bullet","duplicate","hide","delete-slide","zoom-in","zoom-out","zoom-fit","zoom-100"]) actions.set(a.replaceAll("-"," "),()=>action(a));
  for (const a of ["duplicate-selection","select-all","copy","cut","paste","copy-style","paste-style","group","ungroup","toggle-lock",...Object.keys(layerMoves),...["left","center","right","top","middle","bottom"].map(a=>"align-"+a),"dist-h","dist-v"]) actions.set(a.startsWith("dist-") ? "distribute "+(a.endsWith("h")?"horizontally":"vertically") : a.replaceAll("-"," "),()=>commands.run(a));
  for (const [label,id] of [["Present","present"],["Phone remote","remote-btn"],["Properties","props-btn"],["Agent chat","agent-btn"],["New deck","menu-new"],["Open deck","menu-open"],["Save","save"],["Save As","menu-save-as"],["Export Public HTML","menu-export-html"],["Export PDF","export"],["Talk view","view"],["New slide","add-slide"],["Undo","undo"],["Redo","redo"]]) actions.set(label,()=>$(id)?.click());
  actions.set("Find and replace",findOpen); actions.set("Slide grid",grid);
  actions.set("Animation pane", () => openAnimation?.());
  actions.set("Copy slide", () => copySlides?.());
  actions.set("Cut slide", () => cutSlides?.());
  actions.set("Paste slide", () => pasteSlides?.());
  function palette() {
    const dlg = $("palette"), input = $("palette-input"); dlg.showModal(); input.value=""; input.focus();
    function filter() {
      const list=$("palette-list"); list.replaceChildren();
      for (const [name,run] of actions) if (fuzzy(name,input.value)) list.append(button(name,()=>{dlg.close();run();}));
    }
    input.oninput=filter; filter();
    input.onkeydown=e=>{if(e.key==="Enter") {e.preventDefault();$("palette-list").firstElementChild?.click();} if(e.key==="ArrowDown") $("palette-list").firstElementChild?.focus();};
  }
  for (const dlg of document.querySelectorAll("dialog")) dlg.querySelector("[data-close]").onclick = ()=>dlg.close();
  return {chooseSlide,selectSlide,selectSlides,hasSelection,clearSelection,targets,chosen,slideAction,layers,grid,palette,findOpen,refreshFind:()=>{if ($("find-dialog").open) find(0,false);}};
}
