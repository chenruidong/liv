// Small native controls keep the inspector keyboard-accessible and commit on change.
import { editableObject, isLine } from "./canvas.js";
import { layerMoves } from "./object-commands.js";

function button(parent, label, run, options = {}) {
  const b = document.createElement("button");
  b.type = "button"; b.className = "btn small"; b.textContent = label;
  Object.assign(b, options); b.onclick = run; parent.append(b); return b;
}
function field(parent, label, key, value, change, options = {}) {
  const l = document.createElement("label"), input = document.createElement(options.choices ? "select" : "input");
  l.textContent = label+" "; input.id = "ins-"+key;
  if (options.choices) {
    for (const name of new Set([...options.choices,value].filter(v => v != null))) input.add(new Option(name,name));
  } else {
    Object.assign(input,{type:options.type || "number",step:"any"},options);
  }
  input.value = value ?? "";
  let last = input.value;
  input.onchange = () => {
    if (!input.reportValidity() || (input.tagName === "INPUT" && input.value === last)) return;
    last = input.value;
    change(input.type === "number" ? (input.value === "" ? null : input.valueAsNumber) : input.value);
    input.blur();
  };
  l.append(input); parent.append(l); return input;
}
function row(parent) {
  const r = document.createElement("div"); r.className = "row"; parent.append(r); return r;
}
const hexNorm = v => /^#[\da-f]{6}$/i.test(v) ? v.toLowerCase() : /^#[\da-f]{3}$/i.test(v) ? ("#" + [...v.slice(1)].map(c => c + c).join("")).toLowerCase() : null;
const deckPaletteCache = new WeakMap();
function deckSwatches(deck, theme) {
  if (deck && deckPaletteCache.has(deck)) return deckPaletteCache.get(deck);
  const counts = new Map(), labels = new Map();
  const add = (val, name = null) => {
    if (typeof val !== "string") return;
    for (const m of val.matchAll(/#[\da-f]{6}\b|#[\da-f]{3}\b/gi)) {
      const c = hexNorm(m[0]);
      if (!c) continue;
      counts.set(c, (counts.get(c) || 0) + (name ? 100 : 1));
      if (name && !labels.has(c)) labels.set(c, name);
    }
  };
  for (const [name, v] of Object.entries(theme?.colors || {})) add(v, name);
  for (const sl of deck?.slides || []) {
    add(sl.background?.color);
    for (const el of sl.elements || []) { add(el.style?.color); add(el.fill); add(el.stroke); }
  }
  const out = [...counts].sort((a, b) => b[1] - a[1]).slice(0, 10).map(([c]) => [labels.get(c) || c, c]);
  if (deck) deckPaletteCache.set(deck, out);
  return out;
}
function color(parent, label, key, value, change, theme, deck, clear = false) {
  const r = row(parent);
  field(r, label, key, hexNorm(value) || "#000000", change, { type: "color" });
  if (clear) button(r, "None", () => change(null));
  const swRow = document.createElement("div"); swRow.className = "deck-swatches";
  for (const [name, v] of deckSwatches(deck, theme)) {
    const sw = button(swRow, "", () => change(v), { title: label + " · " + name });
    sw.className = "swatch"; sw.dataset.swatch = v; sw.style.backgroundColor = v; sw.setAttribute("aria-label", label + " " + name);
  }
  r.append(swRow);
}
export function formatPanel({panel,slide,els,theme,deck,cropping,toggleCrop,commands,op,interacting=false,toggleInteract=null}) {
  if (!slide) return;
  const el = els[0];
  const makeBackground = val => op({op:"set_background",slide:slide.id,background:val,expect:slide.original_background ?? null});
  if (!el) {
    const bg = slide.background?.color || theme.colors.paper;
    color(panel,"Background","bg",bg,makeBackground,theme,deck);
    field(row(panel),"CSS gradient","gradient",bg?.includes("gradient(") ? bg : "",makeBackground,{type:"text",placeholder:"linear-gradient(…)"});
    button(panel,"Reset to theme paper",()=>makeBackground(null)); return;
  }
  if (el.hint || el.id === "number") return;
  const object = els.every(editableObject), locked = els.some(e => e.locked);
  const tools = row(panel);
  if (object) {
    button(tools,locked?"Unlock":"Lock",()=>commands.run("toggle-lock"),{id:"ins-lock"});
    if (els.length === 1 && el.kind === "html") {
      const ib = button(tools, interacting ? "Exit Interact" : "Interact", () => toggleInteract?.(el), { id: "ins-interact" });
      ib.setAttribute("aria-pressed", String(!!interacting));
    }
    if (els.length > 1 && !locked) button(tools,"Group",()=>commands.run("group"));
    if (els.some(e => e.group) && !locked) button(tools,"Ungroup",()=>commands.run("ungroup"));
  }
  if (locked) return;
  if (els.length === 1) {
    const at = slide.id+"/"+el.id;
    const style = (key,v) => op({op:"set_style",at,style:{[key]:v,...(key === "family" ? {font:null} : {})}});
    const deco = (key,v) => op(commands.deco(el,{[key]:v}));
    if (el.kind === "text") {
      const st = el.style, r = row(panel);
      field(r,"Font","family",st.family,v=>style("family",v),{choices:["sans","serif","mono","Inter","Space Grotesk","Carlito"]});
      for (const key of ["underline","strike"]) {
        const b = button(r,key === "strike" ? "Strikethrough":"Underline",()=>commands.run(key),{id:"ins-"+key});
        b.setAttribute("aria-pressed",Boolean(st[key]));
      }
      color(panel,"Text","color",st.color,v=>style("color",v),theme,deck);
      const spacing = row(panel);
      field(spacing,"Line height","leading",st.leading,v=>style("leading",v),{min:"0.1",step:"0.05"});
      field(spacing,"Tracking (em)","tracking",st.tracking || 0,v=>style("tracking",v),{step:"0.01"});
      field(spacing,"Vertical","valign",st.valign || "top",v=>style("valign",v),{choices:["top","middle","bottom"]});
    }
    if (object) {
      if (!isLine(el) && el.kind !== "image") color(panel,"Fill","fill",el.fill,v=>deco("fill",v),theme,deck,true);
      if (el.kind !== "image") {
        color(panel,"Stroke","stroke",el.stroke,v=>deco("stroke",v),theme,deck,true);
        const r = row(panel);
        field(r,"Width (pt)","width",el.width ?? 1,v=>deco("width",v),{min:"0"});
        field(r,"Pattern","dash",el.dash || "solid",v=>deco("dash",v),{choices:["solid","dashed","dotted"]});
      }
      const r = row(panel);
      if (!isLine(el)) {
        field(r,"Rotation (°)","rotate",el.rotate ?? 0,v=>deco("rotate",v));
        if (el.kind !== "path") field(r,"Radius (pt)","radius",[].concat(el.radius || 0)[0],v=>deco("radius",v),{min:"0"});
      } else {
        button(r,el.kind === "line" ? "Add arrowhead":"Remove arrowhead",()=>deco("type",el.kind === "line"?"arrow":"line"));
        button(r,"Swap endpoints",()=>op({op:"set_points",at,from:el.end,to:el.start,expect:[el.start,el.end]}));
      }
      field(r,"Opacity (%)","opacity",Math.round((el.opacity ?? 1)*100),v=>deco("opacity",v == null ? null:v/100),{min:"0",max:"100"});
      const sh = button(r,"Shadow",()=>deco("shadow",el.shadow ? null:[0,3,8,"rgba(0,0,0,.28)"]),{id:"ins-shadow"});
      sh.setAttribute("aria-pressed",!!el.shadow);
      if (el.kind === "image") {
        const crop = el.crop || [0,0,1,1], details = document.createElement("details"), summary = document.createElement("summary");
        details.open = !!cropping;
        summary.id = "ins-crop"; summary.textContent = cropping ? "Crop image (drag handles on slide)" : "Crop image";
        summary.onclick = (e) => { if (toggleCrop) { e.preventDefault(); toggleCrop(); } };
        details.append(summary); panel.append(details);
        const r = row(details);
        ["Left","Top","Right","Bottom"].forEach((name,i) => field(r,name,"crop-"+name[0].toLowerCase(),crop[i],v=>{
          const value = crop.slice(); value[i] = v; deco("crop",value);
        },{min:"0",max:"1",step:"0.01",required:true}));
        button(details,"Reset crop",()=>deco("crop",null));
      }
      if (el.kind === "html") {
        const box = document.createElement("div");
        box.id = "ins-widget-code";
        box.className = "widget-code-box";
        const mkField = (labelText, id, val, rows) => {
          const lbl = document.createElement("label");
          lbl.className = "widget-code-label";
          lbl.textContent = labelText;
          const ta = document.createElement("textarea");
          ta.id = id;
          ta.className = "mono widget-code-ta";
          ta.rows = rows;
          ta.spellcheck = false;
          ta.value = val || "";
          lbl.append(ta);
          box.append(lbl);
          return ta;
        };
        const wHtml = mkField("HTML", "ins-w-html", el.html, 4);
        const wCss = mkField("CSS", "ins-w-css", el.css, 3);
        const wJs = mkField("JS", "ins-w-js", el.js, 4);
        const acts = document.createElement("div");
        acts.className = "actions";
        const applyBtn = button(acts, "Apply Code", () => op({
          op: "set_html",
          at,
          html: wHtml.value,
          css: wCss.value,
          js: wJs.value,
          expect: { html: el.html || "", css: el.css || "", js: el.js || "" },
        }), { id: "ins-w-apply" });
        applyBtn.classList.add("primary");
        box.append(acts);
        panel.append(box);
      }
    }
    const styles = row(panel);
    button(styles,"Copy style",()=>commands.run("copy-style"),{id:"ins-copy-style"});
    button(styles,"Paste style",()=>commands.run("paste-style"),{id:"ins-paste-style"});
  }
  if (els.some(e => !e.box && !isLine(e))) return;
  const alignment = row(panel);
  for (const name of ["left","center","right","top","middle","bottom"]) {
    const b = button(alignment,name,()=>commands.run("align-"+name),{title:"Align "+name});
    b.dataset.align = name;
  }
  if (els.length > 2) for (const [axis,word] of [["h","horizontal"],["v","vertical"]]) {
    button(alignment,"Distribute "+word,()=>commands.run("dist-"+axis)).dataset.dist = axis;
  }
  if (object) {
    const layers = row(panel);
    for (const name of Object.keys(layerMoves)) button(layers,name.replace("-"," "),()=>commands.run(name)).dataset.act = name;
  }
}
