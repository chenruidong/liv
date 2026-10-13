// The one renderer: a resolved slide (docs/CONTRACT.md §1) becomes a <section class="slide"> whose elements sit at
// their boxes in pt.  The editor, the projector, the PDF print and the measurer all call renderSlide.
export const PAGE_W = 960, PAGE_H = 540;
const PT = 0.75;                                       // CSS px -> pt (96 px = 72 pt)

export const esc = (s) => String(s ?? "").replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");
// numbers joined by a hyphen or a dash (09-15, 0.30-0.31, 2-3 s) never break across lines (the text is unchanged)
const keepNumbers = (html) => html.replace(/\d+(?:[.,]\d+)*(?:[-\u2013]\d+(?:[.,]\d+)*)+/g, (m) => `<span class="nb">${m}</span>`);
export const fileUrl = (src) => "/files/" + String(src).split("/").map(encodeURIComponent).join("/");
const pt = (v) => `${Math.round(v * 100) / 100}pt`;
const VALIGN = { takeaway: "middle", agenda: "middle", aside: "middle", number: "middle", cite: "middle", label: "bottom", byline: "middle", subtitle: "middle" };

export function themeVars(theme) {
  const c = (theme && theme.colors) || {};
  return `--ink:${c.ink || "#111"};--paper:${c.paper || "#fff"};--muted:${c.muted || "#8a8a8a"};--accent:${c.accent || "#b42318"};--bar:${c.bar || "#5a5a5a"};--bar-ink:${c.bar_ink || "#fff"}`;
}

export function textStyle(st) {
  if (!st) return "";
  const family = st.font ? `'${st.font}', ` : "";
  const fallback = st.family === "serif" ? "'Liberation Serif', 'Times New Roman', serif" : "'Liberation Sans', Helvetica, Arial, sans-serif";
  const tracking = st.tracking ? `;letter-spacing:${st.tracking}em` : "";
  return `font-family:${family}${fallback};font-size:${pt(st.size)};font-weight:${st.weight || "normal"};font-style:${st.italic ? "italic" : "normal"};line-height:${st.leading || 1.3};color:${st.color || "inherit"};text-align:${st.align || "left"}${tracking}`;
}

export function isOn(el, step) {
  const from = el.step || 1, until = el.until;
  return step >= from && (until == null || step < until);
}

export function visibleAt(el, step) { return isOn(el, step); }

function boxStyle(box) {
  return box ? `left:${pt(box[0])};top:${pt(box[1])};width:${pt(box[2])};height:${pt(box[3])}` : "";
}

/** The rectangle an image draws inside its box after object-fit: contain, in pt relative to the page. */
export function drawnRect(el) {
  const [x, y, w, h] = el.box;
  const nat = el.natural;
  if (!nat) return [x, y, w, h];
  let [iw, ih] = nat;
  const crop = el.crop && el.crop.length === 4 ? el.crop : [0, 0, 1, 1];
  const cw = iw * (crop[2] - crop[0]), ch = ih * (crop[3] - crop[1]);
  if (!(cw > 0 && ch > 0)) return [x, y, w, h];
  const s = Math.min(w / cw, h / ch);
  const dw = cw * s, dh = ch * s;
  return [x + (w - dw) / 2, y + (h - dh) / 2, dw, dh];
}

function imageHTML(el, opts) {
  const src = el.src ? fileUrl(el.src) + (el.version ? `?v=${el.version}` : "") : "";
  if (!el.natural || !src) return src ? `<img class="contain" src="${esc(src)}" alt="">` : `<div class="missing" style="width:100%;height:100%;background:#f1f3f5"></div>`;
  const [x, y, w, h] = el.box;
  const [dx, dy, dw, dh] = drawnRect(el);
  const crop = el.crop && el.crop.length === 4 ? el.crop : [0, 0, 1, 1];
  const fw = dw / (crop[2] - crop[0]), fh = dh / (crop[3] - crop[1]);
  return `<div class="clip" style="left:${pt(dx - x)};top:${pt(dy - y)};width:${pt(dw)};height:${pt(dh)}">`
    + `<img src="${esc(src)}" alt="" style="left:${pt(-crop[0] * fw)};top:${pt(-crop[1] * fh)};width:${pt(fw)};height:${pt(fh)}" draggable="false"></div>`;
}

function lineHTML(el) {
  const [x1, y1] = el.start, [x2, y2] = el.end;
  const pad = 12, minx = Math.min(x1, x2) - pad, miny = Math.min(y1, y2) - pad;
  const w = Math.abs(x2 - x1) + 2 * pad, h = Math.abs(y2 - y1) + 2 * pad;
  const stroke = el.stroke || "var(--ink)", sw = el.width || 3;
  const id = `ah-${Math.random().toString(36).slice(2, 8)}`;
  const marker = el.kind === "arrow" ? `<defs><marker id="${id}" markerWidth="4" markerHeight="4" refX="3.2" refY="2" orient="auto" markerUnits="strokeWidth"><path d="M0,0 L4,2 L0,4 z" fill="${stroke}"/></marker></defs>` : "";
  return { style: `left:${pt(minx)};top:${pt(miny)};width:${pt(w)};height:${pt(h)}`,
    inner: `${marker}<line x1="${x1 - minx}" y1="${y1 - miny}" x2="${x2 - minx}" y2="${y2 - miny}" stroke="${stroke}" stroke-width="${sw}" stroke-linecap="round"${el.kind === "arrow" ? ` marker-end="url(#${id})"` : ""}/>`,
    viewBox: `0 0 ${w} ${h}` };
}

export function elementHTML(el, slide, theme, step, opts = {}) {
  const on = isOn(el, step) ? "" : " off";
  const common = `data-el="${esc(el.id)}" data-step="${el.step || 1}"${el.until ? ` data-until="${el.until}"` : ""} data-kind="${el.kind}" data-role="${esc(el.role)}"`;
  const pinned = el.pinned ? " pinned" : "";
  if (el.kind === "image") {
    return `<div class="el el-image role-${esc(el.role)}${on}${pinned}" ${common} style="${boxStyle(el.box)}">${imageHTML(el, opts)}</div>`;
  }
  if (el.kind === "rect") {
    const st = `${boxStyle(el.box)};background:${el.fill || "transparent"};border-color:${el.stroke || "transparent"};border-width:${el.stroke ? pt(el.width || 2) : 0}`;
    return `<div class="el el-rect role-${esc(el.role)}${on}${pinned}" ${common} style="${st}"></div>`;
  }
  if (el.kind === "line" || el.kind === "arrow") {
    const L = lineHTML(el);
    return `<svg class="el el-${el.kind}${on}" ${common} style="${L.style}" viewBox="${L.viewBox}" xmlns="http://www.w3.org/2000/svg">${L.inner}</svg>`;
  }
  if (el.kind === "group") {
    const children = (slide.elements || []).filter(c => c.parent === el.id).map(c => elementHTML(c, slide, theme, step, opts)).join("");
    const anchored = el.anchor ? " anchored" : "";
    const gap = el.gap != null ? `;gap:${pt(el.gap)}` : "";
    return `<div class="el el-group role-${esc(el.role)}${anchored}${on}${pinned}" ${common} style="${boxStyle(el.box)}${gap}">${children}</div>`;
  }
  // the template's guidance on an empty weekly slide: in the editor only, never printed or presented
  if (el.hint) return opts.editor ? `<div class="el el-text hint role-hint" ${common} style="${boxStyle(el.box)}"><div class="txt" style="${textStyle(el.style)}">${esc(el.text)}</div></div>` : "";
  // text
  const valign = VALIGN[el.role] ? ` v-${VALIGN[el.role]}` : "";
  const dim = el.dim ? " dim" : "";
  const tag = el.tag ? ` tag-${esc(el.tag)}` : "";
  const txt = `<div class="txt" style="${textStyle(el.style)}">${keepNumbers(esc(el.text))}</div>`;
  if (el.role === "takeaway") {
    const mode = (theme && theme.takeaway_bar) === "full" ? " bar-full" : "";
    return `<div class="el el-text role-takeaway${tag}${mode}${on}${pinned}" ${common} style="${boxStyle(el.box)}">`
      + `<div class="bar" style="${esc(el.style && el.style.color && el.style.color !== (theme.colors || {}).ink ? `color:${el.style.color}` : "")}">${txt}</div></div>`;
  }
  let style = el.parent ? "" : boxStyle(el.box);
  let bullet = "";
  if (el.bullet) {
    bullet = ` bullet lvl-${el.level || 1}${el.deck_level ? " deck-level" : ""}`;
    style += `${style ? ";" : ""}${bulletStyle(el.style, el.margin, el.indent)}`;
  }
  return `<div class="el el-text role-${esc(el.role)}${valign}${dim}${tag}${bullet}${on}${pinned}" ${common} style="${style}">${txt}</div>`;
}

/** A weekly bullet's indent and dot: a dot hanging in the indent, sized and placed as the template's (an 11 pt dot for
 * 24 pt text, 2 pt in from the glyph origin, centred 0.66 pt below the middle of the first line). */
export function bulletStyle(st, margin, indent) {
  st = st || {};
  const size = st.size || 24, lh = size * (st.leading || 1.0717), dot = size * 0.458;
  return `margin-left:${pt(margin || 0)};--indent:${pt(indent || 24)};--dot:${pt(dot)};`
    + `--dot-left:${pt(size * 0.083)};--dot-top:${pt(lh / 2 - dot / 2 + size * 0.0275)}`;
}

/** The slide at one step as an HTML string. */
export function slideHTML(slide, theme, step = 1, opts = {}) {
  const inner = (slide.elements || []).filter(e => !e.parent).map(e => elementHTML(e, slide, theme, step, opts)).join("");
  return `<section class="slide tpl-${esc(slide.template)}" data-slide="${esc(slide.id)}" data-step="${step}" data-steps="${slide.steps || 1}" style="${themeVars(theme)}">${inner}</section>`;
}

/** The slide as a DOM element. */
export function renderSlide(slide, theme, step = 1, opts = {}) {
  const tpl = document.createElement("template");
  tpl.innerHTML = slideHTML(slide, theme, step, opts);
  return tpl.content.firstElementChild;
}

/** Show/hide elements of an already rendered slide for another step. */
export function applyStep(section, step) {
  section.dataset.step = String(step);
  section.querySelectorAll(".el[data-step]").forEach(node => {
    const from = +node.dataset.step || 1, until = node.dataset.until ? +node.dataset.until : null;
    node.classList.toggle("off", !(step >= from && (until == null || step < until)));
    node.toggleAttribute("data-past", until != null && step >= until);          // gone again (the editor labels it)
  });
}

/** Measured page model of one rendered slide (docs/CONTRACT.md §4): text heights, line counts, overflow, drawn images. */
export function measureSlide(section, slide) {
  const out = {};
  const byId = Object.fromEntries((slide.elements || []).map(e => [e.id, e]));
  section.querySelectorAll(".el").forEach(node => {
    const id = node.dataset.el, el = byId[id];
    if (!el || el.hint) return;                         // the editor's guidance is not part of the page
    const rec = { box: el.box ? el.box.slice() : null };
    if (el.kind === "text" || el.kind === "group") {
      const txt = el.kind === "group" ? node : node.classList.contains("role-takeaway") ? node.querySelector(".bar") : node.querySelector(":scope > .txt");
      if (txt) {
        const pad = el.kind === "group" ? (parseFloat(node.style.paddingTop) || 0) * (node.style.paddingTop.endsWith("pt") ? 1 : PT) : 0;
        const h = (el.kind === "group" ? node.scrollHeight * PT - pad : txt.scrollHeight * PT);
        rec.content_h = Math.round(h * 100) / 100;
        rec.font_pt = el.style ? el.style.size : null;
        if (el.kind === "text" && el.style) rec.lines = Math.max(1, Math.round(h / (el.style.size * (el.style.leading || 1.3))));
        const boxH = el.box ? el.box[3] : (el.parent ? null : 0);
        rec.overflow = boxH != null ? h > boxH + 0.75 : false;
        if (el.kind === "text" && !el.parent) {
          const w = txt.scrollWidth * PT;
          rec.content_w = Math.round(w * 100) / 100;
          if (el.box && w > el.box[2] + 0.75) rec.overflow = true;
        }
        node.classList.toggle("overflow", !!rec.overflow);
      }
    } else if (el.kind === "image") {
      rec.drawn = drawnRect(el).map(v => Math.round(v * 100) / 100);
    }
    out[id] = rec;
  });
  return out;
}

/** After the slide is in the DOM: place measured blocks (an agenda's asides centre on the focused item). Call again
 *  after fonts load; harmless when nothing needs settling. */
export function settle(section, slide) {
  for (const el of slide.elements || []) {
    if (el.kind !== "group" || !el.anchor || !el.box) continue;
    const node = section.querySelector(`.el[data-el="${CSS.escape(el.id)}"]`);
    if (!node) continue;
    node.style.paddingTop = "0px";
    const kids = [...node.children];
    if (!kids.length) continue;
    // content height from the children's rectangles (scrollHeight is never smaller than the box), in pt whatever
    // the ancestor scale: the node's own rectangle is el.box[3] pt tall
    const own = node.getBoundingClientRect();
    const pxPerPt = own.height / el.box[3];
    if (!(pxPerPt > 0)) continue;
    const h = (kids[kids.length - 1].getBoundingClientRect().bottom - kids[0].getBoundingClientRect().top) / pxPerPt;
    const want = el.anchor[0] - el.box[1] - h / 2;
    const pad = Math.max(0, Math.min(want, el.box[3] - h));
    node.style.paddingTop = `${Math.round(pad * 100) / 100}pt`;
  }
}

/** Elements of a slide as a map by id. */
export function elementMap(slide) {
  return Object.fromEntries((slide.elements || []).map(e => [e.id, e]));
}
